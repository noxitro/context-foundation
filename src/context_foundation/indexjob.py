"""検索の画面から始める索引づくり(0.7.4 から)。切り離したプロセスで `ctxf index` を流し、様子をファイルに書く。

画面のボタン(webui.py の POST /api/index)は、ここで索引づくりを始める。索引づくりは長い(大きなコードで数十分)
ので、検索の画面のサーバーとは別のプロセスで動かし、サーバーや Copilot が終わっても止まらないようにする。

  サーバー ─ start() ─→ 取り次ぎ(launch。すぐ終わる) ─→ 走らせる側(run。切り離して動く)

- 取り次ぎを挟むのは、走らせる側の親をすぐ終わらせるため。拡張は、終わるときにサーバーをプロセスの木ごと止める
  (Windows の taskkill /T は、親の pid をたどる)。親が先に終わっていれば、たどられない
- 走らせる側は、始めに .cf/context-index.json に {state: "running", pid, ...} を書き、決まった CLI の
  コマンド(index。フォルダを替えるときは、その前に sources --set)を順に流し、終わったら結果を書く
- 出力(進み具合の行)は .cf/context-index.log に書く(0.7 までの拡張の /context-index と同じ名前。毎回書き直す)

このファイルの先頭の import は、標準ライブラリだけ(CLI は、走らせる側が動くときに読む)。
"""
from __future__ import annotations

import json
import os
import secrets
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path

STATE_NAME = "context-index.json"
LOG_NAME = "context-index.log"            # autoindex.BUILD_LOG_NAME と同じ
ACTIONS = ("create", "update", "rebuild", "folders")
START_WAIT_SECONDS = 20.0                 # 走らせる側が「始めた」と書くのを待つ時間(python の起動と import)
MESSAGE_MAX_CHARS = 300
# パッケージの親のフォルダ(プラグインの置き場では src。仮想環境には入れていないので、子に場所を渡す)
PKG_PARENT = str(Path(__file__).resolve().parent.parent)
BOOT = ("import sys; sys.path.insert(0, sys.argv[1]); "
        "from context_foundation.indexjob import main; raise SystemExit(main(sys.argv[2:]))")


class JobError(Exception):
    """索引づくりを始められなかった(わけの文)。"""


def state_path(cf_dir: Path) -> Path:
    return Path(cf_dir) / STATE_NAME


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


WRITE_RETRY_SECONDS = 5.0       # 様子のファイルを置き換えられないとき(読む側が開いている)、試し直す時間


