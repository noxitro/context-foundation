"""検索の画面から始める索引づくり(indexjob.py)。切り離したプロセスで CLI を流し、様子をファイルに書く。"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from context_foundation import indexjob
from context_foundation.sysinfo import process_start_id


def wait_done(cf: Path, seconds: float = 120) -> dict:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        job = indexjob.read_job(cf)
        if job and job["state"] != "running":
            return job
        time.sleep(0.2)
    raise AssertionError("索引づくりが終わりません")


def test_the_boot_line_starts_from_the_package_folder_alone():
    # 走らせる側を起こす 1 行は、パッケージの場所を受け取ってから読む(仮想環境には、パッケージを入れていない)
    r = subprocess.run([sys.executable, "-I", "-c", indexjob.BOOT, indexjob.PKG_PARENT, "nope"],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 2


def test_read_job_is_none_without_a_record_and_never_raises(tmp_path):
    assert indexjob.read_job(tmp_path) is None
    assert indexjob.stop(tmp_path) is False
    indexjob.state_path(tmp_path).write_text("{ not json", encoding="utf-8")
    assert indexjob.read_job(tmp_path) is None
    indexjob.state_path(tmp_path).write_text('["a list"]', encoding="utf-8")
    assert indexjob.read_job(tmp_path) is None


def test_a_running_record_whose_process_is_gone_reads_as_stopped(tmp_path):
    indexjob._write(indexjob.state_path(tmp_path), {"id": "a", "action": "update", "pid": 2 ** 22 + 4321,
                                                    "started": indexjob._now(), "state": "running"})
    job = indexjob.read_job(tmp_path)
    assert job["state"] == "stopped" and job["action"] == "update"
    assert indexjob.stop(tmp_path) is False


def test_a_job_that_finishes_while_being_read_is_not_taken_for_stopped():
    """走らせる側は「終わった」と書いてから消える。その間際に読んでも、止まったと見誤らない(読み直す)。"""
    gone = 2 ** 22 + 4321
    running = {"id": "a", "pid": gone, "started": indexjob._now(), "state": "running"}
    done = {**running, "state": "done", "result": "ok", "code": 0}
    assert indexjob._settled(running, lambda: done) == (done, False)             # 読み直すと、終わっていた
    assert indexjob._settled(running, lambda: running) == (running, True)        # 本当に止まった
    assert indexjob._settled(running, lambda: None) == (running, True)
    assert indexjob._settled(running, lambda: {**done, "id": "b"}) == (running, True)   # 別の仕事の結果は使わない
    assert indexjob._settled(done, lambda: 1 / 0) == (done, False)               # 終わっていれば、読み直さない


def test_writing_the_state_retries_while_a_reader_holds_the_file(tmp_path, monkeypatch):
    """Windows では、読む側が開いている間は置き換えられない。あきらめずに試し直す(「終わった」を書き落とさない)。"""
    import os
    real, calls = os.replace, []

    def busy(src, dst):
        calls.append(dst)
        if len(calls) < 4:
            raise PermissionError(13, "The process cannot access the file")
        real(src, dst)

    monkeypatch.setattr(indexjob.os, "replace", busy)
    path = indexjob.state_path(tmp_path)
    indexjob._write(path, {"id": "a", "state": "done", "result": "ok"})
    assert len(calls) == 4 and json.loads(path.read_text(encoding="utf-8"))["result"] == "ok"
    assert [p.name for p in tmp_path.iterdir()] == [path.name]          # 途中の名前のファイルを残さない


def test_a_build_runs_detached_and_leaves_its_result(tmp_path, corpus_copy):
    cf = corpus_copy / ".cf"
    job = indexjob.start(cf, "create", [["index", "--workspace", str(corpus_copy), "app"]])
    assert job["state"] in ("running", "done") and job["action"] == "create" and job["id"]
    done = wait_done(cf)
    assert done["id"] == job["id"] and done["state"] == "done" and done["result"] == "ok" and done["code"] == 0
    assert (cf / "index.db").is_file() and (cf / indexjob.LOG_NAME).is_file()
    assert (cf / ".gitignore").is_file()
    # 様子のファイルは、決まった項目だけ(コマンドや合言葉を書かない)
    raw = json.loads(indexjob.state_path(cf).read_text(encoding="utf-8"))
    assert set(raw) <= {"id", "action", "pid", "start_id", "started", "state", "result", "code", "finished",
                        "seconds", "message"}


def test_a_failed_build_keeps_the_reason_and_stops_before_the_next_command(tmp_path):
    cf = tmp_path / ".cf"
    missing = tmp_path / "nowhere.toml"
    job = indexjob.start(cf, "update", [["index", "--config", str(missing)],
                                        ["index", "--workspace", str(tmp_path), str(tmp_path)]])
    done = wait_done(cf)
    assert done["id"] == job["id"] and done["result"] == "failed" and done["code"] != 0
    assert done.get("message")
    assert not (cf / "index.db").exists()              # 1 つめで止まり、2 つめは流さない


def test_stop_ends_the_process_and_records_it(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        indexjob._write(indexjob.state_path(tmp_path), {
            "id": "s", "action": "rebuild", "pid": p.pid, "start_id": process_start_id(p.pid),
            "started": indexjob._now(), "state": "running"})
        assert indexjob.read_job(tmp_path)["state"] == "running"
        assert indexjob.stop(tmp_path) is True
        assert p.wait(timeout=30) is not None
        job = indexjob.read_job(tmp_path)
        assert job["state"] == "done" and job["result"] == "stopped"
        assert indexjob.stop(tmp_path) is False
    finally:
        if p.poll() is None:
            p.kill()


def test_the_boot_line_reads_nothing_outside_the_standard_library():
    """走らせる側を起こす 1 行が読むのは、標準ライブラリとこのパッケージだけ(用意の前の python でも動く)。"""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import context_foundation.indexjob, context_foundation.setupjob; "
            "extra = sorted({m.split('.')[0] for m in sys.modules} - set(sys.stdlib_module_names) "
            "- {'context_foundation', '__main__'}); print(extra); raise SystemExit(1 if extra else 0)")
    r = subprocess.run([sys.executable, "-I", "-S", "-c", code, indexjob.PKG_PARENT],
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


def test_a_record_whose_start_id_cannot_be_read_is_not_taken_for_running(tmp_path, monkeypatch):
    """状態に起動の識別子があるのに、いまの pid から読めない(システムやほかの利用者のプロセスに使い回された)なら、
    走っているとはみなさない(電源断などで残った「走っている」が、いつまでも消えないことがあった)。"""
    import os

    from context_foundation import sysinfo
    raw = {"id": "a", "action": "update", "pid": os.getpid(), "start_id": process_start_id(os.getpid()) or "x:1",
           "started": indexjob._now(), "state": "running"}
    indexjob._write(indexjob.state_path(tmp_path), raw)
    if process_start_id(os.getpid()) is not None:
        assert indexjob.read_job(tmp_path)["state"] == "running"
    monkeypatch.setattr(sysinfo, "process_start_id", lambda pid: None)
    assert indexjob.read_job(tmp_path)["state"] == "stopped"
    assert indexjob.stop(tmp_path) is False
    for bad in (True, 0, -5, "12"):                       # pid として読めない値
        assert indexjob._alive({**raw, "pid": bad}) is False


def test_stop_does_not_kill_by_pid_alone_and_removes_the_unfinished_index(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        state = {"id": "s", "action": "rebuild", "pid": p.pid, "started": indexjob._now(), "state": "running"}
        if process_start_id(p.pid) is not None:
            # 起動の識別子の無い状態(この道具が書いたものではない)では、pid だけを信じて止めない
            indexjob._write(indexjob.state_path(tmp_path), state)
            assert indexjob.stop(tmp_path) is False and p.poll() is None
        indexjob._write(indexjob.state_path(tmp_path), {**state, "start_id": process_start_id(p.pid)})
        index = tmp_path / "index.db"
        left = [index.with_name(f"index.db.tmp-{p.pid}{tail}") for tail in ("", "-wal", "-journal")]
        other = index.with_name(f"index.db.tmp-{p.pid + 1}")
        partial = index.with_name("index.db.partial")
        for f in (*left, other, partial):
            f.write_bytes(b"x")
        assert indexjob.stop(tmp_path, index) is True
        assert p.wait(timeout=30) is not None
        # 止めたものの途中のファイルは消す(pid が使い回されると、走っていると見誤る)。ほかは残す
        assert not any(f.exists() for f in left) and other.exists() and partial.exists()
    finally:
        if p.poll() is None:
            p.kill()


def test_a_second_job_steps_aside_and_leaves_the_running_one_alone(tmp_path):
    """2 つの画面から同時に始めたとき、後から来たほうは、走っている仕事の様子とログを書き直さない。"""
    import os
    import pytest
    cf = tmp_path / ".cf"
    cf.mkdir()
    state = indexjob.state_path(cf)
    running = {"id": "first", "action": "update", "pid": os.getpid(), "start_id": process_start_id(os.getpid()),
               "started": indexjob._now(), "state": "running"}
    indexjob._write(state, running)
    (cf / indexjob.LOG_NAME).write_text("first job's log\n", encoding="utf-8")
    assert indexjob._run(state, "second", "update", "[]") == 3
    assert indexjob._launch(state, "second", "update", "[]") == 0
    indexjob._write_final(state, lambda: indexjob._read_raw(cf), "second", {"id": "second", "state": "done"})
    assert json.loads(state.read_text(encoding="utf-8")) == running
    assert (cf / indexjob.LOG_NAME).read_text(encoding="utf-8") == "first job's log\n"
    with pytest.raises(indexjob.JobBusy):
        indexjob.start(cf, "update", [["index", "--config", str(tmp_path / "nowhere.toml")]])
    assert json.loads(state.read_text(encoding="utf-8")) == running
    # 走っているものが無ければ(終わった・止まった)、書く
    indexjob._write(state, {**running, "state": "done", "result": "ok"})
    indexjob._write_final(state, lambda: indexjob._read_raw(cf), "second", {"id": "second", "state": "done"})
    assert json.loads(state.read_text(encoding="utf-8"))["id"] == "second"


def test_a_leftover_unfinished_index_is_not_a_running_build_once_its_pid_is_reused(tmp_path):
    """止められた索引づくりの残した <索引>.tmp-<pid> の pid が、後から始まった別のプロセスに使い回されていても、
    索引づくりが走っているとは数えない(プロセスが、ファイルが最後に書かれた後に始まっている)。"""
    import os

    from context_foundation import sysinfo
    from context_foundation.autoindex import running_index_build
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        dest = tmp_path / "index.db"
        tmp = dest.with_name(f"index.db.tmp-{p.pid}")
        tmp.write_bytes(b"x")
        assert sysinfo.file_writer_alive(tmp, p.pid) is True
        assert running_index_build(dest) == p.pid                    # 書いているプロセス
        started = sysinfo.process_started_at(p.pid)
        if started is not None:                                      # 始まった時刻の分かる OS(Windows・Linux)
            assert abs(started - time.time()) < 300
            old = time.time() - 3600
            os.utime(tmp, (old, old))                                # 1 時間前に書かれたきり。今のプロセスは、その後に始まった
            assert sysinfo.file_writer_alive(tmp, p.pid) is False
            assert running_index_build(dest) is None
    finally:
        p.kill()
        p.wait(timeout=30)
    assert sysinfo.file_writer_alive(tmp, p.pid) is False            # いなくなったプロセス
