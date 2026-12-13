"""検索の画面から始める用意(setup)(0.7.5 から)。切り離したプロセスで `ctxf.py setup` を流し、様子をファイルに書く。

用意は、Python のパッケージ(約 200 MB)を PyPI から入れる。数分かかるので、索引づくり(indexjob.py)と同じ形で、
画面のサーバーとは別のプロセスで動かす。

  サーバー ─ start() ─→ 取り次ぎ(launch。すぐ終わる) ─→ 走らせる側(run。切り離して動く) ─→ ctxf.py setup

- 様子は <利用者ごとの置き場>/context-setup.json、出力は同じ場所の context-setup.log(毎回書き直す)
- 始められるのは、用意の前の画面(webui.BareState)だけ。仮想環境の python で動いているサーバーは、自分が使って
  いる仮想環境を書き直せないので、頼みのファイル(write_request)を書いて終わり、入口(ctxf.py の ui)が用意の前の
  画面を起こし直す。その画面が、頼みを読んで(take_request)用意を始める
- 用意の様子(済んでいるか・GPU の選び方・置き場)は、入口のスクリプト ctxf.py をモジュールとして読んで聞く
  (同じ決め方を 2 か所に書かない)。入口が見つからない起動の形(`python -m context_foundation ui`)では、
  画面から用意はできない(info が None)

このファイルが読むのは、標準ライブラリと、同じく標準ライブラリだけの indexjob・sysinfo だけ(用意の前でも動く)。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import secrets
import subprocess
import sys
import time
import traceback
from pathlib import Path

from .indexjob import PKG_PARENT, JobError, _detached_kwargs, _exit_code, _neutral_cwd, _now, _settled, _write

STATE_NAME = "context-setup.json"
LOG_NAME = "context-setup.log"            # 0.7 までの拡張の /context-setup と同じ名前
START_WAIT_SECONDS = 20.0
MESSAGE_MAX_CHARS = 300
REQUEST_MAX_AGE_SECONDS = 600             # これより古い頼みは、読まずに捨てる
FLAGS = ("--gpu", "--cpu")
KINDS = ("runtime", "local_venv", "custom")
BOOT = ("import sys; sys.path.insert(0, sys.argv[1]); "
        "from context_foundation.setupjob import main; raise SystemExit(main(sys.argv[2:]))")

_launcher = None


def launcher_path() -> Path | None:
    """入口のスクリプト(ctxf.py)。入口が環境変数 CF_LAUNCHER で渡す。無ければ、パッケージの隣(プラグインの置き場の形)。"""
    env = os.environ.get("CF_LAUNCHER")
    path = Path(env) if env else Path(PKG_PARENT).parent / "ctxf.py"
    return path if path.is_file() else None


def launcher():
    """入口のスクリプトを、モジュールとして読んだもの(1 回だけ読む)。見つからなければ None。"""
    global _launcher
    if _launcher is None:
        path = launcher_path()
        if path is None:
            return None
        spec = importlib.util.spec_from_file_location("context_foundation_launcher", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _launcher = mod
    return _launcher


def home() -> Path:
    return Path(launcher().data_home())


def state_path() -> Path:
    return home() / STATE_NAME


def log_path() -> Path:
    return home() / LOG_NAME


def ready() -> bool:
    """用意が済んでいて、仮想環境の python で動かせるか(入口の find_python と同じ見方)。"""
    m = launcher()
    return bool(m is not None and m.find_python()[0] is not None)


def info(kind: str = "runtime") -> dict | None:
    """用意の様子。入口が見つからなければ None。例外は出さない。

    {ready, reason: null | "not_set_up" | "unfinished" | "outdated" | "python_lost" | "packages_lost",
     kind: "runtime" | "local_venv" | "custom", managed: この画面から用意できるか, gpu, gpu_supported,
     home: "<利用者ごとの置き場>", python: "<用意をした Python の版>" | null, log: "<ログ>", job: read_job()}
    kind は、今のサーバーを動かしている python の出どころ(runtime は、利用者ごとの置き場の仮想環境)。"""
    try:
        m = launcher()
        if m is None:
            return None
        py, _, reason = m.find_python()
        stamp = m._read_stamp()
        version = stamp.get("python")
        return {
            "ready": py is not None,
            "reason": None if py is not None else m.ui_bare_reason(reason),
            "kind": kind if kind in KINDS else "custom",
            "managed": kind == "runtime",
            "gpu": bool(stamp.get("gpu")),
            "gpu_supported": os.name == "nt",
            "home": str(m.data_home()),
            "python": version if isinstance(version, str) and py is not None else None,
            "log": str(log_path()),
            "job": read_job(),
        }
    except Exception:
        return None


def _read_raw() -> dict | None:
    try:
        raw = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def read_progress(log: Path | None = None) -> dict:
    """用意のログから、今の段階を読む。{phase: "start" | "venv" | "packages" | "packaged" | "done"}。
    行の形は、ctxf.py の _setup が書くもの(拡張の lib.mjs の parseSetupProgress と同じ読み方)。"""
    phase = "start"
    try:
        text = (log or log_path()).read_bytes()[-65536:].decode("utf-8", errors="replace")
    except OSError:
        return {"phase": phase}
    for line in text.splitlines():
        if re.search(r"仮想環境を作(?:ります|り直します)", line):
            phase = "venv"
        elif "Python のパッケージを PyPI から入れます" in line:
            phase = "packages"
        elif re.match(r"\s*Python のパッケージ: ", line):
            phase = "packaged"
        elif line.startswith("用意ができました"):
            phase = "done"
    return {"phase": phase}


def read_job() -> dict | None:
    """画面から始めた用意の様子。まだ一度も始めていなければ None。例外は出さない。

    {id, state: "running" | "done" | "stopped", pid, started, finished?, seconds?, gpu?: bool | null,
     result?: "ok" | "failed" | "stopped", code?, message?, progress?: {phase}}
    running なのにプロセスがいなければ、stopped(結果も stopped)にして返す。"""
    try:
        raw = _read_raw()
        if raw is None or raw.get("state") not in ("running", "done"):
            return None
        raw, stopped = _settled(raw, _read_raw)
        out = {k: raw[k] for k in ("id", "state", "pid", "started", "finished", "seconds", "result", "code", "message",
                                   "gpu") if raw.get(k) is not None}
        if out["state"] == "running":
            if stopped:
                out["state"], out["result"] = "stopped", "stopped"
            else:
                out["progress"] = read_progress()
        return out
    except Exception:
        return None


def _log_tail(lines: int = 3, log: Path | None = None) -> str:
    try:
        text = (log or log_path()).read_bytes()[-4096:].decode("utf-8", errors="replace")
    except OSError:
        return ""
    keep = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return " / ".join(keep[-lines:])[:MESSAGE_MAX_CHARS]


def _in_runtime_venv() -> bool:
    """このプロセスが、用意が作る仮想環境の python で動いているか。"""
    try:
        venv = Path(launcher().runtime_dir()) / "venv"
        return Path(sys.prefix).resolve() == venv.resolve()
    except (OSError, AttributeError):
        return False


def _flags(gpu: bool | None) -> list[str]:
    return [] if gpu is None else ["--gpu" if gpu else "--cpu"]


def _child_argv(mode: str, job_id: str, flags: list[str]) -> list[str]:
    return [sys.executable, "-I", "-X", "utf8", "-c", BOOT, PKG_PARENT, mode, str(state_path()), job_id,
            str(launcher_path()), json.dumps(flags)]


def start(gpu: bool | None, *, wait_seconds: float = START_WAIT_SECONDS) -> dict:
    """用意を始める。gpu は、埋め込みの計算に GPU 用の onnxruntime を入れるか(None なら、前の選び方のまま)。
    走らせる側が「始めた」と書くまで待って、その様子(read_job の形)を返す。始まらなければ JobError。"""
    if launcher() is None:
        raise JobError("入口のスクリプト(ctxf.py)が見つかりません")
    if _in_runtime_venv():
        raise JobError("用意が作る仮想環境の python からは、用意を始められません")
    try:
        home().mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise JobError(f"利用者ごとの置き場を作れませんでした: {type(e).__name__}") from None
    job_id = secrets.token_hex(8)
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.PIPE,
                "cwd": _neutral_cwd(), "timeout": 60}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        done = subprocess.run(_child_argv("launch", job_id, _flags(gpu)), **kw)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise JobError(f"用意を起こせませんでした: {type(e).__name__}") from None
    if done.returncode != 0:
        detail = (done.stderr or b"").decode("utf-8", errors="replace").strip().splitlines()
        raise JobError("用意を起こせませんでした" + (f": {detail[-1][:200]}" if detail else ""))
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        raw = _read_raw()
        if raw and raw.get("id") == job_id:
            return read_job() or {"id": job_id, "state": "running"}
        time.sleep(0.1)
    tail = _log_tail()
    raise JobError("用意が始まりませんでした" + (f": {tail}" if tail else ""))


def write_failed(gpu: bool | None, message: str) -> None:
    """始められなかった用意を、失敗として残す(起こし直した後の画面が、わけを出せるように)。"""
    try:
        home().mkdir(parents=True, exist_ok=True)
        _write(state_path(), {"id": secrets.token_hex(8), "state": "done", "result": "failed", "code": 1,
                              "started": _now(), "finished": _now(), "seconds": 0, "gpu": gpu,
                              "message": message[:MESSAGE_MAX_CHARS]})
    except OSError:
        pass


# ---- 頼みのファイル(用意が済んでいる画面から、用意をやり直すとき)

def request_path() -> Path:
    return Path(launcher().ui_setup_request_path())


def session() -> str:
    """この画面の見張り役(入口の ui)の印。入口が渡した合言葉のハッシュ(合言葉そのものは、ファイルに書かない)。
    頼みは、頼んだ画面の見張り役だけが拾う(止められて残った頼みを、後から開いた別の画面が拾って用意を始めない)。"""
    token = os.environ.get("CF_UI_TOKEN") or ""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16] if token else ""


def write_request(gpu: bool | None) -> None:
    path = request_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    _write(path, {"gpu": gpu, "at": time.time(), "session": session()})


def take_request() -> dict | None:
    """この画面の見張り役への頼みを、読んで消す。{"gpu": bool | None}。無い・読めない・ほかの画面の頼みなら None
    (読めないものと、古いものは消す。ほかの画面の新しい頼みは、残す)。"""
    try:
        path = request_path()
    except AttributeError:
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return None
    except ValueError:
        raw = None
    fresh = (isinstance(raw, dict) and isinstance(raw.get("at"), (int, float))
             and abs(time.time() - raw["at"]) <= REQUEST_MAX_AGE_SECONDS)
    mine = fresh and bool(session()) and raw.get("session") == session()
    if mine or not fresh:
        try:
            path.unlink()
        except OSError:
            pass
    if not mine:
        return None
    gpu = raw.get("gpu")
    return {"gpu": gpu if isinstance(gpu, bool) else None}


# ---- 子の側(取り次ぎと、走らせる側)

def _launch(state: Path, job_id: str, entry: str, flags_json: str) -> int:
    """取り次ぎ: 走らせる側を切り離して起こし、すぐ終わる。出力は context-setup.log(書き直す)。"""
    argv = [sys.executable, "-I", "-X", "utf8", "-c", BOOT, PKG_PARENT, "run", str(state), job_id, entry, flags_json]
    last: Exception | None = None
    with open(state.parent / LOG_NAME, "wb") as log:
        for extra in _detached_kwargs():
            try:
                subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, close_fds=True,
                                 cwd=_neutral_cwd(), **extra)
                return 0
            except OSError as e:
                last = e
    sys.stderr.write(f"{type(last).__name__}: {last}\n")
    return 1


def _run(state: Path, job_id: str, entry: str, flags_json: str) -> int:
    """走らせる側: 始めたと書き、`ctxf.py setup` を流し、結果を書く。モデルの有無は確かめない(--no-model。
    画面は、起こし直した後に、設定の表示で自分で見る)。"""
    from .sysinfo import process_start_id
    flags = [f for f in json.loads(flags_json) if f in FLAGS][:1]
    gpu = None if not flags else flags[0] == "--gpu"
    started, t0 = _now(), time.monotonic()
    base = {"id": job_id, "pid": os.getpid(), "start_id": process_start_id(os.getpid()), "started": started,
            "gpu": gpu}
    _write(state, {**base, "state": "running"})
    code = 1
    try:
        kw: dict = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        with open(state.parent / LOG_NAME, "ab") as log:
            code = _exit_code(subprocess.call([sys.executable, "-I", entry, "setup", "--no-model", *flags],
                                              stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                              cwd=_neutral_cwd(), **kw))
    except BaseException:                          # 思わぬ誤りも、ログに残して「失敗」と書く(黙って消えない)
        traceback.print_exc()
        code = code or 1
    finally:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except (OSError, ValueError):
            pass
        final = {**base, "state": "done", "result": "ok" if code == 0 else "failed", "code": code,
                 "finished": _now(), "seconds": round(time.monotonic() - t0, 1)}
        if code:
            final["message"] = _log_tail(lines=2, log=state.parent / LOG_NAME)
        try:
            _write(state, final)
        except OSError:
            pass
    return code


def main(argv: list[str]) -> int:
    if len(argv) != 5 or argv[0] not in ("launch", "run"):
        sys.stderr.write("usage: setupjob (launch|run) <state> <id> <ctxf.py> <flags json>\n")
        return 2
    mode, state, job_id, entry, flags_json = argv
    if mode == "launch":
        return _launch(Path(state), job_id, entry, flags_json)
    return _run(Path(state), job_id, entry, flags_json)
