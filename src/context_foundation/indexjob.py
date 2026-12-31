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
import re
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


class JobBusy(JobError):
    """ほかの仕事(別の画面から始めたもの)が、もう走っている。"""


def state_path(cf_dir: Path) -> Path:
    return Path(cf_dir) / STATE_NAME


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


WRITE_RETRY_SECONDS = 5.0       # 様子のファイルを置き換えられないとき(読む側が開いている)、試し直す時間
READ_RETRY_SECONDS = 1.0        # 様子のファイルを開けないとき(書く側が置き換えている)、試し直す時間


def _replace(tmp: Path, path: Path) -> None:
    """tmp を path に置き換える。Windows では、読む側(画面のサーバー)がちょうど開いている間は置き換えられない
    (PermissionError)。少しの間 試し直す。"""
    deadline = time.monotonic() + WRITE_RETRY_SECONDS
    while True:
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def _write(path: Path, state: dict) -> None:
    """様子を書く(別の名前に書いてから置き換える)。置き換えは試し直す: あきらめると、「終わった」が書かれないまま
    プロセスが消え、成功した仕事が「止まった」と読まれる(0.7.4 と 0.7.5 で、まれに起きていた)。"""
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    _replace(tmp, path)


def _read(path: Path) -> dict | None:
    """様子を読む。ファイルが無い・中身の形が違うときは、すぐ None。Windows では、書く側がちょうど置き換えている間は
    開けない(PermissionError)ので、少しの間 試し直す。1 度であきらめると、走っている仕事や、いま終わった仕事が
    「無い」と読まれる(0.8.19 まで、まれに起きていた)。setupjob.py と autoindex.py も使う。"""
    deadline = time.monotonic() + READ_RETRY_SECONDS
    while True:
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else None
        except PermissionError:
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.01)
        except (OSError, ValueError):
            return None


def _read_raw(cf_dir: Path) -> dict | None:
    return _read(state_path(cf_dir))


def _alive(raw: dict) -> bool:
    """状態に書かれた pid のプロセスが、書いたときと同じものとして動いているか。

    状態に起動の識別子(start_id)があるのに、いまの pid から読めないときは、別のプロセスとみなす: 自分が起こした
    プロセスの識別子は読める。読めないのは、pid が、システムやほかの利用者のプロセスに使い回されたとき(0.8.0 まで
    は、動いているとみなし、電源断などで残った「走っている」が、いつまでも消えないことがあった)。
    識別子を書けない OS(macOS)では、pid が生きているかだけで決める。"""
    from .sysinfo import pid_alive, process_start_id
    pid = raw.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or pid_alive(pid) is False:
        return False
    want = raw.get("start_id")
    if isinstance(want, str) and want:
        return process_start_id(pid) == want       # 違えば、pid が別のプロセスに使い回された
    return True


def _other_running(raw: dict | None, job_id: str) -> bool:
    """様子のファイルにあるのが、ほかの仕事で、いまも走っているか(2 つの画面から、同時に始めたとき)。"""
    return bool(raw and raw.get("id") != job_id and raw.get("state") == "running" and _alive(raw))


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


# 部品が、メモリを割り当てられずにプロセスごと終わるときに書く行(OpenBLAS・Rust の部品・C++ の部品)と、Python の
# MemoryError(自動の更新では、頭にこちらの文が付く。cli.py の cmd_auto_index)。OpenBLAS と Rust の部品は、いくつもの
# スレッドが同時に書く(行がつながることも、数字の前後で切れて混ざることも、最後の行が途中で切れることもある)ので、行の
# 途中でも、頭だけでも見つける。ほかは行の頭だけを見る(ファイルの名前や、注意の行に入った MemoryError を拾わない)
_OUT_OF_MEMORY = re.compile(r"OpenBLAS error: Memory allocation|memory allocation of \d+ bytes failed"
                            r"|^(?:memory allocation of |terminate called after throwing an instance of 'std::bad_alloc'"
                            r"|(?:自動の差分更新を始められませんでした: )?[\w.]*MemoryError(?::|\s*$))", re.MULTILINE)
