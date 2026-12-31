"""セッションの始まりの差分更新(0.4.6 から): hook が切り離したプロセスで始め、変わっていなければ書き直さない。

確かめること:
- hook: 索引のある作業フォルダでだけ、標準入出力をつながない切り離したプロセスで始める。すぐに返る
- 始めないとき: 環境変数・設定で切ってある、ロックが使われている、手動の索引づくりが動いている、索引が無い、用意ができていない
- 二重に動かさない(ロックは O_EXCL。古いロックは pid で見分けて取り直す)
- 安い確かめ: 変わっていなければ書き直さない(build_id が同じ)。変わっていれば更新し、--full で作り直した索引と同じになる
- 止まっても前の索引が残る。結果は .cf/auto-index.json に残り、status に出る
"""
from __future__ import annotations

import builtins
import importlib.util
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import types
from contextlib import closing
from pathlib import Path

import pytest

from context_foundation import autoindex
from context_foundation.config import load_config
from context_foundation.indexer import BuildError, build_index
from context_foundation.render import HARD_MAX_BYTES
from context_foundation.sysinfo import process_start_id

from conftest import CORPUS, write_config

REPO = Path(__file__).resolve().parents[1]
VOLATILE_META = ("build_id", "created_at", "timings")


# ---- 用意 ----

def _build(ws: Path, corpus: Path, extra: str = "", **kw) -> dict:
    return build_index(load_config(write_config(ws, corpus, extra)), progress=False, log=lambda s: None, **kw)


def _dump(ws: Path) -> dict:
    """索引の中身のうち、作るたびに変わるもの(作った日時・印・時間)を除いた全部(test_chunk_reuse と同じ)。"""
    with closing(sqlite3.connect(str(ws / ".cf" / "index.db"))) as db:
        out = {
            "files": db.execute("SELECT id, source_id, path, size, lines, language, encoding, chunks, fallback_lines "
                                "FROM files ORDER BY id").fetchall(),
            "chunks": db.execute("SELECT * FROM chunks ORDER BY id").fetchall(),
            "file_chunking": db.execute("SELECT * FROM file_chunking ORDER BY file_id").fetchall(),
            "vectors": db.execute("SELECT * FROM vectors ORDER BY block").fetchall(),
        }
        db.execute("CREATE VIRTUAL TABLE temp.vrow USING fts5vocab(main, 'chunks_fts', 'row')")
        db.execute("CREATE VIRTUAL TABLE temp.vinst USING fts5vocab(main, 'chunks_fts', 'instance')")
        out["fts_row"] = db.execute("SELECT * FROM temp.vrow ORDER BY term").fetchall()
        out["fts_instance"] = db.execute("SELECT * FROM temp.vinst ORDER BY term, doc, col, offset").fetchall()
        meta = dict(db.execute("SELECT key, value FROM meta"))
    for k in VOLATILE_META:
        meta.pop(k, None)
    out["meta"] = meta
    return out


def _build_id(ws: Path) -> str:
    with closing(sqlite3.connect(str(ws / ".cf" / "index.db"))) as db:
        return db.execute("SELECT value FROM meta WHERE key = 'build_id'").fetchone()[0]


def _edit(corpus: Path) -> None:
    p = corpus / "engine" / "Core" / "JobScheduler.cpp"
    p.write_text(p.read_text(encoding="utf-8").replace("Pick a random victim", "Pick a victim at random"),
                 encoding="utf-8")
    (corpus / "docs" / "added-note.md").write_text(
        "# Added note\n\nThe streaming system loads texture mips progressively.\n", encoding="utf-8")
    (corpus / "app" / "Input" / sorted(x.name for x in (corpus / "app" / "Input").iterdir())[0]).unlink()
    touched = corpus / "engine" / "Render" / "BufferPool.h"
    st = touched.stat()
    os.utime(touched, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))


@pytest.fixture
def auto_on(monkeypatch):
    """自動の更新を、テストの既定(切)から入に戻す。"""
    monkeypatch.delenv("CF_AUTO_INDEX", raising=False)
    monkeypatch.delenv("CF_AUTO_INDEX_LOCKED", raising=False)


@pytest.fixture
def built(tmp_path, corpus_copy):
    """索引を作った作業フォルダと、その設定。"""
    ws = tmp_path / "ws"
    _build(ws, corpus_copy)
    return ws, load_config(ws / ".cf" / "config.toml"), corpus_copy


@pytest.fixture
def sleeper():
    """生きているプロセス(pid を使う)。終わりに止める。"""
    procs: list[subprocess.Popen] = []

    def start() -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        procs.append(p)
        return p

    yield start
    for p in procs:
        p.kill()
        p.wait()


ENDED = []


def dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    ENDED.append(p)                    # つかんだままにする(離すと、Windows は、この pid を別のプロセスに使うことがある)
    return p.pid


# ---- 走らせる(autoindex.run) ----

def test_unchanged_corpus_is_not_rewritten(built, auto_on):
    ws, cfg, corpus = built
    before = _build_id(ws)
    reason, checked = autoindex.check_current(cfg)
    assert reason is None and checked > 0
    assert autoindex.run(cfg) == "skipped"
    assert _build_id(ws) == before
    st = autoindex.read_state(cfg)
    assert st["state"] == "done" and st["result"] == "skipped" and st["seconds"] >= 0
    assert not (ws / ".cf" / autoindex.LOCK_NAME).exists()       # ロックは返した
    assert not list((ws / ".cf").glob("index.db.tmp-*"))


def test_updating_phase_is_written_before_the_rebuild(built, auto_on, monkeypatch, capsys):
    """書き直すと決まったら、終わる前に phase と理由を書く(Copilot CLI の拡張が「更新中」と出す)。
    確かめだけで済むときは書かない。書き直しの進み具合もログ(標準エラー)に出す。"""
    ws, cfg, corpus = built
    seen = {}
    real = autoindex._update

    def spy(c, reason):
        seen.update(json.loads(autoindex.state_path(c).read_text(encoding="utf-8")))
        return real(c, reason)

    monkeypatch.setattr(autoindex, "_update", spy)
    _edit(corpus)
    assert autoindex.run(cfg) == "updated"
    assert seen["state"] == "running" and seen["phase"] == "updating" and seen["reason"].startswith(
        ("変わったファイル", "増えたファイル", "消えたファイル"))
    # 取り込みの行には、何 % かと残りの時間も出る(0.6.2 から。拡張の parseProgress が読む形)
    assert re.search(r"取り込み中: [\d,]+ ファイル / [\d,]+ passage\(\d+%、残り 約 \d+ 秒\)", capsys.readouterr().err)
    done = json.loads(autoindex.state_path(cfg).read_text(encoding="utf-8"))
    assert done["state"] == "done" and done["result"] == "updated" and done["phase"] == "updating"

    assert autoindex.run(cfg) == "skipped"
    assert "phase" not in json.loads(autoindex.state_path(cfg).read_text(encoding="utf-8"))


