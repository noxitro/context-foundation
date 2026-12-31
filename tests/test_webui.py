"""人が使う検索の画面(`ctxf ui`、webui.py)。本物のサーバーを 0 番(空いている番号)で起こし、小さな索引に対して
HTTP で確かめる。エディターは起動しない(起動する関数を差し替え、渡された引数だけを見る)。"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from context_foundation import __version__
from context_foundation.config import NO_MEMORY_HUMAN, find_config, load_config
from context_foundation.embed import HashEmbedder
from context_foundation.search import Searcher
from context_foundation.webui import CSP, MAX_OPEN_BODY, UiServer, UiState, find_vscode

from conftest import write_config
from test_mcp_cli import ENV


# 開発機には、手元の HTTP の通信に割り込んで応答の CSP を書き換える道具(広告よけ・通信の検査)が入っていることが
# ある。そういう環境では、通信越しに CSP の一致を見ても、サーバーではなく道具の振る舞いを確かめることになる。
# そこで、通信越しに受け取った CSP がサーバーの組み立てたものと違うときは、通信越しの一致は見ない(ヘッダーの組み
# 立ては test_every_response_gets_the_same_safety_headers が、通信を通さずに必ず確かめる)。ただし、CSP が無い・
# 空の応答は、どの環境でも通さない
def csp_ok(headers) -> bool:
    value = headers.get("content-security-policy", "")
    if not value:
        return False
    return value == CSP or not CSP_ON_THE_WIRE


def _csp_on_the_wire() -> bool:
    """通信越しに受け取る CSP が、サーバーの組み立てたものと同じか(割り込む道具が無いか)。1 回だけ見る。"""
    import socket
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Probe(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Probe)
    th = threading.Thread(target=srv.handle_request, daemon=True)
    th.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        conn.request("GET", "/")
        got = conn.getresponse().getheader("Content-Security-Policy")
        conn.close()
        return got == CSP
    except (OSError, socket.timeout):
        return True
    finally:
        srv.server_close()


CSP_ON_THE_WIRE = _csp_on_the_wire()


def start(cfg, *, editor=("fake-code",), ui_dir=None, warm=True):
    launched: list[list[str]] = []
    state = UiState(cfg, editor=list(editor) if editor else None, launch=launched.append)
    server = UiServer(state, **({"ui_dir": ui_dir} if ui_dir else {}))
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
    if warm:
        state.start_warm_up().join(60)
    return SimpleNamespace(server=server, state=state, launched=launched, token=server.token, port=server.port)


def stop(ui):
    ui.server.shutdown()
    ui.server.server_close()


def request(ui, method, path, *, headers=None, body=None, host=None, token=False):
    """(状態, ヘッダーの dict(小文字の名前), 本文) を返す。Host は既定で 127.0.0.1:<port>。"""
    h = {"Host": host or f"127.0.0.1:{ui.port}"}
    if token:
        h["X-CF-Token"] = ui.token
    h.update(headers or {})
    conn = http.client.HTTPConnection("127.0.0.1", ui.port, timeout=30)
    try:
        conn.request(method, path, body=body, headers=h)
        r = conn.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        conn.close()


def api(ui, path, **kw):
    status, headers, body = request(ui, "GET", path, token=True, **kw)
    return status, json.loads(body.decode("utf-8")) if body else None


def post_open(ui, payload, *, ctype="application/json", raw=None):
    body = raw if raw is not None else json.dumps(payload).encode("utf-8")
    status, _, out = request(ui, "POST", "/api/open", token=True, body=body, headers={"Content-Type": ctype})
    return status, json.loads(out.decode("utf-8"))


@pytest.fixture
def ui(indexed_workspace):
    server = start(load_config(find_config(None, start=indexed_workspace)))
    yield server
    stop(server)


def test_the_page_needs_the_token_and_gets_it_filled_in(ui):
    for path in ("/", "/?t=", "/?t=wrong", f"/?t={ui.token}x"):
        status, headers, body = request(ui, "GET", path)
        assert status == 403 and "/context-find" in body.decode("utf-8") and "ctxf ui" in body.decode("utf-8")
        assert csp_ok(headers)
    status, headers, body = request(ui, "GET", f"/?t={ui.token}")
    text = body.decode("utf-8")
    assert status == 200 and headers["content-type"].startswith("text/html")
    assert f'<meta name="cf-token" content="{ui.token}">' in text and "__CF_TOKEN__" not in text
    # 作業フォルダの名前も、状態を読む前から上の段に出ているように入れて返す
    assert f'<h1 class="ws" id="ws" translate="no">{ui.state.workspace.name}</h1>' in text and "__CF_WS__" not in text
    assert csp_ok(headers) and "frame-ancestors" not in CSP
    assert headers["x-content-type-options"] == "nosniff" and headers["referrer-policy"] == "no-referrer"
    assert headers["cache-control"] == "no-store"
    assert not any(k.startswith("access-control-") for k in headers)
    status, headers, body = request(ui, "HEAD", f"/?t={ui.token}")
    assert status == 200 and body == b""


def test_the_workspace_name_in_the_page_is_escaped(tmp_path):
    ws = tmp_path / "a&b"
    ws.mkdir()
    server = start_empty(ws)
    try:
        status, _, body = request(server, "GET", f"/?t={server.token}")
        text = body.decode("utf-8")
        assert status == 200
        assert '<h1 class="ws" id="ws" translate="no">a&amp;b</h1>' in text and "__CF_WS__" not in text
    finally:
        stop(server)


def test_a_workspace_name_that_is_not_utf8_still_gets_the_page_and_the_status(tmp_path):
    """名前に UTF-8 にできない文字があっても、ページと状態は返る(つながりが切れない・500 にならない)。"""
    server = start_empty(tmp_path)
    name = "bad\udcffname"
    server.state._workspace_info = lambda: {"name": name, "path": str(tmp_path / name)}
    try:
        status, _, body = request(server, "GET", f"/?t={server.token}")
        assert status == 200
        assert '<h1 class="ws" id="ws" translate="no">bad?name</h1>' in body.decode("utf-8")
        # 状態は JSON の \uXXXX で返り、読むと同じ文字に戻る
        status, st = api(server, "/api/status")
        assert status == 200 and st["workspace"]["name"] == name and st["workspace"]["path"].endswith(name)
    finally:
        stop(server)


def test_a_workspace_at_a_drive_root_shows_the_root_as_its_name(tmp_path):
    """ドライブの根(名前が空)では、根のパスを名前として出す。"""
    server = start_empty(tmp_path)
    root = Path(tmp_path.anchor)
    server.state.workspace = root
    try:
        status, _, body = request(server, "GET", f"/?t={server.token}")
        assert status == 200 and root.name == ""
        assert f'<h1 class="ws" id="ws" translate="no">{str(root)}</h1>' in body.decode("utf-8")
    finally:
        stop(server)


def test_host_and_origin_must_be_this_server(ui):
    assert request(ui, "GET", f"/?t={ui.token}", host=f"localhost:{ui.port}")[0] == 200
    for host in ("evil.example", f"evil.example:{ui.port}", f"127.0.0.1:{ui.port + 1}", "127.0.0.1"):
        assert request(ui, "GET", f"/?t={ui.token}", host=host)[0] == 403, host
        assert request(ui, "GET", "/api/status", host=host, token=True)[0] == 403, host
    assert api(ui, "/api/status", headers={"Origin": f"http://127.0.0.1:{ui.port}"})[0] == 200
    assert api(ui, "/api/status", headers={"Origin": f"http://localhost:{ui.port}"})[0] == 200
    for origin in ("http://evil.example", "null", f"https://127.0.0.1:{ui.port}", f"http://127.0.0.1:{ui.port + 1}"):
        assert request(ui, "GET", "/api/status", token=True, headers={"Origin": origin})[0] == 403, origin
    status, _, _ = request(ui, "POST", "/api/open", token=True, body=b"{}",
                           headers={"Content-Type": "application/json", "Origin": "http://evil.example"})
    assert status == 403 and ui.launched == []


def test_the_api_needs_the_token_header(ui):
    for headers in ({}, {"X-CF-Token": "wrong"}, {"X-CF-Token": ""}):
        status, _, body = request(ui, "GET", "/api/status", headers=headers)
        assert status == 403 and json.loads(body)["error"]["code"] == "forbidden"
    status, _, _ = request(ui, "GET", f"/api/status?t={ui.token}")      # URL の token は API には効かない
    assert status == 403
    status, headers, body = request(ui, "GET", "/api/nothing", token=True)
    assert status == 404 and json.loads(body)["error"]["code"] == "not_found"
    assert headers["cache-control"] == "no-store" and csp_ok(headers)


def test_status_reports_the_index_and_what_can_be_used(ui, indexed_workspace):
    status, st = api(ui, "/api/status")
    assert status == 200
    assert st["version"] == __version__
    assert st["workspace"] == {"name": indexed_workspace.name, "path": str(indexed_workspace)}
    assert st["index"]["files"] == 13 and st["index"]["passages"] > 13
    assert st["index"]["embedding_model"] == "hash-256-test-only" and st["index"]["created_at"]
    assert [s["id"] for s in st["index"]["sources"]] == ["engine", "app", "docs"]
    assert all(Path(s["root"]).is_dir() and s["files"] > 0 for s in st["index"]["sources"])
    assert st["embedding"] == {"state": "ready", "reason": None}
    assert set(st["modes"]) == {"hybrid", "keyword", "semantic"} and st["default_mode"] == "hybrid"
    assert st["top_k"] == {"default": 20, "max": 50} and st["max_query_bytes"] == 8192
    assert st["editor"] == {"available": True, "name": "VS Code"}
    assert "auto_update" in st and "auto_update_text" in st


def wait_counted(state):
    """索引の古さを裏で数え終えるまで待つ。数えている間は索引を開いているので、テストが索引の名前を変えたり
    消したりすると、Windows では断られる(WinError 32。製品の索引づくりは、置き換えられるまでくり返す)。"""
    if state.fresh_thread is not None:
        state.fresh_thread.join(60)
        assert not state.fresh_thread.is_alive()


def _fresh_now(state, busy=False):
    """数え終えるまで待って、索引の古さを返す。"""
    first = state.freshness(busy)
    wait_counted(state)
    return first, state.freshness(busy)


def test_status_counts_the_files_changed_since_indexing_in_the_background(tmp_path, corpus_copy, monkeypatch):
    """検索の前から、索引の古さ(索引の後に変わったファイルの数)が分かる(0.8.7 から)。待たずに答え、裏で数える。"""
    from context_foundation import webui
    from context_foundation.indexer import build_index
    ws = tmp_path / "ws"
    build_index(load_config(write_config(ws, corpus=corpus_copy)), use_embedding=False, progress=False,
                log=lambda s: None)
    ui = start(load_config(find_config(None, start=ws)), warm=False)
    try:
        state = ui.state
        assert state.freshness(True) == {"state": "checking"} and state.fresh_thread is None   # 書き直し中は始めない
        first, done = _fresh_now(state)
        assert first == {"state": "checking"}
        assert done["state"] == "done" and done["whole"] is None and done["checked"] > 0 and done["checked_at"]
        assert (done["changed"], done["added"], done["removed"]) == (0, 0, 0)
        # 状態と軽い問い合わせの両方に載る(数え直さない: 同じ結果)
        status, st = api(ui, "/api/status")
        assert status == 200 and st["freshness"] == done
        assert api(ui, "/api/activity?watch=1")[1]["freshness"] == done
        # ファイルを変えても、間を置くまでは数え直さない。置いたら、数え直す
        (corpus_copy / "docs" / "added-note.md").write_text("# note\n", encoding="utf-8")
        assert state.freshness(False) == done and not state.fresh_thread.is_alive()
        # 0 では足りない: Windows の time.monotonic() は 15.6 ms 刻みなので、経った時間が 0 のままのことがある
        monkeypatch.setattr(webui, "FRESHNESS_MAX_AGE", -1.0)
        before, again = _fresh_now(state)
        assert before == done                       # 数え直している間は、前の結果を出す
        assert again["added"] == 1 and again["changed"] == 0
    finally:
        stop(ui)


def test_a_snapshot_index_is_not_compared_with_the_files(tmp_path, corpus_copy):
    from context_foundation.indexer import build_index
    ws = tmp_path / "ws"
    build_index(load_config(write_config(ws, corpus=corpus_copy)), use_embedding=False, snapshot=True,
                progress=False, log=lambda s: None)
    state = UiState(load_config(find_config(None, start=ws)), editor=None)
    _, done = _fresh_now(state)
    assert done["state"] == "snapshot" and "changed" not in done


def test_search_returns_passages_with_their_place_and_marks(ui):
    status, r = api(ui, "/api/search?q=" + quote("job scheduler steal") + "&mode=keyword")
    assert status == 200
    top = r["passages"][0]
    assert top["path"] == "Core/JobScheduler.cpp" and top["source"] == top["source_id"] == "engine"
    for key in ("rank", "start_line", "end_line", "kind", "scope", "signature", "text", "method", "score", "ranks"):
        assert key in top, key
    assert top["stale"] is False and top["missing"] is False
    assert r["mode"] == r["requested_mode"] == "keyword" and r["fallback"] is None and r["embedding"] == "ready"
    assert isinstance(r["elapsed_ms"], float) and "total_ms" in r["timings"] and r["index"]["files"] == 13
    assert Path(r["roots"]["engine"]).is_dir() and "notes" in r and "added_terms" in r
    # 既定は設定の方法(hybrid)。埋め込みは読み込み済み
    status, r = api(ui, "/api/search?q=" + quote("pool of GPU buffers that are reused"))
    assert status == 200 and r["mode"] == "hybrid" and r["fallback"] is None and len(r["passages"]) <= 20
    # source で絞る(繰り返せる)
    status, r = api(ui, "/api/search?q=save&source=docs&source=app&mode=keyword")
    assert status == 200 and r["passages"] and {p["source"] for p in r["passages"]} <= {"docs", "app"}


def test_search_checks_its_parameters(ui):
    def code(path):
        status, r = api(ui, path)
        return status, r["error"]["code"] if status != 200 else r

    assert code("/api/search") == (400, "empty_query")
    assert code("/api/search?q=%20%20") == (400, "empty_query")
    assert code("/api/search?q=" + "a" * 8193) == (400, "query_too_long")
    assert code("/api/search?q=" + quote("あ" * 2731)) == (400, "query_too_long")     # 8,193 バイト
    assert code("/api/search?q=x&mode=fuzzy") == (400, "bad_mode")
    assert code("/api/search?q=x&top_k=many") == (400, "bad_top_k")
    assert code("/api/search?q=x&source=nope") == (400, "unknown_source")
    status, r = api(ui, "/api/search?q=buffer&mode=keyword&top_k=0")
    assert status == 200 and len(r["passages"]) == 1
    total = api(ui, "/api/status")[1]["index"]["passages"]
    status, r = api(ui, "/api/search?q=buffer&mode=semantic&top_k=500")       # 意味検索は、どの passage も候補になる
    assert status == 200 and len(r["passages"]) == min(50, total) and total > 20
    status, r = api(ui, "/api/search?q=buffer&mode=semantic")
    assert status == 200 and len(r["passages"]) == 20


def test_a_search_while_the_model_loads_answers_by_keyword_and_says_so(indexed_workspace):
    ui = start(load_config(find_config(None, start=indexed_workspace)), warm=False)
    try:
        status, st = api(ui, "/api/status")
        assert st["embedding"]["state"] == "loading" and st["modes"] == ["keyword"]
        status, r = api(ui, "/api/search?q=" + quote("job scheduler steal"))
        assert status == 200 and r["mode"] == "keyword" and r["requested_mode"] == "hybrid"
        assert r["fallback"] == {"from": "hybrid", "to": "keyword", "reason": "loading"}
        assert r["embedding"] == "loading" and "still loading" in r["notes"][0] and r["passages"]
    finally:
        stop(ui)


def test_a_keyword_only_index_says_why_meaning_search_is_unavailable(tmp_path):
    from context_foundation.indexer import build_index
    cfg = load_config(write_config(tmp_path))
    build_index(cfg, use_embedding=False, progress=False, log=lambda s: None)
    ui = start(load_config(find_config(None, start=tmp_path)))
    try:
        _, st = api(ui, "/api/status")
        assert st["embedding"]["state"] == "unavailable" and "keyword" in st["embedding"]["reason"]
        assert st["modes"] == ["keyword"]
        _, r = api(ui, "/api/search?q=buffer&mode=semantic")
        assert r["mode"] == "keyword" and r["fallback"] == {"from": "semantic", "to": "keyword", "reason": "unavailable"}
    finally:
        stop(ui)


def test_static_files_come_only_from_the_list_made_at_start(indexed_workspace, tmp_path):
    folder = tmp_path / "ui"
    (folder / "sub").mkdir(parents=True)
    (folder / "index.html").write_text("<p>__CF_TOKEN__</p>", encoding="utf-8")
    (folder / "app.css").write_text("body{}", encoding="utf-8")
    (folder / "app.js").write_text("1", encoding="utf-8")
    (folder / "notes.txt").write_text("secret", encoding="utf-8")
    (folder / "sub" / "x.css").write_text("x", encoding="utf-8")
    (tmp_path / "outside.css").write_text("outside", encoding="utf-8")
    linked = False
    try:
        os.symlink(tmp_path / "outside.css", folder / "link.css")
        linked = True
    except (OSError, NotImplementedError):
        pass
    ui = start(load_config(find_config(None, start=indexed_workspace)), ui_dir=folder, warm=False)
    try:
        status, headers, body = request(ui, "GET", "/app.css")            # token は要らない
        assert status == 200 and body == b"body{}" and headers["content-type"] == "text/css; charset=utf-8"
        assert headers["cache-control"] == "no-cache" and csp_ok(headers)
        assert headers["x-content-type-options"] == "nosniff"
        assert request(ui, "GET", "/app.js")[1]["content-type"] == "text/javascript; charset=utf-8"
        assert request(ui, "GET", "/app.css?v=2")[0] == 200
        (folder / "app.css").write_text("body{color:red}", encoding="utf-8")   # 書き換えたものを出す(古いものを残さない)
        assert request(ui, "GET", "/app.css")[2] == b"body{color:red}"
        (folder / "late.css").write_text("late", encoding="utf-8")           # 起動の後に足したものは出さない
        for path in ("/late.css", "/notes.txt", "/sub/x.css", "/sub", "/index.html", "/../outside.css",
                     "/%2e%2e/outside.css", "/..%2foutside.css", "/..\\outside.css", "//outside.css",
                     "/APP.CSS", "/app.css/", "/link.css", "/nothing.js"):
            status, headers, body = request(ui, "GET", path)
            assert status == 404 and b"outside" not in body and b"secret" not in body, path
            assert csp_ok(headers), path
        if linked:
            assert request(ui, "GET", "/link.css")[0] == 404
        assert f"<p>{ui.token}</p>".encode() in request(ui, "GET", f"/?t={ui.token}")[2]
    finally:
        stop(ui)


def test_every_response_gets_the_same_safety_headers():
    """ヘッダーの組み立てを、通信を通さずに確かめる(手元の通信を書き換える道具に左右されない)。"""
    import io

    from context_foundation.webui import Handler
    for command, cache in (("GET", "no-store"), ("HEAD", "no-cache")):
        h = Handler.__new__(Handler)
        h.wfile, h.request_version, h.command, h.requestline = io.BytesIO(), "HTTP/1.1", command, ""
        h.close_connection = False
        h._send(200, b"body", "text/plain; charset=utf-8", cache=cache)
        head, _, body = h.wfile.getvalue().partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")[1:]
        got = dict(line.split(": ", 1) for line in lines)
        assert got["Content-Security-Policy"] == CSP and got["X-Content-Type-Options"] == "nosniff"
        assert got["Referrer-Policy"] == "no-referrer" and got["Cache-Control"] == cache
        assert not any(k.lower().startswith("access-control-") for k in got)
        assert body == (b"" if command == "HEAD" else b"body")


def test_the_shipped_page_carries_the_token_placeholder():
    from context_foundation.webui import UI_DIR, static_files
    files = static_files()
    assert "index.html" in files and files["index.html"].parent == UI_DIR
    assert '<meta name="cf-token" content="__CF_TOKEN__">' in files["index.html"].read_text(encoding="utf-8")


UI_FILES = {"index.html": "text/html", "app.css": "text/css", "app.js": "text/javascript", "i18n.js": "text/javascript"}


def test_the_shipped_ui_files_are_served_with_their_types(ui):
    from context_foundation.webui import UI_DIR, static_files
    assert set(UI_FILES) <= set(static_files())
    for name, ctype in UI_FILES.items():
        raw = (UI_DIR / name).read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf") and b"\r\n" not in raw, name      # BOM なし、LF
        path = f"/?t={ui.token}" if name == "index.html" else "/" + name
        status, headers, body = request(ui, "GET", path)
        assert status == 200 and headers["content-type"] == ctype + "; charset=utf-8", name
        if name != "index.html":
            assert body == raw


def test_the_shipped_page_keeps_to_the_csp():
    """インラインの script・style、style 属性、on* の属性が無いこと(CSP で動かなくなる)。外からの読み込みも無いこと。"""
    import re
    from html.parser import HTMLParser

    from context_foundation.webui import UI_DIR

    class Page(HTMLParser):
        def __init__(self):
            super().__init__()
            self.problems, self.scripts, self.styles, self.meta, self.i18n = [], [], [], {}, set()
            self.in_script = False

        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            for k in a:
                if k == "style" or k.startswith("on"):
                    self.problems.append(f"<{tag} {k}=>")
                if k.startswith("data-i18n"):
                    self.i18n.add(a[k])
            if tag == "style":
                self.problems.append("<style>")
            if tag == "script":
                if not a.get("src"):
                    self.problems.append("inline <script>")
                self.scripts.append(a.get("src"))
                self.in_script = True
            if tag == "link" and a.get("rel") == "stylesheet":
                self.styles.append(a.get("href"))
            if tag == "meta" and a.get("name"):
                self.meta[a["name"]] = a.get("content")
            for k in ("src", "href"):
                if a.get(k) and (":" in a[k] or a[k].startswith("//")):
                    self.problems.append(f"external {k}={a[k]}")

        def handle_endtag(self, tag):
            if tag == "script":
                self.in_script = False

        def handle_data(self, data):
            if self.in_script and data.strip():
                self.problems.append("inline script text")

    page = Page()
    page.feed((UI_DIR / "index.html").read_text(encoding="utf-8"))
    assert page.problems == []
    assert page.meta["cf-token"] == "__CF_TOKEN__"
    assert page.scripts == ["i18n.js", "app.js"] and page.styles == ["app.css"]
    js = (UI_DIR / "app.js").read_text(encoding="utf-8")
    assert not re.search(r"\.(innerHTML|outerHTML|insertAdjacentHTML)\b|\beval\(|new Function\(|document\.write", js)
    css = (UI_DIR / "app.css").read_text(encoding="utf-8")
    assert "@import" not in css and "url(" not in css


def load_i18n() -> dict:
    from context_foundation.webui import UI_DIR
    text = (UI_DIR / "i18n.js").read_text(encoding="utf-8")
    head = "\nself.CF_I18N = "                # 行の頭のもの(先頭の説明の中の同じ文字列は飛ばす)
    start = text.index(head) + len(head)
    return json.loads(text[start:text.rindex("}") + 1])


def test_the_two_dictionaries_have_the_same_keys_and_cover_the_page():
    import re

    from context_foundation.webui import UI_DIR
    d = load_i18n()
    assert set(d) == {"ja", "en"}
    assert set(d["ja"]) == set(d["en"])
    for lang, texts in d.items():
        assert all(isinstance(v, str) and v.strip() for v in texts.values()), lang
    for key in d["ja"]:                                   # 置き換える {名前} も、2 つでそろえる
        assert set(re.findall(r"\{(\w+)\}", d["ja"][key])) == set(re.findall(r"\{(\w+)\}", d["en"][key])), key
    js = (UI_DIR / "app.js").read_text(encoding="utf-8")
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    used = set(re.findall(r'(?<![\w.])t\(\s*"([A-Za-z0-9_]+)"\s*[,)]', js)) | set(re.findall(r'data-i18n(?:-label|-ph)?="([^"]+)"', html))
    assert used and used <= set(d["ja"]), used - set(d["ja"])
    # 名前をつないで引くもの: 埋め込みの状態、方法、API の誤りの code(英語の画面には、サーバーの日本語の文を出さない)
    webui = (UI_DIR.parent / "webui.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'ApiError\(\d+, "(\w+)"', webui))
    assert codes and {"err_" + c for c in codes} <= set(d["ja"]), codes
    assert {"emb_ready", "emb_loading", "emb_unavailable"} <= set(d["ja"])
    assert {"modeTip_hybrid", "modeTip_keyword", "modeTip_semantic"} <= set(d["ja"])


def test_only_get_head_and_post(ui):
    for method in ("PUT", "DELETE", "PATCH", "OPTIONS"):
        status, headers, _ = request(ui, method, "/api/status", token=True)
        assert status == 405 and headers["allow"] == "GET, HEAD, POST", method
    assert request(ui, "GET", "/api/open", token=True)[0] == 404
    assert request(ui, "POST", "/api/status", token=True, body=b"{}",
                   headers={"Content-Type": "application/json"})[0] == 404
    assert request(ui, "POST", "/", body=b"{}", headers={"Content-Type": "application/json"})[0] == 404


def test_open_starts_vs_code_only_for_a_file_of_the_index(ui, indexed_workspace):
    status, r = post_open(ui, {"source": "engine", "path": "Core/JobScheduler.cpp", "line": 12})
    assert status == 200 and r == {"ok": True}
    st = api(ui, "/api/status")[1]
    root = Path(next(s["root"] for s in st["index"]["sources"] if s["id"] == "engine")).resolve()
    assert ui.launched == [["fake-code", "--goto", f"{root / 'Core' / 'JobScheduler.cpp'}:12"]]
    for payload, want in (
            ({"source": "engine", "path": "Core/Nothing.cpp", "line": 1}, (404, "not_in_index")),
            ({"source": "engine", "path": "../app/Program.cs", "line": 1}, (404, "not_in_index")),
            ({"source": "nope", "path": "Core/JobScheduler.cpp", "line": 1}, (404, "not_in_index")),
            ({"source": "engine", "path": "Core/JobScheduler.cpp", "line": 0}, (400, "bad_request")),
            ({"source": "engine", "path": "Core/JobScheduler.cpp", "line": "3"}, (400, "bad_request")),
            ({"source": "engine", "path": "Core/JobScheduler.cpp", "line": True}, (400, "bad_request")),
            ({"source": "engine", "path": "Core/JobScheduler.cpp"}, (400, "bad_request")),
            (["engine", "Core/JobScheduler.cpp", 1], (400, "bad_request"))):
        status, r = post_open(ui, payload)
        assert (status, r["error"]["code"]) == want, payload
    assert post_open(ui, None, raw=b"{not json")[1]["error"]["code"] == "bad_request"
    assert post_open(ui, {"source": "engine", "path": "Core/JobScheduler.cpp", "line": 1},
                     ctype="text/plain")[1]["error"]["code"] == "bad_content_type"
    status, r = post_open(ui, None, raw=b"{" + b" " * MAX_OPEN_BODY + b"}")
    assert (status, r["error"]["code"]) == (413, "too_large")
    status, _, _ = request(ui, "POST", "/api/open", body=b"{}", headers={"Content-Type": "application/json"})
    assert status == 403                    # token が無い
    assert len(ui.launched) == 1


def test_open_without_an_editor_is_409(indexed_workspace):
    ui = start(load_config(find_config(None, start=indexed_workspace)), editor=None, warm=False)
    try:
        assert api(ui, "/api/status")[1]["editor"] == {"available": False, "name": None}
        status, r = post_open(ui, {"source": "engine", "path": "Core/JobScheduler.cpp", "line": 3})
        assert status == 409 and r["error"]["code"] == "no_editor" and r["error"]["message"]
        assert ui.launched == []
    finally:
        stop(ui)


def test_open_refuses_a_deleted_file_and_a_link_out_of_the_root(tmp_path, corpus_copy):
    from context_foundation.indexer import build_index
    ws = tmp_path / "ws"
    cfg = load_config(write_config(ws, corpus=corpus_copy))
    build_index(cfg, progress=False, log=lambda s: None)
    ui = start(load_config(find_config(None, start=ws)), warm=False)
    try:
        (corpus_copy / "engine" / "Core" / "JobScheduler.cpp").unlink()
        status, r = post_open(ui, {"source": "engine", "path": "Core/JobScheduler.cpp", "line": 1})
        assert (status, r["error"]["code"]) == (404, "file_missing")
        secret = tmp_path / "secret.cpp"
        secret.write_text("int x;", encoding="utf-8")
        try:
            os.symlink(secret, corpus_copy / "engine" / "Core" / "JobScheduler.cpp")
        except (OSError, NotImplementedError):
            pytest.skip("シンボリックリンクを作れない")
        status, r = post_open(ui, {"source": "engine", "path": "Core/JobScheduler.cpp", "line": 1})
        assert (status, r["error"]["code"]) == (404, "file_missing") and ui.launched == []
    finally:
        stop(ui)


def test_find_vscode_never_returns_a_batch_file(monkeypatch, tmp_path):
    install = tmp_path / "VS Code"
    bin_dir = install / "bin"
    bin_dir.mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")                    # 今のフォルダの下は使わないので、外にいる
    assert find_vscode(path=str(bin_dir)) is None
    if os.name == "nt":
        (bin_dir / "code.cmd").write_text("@echo off", encoding="utf-8")
        assert find_vscode(path=str(bin_dir)) is None             # Code.exe が無ければ使わない(.cmd は動かさない)
        (install / "Code.exe").write_bytes(b"")
        assert find_vscode(path=str(bin_dir)) == [str(install / "Code.exe")]
        (bin_dir / "code.cmd").unlink()
        (bin_dir / "code.bat").write_text("@echo off", encoding="utf-8")
        assert find_vscode(path=str(bin_dir)) is None             # .bat は見ない
    else:
        script = bin_dir / "code"
        script.write_text("#!/bin/sh\n", encoding="utf-8")
        script.chmod(0o755)
        assert find_vscode(path=str(bin_dir)) == [str(script)]


def _fake_code(folder: Path) -> Path:
    """folder に、PATH で見つかる code を置く(Windows は code.exe、ほかは実行できる code)。"""
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / ("code.exe" if os.name == "nt" else "code")
    exe.write_bytes(b"")
    if os.name != "nt":
        exe.chmod(0o755)
    return exe


def test_find_vscode_walks_path_itself_and_skips_the_work_folder_and_the_sources(monkeypatch, tmp_path):
    """shutil.which は Windows で今のフォルダを先に探す。PATH を自分でたどり、作業フォルダ・source のルートの下と、
    PATH の相対の項目にある code は使わない(検索するリポジトリに置かれた code.exe を起動しない)。"""
    work = tmp_path / "work"
    planted = _fake_code(work)                                    # 作業フォルダの直下
    in_tools = _fake_code(work / "tools")                         # 作業フォルダの下の PATH の項目
    in_source = _fake_code(tmp_path / "engine" / "bin")           # source のルートの下
    real = _fake_code(tmp_path / "Programs" / "VS Code")
    monkeypatch.chdir(work)
    # shutil.which を使わない(使えば、今のフォルダの code.exe を返しうる)
    monkeypatch.setattr(shutil, "which", lambda *a, **k: pytest.fail("shutil.which を使った"))
    assert find_vscode(path="") is None
    assert find_vscode(path=os.pathsep.join([".", "tools", str(work), str(work / "tools")])) is None
    assert find_vscode(path=str(in_source.parent), exclude=[tmp_path / "engine"]) is None
    got = find_vscode(path=os.pathsep.join([".", str(work / "tools"), str(in_source.parent), f'"{real.parent}"']),
                      exclude=[tmp_path / "engine"])
    assert got == [str(real)] and Path(got[0]).is_absolute()
    assert planted.is_file() and in_tools.is_file()
    if os.name == "nt":                                           # 大文字・小文字の違いでもすり抜けない
        assert find_vscode(path=str(work / "tools").upper()) is None


def test_ui_state_does_not_pick_a_code_inside_the_indexed_sources(monkeypatch, tmp_path):
    corpus = tmp_path / "corpus"
    for sid in ("engine", "app", "docs"):
        (corpus / sid).mkdir(parents=True)
    cfg = load_config(write_config(tmp_path / "ws", corpus=corpus))
    planted = _fake_code(corpus / "engine" / "bin")
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    monkeypatch.setenv("PATH", str(planted.parent))
    assert UiState(cfg, launch=lambda argv: pytest.fail("起動した")).editor is None
    real = _fake_code(tmp_path / "Programs" / "VS Code")
    monkeypatch.setenv("PATH", os.pathsep.join([str(planted.parent), str(real.parent)]))
    assert UiState(cfg, launch=lambda argv: None).editor == [str(real)]


# ---- 別のプロセスで: 用意ができた 1 行、使われない時間と親のプロセスで終わること

def ui_process(cwd, *args):
    return subprocess.Popen([sys.executable, "-m", "context_foundation", "ui", "--json", "--no-open", *args],
                            cwd=cwd, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def ready_line(p) -> dict:
    line = p.stdout.readline().decode("utf-8")
    info = json.loads(line)
    # pid はサーバーの python のもの(仮想環境の python.exe は、別のプロセスで本体を動かすことがある)
    assert set(info) == {"url", "port", "pid"} and isinstance(info["pid"], int) and info["pid"] > 0
    assert info["url"].startswith(f"http://127.0.0.1:{info['port']}/?t=")
    return info


def test_json_ready_line_then_exits_when_idle(indexed_workspace):
    p = ui_process(indexed_workspace, "--idle-minutes", "0.03")
    try:
        info = ready_line(p)
        token = info["url"].split("?t=", 1)[1]
        conn = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=30)
        conn.request("GET", "/api/search?q=" + quote("ひみつの質問 job scheduler"),
                     headers={"X-CF-Token": token})
        assert conn.getresponse().status == 200
        conn.close()
        t = time.monotonic()
        assert p.wait(timeout=30) == 0
        assert time.monotonic() - t < 25
        assert "ひみつの質問".encode("utf-8") not in p.stderr.read()        # 質問の文は書き残さない
    finally:
        if p.poll() is None:
            p.kill()
        p.stdout.close()
        p.stderr.close()


def test_exits_when_the_parent_process_is_gone(indexed_workspace):
    parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    p = ui_process(indexed_workspace, "--idle-minutes", "0", "--parent-pid", str(parent.pid))
    try:
        ready_line(p)
        time.sleep(1)
        assert p.poll() is None                     # 親が生きている間は動いている
        parent.kill()
        parent.wait()
        assert p.wait(timeout=30) == 0
    finally:
        for proc in (parent, p):
            if proc.poll() is None:
                proc.kill()
        p.stdout.close()
        p.stderr.close()


def test_without_an_index_it_says_so_and_exits_3(tmp_path, outside_any_workspace):
    r = subprocess.run([sys.executable, "-m", "context_foundation", "ui", "--json", "--no-open"], cwd=tmp_path,
                       env=ENV, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 3 and r.stdout == "" and "索引" in r.stderr
    ws = tmp_path / "ws"
    write_config(ws)                                  # 設定はあるが、索引をまだ作っていない
    r = subprocess.run([sys.executable, "-m", "context_foundation", "ui", "--json", "--no-open"], cwd=ws,
                       env=ENV, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 3 and r.stdout == "" and "索引がありません" in r.stderr


# ---- 仕上げの直し(0.7.0): favicon・記録・つながり・使われていない時間・索引が消えたとき・親の pid

def test_favicon_is_204_without_the_token(ui):
    for method in ("GET", "HEAD"):
        status, headers, body = request(ui, method, "/favicon.ico")
        assert status == 204 and body == b"", method
        assert csp_ok(headers) and headers["x-content-type-options"] == "nosniff"


def test_the_server_listens_only_on_127_0_0_1(ui):
    assert ui.server.server_address[0] == "127.0.0.1"
    assert ui.server.url.startswith(f"http://127.0.0.1:{ui.port}/?t=")


def test_trace_is_silent_when_off_and_one_line_without_query_or_token_when_on(ui, monkeypatch, capsys):
    import context_foundation.webui as webui
    monkeypatch.setattr(webui, "TRACE", False)
    capsys.readouterr()
    api(ui, "/api/search?q=" + quote("ひみつの質問 buffer") + "&mode=keyword")
    request(ui, "GET", f"/?t={ui.token}")
    assert capsys.readouterr().err == ""
    monkeypatch.setattr(webui, "TRACE", True)
    api(ui, "/api/search?q=" + quote("ひみつの質問 buffer") + "&mode=keyword",
        headers={"User-Agent": "test-agent", "Sec-Fetch-Dest": "empty"})
    # 記録の行は応答を返した後に書くので、TRACE を切り替える前の GET / の行が、遅れてここに入ることがある
    # (Linux の CI で実測)。数えるのは、いまの要求の行だけ。いまの要求の行も、読む時にはまだ書かれていないことが
    # ある(0.8.5 の CI で実測)ので、書かれるまで待つ
    err = ""
    deadline = time.monotonic() + 5
    while True:
        err += capsys.readouterr().err
        lines = [x for x in err.splitlines() if not x.startswith("trace GET / ")]
        if lines or time.monotonic() > deadline:
            break
        time.sleep(0.02)
    assert len(lines) == 1 and lines[0].startswith("trace GET /api/search 200 ")
    assert "dest=empty" in lines[0] and "test-agent" in lines[0]
    request(ui, "GET", f"/?t={ui.token}#q=x")
    request(ui, "GET", "/?t=wrong")
    err += capsys.readouterr().err
    deadline = time.monotonic() + 5          # 最後の要求の行は、応答の後に書かれる
    while "trace GET / 403" not in err and time.monotonic() < deadline:
        time.sleep(0.05)
        err += capsys.readouterr().err
    for secret in (ui.token, "ひみつ", quote("ひみつ"), "buffer", "?q=", "?t=", "&q="):
        assert secret not in err, secret
    assert "trace GET / 200" in err and "trace GET / 403" in err


def test_the_idle_clock_is_reset_only_by_requests_with_the_token(ui):
    ui.server.last_seen = 0.0
    request(ui, "GET", "/api/status")                                   # token なし
    request(ui, "GET", "/?t=wrong")
    request(ui, "GET", "/app.css")                                      # 静的なファイル(token は要らない)
    request(ui, "GET", "/favicon.ico")
    request(ui, "GET", f"/?t={ui.token}", host="evil.example")
    request(ui, "PUT", "/api/status", token=True)
    assert ui.server.last_seen == 0.0
    api(ui, "/api/status")
    assert ui.server.last_seen > 0.0
    ui.server.last_seen = 0.0
    request(ui, "GET", f"/?t={ui.token}")
    assert ui.server.last_seen > 0.0


def test_a_non_200_answer_closes_the_connection(ui):
    """読まなかった POST の本文を、次の要求として読まない。"""
    conn = http.client.HTTPConnection("127.0.0.1", ui.port, timeout=30)
    try:
        smuggled = (f"GET /api/status HTTP/1.1\r\nHost: 127.0.0.1:{ui.port}\r\nX-CF-Token: {ui.token}\r\n\r\n")
        conn.request("POST", "/api/open", body=smuggled.encode("ascii"),
                     headers={"Host": f"127.0.0.1:{ui.port}", "X-CF-Token": ui.token, "Content-Type": "text/plain"})
        r = conn.getresponse()
        assert r.status == 415 and r.getheader("Connection") == "close"
        r.read()
        assert r.will_close
    finally:
        conn.close()
    # 200 は、つながりを続けて使える
    conn = http.client.HTTPConnection("127.0.0.1", ui.port, timeout=30)
    try:
        for _ in range(2):
            conn.request("GET", "/api/status", headers={"Host": f"127.0.0.1:{ui.port}", "X-CF-Token": ui.token})
            r = conn.getresponse()
            r.read()
            assert r.status == 200 and r.getheader("Connection") != "close"
    finally:
        conn.close()


def refused(ui, headers=None, body=b"", *, length=None, method="POST", path="/api/index"):
    """要求を本文ごと一度に送り、サーバーが断り終えてから、閉じられるまで読む。(状態, かかった秒数)を返す。

    サーバーが本文を残したまま閉じていると、ここで読むときには返事が捨てられていて、ConnectionError になる
    (Windows は 10053・10054)。"""
    import socket
    head = {"Host": f"127.0.0.1:{ui.port}", "Content-Length": len(body) if length is None else length,
            **(headers or {})}
    lines = "".join(f"{k}: {v}\r\n" for k, v in head.items())
    with socket.create_connection(("127.0.0.1", ui.port), timeout=20) as s:
        t0 = time.monotonic()
        s.sendall(f"{method} {path} HTTP/1.1\r\n{lines}\r\n".encode("ascii") + body)
        if body:
            time.sleep(0.1)
        got = b""
        while chunk := s.recv(65536):
            got += chunk
        return int(got.split(b" ", 2)[1]), time.monotonic() - t0


@pytest.mark.parametrize("why, status", [
    ("site", 403), ("host", 403), ("origin", 403), ("token", 403), ("page", 403), ("ctype", 415),
    ("api", 404), ("path", 404), ("method", 405)])
def test_a_refusal_reaches_the_client_although_the_body_was_not_used(ui, why, status):
    """断る返事は、使わなかった本文があっても相手に届く。

    前は、本文を読まずに閉じていたので、Windows では返事が捨てられて ConnectionAbortedError になることがあった。
    本文は、サーバーがヘッダーと一緒に読み込む分(8 KB)より大きくする(小さいと、読み残しができない)。"""
    from context_foundation.webui import MAX_SKIP_BODY
    headers = {"X-CF-Token": ui.token, "Content-Type": "application/json", "Origin": f"http://127.0.0.1:{ui.port}"}
    headers |= {"site": {"Sec-Fetch-Site": "cross-site"}, "host": {"Host": "evil.example"},
                "origin": {"Origin": "http://evil.example"}, "token": {"X-CF-Token": "wrong"},
                "ctype": {"Content-Type": "text/plain"}}.get(why, {})
    if why == "page":
        del headers["Origin"]
    path = {"api": "/api/nothing", "path": "/nothing"}.get(why, "/api/index")
    for _ in range(3):                      # 読み残しても、たまたま届くことがある
        got, _ = refused(ui, headers, b" " * MAX_SKIP_BODY, path=path, method="PUT" if why == "method" else "POST")
        assert got == status


def test_a_refused_body_is_waited_for_only_within_the_limits(ui, monkeypatch):
    """断った要求の本文を待つのは、大きさと時間の上限の内だけ。"""
    import socket

    from context_foundation import webui
    assert 0 < webui.SKIP_SECONDS <= 5 and webui.MAX_SKIP_BODY <= 64 * 1024
    monkeypatch.setattr(webui, "SKIP_SECONDS", 0.5)
    # 送ると言った本文が来なくても、返事は届き、決めた秒数で閉じる
    status, took = refused(ui, length=100)
    assert status == 403 and 0.4 < took < 8
    # 少しずつ届いても、秒数は全部で数える(届くたびに数え直さない)
    with socket.create_connection(("127.0.0.1", ui.port), timeout=0.1) as s:
        s.sendall(f"POST /api/index HTTP/1.1\r\nHost: 127.0.0.1:{ui.port}\r\nContent-Length: 30000\r\n\r\n".encode())
        t0 = time.monotonic()
        while time.monotonic() - t0 < 10:
            try:
                if not s.recv(65536):
                    break
            except TimeoutError:            # まだ閉じていない。もう 1 バイト送る
                try:
                    s.sendall(b" ")
                except ConnectionError:
                    break
            except ConnectionError:
                break
        assert time.monotonic() - t0 < 8
    # 上限を超える本文は、読まずに、すぐ閉じる
    monkeypatch.setattr(webui, "SKIP_SECONDS", 15.0)
    status, took = refused(ui, length=webui.MAX_SKIP_BODY + 1)
    assert status == 403 and took < 8


@pytest.mark.parametrize("given, length", [
    (None, -1), ("", -1), ("abc", -1), ("1.5", -1), ("-5", -5), ("0", 0), ("12", 12)])
def test_the_length_of_a_body_is_taken_only_from_a_number(given, length):
    # 通信を通さずに確かめる(おかしな Content-Length は、割り込む道具がサーバーの前で断ることがある)
    from context_foundation.webui import Handler
    h = Handler.__new__(Handler)
    assert h._content_length() == -1            # ヘッダーを読む前(要求行を読めなかったとき)
    h.headers = {} if given is None else {"Content-Length": given}
    assert h._content_length() == length
    if length <= 0:
        h._skip_body()                          # 読むものが無ければ、つながりには触らない


def test_the_handler_does_not_wait_forever_for_a_request(ui, monkeypatch):
    """要求を送らずに、つながりだけを持ち続ける相手は、待つ秒数(REQUEST_TIMEOUT)が過ぎたら切る。
    ここでは待つ秒数を短く差し替えて、実際に切られることを見る。"""
    import socket

    from context_foundation.webui import REQUEST_TIMEOUT, Handler
    assert 0 < REQUEST_TIMEOUT <= 60
    monkeypatch.setattr(Handler, "timeout", 0.5)
    s = socket.create_connection(("127.0.0.1", ui.port), timeout=10)
    try:
        s.sendall(b"GET /api/status HTTP/1.1\r\n")                  # 要求の途中で止める
        t0 = time.monotonic()
        got = s.recv(1024)                                          # サーバーが切ると b"" が返る
        assert got == b"" and time.monotonic() - t0 < 8
    finally:
        s.close()


def test_a_lone_surrogate_is_400_not_a_dropped_connection(ui):
    from context_foundation.webui import ApiError
    with pytest.raises(ApiError) as e:
        ui.state.search({"q": ["\ud800 buffer"]})
    assert (e.value.status, e.value.code) == (400, "bad_request")
    # JSON の \ud800 は、json.loads で孤立したサロゲートになる
    for raw in (b'{"source": "engine", "path": "Core/\\ud800.cpp", "line": 1}',
                b'{"source": "\\ud800", "path": "Core/JobScheduler.cpp", "line": 1}'):
        status, r = post_open(ui, None, raw=raw)
        assert (status, r["error"]["code"]) == (400, "bad_request"), raw
    assert ui.launched == []


def test_open_checks_the_upper_bound_of_line(ui):
    from context_foundation.webui import MAX_LINE
    for line in (MAX_LINE + 1, 10 ** 30):
        status, r = post_open(ui, {"source": "engine", "path": "Core/JobScheduler.cpp", "line": line})
        assert (status, r["error"]["code"]) == (400, "bad_request"), line
    status, r = post_open(ui, {"source": "engine", "path": "Core/JobScheduler.cpp", "line": MAX_LINE})
    assert status == 200 and ui.launched[-1][-1].endswith(f":{MAX_LINE}")


def test_open_refuses_dotdot_and_absolute_rows_put_into_the_index(tmp_path, corpus_copy):
    """索引は、取ってきたリポジトリに入っていることもある。.. や絶対パスの行が足されていても、ルートの外を開かない。"""
    import sqlite3
    from contextlib import closing

    from context_foundation.indexer import build_index
    ws = tmp_path / "ws"
    cfg = load_config(write_config(ws, corpus=corpus_copy))
    build_index(cfg, progress=False, log=lambda s: None)
    outside = tmp_path / "outside.cpp"
    outside.write_text("int secret;", encoding="utf-8")
    # POSIX では str(outside) と as_posix() が同じ文字列になる(索引は、同じパスを 2 行持てない)
    bad_paths = list(dict.fromkeys(["../app/Program.cs", "Core/../../app/Program.cs", str(outside), outside.as_posix(),
                                    "/etc/passwd", "\\\\server\\share\\x.cpp"]))
    with closing(sqlite3.connect(cfg.index_path)) as db:
        for i, path in enumerate(bad_paths):
            db.execute("INSERT INTO files(source_id, path, size, mtime_ns, lines, language, encoding, chunks, "
                       "fallback_lines) VALUES ('engine', ?, 1, 1, 1, 'cpp', 'utf-8', 0, 0)", (path,))
        db.commit()
    ui = start(load_config(find_config(None, start=ws)), warm=False)
    try:
        for path in bad_paths:
            status, r = post_open(ui, {"source": "engine", "path": path, "line": 1})
            assert (status, r["error"]["code"]) == (404, "file_missing"), path
        assert ui.launched == []
    finally:
        stop(ui)


def test_a_broken_index_is_503_with_json_and_a_vanished_one_goes_back_to_no_index(tmp_path, corpus_copy):
    from context_foundation.indexer import build_index
    ws = tmp_path / "ws"
    cfg = load_config(write_config(ws, corpus=corpus_copy))
    build_index(cfg, progress=False, log=lambda s: None)
    ui = start(load_config(find_config(None, start=ws)), warm=False)
    try:
        assert api(ui, "/api/status")[0] == 200
        # 壊れた索引(中身が替わると、読み込み済みのものは捨てて、次に読むときに見直す)
        cfg.index_path.write_bytes(b"this is not sqlite" * 100)
        for path in ("/api/status", "/api/search?q=buffer&mode=keyword"):
            status, r = api(ui, path)
            assert status == 503 and r["error"]["code"] == "no_index" and r["error"]["message"], path
            assert not _mentions_path(r, tmp_path), r       # 本文に、索引の場所(絶対パス)を出さない
        status, r = post_open(ui, {"source": "engine", "path": "Core/JobScheduler.cpp", "line": 1})
        assert (status, r["error"]["code"]) == (503, "no_index")
        assert not _mentions_path(r, tmp_path), r
        # 索引のファイルが消えた(消した・名前を変えた)ら、索引がまだ無い形に戻る(0.8.1 から。0.8.0 までは 503 の
        # ままで、画面からは直せなかった)。検索は、索引がまだ無いときの断り方になる
        wait_counted(ui.state)
        os.replace(cfg.index_path, cfg.index_path.with_name("moved.db"))
        status, r = api(ui, "/api/status")
        assert status == 200 and r["no_index"] is True and r["config"] is None
        status, r = api(ui, "/api/search?q=buffer&mode=keyword")
        assert (status, r["error"]["code"]) == (409, "no_index_yet")
        assert not _mentions_path(r, tmp_path), r
    finally:
        stop(ui)


def _mentions_path(body, folder) -> bool:
    text = json.dumps(body, ensure_ascii=False)
    names = {str(folder), folder.as_posix(), str(folder).replace("\\", "\\\\"), folder.name}
    return any(n and n in text for n in names)


@pytest.mark.parametrize("secret", [
    r"C:\somewhere\private\ws\.cf\index.db", "C:/somewhere/private/ws/.cf/index.db",
    r"\\server\private\ws\.cf\index.db", "/home/someone/private/ws/.cf/index.db",
    # 途中の段に空白・括弧があっても、途中で切らない(利用者名や所属の名前が残らない)
    r"D:\Profiles\private name\OneDrive - private org\ws\.cf\index.db", r"C:\Program Files (x86)\private\.cf\index.db",
    r"C:\資料(private)\ws\.cf\index.db", r"\\server\private share\ws\.cf\index.db",
    "/home/u/My private Projects/ws/.cf/index.db",
    # 拡張長の形・デバイスの形(ドライブの「:」の後ろを残さない)
    r"\\?\D:\Profiles\private name\ws\.cf\index.db", r"\\.\D:\Profiles\private\index.db",
    r"\\?\UNC\server\private share\ws\index.db",
    # 段の中の「'」(O'Brien のような名前)と、POSIX の段の中の「:」
    r"D:\Profiles\O'private\ws\.cf\index.db", "/home/O'private/ws/.cf/index.db", "/home/u/a:private/ws/.cf/index.db",
    # ~/ の後ろと、file: の URI
    "~/private/ws/.cf/index.db", "file:/home/private/ws/.cf/index.db?mode=ro",
    "file:////server/private%20share/ws/.cf/index.db?mode=ro",
])
def test_no_index_message_hides_the_path_but_keeps_the_cause(capsys, secret):
    from context_foundation.webui import _no_index
    err = _no_index(RuntimeError(f"索引がありません: {secret}(作り直してください)"))
    assert (err.status, err.code) == (503, "no_index")
    assert "private" not in err.message and "索引がありません: <path>(作り直してください)" in err.message, err.message
    assert secret in capsys.readouterr().err        # 伏せない詳しい文は、標準エラーにだけ書く


@pytest.mark.parametrize("message, shown", [
    # store.open_index の形: 括弧を閉じ、後ろの原因を残す
    (r"索引を開けません(D:\Profiles\private name\ws\.cf\index.db): unable to open database file",
     "索引を開けません(<path>): unable to open database file"),
    # OSError の文(repr で \ が 2 つになる)
    ("[Errno 2] No such file or directory: 'D:\\\\Profiles\\\\private name\\\\index.db'",
     "[Errno 2] No such file or directory: '<path>'"),
    # 日本語の直後のパスも伏せる。URL のスキームはドライブと見なさない
    ("場所/home/private/ws/index.db です", "場所<path> です"),
    ("disk I/O error、1/2 の割合 and/or https://example.com/a/b `/context-index`",
     "disk I/O error、1/2 の割合 and/or https://example.com/a/b `/context-index`"),
    # 引用符で囲んだパスが 2 つ並んでも、間の文を残す
    ("'D:\\\\Profiles\\\\J private\\\\a.txt' is not in the subpath of 'D:\\\\Profiles\\\\J private\\\\root'",
     "'<path>' is not in the subpath of '<path>'"),
    ("'/a/private b/c' and '/d/private e/f'", "'<path>' and '<path>'"),
    # POSIX のパスの後ろの「: 」からは原因の文
    ("/home/private/ws/.cf/index.db: see docs/x", "<path>: see docs/x"),
    # 割り切り: 最後の段の括弧より後ろは残る(既定の索引の名前では起きない。CHANGELOG に書いた)
    (r"索引を開けません(C:\ws\.cf\索引(x).db): unable", "索引を開けません(<path>(x).db): unable"),
])
def test_hide_paths_keeps_the_text_around_the_path(message, shown):
    from context_foundation.webui import _hide_paths
    assert _hide_paths(message) == shown


def test_no_index_message_keeps_a_cause_without_a_path():
    # パスを含まない原因(索引の形式の版が合わない、など)は、そのまま本文に出す(作り直すほかに手がかりが要る)
    from context_foundation.webui import _no_index
    err = _no_index(ValueError("索引の形式の版が合いません(索引 2、この道具 1)。1/2 の割合"))
    assert "索引の形式の版が合いません(索引 2、この道具 1)。1/2 の割合" in err.message


def test_parent_gone_notices_a_reused_pid():
    from context_foundation.webui import parent_gone
    alive = {1: True, 2: False, 3: None}
    started = {1: "windows:a1"}
    assert parent_gone(2, None, alive.get, started.get) is True              # 終わった
    assert parent_gone(1, "windows:a1", alive.get, started.get) is False     # 同じプロセス
    assert parent_gone(1, "windows:9f", alive.get, started.get) is True      # pid が使い回された
    assert parent_gone(1, None, alive.get, started.get) is False             # 起動の時刻が分からない OS
    assert parent_gone(3, "windows:a1", alive.get, lambda pid: None) is False   # 分からない → 使われない時間で終わる


def test_run_watches_the_parent_with_the_shared_start_id():
    """親の見張りは、自動の更新と同じ sysinfo.process_start_id を使う(同じことをする関数を 2 つ持たない)。"""
    import context_foundation.sysinfo as sysinfo
    import context_foundation.webui as webui
    assert not hasattr(sysinfo, "process_started")
    assert "process_start_id" in Path(webui.__file__).read_text(encoding="utf-8")
    a = sysinfo.process_start_id(os.getpid())
    if a is not None:
        assert sysinfo.process_start_id(os.getpid()) == a


def test_the_process_never_writes_the_token_or_the_query(indexed_workspace):
    """CF_UI_TRACE=1 でも、標準エラーに合言葉と問いを書かない(拡張は標準エラーをログのファイルに書く)。"""
    env = dict(ENV, CF_UI_TRACE="1")
    p = subprocess.Popen([sys.executable, "-m", "context_foundation", "ui", "--json", "--no-open",
                          "--idle-minutes", "0.03"], cwd=indexed_workspace, env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        info = ready_line(p)
        token = info["url"].split("?t=", 1)[1]
        for path, headers in ((f"/?t={token}", {}), ("/api/search?q=" + quote("ひみつの質問 job"), {"X-CF-Token": token}),
                              ("/favicon.ico", {}), ("/?t=nope", {})):
            conn = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=30)
            conn.request("GET", path, headers=headers)
            conn.getresponse().read()
            conn.close()
        assert p.wait(timeout=30) == 0
        err = p.stderr.read().decode("utf-8", "replace")
        assert err.count("trace GET") == 4
        assert token not in err and "ひみつ" not in err and quote("ひみつ") not in err
        assert "trace GET /favicon.ico 204" in err
    finally:
        if p.poll() is None:
            p.kill()
        p.stdout.close()
        p.stderr.close()


# ---- 再レビューの直し(0.7.0): 別名のパスの code.exe・埋め込みの読み込み直し・崩れた要求行・壊れた meta・
# ほかのサイトからの要求

def _junction(link: Path, target: Path) -> str:
    """link に target を指すリンクを作り、作った形の名前を返す。Windows はジャンクション(mklink /J。管理者の権限は
    要らない)、作れなければシンボリックリンク。どちらも作れなければ空の文字。"""
    if os.name == "nt":
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        if r.returncode == 0 and link.exists():
            return "junction"
    try:
        os.symlink(target, link, target_is_directory=True)
        return "symlink"
    except (OSError, NotImplementedError):
        return ""


def _short_name(p: Path) -> str:
    """Windows の 8.3 の短い名前(作れないボリュームでは、元と同じ)。ほかの OS は元のまま。"""
    if os.name != "nt":
        return str(p)
    import ctypes
    buf = ctypes.create_unicode_buffer(1024)
    n = ctypes.windll.kernel32.GetShortPathNameW(str(p), buf, 1024)
    return buf.value if 0 < n < 1024 else str(p)


def test_find_vscode_sees_through_other_names_for_the_work_folder(monkeypatch, tmp_path):
    r"""文字の比較では見落とす別名(ジャンクション・シンボリックリンク・8.3 の短い名前・\\?\ や \\localhost\ の形、
    今のフォルダと PATH のどちらかだけがリンク側)でも、作業フォルダ・source の下の code は使わない。"""
    work = tmp_path / "WorkFolderWithALongName"
    planted = _fake_code(work / "bin")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    real = _fake_code(tmp_path / "Programs" / "VS Code")
    kinds = []
    # 1. リンク経由(PATH はリンク側、禁じるのは実体)。作れない環境でも、下の 3・4 は必ず走る
    link = tmp_path / "alias"
    kind = _junction(link, work)
    if kind:
        kinds.append(kind)
        monkeypatch.chdir(elsewhere)
        assert find_vscode(path=str(link / "bin"), exclude=[work]) is None
        # 今のフォルダがリンク側で、PATH が実体側
        monkeypatch.chdir(link)
        assert find_vscode(path=str(work / "bin")) is None
        # 今のフォルダが実体側で、PATH がリンク側
        monkeypatch.chdir(work)
        assert find_vscode(path=str(link / "bin")) is None
        # 外の正しい code は、そのまま見つかる
        monkeypatch.chdir(elsewhere)
        assert find_vscode(path=os.pathsep.join([str(link / "bin"), str(real.parent)]), exclude=[work]) == [str(real)]
    # 2. 8.3 の短い名前
    short = _short_name(work)
    monkeypatch.chdir(elsewhere)
    if short != str(work):
        kinds.append("short")
        assert find_vscode(path=str(Path(short) / "bin"), exclude=[work]) is None
    # 3. \\ で始まる形(\\?\C:\…・\\localhost\C$\…・共有のフォルダ)は一律に使わない
    if os.name == "nt":
        drive, rest = os.path.splitdrive(str(planted.parent))
        forms = ["\\\\?\\" + str(planted.parent), f"\\\\localhost\\{drive[0]}$" + rest,
                 "\\\\?\\" + str(real.parent)]
    else:
        forms = ["//" + str(planted.parent).lstrip("/"), "//" + str(real.parent).lstrip("/")]
    kinds.append("unc")
    for form in forms:
        assert find_vscode(path=form, exclude=[work]) is None, form
    # 4. code.cmd からたどる Code.exe(Windows)も、同じ検査をする
    if os.name == "nt":
        (work / "bin" / "code.exe").unlink()
        (work / "bin" / "code.cmd").write_text("@echo off", encoding="utf-8")
        (work / "Code.exe").write_bytes(b"")
        target = link if kind else work
        assert find_vscode(path=str(target / "bin"), exclude=[work]) is None
        if short != str(work):
            assert find_vscode(path=str(Path(short) / "bin"), exclude=[work]) is None
    assert kinds, "別名の形を 1 つも確かめていない"


def test_the_cwd_ban_does_not_hide_a_vs_code_under_the_home_folder(monkeypatch, tmp_path):
    """Copilot の拡張は、子を家のフォルダで起こす。今のフォルダが家のフォルダでも、その下に入る利用者ごとの
    VS Code は使える(家のフォルダそのものは禁じない)。"""
    home = tmp_path / "home"
    real = _fake_code(home / "AppData" / "Local" / "Programs" / "Microsoft VS Code")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.chdir(home)
    assert find_vscode(path=str(real.parent)) == [str(real)]
    # 家のフォルダでない今のフォルダは、これまでどおり禁じる
    monkeypatch.chdir(home / "AppData")
    assert find_vscode(path=str(real.parent)) is None


def test_meaning_search_comes_back_when_the_index_changes_after_unavailable(tmp_path, monkeypatch):
    """keyword だけの索引で開いた後に、埋め込みを足して作り直したら、サーバーは使い回されたままでも、
    次に状態を読んだときに読み込みをやり直し、意味の検索を使えるようにする。"""
    from context_foundation.indexer import build_index
    cfg = load_config(write_config(tmp_path))
    build_index(cfg, use_embedding=False, progress=False, log=lambda s: None)
    monkeypatch.setenv("CF_TEST_EMBEDDER", "hash")
    ui = start(load_config(find_config(None, start=tmp_path)))
    try:
        _, st = api(ui, "/api/status")
        assert st["embedding"]["state"] == "unavailable" and st["modes"] == ["keyword"]
        # 索引が替わらなければ、やり直さない
        assert ui.state.retry_warm_up_if_index_changed() is False
        time.sleep(0.05)
        build_index(load_config(find_config(None, start=tmp_path)), progress=False, log=lambda s: None)
        _, st = api(ui, "/api/status")
        assert st["embedding"]["state"] in ("loading", "ready")
        ui.state.warm_thread.join(60)
        _, st = api(ui, "/api/status")
        assert st["embedding"]["state"] == "ready" and "semantic" in st["modes"], st["embedding"]
        _, r = api(ui, "/api/search?q=buffer&mode=semantic")
        assert r["mode"] == "semantic" and r["fallback"] is None
    finally:
        stop(ui)


def test_a_search_that_ran_out_of_memory_says_so_and_the_next_one_comes_back(indexed_workspace, monkeypatch):
    ui = start(load_config(indexed_workspace / ".cf" / "config.toml"))

    def no_room(*args):
        raise MemoryError("Unable to allocate 9 GiB")
    try:
        with monkeypatch.context() as m:
            m.setattr(HashEmbedder, "embed_query", no_room)
            status, r = api(ui, "/api/search?q=buffer&mode=semantic")
            assert status == 200 and r["mode"] == "keyword" and r["passages"] and r["embedding"] == "ready"
            assert r["fallback"] == {"from": "semantic", "to": "keyword", "reason": "memory"}
            m.setattr(Searcher, "_keyword", no_room)                       # keyword でも答えられないほど足りない
            status, r = api(ui, "/api/search?q=buffer&mode=semantic")
            assert status == 503 and r["error"] == {"code": "no_memory", "message": NO_MEMORY_HUMAN}
            m.setattr(UiState, "start_index", no_room)                     # 画面からの操作(POST)でも、同じ文
            status, r = post_json(ui, "/api/index", {"action": "update"})
            assert status == 503 and r["error"] == {"code": "no_memory", "message": NO_MEMORY_HUMAN}
        status, r = api(ui, "/api/search?q=buffer&mode=semantic")
        assert status == 200 and r["mode"] == "semantic" and r["fallback"] is None
    finally:
        stop(ui)


@pytest.mark.parametrize("where", ["vectors", "question"])
def test_memory_that_ran_out_while_the_page_opened_is_not_remembered(indexed_workspace, monkeypatch, where):
    """画面を開いたときの読み込みで、モデルを読めた後に足りなくなっても、使えないことにしない。空けば、次の検索から戻る。"""
    import context_foundation.search as search_module
    ui = start(load_config(indexed_workspace / ".cf" / "config.toml"), warm=False)

    def no_room(*args):
        raise MemoryError("Unable to allocate 9 GiB")
    try:
        with monkeypatch.context() as m:
            m.setattr(*((search_module, "load_vectors") if where == "vectors" else (HashEmbedder, "embed_query")), no_room)
            ui.state.start_warm_up().join(60)
            for _ in range(2):
                status, r = api(ui, "/api/search?q=buffer&mode=semantic")
                assert status == 200 and r["mode"] == "keyword" and r["passages"]
                assert r["fallback"] == {"from": "semantic", "to": "keyword", "reason": "memory"}
        _, r = api(ui, "/api/search?q=buffer&mode=semantic")
        assert r["mode"] == "semantic" and r["fallback"] is None
    finally:
        stop(ui)


def test_the_status_tells_when_the_model_did_not_fit_in_memory(indexed_workspace, monkeypatch):
    """モデルを読めなかったことは、サーバーが終わるまで覚えている。メモリが足りなかったときは、画面が、することを出せるように、
    わけの種類を付ける。"""
    import context_foundation.search as search_module
    from context_foundation.embed import ModelNeedsMemory, ModelUnavailable
    state = UiState(load_config(indexed_workspace / ".cf" / "config.toml"), editor=None)
    for error, cause in ((ModelNeedsMemory("PC のメモリが足りません(RuntimeError: bad allocation)"), "memory"),
                         (MemoryError("Unable to allocate 9 GiB"), "memory"), (MemoryError(), "memory"),
                         (ModelUnavailable("モデルが見つかりません"), None), (RuntimeError("壊れています"), None)):
        def fail(cfg, error=error):
            raise error
        monkeypatch.setattr(search_module, "make_embedder", fail)
        state.start_warm_up().join(60)
        emb = state.status()["embedding"]
        assert emb["state"] == "unavailable" and emb.get("cause") == cause, emb
        assert (str(error) or "MemoryError") in emb["reason"] and not emb["reason"].endswith(": "), emb


def test_a_request_line_that_cannot_be_split_is_400(ui, monkeypatch, capsys):
    """GET http://[/api/status のような、分けられない要求行でも、応答なしで切らずに 400 を返す(記録も書ける)。"""
    import socket

    import context_foundation.webui as webui
    monkeypatch.setattr(webui, "TRACE", True)
    for method in ("GET", "POST", "HEAD"):
        s = socket.create_connection(("127.0.0.1", ui.port), timeout=10)
        try:
            s.sendall(f"{method} http://[/api/status HTTP/1.1\r\nHost: 127.0.0.1:{ui.port}\r\n"
                      f"X-CF-Token: {ui.token}\r\nContent-Length: 0\r\n\r\n".encode("ascii"))
            got = b""
            while not got.endswith(b"\r\n\r\n") and b"\r\n\r\n" not in got:
                chunk = s.recv(4096)
                if not chunk:
                    break
                got += chunk
            assert got.startswith(b"HTTP/1.1 400"), (method, got[:80])
        finally:
            s.close()
    err = capsys.readouterr().err
    assert "trace GET ? 400" in err and ui.token not in err