# 何も書かずに終わる部品もある。最後の行が、足りなくて待つときのこちらの知らせ(embed.py の _wait_for_memory。自動の
# 更新では、頭に時刻が付く)か、onnxruntime が割り当てに失敗した記録なら、足りないまま消えたとみなす
_SHORT_OF_MEMORY = re.compile(r"^(?:\[\d\d:\d\d:\d\d\] )?注意: メモリが足りないので"
                              r"|\[E:onnxruntime:.*(?:bad allocation|bad_alloc|Failed to allocate memory)")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
CAUSE_TAIL_BYTES = 4096
CLOCK_SLACK_SECONDS = 10         # 時計が戻っても、この長さまでなら、この回のログとみなす(WSL では、数秒おきに戻ることがある)


def _says_out_of_memory(text: str) -> bool:
    """ログの終わり(text)が、メモリが足りなくて消えたことを示しているか。onnxruntime は、Windows では UTF-16 で、色を
    付けて書く(読むと、1 字おきに NUL が入る)ので、外してから見る。"""
    text = _ANSI.sub("", text.replace("\0", ""))
    if _OUT_OF_MEMORY.search(text):
        return True
    last = next((ln for ln in reversed(text.splitlines()) if ln.strip()), "")
    return bool(_SHORT_OF_MEMORY.search(last))


def death_cause(log: Path, since: float | None) -> str | None:
    """終わり方を書かずにプロセスが消えたわけを、ログの終わりから読む。メモリが足りなかったなら "memory"、分からなければ
    None。since(仕事が始まった時刻の秒)より前に書かれたままのログは、前の回のものなので使わない。autoindex.py も使う。"""
    try:
        if since is None or os.stat(log).st_mtime < since - CLOCK_SLACK_SECONDS:
            return None
        with open(log, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - CAUSE_TAIL_BYTES))
            tail = f.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    return "memory" if _says_out_of_memory(tail) else None


def read_job(cf_dir: Path) -> dict | None:
    """画面から始めた索引づくりの様子。まだ一度も始めていなければ None。例外は出さない。

    {id, state: "running" | "done" | "stopped", action, pid, started, finished?, seconds?,
     result?: "ok" | "failed" | "stopped", code?, message?, cause?: "memory", progress?}
    running なのにプロセスがいなければ、state も result も stopped にして返す(途中で消えた。わけが分かれば cause を
    付ける)。利用者が止めたもの(stop)は、state が done で result が stopped。"""
    try:
        raw = _read_raw(Path(cf_dir))
        if raw is None or raw.get("state") not in ("running", "done"):
            return None
        raw, stopped = _settled(raw, lambda: _read_raw(Path(cf_dir)))
        out = {k: raw[k] for k in ("id", "state", "action", "pid", "started", "finished", "seconds", "result", "code",
                                   "message") if raw.get(k) is not None}
        if out["state"] == "running":
            from .autoindex import _epoch, read_progress
            if stopped:
                out["state"], out["result"] = "stopped", "stopped"
                cause = death_cause(Path(cf_dir) / LOG_NAME, _epoch(out.get("started")))
                if cause:
                    out["cause"] = cause
            else:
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


def _log_tail(log: Path, lines: int = 3) -> str:
    """ログの最後の、空でない行(失敗のわけとして添える)。setupjob.py も使う。"""
    try:
        text = Path(log).read_bytes()[-4096:].decode("utf-8", errors="replace")
    except OSError:
        return ""
    keep = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return " / ".join(keep[-lines:])[:MESSAGE_MAX_CHARS]


BUSY_TEXT = "ほかの画面から始めたものが、もう走っています"
CLAIM_SETTLE_SECONDS = 0.05     # 「始めた」と書いてから、ほかの仕事が同時に書いていないかを見るまでの間


def _before_start(read, job_id: str) -> str | None:
    """始める前の様子を見る。ほかの仕事が走っていれば JobBusy(子を起こさない)。そうでなければ、そこに書かれて
    いた仕事の id(_await_start に渡す。無ければ None)。setupjob.py も使う。"""
    raw = read()
    if _other_running(raw, job_id):
        raise JobBusy(BUSY_TEXT)
    return (raw or {}).get("id")