def test_ingest_progress_line_carries_percent_only_with_a_denominator():
    """取り込みの進み具合の行。分母が分かるときだけ、何 % かと残りの時間を足す。行の頭は前と同じ。"""
    from context_foundation.indexer import _ingest_progress

    assert _ingest_progress(1200, 9000, 0, 0, 3.0) == "  取り込み中: 1,200 ファイル / 9,000 passage"
    assert _ingest_progress(0, 0, 0, 8000, 0.0) == "  取り込み中: 0 ファイル / 0 passage"
    assert _ingest_progress(1200, 9000, 2000, 8000, 10.0) == (
        "  取り込み中: 1,200 ファイル / 9,000 passage(25%、残り 約 30 秒)")
    # 数えた後に増えたファイルがあっても、100% を超えない
    assert _ingest_progress(8100, 60000, 8100, 8000, 50.0).endswith("(100%、残り 約 0 秒)")


def test_progress_denominator_counts_what_the_ingest_sees(built, monkeypatch, capsys):
    """分母は、取り込みが見るファイル(索引に入れたものと、大きさや中身で除いたもの)の数と同じ。
    進み具合を出さないとき(--quiet)は、数えない(余分に歩かない)。"""
    from context_foundation import indexer

    ws, cfg, corpus = built
    with closing(sqlite3.connect(str(ws / ".cf" / "index.db"))) as db:
        known = sum(db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("files", "skipped_files"))
    assert indexer._count_candidates(cfg) == known > 0

    def boom(c):
        raise AssertionError("進み具合を出さないのに、分母を数えた")

    monkeypatch.setattr(indexer, "_count_candidates", boom)
    build_index(cfg, progress=False, log=lambda s: None)
    # 数えられないときは、何 % かを出さないだけで、索引は作る
    monkeypatch.setattr(indexer, "_count_candidates", lambda c: 0)
    capsys.readouterr()
    build_index(cfg, progress=True, log=lambda s: None)
    err = capsys.readouterr().err
    assert "取り込み中:" in err and "%" not in err


def test_snapshot_is_not_rebuilt_when_a_source_is_removed(tmp_path, corpus_copy, auto_on):
    ws = tmp_path / "ws"
    _build(ws, corpus_copy, snapshot=True, revision="branch-42")
    cfg = load_config(ws / ".cf" / "config.toml")
    before = _build_id(ws)
    (corpus_copy / "engine" / "Core" / "JobScheduler.cpp").unlink()

    assert autoindex.run(cfg) == "skipped"
    assert _build_id(ws) == before
    assert "保存用索引" in autoindex.read_state(cfg)["message"]


def test_snapshot_build_does_not_race_auto_update(tmp_path, corpus_copy, auto_on, sleeper):
    ws = tmp_path / "ws"
    cfg = load_config(write_config(ws, corpus_copy))
    other = sleeper()
    lock = ws / ".cf" / autoindex.LOCK_NAME
    lock.write_text(str(other.pid), encoding="ascii")

    with pytest.raises(BuildError, match="索引作成か自動更新"):
        build_index(cfg, snapshot=True, progress=False, log=lambda s: None)
    assert lock.read_text(encoding="ascii") == str(other.pid)
    assert not cfg.index_path.exists()


def test_build_keeps_previous_index_if_lock_is_lost(built, monkeypatch):
    from context_foundation import indexer

    ws, cfg, corpus = built
    before = _build_id(ws)
    original = indexer.IndexWriter.finish

    def finish(writer):
        original(writer)
        (ws / ".cf" / autoindex.LOCK_NAME).unlink()

    monkeypatch.setattr(indexer.IndexWriter, "finish", finish)
    with pytest.raises(BuildError, match="ロックが失われました"):
        build_index(cfg, use_embedding=False, progress=False, log=lambda s: None)
    assert _build_id(ws) == before


def test_build_rechecks_for_snapshot_before_replacing(built, tmp_path, monkeypatch):
    from context_foundation import indexer

    ws, cfg, corpus = built
    saved_ws = tmp_path / "saved"
    _build(saved_ws, corpus, snapshot=True, revision="branch-42")
    saved = saved_ws / ".cf" / "index.db"
    saved_id = _build_id(saved_ws)
    original = indexer.IndexWriter.finish

    def finish(writer):
        original(writer)
        shutil.copyfile(saved, cfg.index_path)

    monkeypatch.setattr(indexer.IndexWriter, "finish", finish)
    with pytest.raises(BuildError, match="--replace-snapshot"):
        build_index(cfg, use_embedding=False, progress=False, log=lambda s: None)
    assert _build_id(ws) == saved_id and autoindex._is_snapshot(cfg.index_path)


def test_snapshot_cannot_be_replaced_without_explicit_consent(tmp_path, corpus_copy):
    ws = tmp_path / "ws"
    _build(ws, corpus_copy, snapshot=True, revision="branch-42")
    cfg = load_config(ws / ".cf" / "config.toml")
    before = _build_id(ws)
    (corpus_copy / "engine" / "Core" / "JobScheduler.cpp").unlink()

    with pytest.raises(BuildError, match="--replace-snapshot"):
        build_index(cfg, use_embedding=False, progress=False, log=lambda s: None)
    assert _build_id(ws) == before
    build_index(cfg, use_embedding=False, snapshot=True, replace_snapshot=True, revision="branch-43",
                progress=False, log=lambda s: None)
    assert _build_id(ws) != before and autoindex._is_snapshot(cfg.index_path)