def test_an_index_with_a_broken_meta_is_503_everywhere(tmp_path, corpus_copy):
    """meta の stats が JSON でない・欠けている索引は、search・status・open のどれも 503 no_index にそろえる
    (問いの誤りの 400 や、サーバーの誤りの 500 にしない)。知らない source は、これまでどおり 400。"""
    import sqlite3
    from contextlib import closing

    from context_foundation.indexer import build_index
    ws = tmp_path / "ws"
    cfg = load_config(write_config(ws, corpus=corpus_copy))
    build_index(cfg, use_embedding=False, progress=False, log=lambda s: None)
    ui = start(load_config(find_config(None, start=ws)), warm=False)
    try:
        status, r = api(ui, "/api/search?q=buffer&mode=keyword&source=nope")
        assert (status, r["error"]["code"]) == (400, "unknown_source")
        for broken in ("not json", None):
            with closing(sqlite3.connect(cfg.index_path)) as db:
                if broken is None:
                    db.execute("DELETE FROM meta WHERE key = 'stats'")
                else:
                    db.execute("UPDATE meta SET value = ? WHERE key = 'stats'", (broken,))
                db.commit()
            os.utime(cfg.index_path)
            for path in ("/api/status", "/api/search?q=buffer&mode=keyword"):
                status, r = api(ui, path)
                assert (status, r["error"]["code"]) == (503, "no_index"), (broken, path, status, r)
            status, r = post_open(ui, {"source": "engine", "path": "Core/JobScheduler.cpp", "line": 1})
            if broken is not None:              # meta が JSON でなければ、open も読めない(503)
                assert (status, r["error"]["code"]) == (503, "no_index"), (broken, r)
            else:                               # stats が欠けているだけなら、open は stats を使わないので開ける
                assert status in (200, 503), r
    finally:
        stop(ui)


