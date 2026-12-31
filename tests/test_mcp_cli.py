"""MCP サーバー(stdio の JSON-RPC)と、コマンドラインを、別プロセスで起動して通しで確かめる。"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import sys
import time
import types
from contextlib import closing
from pathlib import Path

import pytest

from context_foundation.config import NO_INDEX_ADVICE, NO_MEMORY_AGENT, NO_MEMORY_HUMAN
from context_foundation.render import HARD_MAX_BYTES

from conftest import CASES, CORPUS, write_config

REPO = Path(__file__).resolve().parents[1]
ENV = dict(os.environ, CF_TEST_EMBEDDER="hash", PYTHONIOENCODING="utf-8")
ENV.pop("CF_CONFIG", None)
ENV.pop("COPILOT_SESSION_CWD", None)       # MCP サーバーは、作業フォルダをこの変数から探す(Copilot のシェルでは入っている)
# 子のプロセスにも、このフォルダの src を先に読ませる(pyproject の pythonpath はテストのプロセスの中にしか効かない。
# 無いと、子は editable で入れたときのフォルダのコードを試す。フォルダを動かしたり写したりしたときに混ざる)
ENV["PYTHONPATH"] = os.pathsep.join(filter(None, [str(REPO / "src"), os.environ.get("PYTHONPATH")]))


def run_cli(*args, cwd, env=ENV):
    return subprocess.run([sys.executable, "-m", "context_foundation", *args], cwd=cwd, env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=180)


class Mcp:
    def __init__(self, cwd, *args):
        self.p = subprocess.Popen([sys.executable, "-m", "context_foundation", "serve", *args], cwd=cwd, env=ENV,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.next_id = 0

    def send(self, obj):
        self.p.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        self.p.stdin.flush()

    def call(self, method, params=None):
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params or {}})
        reply = json.loads(self.p.stdout.readline().decode("utf-8"))
        assert reply["id"] == self.next_id and reply["jsonrpc"] == "2.0"
        return reply

    def tool(self, name, arguments=None):
        reply = self.call("tools/call", {"name": name, "arguments": arguments or {}})
        result = reply["result"]
        return result["isError"], result["content"][0]["text"]

    def close(self):
        self.p.stdin.close()
        assert self.p.wait(timeout=30) == 0
        self.p.stdout.close()
        self.p.stderr.close()


def test_child_processes_run_the_code_of_this_folder(tmp_path):
    """run_cli と Mcp が起動する子は、このフォルダの src のパッケージを読む(入れたときの別のフォルダのものではなく)。"""
    r = subprocess.run([sys.executable, "-c", "import context_foundation; print(context_foundation.__file__)"],
                       cwd=tmp_path, env=ENV, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert Path(r.stdout.strip()).resolve().is_relative_to((REPO / "src").resolve()), r.stdout + r.stderr


@pytest.fixture
def mcp(indexed_workspace):
    server = Mcp(indexed_workspace)
    yield server
    server.close()


def test_mcp_handshake_and_tool_list(mcp):
    init = mcp.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                   "clientInfo": {"name": "test", "version": "0"}})["result"]
    assert init["protocolVersion"] == "2025-06-18" and init["serverInfo"]["name"] == "context-foundation"
    assert "tools" in init["capabilities"]
    mcp.send({"jsonrpc": "2.0", "method": "notifications/initialized"})      # 通知には返事が無い
    assert mcp.call("ping")["result"] == {}
    tools = mcp.call("tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == ["search", "status"]
    search = tools[0]
    assert set(search["inputSchema"]["properties"]) == {"query", "top_k", "mode", "source_id",
                                                       "directory", "directories"}
    assert search["inputSchema"]["required"] == ["query"] and search["annotations"]["readOnlyHint"] is True
    assert set(tools[1]["inputSchema"]["properties"]) == {"directory"}
    # ツールの定義は、使わない回でも毎回モデルに送られるので、小さく保つ
    assert len(json.dumps(tools)) < 2400


def test_mcp_negotiates_the_protocol_version(mcp):
    """知っている版は同じ版で、知らない版は、答えられるいちばん新しい版で答える(仕様の「Version Negotiation」)。"""
    from context_foundation.mcp_server import PROTOCOL_VERSIONS
    assert PROTOCOL_VERSIONS[0] == "2025-11-25" and list(PROTOCOL_VERSIONS) == sorted(PROTOCOL_VERSIONS, reverse=True)
    for want in PROTOCOL_VERSIONS:
        assert mcp.call("initialize", {"protocolVersion": want})["result"]["protocolVersion"] == want
    for want in ("2026-07-28", "1999-01-01", None, 5, ["2025-11-25"]):
        assert mcp.call("initialize", {"protocolVersion": want})["result"]["protocolVersion"] == "2025-11-25"


def test_a_client_that_probes_with_discover_can_fall_back_to_initialize(mcp):
    """2026-07-28 と前の版の両方を話すホストは、先に server/discover で尋ね、誤りなら挨拶(initialize)に戻る
    (Claude Code 2.1.310 の動き)。新しい仕様の誤りの符号(-32020〜-32099)で答えると、戻らなくなる。"""
    meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}
    assert mcp.call("server/discover", {"_meta": meta})["error"]["code"] == -32601
    assert mcp.call("initialize", {"protocolVersion": "2025-11-25"})["result"]["protocolVersion"] == "2025-11-25"
    assert [t["name"] for t in mcp.call("tools/list")["result"]["tools"]] == ["search", "status"]


def test_mcp_search_and_status(mcp):
    mcp.call("initialize", {"protocolVersion": "2024-11-05"})
    is_error, text = mcp.tool("search", {"query": "job scheduler steal", "mode": "keyword", "top_k": 3})
    assert not is_error
    assert "[1] engine:Core/JobScheduler.cpp:" in text and "scope: kes::core::JobScheduler" in text
    assert "thread_local std::minstd_rand rng" in text                        # passage の本文まで返す
    assert len(text.encode("utf-8")) <= HARD_MAX_BYTES
    is_error, text = mcp.tool("search", {"query": "セーブデータを一時ファイルに書く", "source_id": "docs"})
    assert not is_error and "docs:save-data.md:" in text and "engine:" not in text
    is_error, text = mcp.tool("status")
    assert not is_error and "modes: hybrid, keyword, semantic" in text
    # source ごとのフォルダも出す(このテストのコーパスは作業フォルダの外なので、絶対のパス)
    assert f"engine = {CORPUS / 'engine'} (7 files" in text and "Open source:path as <root>/<path>" in text


def test_mcp_uses_nearest_index_for_directory_and_reports_missing_index(tmp_path):
    from context_foundation.config import load_config
    from context_foundation.indexer import build_index

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    build_index(load_config(write_config(workspace)), use_embedding=False, progress=False, log=lambda s: None)

    nox = workspace / "external" / "Nox"
    nox_corpus = tmp_path / "nox-corpus"
    for source in ("engine", "app", "docs"):
        (nox_corpus / source).mkdir(parents=True)
    (nox_corpus / "docs" / "NoxOnly.md").write_text(
        "NoxMarkSearchNeedle locates the project-only search fixture.", encoding="utf-8")
    build_index(load_config(write_config(nox, nox_corpus)), use_embedding=False,
                progress=False, log=lambda s: None)

    missing = workspace / "external" / "Missing"
    write_config(missing)
    inherited = workspace / "external" / "Inherited"
    inherited.mkdir(parents=True)
    server = Mcp(workspace)
    try:
        server.call("initialize", {"protocolVersion": "2025-06-18"})
        for directory in ("external/Nox", str(nox)):
            is_error, text = server.tool("search", {
                "query": "NoxMarkSearchNeedle", "mode": "keyword", "directory": directory})
            assert not is_error and "NoxOnly.md" in text
        is_error, text = server.tool("status", {"directory": "external/Nox"})
        assert not is_error and f"docs = {nox_corpus / 'docs'}" in text
        is_error, text = server.tool("search", {"query": "NoxMarkSearchNeedle", "mode": "keyword"})
        assert not is_error and "NoxOnly.md" not in text
        is_error, text = server.tool("search", {
            "query": "job scheduler steal", "mode": "keyword", "directory": "external/Inherited"})
        assert not is_error and "Core/JobScheduler.cpp" in text
        is_error, text = server.tool("search", {
            "query": "NoxMarkSearchNeedle", "mode": "keyword", "directory": "external/Missing"})
        assert is_error and text.startswith("No context-foundation index (") and NO_INDEX_ADVICE in text
        assert str(missing / ".cf" / "index.db") in text
        is_error, text = server.tool("search", {
            "query": "x", "directory": str(tmp_path / "not-a-directory")})
        assert is_error and "`directory` does not exist" in text
    finally:
        server.close()


def test_a_search_that_even_keyword_cannot_answer_says_why(indexed_workspace, tmp_path, monkeypatch, capsys):
    """メモリが足りずに keyword でも答えられないとき、文の無い誤り(MemoryError)のままにしない。いくつもの索引を引いているときは、
    答えられた索引の結果を返す。"""
    import shutil

    from context_foundation import mcp_server
    from context_foundation.cli import main as cli_main
    from context_foundation.search import Searcher
    other = tmp_path / "other"
    shutil.copytree(indexed_workspace / ".cf", other / ".cf")
    keyword = Searcher._keyword

    def no_room(self, *args):
        if self.index_path.is_relative_to(other):
            raise MemoryError
        return keyword(self, *args)
    monkeypatch.setattr(Searcher, "_keyword", no_room)
    state = mcp_server._State(None)
    ask = {"query": "job scheduler steal", "mode": "keyword"}
    assert mcp_server.call_tool(state, "search", {**ask, "directory": str(other)}) == (True, NO_MEMORY_AGENT)
    is_error, text = mcp_server.call_tool(state, "search", {**ask, "directories": [str(other), str(indexed_workspace)]})
    assert is_error is False and "Core/JobScheduler.cpp" in text and f"not searched: {other}: {NO_MEMORY_AGENT}" in text
    is_error, text = mcp_server.call_tool(state, "search", {**ask, "directories": [str(other)]})
    assert is_error is True and f"{other}: {NO_MEMORY_AGENT}" in text

    for fmt, said in (("agent", NO_MEMORY_AGENT), ("json", NO_MEMORY_HUMAN), ("human", NO_MEMORY_HUMAN)):
        assert cli_main(["search", "job scheduler", "--config", str(other), "--mode", "keyword", "--format", fmt]) == 1
        assert capsys.readouterr() == ("", said + "\n")


def test_snapshot_searches_indexed_content_after_source_removal(tmp_path, corpus_copy):
    workspace = tmp_path / "workspace"
    write_config(workspace, corpus_copy)
    result = run_cli("index", "--quiet", "--no-embed", "--snapshot", "--revision", "branch-42", cwd=workspace)
    assert result.returncode == 0, result.stderr
    (corpus_copy / "engine" / "Core" / "JobScheduler.cpp").unlink()
    refused = run_cli("index", "--quiet", "--no-embed", cwd=workspace)
    assert refused.returncode != 0 and "--replace-snapshot" in refused.stderr

    server = Mcp(workspace)
    try:
        is_error, text = server.tool("search", {"query": "job scheduler steal", "mode": "keyword"})
        assert not is_error
        assert "engine:Core/JobScheduler.cpp" in text and "thread_local std::minstd_rand rng" in text
        assert 'Snapshot index, revision "branch-42"' in text
        assert "were not checked" in text and "[file no longer exists]" not in text
        is_error, status = server.tool("status")
        assert not is_error and 'snapshot: revision "branch-42"' in status
    finally:
        server.close()


def _references(capsys, *args) -> tuple[int, str, str]:
    """`ctxf references ...` を、このプロセスの中で動かす(ベクトルを読まないことを差し替えで確かめるため)。"""
    from context_foundation.cli import main as cli_main
    code = cli_main(["references", *map(str, args)])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_reference_catalog_finds_keyword_hints_without_loading_vectors(tmp_path, monkeypatch, capsys):
    from context_foundation.config import load_config
    from context_foundation.indexer import build_index
    from context_foundation.search import Searcher

    parent = tmp_path / "cf"
    for name, body in (("app-a", "AudioMixer sound playback."),
                       ("app-b", "InputBuffer keyboard input buffering.")):
        project = parent / name
        project.mkdir(parents=True)
        (project / "README.md").write_text(body, encoding="utf-8")
        (project / ".cf").mkdir()
        (project / ".cf" / "config.toml").write_text(
            "[[source]]\nid = 'app'\nroot = '.'\n", encoding="utf-8")
        build_index(load_config(project / ".cf" / "config.toml"), snapshot=True, revision=f"{name}-branch",
                    progress=False, log=lambda s: None)
        (project / "README.md").unlink()
    unindexed = parent / "app-c"
    unindexed.mkdir()
    unbuilt = parent / "app-d"
    (unbuilt / ".cf").mkdir(parents=True)
    (unbuilt / ".cf" / "config.toml").write_text("[[source]]\nid = 'app'\nroot = '.'\n", encoding="utf-8")
    (parent / ".hidden").mkdir()
    (parent / "file.txt").write_text("not a folder", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Searcher, "_load_vectors", lambda self: pytest.fail("catalog must not load vectors"))
    code, text, _ = _references(capsys, parent, "InputBuffer", "keyboard")
    assert code == 0
    assert text.index("app-b") < text.index("app-a")                         # ヒントのあるものが前
    assert "keyword hints" in text and "README.md" in text
    assert 'revision "app-b-branch"' in text
    assert "no keyword hint" in text and "app-c" in text and "not indexed" in text
    assert '"app-d": index not built' in text
    assert "unmatched references may still be useful" in text
    assert "external" not in text and "MCP" not in text
    assert not (unindexed / ".cf").exists()

    # json: 並べ替えない(名前の順)。続きが無ければ next_offset は null
    code, out, _ = _references(capsys, parent, "--format", "json", "InputBuffer", "keyboard")
    assert code == 0
    data = json.loads(out)
    assert (data["parent"], data["offset"], data["limit"], data["total"], data["next_offset"]) == (
        str(parent), 0, 20, 4, None)
    by_name = {Path(e["directory"]).name: e for e in data["entries"]}
    assert [Path(e["directory"]).name for e in data["entries"]] == ["app-a", "app-b", "app-c", "app-d"]
    assert all(Path(e["directory"]).is_absolute() for e in data["entries"])
    b = by_name["app-b"]
    assert (b["state"], b["snapshot"], b["revision"], b["matched"]) == ("indexed", True, "app-b-branch", True)
    assert b["created_at"] and b["hints"][0]["source_id"] == "app" and b["hints"][0]["path"] == "README.md"
    assert set(b["hints"][0]) == {"source_id", "path", "detail"}
    assert (by_name["app-a"]["matched"], by_name["app-a"]["hints"]) == (False, [])
    assert by_name["app-c"] == {"directory": str(unindexed), "state": "not_indexed", "hints": [], "matched": False}
    assert by_name["app-d"]["state"] == "not_built"
    # 質問が無ければ、ヒントも matched も無い
    code, out, _ = _references(capsys, parent, "--format", "json")
    assert code == 0 and all("matched" not in e and e["hints"] == [] for e in json.loads(out)["entries"])

    code, first, _ = _references(capsys, parent, "--limit", "2")
    assert code == 0 and "app-a" in first and "app-b" in first and "--offset 2" in first
    code, last, _ = _references(capsys, parent, "--offset", "2")
    assert code == 0 and "app-c" in last and "app-a" not in last and "--offset" not in last
    code, out, _ = _references(capsys, parent, "--offset", "1", "--limit", "2", "--format", "json")
    data = json.loads(out)
    assert code == 0 and data["next_offset"] == 3 and [Path(e["directory"]).name for e in data["entries"]] == [
        "app-b", "app-c"]
    code, out, _ = _references(capsys, parent, "--limit", "100", "--format", "json")     # json に上限は無い
    assert code == 0 and len(json.loads(out)["entries"]) == 4
    for bad in (["--offset", "-1"], ["--limit", "0"], ["--limit", "31"]):
        assert _references(capsys, parent, *bad)[0] == 2, bad
    code, _, err = _references(capsys, tmp_path / "no-such-folder")
    assert code == 2 and "フォルダがありません" in err


def test_references_help_states_the_page_sizes(capsys):
    """--limit の help に書いた既定と上限が、references.py の定数と同じ(値を変えたら、help も変える)。"""
    from context_foundation.cli import main as cli_main
    from context_foundation.references import MAX_PAGE_SIZE, PAGE_SIZE
    with pytest.raises(SystemExit):
        cli_main(["references", "--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert f"既定 {PAGE_SIZE}。agent の形では {MAX_PAGE_SIZE} まで" in help_text


def test_reference_catalog_reports_an_index_outside_its_cf(tmp_path, monkeypatch, capsys):
    """.cf の外を指す索引は読まない(error にする)。設定の確かめ(_index_file)をすり抜けた場合の、最後の守り。"""
    from context_foundation import references
    from context_foundation.config import load_config as real_load_config

    parent = tmp_path / "cf"
    (parent / "app" / ".cf").mkdir(parents=True)
    (parent / "app" / ".cf" / "config.toml").write_text("[[source]]\nid = 'app'\nroot = '.'\n", encoding="utf-8")
    outside = tmp_path / "elsewhere" / "index.db"
    outside.parent.mkdir()
    outside.write_bytes(b"")

    def load_config(path, *args, **kwargs):
        cfg = real_load_config(path, *args, **kwargs)
        cfg.index.path = outside                      # cf_dir / 絶対パス は、その絶対パス
        return cfg

    monkeypatch.setattr(references, "load_config", load_config)
    monkeypatch.setattr(references, "Searcher", lambda *a, **k: pytest.fail("index outside .cf was opened"))
    monkeypatch.chdir(tmp_path)
    code, out, _ = _references(capsys, parent, "--format", "json", "anything")
    (entry,) = json.loads(out)["entries"]
    assert code == 0 and (entry["state"], entry["error"]) == ("error", references.OUTSIDE_CF)
    assert entry["hints"] == [] and entry["matched"] is False
    code, text, _ = _references(capsys, parent)
    assert code == 0 and '"app": index resolves outside its .cf directory; not inspected' in text
    assert "cannot read index" not in text


def test_references_needs_a_parent_folder(tmp_path, monkeypatch, capsys):
    from context_foundation.cli import main as cli_main
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as e:
        cli_main(["references"])
    assert e.value.code == 2


@pytest.mark.parametrize("linked_part", [".cf", "config.toml", "cache", "index.db"])
def test_reference_catalog_rejects_links_before_inspecting_target(tmp_path, monkeypatch, capsys, linked_part):
    parent = tmp_path / "cf"
    cf = parent / "app" / ".cf"
    (cf / "cache").mkdir(parents=True)
    (cf / "config.toml").write_text(
        f"[[source]]\nid = 'app'\nroot = '.'\n[index]\npath = '{Path('cache') / 'index.db'}'\n",
        encoding="utf-8")
    linked = {".cf": cf, "config.toml": cf / "config.toml",
              "cache": cf / "cache", "index.db": cf / "cache" / "index.db"}[linked_part]
    original_lstat, original_is_file, original_resolve = Path.lstat, Path.is_file, Path.resolve

    def lstat(path, *args, **kwargs):
        if path == linked:
            return types.SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0)
        return original_lstat(path, *args, **kwargs)

    def is_file(path, *args, **kwargs):
        if path == linked:
            pytest.fail("link target was checked")
        return original_is_file(path, *args, **kwargs)

    def resolve(path, *args, **kwargs):
        if path == linked:
            pytest.fail("link target was resolved")
        return original_resolve(path, *args, **kwargs)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(Path, "is_file", is_file)
    monkeypatch.setattr(Path, "resolve", resolve)
    code, text, _ = _references(capsys, parent)
    assert code == 0 and "cannot read index" in text and "リパースポイント" in text
    code, out, _ = _references(capsys, parent, "--format", "json")
    (entry,) = json.loads(out)["entries"]
    assert code == 0 and entry["state"] == "error" and "リパースポイント" in entry["error"]


def test_reference_catalog_rejects_a_real_index_directory_junction(tmp_path, monkeypatch, capsys):
    parent = tmp_path / "cf"
    cf = parent / "app" / ".cf"
    cf.mkdir(parents=True)
    target = tmp_path / "other"
    target.mkdir()
    (cf / "config.toml").write_text(
        f"[[source]]\nid = 'app'\nroot = '.'\n[index]\npath = '{Path('cache') / 'index.db'}'\n",
        encoding="utf-8")
    link = cf / "cache"
    if os.name == "nt":
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    else:
        link.symlink_to(target, target_is_directory=True)

    monkeypatch.chdir(tmp_path)
    code, text, _ = _references(capsys, parent)
    assert code == 0 and "cannot read index" in text and "リパースポイント" in text


def test_mcp_searches_only_selected_indexes_and_labels_overlapping_source_ids(tmp_path, monkeypatch):
    from context_foundation.config import load_config
    from context_foundation.indexer import build_index
    from context_foundation.mcp_server import _State

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    projects = []
    for name in ("Nox", "Engine", "Unused"):
        project = workspace / "references" / name
        project.mkdir(parents=True)
        (project / "Search.md").write_text(f"SharedSearchMarker belongs to {name}.", encoding="utf-8")
        (project / ".cf").mkdir()
        (project / ".cf" / "config.toml").write_text(
            "[[source]]\nid = 'project'\nroot = '.'\n", encoding="utf-8")
        build_index(load_config(project / ".cf" / "config.toml"),
                    use_embedding=False, progress=False, log=lambda s: None)
        projects.append(project)
    (projects[0] / "subdirectory").mkdir()
    unbuilt = workspace / "references" / "Unbuilt"
    (unbuilt / ".cf").mkdir(parents=True)
    (unbuilt / ".cf" / "config.toml").write_text(
        "[[source]]\nid = 'project'\nroot = '.'\n", encoding="utf-8")

    server = Mcp(workspace)
    try:
        server.call("initialize", {"protocolVersion": "2025-06-18"})
        is_error, text = server.tool("search", {
            "query": "SharedSearchMarker", "mode": "keyword",
            "directories": ["references/Nox", "references/Engine", "references/Nox/subdirectory"]})
        assert not is_error
        assert "index1.project:Search.md" in text and "index2.project:Search.md" in text
        assert "index1.project = references/Nox" in text and "index2.project = references/Engine" in text
        assert "index3" not in text and "Unused" not in text
        assert "scores across indexes are not compared" in text
        assert len(text.encode("utf-8")) <= HARD_MAX_BYTES
        is_error, text = server.tool("search", {
            "query": "SharedSearchMarker", "mode": "keyword", "top_k": 1,
            "directories": ["references/Nox", "references/Engine"]})
        assert not is_error and "Showing 1 of 2 candidates" in text

        is_error, text = server.tool("search", {
            "query": "SharedSearchMarker", "mode": "keyword", "directory": "references/Nox"})
        assert not is_error and "roots: project = references/Nox" in text
        is_error, text = server.tool("status", {"directory": "references/Nox"})
        assert not is_error and "project = references/Nox" in text
        is_error, text = server.tool("search", {
            "query": "SharedSearchMarker", "mode": "keyword",
            "directories": ["references/Nox", "references/NotFound", "references/Unbuilt"]})
        assert not is_error and "Search.md" in text and "not searched: references/NotFound" in text
        assert "not searched: references/Unbuilt" in text and not (unbuilt / ".cf" / "index.db").exists()
        is_error, text = server.tool("search", {
            "query": "SharedSearchMarker", "directories": ["references/Unbuilt"]})
        assert is_error and "references/Unbuilt" in text
        for directories in ([], ["references/Nox", 1], "references/Nox"):
            is_error, text = server.tool("search", {"query": "x", "directories": directories})
            assert is_error and "`directories`" in text
        is_error, text = server.tool("search", {
            "query": "x", "directory": "references/Nox", "directories": ["references/Engine"]})
        assert is_error and "not both" in text
        with closing(sqlite3.connect(projects[1] / ".cf" / "index.db")) as db:
            db.execute("DROP TABLE chunks_fts")
            db.commit()
        is_error, text = server.tool("search", {
            "query": "SharedSearchMarker", "mode": "keyword",
            "directories": ["references/Nox", "references/Engine"]})
        assert not is_error and "Search.md" in text
        assert "not searched: references/Engine" in text and "chunks_fts" in text
    finally:
        server.close()

    monkeypatch.chdir(workspace)
    state = _State(None)
    state.searcher("references/Nox")
    state.searcher("references/Engine")
    assert len(state.searchers) == 1
    assert next(iter(state.searchers)) == str((projects[1] / ".cf" / "config.toml").resolve())


def test_mcp_reuses_a_junction_target_index(tmp_path):
    from context_foundation.config import load_config
    from context_foundation.indexer import build_index

    workspace = tmp_path / "workspace"
    (workspace / "external").mkdir(parents=True)
    target = tmp_path / "target"
    target.mkdir()
    (target / "Search.md").write_text("JunctionSearchMarker is here.", encoding="utf-8")
    (target / ".cf").mkdir()
    (target / ".cf" / "config.toml").write_text("[[source]]\nid = 'nox'\nroot = '.'\n", encoding="utf-8")
    build_index(load_config(target / ".cf" / "config.toml"), use_embedding=False,
                progress=False, log=lambda s: None)
    link = workspace / "external" / "Nox"
    if os.name == "nt":
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    else:
        link.symlink_to(target, target_is_directory=True)

    r = run_cli("references", str(workspace / "external"), "JunctionSearchMarker", "--format", "json", cwd=workspace)
    assert r.returncode == 0, r.stderr
    (entry,) = json.loads(r.stdout)["entries"]
    assert entry["directory"] == str(link) and entry["state"] == "indexed"       # リンクは解決しない
    assert entry["hints"] and entry["hints"][0]["source_id"] == "nox" and entry["hints"][0]["path"] == "Search.md"
    server = Mcp(workspace)
    try:
        is_error, text = server.tool("search", {
            "query": "JunctionSearchMarker", "mode": "keyword", "directory": "external/Nox"})
        assert not is_error and "nox:Search.md" in text and f"roots: nox = {target}" in text
    finally:
        server.close()


def test_mcp_errors(mcp):
    mcp.call("initialize", {"protocolVersion": "1999-01-01"})
    assert mcp.tool("search", {})[0] is True
    assert mcp.tool("search", {"query": "x", "source_id": "nope"})[0] is True
    assert mcp.tool("search", {"query": "x", "mode": "bogus"})[0] is True
    assert mcp.call("tools/call", {"name": "write_file", "arguments": {}})["error"]["code"] == -32602
    assert mcp.call("resources/list")["error"]["code"] == -32601
    mcp.p.stdin.write(b"this is not json\n")
    mcp.p.stdin.flush()
    assert json.loads(mcp.p.stdout.readline())["error"]["code"] == -32700
    assert mcp.call("ping")["result"] == {}                                   # 誤りの後も動き続ける


def test_mcp_without_index_answers_instead_of_crashing(tmp_path, outside_any_workspace):
    server = Mcp(tmp_path)
    try:
        server.call("initialize", {"protocolVersion": "2025-06-18"})
        is_error, text = server.tool("search", {"query": "anything"})
        assert is_error and "No context-foundation index" in text and "grep" in text
        assert text.endswith(NO_INDEX_ADVICE) and "ask the user" not in text      # 索引づくりを促さない
    finally:
        server.close()


def test_mcp_does_not_write_to_the_workspace(indexed_workspace):
    before = sorted((p.relative_to(indexed_workspace).as_posix(), p.stat().st_size, p.stat().st_mtime_ns)
                    for p in indexed_workspace.rglob("*") if p.is_file())
    server = Mcp(indexed_workspace)
    server.call("initialize", {"protocolVersion": "2025-06-18"})
    server.tool("search", {"query": "buffer pool"})
    server.tool("status")
    server.close()
    after = sorted((p.relative_to(indexed_workspace).as_posix(), p.stat().st_size, p.stat().st_mtime_ns)
                   for p in indexed_workspace.rglob("*") if p.is_file())
    assert before == after


def test_workspace_config_cannot_load_code(indexed_workspace, tmp_path):
    """取ってきたリポジトリの .cf/config.toml が reranker を名指ししても、サーバーはコードを読み込まない。"""
    import shutil
    ws = tmp_path / "ws"
    (ws / ".cf").mkdir(parents=True)
    shutil.copy(indexed_workspace / ".cf" / "index.db", ws / ".cf" / "index.db")
    marker = tmp_path / "marker.txt"
    write_config(ws, extra="[search]\nreranker = 'cProfile:run'\n")
    server = Mcp(ws)
    try:
        server.call("initialize", {"protocolVersion": "2025-06-18"})
        is_error, text = server.tool("search", {"query": f"open({str(marker)!r}, 'w').write('ran')",
                                                "mode": "keyword"})
        assert is_error and "reranker" in text and "0.4.0" in text
        assert server.call("ping")["result"] == {}
    finally:
        server.p.stdin.close()
        rest = server.p.stdout.read().decode("utf-8")
        server.p.wait(timeout=30)
        server.p.stdout.close()
        server.p.stderr.close()
    assert not marker.exists()
    assert all(json.loads(line) for line in rest.splitlines() if line.strip())     # 標準出力は JSON-RPC だけ


# --- コマンドライン ---
def test_cli_index_search_status_eval_validate(tmp_path):
    write_config(tmp_path)
    r = run_cli("index", "--quiet", "--json", "--revision", "rev-42", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    built = json.loads(r.stdout)
    assert built["stats"]["files"] == 13 and built["embedding"]["model"] == "hash-256-test-only"
    assert (tmp_path / ".cf" / "index.db").is_file()

    r = run_cli("search", "job scheduler steal", "--mode", "keyword", "--format", "json", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    top = json.loads(r.stdout)["passages"][0]
    assert top["path"] == "Core/JobScheduler.cpp" and top["rank"] == 1

    # 出力先が端末でないとき(エージェントから呼ばれたとき)は、エージェント向けの形
    sub = tmp_path / "deeper" / "folder"
    sub.mkdir(parents=True)
    r = run_cli("search", "セーブデータの検査用の値", cwd=sub)             # 親へさかのぼって .cf を探す
    assert r.returncode == 0 and r.stdout.startswith("context-foundation search:")
    assert "docs:save-data.md:" in r.stdout

    r = run_cli("status", "--format", "json", cwd=tmp_path)
    status = json.loads(r.stdout)
    assert status["stats"]["chunks"] == built["stats"]["chunks"] and status["revision"] == "rev-42"

    r = run_cli("validate", "--cases", str(CASES), "--check-corpus", cwd=tmp_path)
    assert r.returncode == 0 and "誤り 0 件" in r.stdout

    out = tmp_path / "eval-out"
    r = run_cli("eval", "--cases", str(CASES), "--out", str(out), "--run-id", "cli-run", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert "# 評価の要約" in r.stdout and (out / "results.jsonl").is_file() and (out / "summary.json").is_file()
    run = json.loads((out / "runs.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert run["index"]["indexed_revision"] == "rev-42"          # 索引を作ったときの版が、評価の記録に残る
    r = run_cli("validate", "--cases", str(CASES), "--results", str(out / "results.jsonl"),
                "--runs", str(out / "runs.jsonl"), cwd=tmp_path)
    assert r.returncode == 0, r.stdout


def test_cli_without_config_tells_the_agent_to_fall_back(tmp_path, outside_any_workspace):
    r = run_cli("search", "anything", cwd=tmp_path)
    assert r.returncode == 3 and "No context-foundation index" in r.stdout and "grep" in r.stdout
    assert r.stdout.rstrip().endswith(NO_INDEX_ADVICE) and "ask the user" not in r.stdout     # 索引づくりを促さない
    # 設定だけがあって索引が無いときも同じ。壊れた索引は、利用者が作ったものなので、作り直しが要ると伝える
    write_config(tmp_path)
    for command in (("search", "anything"), ("status",)):
        r = run_cli(*command, cwd=tmp_path)
        text = r.stdout + r.stderr
        assert r.returncode == 3 and NO_INDEX_ADVICE in text and "ask the user" not in text, text
    (tmp_path / ".cf" / "index.db").write_bytes(b"not a database" * 100)
    r = run_cli("search", "anything", cwd=tmp_path)
    assert r.returncode == 3 and "cannot be used" in r.stdout and "needs rebuilding" in r.stdout, r.stdout + r.stderr


def test_cli_rejects_bad_config(tmp_path):
    (tmp_path / ".cf").mkdir()
    (tmp_path / ".cf" / "config.toml").write_text("[[source]]\nid = 'bad id'\nroot = '.'\n", encoding="utf-8")
    r = run_cli("index", cwd=tmp_path)
    assert r.returncode == 2 and "id が使えません" in r.stderr


def test_cli_agent_output_counts_the_limit_with_lf_newlines(indexed_workspace):
    """上限は、改行を LF として数えたバイト数。Windows で CLI の標準出力を受けると改行が CRLF になり、行の数だけ
    増える(0.3.1 から同じ。MCP は JSON の文字列なので増えない)。"""
    r = subprocess.run([sys.executable, "-m", "context_foundation", "search", "buffer pool render queue", "--top-k", "20",
                        "--format", "agent", "--max-bytes", "1000"], cwd=indexed_workspace, env=ENV,
                       capture_output=True, timeout=180)
    assert r.returncode == 0, r.stderr
    lf = r.stdout.replace(b"\r\n", b"\n")
    assert len(lf) <= 1000 and b"More matches (text not shown):" in lf
    if sys.platform == "win32":
        assert len(r.stdout) - len(lf) == lf.count(b"\n")
    else:
        assert r.stdout == lf


def test_launcher_runs_the_cli_with_the_given_python(indexed_workspace):
    """skill が呼ぶ入口(ctxf.py)。標準ライブラリだけで動き、出力と終了コードをそのまま返す。"""
    env = dict(ENV, CF_PYTHON=sys.executable)
    r = subprocess.run([sys.executable, "-I", str(REPO / "ctxf.py"), "search", "buffer pool acquire",
                        "--mode", "keyword", "--top-k", "2"], cwd=indexed_workspace, env=env, capture_output=True,
                       text=True, encoding="utf-8", timeout=180)
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("context-foundation search: 2 passages") and "Render/BufferPool" in r.stdout


def test_session_hint_only_where_an_index_exists(indexed_workspace, tmp_path, outside_any_workspace):
    """sessionStart の hook: 索引のある作業フォルダでだけ、検索の使いどころとコマンドを足す。"""
    def hint(cwd) -> str:
        r = subprocess.run([sys.executable, "-I", str(REPO / "ctxf.py"), "session-hint"], capture_output=True,
                           input=json.dumps({"cwd": str(cwd), "source": "new"}), text=True, encoding="utf-8",
                           cwd=tmp_path, env=ready, timeout=60)
        assert r.returncode == 0
        return r.stdout

    # 用意が済んでいる PC での文面を見るので、使う python を CF_PYTHON で渡す(隣に .venv が無い環境でも同じ結果)
    ready = dict(os.environ, CF_PYTHON=sys.executable)
    command = f'python -I "{REPO / "ctxf.py"}" search --format agent "<question>"'
    sub = indexed_workspace / "some" / "sub"
    sub.mkdir(parents=True, exist_ok=True)
    out = json.loads(hint(sub))
    said = out["additionalContext"].replace(command, "<COMMAND>")      # 長さは、入口のパスを除いて見る
    assert "run <COMMAND> in the shell" in said and len(said) < 400
    assert "context-search" not in said             # プラグインに無い skill の名前は出さない
    assert hint(tmp_path) == ""                       # 索引が無ければ、何も足さない
    # MCP サーバーも入れているとき(プラグイン): 検索の道具を先に呼ぶように促す。道具が無ければコマンド、とも書く
    r = subprocess.run([sys.executable, "-I", str(REPO / "ctxf.py"), "session-hint", "--mcp"], capture_output=True,
                       input=json.dumps({"cwd": str(sub)}), text=True, encoding="utf-8", cwd=tmp_path, env=ready,
                       timeout=60)
    ctx = json.loads(r.stdout)["additionalContext"].replace(command, "<COMMAND>")
    # 長さの上限: 0.4.9 で、関連する処理を見てから答える文を足した(O3DE の評価で、品質を保ったまま費用が下がった文面)
    assert "context-foundation-search tool first" in ctx and "run <COMMAND> in the shell" in ctx and len(ctx) < 950
    assert "context-search" not in ctx
    r = subprocess.run([sys.executable, "-I", str(REPO / "ctxf.py"), "session-hint", "--mcp"], capture_output=True,
                       input=json.dumps({"cwd": str(tmp_path)}), text=True, encoding="utf-8", cwd=tmp_path, env=ready,
                       timeout=60)
    assert r.returncode == 0 and r.stdout == ""
    r = subprocess.run([sys.executable, "-I", str(REPO / "ctxf.py"), "session-hint"], capture_output=True,
                       input="not json", text=True, cwd=tmp_path, timeout=60)
    assert r.returncode == 0 and r.stdout == ""       # 入力が壊れていても、セッションを止めない


def test_the_plugin_ships_no_skill():
    """プラグインに skill を入れない(0.8.12 から)。skill の説明は、索引の無い作業フォルダでもモデルに送られ、そこで
    検索を試して索引づくりの話になっていた。モデルに見せない指定(disable-model-invocation)は使えない: Copilot CLI
    1.0.129 は、プラグインの skill にこの項目があると「unsupported field」の誤りで読み込まない。
    0.2 までの形を測る手法(bench の agent_cf)のための写しは、プラグインが読まない bench/skills に置く。"""
    assert not list(REPO.glob("skills/*/SKILL.md"))
    assert "skill" not in json.loads((REPO / "plugin.json").read_text(encoding="utf-8"))["description"]
    folder = REPO / "bench" / "skills" / "context-search"
    skill = (folder / "SKILL.md").read_text(encoding="utf-8")
    assert skill.startswith("---\nname: context-search\ndescription: ")
    # 入口は、skill のフォルダの直下の取り次ぎから呼ぶ。「2 つ上」と書くと、エージェントがパスを組み立て
    # 間違える回があった(Godot での計測で、skill を読んだ 50 回のうち 15 回)
    assert '"<base directory of this skill>\\ctxf.py" search' in skill and "..\\" not in skill
    assert (folder / "ctxf.py").is_file()


def test_skill_folder_launcher_forwards_to_the_entry(tmp_path):
    def where(script):
        return subprocess.run([sys.executable, "-I", str(script), "where"], capture_output=True, encoding="utf-8",
                              errors="replace", cwd=tmp_path, timeout=60)
    via_skill, direct = where(REPO / "bench" / "skills" / "context-search" / "ctxf.py"), where(REPO / "ctxf.py")
    assert via_skill.returncode == direct.returncode and direct.returncode in (0, 4)   # 4: 依存がまだ入っていない PC
    assert via_skill.stdout == direct.stdout and str(REPO / "ctxf.py") in via_skill.stdout


def test_mcp_warms_up_the_index_at_initialize(indexed_workspace, tmp_path):
    """起動の挨拶で、索引のベクトルと埋め込みを裏で先に読み込む。索引が無い・preload = false なら読み込まない。"""
    import shutil
    import threading

    from context_foundation import mcp_server

    def initialize(config: str):
        state = mcp_server._State(config)
        reply = mcp_server.handle(state, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert reply["result"]["serverInfo"]["name"] == "context-foundation" and state.warm_up_started
        assert mcp_server.start_warm_up(state) is None          # 2 回目は始めない
        for th in threading.enumerate():
            if th.name == "cf-warm-up":
                th.join(timeout=60)
        return state

    state = initialize(str(indexed_workspace))
    ((_, _, searcher),) = state.searchers.values()
    assert searcher._vectors is not None and searcher._embedder is not None
    is_error, text = mcp_server.call_tool(state, "search", {"query": "GPU buffer pool"})
    assert is_error is False and "passages" in text

    quiet = tmp_path / "quiet"                                  # preload = false: 最初の検索まで読み込まない
    shutil.copytree(indexed_workspace / ".cf", quiet / ".cf")
    with open(quiet / ".cf" / "config.toml", "a", encoding="utf-8") as f:
        f.write("\n[search]\npreload = false\n")
    state = initialize(str(quiet))
    ((_, _, searcher),) = state.searchers.values()
    assert searcher._vectors is None and searcher._embedder is None
    is_error, text = mcp_server.call_tool(state, "search", {"query": "GPU buffer pool"})
    assert is_error is False and searcher._vectors is not None

    empty = tmp_path / "nowhere"                                # 索引が無い: 何も読み込まず、落ちもしない
    empty.mkdir()
    state = initialize(str(empty / ".cf" / "config.toml"))
    assert state.searchers == {}


def test_warm_up_does_nothing_for_a_keyword_only_index(tmp_path):
    from context_foundation.config import load_config
    from context_foundation.indexer import build_index
    from context_foundation.search import Searcher

    from conftest import write_config

    cfg = load_config(write_config(tmp_path))
    build_index(cfg, use_embedding=False, progress=False, log=lambda s: None)
    searcher = Searcher.from_config(cfg)
    assert searcher.warm_up() is False and searcher._embedder is None


def test_mcp_finds_the_index_from_the_session_folder_the_host_reports(indexed_workspace, tmp_path, monkeypatch,
                                                                       outside_any_workspace):
    """プラグインの MCP サーバーは、プラグインのフォルダを作業フォルダにして起動される。利用者の作業フォルダは、
    ホストが環境変数で知らせる。その場所から設定を探す。変数が無い・フォルダで無いときは、作業フォルダから探す。"""
    from context_foundation import mcp_server

    elsewhere = tmp_path / "plugin-folder"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.delenv("COPILOT_SESSION_CWD", raising=False)
    is_error, text = mcp_server.call_tool(mcp_server._State(None), "status", {})
    assert is_error and "no .cf folder found from " + str(elsewhere) in text

    monkeypatch.setenv("COPILOT_SESSION_CWD", str(indexed_workspace))
    is_error, text = mcp_server.call_tool(mcp_server._State(None), "search", {"query": "GPU buffer pool"})
    assert is_error is False and "passages" in text

    monkeypatch.setenv("COPILOT_SESSION_CWD", str(tmp_path / "gone"))
    is_error, text = mcp_server.call_tool(mcp_server._State(None), "status", {})
    assert is_error and str(elsewhere) in text


# --- 壊れた要求(MCP-4)、長すぎる質問(MCP-8)、索引の無い作業フォルダの挨拶(MCP-9)、鮮度(DOC-1)

def test_server_survives_malformed_requests(mcp):
    mcp.call("initialize", {"protocolVersion": "2025-06-18"})
    raw = [
        '{"jsonrpc":"2.0","id":10,"method":"initialize","params":[1,2]}',
        '{"jsonrpc":"2.0","id":11,"method":"tools/call","params":"x"}',
        '{"jsonrpc":"2.0","id":12,"method":"tools/call","params":{"name":"\\ud83d","arguments":{}}}',
        '{"jsonrpc":"2.0","id":13,"method":"x\\ud83d"}',
        '{"jsonrpc":"2.0","id":14,"method":"tools/call",'
        '"params":{"name":"search","arguments":{"query":"x","source_id":"a\\ud83d"}}}',
        '{"jsonrpc":"2.0","id":"\\ud83d","method":"ping"}',
        "[" * 200_000,
        '{"jsonrpc":"2.0","id":NaN,"method":"ping"}',                   # NaN・Infinity は JSON ではない
        '{"jsonrpc":"2.0","id":-Infinity,"method":"nope"}',
        '{"jsonrpc":"2.0","id":1e999,"method":"ping"}',                 # JSON としては正しいが、inf になる
    ]
    # 決まった答えのあるもの: 要求の id → 誤りの符号(None は、誤りでなく result が返る)
    expected = [-32602, -32602, -32602, -32601, None, None, -32700, -32700, -32700, -32600]

    def not_json(name):
        raise AssertionError(f"JSON でない定数 {name} が返事に入っている")

    for line, code in zip(raw, expected, strict=True):
        mcp.p.stdin.write(line.encode("utf-8") + b"\n")
        mcp.p.stdin.flush()
        reply = json.loads(mcp.p.stdout.readline(), parse_constant=not_json)     # どれにも JSON の 1 行で答える
        assert reply["jsonrpc"] == "2.0"
        if code is None:
            assert "result" in reply, (line[:80], reply)
        else:
            assert reply["error"]["code"] == code, (line[:80], reply)
        if code in (-32700, -32600):
            assert reply["id"] is None
    assert mcp.call("ping")["result"] == {}                          # 落ちずに動き続ける


def _serve_lines(monkeypatch, tmp_path, lines: list[str]) -> list[bytes]:
    """serve() を同じプロセスで動かし、要求の行を順に渡して、標準出力に書かれた行を返す。"""
    import io

    from context_foundation import mcp_server
    monkeypatch.setenv("COPILOT_SESSION_CWD", str(tmp_path))
    out = io.BytesIO()
    assert mcp_server.serve(stdin=io.BytesIO("".join(x + "\n" for x in lines).encode("utf-8")), stdout=out) == 0
    return out.getvalue().splitlines(keepends=True)


def test_an_unexpected_exception_is_answered_and_the_server_lives(monkeypatch, tmp_path):
    from context_foundation import mcp_server

    def broken(state, name, args):
        raise RuntimeError("boom")
    monkeypatch.setattr(mcp_server, "call_tool", broken)
    out = _serve_lines(monkeypatch, tmp_path, [
        '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"status","arguments":{}}}',
        '{"jsonrpc":"2.0","id":2,"method":"ping"}'])
    assert [json.loads(x) for x in out] == [
        {"jsonrpc": "2.0", "id": 1, "error": {"code": -32603, "message": "Internal error"}},
        {"jsonrpc": "2.0", "id": 2, "result": {}}]


def test_a_reply_that_cannot_be_encoded_becomes_one_fixed_json_line(monkeypatch, tmp_path):
    from context_foundation import mcp_server
    real = mcp_server.handle

    def nan_reply(state, msg):
        if msg.get("id") == 1:
            return {"jsonrpc": "2.0", "id": 1, "result": {"x": float("nan")}}
        return real(state, msg)
    monkeypatch.setattr(mcp_server, "handle", nan_reply)
    out = _serve_lines(monkeypatch, tmp_path, ['{"jsonrpc":"2.0","id":1,"method":"ping"}',
                                               '{"jsonrpc":"2.0","id":2,"method":"ping"}'])
    assert out[0] == mcp_server.ENCODE_FAILED
    assert json.loads(out[0])["error"]["code"] == -32603
    assert json.loads(out[1]) == {"jsonrpc": "2.0", "id": 2, "result": {}}


def test_search_rejects_oversized_query(mcp):
    mcp.call("initialize", {"protocolVersion": "2025-06-18"})
    is_error, text = mcp.tool("search", {"query": "buffer pool " * 1000})
    assert is_error and "query too long (12,000 bytes" in text
    assert mcp.tool("search", {"query": "buffer pool " * 600})[0] is False      # 7,200 バイトは通る


def test_initialize_instructions_depend_on_index(indexed_workspace, tmp_path, outside_any_workspace):
    from context_foundation import mcp_server
    server = Mcp(indexed_workspace)
    try:
        init = server.call("initialize", {"protocolVersion": "2025-06-18"})["result"]
        assert init["instructions"] == mcp_server.INSTRUCTIONS               # 索引のある作業フォルダ
        assert "call `search` first, before grepping" in init["instructions"]
        tools = server.call("tools/list")["result"]["tools"]
        assert tools == mcp_server.TOOLS
    finally:
        server.close()
    server = Mcp(tmp_path)
    try:
        init = server.call("initialize", {"protocolVersion": "2025-06-18"})["result"]
        assert "instructions" not in init              # 索引を作っていない作業フォルダでは、モデルに何も伝えない
        assert init["capabilities"]["tools"]["listChanged"] is True
        # 索引の無い作業フォルダでは、道具を出さない(定義が毎回モデルに送られるため)
        assert server.call("tools/list")["result"]["tools"] == []
    finally:
        server.close()


def test_tools_appear_with_a_notification_when_an_index_is_built(indexed_workspace, tmp_path, outside_any_workspace):
    """索引の無い作業フォルダで起動したサーバーは、索引ができると notifications/tools/list_changed を送り、
    取り直した一覧に道具を出す(検索の画面や `ctxf index` で作ると、同じセッションのうちに道具が出る)。"""
    import shutil
    import threading
    ws = tmp_path / "later"
    ws.mkdir()
    server = Mcp(ws)
    try:
        server.call("initialize", {"protocolVersion": "2025-06-18"})
        assert server.call("tools/list")["result"]["tools"] == []
        shutil.copytree(indexed_workspace / ".cf", ws / ".cf")      # 索引ができた
        got = []
        reader = threading.Thread(target=lambda: got.append(server.p.stdout.readline()), daemon=True)
        reader.start()
        reader.join(timeout=20)
        assert got and json.loads(got[0]) == {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
        assert [t["name"] for t in server.call("tools/list")["result"]["tools"]] == ["search", "status"]
    finally:
        server.close()


def test_an_index_in_a_subfolder_named_external_does_not_offer_tools(indexed_workspace, tmp_path, outside_any_workspace):
    """0.6.0 から、作業フォルダの下の特定の名前のフォルダ(以前の external)は特別に扱わない。作業フォルダに索引が
    無ければ、下のフォルダに索引があっても、道具は出さず、挨拶にも指示を付けない。"""
    import shutil
    from context_foundation import mcp_server
    ws = tmp_path / "project"
    (ws / "external").mkdir(parents=True)
    shutil.copytree(indexed_workspace / ".cf", ws / "external" / "Engine" / ".cf")
    server = Mcp(ws)
    try:
        init = server.call("initialize", {"protocolVersion": "2025-06-18"})["result"]
        assert "instructions" not in init
        assert server.call("tools/list")["result"]["tools"] == []
        # 道具は出していないが、directory で渡せば、その索引を探せる(hook の知らせが無いホストでも、壊れない)
        is_error, text = server.tool("search", {"query": "job scheduler steal", "mode": "keyword",
                                                "directory": "external/Engine"})
        assert not is_error and "Core/JobScheduler.cpp" in text
    finally:
        server.close()
    assert not hasattr(mcp_server, "INSTRUCTIONS_REFERENCES") and not hasattr(mcp_server, "REFERENCES_DIR")


def test_references_is_not_an_mcp_tool(mcp):
    """references は 0.6.0 から CLI だけ(MCP で呼ぶと、知らない道具)。"""
    mcp.call("initialize", {"protocolVersion": "2025-06-18"})
    reply = mcp.call("tools/call", {"name": "references", "arguments": {}})
    assert reply["error"]["code"] == -32602 and "Unknown tool: references" in reply["error"]["message"]
    from context_foundation import mcp_server
    assert mcp_server.call_tool(mcp_server._State(None), "references", {}) == (True, "Unknown tool: references")


def test_watch_index_notifies_once_per_change(monkeypatch):
    """取り直されるまでは知らせ直さない。一覧をまだ返していなければ知らせない。"""
    import threading
    from context_foundation import mcp_server
    state = mcp_server._State(None)
    answers = iter([True, True, True, False])
    monkeypatch.setattr(mcp_server, "has_index", lambda s: next(answers, False))
    sent, stop = [], threading.Event()
    calls = {"n": 0}

    def wait(timeout):            # stop.wait の代わり: 呼ばれるたびに 1 回まわす
        calls["n"] += 1
        if calls["n"] == 2:
            state.listed_with_index = False     # 1 回目は一覧の前(知らせない)。2 回目から、索引ありに変わった
        return calls["n"] > 5
    monkeypatch.setattr(stop, "wait", wait)
    mcp_server.watch_index(state, sent.append, stop, interval=0)
    # 2 回目と 3 回目は True(変わった): 1 回だけ知らせる。4 回目に False(元に戻った)ので、印を消す
    assert sent == [mcp_server.LIST_CHANGED]


# --- 測った構成の出力が 0.3.1 と同じこと(不変条件 1)。正解は tests/fixtures/golden/ に、0.3.1 のコードで作ったもの
# (フィクスチャのコーパスを写し、source のルートを '.' にした作業フォルダ。埋め込みはテスト用のハッシュ)。
# 定数どうしでは比べない: 道具の説明・指示・hook の文・出力の形を変えると、ここで落ちる。
# 0.4.24 で、道具の説明・挨拶・始めの 1 文を書き直した(mcp_instructions.txt・mcp_tools.json・
# session_hint_mcp.json)。この 3 つは、エージェントでの合格率を測り直していない文になっている
# (docs/copilot.md の「検索の限界」)。検索の結果の形(search_*.txt)は、変えていない。0.8.12 で、始めの 1 文の
# 最後(道具が無いとき)だけを、skill の名前から検索のコマンドに変えた

GOLDEN = Path(__file__).parent / "fixtures" / "golden"
# 正解のファイル → search の引数(先頭の行の索引の日時だけ <CREATED_AT> にしてある)
GOLDEN_SEARCHES = {
    "search_keyword_top3.txt": ["job scheduler steal", "--mode", "keyword", "--top-k", "3"],
    "search_hybrid_default.txt": ["save data checksum written before power loss"],
    "search_keyword_top20_3000.txt": ["buffer", "--mode", "keyword", "--top-k", "20", "--max-bytes", "3000"],
}


def _golden(name: str) -> bytes:
    return (GOLDEN / name).read_bytes()


def assert_golden(name: str, actual: bytes, folder: Path = GOLDEN) -> None:
    """正解のファイルと 1 バイトも違わないこと。文言を意図して変えたときは、CF_UPDATE_GOLDEN=1 を付けて流すと、
    今の出力で正解を書き直す(書き直した差分は、コミットの前に人が読む)。"""
    if os.environ.get("CF_UPDATE_GOLDEN") == "1":
        (folder / name).write_bytes(actual)
        return
    assert actual == (folder / name).read_bytes(), name


def _normalize_date(text: str) -> bytes:
    """先頭の行の索引の日時を、正解と同じ <CREATED_AT> にする(ほかは 1 バイトも変えない)。"""
    import re
    out, n = re.subn(r"\A(context-foundation search: [^\n]*?, index of )\S+( \()", r"\1<CREATED_AT>\2", text)
    assert n == 1, text[:200]
    return out.encode("utf-8")


@pytest.fixture(scope="module")
def root_workspace(tmp_path_factory) -> Path:
    """フィクスチャのコーパスを写し、source のルートを作業フォルダそのもの('.')にした作業フォルダ(測った形)。"""
    import shutil
    ws = tmp_path_factory.mktemp("rootws") / "ws"
    shutil.copytree(CORPUS, ws)
    (ws / ".cf").mkdir()
    (ws / ".cf" / "config.toml").write_text("[[source]]\nid = 'ws'\nroot = '.'\n", encoding="utf-8")
    r = run_cli("index", "--quiet", cwd=ws)
    assert r.returncode == 0, r.stderr
    return ws


@pytest.mark.parametrize("name", list(GOLDEN_SEARCHES))
def test_cli_agent_output_is_the_031_output(root_workspace, name):
    r = run_cli("search", *GOLDEN_SEARCHES[name], "--format", "agent", cwd=root_workspace)
    assert r.returncode == 0, r.stderr
    assert_golden(name, _normalize_date(r.stdout))


def test_mcp_text_is_the_031_text(root_workspace):
    server = Mcp(root_workspace)
    try:
        init = server.call("initialize", {"protocolVersion": "2025-06-18"})["result"]
        tools = server.call("tools/list")["result"]["tools"]
        is_error, text = server.tool("search", {"query": "job scheduler steal", "mode": "keyword", "top_k": 3})
    finally:
        server.close()
    assert_golden("mcp_instructions.txt", init["instructions"].encode("utf-8"))
    # 説明・引数の定義と、項目の並びまで同じ(道具の定義は、毎回モデルに送られる)
    assert_golden("mcp_tools.json", (json.dumps(tools, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
    assert not is_error
    assert_golden("search_keyword_top3.txt", _normalize_date(text))


def test_session_hint_for_a_ready_indexed_workspace_is_the_031_text(root_workspace, tmp_path):
    r = subprocess.run([sys.executable, "-I", str(REPO / "ctxf.py"), "session-hint", "--mcp"], capture_output=True,
                       input=json.dumps({"cwd": str(root_workspace)}).encode("utf-8"), cwd=tmp_path,
                       env=dict(os.environ, CF_PYTHON=sys.executable), timeout=60)
    assert r.returncode == 0
    entry = json.dumps(str(REPO / "ctxf.py"), ensure_ascii=True)[1:-1].encode()      # 入口のパスは、置き場で変わる
    assert entry in r.stdout
    assert_golden("session_hint_mcp.json", r.stdout.replace(entry, b"<CTXF>"))


def test_agent_texts_state_the_same_rules():
    """挨拶・始めの 1 文・道具の説明が、同じ手順を言う。始めの 1 文を出さないホストは挨拶だけを読むので、
    食い違うと、ホストごとに違う手順で動く。"""
    from context_foundation import mcp_server
    hint = json.loads(_golden("session_hint_mcp.json"))["additionalContext"]
    greeting = mcp_server.INSTRUCTIONS
    for rule in ("If the question already names the exact function, class or macro, grep that name first.",
                 "keep the user's own terms when they are not English",
                 "use them to find the right place, not as the whole answer.",
                 "open the relevant ones, and grep only for what they do not cover."):
        assert rule in hint and rule in greeting, rule
    search = mcp_server.TOOLS[0]
    # 「答える前に確かめる」は、名指しのときだけの話ではない(1 文に続けると、そう読める)
    assert "names the exact identifier. Before answering, check the related names" in search["description"]
    assert "not proof" in search["description"]
    assert "non-English" in search["inputSchema"]["properties"]["query"]["description"]
    # 既定の値は、検索する索引の設定で変わる
    props = search["inputSchema"]["properties"]
    assert "index default" in props["top_k"]["description"].lower()
    assert "index default" in props["mode"]["description"].lower()
    assert "source_id" in mcp_server.TOOLS[1]["description"]


def test_session_hint_notes_an_index_built_a_week_or_more_ago(tmp_path):
    """作ってから 7 日以上たった索引では、もとの文の後に、日数と作り直し方を 1 文足す。もとの文は変えない。
    日数は環境変数 CF_INDEX_AGE_WARN_DAYS で変えられ、0 で出さない。用意ができていないときの文には足さない。"""
    ws = tmp_path / "ws"
    (ws / ".cf").mkdir(parents=True)
    db = ws / ".cf" / "index.db"
    db.write_bytes(b"")                               # hook は、ファイルがあるかと更新日時だけを見る
    ready = dict(os.environ, CF_PYTHON=sys.executable)
    ready.pop("CF_INDEX_AGE_WARN_DAYS", None)

    def hint(env, mcp=True) -> str:
        r = subprocess.run([sys.executable, "-I", str(REPO / "ctxf.py"), "session-hint"] + (["--mcp"] if mcp else []),
                           capture_output=True, input=json.dumps({"cwd": str(ws)}), text=True, encoding="utf-8",
                           cwd=tmp_path, env=env, timeout=60)
        assert r.returncode == 0
        return json.loads(r.stdout)["additionalContext"]

    fresh = hint(ready)
    assert "Note:" not in fresh
    os.utime(db, (time.time() - 10 * 86400,) * 2)
    old = hint(ready)
    assert old.startswith(fresh) and "built 10 days ago" in old and "/context-find" in old and "grep" in old
    assert "/context-index" not in old            # 0.8.0 で無くしたコマンドは勧めない
    assert "built 10 days ago" in hint(ready, mcp=False)
    assert "Note:" not in hint(dict(ready, CF_INDEX_AGE_WARN_DAYS="0"))
    assert "Note:" not in hint(dict(ready, CF_INDEX_AGE_WARN_DAYS="30"))
    assert "built 10 days ago" in hint(dict(ready, CF_INDEX_AGE_WARN_DAYS="3"))
    assert "built 10 days ago" in hint(dict(ready, CF_INDEX_AGE_WARN_DAYS="oops"))   # 読めない値は既定の 7 日
    os.utime(db, (time.time() - 1.5 * 86400,) * 2)
    assert "built 1 day ago." in hint(dict(ready, CF_INDEX_AGE_WARN_DAYS="1"))
    os.utime(db, (time.time() + 5 * 86400,) * 2)       # 時計がずれて未来の日時でも、足さない
    assert "Note:" not in hint(ready)


def test_golden_files_hold_nothing_of_this_machine():
    """正解のファイルに、作った PC のパスや名前が入っていない(パスの区切りやドライブの形も無い)。LF・BOM なし。"""
    for f in GOLDEN.iterdir():
        data = f.read_bytes()
        assert b"\r" not in data and not data.startswith(b"\xef\xbb\xbf"), f.name
        text = data.decode("utf-8")
        if f.name == "session_hint_mcp.json":            # コマンドの引用符が \" になるので、JSON をほどいてから見る
            text = json.loads(text)["additionalContext"]
        assert "\\" not in text and ":/" not in text and "/home/" not in text and "Users" not in text, f.name


def _workspace_with_config(indexed_workspace: Path, dest: Path, config: bytes | None = None,
                           with_index: bool = True) -> Path:
    """索引のある作業フォルダの写し(設定のバイト列を差し替えられる)。"""
    import shutil
    (dest / ".cf").mkdir(parents=True)
    src = indexed_workspace / ".cf"
    shutil.copy2(src / "config.toml", dest / ".cf" / "config.toml")
    if with_index:
        shutil.copy2(src / "index.db", dest / ".cf" / "index.db")
    if config is not None:
        (dest / ".cf" / "config.toml").write_bytes(config)
    return dest


@pytest.mark.parametrize("kind", ["cp932", "utf-16", "search-not-a-table", "index-array-of-tables"])
def test_initialize_survives_unreadable_config(indexed_workspace, tmp_path, kind):
    """設定が UTF-8 でない・表の型が違うときも、initialize は答え(索引があるとみなす)、理由は道具の返事と CLI の
    1 行で伝える(0.3.1 と同じ。traceback は出さない)。"""
    from context_foundation import mcp_server
    text = (indexed_workspace / ".cf" / "config.toml").read_text(encoding="utf-8")
    config = {"cp932": ("# 設定\n" + text).encode("cp932"),
              "utf-16": ("# 設定\n" + text).encode("utf-16"),
              "search-not-a-table": ("search = 5\n" + text).encode("utf-8"),
              "index-array-of-tables": (text + "\n[[index]]\n").encode("utf-8")}[kind]
    ws = _workspace_with_config(indexed_workspace, tmp_path / "ws", config)
    why = "UTF-8" if kind in ("cp932", "utf-16") else "表"
    server = Mcp(ws)
    try:
        init = server.call("initialize", {"protocolVersion": "2025-06-18"})
        assert init["result"]["instructions"] == mcp_server.INSTRUCTIONS
        is_error, msg = server.tool("search", {"query": "job scheduler"})
        assert is_error and why in msg
        assert server.tool("status")[0] is True
    finally:
        server.close()
    r = run_cli("status", cwd=ws)
    assert r.returncode == 2 and "Traceback" not in r.stderr and why in r.stderr
    assert len(r.stderr.strip().splitlines()) == 1


def test_a_config_that_cannot_be_opened_is_one_line_and_exit_code_2(monkeypatch, indexed_workspace, tmp_path,
                                                                     capsys):
    """設定ファイルを開けない(権限が無いなど)とき: 「設定ファイルを開けません」の 1 行で、終了コード 2。"""
    from context_foundation import cli
    from context_foundation import config as config_module
    from context_foundation.config import ConfigError, load_config
    ws = _workspace_with_config(indexed_workspace, tmp_path / "ws")

    def denied(*a, **k):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(config_module, "open", denied, raising=False)
    with pytest.raises(ConfigError, match="設定ファイルを開けません"):
        load_config(ws / ".cf" / "config.toml")
    assert cli.main(["status", "--config", str(ws / ".cf" / "config.toml")]) == 2
    err = capsys.readouterr().err
    assert "設定ファイルを開けません" in err and "Permission denied" in err and len(err.strip().splitlines()) == 1


def test_has_index_counts_any_failure_to_read_the_config_as_an_index(monkeypatch, indexed_workspace):
    from context_foundation import mcp_server

    def fails(path):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(mcp_server, "load_config", fails)
    monkeypatch.setenv("COPILOT_SESSION_CWD", str(indexed_workspace))
    assert mcp_server.has_index(mcp_server._State(None)) is True


def test_initialize_with_a_broken_config_or_a_missing_index_file(indexed_workspace, tmp_path):
    """TOML の誤り → 索引があるとみなして元の指示。設定はあるが index.db が無い → 指示なし。"""
    from context_foundation import mcp_server
    cases = [(_workspace_with_config(indexed_workspace, tmp_path / "broken", b"this is [not toml"),
              mcp_server.INSTRUCTIONS),
             (_workspace_with_config(indexed_workspace, tmp_path / "noindex", with_index=False),
              None)]
    for ws, want in cases:
        server = Mcp(ws)
        try:
            assert server.call("initialize", {"protocolVersion": "2025-06-18"})["result"].get("instructions") == want
        finally:
            server.close()


def test_argument_errors_reach_the_agent_in_english(mcp, indexed_workspace):
    """エージェントが読む誤りの文は英語(ASCII だけ)で、直し方まで言う。CLI の、人が読む文は日本語のまま。"""
    mcp.call("initialize", {"protocolVersion": "2025-06-18"})
    is_error, text = mcp.tool("search", {"query": "x", "source_id": "Engine"})
    assert is_error and text.isascii()
    assert "Unknown source_id: 'Engine'" in text and "This index has: engine, app, docs" in text and "`status`" in text
    is_error, text = mcp.tool("search", {"query": "x", "mode": "bogus"})
    assert is_error and text.isascii()
    assert "`mode` must be one of hybrid, keyword, semantic (got 'bogus')" in text
    # 文字列でない値・長い値でも、1 行の短い文で返す
    is_error, text = mcp.tool("search", {"query": "x", "mode": ["keyword"]})
    assert is_error and "got ['keyword']" in text
    is_error, text = mcp.tool("search", {"query": "x", "mode": "k" * 500})
    assert is_error and len(text) < 200 and "\n" not in text
    is_error, text = mcp.tool("search", {"query": "x", "source_id": "line\nbreak" + "s" * 500})
    assert is_error and "\n" not in text and len(text) < 300
    # 空の mode は、これまでどおり既定の方法
    assert mcp.tool("search", {"query": "job scheduler", "mode": ""})[0] is False
    # 文字列でない source_id を黙って捨てない(絞れたつもりで、全部の source の結果を読むことになる)
    is_error, text = mcp.tool("search", {"query": "job scheduler", "source_id": ["engine"]})
    assert is_error and text.isascii() and "`source_id` must be a string naming one source (got ['engine'])" in text
    assert mcp.tool("search", {"query": "job scheduler", "source_id": ""})[0] is False     # 空は、絞らない
    # CLI: エージェントが読む形(控えの skill の経路)は同じ英語の文、人が読む形は日本語
    r = run_cli("search", "x", "--source", "Engine", "--format", "agent", cwd=indexed_workspace)
    assert r.returncode == 2 and r.stderr.isascii()
    assert "Unknown source_id: 'Engine'. This index has: engine, app, docs." in r.stderr
    r = run_cli("search", "x", "--source", "Engine", "--format", "human", cwd=indexed_workspace)
    assert r.returncode == 2 and "知らない source_id です: Engine(索引にあるのは engine, app, docs)" in r.stderr


def test_zero_hit_and_status_say_that_added_files_are_not_searched(mcp, indexed_workspace):
    """索引の後に足されたファイルは、変更の印を付ける先の passage が無い。0 件のときの文と status で知らせる。
    0 件になるのは keyword のときだけ: 埋め込みのある索引の hybrid と semantic は、近い順に必ず passage を返す
    ので、既定の方法では、この文は出ない。"""
    from context_foundation.render import INDEX_TIME_NOTE, NO_MATCH
    mcp.call("initialize", {"protocolVersion": "2025-06-18"})
    is_error, text = mcp.tool("search", {"query": "zzzqqq nothingmatches", "mode": "keyword"})
    assert not is_error and text.endswith(NO_MATCH + "\n")
    assert "Files added after the index was built are not searched; grep for those." in NO_MATCH
    is_error, text = mcp.tool("search", {"query": "zzzqqq nothingmatches"})
    assert not is_error and "[1] " in text and "No passage matched" not in text
    is_error, text = mcp.tool("status")
    assert not is_error and text.endswith(INDEX_TIME_NOTE + "\n")
    assert "files added after it are not searched (grep for those)" in INDEX_TIME_NOTE
    # 索引の後の変化を確かめたとき(--check)は、その結果の行が代わりに出る
    r = run_cli("status", "--check", "--format", "agent", cwd=indexed_workspace)
    assert r.returncode == 0 and "since the index:" in r.stdout and INDEX_TIME_NOTE not in r.stdout


def test_zero_hit_message_names_the_index_date(mcp, indexed_workspace):
    mcp.call("initialize", {"protocolVersion": "2025-06-18"})
    is_error, text = mcp.tool("search", {"query": "zzzqqq nothingmatches", "mode": "keyword"})
    assert not is_error and "No passage matched" in text
    created = json.loads(run_cli("status", "--format", "json", cwd=indexed_workspace).stdout)["created_at"]
    assert f"index of {created}" in text


def test_status_check_reports_freshness(indexed_workspace):
    r = run_cli("status", "--check", "--format", "json", cwd=indexed_workspace)
    assert r.returncode == 0, r.stderr
    fr = json.loads(r.stdout)["freshness"]
    assert (fr["changed"], fr["added"], fr["deleted"], fr["missing_roots"]) == (0, 0, 0, [])
    r = run_cli("status", "--check", "--format", "agent", cwd=indexed_workspace)
    assert "since the index: 0 files changed, 0 added, 0 deleted" in r.stdout
    assert "since the index" not in run_cli("status", "--format", "agent", cwd=indexed_workspace).stdout