def test_unreadable_snapshot_metadata_blocks_replacement(tmp_path, corpus_copy, auto_on):
    ws = tmp_path / "ws"
    _build(ws, corpus_copy, snapshot=True, revision="branch-42")
    cfg = load_config(ws / ".cf" / "config.toml")
    before = _build_id(ws)
    with closing(sqlite3.connect(cfg.index_path)) as db:
        db.execute("UPDATE meta SET value = 'invalid json' WHERE key = 'revision'")
        db.commit()
    (corpus_copy / "engine" / "Core" / "JobScheduler.cpp").unlink()

    assert autoindex.run(cfg) == "failed"
    assert "保存用か確認できません" in autoindex.read_state(cfg)["message"]
    with pytest.raises(BuildError, match="--replace-snapshot"):
        build_index(cfg, use_embedding=False, progress=False, log=lambda s: None)
    assert _build_id(ws) == before
    build_index(cfg, use_embedding=False, replace_snapshot=True, progress=False, log=lambda s: None)
    assert _build_id(ws) != before


def test_pending_snapshot_is_not_discarded_by_auto_or_manual_index(built, tmp_path, auto_on):
    ws, cfg, corpus = built
    saved_ws = tmp_path / "saved"
    _build(saved_ws, corpus, snapshot=True, revision="branch-42")
    pending = cfg.index_path.with_name(cfg.index_path.name + ".new")
    shutil.copyfile(saved_ws / ".cf" / "index.db", pending)
    before, saved_bytes = _build_id(ws), pending.read_bytes()
    (corpus / "engine" / "Core" / "JobScheduler.cpp").unlink()

    assert autoindex.run(cfg) == "failed"
    assert "置き換え待ちの保存用索引" in autoindex.read_state(cfg)["message"]
    with pytest.raises(BuildError, match="--replace-snapshot"):
        build_index(cfg, use_embedding=False, progress=False, log=lambda s: None)
    assert _build_id(ws) == before and pending.read_bytes() == saved_bytes


