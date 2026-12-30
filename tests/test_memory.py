"""PC のメモリが足りないとき: 使うメモリを減らしていることと、足りずにプロセスごと消えたときに、わけを出すこと。

numpy の行列の計算(OpenBLAS)と tokenizers は、メモリを割り当てられないと、Python の例外にせずにプロセスを終わらせる。
索引づくりが、わけを残さずに途中で消えていた(0.8.20 まで)。例外になる不足の続け方は、test_embed_errors.py。
"""
from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

import context_foundation
from context_foundation import autoindex, indexjob, webui
from context_foundation.config import load_config
from context_foundation.render import _auto_update_agent, _auto_update_human

from test_auto_index import dead_pid
from test_indexjob import wait_done

ROOT = Path(__file__).resolve().parent.parent
THREADS = ("OPENBLAS_NUM_THREADS", "OPENBLAS_DEFAULT_NUM_THREADS", "GOTO_NUM_THREADS", "OMP_NUM_THREADS")
GIVING_UP = "OpenBLAS error: Memory allocation still failed after 10 retries, giving up.\n"
CPUS = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1

# numpy に付いてくる OpenBLAS のスレッドの数(ほかの計算の部品を使う numpy なら None)
COUNT = """
import ctypes, glob, os, numpy
found = [p for d in ("numpy.libs", os.path.join("numpy", ".dylibs"))
         for p in glob.glob(os.path.join(os.path.dirname(os.path.dirname(numpy.__file__)), d, "*openblas*"))]
print(ctypes.CDLL(found[0]).scipy_openblas_get_num_threads64_() if found else None)
"""


def run_python(code: str, **env) -> str:
    """テストの用意(conftest.py)が決めたスレッドの数を外した子で、code を流した出力。"""
    clean = {k: v for k, v in os.environ.items() if k not in THREADS}
    clean["PYTHONPATH"] = os.pathsep.join([str(ROOT / "src"), os.environ.get("PYTHONPATH", "")])
    out = subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=ROOT, env={**clean, **env}, capture_output=True,
                         text=True, encoding="utf-8", timeout=120)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


@pytest.mark.parametrize("env, threads", [
    ({}, "1"),
    ({"OMP_NUM_THREADS": "3"}, "1"),                 # ほかの道具のための値には、左右されない
    ({"OPENBLAS_NUM_THREADS": "0"}, "1"),            # 数として使えない値は、決めていないのと同じ
    ({"OPENBLAS_NUM_THREADS": "2"}, str(min(2, CPUS))),      # OpenBLAS の数を利用者が決めていれば、そのとおりにする
])
def test_numpy_is_loaded_with_one_thread_unless_the_user_chose(env, threads):
    assert run_python("import context_foundation" + COUNT, **env) in (threads, "None")


def test_the_launcher_sets_the_same_and_keeps_a_choice_of_the_user():
    show = "; import os; print(os.environ['OPENBLAS_DEFAULT_NUM_THREADS'])"
    for code in ("import context_foundation", "import runpy; runpy.run_path('ctxf.py')"):
        assert run_python(code + show) == context_foundation.NUMPY_THREADS["OPENBLAS_DEFAULT_NUM_THREADS"] == "1"
        assert run_python(code + show, OPENBLAS_DEFAULT_NUM_THREADS="4") == "4"


def test_nothing_goes_through_openblas_at_search_time():
    """OpenBLAS を通る計算は、初めの 1 回に作業用のメモリを取り、取れないとプロセスごと終わる(検索のサーバーも消える)。"""
    names = {"dot", "matmul", "inner", "vdot", "tensordot"}
    found = [f"{p.name}:{n.lineno}" for p in (ROOT / "src").rglob("*.py")
             for n in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
             if isinstance(n, ast.MatMult) or (isinstance(n, ast.BinOp) and isinstance(n.op, ast.MatMult))
             or (isinstance(n, ast.Attribute) and n.attr in names)]
    assert found == []


