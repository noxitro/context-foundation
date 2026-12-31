""".bat から呼ぶ対話の形(索引づくり・検索)。入力は、キーボードの代わりに並びで渡す。"""
from __future__ import annotations

import builtins
import shutil
from argparse import Namespace
from pathlib import Path

import pytest

from context_foundation.config import NO_MEMORY_HUMAN, load_config
from context_foundation.search import Searcher
from context_foundation.wizard import main as wizard_main

from conftest import CORPUS


@pytest.fixture
def answers(monkeypatch, tmp_path):
    """input() に、用意した答えを順に返させる。状態ファイルとモデルの置き場は、一時フォルダに向ける。"""
    # 覚え書きの置き場は、OS によって決め方が違う。CF_HOME で、どの OS でも一時フォルダに向ける
    monkeypatch.setenv("CF_HOME", str(tmp_path / "cf-home"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("CF_MODEL_CACHE", str(tmp_path / "no-models"))
    monkeypatch.delenv("CF_TEST_EMBEDDER")
    queue: list[str] = []

    def fake_input(prompt=""):
        if not queue:
            raise EOFError
        return queue.pop(0)

    monkeypatch.setattr(builtins, "input", fake_input)
    return queue


def test_index_wizard_builds_the_index_without_a_config_file(answers, tmp_path, capsys):
    ws = tmp_path / "work"
    shutil.copytree(CORPUS / "engine", ws / "engine")
    outside = tmp_path / "elsewhere" / "design docs"
    shutil.copytree(CORPUS / "docs", outside)
    answers += [
        str(ws),                 # 作業フォルダ
        str(ws / "engine"), "",  # 検索したいフォルダ 1 と、その呼び名(既定のまま)
        str(outside), "docs",    # 作業フォルダの外のフォルダと、その呼び名
        "",                      # 終わり(埋め込みモデルは尋ねずに取得しない → keyword だけ)
    ]
    assert wizard_main(Namespace(action="index")) == 0
    cfg = load_config(ws / ".cf" / "index.db")
    assert [(s.id, s.root) for s in cfg.sources] == [("engine", ws / "engine"), ("docs", outside)]
    assert not (ws / ".cf" / "config.toml").exists()
    assert (ws / ".cf" / ".gitignore").read_text(encoding="utf-8") == "*\n"
    s = Searcher.from_config(cfg)
    assert s.status()["modes"] == ["keyword"] and s.status()["stats"]["files"] == 11
    out = capsys.readouterr().out
    assert "keyword(BM25)だけの検索になります" in out and "設定は索引に保存します" in out

    # 2 回目は、設定があるので、作り直すかだけを尋ねる
    answers += ["", "n"]
    assert wizard_main(Namespace(action="index")) == 0
    assert "やめました" in capsys.readouterr().out


def test_index_wizard_keeps_a_linked_folder_as_typed(answers, tmp_path):
    """ジャンクション(ここではシンボリックリンクで代える)は解決せず、入れたパスのまま、相対パスで書く。"""
    ws = tmp_path / "work"
    (ws / "external").mkdir(parents=True)
    shutil.copytree(CORPUS / "engine", tmp_path / "engine-repo")
    try:
        (ws / "external" / "Engine").symlink_to(tmp_path / "engine-repo", target_is_directory=True)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"ここではフォルダのリンクを作れない: {e}")
    answers += [str(ws), str(ws / "external" / "Engine"), "", ""]
    assert wizard_main(Namespace(action="index")) == 0
    cfg = load_config(ws / ".cf" / "index.db")
    assert [(s.id, s.root) for s in cfg.sources] == [("Engine", ws / "external" / "Engine")]
    assert not (ws / ".cf" / "config.toml").exists()
    from context_foundation.config import config_data
    assert config_data(cfg)["source"][0]["root"] == str(Path("external") / "Engine")


def test_index_wizard_adds_linked_folders_inside_the_entered_ones(answers, tmp_path, capsys):
    """入れたフォルダの中のジャンクション(ここではシンボリックリンクで代える)は、source に足す。"""
    ws = tmp_path / "work"
    (ws / "external").mkdir(parents=True)
    shutil.copytree(CORPUS / "engine", tmp_path / "engine-repo")
    try:
        (ws / "external" / "Engine").symlink_to(tmp_path / "engine-repo", target_is_directory=True)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"ここではフォルダのリンクを作れない: {e}")
    answers += [str(ws), str(ws), "", ""]   # 作業フォルダ、検索したいフォルダ(作業フォルダ全体)、呼び名、終わり
    assert wizard_main(Namespace(action="index")) == 0
    cfg = load_config(ws / ".cf" / "index.db")
    assert [(s.id, s.root) for s in cfg.sources] == [("work", ws), ("Engine", ws / "external" / "Engine")]
    assert "source Engine として足しました" in capsys.readouterr().out