@pytest.mark.parametrize("blocked", ["directory", "file"])
def test_auto_update_and_snapshot_keep_index_if_source_is_unreadable(built, auto_on, monkeypatch, blocked):
    from context_foundation import ingest

    ws, cfg, corpus = built
    before = _build_id(ws)
    _edit(corpus)
    original = os.scandir

    def scandir(path):
        if os.path.basename(str(path)) == "Core":
            raise PermissionError("denied")
        return original(path)

    if blocked == "directory":
        monkeypatch.setattr(ingest.os, "scandir", scandir)
        expected = "一覧できないフォルダ"
    else:
        original_open = builtins.open

        def open_file(path, *args, **kwargs):
            if str(path).endswith("JobScheduler.cpp"):
                raise PermissionError("denied")
            return original_open(path, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", open_file)
        expected = "読めないファイル"
    assert autoindex.run(cfg) == "failed"
    assert expected in autoindex.read_state(cfg)["message"]
    with pytest.raises(BuildError, match=expected):
        build_index(cfg, use_embedding=False, snapshot=True, progress=False, log=lambda s: None)
    assert _build_id(ws) == before


def test_changed_corpus_is_updated_and_equals_a_full_build(built, auto_on, tmp_path):
    ws, cfg, corpus = built
    before = _build_id(ws)
    _edit(corpus)
    reason, _ = autoindex.check_current(cfg)
    assert reason is not None
    assert autoindex.run(cfg) == "updated"
    assert _build_id(ws) != before
    assert autoindex.check_current(cfg)[0] is None               # 更新のあとは、合っている
    full = tmp_path / "full"
    _build(full, corpus, reuse=False)
    mine, ref = _dump(ws), _dump(full)
    for key in ref:
        assert mine[key] == ref[key], key
    assert autoindex.run(cfg) == "skipped"                       # 続けて流しても、書き直さない


@pytest.mark.parametrize("change", ["added", "deleted", "mtime", "grown"])
def test_each_kind_of_change_is_noticed(built, auto_on, change):
    ws, cfg, corpus = built
    target = corpus / "engine" / "Render" / "BufferPool.h"
    if change == "added":
        (corpus / "docs" / "new.md").write_text("# new\n", encoding="utf-8")
    elif change == "deleted":
        target.unlink()
    elif change == "mtime":
        st = target.stat()
        os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    else:
        with open(target, "ab") as f:
            f.write(b"\n// more\n")
    reason, _ = autoindex.check_current(cfg)
    assert reason is not None


def test_count_changes_counts_every_kind_to_the_end(built):
    """画面が検索の前に出す、索引の後に変わったファイルの数(0.8.7 から)。check_current と同じ比べ方で、止めずに数える。"""
    ws, cfg, corpus = built
    clean = autoindex.count_changes(cfg)
    assert clean["whole"] is None and clean["reason"] is None and clean["checked"] > 0
    assert (clean["changed"], clean["added"], clean["removed"], clean["problems"], clean["examples"]) == (0, 0, 0, 0, [])
    _edit(corpus)                       # 中身を変えた 1・増えた 1・消えた 1・更新日時だけ変えた 1
    got = autoindex.count_changes(cfg)
    assert (got["changed"], got["added"], got["removed"], got["problems"]) == (2, 1, 1, 0)
    assert got["checked"] == clean["checked"]       # 増えた 1 と消えた 1 で、歩いた数は同じ
    assert {e["kind"] for e in got["examples"]} == {"changed", "added", "removed"}
    assert {"where": "docs:added-note.md", "kind": "added"} in got["examples"]
    assert autoindex.check_current(cfg)[0] is not None        # 最初の 1 つで止める方も、変わらず気づく


def test_count_changes_still_counts_when_the_whole_index_is_out_of_date(built):
    ws, cfg, corpus = built
    new = load_config(write_config(ws, corpus, "[index]\nmax_line_chars = 4000\n"))
    (corpus / "docs" / "new.md").write_text("# new\n", encoding="utf-8")
    got = autoindex.count_changes(new)
    assert got["whole"] == "config" and "設定" in got["reason"]
    assert got["added"] == 1 and got["changed"] == got["removed"] == 0


def test_count_changes_does_not_count_a_missing_index(tmp_path):
    from conftest import CORPUS
    cfg = load_config(write_config(tmp_path / "ws", CORPUS))
    got = autoindex.count_changes(cfg)
    assert got["whole"] == "missing" and got["checked"] == 0 and got["added"] == 0


def test_a_source_that_cannot_be_walked_is_a_problem_not_removed_files(built):
    ws, cfg, corpus = built
    shutil.rmtree(corpus / "app")
    got = autoindex.count_changes(cfg)
    assert got["problems"] == 1 and got["removed"] == 0
    assert got["examples"] == [{"kind": "unwalkable", "where": "app"}]
    reason, _ = autoindex.check_current(cfg)
    assert reason.startswith("source app を歩けません")


def test_a_changed_config_is_updated(built, auto_on):
    ws, cfg, corpus = built
    before = _build_id(ws)
    new = load_config(write_config(ws, corpus, "[index]\nmax_line_chars = 4000\n"))
    reason, _ = autoindex.check_current(new)
    assert reason and "設定" in reason
    assert autoindex.run(new) == "updated"
    assert _build_id(ws) != before


def test_changing_auto_update_alone_does_not_rewrite_the_index(built, auto_on):
    ws, cfg, corpus = built
    off = load_config(write_config(ws, corpus, "[index]\nauto_update = false\n"))
    assert autoindex.check_current(off)[0] is None


def test_a_live_lock_means_busy_and_is_left_alone(built, auto_on, sleeper):
    ws, cfg, corpus = built
    other = sleeper()
    lock = ws / ".cf" / autoindex.LOCK_NAME
    lock.write_text(str(other.pid), encoding="ascii")
    _edit(corpus)
    before = _build_id(ws)
    assert autoindex.run(cfg) == "busy"
    assert lock.read_text(encoding="ascii") == str(other.pid)
    assert _build_id(ws) == before


@pytest.mark.parametrize("alive", [True, None])
def test_old_live_or_unknown_lock_is_not_taken_over(built, auto_on, monkeypatch, alive):
    from context_foundation import sysinfo

    ws, cfg, corpus = built
    lock = ws / ".cf" / autoindex.LOCK_NAME
    lock.write_text("12345", encoding="ascii")
    old = time.time() - 48 * 3600
    os.utime(lock, (old, old))
    monkeypatch.setattr(sysinfo, "pid_alive", lambda pid: alive)
    assert not autoindex.lock_is_stale(lock)
    assert autoindex.run(cfg) == "busy"
    with pytest.raises(BuildError, match="索引作成か自動更新"):
        build_index(cfg, snapshot=True, progress=False, log=lambda s: None)
    assert lock.read_text(encoding="ascii") == "12345"


def test_lock_with_reused_pid_is_taken_over(built, auto_on, monkeypatch):
    from context_foundation import sysinfo

    ws, cfg, corpus = built
    lock = ws / ".cf" / autoindex.LOCK_NAME
    lock.write_text("12345|linux:old", encoding="ascii")
    old = time.time() - 48 * 3600
    os.utime(lock, (old, old))
    monkeypatch.setattr(sysinfo, "pid_alive", lambda pid: True)
    monkeypatch.setattr(sysinfo, "process_start_id", lambda pid: "linux:new")

    assert autoindex.lock_is_stale(lock)
    assert autoindex._take_lock(lock)
    assert lock.read_text(encoding="ascii") == f"{os.getpid()}|linux:new"
    autoindex._release_lock(lock, False)


def test_a_stale_lock_is_taken_over_and_released(built, auto_on):
    ws, cfg, corpus = built
    lock = ws / ".cf" / autoindex.LOCK_NAME
    lock.write_text(str(dead_pid()), encoding="ascii")
    assert autoindex.run(cfg) == "skipped"
    assert not lock.exists()


def test_a_running_manual_build_means_busy(built, auto_on, sleeper):
    ws, cfg, corpus = built
    other = sleeper()
    tmp = ws / ".cf" / f"index.db.tmp-{other.pid}"
    tmp.write_bytes(b"")
    _edit(corpus)
    before = _build_id(ws)
    assert autoindex.run(cfg) == "busy"
    assert _build_id(ws) == before
    st = autoindex.read_state(cfg)
    assert st["result"] == "busy" and str(other.pid) in st["message"]
    assert not (ws / ".cf" / autoindex.LOCK_NAME).exists()
    # 動いていない pid の残りは、手動の索引づくりとはみなさない
    tmp.unlink()
    (ws / ".cf" / f"index.db.tmp-{dead_pid()}").write_bytes(b"")
    assert autoindex.running_index_build(cfg.index_path) is None


def test_off_by_config_does_nothing(built, auto_on):
    ws, cfg, corpus = built
    off = load_config(write_config(ws, corpus, "[index]\nauto_update = false\n"))
    _edit(corpus)
    before = _build_id(ws)
    assert autoindex.run(off) == "off"
    assert _build_id(ws) == before
    assert autoindex.read_state(off) == {"enabled": False}


def test_a_failure_keeps_the_previous_index(built, auto_on, tmp_path):
    ws, cfg, corpus = built
    before, dump = _build_id(ws), _dump(ws)
    broken = load_config(write_config(ws, tmp_path / "nowhere"))
    assert autoindex.run(broken) == "failed"
    assert _build_id(ws) == before and _dump(ws) == dump
    st = autoindex.read_state(broken)
    assert st["result"] == "failed" and st["message"].endswith("前の索引は変更していません)")
    assert not (ws / ".cf" / autoindex.LOCK_NAME).exists()


def test_a_missing_model_keeps_the_previous_index(built, auto_on, monkeypatch):
    """前の索引に埋め込みがあるとき、モデルが無ければ keyword だけの索引に置き換えずに止まる。"""
    ws, cfg, corpus = built
    monkeypatch.delenv("CF_TEST_EMBEDDER")
    monkeypatch.setenv("CF_HOME", str(ws / "no-home"))
    cfg = load_config(write_config(ws, corpus, "[embedding]\ncache_dir = '" + str(ws / "no-models").replace("\\", "/")
                                   + "'\n"))
    _edit(corpus)
    before = _build_id(ws)
    result = autoindex.run(cfg)
    assert result == "failed" and _build_id(ws) == before
    assert autoindex.read_state(cfg)["result"] == "failed"


def test_a_running_state_of_a_dead_process_reads_as_stopped(built):
    ws, cfg, corpus = built
    (ws / ".cf" / autoindex.STATE_NAME).write_text(
        json.dumps({"state": "running", "pid": dead_pid(), "started": "2026-01-01T00:00:00+0900"}), encoding="utf-8")
    assert autoindex.read_state(cfg)["state"] == "stopped"
    (ws / ".cf" / autoindex.STATE_NAME).write_text("not json", encoding="utf-8")
    assert autoindex.read_state(cfg) is None                     # 壊れていても、例外にしない


def test_a_running_state_whose_pid_now_belongs_to_another_process_reads_as_stopped(built, auto_on):
    """走らせたときの起動の識別子を書いておき、消えた後に pid が使い回されても、「走っている」と見誤らない。"""
    ws, cfg, corpus = built
    state = ws / ".cf" / autoindex.STATE_NAME
    autoindex.run(cfg)
    wrote = json.loads(state.read_text(encoding="utf-8"))
    assert wrote["pid"] == os.getpid() and wrote["start_id"] == process_start_id(os.getpid())
    if wrote["start_id"] is None:
        pytest.skip("この OS では、起動の識別子を読めない")
    running = {"state": "running", "pid": os.getpid(), "started": autoindex._now()}
    state.write_text(json.dumps({**running, "start_id": wrote["start_id"]}), encoding="utf-8")
    assert autoindex.read_state(cfg)["state"] == "running"
    (ws / ".cf" / autoindex.LOG_NAME).write_text("memory allocation of 340 bytes failed\n", encoding="utf-8")
    state.write_text(json.dumps({**running, "start_id": "ほかのプロセス"}), encoding="utf-8")
    now = autoindex.read_state(cfg)
    assert (now["state"], now["cause"]) == ("stopped", "memory") and "start_id" not in now


def _running_state(ws, started=None):
    """このプロセスが走らせていることにした、自動の更新の状態を書く。"""
    (ws / ".cf" / autoindex.STATE_NAME).write_text(
        json.dumps({"state": "running", "pid": os.getpid(), "started": started or autoindex._now()}), encoding="utf-8")


def test_a_state_that_is_being_replaced_is_read_again(built, being_replaced):
    # 1 度であきらめると、走っている更新が「一度も走っていない」と読まれる
    ws, cfg, corpus = built
    _running_state(ws)
    refused = being_replaced(autoindex.STATE_NAME, 3)
    assert autoindex.read_state(cfg)["state"] == "running" and len(refused) == 3


def _log_more(log, text):
    with open(log, "a", encoding="utf-8") as f:
        f.write(text)


def test_a_running_state_carries_the_progress_from_the_log(built):
    """status に出す進み具合(0.6.3 から): 走っている間、ログのいちばん新しい進み具合の行を読む。"""
    ws, cfg, corpus = built
    log = ws / ".cf" / autoindex.LOG_NAME
    _running_state(ws)
    assert "progress" not in autoindex.read_state(cfg)                # ログが無い
    log.write_text("[12:00:00] 自動の差分更新を始めます: x\n", encoding="utf-8")
    assert "progress" not in autoindex.read_state(cfg)                # 確かめの途中(進み具合の行がまだ無い)
    _log_more(log, "[12:00:01] 更新します: 変わったファイルがあります\n  取り込み中: 120 ファイル / 900 passage\n")
    assert autoindex.read_state(cfg)["progress"] == {"phase": "ingest", "files": 120}     # 分母が分からない行
    _log_more(log, "  取り込み中: 1,087 ファイル / 15,369 passage(11%、残り 約 95 秒)\n")
    assert autoindex.read_state(cfg)["progress"] == {"phase": "ingest", "files": 1087, "percent": 11,
                                                     "eta_seconds": 95}
    _log_more(log, "[12:01:40] 取り込みと分割: 9,589 ファイル / 3,000,000 行 / 120,000 passage(82.3 秒)\n")
    assert autoindex.read_state(cfg)["progress"] == {"phase": "ingested"}
    _log_more(log, "  埋め込み中: 12,000 / 40,000 passage(100 件/秒、残り 約 280 秒)\n")
    assert autoindex.read_state(cfg)["progress"] == {"phase": "embed", "done": 12000, "total": 40000,
                                                     "percent": 30, "eta_seconds": 280}
    _log_more(log, "[12:08:00] 埋め込み: 40,000 passage を計算、80,000 passage を使い回し\n")
    assert autoindex.read_state(cfg)["progress"] == {"phase": "embedded"}
    # 長いログは、終わりだけ読む
    _log_more(log, "  埋め込み中: 1 / 40,000 passage(1 件/秒、残り 約 9 秒)\n" * 2000
              + "  埋め込み中: 39,999 / 40,000 passage(100 件/秒、残り 約 0 秒)\n")
    assert log.stat().st_size > autoindex.PROGRESS_TAIL_BYTES * 4
    assert autoindex.read_state(cfg)["progress"]["done"] == 39999


def test_progress_is_not_read_from_an_older_log_or_a_finished_run(built, auto_on):
    ws, cfg, corpus = built
    log = ws / ".cf" / autoindex.LOG_NAME
    log.write_text("  取り込み中: 1,087 ファイル / 15,369 passage(11%、残り 約 95 秒)\n", encoding="utf-8")
    old = time.time() - 3600
    os.utime(log, (old, old))
    _running_state(ws)                                                # ログは、今回の更新より前に書かれたまま
    assert "progress" not in autoindex.read_state(cfg)
    os.utime(log, None)
    assert "progress" in autoindex.read_state(cfg)
    _running_state(ws, started="いつか")                               # 始めた時刻を読めなければ、出さない
    assert "progress" not in autoindex.read_state(cfg)
    assert autoindex.run(cfg) == "skipped"                            # 終わった後は、進み具合を出さない
    assert "progress" not in autoindex.read_state(cfg)


def test_status_shows_the_progress_of_a_running_auto_update(built):
    from context_foundation import mcp_server
    from context_foundation.render import _auto_update_agent, _auto_update_human

    ws, cfg, corpus = built
    _running_state(ws)
    (ws / ".cf" / autoindex.LOG_NAME).write_text(
        "  取り込み中: 1,087 ファイル / 15,369 passage(11%、残り 約 95 秒)\n", encoding="utf-8")
    _, text = mcp_server.call_tool(mcp_server._State(str(ws / ".cf" / "config.toml")), "status", {})
    assert ("progress: reading files 11% (1,087 files indexed so far), about 2 min left; "
            "search uses the previous index until it finishes") in text
    human = _auto_update_human(autoindex.read_state(cfg))
    assert human[1] == "    進み具合: ファイルを取り込んでいます(11%、1,087 ファイル、残り 約 2 分)"

    def both(progress):
        au = {"enabled": True, "state": "running", "started": "t", "pid": 1, "progress": progress}
        return _auto_update_agent(au), _auto_update_human(au)

    agent, human = both({"phase": "embed", "done": 12000, "total": 40000, "percent": 30, "eta_seconds": 45})
    assert "progress: computing embeddings 30% (12,000/40,000 passages), about 45 s left; " in agent
    assert human[1] == "    進み具合: 埋め込みを計算しています 12,000/40,000 passage(30%、残り 約 45 秒)"
    agent, human = both({"phase": "ingest", "files": 120})                       # 分母が分からないとき
    assert "progress: reading files (120 files indexed so far); " in agent
    assert human[1] == "    進み具合: ファイルを取り込んでいます(120 ファイル)"
    agent, human = both({"phase": "embedded"})
    assert "progress: embeddings done, writing the index; " in agent and "索引を書いています" in human[1]
    agent, human = both(None)                                                    # 分からなければ、前と同じ文
    assert "progress" not in agent and len(human) == 1


def test_the_hook_lock_is_given_back_even_when_off(built, auto_on, monkeypatch):
    ws, cfg, corpus = built
    off = load_config(write_config(ws, corpus, "[index]\nauto_update = false\n"))
    lock = ws / ".cf" / autoindex.LOCK_NAME
    lock.write_text("", encoding="ascii")                        # hook が作って、pid をまだ書いていない
    monkeypatch.setenv(autoindex.LOCKED_ENV, "1")
    assert autoindex.run(off) == "off"
    assert not lock.exists()


# ---- hook(ctxf.py) ----

def load_launcher(monkeypatch, cf_home: Path, plugin: Path):
    monkeypatch.setenv("CF_HOME", str(cf_home))
    monkeypatch.delenv("CF_PYTHON", raising=False)
    spec = importlib.util.spec_from_file_location("ctxf_auto_index_test", plugin / "ctxf.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakePopen:
    """subprocess.Popen の代わり。始め方(引数・フラグ・環境)を覚える。"""
    started: list = []
    fail = False

    def __init__(self, argv, **kw):
        if FakePopen.fail:
            raise OSError("cannot start")
        self.argv, self.kw, self.pid = argv, kw, os.getpid()
        FakePopen.started.append(self)


@pytest.fixture
def hook(monkeypatch, tmp_path, auto_on):
    """索引のある作業フォルダと、用意ができている入口。始めたプロセスは FakePopen に溜まる。"""
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    shutil.copy2(REPO / "ctxf.py", plugin / "ctxf.py")
    mod = load_launcher(monkeypatch, tmp_path / "home", plugin)
    monkeypatch.setenv("CF_PYTHON", sys.executable)
    FakePopen.started, FakePopen.fail = [], False
    monkeypatch.setattr(mod, "subprocess", types.SimpleNamespace(Popen=FakePopen, DEVNULL=subprocess.DEVNULL))
    ws = tmp_path / "ws"
    (ws / ".cf").mkdir(parents=True)
    (ws / ".cf" / "config.toml").write_text("[[source]]\nid = 'a'\nroot = '.'\n", encoding="utf-8")
    (ws / ".cf" / "index.db").write_bytes(b"")
    return mod, ws


def _session_start(monkeypatch, mod, cwd, capsys) -> str:
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps({"cwd": str(cwd)}).encode("utf-8"))))
    assert mod.session_hint(mcp=True) == 0
    return capsys.readouterr().out