def test_cross_site_requests_are_refused_even_with_the_token(ui):
    """ほかのサイトから起こされた要求(Sec-Fetch-Site: cross-site)は、合言葉が合っていても受けない。最上位の遷移
    (none)と、この画面の中から(same-origin)は通す。静的なファイルと favicon には CORP: same-origin を付ける。"""
    status, _, _ = request(ui, "GET", f"/?t={ui.token}", headers={"Sec-Fetch-Site": "cross-site"})
    assert status == 403
    status, _, _ = request(ui, "GET", "/api/status", token=True, headers={"Sec-Fetch-Site": "cross-site"})
    assert status == 403
    status, _, _ = request(ui, "GET", "/app.js", headers={"Sec-Fetch-Site": "cross-site"})
    assert status == 403
    status, _, _ = request(ui, "GET", f"/?t={ui.token}",
                           headers={"Sec-Fetch-Site": "none", "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate"})
    assert status == 200
    status, _ = api(ui, "/api/status", headers={"Sec-Fetch-Site": "same-origin"})
    assert status == 200
    for path in ("/app.js", "/app.css", "/i18n.js", "/favicon.ico"):
        status, headers, _ = request(ui, "GET", path, headers={"Sec-Fetch-Site": "same-origin"})
        assert status in (200, 204) and headers.get("cross-origin-resource-policy") == "same-origin", path


