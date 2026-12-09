"""索引だけでの設定の保存、発見、更新と従来の設定の移行。"""
from __future__ import annotations

import importlib.util
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from context_foundation import autoindex
from context_foundation.config import load_config, new_config
from context_foundation.indexer import build_index
from context_foundation.store import load_meta

from conftest import write_config
from test_mcp_cli import Mcp, REPO, run_cli


def _launcher():
    spec = importlib.util.spec_from_file_location("configless_launcher", REPO / "ctxf.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_create_search_and_update_without_config_file(tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    (ws / "docs").mkdir(parents=True)
    (ws / "docs" / "guide.md").write_text("# UniqueToken\n\nSearchable original content.\n", encoding="utf-8")
    result = run_cli("index", "--workspace", str(ws), "--no-embed", "--no-auto-update",
                     "--include", "**/*.md", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    index = ws / ".cf" / "index.db"
    assert index.is_file() and not (ws / ".cf" / "config.toml").exists()
    cfg = load_config(index)
    assert cfg.sources[0].root == ws and cfg.sources[0].include == ["**/*.md"]
    assert not cfg.index.auto_update and not _launcher()._auto_update_enabled_index(str(index))
    result = run_cli("search", "UniqueToken", "--config", str(ws), "--mode", "keyword", cwd=tmp_path)
    assert result.returncode == 0 and "guide.md" in result.stdout, result.stderr
    result = run_cli("index", "--config", str(ws), "--exclude", "**/docs/**", "--no-embed", cwd=tmp_path)
    assert result.returncode == 2 and "--reconfigure" in result.stderr
    result = run_cli("index", "--config", str(ws), "--reconfigure", "--auto-update",
                     "--no-embed", "--set", "search.top_k=12", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    cfg = load_config(index)
    assert cfg.index.auto_update and cfg.sources[0].include == ["**/*.md"]
    assert cfg.search.top_k == 12
    assert _launcher()._auto_update_enabled_index(str(index))
    (ws / "docs" / "guide.md").write_text("# UniqueToken\n\nA ChangedMarker appears here.\n", encoding="utf-8")
    monkeypatch.delenv("CF_AUTO_INDEX_LOCKED", raising=False)
    assert autoindex.run(cfg) == "updated"
    result = run_cli("search", "ChangedMarker", "--config", str(ws), "--mode", "keyword", cwd=tmp_path)
    assert result.returncode == 0 and "guide.md" in result.stdout, result.stderr


def _link(link: Path, target: Path) -> None:
    import pytest

    try:
        if sys.platform == "win32":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"ここではフォルダのリンクを作れない: {e}")


def test_folder_links_become_sources_and_reconfigure_keeps_source_settings(tmp_path):
    ws = tmp_path / "workspace"
    (ws / "docs").mkdir(parents=True)
    (ws / "docs" / "a.md").write_text("# docs\n", encoding="utf-8")
    (ws / "app").mkdir()
    (ws / "app" / "b.md").write_text("# app\n", encoding="utf-8")
    engine = tmp_path / "elsewhere" / "Engine"
    engine.mkdir(parents=True)
    (engine / "e.md").write_text("# engine\n", encoding="utf-8")
    (ws / "external").mkdir()
    _link(ws / "external" / "Engine", engine)

    result = run_cli("index", "--workspace", str(ws), "--no-embed", "docs", "external", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    index = ws / ".cf" / "index.db"
    cfg = load_config(index)
    assert [s.id for s in cfg.sources] == ["docs", "external", "Engine"]
    assert cfg.sources[2].root == ws / "external" / "Engine"          # リンクは解決しない

    result = run_cli("index", "--config", str(ws), "--reconfigure", "--set", "source.docs.exclude=['**/x/**']",
                     "--no-embed", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    result = run_cli("index", "--config", str(ws), "--reconfigure", "docs", "app", "external", "--no-embed", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    cfg = load_config(index)
    assert [s.id for s in cfg.sources] == ["docs", "external", "Engine", "app"]
    assert cfg.sources[0].exclude == ["**/x/**"]                      # 残す source は、設定ごと残る


def test_sources_set_on_a_stored_config_only_plans(tmp_path):
    ws = tmp_path / "workspace"
    for name in ("docs", "app"):
        (ws / name).mkdir(parents=True)
        (ws / name / "a.md").write_text("# a\n", encoding="utf-8")
    assert run_cli("index", "--workspace", str(ws), "--no-embed", "docs", cwd=tmp_path).returncode == 0
    index = ws / ".cf" / "index.db"

    result = run_cli("sources", "--config", str(ws), "--set", "docs", "app", "--dry-run", "--json", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    plan = json.loads(result.stdout.strip().splitlines()[-1])
    assert plan["result"] == "would change" and plan["config"] == str(index) and plan["backup"] == ""
    assert [s["id"] for s in plan["add"]] == ["app"]

    result = run_cli("sources", "--config", str(ws), "--set", "docs", "app", cwd=tmp_path)
    assert result.returncode == 2 and "index --reconfigure" in result.stderr
    assert [s.id for s in load_config(index).sources] == ["docs"]
    assert not list((ws / ".cf").glob("*.bak"))


def test_build_index_creates_missing_cf_directory(tmp_path):
    ws = tmp_path / "workspace"
    source = ws / "src"
    source.mkdir(parents=True)
    (source / "example.py").write_text("def example():\n    return 1\n", encoding="utf-8")
    cfg = new_config(ws, ["src"])
    assert not cfg.cf_dir.exists()

    build_index(cfg, use_embedding=False, progress=False, log=lambda _: None)

    assert cfg.index_path.is_file()


def test_snapshot_of_another_folder_is_listed_and_searched_after_source_removal(tmp_path):
    ws = tmp_path / "workspace"
    ref = ws / "refs" / "ref-app"
    ref.mkdir(parents=True)
    source = tmp_path / "checkout"
    source.mkdir()
    (source / "design.md").write_text("# SnapshotNeedle\n\nSaved version content.\n", encoding="utf-8")
    result = run_cli("index", str(source), "--workspace", str(ref), "--snapshot",
                     "--revision", "change-123", "--no-embed", cwd=ws)
    assert result.returncode == 0, result.stderr
    assert not (ref / ".cf" / "config.toml").exists()
    shutil.rmtree(source)
    result = run_cli("references", str(ws / "refs"), "SnapshotNeedle", cwd=ws)
    assert result.returncode == 0 and "ref-app" in result.stdout and "change-123" in result.stdout, result.stderr
    server = Mcp(ws)
    try:
        server.call("initialize", {"protocolVersion": "2025-06-18"})
        error, text = server.tool("search", {
            "query": "SnapshotNeedle", "directory": "refs/ref-app", "mode": "keyword"})
        assert not error and "design.md" in text and "change-123" in text
    finally:
        server.close()


def test_config_option_prefers_the_cf_folder_of_a_workspace(tmp_path):
    """--config に作業フォルダを渡したら、その .cf を先に見る(0.6.0 から)。直下に索引と関係の無い config.toml が
    あっても取り違えない。.cf フォルダそのものを渡しても読める。"""
    from context_foundation.config import ConfigError, find_config

    ws = tmp_path / "workspace"
    (ws / "docs").mkdir(parents=True)
    (ws / "docs" / "guide.md").write_text("# CfFolderNeedle\n", encoding="utf-8")
    assert run_cli("index", "--workspace", str(ws), "--no-embed", cwd=tmp_path).returncode == 0
    (ws / "config.toml").write_text("[tool]\nname = 'unrelated'\n", encoding="utf-8")   # 別の道具の設定
    assert find_config(str(ws)) == (ws / ".cf" / "index.db").resolve()
    assert find_config(str(ws / ".cf")) == (ws / ".cf" / "index.db").resolve()
    result = run_cli("search", "CfFolderNeedle", "--config", str(ws), "--mode", "keyword", cwd=tmp_path)
    assert result.returncode == 0 and "guide.md" in result.stdout, result.stderr
    (ws / ".cf" / "config.toml").write_text("[[source]]\nid = 'ws'\nroot = '.'\n", encoding="utf-8")
    assert find_config(str(ws)) == (ws / ".cf" / "config.toml").resolve()      # 同じ .cf では config.toml が先
    import pytest
    with pytest.raises(ConfigError):
        find_config(str(tmp_path / "empty-folder-that-does-not-exist"))


def test_start_dir_env_says_where_to_look_instead_of_the_current_folder(tmp_path, monkeypatch):
    """Copilot の拡張は子を作業フォルダの外で動かし、セッションの作業フォルダを CF_START_DIR で渡す。
    設定はそこから探し、今のフォルダ(上に別の .cf があることもある)からは探さない。"""
    from context_foundation.config import START_DIR_ENV, find_config

    session = tmp_path / "session" / "sub"
    session.mkdir(parents=True)
    (tmp_path / "session" / ".cf").mkdir()
    (tmp_path / "session" / ".cf" / "index.db").write_bytes(b"")
    plugin = tmp_path / "plugin"
    (plugin / ".cf").mkdir(parents=True)
    (plugin / ".cf" / "index.db").write_bytes(b"")
    monkeypatch.delenv("CF_CONFIG", raising=False)
    monkeypatch.chdir(plugin)
    assert find_config() == (plugin / ".cf" / "index.db").resolve()        # 渡されなければ、今のフォルダから
    monkeypatch.setenv(START_DIR_ENV, str(session))
    assert find_config() == (tmp_path / "session" / ".cf" / "index.db").resolve()
    nothing = tmp_path / "bare"
    nothing.mkdir()
    monkeypatch.setenv(START_DIR_ENV, str(nothing))
    assert find_config() is None or not str(find_config()).startswith(str(plugin))
    assert find_config(start=str(session)) == (tmp_path / "session" / ".cf" / "index.db").resolve()   # start が先
    # 相対パスや無いフォルダは使わない(今のフォルダから探す)
    for bad in ("session", str(tmp_path / "missing")):
        monkeypatch.setenv(START_DIR_ENV, bad)
        assert find_config() == (plugin / ".cf" / "index.db").resolve()


def test_relative_model_and_cache_dirs_count_from_the_workspace(tmp_path, monkeypatch):
    """設定の [embedding] model_dir・cache_dir が相対なら、今のフォルダではなく設定の作業フォルダから数える
    (Copilot の拡張は子を別のフォルダで動かす)。作業フォルダで直に動かしたときの指す先は、これまでと同じ。
    設定を保存するときは、書いたままの相対で残す。"""
    from context_foundation.config import config_data
    from context_foundation.embed import model_folder, resolve_model

    ws = tmp_path / "ws"
    (ws / ".cf").mkdir(parents=True)
    (ws / ".cf" / "config.toml").write_text(
        "[[source]]\nid = 'a'\nroot = '.'\n\n[embedding]\nmodel_dir = 'models/e5'\ncache_dir = 'cache'\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    for cwd in (elsewhere, ws):                     # どこで動かしても同じ。作業フォルダで動かしたときは前と同じ
        monkeypatch.chdir(cwd)
        cfg = load_config(ws / ".cf" / "config.toml")
        spec = resolve_model(cfg.embedding, user_settings=False)
        assert Path(spec.model_dir) == ws / "models" / "e5"
        assert model_folder(spec) == ws / "models" / "e5"
        assert Path(spec.cache_dir) == ws / "cache"
    data = config_data(cfg)
    assert data["embedding"]["model_dir"] == "models/e5" and "base_dir" not in data["embedding"]
    # 絶対パス・~ は書いたまま
    cfg.embedding.model_dir = "~/m"
    assert resolve_model(cfg.embedding, user_settings=False).model_dir == "~/m"


def test_migrate_existing_snapshot_with_custom_index_path(tmp_path, corpus_copy):
    ws = tmp_path / "workspace"
    config = write_config(ws, corpus_copy, "[index]\npath = 'old.db'\nauto_update = false\n")
    cfg = load_config(config)
    build_index(cfg, snapshot=True, revision="legacy-123", use_embedding=False, progress=False, log=lambda s: None)
    original = cfg.index_path
    with closing(sqlite3.connect(str(original))) as db:
        db.execute("DELETE FROM meta WHERE key = 'config'")
        db.commit()
    old_meta = load_meta(original)
    (config.parent / "config.toml.migrated").write_text("existing backup", encoding="utf-8")
    result = run_cli("migrate", "--config", str(ws), cwd=ws)
    assert result.returncode == 0, result.stderr
    index = ws / ".cf" / "index.db"
    assert original.is_file() and index.is_file() and not config.exists()
    assert (config.parent / "config.toml.migrated").read_text(encoding="utf-8") == "existing backup"
    assert (config.parent / "config.toml.migrated.1").is_file()
    restored = load_config(index)
    assert restored.index.path == Path("index.db") and not restored.index.auto_update
    assert [(s.id, s.root) for s in restored.sources] == [(s.id, s.root) for s in cfg.sources]
    new_meta = load_meta(index)
    assert new_meta["build_id"] == old_meta["build_id"]
    assert new_meta["snapshot"] is True and new_meta["revision"] == "legacy-123"
    result = run_cli("search", "job scheduler steal", "--mode", "keyword", cwd=ws)
    assert result.returncode == 0 and "JobScheduler.cpp" in result.stdout, result.stderr


def test_missing_embedded_config_never_replaces_existing_index(tmp_path, corpus_copy):
    ws = tmp_path / "workspace"
    config = write_config(ws, corpus_copy)
    cfg = load_config(config)
    build_index(cfg, use_embedding=False, progress=False, log=lambda s: None)
    index = cfg.index_path
    with closing(sqlite3.connect(str(index))) as db:
        db.execute("DELETE FROM meta WHERE key = 'config'")
        db.commit()
    build_id = load_meta(index)["build_id"]
    config.unlink()
    result = run_cli("index", "--no-embed", cwd=ws)
    assert result.returncode == 2 and "config.toml" in result.stderr
    assert load_meta(index)["build_id"] == build_id