def test_hook_starts_a_detached_process_and_answers(hook, monkeypatch, capsys):
    mod, ws = hook
    out = _session_start(monkeypatch, mod, ws / "sub", capsys)
    assert "additionalContext" in json.loads(out)
    assert len(FakePopen.started) == 1
    child = FakePopen.started[0]
    assert child.argv[:2] == [sys.executable, "-I"] and Path(child.argv[2]).name == "ctxf.py"
    assert child.argv[3:] == ["--run", "auto-index", "--config", str(ws / ".cf" / "config.toml")]
    kw = child.kw
    assert kw["stdin"] == subprocess.DEVNULL and kw["env"]["CF_AUTO_INDEX_LOCKED"] == "1"
    assert kw["stdout"] is kw["stderr"] and kw["stdout"] not in (None, subprocess.PIPE)      # hook につながない
    assert Path(kw["cwd"]) == ws
    if os.name == "nt":
        flags = kw["creationflags"]
        assert flags & mod._CREATE_NO_WINDOW and flags & mod._CREATE_NEW_PROCESS_GROUP
        assert not flags & 0x8                                   # DETACHED_PROCESS は使わない
    else:
        assert kw["start_new_session"] is True
    assert (ws / ".cf" / "auto-index.log").is_file()
    assert (ws / ".cf" / "auto-index.lock").read_text(encoding="ascii").split("|", 1)[0] == str(os.getpid())