def _await_start(read, job_id: str, wait_seconds: float, seen: str | None = None) -> bool:
    """走らせる側が「始めた」と書くまで待つ(read は、様子のファイルを読む関数)。書かれたら True、待ちきれなければ
    False。ほかの仕事が走っていて、こちらが身を引いたとき(_launch・_run)は JobBusy。seen は、始める前に様子に
    書かれていた仕事の id(_before_start)。それとも自分とも違う id が書かれていれば、こちらが身を引いた相手で、
    もう終わっていても JobBusy にする(待ち切ってから、相手のログの終わりを「失敗のわけ」として出さない)。
    setupjob.py も使う。"""
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        raw = read()
        if raw and raw.get("id") == job_id:
            return True
        if _other_running(raw, job_id) or (raw and raw.get("id") not in (None, job_id, seen)):
            raise JobBusy(BUSY_TEXT)
        time.sleep(0.1)
    return False


def _claim(state: Path, read, job_id: str, running: dict) -> bool:
    """走らせる側が、「始めた」と書いて、自分の番かを確かめる(自分の番なら True)。
    2 つの仕事が、ほとんど同時に始まると、どちらも「ほかの仕事は走っていない」と見てから書く。後から書いた
    ほうの様子が残るので、少し待って読み直し、残っているのが自分でなければ身を引く(残ったほうだけが、仕事を
    する。そうしないと、先に書いたほうが索引のロックを取り、様子に残ったほうが、ロックで「失敗」と書く)。
    setupjob.py も使う。"""
    if _other_running(read(), job_id):
        return False
    _write(state, running)
    time.sleep(CLAIM_SETTLE_SECONDS)
    return not _other_running(read(), job_id)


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
    read = lambda: _read_raw(cf_dir)                       # noqa: E731
    seen = _before_start(read, job_id)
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
    if _await_start(read, job_id, wait_seconds, seen):
        return read_job(cf_dir) or {"id": job_id, "state": "running", "action": action}
    tail = _log_tail(cf_dir / LOG_NAME)
    raise JobError("索引づくりが始まりませんでした" + (f": {tail}" if tail else ""))


STOP_WAIT_SECONDS = 3.0         # 止めたプロセスが消えるのを待つ時間(途中のファイルを消すため)


def _remove_tmp(index_path: Path, pid: int) -> None:
    """止めた索引づくりの途中のファイル(<索引>.tmp-<pid>)を消す。残すと、その pid が別のプロセスに使い回された
    ときに、「索引づくりが走っている」と見誤る(autoindex.running_index_build は、名前の pid しか見られない)。
    プロセスが消えるのを少し待ってから消す。Windows では、プロセスが消えた直後は、OS がまだファイルを閉じて
    いないので、消せるまで試し直す(0.8.1 の初めの形は、1 度だけ試して、いつも消し損ねていた)。それでも
    消せなければ残す(次の索引づくりが片づける)。計算済みの埋め込み(<索引>.partial)は残す(次の索引づくりが、
    続きから始める)。"""
    from .sysinfo import pid_alive
    deadline = time.monotonic() + STOP_WAIT_SECONDS
    while pid_alive(pid) is not False and time.monotonic() < deadline:
        time.sleep(0.05)
    base = index_path.with_name(index_path.name + f".tmp-{pid}")
    left = [base, *(base.with_name(base.name + tail) for tail in ("-wal", "-shm", "-journal"))]
    while True:
        left = [q for q in left if not _unlinked(q)]
        if not left or time.monotonic() >= deadline:
            return
        time.sleep(0.05)


