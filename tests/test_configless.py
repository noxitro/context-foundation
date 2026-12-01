"""索引だけでの設定の保存、発見、更新と従来の設定の移行。"""
from __future__ import annotations

import importlib.util
import shutil
import sqlite3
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


def test_build_index_creates_missing_cf_directory(tmp_path):
    ws = tmp_path / "workspace"
    source = ws / "src"
    source.mkdir(parents=True)
    (source / "example.py").write_text("def example():\n    return 1\n", encoding="utf-8")
    cfg = new_config(ws, ["src"])
    assert not cfg.cf_dir.exists()

    build_index(cfg, use_embedding=False, progress=False, log=lambda _: None)

    assert cfg.index_path.is_file()


def test_snapshot_reference_keeps_external_source_after_removal(tmp_path):
    ws = tmp_path / "workspace"
    ref = ws / "external" / "ref-app"
    ref.mkdir(parents=True)
    source = tmp_path / "checkout"
    source.mkdir()
    (source / "design.md").write_text("# SnapshotNeedle\n\nSaved version content.\n", encoding="utf-8")
    result = run_cli("index", str(source), "--workspace", str(ref), "--snapshot",
                     "--revision", "change-123", "--no-embed", cwd=ws)
    assert result.returncode == 0, result.stderr
    assert not (ref / ".cf" / "config.toml").exists()
    shutil.rmtree(source)
    server = Mcp(ws)
    try:
        server.call("initialize", {"protocolVersion": "2025-06-18"})
        error, text = server.tool("references", {"query": "SnapshotNeedle"})
        assert not error and "ref-app" in text and "change-123" in text
        error, text = server.tool("search", {
            "query": "SnapshotNeedle", "directory": "external\\ref-app", "mode": "keyword"})
        assert not error and "design.md" in text and "change-123" in text
    finally:
        server.close()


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