def test_extension_start_begins_the_same_update_and_shares_the_lock(hook, monkeypatch, capsys):
    """拡張の auto-index-start は、hook と同じ差分更新を始め、同じロックを使う(後から hook が動いても 2 つ目は始めない)。"""
    mod, ws = hook
    assert mod.auto_index_start([str(ws / "sub")]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"index": str(ws / ".cf" / "index.db"), "started": os.getpid()}
    assert len(FakePopen.started) == 1
    assert FakePopen.started[0].argv[3:] == ["--run", "auto-index", "--config", str(ws / ".cf" / "config.toml")]
    _session_start(monkeypatch, mod, ws, capsys)
    assert len(FakePopen.started) == 1
    assert mod.auto_index_start([str(ws)]) == 0
    assert json.loads(capsys.readouterr().out)["started"] is None


def test_extension_start_does_nothing_without_an_index_setup_or_when_off(hook, monkeypatch, capsys, tmp_path,
                                                                         outside_any_workspace):
    mod, ws = hook
    other = tmp_path / "other"
    other.mkdir()
    assert mod.auto_index_start([str(other)]) == 0
    assert json.loads(capsys.readouterr().out) == {"index": None, "started": None}
    monkeypatch.setenv("CF_AUTO_INDEX", "0")
    mod.auto_index_start([str(ws)])
    assert json.loads(capsys.readouterr().out)["started"] is None
    monkeypatch.delenv("CF_AUTO_INDEX")
    monkeypatch.delenv("CF_PYTHON")
    mod.auto_index_start([str(ws)])
    assert json.loads(capsys.readouterr().out)["started"] is None
    assert not FakePopen.started and not (ws / ".cf" / "auto-index.lock").exists()