def _unlinked(path: Path) -> bool:
    """消せたか(もともと無いときも True)。"""
    try:
        path.unlink()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def stop(cf_dir: Path, index_path: Path | None = None) -> bool:
    """画面から始めた索引づくりを止める(走っていれば True)。途中のファイル(<索引>.tmp-<pid>)は消す(index_path は
    索引の場所。渡さなければ .cf/index.db)。前の索引は、そのまま使える。
    止めるのは、状態に書かれた pid のプロセスが、書いたときと同じものとして動いているときだけ。起動の識別子を
    書ける OS なのに、状態に識別子が無いときは、止めない(この道具が書いた状態ではない。pid だけを信じて、
    関係のないプロセスを止めない)。"""
    from .sysinfo import process_start_id
    cf_dir = Path(cf_dir)
    raw = _read_raw(cf_dir)
    if not raw or raw.get("state") != "running" or not _alive(raw):
        return False
    if not raw.get("start_id") and process_start_id(os.getpid()) is not None:
        return False
    pid = raw["pid"]
    try:
        os.kill(pid, signal.SIGTERM)               # Windows では TerminateProcess
    except OSError:
        return False
    out = {k: raw[k] for k in ("id", "action", "pid", "start_id", "started") if raw.get(k) is not None}
    try:
        _write(state_path(cf_dir), {**out, "state": "done", "result": "stopped", "finished": _now()})
    except OSError:
        pass
    _remove_tmp(Path(index_path) if index_path else cf_dir / "index.db", pid)
    return True


# ---- 子の側(取り次ぎと、走らせる側)

def _spawn_detached(argv: list[str], log_path: Path) -> int:
    """argv を切り離して起こす。出力は log_path(書き直す)。起こせたら 0。setupjob.py も使う。"""
    last: Exception | None = None
    with open(log_path, "wb") as log:
        for extra in _detached_kwargs():
            try:
                subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, close_fds=True,
                                 cwd=_neutral_cwd(), **extra)
                return 0
            except OSError as e:
                last = e
    sys.stderr.write(f"{type(last).__name__}: {last}\n")
    return 1


def _launch(state: Path, job_id: str, action: str, commands_json: str) -> int:
    """取り次ぎ: 走らせる側を切り離して起こし、すぐ終わる。出力は .cf/context-index.log(書き直す)。
    ほかの仕事が走っていれば、起こさない(その仕事のログを書き直さない)。"""
    if _other_running(_read_raw(state.parent), job_id):
        return 0
    return _spawn_detached(_child_argv("run", state, job_id, action, commands_json), state.parent / LOG_NAME)


def _write_final(state: Path, read, job_id: str, final: dict) -> None:
    """結果を書く。ほかの仕事が走っていれば、書かない(その仕事の様子を、こちらの結果で上書きしない)。"""
    if _other_running(read(), job_id):
        return
    try:
        _write(state, final)
    except OSError:
        pass


def _exit_code(value) -> int:
    if value is None:
        return 0
    return value if isinstance(value, int) else 1


def _run(state: Path, job_id: str, action: str, commands_json: str) -> int:
    """走らせる側: 始めたと書き、CLI のコマンドを順に流し(0 でないものがあれば、そこで止める)、結果を書く。
    ほかの仕事(別の画面から始めた索引づくり)が走っていれば、何も書かずに身を引く(2 つの画面で同時に押すと、
    0.8.0 までは、後から来たほうがロックで失敗し、その「失敗」で、動いている仕事の様子を上書きしていた)。"""
    from .sysinfo import process_start_id
    read = lambda: _read_raw(state.parent)                 # noqa: E731
    started, t0 = _now(), time.monotonic()
    base = {"id": job_id, "action": action, "pid": os.getpid(), "start_id": process_start_id(os.getpid()),
            "started": started}
    if not _claim(state, read, job_id, {**base, "state": "running"}):
        return 3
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
            final["message"] = _log_tail(state.parent / LOG_NAME, lines=2)
        _write_final(state, read, job_id, final)
    return code


def main(argv: list[str]) -> int:
    if len(argv) != 5 or argv[0] not in ("launch", "run"):
        sys.stderr.write("usage: indexjob (launch|run) <state> <id> <action> <commands json>\n")
        return 2
    mode, state, job_id, action, commands_json = argv
    if mode == "launch":
        return _launch(Path(state), job_id, action, commands_json)
    return _run(Path(state), job_id, action, commands_json)