def test_search_wizard_loops_until_an_empty_line(answers, indexed_workspace, capsys, monkeypatch):
    monkeypatch.setenv("CF_TEST_EMBEDDER", "hash")
    answers += [str(indexed_workspace), ":keyword", "job scheduler steal", ""]
    assert wizard_main(Namespace(action="search")) == 0
    out = capsys.readouterr().out
    assert "方法を keyword にしました" in out and "engine:Core/JobScheduler.cpp:" in out


def test_search_wizard_goes_on_after_a_search_that_ran_out_of_memory(answers, indexed_workspace, capsys, monkeypatch):
    monkeypatch.setenv("CF_TEST_EMBEDDER", "hash")
    keyword, asked = Searcher._keyword, []

    def no_room_at_first(self, *args):
        asked.append(args)
        if len(asked) == 1:
            raise MemoryError
        return keyword(self, *args)
    monkeypatch.setattr(Searcher, "_keyword", no_room_at_first)
    answers += [str(indexed_workspace), ":keyword", "job scheduler steal", "job scheduler steal", ""]
    assert wizard_main(Namespace(action="search")) == 0
    out = capsys.readouterr().out
    assert out.count("engine:Core/JobScheduler.cpp:") >= 1 and out.index(NO_MEMORY_HUMAN) < out.index("engine:Core/")


def test_setup_wizard_reports_a_missing_model_and_never_asks_to_download_it(answers, monkeypatch, capsys):
    import context_foundation.embed as embed

    called = []
    monkeypatch.setattr(embed, "download_model", lambda *a, **k: called.append(a))
    # 尋ねるのは、手元に置いたモデルのフォルダだけ。「はい」と答えても、取得の同意にはならない(フォルダとして読む)
    answers.append("y")
    assert wizard_main(Namespace(action="setup")) == 0
    out = capsys.readouterr().out
    assert not called and answers == []
    assert "インストールされていません" in out and "model download" in out and "keyword(BM25)だけ" in out
    assert "そのパスはありません" in out and "用意ができました" in out


def test_wizard_stops_when_input_is_closed(answers):
    with pytest.raises(SystemExit):
        wizard_main(Namespace(action="index"))


def test_the_wizard_never_downloads_the_model(answers, tmp_path, monkeypatch, capsys):
    """モデル(PyPI の外の OSS)は取得しない。尋ねもせず、インストールされていないことと、取得のコマンドを出して、
    keyword だけで索引を作る。"""
    import context_foundation.embed as embed
    from context_foundation.wizard import _save_state

    from conftest import write_config

    ws = tmp_path / "work"
    ws.mkdir()
    write_config(ws)
    _save_state(workspace=str(ws))       # 前回の作業フォルダを覚えている(尋ねられずに進む)
    called = []
    monkeypatch.setattr(embed, "download_model", lambda *a, **k: called.append(a))
    assert wizard_main(Namespace(action="index")) == 0
    out = capsys.readouterr().out
    assert not called and "埋め込みモデルがインストールされていません" in out and "model download" in out
    assert "huggingface.co/intfloat/multilingual-e5-small" in out and "取得しますか" not in out
    assert Searcher.from_config(load_config(ws / ".cf" / "config.toml")).status()["modes"] == ["keyword"]