def test_hook_does_not_start_twice(hook, monkeypatch, capsys):
    mod, ws = hook
    _session_start(monkeypatch, mod, ws, capsys)
    _session_start(monkeypatch, mod, ws, capsys)
    assert len(FakePopen.started) == 1


def test_hook_recognizes_a_live_lock_with_a_long_identity(hook, monkeypatch, capsys, sleeper):
    mod, ws = hook
    identity = "linux:" + "0123abcd-" * 4 + "0123:987654321"
    monkeypatch.setattr(mod, "_process_start_id", lambda pid: identity)
    (ws / ".cf" / "auto-index.lock").write_text(f"{sleeper().pid}|{identity}", encoding="ascii")
    _session_start(monkeypatch, mod, ws, capsys)
    assert not FakePopen.started


def test_hook_does_not_start_while_a_lock_is_held(hook, monkeypatch, capsys, sleeper):
    mod, ws = hook
    (ws / ".cf" / "auto-index.lock").write_text(str(sleeper().pid), encoding="ascii")
    out = _session_start(monkeypatch, mod, ws, capsys)
    assert "additionalContext" in json.loads(out) and not FakePopen.started


@pytest.mark.parametrize("alive", [True, None])
def test_hook_keeps_old_live_or_unknown_lock(hook, monkeypatch, capsys, alive):
    mod, ws = hook
    lock = ws / ".cf" / autoindex.LOCK_NAME
    lock.write_text("12345", encoding="ascii")
    old = time.time() - 48 * 3600
    os.utime(lock, (old, old))
    monkeypatch.setattr(mod, "_pid_alive", lambda pid: alive)
    _session_start(monkeypatch, mod, ws, capsys)
    assert not FakePopen.started and lock.exists()


def test_hook_recovers_lock_after_pid_reuse(hook, monkeypatch, capsys):
    mod, ws = hook
    lock = ws / ".cf" / autoindex.LOCK_NAME
    lock.write_text("12345|linux:old", encoding="ascii")
    monkeypatch.setattr(mod, "_pid_alive", lambda pid: True)
    monkeypatch.setattr(mod, "_process_start_id", lambda pid: "linux:new")

    _session_start(monkeypatch, mod, ws, capsys)

    assert len(FakePopen.started) == 1
    assert lock.read_text(encoding="ascii") == f"{os.getpid()}|linux:new"


def test_hook_log_does_not_truncate_a_hard_link_target(hook, monkeypatch, capsys, tmp_path):
    mod, ws = hook
    target = tmp_path / "important.txt"
    target.write_text("keep this", encoding="utf-8")
    log = ws / ".cf" / autoindex.LOG_NAME
    os.link(target, log)
    _session_start(monkeypatch, mod, ws, capsys)
    assert len(FakePopen.started) == 1
    assert target.read_text(encoding="utf-8") == "keep this"
    assert not os.path.samefile(target, log)


def test_hook_refuses_a_log_replaced_before_exclusive_create(hook, monkeypatch, capsys, tmp_path):
    mod, ws = hook
    target = tmp_path / "important.txt"
    target.write_text("keep this", encoding="utf-8")
    log = ws / ".cf" / autoindex.LOG_NAME
    original = os.open

    def open_raced(path, flags, *args):
        if Path(path) == log:
            os.link(target, log)
        return original(path, flags, *args)

    monkeypatch.setattr(mod.os, "open", open_raced)
    _session_start(monkeypatch, mod, ws, capsys)
    assert not FakePopen.started and target.read_text(encoding="utf-8") == "keep this"
    assert not (ws / ".cf" / autoindex.LOCK_NAME).exists()


def test_hook_takes_over_a_stale_lock(hook, monkeypatch, capsys):
    mod, ws = hook
    lock = ws / ".cf" / "auto-index.lock"
    lock.write_text(str(dead_pid()), encoding="ascii")
    _session_start(monkeypatch, mod, ws, capsys)
    assert len(FakePopen.started) == 1 and lock.read_text(encoding="ascii").split("|", 1)[0] == str(os.getpid())
    assert not (ws / ".cf" / "auto-index.lock.break").exists()


def test_hook_waits_for_a_lock_that_has_no_pid_yet(hook, monkeypatch, capsys):
    mod, ws = hook
    (ws / ".cf" / "auto-index.lock").write_text("", encoding="ascii")      # 別のセッションが作ったばかり
    _session_start(monkeypatch, mod, ws, capsys)
    assert not FakePopen.started


def test_hook_does_not_start_while_a_manual_build_runs(hook, monkeypatch, capsys, sleeper):
    mod, ws = hook
    (ws / ".cf" / f"index.db.tmp-{sleeper().pid}").write_bytes(b"")
    _session_start(monkeypatch, mod, ws, capsys)
    assert not FakePopen.started and not (ws / ".cf" / "auto-index.lock").exists()
    # 動いていない pid の残りは、気にしない
    for f in (ws / ".cf").glob("index.db.tmp-*"):
        f.unlink()
    (ws / ".cf" / f"index.db.tmp-{dead_pid()}").write_bytes(b"")
    _session_start(monkeypatch, mod, ws, capsys)
    assert len(FakePopen.started) == 1


def test_hook_does_not_start_when_turned_off(hook, monkeypatch, capsys):
    mod, ws = hook
    monkeypatch.setenv("CF_AUTO_INDEX", "0")
    _session_start(monkeypatch, mod, ws, capsys)
    assert not FakePopen.started and not (ws / ".cf" / "auto-index.lock").exists()
    monkeypatch.delenv("CF_AUTO_INDEX")
    (ws / ".cf" / "config.toml").write_text("[index]\nauto_update = false\n", encoding="utf-8")
    _session_start(monkeypatch, mod, ws, capsys)
    assert not FakePopen.started and not (ws / ".cf" / "auto-index.lock").exists()


def test_auto_update_setting_is_read_safely(hook, tmp_path):
    mod, ws = hook
    cfg = tmp_path / "c.toml"

    def enabled(text: str | None) -> bool:
        if text is not None:
            cfg.write_text(text, encoding="utf-8")
        return mod._auto_update_enabled(str(cfg))

    assert mod._auto_update_enabled(str(tmp_path / "missing.toml")) is False     # 読めなければ始めない
    assert enabled("[[source]]\nid='a'\nroot='.'\n") is True                       # 書いていなければ既定の入
    assert enabled("[index]\n# auto_update = false\n") is True                    # 注釈は無視
    assert enabled("[index]\nauto_update = true\n") is True
    assert enabled("[index]\nauto_update = false\n") is False
    assert enabled("[index]\nauto_update = false  # 切る\n") is False
    assert enabled("[index]\nauto_update = 'no'\n") is False                      # 真偽でなければ始めない
    assert enabled("[index\nauto_update = ") is False                              # 壊れていれば始めない