def _write(path: Path, state: dict) -> None:
    """様子を書く(別の名前に書いてから置き換える)。Windows では、読む側(画面のサーバー)がちょうど開いている間は
    置き換えられない(PermissionError)。少しの間 試し直す: ここであきらめると、「終わった」が書かれないまま
    プロセスが消え、成功した仕事が「止まった」と読まれる(0.7.4 と 0.7.5 で、まれに起きていた)。"""
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    deadline = time.monotonic() + WRITE_RETRY_SECONDS
    while True:
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def _read_raw(cf_dir: Path) -> dict | None:
    try:
        raw = json.loads(state_path(cf_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _alive(raw: dict) -> bool:
    """状態に書かれた pid のプロセスが、書いたときと同じものとして動いているか。分からなければ、動いているとみなす。"""
    from .sysinfo import pid_alive, process_start_id
    pid = raw.get("pid")
    if not isinstance(pid, int) or pid_alive(pid) is False:
        return False
    want = raw.get("start_id")
    if isinstance(want, str) and want:
        now = process_start_id(pid)
        if now is not None and now != want:        # pid が、別のプロセスに使い回された
            return False
    return True


def _settled(raw: dict, read) -> tuple[dict, bool]:
    """(状態, 止まったか)。running なのにプロセスがいないとき、もう一度読む: 走らせる側は「終わった」と書いてから
    消えるので、その間際に読むと、消えたほうだけを見て「止まった」と見誤る(0.7.4 と 0.7.5 は、成功した用意や
    索引づくりを、まれに「止まった」と返した)。読み直して、同じ id が終わっていれば、その結果を使う。"""
    if raw.get("state") != "running" or _alive(raw):
        return raw, False
    again = read()
    if again and again.get("id") == raw.get("id") and again.get("state") == "done":
        return again, False
    return raw, True


def read_job(cf_dir: Path) -> dict | None:
    """画面から始めた索引づくりの様子。まだ一度も始めていなければ None。例外は出さない。

    {id, state: "running" | "done" | "stopped", action, pid, started, finished?, seconds?,
     result?: "ok" | "failed" | "stopped", code?, message?, progress?}
    running なのにプロセスがいなければ、stopped(結果も stopped)にして返す。"""
    try:
        raw = _read_raw(Path(cf_dir))
        if raw is None or raw.get("state") not in ("running", "done"):
            return None
        raw, stopped = _settled(raw, lambda: _read_raw(Path(cf_dir)))
        out = {k: raw[k] for k in ("id", "state", "action", "pid", "started", "finished", "seconds", "result", "code",
                                   "message") if raw.get(k) is not None}
        if out["state"] == "running":
            if stopped:
                out["state"], out["result"] = "stopped", "stopped"
            else:
                from .autoindex import _epoch, read_progress
                progress = read_progress(Path(cf_dir) / LOG_NAME, _epoch(out.get("started")))
                if progress:
                    out["progress"] = progress
        return out
    except Exception:
        return None


def _detached_kwargs() -> list[dict]:
    """切り離して起こすときの Popen の引数。Windows は、まずジョブから外す印を付けて試し、断られたら付けずに試す。"""
    if os.name != "nt":
        return [{"start_new_session": True}]
    base = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    return [{"creationflags": base | subprocess.CREATE_BREAKAWAY_FROM_JOB}, {"creationflags": base}]


def _neutral_cwd() -> str:
    """子の作業フォルダ(作業フォルダを、消せない・動かせないものにしない)。"""
    home = os.path.expanduser("~")
    return home if os.path.isdir(home) else os.path.dirname(os.path.abspath(sys.executable))


def _child_argv(mode: str, state: Path, job_id: str, action: str, commands_json: str) -> list[str]:
    return [sys.executable, "-I", "-X", "utf8", "-c", BOOT, PKG_PARENT, mode, str(state), job_id, action, commands_json]


def _log_tail(cf_dir: Path, lines: int = 3) -> str:
    try:
        text = (Path(cf_dir) / LOG_NAME).read_bytes()[-4096:].decode("utf-8", errors="replace")
    except OSError:
        return ""
    keep = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return " / ".join(keep[-lines:])[:MESSAGE_MAX_CHARS]


def start(cf_dir: Path, action: str, commands: list[list[str]], *, wait_seconds: float = START_WAIT_SECONDS) -> dict:
    """索引づくりを始める。commands は、順に流す CLI の引数の並び(決まったものだけを、呼ぶ側が組み立てる)。
    走らせる側が「始めた」と書くまで待って、その様子(read_job の形)を返す。始まらなければ JobError。"""
    if action not in ACTIONS:
        raise JobError(f"知らない操作です: {action}")
    cf_dir = Path(cf_dir)
    cf_dir.mkdir(parents=True, exist_ok=True)
    try:                                          # 索引のフォルダは git に入れない(cli.cmd_index と同じ)
        with (cf_dir / ".gitignore").open("x", encoding="utf-8") as ignore:
            ignore.write("*\n")
    except OSError:
        pass
    job_id = secrets.token_hex(8)
    argv = _child_argv("launch", state_path(cf_dir), job_id, action, json.dumps(commands, ensure_ascii=False))
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.PIPE,
                "cwd": _neutral_cwd(), "timeout": 60}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        done = subprocess.run(argv, **kw)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise JobError(f"索引づくりを起こせませんでした: {type(e).__name__}") from None
    if done.returncode != 0:
        detail = (done.stderr or b"").decode("utf-8", errors="replace").strip().splitlines()
        raise JobError("索引づくりを起こせませんでした" + (f": {detail[-1][:200]}" if detail else ""))
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        raw = _read_raw(cf_dir)
        if raw and raw.get("id") == job_id:
            return read_job(cf_dir) or {"id": job_id, "state": "running", "action": action}
        time.sleep(0.1)
    tail = _log_tail(cf_dir)
    raise JobError("索引づくりが始まりませんでした" + (f": {tail}" if tail else ""))


def stop(cf_dir: Path) -> bool:
    """画面から始めた索引づくりを止める(走っていれば True)。途中のファイル(<索引>.tmp-<pid>)は残り、次の
    索引づくりが片づける。前の索引は、そのまま使える。
    止めるのは、状態に書かれた pid のプロセスが、書いたときと同じものとして動いているときだけ。"""
    cf_dir = Path(cf_dir)
    raw = _read_raw(cf_dir)
    if not raw or raw.get("state") != "running" or not _alive(raw):
        return False
    try:
        os.kill(raw["pid"], signal.SIGTERM)        # Windows では TerminateProcess
    except OSError:
        return False
    out = {k: raw[k] for k in ("id", "action", "pid", "start_id", "started") if raw.get(k) is not None}
    try:
        _write(state_path(cf_dir), {**out, "state": "done", "result": "stopped", "finished": _now()})
    except OSError:
        pass
    return True


# ---- 子の側(取り次ぎと、走らせる側)

def _launch(state: Path, job_id: str, action: str, commands_json: str) -> int:
    """取り次ぎ: 走らせる側を切り離して起こし、すぐ終わる。出力は .cf/context-index.log(書き直す)。"""
    argv = _child_argv("run", state, job_id, action, commands_json)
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


def _exit_code(value) -> int:
    if value is None:
        return 0
    return value if isinstance(value, int) else 1


def _run(state: Path, job_id: str, action: str, commands_json: str) -> int:
    """走らせる側: 始めたと書き、CLI のコマンドを順に流し(0 でないものがあれば、そこで止める)、結果を書く。"""
    from .sysinfo import process_start_id
    started, t0 = _now(), time.monotonic()
    base = {"id": job_id, "action": action, "pid": os.getpid(), "start_id": process_start_id(os.getpid()),
            "started": started}
    _write(state, {**base, "state": "running"})
    code = 1
    try:
        from .cli import main as cli_main
        commands = json.loads(commands_json)
        code = 0
        for cmd in commands:
            try:
                code = _exit_code(cli_main([str(a) for a in cmd]))
            except SystemExit as e:
                code = _exit_code(e.code)
            sys.stdout.flush()
            sys.stderr.flush()
            if code:
                break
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
            final["message"] = _log_tail(state.parent, lines=2)
        try:
            _write(state, final)
        except OSError:
            pass
    return code


def main(argv: list[str]) -> int:
    if len(argv) != 5 or argv[0] not in ("launch", "run"):
        sys.stderr.write("usage: indexjob (launch|run) <state> <id> <action> <commands json>\n")
        return 2
    mode, state, job_id, action, commands_json = argv
    if mode == "launch":
        return _launch(Path(state), job_id, action, commands_json)
    return _run(Path(state), job_id, action, commands_json)