# ---- 設定の表示と、進み具合(0.7.3)

def test_activity_is_quiet_and_light_when_nothing_runs(ui):
    status, act = api(ui, "/api/activity")
    assert status == 200
    assert act["busy"] is False and act["build"] is None
    assert act["index_stamp"] and act["index_stamp"] == api(ui, "/api/status")[1]["index_stamp"]


def test_a_watching_poll_does_not_keep_the_server_alive_unless_something_runs(ui, monkeypatch):
    ui.server.last_seen = 0.0
    assert api(ui, "/api/activity?watch=1")[0] == 200
    assert ui.server.last_seen == 0.0                   # 何も走っていなければ、数え直さない
    assert request(ui, "GET", "/api/activity?watch=1")[0] == 403      # 合言葉は要る
    monkeypatch.setattr(ui.state, "activity", lambda: {"busy": True, "auto_update": None, "auto_update_text": None,
                                                       "build": {"pid": 1}, "index_stamp": ""})
    assert api(ui, "/api/activity?watch=1")[0] == 200
    assert ui.server.last_seen > 0.0                    # 走っている間は、見ているだけでも数え直す
    ui.server.last_seen = 0.0
    monkeypatch.undo()
    assert api(ui, "/api/activity")[0] == 200           # watch を付けない問い合わせは、いつも数え直す
    assert ui.server.last_seen > 0.0