def test_hook_gives_back_the_lock_when_the_process_cannot_start(hook, monkeypatch, capsys):
    mod, ws = hook
    FakePopen.fail = True
    out = _session_start(monkeypatch, mod, ws, capsys)
    assert "additionalContext" in json.loads(out)                  # セッションは止めない
    assert not (ws / ".cf" / "auto-index.lock").exists()
    FakePopen.fail = False
    _session_start(monkeypatch, mod, ws, capsys)
    assert len(FakePopen.started) == 1


def test_hook_does_nothing_without_an_index(hook, monkeypatch, capsys, tmp_path, outside_any_workspace):
    mod, ws = hook
    other = tmp_path / "other"
    other.mkdir()
    assert _session_start(monkeypatch, mod, other, capsys) == "" and not FakePopen.started


def test_hook_does_nothing_without_setup(hook, monkeypatch, capsys):
    mod, ws = hook
    monkeypatch.delenv("CF_PYTHON")
    out = _session_start(monkeypatch, mod, ws, capsys)
    assert "additionalContext" in json.loads(out)                  # 用意が要ることは知らせる
    assert not FakePopen.started and not (ws / ".cf" / "auto-index.lock").exists()


def test_hook_survives_a_broken_input(hook, monkeypatch, capsys):
    mod, ws = hook
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"not json")))
    assert mod.session_hint(mcp=True) == 0


# ---- 実際に切り離して流す(別のプロセスで) ----

def _wait_done(ws: Path, before: dict | None = None, timeout: float = 180.0) -> dict:
    """自動の更新が終わるのを待って、その様子を返す。before は、前の回の様子(同じなら、まだ始まっていない)。開始の時刻では
    見分けない: 精度は秒で、時計が戻ることもある(WSL で落ちた)。"""
    state_file, lock = ws / ".cf" / "auto-index.json", ws / ".cf" / "auto-index.lock"
    end = time.time() + timeout
    while time.time() < end:
        try:
            st = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            st = {}
        if st.get("state") == "done" and st != before and not lock.exists():
            return st
        time.sleep(0.2)
    raise AssertionError(f"自動の更新が終わりません: {state_file.read_text(encoding='utf-8') if state_file.exists() else ''}")


def _session_hint_process(ws: Path) -> tuple[subprocess.CompletedProcess, float]:
    env = dict(os.environ, CF_PYTHON=sys.executable, CF_TEST_EMBEDDER="hash",
               PYTHONPATH=os.pathsep.join(filter(None, [str(REPO / "src"), os.environ.get("PYTHONPATH")])))
    env.pop("CF_AUTO_INDEX", None)
    env.pop("CF_AUTO_INDEX_LOCKED", None)
    t0 = time.perf_counter()
    r = subprocess.run([sys.executable, "-I", str(REPO / "ctxf.py"), "session-hint", "--mcp"], capture_output=True,
                       input=json.dumps({"cwd": str(ws)}).encode("utf-8"), env=env, cwd=ws.parent, timeout=60)
    return r, time.perf_counter() - t0


def test_a_real_session_start_updates_the_index_in_the_background(built, auto_on):
    ws, cfg, corpus = built
    first = _build_id(ws)
    r, seconds = _session_hint_process(ws)
    assert r.returncode == 0 and "additionalContext" in json.loads(r.stdout)
    assert seconds < 10                                              # hook の timeoutSec
    st = _wait_done(ws)
    assert st["result"] == "skipped" and _build_id(ws) == first       # 変わっていなければ、書き直さない
    assert (ws / ".cf" / "auto-index.log").is_file()

    _edit(corpus)
    r, seconds = _session_hint_process(ws)
    assert r.returncode == 0 and seconds < 10
    st = _wait_done(ws, before=st)
    assert st["result"] == "updated", st
    assert _build_id(ws) != first and autoindex.check_current(cfg)[0] is None


def test_state_file_is_written_even_if_a_reader_blocks_the_replace(built, monkeypatch):
    ws, cfg, corpus = built
    real, calls = os.replace, []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("読まれている間は置き換えられない")
        real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    autoindex._write_state(cfg, {"state": "done", "result": "skipped"})
    assert json.loads(autoindex.state_path(cfg).read_text(encoding="utf-8"))["state"] == "done"


# ---- status ----

def test_status_shows_the_last_auto_update(built, auto_on):
    from context_foundation import mcp_server

    ws, cfg, corpus = built
    assert autoindex.run(cfg) == "skipped"
    env = dict(os.environ, CF_TEST_EMBEDDER="hash", PYTHONIOENCODING="utf-8",
               PYTHONPATH=os.pathsep.join(filter(None, [str(REPO / "src"), os.environ.get("PYTHONPATH")])))

    def cli(*fmt):
        r = subprocess.run([sys.executable, "-m", "context_foundation", "status", *fmt], cwd=ws, env=env,
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
        assert r.returncode == 0, r.stderr
        return r.stdout

    agent = cli("--format", "agent")
    assert "last auto update" in agent and "no file changes, index kept" in agent
    assert "最後の自動の更新" in cli("--format", "human")
    assert json.loads(cli("--format", "json"))["auto_update"]["result"] == "skipped"
    is_error, text = mcp_server.call_tool(mcp_server._State(str(ws / ".cf" / "config.toml")), "status", {})
    assert not is_error and "last auto update" in text and len(text.encode("utf-8")) < HARD_MAX_BYTES


def test_status_says_when_it_is_off_or_never_ran(built):
    from context_foundation import mcp_server

    ws, cfg, corpus = built
    config = str(ws / ".cf" / "config.toml")
    _, text = mcp_server.call_tool(mcp_server._State(config), "status", {})
    assert "auto update" not in text                                  # 一度も走っていなければ、何も出さない
    write_config(ws, corpus, "[index]\nauto_update = false\n")
    _, text = mcp_server.call_tool(mcp_server._State(config), "status", {})
    assert "auto update at session start: off" in text
