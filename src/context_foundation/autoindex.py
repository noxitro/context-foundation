"""セッションの始まりの差分更新(0.4.6 から)。

Copilot のセッションが始まると、hook(入口 ctxf.py の session-hint)が、索引のある作業フォルダでだけ、
`ctxf auto-index` を切り離したプロセスで始める(hook はすぐに返る)。ここでは:

  1. 安い確かめ: 名前の決まり(include・exclude)を通ったファイルを、大きさと更新日時だけで歩き(中身は読まない)、
     索引の files 表と skipped_files 表に比べる。設定・道具の版・分割の作り方も比べる。何も変わっていなければ、
     索引を書き直さずに終わる
  2. 変わっていれば、`ctxf index` と同じ差分更新(中身の同じファイルの passage と埋め込みを、前の索引から写す)。
     途中のファイルに書いて最後に置き換えるので、検索中に流しても安全。止まったときは、前の索引をそのまま残す
  3. 結果を .cf/auto-index.json に残す(status に出す)。経過は .cf/auto-index.log(hook が毎回書き直す)。
     書き直すと決まったら、終わる前に phase = "updating" と理由も書く。Copilot CLI の拡張は、この 2 つの
     ファイルを見て、更新の始まり・進み具合・終わりを画面に出す(0.5.2 から)

同時に 1 つだけ: .cf/auto-index.lock(O_EXCL で作り、中に pid と取得できる場合はプロセス開始識別子を書く。
hook が作って、このプロセスに渡す)。
手動の索引づくり(<索引>.tmp-<pid> のプロセスが生きている)の間は始めない。何が起きても例外を外に出さない
(セッションを止めない)。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

from . import __version__
from .config import Config

LOCK_NAME = "auto-index.lock"
LOG_NAME = "auto-index.log"
STATE_NAME = "auto-index.json"
# hook がロックを取って、このプロセスを始めたときに立てる環境変数(ロックを取り直さず、終わりに消す)
LOCKED_ENV = "CF_AUTO_INDEX_LOCKED"
# ロックの決まり(入口 ctxf.py の _auto_index_lock_held と同じ)。中身(pid)をまだ書いていないロックは、この秒数
# までは使われているとみなす。pid が生きているか、生死が分からないときは、古さだけでは消さない
EMPTY_LOCK_GRACE_SECONDS = 60
MESSAGE_MAX_CHARS = 200


def _say(s: str) -> None:
    """経過を書く(hook から始めたときは、標準エラーが .cf/auto-index.log)。"""
    try:
        sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {s}\n")
        sys.stderr.flush()
    except (OSError, ValueError):
        pass


def _short(s: str) -> str:
    s = (s.strip().splitlines() or [""])[0]
    return s if len(s) <= MESSAGE_MAX_CHARS else s[:MESSAGE_MAX_CHARS - 1] + "…"


# ---- ロック ----

def _lock_owner(text: str) -> tuple[int | None, str | None]:
    pid_text, separator, identity = text.strip().partition("|")
    if not pid_text.isascii() or not pid_text.isdigit() or len(pid_text) > 10:
        return None, None
    identity = identity if separator and identity.isascii() and identity and not any(c.isspace() for c in identity) \
        else None
    return int(pid_text), identity


def _lock_pid(text: str) -> int | None:
    return _lock_owner(text)[0]


def lock_is_stale(path: Path) -> bool:
    """ロックが古い(作ったプロセスがもう無い)か。読めなければ古いとはみなさない(消さない)。"""
    from .sysinfo import pid_alive, process_start_id

    try:
        age = time.time() - path.stat().st_mtime
        text = path.read_text(encoding="ascii", errors="replace")
    except OSError:
        return False
    pid, identity = _lock_owner(text)
    if pid is None:
        return age > EMPTY_LOCK_GRACE_SECONDS
    alive = pid_alive(pid)
    if identity:
        current = process_start_id(pid)
        if current is not None and current != identity:
            return True
    return alive is False


def _take_lock(path: Path) -> bool:
    """ロックを O_EXCL で作り、この pid と取得できるプロセス開始識別子を書く。古いロックは、消す役の印
    (<ロック>.break。これも O_EXCL)を取った
    ときだけ、もう一度確かめてから消して作り直す(入口 ctxf.py の _take_auto_index_lock と同じ)。"""
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        fd = os.open(path, flags, 0o644)
    except FileExistsError:
        fd = None
    except OSError:
        return False
    if fd is None:
        if not lock_is_stale(path):
            return False
        breaker = path.with_name(path.name + ".break")
        try:
            os.close(os.open(breaker, flags, 0o644))
        except FileExistsError:
            try:
                if time.time() - breaker.stat().st_mtime > EMPTY_LOCK_GRACE_SECONDS:
                    breaker.unlink()
            except OSError:
                pass
            return False
        except OSError:
            return False
        try:
            if path.exists() and not lock_is_stale(path):
                return False
            path.unlink(missing_ok=True)
            fd = os.open(path, flags, 0o644)
        except OSError:
            return False
        finally:
            try:
                breaker.unlink()
            except OSError:
                pass
    try:
        from .sysinfo import process_start_id

        pid = os.getpid()
        identity = process_start_id(pid)
        text = f"{pid}|{identity}" if identity else str(pid)
        os.write(fd, text.encode("ascii"))
    finally:
        os.close(fd)
    return True


def release_hook_lock(cf_dir: Path) -> None:
    """hook がロックを取って始めたのに、設定を読めずに run まで来なかったとき、ロックを返す。"""
    if os.environ.get(LOCKED_ENV) == "1":
        _release_lock(cf_dir / LOCK_NAME, True)


def _owns_lock(path: Path, from_hook: bool) -> bool:
    from .sysinfo import process_start_id

    try:
        text = path.read_text(encoding="ascii", errors="replace")
        age = time.time() - path.stat().st_mtime
    except OSError:
        return False
    pid, identity = _lock_owner(text)
    mine = {os.getpid()}
    if from_hook and hasattr(os, "getppid"):
        mine.add(os.getppid())
    if pid in mine:
        if identity is None:
            return True
        current = process_start_id(pid)
        return current is not None and current == identity
    return from_hook and pid is None and not text.strip() and age <= EMPTY_LOCK_GRACE_SECONDS


def _release_lock(path: Path, from_hook: bool) -> None:
    """自分のロック(中の pid がこのプロセスか、hook が始めた親(Windows の仮想環境の python.exe は、本体を子として
    始める))だけを消す。"""
    from .sysinfo import process_start_id

    try:
        text = path.read_text(encoding="ascii", errors="replace")
    except OSError:
        return
    pid, identity = _lock_owner(text)
    mine = {os.getpid()}
    if hasattr(os, "getppid"):
        mine.add(os.getppid())
    owns = pid in mine and (identity is None or process_start_id(pid) == identity)
    if owns or (pid is None and not text.strip() and from_hook):
        try:
            path.unlink()
        except OSError:
            pass


def running_index_build(dest: Path) -> int | None:
    """手動の索引づくり(<索引>.tmp-<pid> のプロセスが生きている)があれば、その pid。
    止められた索引づくりの残したファイルの pid が、別のプロセスに使い回されているときは、数えない(0.8.0 までは、
    画面が、いつまでも「索引を書き直している」と出すことがあった)。"""
    from .sysinfo import file_writer_alive

    head = dest.name + ".tmp-"
    try:
        names = [p.name for p in dest.parent.iterdir() if p.name.startswith(head)]
    except OSError:
        return None
    for name in names:
        pid = _lock_pid(name[len(head):])
        if pid is None or pid == os.getpid():
            continue
        # 分からないときも、動いているとみなす(indexer._remove_dead_tmp と同じ)
        if file_writer_alive(dest.parent / name, pid) is not False:
            return pid
    return None


# ---- 安い確かめ ----

# 索引全体が今の設定に合わないわけ(code → 文)。files 表まで読めたものは、ファイルの数え上げも続けられる
_WHOLE_COUNTABLE = ("tool_version", "config", "chunking")
# 1 つのファイル(か source)の食い違い(kind → 文)。check_current は、最初の 1 つをこの文で返す
_CHANGE_TEXT = {
    "added": "増えたファイルがあります({where} など)",
    "changed": "変わったファイルがあります({where} など)",
    "readable": "読めなかったファイルが読めるようになりました({where} など)",
    "unlisted_dir": "一覧できないフォルダがあります({where})",
    "unwalkable": "source {where} を歩けません({detail})",
    "removed": "消えたファイルがあります({where} など)",
}


def _read_known(cfg: Config) -> tuple[str | None, str | None, dict[tuple[str, str], tuple]]:
    """索引の files 表と skipped_files 表を読む。(合わないわけの code, その文, {(source, path): (大きさ, 更新日時,
    除いたわけ)})。合っていれば code と文は None。道具の版・設定・分割の作り方が違うときも、表は読む(数え上げに使う)。"""
    from .indexer import _pending_path, chunking_signature, config_digest
    from .store import IndexError_, open_readonly, read_meta

    dest = cfg.index_path
    if not dest.is_file():
        return "missing", "索引がありません", {}
    if _pending_path(dest).is_file():
        return "pending", "置き換えられなかった索引(.new)があります", {}
    known: dict[tuple[str, str], tuple] = {}
    code = reason = None
    try:
        with closing(open_readonly(dest)) as db:
            meta = read_meta(db)
            if meta.get("tool_version") != __version__:
                code, reason = "tool_version", f"道具の版が変わりました({meta.get('tool_version')} → {__version__})"
            elif meta.get("config_digest") != config_digest(cfg):
                code, reason = "config", "設定(config.toml)が変わりました"
            elif meta.get("chunking") != json.loads(json.dumps(chunking_signature(cfg))):
                code, reason = "chunking", "分割の作り方が変わりました"
            for sid, path, size, mtime_ns in db.execute("SELECT source_id, path, size, mtime_ns FROM files"):
                known[(sid, path)] = (size, mtime_ns, "")
            for sid, path, size, mtime_ns, why in db.execute(
                    "SELECT source_id, path, size, mtime_ns, reason FROM skipped_files"):
                known[(sid, path)] = (size, mtime_ns, why)
    except (IndexError_, sqlite3.Error, ValueError) as e:
        return "unreadable", f"索引を読めません({_short(str(e))})", {}
    return code, reason, known


def _walk_changes(cfg: Config, known: dict[tuple[str, str], tuple], checked: list[int]):
    """名前の決まりを通ったファイルを歩き(中身は読まない)、索引との食い違いを 1 つずつ (kind, where, detail) で返す。
    kind は _CHANGE_TEXT の鍵。known は、歩いたファイルの分を取り除く(書き換える)。checked[0] に歩いた数を足す。
    歩けなかった source の、索引にだけあるファイルは、消えたとは数えない(分からない)。"""
    from .ingest import IngestStats, iter_candidates

    unwalked: set[str] = set()
    for src in cfg.sources:
        try:
            scan_stats = IngestStats()
            for c in iter_candidates(src, scan_stats, cfg.sources, count_excluded=False):
                checked[0] += 1
                got = known.pop((c.source_id, c.path), None)
                where = f"{c.source_id}:{c.path}"
                if got is None:
                    yield "added", where, ""
                    continue
                if c.size is None and got[0] is None and got[2] == "unreadable":
                    continue                # 前も今も stat できない
                if c.size is None or got[0] is None or (c.size, c.mtime_ns) != got[:2]:
                    yield "changed", where, ""
                    continue
                if got[2] == "unreadable":
                    try:
                        with open(c.os_path, "rb"):
                            pass
                    except OSError:
                        continue
                    yield "readable", where, ""
            if scan_stats.skipped_dirs.get("unreadable_dir"):
                yield "unlisted_dir", f"{src.id}:{scan_stats.dir_examples['unreadable_dir'][0]}", ""
        except OSError as e:          # ルートが無い(FileNotFoundError)など
            unwalked.add(src.id)
            yield "unwalkable", src.id, _short(str(e))
    for sid, path in list(known):
        if sid not in unwalked:
            yield "removed", f"{sid}:{path}", ""


def check_current(cfg: Config) -> tuple[str | None, int]:
    """索引が、今のファイルと設定に合っているか。合っていれば (None, 確かめたファイルの数)、合っていなければ
    (理由, 確かめたファイルの数)。中身は読まない(大きさと更新日時だけ)。最初の食い違いで止める。

    名前の決まりを通ったファイルの集まりが、索引の files 表と skipped_files 表(大きさや中身で除いたファイル)を
    合わせたものと、パス・大きさ・更新日時まで同じなら、合っている。中身を読まないと決まらない規則(生成物・
    バイナリ・空など)で除いたファイルも、大きさと更新日時を比べるので、変われば更新する(取りこぼさない側)。
    読めずに除いたファイルは、開けるようになっていれば更新する。迷うもの(表が無い古い索引・置き換えられずに
    残った索引・stat できないファイル)は、合っていないとみなす。"""
    _code, reason, known = _read_known(cfg)
    if reason is not None:
        return reason, 0
    checked = [0]
    for kind, where, detail in _walk_changes(cfg, known, checked):
        return _CHANGE_TEXT[kind].format(where=where, detail=detail), checked[0]
    return None, checked[0]


CHANGE_EXAMPLES = 5


def count_changes(cfg: Config) -> dict:
    """索引の後に、どれだけのファイルが変わったか(0.8.7 から。画面が、検索の前に出す)。check_current と同じ
    比べ方で、止めずに最後まで数える。中身は読まない。
    {"whole": 索引全体が合わないわけの code | None, "reason": その文 | None,
     "changed": 変わった数(読めるようになったものを含む), "added": 増えた数, "removed": 消えた数,
     "problems": 歩けなかった source と一覧できないフォルダの数, "checked": 歩いたファイルの数,
     "examples": [{"kind", "where"}](CHANGE_EXAMPLES 個まで)}。
    索引を読めないとき(whole が missing・pending・unreadable)は、数えない(数はどれも 0)。"""
    code, reason, known = _read_known(cfg)
    out = {"whole": code, "reason": reason, "changed": 0, "added": 0, "removed": 0, "problems": 0, "checked": 0,
           "examples": []}
    if code is not None and code not in _WHOLE_COUNTABLE:
        return out
    checked = [0]
    for kind, where, _detail in _walk_changes(cfg, known, checked):
        key = {"readable": "changed", "unlisted_dir": "problems", "unwalkable": "problems"}.get(kind, kind)
        out[key] += 1
        if len(out["examples"]) < CHANGE_EXAMPLES:
            out["examples"].append({"kind": kind, "where": where})
    out["checked"] = checked[0]
    return out


# ---- 状態 ----

def state_path(cfg: Config) -> Path:
    return cfg.cf_dir / STATE_NAME


def _write_state(cfg: Config, state: dict) -> None:
    p = state_path(cfg)
    tmp = p.with_name(p.name + f".tmp-{os.getpid()}")
    try:
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        for attempt in range(20):        # Windows では、status などが読んでいる間は置き換えに失敗する
            try:
                os.replace(tmp, p)
                return
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.05)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def read_state(cfg: Config) -> dict | None:
    """status に出す、自動の更新の様子。設定で切ってあれば enabled が偽。一度も走っていなければ None
    (切ってあるときを除く)。走っている途中で消えたものは state を stopped にし、わけが分かれば cause を付ける
    ("memory": メモリが足りなかった。indexjob.death_cause)。例外は出さない
    (status を止めない)。"""
    try:
        return _read_state(cfg)
    except Exception:
        return None


def _read_state(cfg: Config) -> dict | None:
    from .indexjob import _alive, _read, death_cause

    enabled = bool(cfg.index.auto_update)
    raw = _read(state_path(cfg))
    if raw and raw.get("state") == "running" and not _alive(raw):
        # 走らせる側は「終わった」と書いてから消える。その間際に読むと、消えたほうだけを見て「止まった」と
        # 見誤るので、もう一度読む(indexjob._settled と同じ)
        raw = _read(state_path(cfg)) or raw
    if raw is None:
        return None if enabled else {"enabled": False}
    out = {"enabled": enabled}
    for k in ("state", "result", "message", "started", "finished", "seconds", "pid"):
        if raw.get(k) is not None:
            out[k] = raw[k]
    # 確かめで済まず、索引を書き直している印と、そのわけ(走っている間だけ。画面が、進み具合の欄に出す)
    if raw.get("state") == "running":
        for k in ("phase", "reason"):
            if isinstance(raw.get(k), str):
                out[k] = raw[k]
    if out.get("state") == "running":
        if not _alive(raw):
            out["state"] = "stopped"
            cause = death_cause(cfg.cf_dir / LOG_NAME, _epoch(out.get("started")))
            if cause:
                out["cause"] = cause
        else:
            progress = read_progress(cfg.cf_dir / LOG_NAME, _epoch(out.get("started")))
            if progress:
                out["progress"] = progress
    return out


# ---- 手動の索引づくりの様子(検索の画面の進み具合の欄に出す。0.7.3 から) ----

BUILD_LOG_NAME = "context-index.log"     # 検索の画面から始めた索引づくりのログ(毎回書き直す)
BUILD_LOG_FRESH_SECONDS = 120            # ログが、これより前に書かれたままなら、今の索引づくりのものとはみなさない


def read_build(cfg: Config, auto: dict | None = None) -> dict | None:
    """作業フォルダの索引を書き直している、自動の更新ではない索引づくり(`ctxf index`・検索の画面のボタン)の様子。
    {pid, progress?}。走っていなければ None。auto は read_state の結果(その pid の書き直しは、自動の更新として
    出すので、ここでは数えない)。ターミナルから流した索引づくりは、ログがここに無いので、進み具合は付かない。
    例外は出さない。"""
    try:
        pid = running_index_build(cfg.index_path)
        if pid is None or (auto and auto.get("state") == "running" and auto.get("pid") == pid):
            return None
        out: dict = {"pid": pid}
        since = time.time() - BUILD_LOG_FRESH_SECONDS
        try:
            st = cfg.index_path.with_name(cfg.index_path.name + f".tmp-{pid}").stat()
            born = getattr(st, "st_birthtime", None) or (st.st_ctime if os.name == "nt" else None)
            if born:
                since = max(since, born)
        except OSError:
            pass
        progress = read_progress(cfg.cf_dir / BUILD_LOG_NAME, since)
        if progress:
            out["progress"] = progress
        return out
    except Exception:
        return None


# ---- 進み具合(status に出す。0.6.3 から) ----

# ログの終わりのこの大きさだけ読む(進み具合は 2 秒に 1 行なので、長い更新ではログが大きくなる)
PROGRESS_TAIL_BYTES = 8192
# indexer の進み具合の行(_ingest_progress と、埋め込みの行)。拡張(lib.mjs の parseProgress)も同じ行を読む
_INGEST_LINE = re.compile(r"取り込み中: ([\d,]+) ファイル / [\d,]+ passage(?:\((\d+)%、残り 約 (\d+) 秒\))?")
_EMBED_LINE = re.compile(r"埋め込み中: ([\d,]+) / ([\d,]+) passage(?:.*残り 約 (\d+) 秒)?")
_STAMP = re.compile(r"^\[\d\d:\d\d:\d\d\] ")


def _epoch(started) -> float | None:
    """状態の started(_now の形)を、秒に直す。読めなければ None。"""
    try:
        return time.mktime(time.strptime(str(started)[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, OverflowError):
        return None


def read_progress(log: Path, since: float | None) -> dict | None:
    """走っている自動の更新が、どこまで進んだか。ログ(.cf/auto-index.log)の終わりから、いちばん新しい進み具合の
    行を読む。{phase: ingest・ingested・embed・embedded, ...}。まだ進み具合が出ていない(確かめの途中など)・
    ログが今回のものでない(since より前に書かれたまま。手で `ctxf auto-index` を流すと、ログには書かない)・
    読めないときは None。例外は出さない。"""
    if since is None:
        return None
    try:
        if log.stat().st_mtime < since - 1:
            return None
        with open(log, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - PROGRESS_TAIL_BYTES))
            tail = f.read().decode("utf-8", errors="replace")
    except OSError:
        return None

    def num(text: str) -> int:
        return int(text.replace(",", ""))

    found = None
    for raw in tail.splitlines():
        line = _STAMP.sub("", raw.strip())
        m = _INGEST_LINE.search(line)
        if m:
            found = {"phase": "ingest", "files": num(m.group(1))}
            if m.group(2) is not None:
                found.update(percent=min(int(m.group(2)), 100), eta_seconds=int(m.group(3)))
            continue
        m = _EMBED_LINE.search(line)
        if m:
            done, total = num(m.group(1)), num(m.group(2))
            found = {"phase": "embed", "done": done, "total": total}
            if total > 0:
                found["percent"] = min(done * 100 // total, 100)
            if m.group(3) is not None:
                found["eta_seconds"] = int(m.group(3))
        elif line.startswith("取り込みと分割: "):
            found = {"phase": "ingested"}
        elif line.startswith("埋め込み: "):
            found = {"phase": "embedded"}
    return found


# ---- 走らせる ----

def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def run(cfg: Config) -> str:
    """自動の差分更新を 1 回流す。結果(skipped・updated・failed・busy・off)を返す。例外は外に出さない。"""
    from_hook = os.environ.get(LOCKED_ENV) == "1"
    lock = cfg.cf_dir / LOCK_NAME
    if not cfg.index.auto_update:
        _say("設定で切ってあります([index] auto_update = false)。何もしません")
        if from_hook:
            _release_lock(lock, from_hook)
        return "off"
    if not from_hook and not _take_lock(lock):
        _say(f"ほかの自動の更新が動いています({lock})。何もしません")
        return "busy"
    if os.name != "nt":
        try:
            os.nice(10)                  # セッションの邪魔をしない(Windows は hook が低い優先度で始める)
        except (AttributeError, OSError):
            pass
    from .sysinfo import process_start_id
    t0 = time.time()
    # start_id: 消えた後に、pid が別のプロセスに使い回されても、「走っている」と見誤らない(indexjob._alive)
    state = {"state": "running", "pid": os.getpid(), "start_id": process_start_id(os.getpid()), "started": _now()}
    result, message = "failed", ""
    try:
        _write_state(cfg, state)
        _say(f"自動の差分更新を始めます: {cfg.config_path}")
        pid = running_index_build(cfg.index_path)
        if pid is not None:
            result, message = "busy", f"手動の索引づくり(pid {pid})が動いていたので、始めませんでした"
        elif _is_snapshot(cfg.index_path):
            result, message = "skipped", "保存用索引は自動更新しません。更新するときは明示的に索引を作ってください"
        elif _is_snapshot(cfg.index_path.with_name(cfg.index_path.name + ".new")):
            result, message = "failed", "置き換え待ちの保存用索引(.new)があります。確認するまで自動更新しません"
        else:
            reason, checked = check_current(cfg)
            if reason is None:
                result = "skipped"
                message = f"変わったファイルはありません({checked:,} ファイルを確かめました)"
            else:
                _say(f"更新します: {reason}")
                # 確かめで済まず、索引を書き直すことの印(Copilot CLI の拡張が、これを見て「更新中」と出す)
                state.update({"phase": "updating", "reason": reason})
                _write_state(cfg, state)
                message = _update(cfg, reason)
                result = "updated"
    except BaseException as e:           # 何が起きても止めない(前の索引はそのまま残る)
        message = _short(str(e) or type(e).__name__) + "(前の索引は変更していません)"
    finally:
        seconds = round(time.time() - t0, 1)
        state.update({"state": "done", "finished": _now(), "seconds": seconds, "result": result,
                      "message": message})
        _say(f"{result}: {message}({seconds} 秒)")
        _write_state(cfg, state)
        _release_lock(lock, from_hook)
    return result


def _is_snapshot(path: Path) -> bool:
    from .indexer import BuildError
    from .store import IndexError_, open_readonly, read_meta

    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError as e:
        raise BuildError(f"索引を確認できません: {path}: {e}") from e
    try:
        with closing(open_readonly(path)) as db:
            return read_meta(db, check_version=False).get("snapshot") is True
    except (IndexError_, sqlite3.Error, OSError, ValueError) as e:
        raise BuildError("索引が保存用か確認できません。確認のうえ上書きするには "
                         f"`index --replace-snapshot` を明示してください: {path}: {e}") from e


def _update(cfg: Config, reason: str) -> str:
    """差分更新。前の索引に埋め込みが無ければ、keyword だけで作る(勝手に長い埋め込みを始めない)。
    前の索引に埋め込みがあってモデルが無ければ、索引を書く前に止まる(ModelUnavailable。前の索引は残る)。"""
    from .indexer import build_index, previous_had_embeddings

    use_embedding = None if previous_had_embeddings(cfg.index_path) else False
    # 進み具合(取り込み中・埋め込み中。2 秒に 1 行まで)もログに書く。拡張がそれを読んで、画面に出す
    res = build_index(cfg, use_embedding=use_embedding, require_embedding=False, progress=True, log=_say,
                      reuse=True, _lock_held=True, _fail_on_unreadable=True)
    st, tm = res["stats"], res["timings"]
    return (f"{reason}。{st['files']:,} ファイル(分け直し {tm.get('chunked_files', 0):,}・"
            f"埋め込み {tm.get('embedded_passages', 0):,} passage)で作り直しました")