def test_the_editor_does_not_get_the_number_of_threads(monkeypatch):
    seen: dict = {}
    monkeypatch.setattr(webui.subprocess, "Popen", lambda argv, **kw: seen.update(kw))
    monkeypatch.setenv("OPENBLAS_DEFAULT_NUM_THREADS", "1")
    webui.launch_detached(["editor"])
    assert "OPENBLAS_DEFAULT_NUM_THREADS" not in seen["env"]
    monkeypatch.setenv("OPENBLAS_DEFAULT_NUM_THREADS", "8")           # 利用者が決めた値は、そのまま渡す
    webui.launch_detached(["editor"])
    assert seen["env"]["OPENBLAS_DEFAULT_NUM_THREADS"] == "8"


def test_an_index_with_its_settings_inside_is_read_without_numpy(corpus_copy):
    """自動の更新は、設定を読んでから「走っている」と書く。設定を読むときに numpy を読むと、そこで消えたことが残らない。"""
    make_index(corpus_copy)
    code = ("import sys; from context_foundation.config import load_config; from pathlib import Path; "
            f"load_config(Path({str(corpus_copy / '.cf' / 'index.db')!r})); print('numpy' in sys.modules)")
    assert run_python(code) == "False"


# ---- 消えたわけ ----

@pytest.mark.parametrize("tail, cause", [
    (GIVING_UP * 24, "memory"),
    (GIVING_UP * 3 + "OpenBLAS error: Memory al", "memory"),                         # 最後の行は、途中で切れることが多い
    ("  取り込み中: 10 ファイル" + GIVING_UP, "memory"),                             # 前の行とつながった
    ("OpenBLAS error: Memory al", None),
    ("memory allocation of 340 bytes failed\nnote: run with `RUST_BACKTRACE=1` environment variable\n", "memory"),
    ("terminate called after throwing an instance of 'std::bad_alloc'\n  what():  std::bad_alloc\n", "memory"),
    ("Traceback (most recent call last):\nnumpy._core._exceptions._ArrayMemoryError: Unable to allocate 9 GiB\n", "memory"),
    ("Traceback (most recent call last):\nMemoryError\n", "memory"),
    ("注意: メモリが足りないので、2 秒待って、同じ束をやり直します\n", None),        # 待っている間に止められた
    ("  注意: app:MemoryError.cs を構文で分けられなかったので、行で分けます(MemoryError: )\n", None),
    ("MemoryErrorTest.cs を読みました\n", None),
    ("", None),
    (GIVING_UP + "x" * 5000, None),                                                  # 終わりだけを見る
])
def test_the_end_of_the_log_tells_a_lack_of_memory(tmp_path, tail, cause):
    log = tmp_path / "a.log"
    log.write_text(tail, encoding="utf-8")
    assert indexjob.death_cause(log, time.time() - 5) == cause


def test_a_log_of_an_earlier_run_or_no_log_tells_nothing(tmp_path):
    log = tmp_path / "a.log"
    assert indexjob.death_cause(log, time.time()) is None
    log.write_text(GIVING_UP, encoding="utf-8")
    os.utime(log, (time.time() - 60,) * 2)
    assert indexjob.death_cause(log, time.time() - 30) is None
    assert indexjob.death_cause(log, time.time() - 90) == "memory"
    assert indexjob.death_cause(log, None) is None                                   # 始めた時刻を読めない


# ---- 本物の流れ: numpy を読むところで、OpenBLAS と同じ終わり方をする ----

def make_index(ws: Path) -> None:
    """設定を索引の中に持つ索引(config.toml は無い)を作る。"""
    from context_foundation.cli import main
    assert main(["index", "--workspace", str(ws), "app", "--quiet"]) == 0
    assert not (ws / ".cf" / "config.toml").exists()