def test_status_shows_a_running_auto_update_with_why_and_how_far(ui, indexed_workspace):
    import os
    import time

    from context_foundation import autoindex
    cf = indexed_workspace / ".cf"
    state, log = cf / autoindex.STATE_NAME, cf / autoindex.LOG_NAME
    try:
        state.write_text(json.dumps({"state": "running", "pid": os.getpid(), "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                                     "phase": "updating", "reason": "変わったファイルがあります(engine:a.cpp など)"}),
                         encoding="utf-8")
        log.write_text("[00:00:01] 取り込み中: 1,087 ファイル / 15,369 passage(11%、残り 約 95 秒)\n", encoding="utf-8")
        act = api(ui, "/api/activity")[1]
        assert act["busy"] is True and act["build"] is None
        au = act["auto_update"]
        assert au["phase"] == "updating" and "変わったファイル" in au["reason"]
        assert au["progress"] == {"phase": "ingest", "files": 1087, "percent": 11, "eta_seconds": 95}
        assert api(ui, "/api/status")[1]["busy"] is True
    finally:
        state.unlink(missing_ok=True)
        log.unlink(missing_ok=True)
    assert api(ui, "/api/activity")[1]["busy"] is False


def test_a_manual_build_is_reported_apart_from_the_auto_update(ui, indexed_workspace):
    import os

    from context_foundation import autoindex
    cf = indexed_workspace / ".cf"
    cfg = ui.state.cfg
    # ほかのプロセスの索引づくり(<索引>.tmp-<pid>)。生きている pid として、親のプロセスを使う
    pid = os.getppid()
    tmp = cfg.index_path.with_name(cfg.index_path.name + f".tmp-{pid}")
    log = cf / autoindex.BUILD_LOG_NAME
    try:
        tmp.write_bytes(b"")
        act = api(ui, "/api/activity")[1]
        assert act["busy"] is True and act["build"] == {"pid": pid}      # ログが無ければ、進み具合は付かない
        log.write_text("[00:00:02] 埋め込み中: 500 / 2,000 passage(25%、残り 約 30 秒)\n", encoding="utf-8")
        act = api(ui, "/api/activity")[1]
        assert act["build"]["progress"] == {"phase": "embed", "done": 500, "total": 2000, "percent": 25, "eta_seconds": 30}
        # 同じ pid の自動の更新が走っているときは、自動の更新として出す(2 つに数えない)
        assert autoindex.read_build(cfg, {"state": "running", "pid": pid}) is None
    finally:
        tmp.unlink(missing_ok=True)
        log.unlink(missing_ok=True)


def test_settings_lists_the_index_the_folders_and_the_model_without_loading_it(ui, indexed_workspace):
    status, st = api(ui, "/api/settings")
    assert status == 200
    assert st["workspace"]["path"] == str(indexed_workspace)
    assert st["config_kind"] in ("stored", "toml")
    assert st["index"]["path"].endswith("index.db") and st["index"]["files"] > 0
    assert st["sources"] and all(s["in_config"] and s["exists"] and s["files"] is not None for s in st["sources"])
    assert sum(s["files"] for s in st["sources"]) == st["index"]["files"]
    emb = st["embedding"]
    assert emb["enabled"] is True and emb["user_settings"]
    assert emb["model"]["name"] and isinstance(emb["model"]["installed"], bool)
    assert emb["model"]["folder_source"] in ("config", "user", "cache")
    # 画面はモデルを取得しない。取得のコマンドを案内する(0.8.5 から。写せるように、そのまま打てる形)
    assert emb["download_command"].endswith(" model download")
    assert st["busy"] is False and st["build"] is None
    assert request(ui, "GET", "/api/settings")[0] == 403


# ---- 索引づくりを画面から(0.7.4): 索引が無くても開く・POST /api/index・止める

def post_json(ui, path, payload, *, origin=True, headers=None):
    h = {"Content-Type": "application/json"}
    if origin:
        h["Origin"] = f"http://127.0.0.1:{ui.port}"
    h.update(headers or {})
    status, _, out = request(ui, "POST", path, token=True, body=json.dumps(payload).encode("utf-8"), headers=h)
    try:
        return status, json.loads(out.decode("utf-8"))
    except ValueError:                  # 入口の守りが断ったときは、JSON ではない
        return status, None


def start_empty(ws):
    """索引がまだ無い作業フォルダで、サーバーを起こす。"""
    state = UiState(None, workspace=ws, editor=None)
    server = UiServer(state)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
    return SimpleNamespace(server=server, state=state, token=server.token, port=server.port)


def wait_idle(ui, seconds=120):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        act = api(ui, "/api/activity")[1]
        if not act["busy"]:
            return act
        time.sleep(0.2)
    raise AssertionError("索引づくりが終わりません")


def wait_built(ui):
    """索引づくりが終わるまで待ち、できたことを確かめて、その様子を返す。できていなければ、ログの終わりも出す
    (プロセスが途中で消えると、様子は「止まった」だけで、わけはログにしか残らない)。"""
    from context_foundation import indexjob
    job = wait_idle(ui)["job"]
    assert job["result"] == "ok", (job, indexjob._log_tail(ui.state.cf_dir / indexjob.LOG_NAME))
    return job


def test_the_server_can_be_restarted_on_the_same_port_right_after_a_request(tmp_path):
    """用意のあとの起こし直し: 前のサーバーが応えた直後でも、同じ番号で待ち受けられる。

    Linux は、前のサーバーの側にも SO_REUSEADDR が付いていないと断る(0.7.5 は、ここで Address already in use に
    なった)。Windows では、付けない(ほかのプロセスに番号を横取りさせない)。"""
    from context_foundation.webui import _bind

    assert UiServer.allow_reuse_address is (os.name != "nt")
    first = start_empty(tmp_path)
    port, token = first.port, first.token
    # サーバーが先に閉じるつながりを、1 つ残す(サーバーの番号の側に、閉じた後の待ちが残る)
    assert api(first, "/api/status", headers={"Connection": "close"})[0] == 200
    time.sleep(0.3)
    stop(first)
    again = _bind(UiState(None, workspace=tmp_path, editor=None), port, token, True)
    try:
        assert again.port == port and again.token == token
    finally:
        again.server_close()


def test_without_an_index_the_page_opens_and_offers_the_folders(corpus_copy):
    (corpus_copy / "node_modules").mkdir()            # 候補に出さない名前
    (corpus_copy / ".hidden").mkdir()
    server = start_empty(corpus_copy)
    try:
        status, st = api(server, "/api/status")
        assert status == 200 and st["no_index"] is True and st["index"] is None and st["config"] is None
        assert st["modes"] == [] and st["busy"] is False and st["job"] is None and st["index_stamp"] == ""
        assert st["workspace"]["name"] == corpus_copy.name
        d = api(server, "/api/settings")[1]
        assert d["no_index"] is True and d["preset"] is None and d["sources"] == []
        assert d["index_place"] == str(corpus_copy / ".cf" / "index.db")
        # 直下のフォルダを、すべて選んだ形で出す(道具のフォルダと、. で始まるものは出さない)
        assert d["folders"] == {"items": [{"path": n, "checked": True, "exists": True, "listed": True}
                                          for n in ("app", "docs", "engine")], "whole": False, "omitted": 0}
        assert d["embedding"]["index_model"] is None
        assert d["embedding"]["download_command"].endswith(" model download")   # 索引の前でも、取得の道を出せる
        # 検索と、エディターで開くのは、まだできない
        status, body = api(server, "/api/search?q=buffer")
        assert status == 409 and body["error"]["code"] == "no_index_yet"
        status, body = post_open(server, {"source": "engine", "path": "a.cpp", "line": 1})
        assert status == 409 and body["error"]["code"] == "no_index_yet"
        # 索引が無いのに、更新は頼めない
        status, body = post_json(server, "/api/index", {"action": "update"})
        assert status == 409 and body["error"]["code"] == "no_index_yet"
        assert not (corpus_copy / ".cf").exists()         # 見ただけでは、何も作らない
    finally:
        stop(server)


def test_a_settings_file_without_an_index_is_offered_as_it_is(tmp_path):
    ws = tmp_path / "ws"
    write_config(ws)
    server = start_empty(ws)
    try:
        d = api(server, "/api/settings")[1]
        assert d["no_index"] is True and d["preset"]["error"] is None
        assert [s["id"] for s in d["preset"]["sources"]] == ["engine", "app", "docs"]
        status, body = post_json(server, "/api/index", {"action": "create", "dry_run": True})
        assert status == 200 and body["started"] is False and body["result"] == "would_start"
        assert [s["id"] for s in body["plan"]["add"]] == ["engine", "app", "docs"]
    finally:
        stop(server)


def test_index_requests_must_come_from_this_page(ui):
    ask = {"action": "folders", "folders": ["nowhere"], "dry_run": True}
    # 合言葉だけでは受けない(Origin も Sec-Fetch-Site も無い = ページの外から)
    status, body = post_json(ui, "/api/index", ask, origin=False)
    assert status == 403 and body["error"]["code"] == "not_from_page"
    status, body = post_json(ui, "/api/index/stop", {}, origin=False)
    assert status == 403 and body["error"]["code"] == "not_from_page"
    # ほかの origin は、前からの守りが断る
    status, _ = post_json(ui, "/api/index", ask, origin=False, headers={"Origin": "http://evil.example"})
    assert status == 403
    # 合言葉が無ければ、Origin があっても断る
    status, _, _ = request(ui, "POST", "/api/index", body=json.dumps(ask).encode(),
                           headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{ui.port}"})
    assert status == 403
    # このページからなら、中身を確かめるところまで進む(Origin でも、Sec-Fetch-Site でも)
    status, body = post_json(ui, "/api/index", ask)
    assert status == 400 and body["error"]["code"] == "bad_folder"
    status, body = post_json(ui, "/api/index", ask, origin=False, headers={"Sec-Fetch-Site": "same-origin"})
    assert status == 400 and body["error"]["code"] == "bad_folder"
    # JSON でなければ受けない(フォームからの送信を通さない)
    status, _, _ = request(ui, "POST", "/api/index", token=True, body=b"action=update",
                           headers={"Content-Type": "application/x-www-form-urlencoded",
                                    "Origin": f"http://127.0.0.1:{ui.port}"})
    assert status == 415 or status == 400


def test_index_requests_are_checked_before_anything_starts(ui, indexed_workspace):
    from context_foundation import indexjob
    for bad in ({}, {"action": "delete"}, {"action": ["update"]}, [], "update"):
        status, body = post_json(ui, "/api/index", bad)
        assert status == 400 and body["error"]["code"] == "bad_request", bad
    for folders in (None, [], "app", [""], [3], ["a\nb"], ["x"] * 65, ["y" * 9000]):
        status, body = post_json(ui, "/api/index", {"action": "folders", "folders": folders, "dry_run": True})
        assert status == 400 and body["error"]["code"] == "bad_request", folders
    status, body = post_json(ui, "/api/index", {"action": "create", "folders": ["app"]})
    assert status == 409 and body["error"]["code"] == "has_index"
    assert indexjob.read_job(indexed_workspace / ".cf") is None        # ここまで、何も始めていない


def test_changing_folders_is_planned_first_and_refuses_while_something_runs(tmp_path, corpus_copy):
    import os

    from context_foundation import indexjob
    from context_foundation.indexer import build_index
    from context_foundation.sysinfo import process_start_id
    ws = tmp_path / "ws"
    cfg = load_config(write_config(ws, corpus_copy))
    build_index(cfg, progress=False, log=lambda s: None)
    server = start(cfg, warm=False)
    try:
        folders = [str(corpus_copy / n) for n in ("engine", "app", "docs")]
        d = api(server, "/api/settings")[1]
        # 作業フォルダの外にある source は、一覧に足して、選んだ形で出す
        assert [(i["path"], i["checked"], i["listed"]) for i in d["folders"]["items"]] == [(f, True, False) for f in folders]
        status, body = post_json(server, "/api/index", {"action": "folders", "folders": folders, "dry_run": True})
        assert status == 200 and body == {"started": False, "result": "unchanged", "plan": body["plan"]}
        status, body = post_json(server, "/api/index", {"action": "folders", "folders": folders[:2], "dry_run": True})
        assert status == 200 and body["started"] is False and body["result"] == "would_start"
        assert [s["id"] for s in body["plan"]["keep"]] == ["engine", "app"] and body["plan"]["add"] == []
        assert [s["id"] for s in body["plan"]["remove"]] == ["docs"]
        assert "docs" in (ws / ".cf" / "config.toml").read_text(encoding="utf-8")       # 確かめるだけでは、書き換えない
        # この画面から始めた索引づくりが走っている間(様子のファイルに、生きている pid)は、始めない
        cf = ws / ".cf"
        indexjob._write(indexjob.state_path(cf), {
            "id": "abc", "action": "update", "pid": os.getpid(), "start_id": process_start_id(os.getpid()),
            "started": indexjob._now(), "state": "running"})
        act = api(server, "/api/activity")[1]
        assert act["busy"] is True and act["build"]["stoppable"] is True and act["build"]["action"] == "update"
        assert act["job"]["state"] == "running"
        for ask in ({"action": "update"}, {"action": "rebuild"}, {"action": "folders", "folders": folders[:2]}):
            status, body = post_json(server, "/api/index", ask)
            assert status == 409 and body["error"]["code"] == "busy", ask
        # プロセスがいなくなっていれば、止まったものとして出す(走っているとは言わない)
        indexjob._write(indexjob.state_path(cf), {"id": "abc", "action": "update", "pid": 2 ** 22 + 12345,
                                                 "started": indexjob._now(), "state": "running"})
        act = api(server, "/api/activity")[1]
        assert act["busy"] is False and act["job"]["state"] == "stopped"
        assert post_json(server, "/api/index/stop", {}) == (200, {"stopped": False})
        assert api(server, "/api/activity")[1]["job"]["state"] == "stopped"       # 止めるものが無かった。止めたとは言わない
    finally:
        stop(server)


def test_a_build_being_stopped_is_not_shown_as_one_that_vanished(corpus_copy, monkeypatch):
    """止める操作は、プロセスを止めてから、止めたと書く。その間に読んだ画面にも、途中で消えたとは言わない。"""
    from context_foundation import indexjob
    from context_foundation.sysinfo import process_start_id
    server = start_empty(corpus_copy)
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        cf = corpus_copy / ".cf"
        cf.mkdir(exist_ok=True)
        (cf / indexjob.LOG_NAME).write_text("memory allocation of 340 bytes failed\n", encoding="utf-8")
        indexjob._write(indexjob.state_path(cf), {"id": "abc", "action": "create", "pid": p.pid, "state": "running",
                                                  "start_id": process_start_id(p.pid), "started": indexjob._now()})
        seen: list[dict] = []
        write = indexjob._write

        def slow(path, data):
            p.wait()
            seen.append(api(server, "/api/activity")[1]["job"])
            write(path, data)
        monkeypatch.setattr(indexjob, "_write", slow)
        assert post_json(server, "/api/index/stop", {}) == (200, {"stopped": True})
        seen.append(api(server, "/api/activity")[1]["job"])
        assert [(j["state"], j["result"], j.get("cause")) for j in seen] == [("done", "stopped", None)] * 2
        # 止めたのとは別の、後から始めたものが消えたときは、そう出す(ログは、始めた時刻より後に書かれたものだけを読む)
        started = indexjob._now()
        (cf / indexjob.LOG_NAME).write_text("memory allocation of 340 bytes failed\n", encoding="utf-8")
        write(indexjob.state_path(cf), {"id": "def", "action": "create", "pid": p.pid, "state": "running",
                                        "start_id": "x", "started": started})
        job = api(server, "/api/activity")[1]["job"]
        assert (job["state"], job["cause"]) == ("stopped", "memory")
    finally:
        p.kill()
        p.wait()
        stop(server)


def test_an_index_is_built_from_the_page_and_then_its_folders_changed(corpus_copy):
    server = start_empty(corpus_copy)
    try:
        status, body = post_json(server, "/api/index", {"action": "create", "folders": ["nope"]})
        assert status == 400 and body["error"]["code"] == "bad_folder"
        status, body = post_json(server, "/api/index", {"action": "create", "folders": ["app", "engine"]})
        assert status == 200 and body["started"] is True and body["job"]["action"] == "create"
        job = wait_built(server)
        assert job["state"] == "done" and job["code"] == 0, job
        # できた索引を、そのまま使い始める(開き直さなくてよい)
        st = api(server, "/api/status")[1]
        assert st["no_index"] is False and [s["id"] for s in st["index"]["sources"]] == ["app", "engine"]
        assert st["job"]["result"] == "ok"
        status, body = api(server, "/api/search?q=buffer+pool&mode=keyword")
        assert status == 200 and body["passages"]
        d = api(server, "/api/settings")[1]
        assert d["config_kind"] == "stored"
        assert [(i["path"], i["checked"]) for i in d["folders"]["items"]] == [("app", True), ("docs", False), ("engine", True)]
        # フォルダを替える(索引に持たせた設定)。替わったあと、画面の一覧も新しい設定になる
        status, body = post_json(server, "/api/index", {"action": "folders", "folders": ["app", "docs"]})
        assert status == 200 and body["started"] is True
        assert [s["id"] for s in body["plan"]["remove"]] == ["engine"] and body["plan"]["add"] == [{"id": "docs", "root": "docs"}]
        wait_built(server)
        d = api(server, "/api/settings")[1]
        assert [s["id"] for s in d["sources"]] == ["app", "docs"]
        assert [(i["path"], i["checked"]) for i in d["folders"]["items"]] == [("app", True), ("docs", True), ("engine", False)]
        # 更新と、作り直し
        for action in ("update", "rebuild"):
            status, body = post_json(server, "/api/index", {"action": action})
            assert status == 200 and body["started"] is True, action
            wait_built(server)
    finally:
        stop(server)


def test_ui_workspace_opens_a_folder_that_has_no_index_yet(tmp_path, corpus_copy):
    p = ui_process(tmp_path, "--workspace", str(corpus_copy), "--idle-minutes", "0.02")
    try:
        info = ready_line(p)
        conn = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=30)
        conn.request("GET", "/api/status", headers={"X-CF-Token": info["url"].split("?t=")[1]})
        st = json.loads(conn.getresponse().read())
        conn.close()
        assert st["no_index"] is True and st["workspace"]["path"] == str(corpus_copy.resolve())
        assert p.wait(timeout=60) == 0
    finally:
        if p.poll() is None:
            p.kill()
        p.communicate()
    # --config とは、同時に使えない。無いフォルダは、開かない
    r = subprocess.run([sys.executable, "-m", "context_foundation", "ui", "--json", "--no-open", "--workspace",
                        str(corpus_copy), "--config", str(tmp_path / "x.toml")], cwd=tmp_path, env=ENV,
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 2 and r.stdout == ""
    r = subprocess.run([sys.executable, "-m", "context_foundation", "ui", "--json", "--no-open", "--workspace",
                        str(tmp_path / "missing")], cwd=tmp_path, env=ENV,
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 2 and r.stdout == ""


def test_ui_workspace_uses_the_index_when_there_is_one(indexed_workspace, tmp_path):
    p = ui_process(tmp_path, "--workspace", str(indexed_workspace), "--idle-minutes", "0.02")
    try:
        info = ready_line(p)
        conn = http.client.HTTPConnection("127.0.0.1", info["port"], timeout=30)
        conn.request("GET", "/api/status", headers={"X-CF-Token": info["url"].split("?t=")[1]})
        st = json.loads(conn.getresponse().read())
        conn.close()
        assert st["no_index"] is False and st["index"]["files"] > 0
        assert p.wait(timeout=60) == 0
    finally:
        if p.poll() is None:
            p.kill()
        p.communicate()


def _capture_jobs(monkeypatch):
    """索引づくりを始めるところを差し替えて、渡されたコマンドを集める。"""
    from context_foundation import indexjob
    seen: list = []

    def fake_start(cf_dir, action, commands):
        seen.append((action, commands))
        return {"id": "j", "state": "running", "action": action}

    monkeypatch.setattr(indexjob, "start", fake_start)
    return seen


def test_a_folder_named_tilde_is_the_folder_in_the_workspace_not_the_home_folder(tmp_path, monkeypatch):
    """索引づくりの CLI と設定は、~ で始まるフォルダを家のフォルダに読み替える。画面は、作業フォルダの直下の名前を
    出して確かめるので、~ で始まる名前は、読み替えられない形(./~…)で出し、欄に打たれた ~ は、作業フォルダの中の
    場所として(絶対パスで)渡す。"""
    ws = tmp_path / "ws"
    for name in ("~", "~backup", "src"):
        (ws / name).mkdir(parents=True)
    seen = _capture_jobs(monkeypatch)
    server = start_empty(ws)
    try:
        assert [i["path"] for i in api(server, "/api/settings")[1]["folders"]["items"]] == ["src", "./~", "./~backup"]
        status, body = post_json(server, "/api/index", {"action": "create", "folders": ["./~", "./~backup", "src"]})
        assert status == 200 and body["started"] is True
        assert seen == [("create", [["index", "--workspace", str(ws), "./~", "./~backup", "src"]])]
        # 欄に ~ と打ったものも、作業フォルダの中の場所(家のフォルダではない)
        status, body = post_json(server, "/api/index", {"action": "create", "folders": ["~", "src"]})
        assert status == 200 and seen[-1] == ("create", [["index", "--workspace", str(ws), str(ws / "~"), "src"]])
        assert [a["root"] for a in body["plan"]["add"]] == ["~", "src"]          # 画面には、打った名前のまま
        # 作業フォルダに無い ~ の名前は、家のフォルダに読み替えずに断る
        status, body = post_json(server, "/api/index", {"action": "create", "folders": ["~/nowhere"]})
        assert status == 400 and body["error"]["code"] == "bad_folder"
    finally:
        stop(server)


def test_a_tilde_folder_stays_in_the_workspace_through_the_stored_settings(tmp_path):
    """~ という名前のフォルダを source にした設定は、索引に保存して読み直しても、作業フォルダの中を指す
    (0.8.0 までは、相対パス ~ と書き、読むときに家のフォルダに読み替えていた)。"""
    from context_foundation.config import _config_from_data, config_data, new_config, source_root, typed_path
    ws = tmp_path / "ws"
    for name in ("~", "~old", "src"):
        (ws / name).mkdir(parents=True)
    for given in (["./~", "./~old", "src"], [str(ws / "~"), str(ws / "~old"), "src"]):
        cfg = new_config(ws, given)
        assert [s.root for s in cfg.sources] == [ws.resolve() / "~", ws.resolve() / "~old", ws.resolve() / "src"]
        stored = config_data(cfg)
        assert [s["root"] for s in stored["source"]] == ["./~", "./~old", "src"]
        again = _config_from_data(stored, cfg.config_path)
        assert [s.root for s in again.sources] == [s.root for s in cfg.sources]
    assert source_root(ws / "~", ws) == "./~" and source_root(ws / "src", ws) == "src"
    # ~ から書いたものは、今までどおり家のフォルダ
    assert typed_path("~") == Path.home() and typed_path("~/x") == Path.home() / "x"
    assert typed_path("./~") == Path("~") and not typed_path("./~").is_absolute()


def test_index_requests_with_an_odd_dry_run_or_folder_name_are_refused_not_started(ui, indexed_workspace, monkeypatch):
    seen = _capture_jobs(monkeypatch)
    for dry in ("yes", 1, None, [True]):                  # 真偽でない dry_run を、偽として読んで始めない
        status, body = post_json(ui, "/api/index", {"action": "update", "dry_run": dry})
        assert status == 400 and body["error"]["code"] == "bad_request", dry
    for name in ("src::$DATA", "a\x7fb", "con:"):          # パスとして読めない名前でも、500 にしない
        status, body = post_json(ui, "/api/index", {"action": "folders", "folders": [name], "dry_run": True})
        assert status == 400 and body["error"]["code"] in ("bad_folder", "bad_request"), (name, status, body)
    assert seen == []


def test_rebuilding_is_allowed_when_the_index_cannot_be_read(ui, monkeypatch):
    """索引を読めないとき、画面は「すべて作り直す」を案内する。その操作は断らない(ほかの操作は、読めないと断る)。"""
    from context_foundation.webui import ApiError
    seen = _capture_jobs(monkeypatch)

    def broken():
        raise ApiError(503, "no_index", "索引を読めません")

    monkeypatch.setattr(ui.state, "status", broken)
    status, body = post_json(ui, "/api/index", {"action": "update"})
    assert status == 503 and body["error"]["code"] == "no_index" and seen == []
    status, body = post_json(ui, "/api/index", {"action": "rebuild"})
    assert status == 200 and body["started"] is True
    assert [a for a, _ in seen] == ["rebuild"] and seen[0][1][0][-1] == "--full"


def test_a_job_started_from_another_page_is_busy_and_reasons_hide_paths(ui, monkeypatch):
    from context_foundation import indexjob

    def busy(*a, **k):
        raise indexjob.JobBusy("ほかの画面から始めたものが、もう走っています")

    monkeypatch.setattr(indexjob, "start", busy)
    status, body = post_json(ui, "/api/index", {"action": "update"})
    assert status == 409 and body["error"]["code"] == "busy"
    # 始めた答えに入る失敗のわけからも、絶対パスを伏せる
    failed = {"id": "j", "state": "done", "result": "failed", "message": r"cannot read D:\work\secret-project\.cf\index.db"}
    monkeypatch.setattr(indexjob, "start", lambda *a, **k: dict(failed))
    status, body = post_json(ui, "/api/index", {"action": "update"})
    assert status == 200 and "secret-project" not in json.dumps(body) and "<path>" in body["job"]["message"]


def test_the_editor_is_not_given_the_secrets_of_this_page(monkeypatch):
    import subprocess as sp

    from context_foundation import webui
    seen: dict = {}
    monkeypatch.setattr(sp, "Popen", lambda argv, **kw: seen.update(kw))
    for name in ("CF_UI_TOKEN", "CF_UI_HANDOVER", "CF_UI_RESTARTED", "CF_UI_KIND", "cf_ui_bare"):
        monkeypatch.setenv(name, "secret-value")
    monkeypatch.setenv("CF_HOME", "kept")
    monkeypatch.setenv("ELECTRON_RUN_AS_NODE", "1")
    webui.launch_detached(["code", "--goto", "a.py:1"])
    env = seen["env"]
    assert not [k for k in env if k.upper().startswith("CF_UI_")] and "ELECTRON_RUN_AS_NODE" not in env
    assert env["CF_HOME"] == "kept" and "secret-value" not in env.values()


def test_a_page_restarted_after_setup_keeps_its_folder_when_there_is_no_index(tmp_path):
    """用意の前の画面を、索引の無いフォルダで開いていた。用意が済んで起こし直されても、同じフォルダで続ける
    (0.8.0 までは、索引が無いと言って 3 で終わり、開いていた画面が閉じた)。"""
    ws = tmp_path / "ws"
    ws.mkdir()
    handover = tmp_path / "handover.json"
    r = subprocess.run([sys.executable, "-m", "context_foundation", "ui", "--json", "--no-open"], cwd=ws, env=ENV,
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 3 and r.stdout == ""            # 起こし直しでなければ、今までどおり
    env = dict(ENV, CF_UI_RESTARTED="1", CF_UI_HANDOVER=str(handover), CF_UI_TOKEN="t" * 43)
    p = subprocess.Popen([sys.executable, "-m", "context_foundation", "ui", "--json", "--no-open", "--idle-minutes", "0"],
                         cwd=ws, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 60
        port = None
        while port is None and time.monotonic() < deadline and p.poll() is None:
            try:                                           # 作られてから中が書かれるまでの間は、空のことがある
                port = json.loads(handover.read_text(encoding="utf-8"))["port"]
            except (OSError, ValueError, KeyError):
                time.sleep(0.1)
        assert port is not None
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        conn.request("GET", "/api/status", headers={"X-CF-Token": "t" * 43})
        st = json.loads(conn.getresponse().read())
        conn.close()
        assert st["no_index"] is True and Path(st["workspace"]["path"]) == ws.resolve()
        assert not (ws / ".cf").exists()                   # 開いただけでは、何も作らない
    finally:
        p.kill()
        p.communicate()


def test_ui_with_an_index_whose_settings_cannot_be_read_exits_like_a_missing_index(tmp_path):
    """索引に持たせた設定を読めない(索引が壊れている)ときは、索引を読めないときの 3(拡張が、作り直しを案内する)。"""
    ws = tmp_path / "ws"
    (ws / ".cf").mkdir(parents=True)
    (ws / ".cf" / "index.db").write_bytes(b"this is not an index")
    for args in ((), ("--workspace", str(ws))):
        r = subprocess.run([sys.executable, "-m", "context_foundation", "ui", "--json", "--no-open", *args], cwd=ws,
                           env=ENV, capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert r.returncode == 3 and r.stdout == "" and "Traceback" not in r.stderr, (args, r.stderr)


def test_an_index_that_holds_its_own_settings_and_cannot_be_read_is_not_sent_to_a_doomed_rebuild(tmp_path, monkeypatch):
    """設定も索引の中にある形(既定)で、索引が読めなくなったとき: 「すべて作り直す」は、CLI が設定を読めずに終わる
    ので、始める前に断る。索引のファイルを消すか名前を変えると、開いたままの画面が、索引がまだ無い形に戻り、
    そこから作り直せる。"""
    from context_foundation import indexjob
    from context_foundation.webui import ApiError
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    env = dict(ENV, CF_HOME=str(tmp_path / "home"), CF_AUTO_INDEX="0")
    r = subprocess.run([sys.executable, "-m", "context_foundation", "index", "--workspace", str(ws), "src"],
                       env=env, capture_output=True, text=True, encoding="utf-8", timeout=300)
    assert r.returncode == 0, r.stderr
    index = ws / ".cf" / "index.db"
    state = UiState(load_config(index), editor=None)
    assert state.status()["no_index"] is False
    started: list = []
    monkeypatch.setattr(indexjob, "start", lambda cf, action, commands, **kw: started.append(commands) or {"id": "j"})
    index.write_bytes(b"this is not a database")
    for path in (index.with_name("index.db-wal"), index.with_name("index.db-shm")):
        path.unlink(missing_ok=True)
    with pytest.raises(ApiError) as e:
        state.status()
    assert e.value.status == 503 and e.value.code == "no_index"
    with pytest.raises(ApiError) as e:
        state.start_index({"action": "rebuild"})
    assert e.value.status == 409 and e.value.code == "index_unreadable" and started == []
    assert "index.db" in e.value.message
    # 名前を変えると、索引がまだ無い形に戻る(サーバーは、そのまま)
    wait_counted(state)
    index.rename(index.with_name("index.db.broken"))
    st = state.status()
    assert st["no_index"] is True and st["config"] is None
    assert state.settings()["no_index"] is True
    out = state.start_index({"action": "create", "folders": ["src"]})
    assert out["started"] is True and started == [[["index", "--workspace", str(ws), "src"]]]


def test_a_missing_index_under_a_settings_file_stays_rebuildable(tmp_path, monkeypatch):
    """設定ファイル(config.toml)の形では、索引が読めなくても、設定は残っている。「すべて作り直す」を、そのまま
    通す。索引のファイルが消えれば、索引がまだ無い形に戻り、設定ファイルの検索するフォルダで作れる。"""
    from context_foundation import indexjob
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    (ws / ".cf").mkdir()
    config = ws / ".cf" / "config.toml"
    config.write_text('[[source]]\nid = "src"\nroot = "src"\n', encoding="utf-8")
    env = dict(ENV, CF_HOME=str(tmp_path / "home"), CF_AUTO_INDEX="0")
    r = subprocess.run([sys.executable, "-m", "context_foundation", "index", "--config", str(config)],
                       env=env, capture_output=True, text=True, encoding="utf-8", timeout=300)
    assert r.returncode == 0, r.stderr
    cfg = load_config(config)
    state = UiState(cfg, editor=None)
    assert state.status()["no_index"] is False
    Path(cfg.index_path).write_bytes(b"this is not a database")
    assert state.release() is False and state.cfg is not None
    started: list = []
    monkeypatch.setattr(indexjob, "start", lambda cf, action, commands, **kw: started.append(commands) or {"id": "j"})
    assert state.start_index({"action": "rebuild"})["started"] is True
    assert started == [[["index", "--config", str(cfg.config_path), "--full"]]]
    # CF_CONFIG で設定を指しているときは、索引のファイルが消えても、索引がまだ無い形に戻らない(画面から作る
    # コマンドは --workspace で、CF_CONFIG と同時には使えない)
    aside = Path(cfg.index_path).with_name("aside.db")
    wait_counted(state)                         # start_index も、数えるスレッドを始める
    os.replace(cfg.index_path, aside)
    monkeypatch.setenv("CF_CONFIG", str(config))
    assert state.release() is False and state.cfg is not None
    monkeypatch.delenv("CF_CONFIG")
    os.replace(aside, cfg.index_path)
    Path(cfg.index_path).unlink()
    assert state.status()["no_index"] is True and state.cfg is None
    assert state.start_index({"action": "create"})["started"] is True
    assert started[-1] == [["index", "--config", str(cfg.config_path)]]
