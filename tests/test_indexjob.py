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


def test_the_module_imports_only_the_standard_library_at_the_top():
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