@pytest.fixture
def broken_numpy(tmp_path, monkeypatch):
    """numpy を読むと、OpenBLAS がメモリを取れなかったときと同じく、行を書いてプロセスごと終わる置き場(パッケージの写しと、
    偽の numpy)。message を空にすると、何も書かずに終わる。"""
    lib = tmp_path / "lib"
    shutil.copytree(ROOT / "src" / "context_foundation", lib / "context_foundation",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (lib / "numpy").mkdir()

    def make(message: str) -> str:
        (lib / "numpy" / "__init__.py").write_text(
            f"import os, sys\nsys.stderr.write({message!r})\nsys.stderr.flush()\nos._exit(1)\n", encoding="utf-8")
        return str(lib)
    monkeypatch.setattr(indexjob, "PKG_PARENT", str(lib))
    return make


@pytest.mark.parametrize("message, cause", [(GIVING_UP * 3, "memory"), ("", None)])
def test_a_build_that_vanishes_says_why(broken_numpy, corpus_copy, message, cause):
    broken_numpy(message)
    cf = corpus_copy / ".cf"
    indexjob.start(cf, "create", [["index", "--workspace", str(corpus_copy), "app"]])
    job = wait_done(cf)
    assert (job["state"], job["result"], job.get("cause")) == ("stopped", "stopped", cause)
    assert not (cf / "index.db").exists()


def test_a_build_stopped_by_the_user_has_no_cause(tmp_path):
    """止めたものは、state が done。ログに何が書いてあっても、わけは付けない。"""
    now = indexjob._now()
    (tmp_path / indexjob.LOG_NAME).write_text(GIVING_UP, encoding="utf-8")
    indexjob._write(indexjob.state_path(tmp_path), {"id": "a", "action": "update", "pid": dead_pid(), "started": now,
                                                    "finished": now, "state": "done", "result": "stopped"})
    job = indexjob.read_job(tmp_path)
    assert (job["state"], job["result"]) == ("done", "stopped") and "cause" not in job


@pytest.mark.parametrize("message, cause", [(GIVING_UP, "memory"), ("", None)])
def test_an_automatic_update_that_vanishes_is_recorded_and_says_why(broken_numpy, corpus_copy, monkeypatch, message, cause):
    """設定を索引の中に持つ形でも、「走っている」と書いてから numpy を読む(前の回の結果が、出たままにならない)。"""
    make_index(corpus_copy)
    cf = corpus_copy / ".cf"
    (cf / autoindex.STATE_NAME).write_text(json.dumps({"state": "done", "result": "skipped"}), encoding="utf-8")
    with open(next((corpus_copy / "app").rglob("*.cs")), "a", encoding="utf-8") as f:
        f.write("\n// changed\n")
    env = {k: v for k, v in os.environ.items() if k != "CF_AUTO_INDEX"}
    boot = ("import sys; sys.path.insert(0, sys.argv[1]); from context_foundation.cli import main; "
            "raise SystemExit(main(sys.argv[2:]))")
    with open(cf / autoindex.LOG_NAME, "wb") as log:                                 # hook と同じく、標準エラーをログにする
        subprocess.run([sys.executable, "-I", "-X", "utf8", "-c", boot, broken_numpy(message), "auto-index", "--config",
                        str(cf / "index.db")], env=env, stdout=log, stderr=log, timeout=120)
    state = autoindex.read_state(load_config(cf / "index.db"))
    assert (state["state"], state.get("cause")) == ("stopped", cause)

    agent, human = _auto_update_agent(state), _auto_update_human(state)
    assert "stopped before finishing, previous index kept (" in agent and "log: .cf/auto-index.log" in agent
    assert ("this PC ran out of memory" in agent) == (cause == "memory") == ("no reason was recorded" not in agent)
    assert human[0].endswith("途中で止まりました(前の索引のまま)") and ".cf/auto-index.log" in human[1]
    assert ("PC のメモリが足りず" in human[1]) == (cause == "memory") == ("わけの記録はありません" not in human[1])
