"""検索の画面(ctxf ui)を、本物のブラウザー(Playwright の Chromium)で動かして確かめる。

サーバーは test_webui.py と同じく、このプロセスの中で起こす(フィクスチャのコーパスの索引と、テスト用の埋め込み)。
Playwright が無い環境では、集めない(tests/conftest.py)。Chromium が無ければ飛ばす。CI では、ui-e2e の
ジョブが両方を入れて流す。
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time

import pytest

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect, sync_playwright

import context_foundation.search as search_module
from context_foundation import autoindex, embed, indexjob
from context_foundation.config import find_config, load_config
from context_foundation.sysinfo import process_start_id
from context_foundation.webui import BareState, UiState

from test_auto_index import dead_pid
from test_webui import start, start_empty, stop

pytestmark = pytest.mark.e2e

# 混んだ PC では、ファイルの読み書きやプロセスの起動が、数十秒止まることがある(そのために落ちた)。出たところで進むので、
# 長くしても、通るときの時間は変わらない
expect.set_options(timeout=30_000)
WATCH = 60_000                  # 画面が、数秒おきに見に行って気づくもの


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except PlaywrightError as e:          # ブラウザーの本体が入っていない
            pytest.skip(f"Chromium を起こせません(python -m playwright install chromium): {e}")
        yield b
        b.close()


@pytest.fixture
def server(indexed_workspace):
    ui = start(load_config(find_config(None, start=indexed_workspace)))
    yield ui
    stop(ui)


@pytest.fixture
def open_page(browser):
    """ページを開く。テストの終わりに、開いた context を閉じる。"""
    contexts = []

    def opener(ui, *, hash_="", width=1280, height=800, scheme="dark", locale="ja-JP", init=None):
        ctx = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme, locale=locale)
        contexts.append(ctx)
        if init:                                      # ページの script より先に流す(fetch を包む、など)
            ctx.add_init_script(init)
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.goto(f"http://127.0.0.1:{ui.port}/?t={ui.token}{hash_}")
        page.errors = errors
        return page

    yield opener
    for ctx in contexts:
        ctx.close()


@pytest.fixture
def records(server):
    """索引づくりと自動の更新の記録(様子とログ)が無い .cf。終わりにも消す(作業フォルダは、ほかのテストと共有する)。"""
    cf = server.state.cf_dir

    def clear():
        for name in (indexjob.STATE_NAME, indexjob.LOG_NAME, autoindex.STATE_NAME, autoindex.LOG_NAME):
            for wait in (0.1, 0.3, 1, None):
                try:
                    (cf / name).unlink(missing_ok=True)
                    break
                except PermissionError:                     # Windows では、画面のサーバーが読んでいる間は消せない
                    if wait is None:
                        raise
                    time.sleep(wait)
    clear()
    yield cf
    clear()


@pytest.fixture
def sleeper():
    """索引づくりの代わりに走らせておく、何もしないプロセス。"""
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    yield p
    p.kill()
    p.wait()


def end(p):
    """途中で消えた形にする。親が wait するまで、Linux では pid が残る(生きているように見える)。"""
    p.kill()
    p.wait()


def search(page, q):
    page.fill("#q", q)
    page.press("#q", "Enter")
    expect(page.locator("#results .row").first).to_be_visible()


def test_results_are_grouped_by_file_and_the_first_one_opens_on_the_right(open_page, server):
    page = open_page(server)
    expect(page.locator("#q")).to_be_focused()
    search(page, "job scheduler worker thread")
    files = page.locator("#results .file")
    assert files.count() >= 2
    # ファイルの見出しは 1 ファイルに 1 つ(同じファイルが 2 度出ない)
    names = [files.nth(i).locator(".file-h").get_attribute("title") for i in range(files.count())]
    assert len(names) == len(set(names))
    # 件数の行: 件数・ファイル数・時間
    expect(page.locator("#count")).to_have_text(re.compile(r"\d+ 件 ・ \d+ ファイル ・ [\d.]+ 秒"))
    # 1 件目を選び、右に場所と本文(問いの語に印)
    first = page.locator("#results .row").first
    expect(first).to_have_class(re.compile(r"\bis-sel\b"))
    expect(page.locator("#pv .pv-loc")).to_contain_text(":")
    expect(page.locator("#pv .code mark").first).to_be_visible()
    # 前の画面の、札・順位・当たり方・行数の棒は出さない
    assert page.locator(".cn, .rank, .how, .lc, .cols").count() == 0
    assert page.errors == []


def test_keys_move_the_selection_and_escape_returns_to_the_query(open_page, server):
    page = open_page(server)
    search(page, "save game slot")
    page.press("#q", "ArrowDown")
    expect(page.locator("#r0")).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(page.locator("#r1")).to_be_focused()
    expect(page.locator("#results .row").nth(1)).to_have_class(re.compile(r"\bis-sel\b"))
    loc = page.locator("#pv .pv-loc").inner_text()
    page.keyboard.press("k")
    expect(page.locator("#r0")).to_be_focused()
    assert page.locator("#pv .pv-loc").inner_text() != loc
    page.keyboard.press("Escape")
    expect(page.locator("#q")).to_be_focused()
    assert page.errors == []


def test_the_mode_is_a_select_and_is_kept_in_the_url(open_page, server):
    page = open_page(server)
    mode = page.locator("#mode")
    expect(mode).to_have_value("hybrid")
    labels = [o.inner_text() for o in mode.locator("option").all()]
    assert labels == ["組み合わせ", "語の一致", "意味"]
    search(page, "save game slot")
    # 方法を替えると、その方法で引き直す
    with page.expect_response(lambda r: "/api/search?" in r.url and "mode=keyword" in r.url):
        mode.select_option("keyword")
    expect(page).to_have_url(re.compile(r"#.*mode=keyword"))
    expect(page.locator("#results .row").first).to_be_visible()
    # 方法を選ぶ欄で矢印キーを押しても、focus は結果の行へ移らない(値が替われば、その方法で引き直す)
    mode.focus()
    page.keyboard.press("ArrowDown")
    expect(mode).to_be_focused()
    expect(page.locator("#results .row").first).to_be_visible()
    assert page.errors == []


def test_the_folder_filter_opens_as_a_list_and_narrows_the_results(open_page, server):
    page = open_page(server)
    search(page, "save game slot")
    summary = page.locator("#filter-s")
    expect(summary).to_have_text("すべてのフォルダ")
    summary.click()
    expect(page.locator("#filter")).to_be_visible()
    page.locator('#filter [data-source="app"]').click()
    expect(page.locator('#filter [data-source="app"]')).to_have_attribute("aria-pressed", "false")
    expect(summary).to_have_text("2 個のフォルダ")
    expect(page).to_have_url(re.compile(r"#.*source="))
    expect(page.locator("#results .row").first).to_be_visible()
    titles = page.locator("#results .file-h").evaluate_all("hs => hs.map(h => h.title)")
    assert titles and not any(t.startswith("app/") for t in titles)
    # 外を押すと閉じる
    page.locator("#count").click()
    expect(page.locator("#filter")).to_be_hidden()
    assert page.errors == []


def test_the_folder_list_moves_with_arrows_and_closes_when_focus_leaves(open_page, server):
    page = open_page(server)
    search(page, "save game slot")
    page.locator("#filter-s").click()
    first = page.locator('#filter [data-source="engine"]')
    first.focus()
    sel = page.locator("#pv .pv-loc").inner_text()
    page.keyboard.press("ArrowDown")
    expect(page.locator('#filter [data-source="app"]')).to_be_focused()
    # 結果の選択は動かない
    expect(page.locator("#results .row").first).to_have_class(re.compile(r"\bis-sel\b"))
    assert page.locator("#pv .pv-loc").inner_text() == sel
    page.keyboard.press("ArrowUp")
    expect(first).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator("#filter")).to_be_hidden()
    expect(page.locator("#filter-s")).to_be_focused()
    # focus が外へ出ると閉じる
    page.locator("#filter-s").click()
    expect(page.locator("#filter")).to_be_visible()
    page.locator("#q").focus()
    expect(page.locator("#filter")).to_be_hidden()
    assert page.errors == []


def test_switching_views_moves_the_focus_and_hides_the_query_messages(open_page, server):
    page = open_page(server)
    page.press("#q", "Enter")                         # 空の問い: 検索欄の下に知らせ
    expect(page.locator("#q-msg")).to_be_visible()
    page.locator(".to-settings").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#setv")).to_be_focused()
    expect(page.locator("#q-msg")).to_be_hidden()
    page.locator(".to-search").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#q")).to_be_focused()
    assert page.errors == []


def test_settings_is_one_column_with_folded_details_and_a_way_back(open_page, server):
    page = open_page(server)
    page.locator(".to-settings").click()
    expect(page.locator("#setv")).to_be_visible()
    expect(page.locator("#find")).to_be_hidden()
    expect(page.locator("#setv .set-h")).to_have_text(["索引", "検索するフォルダ", "埋め込みモデル", "この PC の用意"])
    # 状態の行: 点と「使えます」
    expect(page.locator("#set-now")).to_contain_text("使えます")
    # 細かい情報は「詳しく」に畳む。開いたものは、描き直しても開いたまま
    details = page.locator("#setv details.more").first
    expect(details).not_to_have_attribute("open", "")
    expect(details.locator("dl")).to_be_hidden()
    details.locator("summary").click()
    expect(details).to_have_attribute("open", "")
    page.locator(".to-search").click()
    page.locator(".to-settings").click()
    expect(page.locator("#setv details.more").first).to_have_attribute("open", "")
    # 戻る
    page.locator(".to-search").click()
    expect(page.locator("#find")).to_be_visible()
    expect(page.locator("#setv")).to_be_hidden()
    assert page.errors == []


@pytest.mark.parametrize("width", [900, 380])
def test_leaving_the_folder_list_shows_the_button_that_gets_the_focus(open_page, server, width):
    page = open_page(server, width=width, height=260, hash_="#view=settings")
    page.locator('#setv [data-act="fold-edit"]').click()
    page.locator('#setv [data-act="fold-cancel"]').click()     # 一覧の下まで送ってから押す
    button = page.locator('#setv [data-act="fold-edit"]')
    expect(button).to_be_focused()
    expect(button).to_be_in_viewport(ratio=1)
    expect(page.locator("#setv .act-r.is-head", has=page.locator('[data-act="fold-edit"]'))).to_be_in_viewport(ratio=0.97)   # 送る位置は整数に丸まる
    assert page.errors == []


def test_a_workspace_without_an_index_starts_in_settings_with_one_guide(open_page, corpus_copy):
    ui = start_empty(corpus_copy)
    try:
        page = open_page(ui)
        expect(page.locator("#setv")).to_be_visible()
        guide = page.locator("#setv .guide")
        expect(guide).to_have_count(1)
        expect(guide).to_contain_text("はじめに")
        # 手順の一覧(前の画面の 4 段)は出さない
        assert page.locator(".gsteps, .gs").count() == 0
        expect(page.locator("#setv .fold")).to_be_visible()
        expect(page.locator('#setv [data-act="idx-create"]')).to_be_enabled()
        assert page.errors == []
    finally:
        stop(ui)


@pytest.mark.parametrize("scheme,width", [("light", 375), ("dark", 375), ("dark", 900)])
def test_a_narrow_canvas_opens_the_passage_under_the_row_without_sideways_scroll(open_page, server, scheme, width):
    page = open_page(server, width=width, height=760, scheme=scheme)
    search(page, "save game slot")
    expect(page.locator("#pv")).to_be_hidden()
    expect(page.locator("#results .row.is-sel .inplace .code")).to_be_visible()
    overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert overflow <= 0
    page.locator(".to-settings").click()
    expect(page.locator("#setv")).to_be_visible()
    overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert overflow <= 0
    assert page.errors == []


@pytest.mark.parametrize("locale, log, by_user, toast, row", [
    ("ja-JP", "OpenBLAS error: Memory allocation still failed after 10 retries, giving up.\n", False,
     "PC のメモリが足りず、索引づくりが途中で止まりました", ["に始めて、途中で止まりました", "PC のメモリが足りず", ".cf/context-index.log"]),
    ("ja-JP", "", False, "索引づくりが途中で止まりました", ["に始めて、途中で止まりました", "わけの記録はありません", ".cf/context-index.log"]),
    ("ja-JP", "", True, "索引づくりを止めました", ["に止めました"]),
    ("en-US", "memory allocation of 340 bytes failed\n", False,
     "This PC ran out of memory", ["then stopped partway", "This PC ran out of memory", ".cf/context-index.log"]),
])
def test_a_build_that_vanished_is_told_apart_from_one_the_user_stopped(open_page, server, records, sleeper, locale, log,
                                                                       by_user, toast, row):
    (records / indexjob.LOG_NAME).write_text(log, encoding="utf-8")
    indexjob._write(indexjob.state_path(records), {"id": "j", "action": "update", "pid": sleeper.pid, "state": "running",
                                                   "start_id": process_start_id(sleeper.pid), "started": indexjob._now()})
    page = open_page(server, locale=locale)
    page.locator(".to-settings").click()
    button = page.locator('#setv [data-act="idx-stop"]')
    expect(button).to_be_enabled()
    if by_user:
        button.click()
    else:
        end(sleeper)
    expect(page.locator("#prog-what")).to_contain_text(toast, timeout=WATCH)
    for part in row:
        expect(page.locator("#setv")).to_contain_text(part)
    text = page.locator("#setv").text_content()
    assert ("途中で止まりました" in text or "partway" in text) is not by_user
    assert page.errors == []


NO_MEMORY = "OpenBLAS error: Memory allocation still failed after 10 retries, giving up.\n"
AUTO_TOAST = "PC のメモリが足りず、自動の更新が途中で止まりました。前の索引のまま使えます"


def auto_update(cf, pid, log=NO_MEMORY, **more):
    (cf / autoindex.LOG_NAME).write_text(log, encoding="utf-8")
    (cf / autoindex.STATE_NAME).write_text(json.dumps(
        {"state": "running", "pid": pid, "start_id": process_start_id(pid), "started": autoindex._now(), **more}), encoding="utf-8")


def expect_auto_row(page, *parts):
    """自動の更新の行が、「詳しく」を開かなくても見えて、わけを出している。"""
    row = page.locator("#set-auto")
    expect(row).to_be_visible(timeout=WATCH)          # 画面が替わるのを待つこともある(見に行くのは、数秒おき)
    for part in parts:
        expect(row).to_contain_text(part)
    assert page.locator("#setv details.more #set-auto").count() == 0


def test_an_automatic_update_that_vanished_says_why_in_settings(open_page, server, records):
    auto_update(records, dead_pid())
    page = open_page(server)
    page.locator(".to-settings").click()
    expect_auto_row(page, "途中で止まりました(前の索引のまま)", "PC のメモリが足りず", ".cf/auto-index.log")
    expect(page.locator("#prog")).to_be_hidden()          # 画面を開く前に終わったもの。終わった知らせは出さない
    # うまく終わった回の様子は、「詳しく」に畳む
    auto_update(records, dead_pid(), state="done", result="skipped")
    expect(page.locator("#setv details.more #set-auto")).to_have_count(1, timeout=WATCH)
    expect(page.locator("#set-auto")).to_be_hidden()
    assert page.errors == []


@pytest.mark.parametrize("seen", [True, False], ids=["走っているのを見てから", "見ないうちに"])
def test_an_open_page_tells_that_the_automatic_update_vanished(open_page, server, records, sleeper, seen):
    """設定の表示を開いたままのとき。始まってすぐに消えて、走っているところを一度も見ていなくても、知らせる。"""
    if seen:
        auto_update(records, sleeper.pid)
    page = open_page(server)
    page.locator(".to-settings").click()
    if seen:
        expect(page.locator("#prog-what")).to_contain_text("索引が最新かを確かめています")
        end(sleeper)
    else:
        expect(page.locator("#set-now")).to_contain_text("使えます")
        auto_update(records, dead_pid())
    expect(page.locator("#prog-what")).to_contain_text(AUTO_TOAST, timeout=WATCH)
    expect_auto_row(page, "途中で止まりました(前の索引のまま)", "PC のメモリが足りず", ".cf/auto-index.log")
    assert page.errors == []


FAILED = {"state": "done", "result": "failed", "seconds": 1.0, "message": "読めないファイルがあります"}


@pytest.mark.parametrize("opened", [True, False], ids=["開いている間に", "開く前に"])
def test_an_automatic_update_that_failed_is_told_on_a_page_that_was_open(open_page, server, records, opened):
    if not opened:
        auto_update(records, dead_pid(), log="x\n", **FAILED)
    page = open_page(server)
    page.locator(".to-settings").click()
    if opened:
        expect(page.locator("#set-now")).to_contain_text("使えます")
        auto_update(records, dead_pid(), log="x\n", **FAILED)
        expect(page.locator("#prog-what")).to_contain_text("前の索引のまま使えます: 読めないファイルがあります", timeout=WATCH)
    expect_auto_row(page, "失敗(前の索引のまま)", "読めないファイルがあります")
    if not opened:
        expect(page.locator("#prog")).to_be_hidden()
    assert page.errors == []


@pytest.mark.parametrize("before", ["用意の前", "索引の無い"])
@pytest.mark.parametrize("record, row", [(FAILED, "失敗(前の索引のまま)"), ({}, "途中で止まりました(前の索引のまま)")],
                         ids=["失敗した記録", "消えた記録"])
def test_an_old_failure_is_not_told_as_new_when_the_page_changes(open_page, server, records, tmp_path, before, record, row):
    """この PC の用意の前の画面と、索引がまだ無い画面は、自動の更新の記録を持たない。用意や索引づくりが済んで画面が
    替わったときに、何日も前の失敗を、いま起きたこととして知らせない。"""
    auto_update(records, dead_pid(), **{**record, "started": "2026-01-01T00:00:00+0000"})
    ready = server.state
    server.server.state = (BareState(ready.workspace, "not_set_up") if before == "用意の前" else
                           UiState(None, workspace=tmp_path, editor=None))
    page = open_page(server)
    expect(page.locator("#setv .guide")).to_be_visible()
    server.server.state = ready                                    # サーバーが入れ替わった・索引ができた
    expect_auto_row(page, row)
    assert not page.locator("#prog").is_visible(), page.locator("#prog-what").text_content()
    assert page.errors == []


def test_a_build_that_failed_elsewhere_is_shown_on_an_open_page(open_page, server, records):
    page = open_page(server)
    page.locator(".to-settings").click()
    expect(page.locator("#set-now")).to_contain_text("使えます")
    now = indexjob._now()
    indexjob._write(indexjob.state_path(records), {"id": "z", "action": "update", "pid": dead_pid(), "started": now, "finished": now,
                                                   "state": "done", "result": "failed", "code": 2, "message": "だめでした"})
    expect(page.locator("#setv")).to_contain_text("だめでした", timeout=WATCH)
    assert page.errors == []


@pytest.mark.parametrize("locale, text", [
    ("ja-JP", "PC のメモリが足りず、モデルを確かめられませんでした(MemoryError: )"),
    ("en-US", "This PC ran out of memory, so the model could not be checked. Close other programs, then try again")])
def test_a_lack_of_memory_is_not_blamed_on_the_model_folder(open_page, server, monkeypatch, locale, text):
    def probe(*args, **kw):
        raise embed.ModelNeedsMemory("PC のメモリが足りず、モデルを確かめられませんでした(MemoryError: )。")
    monkeypatch.setattr(embed, "probe_model_folder", probe)
    page = open_page(server, locale=locale)
    page.locator(".to-settings").click()
    page.locator('#setv [data-act="model-edit"]').click()
    page.fill("#model-path", "models/e5")
    page.locator('#setv [data-act="model-use"]').click()
    assert "ONNX" not in page.locator("#setv .led-flag", has_text=text).text_content()


@pytest.mark.parametrize("locale, text, failed", [
    ("ja-JP", "PC のメモリが足りないため、「意味」ではなく「語の一致」で引きました",
     "PC のメモリが足りません。ほかのプログラムを閉じてから、もう一度試してください"),
    ("en-US", "This PC is low on memory, so this used Keyword instead of Meaning",
     "This PC is low on memory. Close other programs, then try again")])
def test_every_search_that_ran_out_of_memory_says_so(open_page, server, monkeypatch, locale, text, failed):
    page = open_page(server, locale=locale)
    expect(page.locator("#ws")).to_have_attribute("title", re.compile(r".+"))     # 状態を読むまでは、方法を選べない
    page.locator("#mode").select_option("semantic")

    def no_room(self, q):
        raise MemoryError
    with monkeypatch.context() as m:
        m.setattr(embed.HashEmbedder, "embed_query", no_room)
        for q in ("save game slot", "job scheduler worker thread"):
            search(page, q)
            expect(page).to_have_url(re.compile("#q=" + q.split()[0]))
            expect(page.locator("#notes")).to_contain_text(text)
        assert page.errors == []
        m.setattr(search_module.Searcher, "_keyword", lambda self, *args: no_room(self, args))       # keyword でも足りない
        search(page, "save game slot")
        expect(page.locator("#notes")).to_contain_text(failed)
    search(page, "buffer pool")
    expect(page.locator("#notes")).not_to_contain_text(text)
    expect(page.locator("#notes")).not_to_contain_text(failed)


@pytest.mark.parametrize("locale, why, told", [
    ("ja-JP", "PC のメモリが足りず、「組み合わせ・意味」を使えません。ほかのプログラムを閉じてから、検索の画面を起動し直してください",
     "PC のメモリが足りないため、「組み合わせ」ではなく「語の一致」で引きました"),
    ("en-US", "Not available because this PC is low on memory: Combined, Meaning. Close other programs, then start the search page again with ctxf ui or search-ui.bat",
     "This PC is low on memory, so this used Keyword instead of Combined")])
def test_a_model_that_did_not_fit_in_memory_is_not_blamed_on_the_index(open_page, indexed_workspace, monkeypatch, locale, why,
                                                                       told):
    def no_room(cfg):
        raise embed.ModelNeedsMemory("PC のメモリが足りません(RuntimeError: bad allocation)")
    monkeypatch.setattr(search_module, "make_embedder", no_room)
    ui = start(load_config(find_config(None, start=indexed_workspace)))
    try:
        page = open_page(ui, locale=locale)
        expect(page.locator("#mode-why")).to_contain_text(why)
        search(page, "save game slot")
        expect(page.locator("#notes")).to_contain_text(told)
        page.locator(".to-settings").click()
        expect(page.locator("#setv .led-sub", has_text=why)).to_be_visible()
        assert page.errors == []
    finally:
        stop(ui)


def test_the_english_page_has_its_own_words(open_page, server):
    page = open_page(server, locale="en-US")
    labels = [o.inner_text() for o in page.locator("#mode option").all()]
    assert labels == ["Combined", "Keyword", "Meaning"]
    search(page, "save game slot")
    expect(page.locator("#count")).to_have_text(re.compile(r"Results: \d+ · Files: \d+ · [\d.]+ s"))
    expect(page.locator("#filter-s")).to_have_text("All folders")
    assert page.errors == []


def test_a_new_query_typed_while_searching_is_searched_and_kept(open_page, server):
    page = open_page(server)
    # 検索の答えを遅らせる(ページの fetch を包む。CSP の eval の禁止には触れない)
    page.evaluate("""() => {
        const f = window.fetch;
        window.fetch = (u, o) => String(u).includes('/api/search')
            ? new Promise((r) => setTimeout(r, 700)).then(() => f(u, o)) : f(u, o);
    }""")
    sent = []
    page.on("request", lambda r: sent.append(r.url) if "/api/search?" in r.url else None)
    page.fill("#q", "save game slot")
    page.press("#q", "Enter")
    page.fill("#q", "job scheduler worker thread")
    page.press("#q", "Enter")
    expect(page).to_have_url(re.compile(r"#q=job"))
    expect(page.locator("#q")).to_have_value("job scheduler worker thread")
    assert len(sent) == 2
    # 答えを待つ間に方法を替えても、打った問いで引き直す
    page.fill("#q", "buffer pool")
    page.press("#q", "Enter")
    page.locator("#mode").select_option("keyword")
    expect(page).to_have_url(re.compile(r"#q=buffer%20pool&.*mode=keyword"))
    expect(page.locator("#q")).to_have_value("buffer pool")
    assert page.errors == []


def test_arrow_keys_scroll_the_settings_view_and_leave_the_results_alone(open_page, server):
    page = open_page(server, height=640)
    search(page, "save game slot")
    loc = page.locator("#pv .pv-loc").inner_text()
    page.locator(".to-settings").click()
    expect(page.locator("#setv")).to_be_focused()
    expect(page.locator("#setv .set-h").first).to_be_visible()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    # 送り終わるのを待つ(スクロールは滑らかに動くことがある)
    for _ in range(50):
        if page.locator("#setv").evaluate("n => n.scrollTop") > 0:
            break
        page.wait_for_timeout(100)
    assert page.locator("#setv").evaluate("n => n.scrollTop") > 0
    page.locator(".to-search").click()
    expect(page.locator("#pv .pv-loc")).to_have_text(loc)
    assert page.errors == []


def test_on_a_phone_the_tab_order_follows_the_header_as_it_looks(open_page, server):
    page = open_page(server, width=375, height=760)
    search(page, "save game slot")
    ws = page.locator("#ws").bounding_box()
    find = page.locator("#find").bounding_box()
    gear = page.locator(".to-settings").bounding_box()
    # 1 段目に名前、2 段目に検索欄と設定のボタン(検索欄の右)
    assert ws["height"] > 0
    assert ws["y"] + ws["height"] <= find["y"]
    assert abs((gear["y"] + gear["height"] / 2) - (find["y"] + find["height"] / 2)) < 4
    assert gear["x"] >= find["x"] + find["width"]
    # Tab は、見た目と同じ順に進む: 検索欄 → 方法 → 設定のボタン
    page.locator("#q").focus()
    page.keyboard.press("Tab")
    expect(page.locator("#mode")).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.locator(".to-settings")).to_be_focused()
    assert page.errors == []


# 状態(/api/status)の答えを、ページの fetch を包んで替える(ページの script より先に流す)
HOLD_STATUS = """(() => {
    const f = window.fetch;
    let go;
    const held = new Promise((r) => { go = r; });
    window.__releaseStatus = go;
    window.fetch = (u, o) => String(u).includes('/api/status') ? held.then(() => f(u, o)) : f(u, o);
})();"""


def answer_status(code):
    """/api/status に、この HTTP の状態で答える(本文は {}。誤りの code は無い)。"""
    return """(() => {
    const f = window.fetch;
    window.fetch = (u, o) => String(u).includes('/api/status')
        ? Promise.resolve(new Response('{}', { status: %d, headers: { 'content-type': 'application/json' } }))
        : f(u, o);
})();""" % code


LONG_NAME = "a-rather-long-workspace-folder-name"

LONG_NAME_STATUS = """(() => {
    const f = window.fetch;
    window.fetch = async (u, o) => {
        const r = await f(u, o);
        if (!String(u).includes('/api/status') || !r.ok) return r;
        const d = await r.json();
        d.workspace.name = '%s';
        return new Response(JSON.stringify(d), { status: r.status, headers: { 'content-type': 'application/json' } });
    };
})();""" % LONG_NAME


@pytest.mark.parametrize("width,hash_,target", [
    (375, "", "#find"), (1280, "", "#find"), (375, "#view=settings", "#set-title"), (1280, "#view=settings", "#set-title"),
])
def test_the_name_is_there_before_the_status_so_nothing_moves_when_it_arrives(open_page, server, width, hash_, target):
    page = open_page(server, width=width, height=760, hash_=hash_, init=HOLD_STATUS)
    # 状態を読む前から、サーバーがページに入れた名前が出ている
    expect(page.locator("#ws")).to_have_text(server.state.workspace.name)
    expect(page.locator(target)).to_be_visible()
    before = page.locator(target).bounding_box()
    page.evaluate("window.__releaseStatus()")
    expect(page.locator("#ws")).to_have_attribute("title", re.compile(r".+"))     # 状態を読んで、上の段を描き直した
    after = page.locator(target).bounding_box()
    # 検索欄(設定の表示では「/ 設定」)は、縦にも横にも動かない
    assert abs(after["x"] - before["x"]) < 1 and abs(after["y"] - before["y"]) < 1
    assert page.errors == []


@pytest.mark.parametrize("code", [403, 500])
def test_on_a_phone_a_page_that_cannot_read_the_status_keeps_the_name_on_the_first_row(open_page, server, code):
    page = open_page(server, width=375, height=760, init=answer_status(code))
    if code == 403:
        # 合言葉を断られた: 閉じた状態にする
        expect(page.locator("body")).to_have_class(re.compile(r"\bis-dead\b"))
    else:
        # サーバーは動いている: 閉じずに、わけ(HTTP の状態を差し込んだ文)を出して、見に行き続ける
        expect(page.locator("#notes")).to_contain_text("500")
        expect(page.locator("#notes")).not_to_contain_text("{status}")
        expect(page.locator("body")).not_to_have_class(re.compile(r"\bis-dead\b"))
    expect(page.locator("#ws")).to_have_text(server.state.workspace.name)
    ws = page.locator("#ws").bounding_box()
    find = page.locator("#find").bounding_box()
    gear = page.locator(".to-settings").bounding_box()
    # 1 段目に名前、すぐ下の 2 段目に検索欄と設定のボタン(空の段を挟まない)
    assert ws["height"] > 0
    assert 0 <= find["y"] - (ws["y"] + ws["height"]) < 12
    assert abs((gear["y"] + gear["height"] / 2) - (find["y"] + find["height"] / 2)) < 4
    assert page.errors == []


@pytest.mark.parametrize("locale,width", [("ja-JP", 320), ("en-US", 375)])
def test_on_a_phone_the_settings_header_stays_on_one_row(open_page, server, locale, width):
    page = open_page(server, width=width, height=760, locale=locale, init=LONG_NAME_STATUS)
    expect(page.locator("#ws")).to_have_text(LONG_NAME)
    # 検索の表示: 名前は 1 段目を独り占めする
    ws = page.locator("#ws").bounding_box()
    find = page.locator("#find").bounding_box()
    assert ws["height"] > 0
    assert ws["y"] + ws["height"] <= find["y"]
    page.locator(".to-settings").click()
    expect(page.locator("#setv")).to_be_visible()
    back = page.locator(".to-search").bounding_box()
    ws = page.locator("#ws").bounding_box()
    title = page.locator("#set-title").bounding_box()
    # 設定の表示: 「検索に戻る」・名前・「/ 設定」が 1 段に、この順で並ぶ
    mid = back["y"] + back["height"] / 2
    for box in (ws, title):
        assert abs((box["y"] + box["height"] / 2) - mid) < 4
    assert back["x"] + back["width"] <= ws["x"]
    assert ws["x"] + ws["width"] <= title["x"]
    assert title["x"] + title["width"] <= width
    # 入りきらない名前は「…」で切る
    assert page.locator("#ws").evaluate("n => n.scrollWidth > n.clientWidth")
    assert page.errors == []


def test_on_a_very_narrow_page_the_settings_header_does_not_scroll_sideways(open_page, server):
    page = open_page(server, width=200, height=760, locale="en-US", init=LONG_NAME_STATUS)
    expect(page.locator("#ws")).to_have_text(LONG_NAME)
    page.locator(".to-settings").click()
    expect(page.locator("#setv")).to_be_visible()
    # 「Back to search」と「/ Settings」だけでも入りきらない幅: 横にはみ出さずに、「/ Settings」が次の段に下りる
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    back = page.locator(".to-search").bounding_box()
    title = page.locator("#set-title").bounding_box()
    assert title["y"] >= back["y"] + back["height"]
    assert title["x"] + title["width"] <= 200
    assert page.errors == []


def no_sideways_scroll(page):
    return page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")


@pytest.mark.parametrize("locale,width", [("en-US", 200), ("en-US", 240), ("ja-JP", 200)])
def test_on_a_very_narrow_page_the_buttons_and_the_folder_list_stay_inside(open_page, server, locale, width):
    page = open_page(server, width=width, height=760, locale=locale)
    # 問いの見本のボタン: 入りきらない文言は、ボタンの中で折り返す(横にはみ出さない)
    expect(page.locator(".tries .btn").first).to_be_visible()
    assert no_sideways_scroll(page)
    rights = page.locator(".tries .btn").evaluate_all("bs => bs.map(b => b.getBoundingClientRect().right)")
    assert rights and max(rights) <= width
    # フォルダの絞り込みの一覧: 左の端が画面の外に切れない
    search(page, "save game slot")
    page.locator("#filter-s").click()
    expect(page.locator("#filter")).to_be_visible()
    box = page.locator("#filter").bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    assert no_sideways_scroll(page)
    # 縦のスクロールバーが幅を取る画面(Windows など)でも切れない。テストのブラウザーはスクロールバーを
    # 出さないので、右の余白で代える(画面の幅 100vw は変わらず、ページの幅だけが狭まる)
    page.keyboard.press("Escape")
    page.evaluate("document.body.style.marginRight = '17px'")     # CSSOM で替える(CSP は style の要素を断る)
    page.locator("#filter-s").click()
    expect(page.locator("#filter")).to_be_visible()
    box = page.locator("#filter").bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width - 17
    assert page.errors == []


def test_on_a_very_narrow_page_the_folders_to_index_fit_in_one_column(open_page, corpus_copy):
    ui = start_empty(corpus_copy)
    try:
        page = open_page(ui, width=200, height=760, locale="en-US")
        expect(page.locator("#setv .fold-i").first).to_be_visible()
        # 設定の表示の中も、横に送らずに読める
        assert page.locator("#setv").evaluate("n => n.scrollWidth <= n.clientWidth")
        rights = page.locator("#setv .fold-i").evaluate_all("ls => ls.map(l => l.getBoundingClientRect().right)")
        assert max(rights) <= 200
        assert page.errors == []
    finally:
        stop(ui)


def test_in_settings_a_long_name_is_not_cut_to_a_sliver_and_is_shown_whole_when_it_fits(open_page, server):
    # 狭い幅: 名前に 4em も残らないなら、「/ 設定」が次の段に下りる(名前が「…」だけにならない)
    page = open_page(server, width=240, height=760, locale="en-US", hash_="#view=settings", init=LONG_NAME_STATUS)
    expect(page.locator("#ws")).to_have_text(LONG_NAME)
    expect(page.locator("#set-title")).to_be_visible()
    ws = page.locator("#ws").bounding_box()
    assert ws["width"] >= 50
    assert no_sideways_scroll(page)
    # 広い幅: 同じ段に検索欄が無いので、22 文字で切らずに入るだけ出す
    page = open_page(server, width=1280, height=760, locale="en-US", hash_="#view=settings", init=LONG_NAME_STATUS)
    expect(page.locator("#ws")).to_have_text(LONG_NAME)
    expect(page.locator("#set-title")).to_be_visible()
    assert page.locator("#ws").evaluate("n => n.scrollWidth <= n.clientWidth")
    # 検索の表示では、検索欄に場所を残すため 22 文字で切る
    page.locator(".to-search").click()
    expect(page.locator("#find")).to_be_visible()
    assert page.locator("#ws").evaluate("n => n.scrollWidth > n.clientWidth")
    assert page.errors == []


# 幅の広い字(Linux の既定の字など)に替える。CSSOM で、ページの CSS に規則を足す(CSP は style の要素を断る)
WIDE_FONTS = """() => { const s = [...document.styleSheets].find(x => x.href && x.href.includes('app.css'));
  s.insertRule('body, button, input, select { font-family: Verdana, "DejaVu Sans", sans-serif !important; }', s.cssRules.length);
  s.insertRule('.mono, .code, .row, .pv-loc { font-family: "Courier New", "DejaVu Sans Mono", monospace !important; }', s.cssRules.length); }"""

# 状態の答えで、エディターを使える(「VS Code で開く」を出す)ことにする
WITH_EDITOR = """(() => {
    const f = window.fetch;
    window.fetch = async (u, o) => {
        const r = await f(u, o);
        if (!String(u).includes('/api/status') || !r.ok) return r;
        const d = await r.json();
        d.editor = { available: true, name: 'VS Code' };
        return new Response(JSON.stringify(d), { status: r.status, headers: { 'content-type': 'application/json' } });
    };
})();"""


@pytest.mark.parametrize("width", [200, 240])
def test_on_a_very_narrow_page_the_opened_passage_stays_inside_even_with_wide_fonts(open_page, server, width):
    page = open_page(server, width=width, height=760, locale="en-US", init=WITH_EDITOR)
    expect(page.locator("#ws")).to_have_attribute("title", re.compile(r".+"))
    page.evaluate(WIDE_FONTS)
    search(page, "save game slot")
    opener = page.locator('#results .row.is-sel [data-act="open"]')
    expect(opener).to_be_visible()
    # 選んだ行の下に開いた本文の、「VS Code で開く」も画面の中に収まる(文言はボタンの中で折り返す)
    assert opener.bounding_box()["x"] + opener.bounding_box()["width"] <= width
    assert no_sideways_scroll(page)
    assert page.errors == []
