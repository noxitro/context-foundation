"""人が使う検索の画面(`ctxf ui`)。手元だけで動く HTTP サーバーで、画面(ui フォルダの静的なファイル)と、
索引を引く JSON の API を出す。モデルは呼ばない。索引には書かない。

起動: ctxf ui [--config <path>] [--port N] [--no-open] [--json] [--idle-minutes N] [--parent-pid PID]
  - 127.0.0.1 だけで待ち受ける。--port を省くと(0)、OS が空いている番号を選ぶ
  - 起動のたびに合言葉(token)を作る。画面の URL は http://127.0.0.1:<port>/?t=<token>
  - 用意ができたら: --json なら標準出力に 1 行の JSON {"url": ..., "port": ..., "pid": ...} を書く。
    無ければ URL を日本語の 1 行で出し、--no-open が無ければ既定のブラウザーで開く
  - 終わるとき(終了コード 0): --idle-minutes(既定 30。0 で終わらない。小数も可)の間 要求が無い、
    --parent-pid のプロセスが終わった、Ctrl+C
  - 設定の探し方は search・serve と同じ(--config、CF_CONFIG、作業フォルダから親へ)。索引が無ければ 3 で終わる

API の約束(画面を作る人は、これだけを見て作れるように書く)
=========================================================

共通
  - どの応答にも: Content-Security-Policy(下の CSP)、X-Content-Type-Options: nosniff、Referrer-Policy: no-referrer。
    HTML と API には Cache-Control: no-store。静的なファイルには Cache-Control: no-cache。CORS のヘッダーは出さない
  - Host ヘッダーは 127.0.0.1:<port> か localhost:<port> だけ(それ以外は 403。DNS rebinding よけ)
  - Origin ヘッダーがあれば、http://127.0.0.1:<port> か http://localhost:<port> だけ(それ以外は 403)
  - 受けるのは GET・HEAD・POST だけ(PUT・DELETE・PATCH・OPTIONS は 405)。知らないパスは 404
  - API の誤りは JSON: {"error": {"code": "<code>", "message": "<日本語の文>"}}
  - 200 のほかを返すときは、つながりを閉じる(読まなかった本文を、次の要求と取り違えない)
  - 使われていない時間(--idle-minutes)は、token が合った要求(画面と API)でだけ数え直す
  - 調べるとき用: 環境変数 CF_UI_TRACE=1 で、要求ごとに 1 行を標準エラーに書く(方法・パス・状態と、どこから来た
    要求か。問い(query)と合言葉は書かない)

GET /?t=<token>
  画面(ui/index.html)。中の文字列 __CF_TOKEN__ を token に置き換えて返す。画面は
  <meta name="cf-token" content="__CF_TOKEN__"> から token を読み、API の要求に X-CF-Token ヘッダーで付ける。
  token が無い・違う → 403(text/plain。/context-find か ctxf ui で開き直すように書いた短い文)。
  最初の質問は URL の fragment で渡る: http://127.0.0.1:<port>/?t=<token>#q=<encodeURIComponent(質問)>
  (fragment はサーバーに届かない。画面の JS が location.hash から読む)

GET /favicon.ico
  204(本文なし。token は要らない)。canvas のホストやブラウザーが取りに来るので、404 を出さない

GET /<name>(app.css・app.js など)
  ui フォルダの直下にある通常のファイル(起動したときの一覧にあるものだけ。リンクはたどらない。index.html は
  / でだけ出す)。token は要らない(データを含まないため)。拡張子と Content-Type:
  .html text/html、.css text/css、.js text/javascript、.svg image/svg+xml、.png image/png、
  .json application/json、.woff2 font/woff2(どれも文字のものは charset=utf-8)。ほかの拡張子は出さない

GET /api/*・POST /api/*
  ヘッダー X-CF-Token: <token> が要る(無い・違う → 403 {"error": {"code": "forbidden"}})
  索引が消えた・壊れた → 503 {"error": {"code": "no_index"}}(status・search・open のどれも)

GET /api/status → 200
  {
    "version": "0.7.0",                       道具の版
    "workspace": {"name": "<フォルダ名>", "path": "<絶対パス>"},
    "config": "<設定か索引のパス>",
    "index": {"created_at": "...", "files": N, "passages": N, "bytes": N, "tool_version": "...",
              "embedding_model": "<名前>" | null, "revision": "...", "snapshot": bool,
              "sources": [{"id": "engine", "root": "<絶対パス>", "folder": "<作業フォルダからの相対か絶対>",
                           "files": N, "passages": N}]},
    "modes": ["keyword", ...],                今 使える方法(埋め込みの読み込み中・使えないときは keyword だけ)
    "default_mode": "hybrid",                 設定の既定の方法(今 使えるとは限らない)
    "top_k": {"default": 20, "max": 50},
    "max_query_bytes": 8192,
    "embedding": {"state": "ready" | "loading" | "unavailable", "reason": "<日本語の短い文>" | null},
    "auto_update": null | {"enabled": bool, "state": "running" | "stopped" | ..., "result": ..., "started": ...,
                          "finished": ..., "progress": {...}},   autoindex.read_state のまま
    "auto_update_text": "<日本語の 1〜2 行>" | null,             auto_update を人が読む形にしたもの
    "editor": {"available": bool, "name": "VS Code" | null},     /api/open が使えるか
    "build": null | {"pid": N, "progress": {...}},               自動の更新ではない索引づくり(autoindex.read_build)
    "busy": bool,                                                索引を書き直しているものがあるか
    "index_stamp": "<大きさ>-<更新の時刻>"                        索引のファイルが替わったかを見る印
  }

GET /api/activity[?watch=1] → 200(0.7.3 から)
  {"busy": bool, "auto_update": ..., "auto_update_text": ..., "build": ..., "index_stamp": ...}(status と同じ項目)
  索引を開かない軽い問い合わせ。画面は、見えている間、これを数秒おきに引いて、自動の更新や索引づくりが始まった
  ことを知る。watch=1 を付けた問い合わせは、何も走っていなければ、使われていない時間を数え直さない(開いたままの
  画面が、サーバーを終わらせなくしない)。走っている間は数え直す(進み具合を見ている間は終わらない)。

GET /api/settings → 200(0.7.3 から。設定の表示の中身。読み取りだけで、モデルは読み込まない)
  {
    "workspace": {"name", "path"}, "config": "<設定か索引のパス>", "config_kind": "stored" | "toml",
    "index": status の index に {"path": "<索引のファイル>"} を足したもの,
    "sources": [{"id", "root", "folder", "exists": bool, "in_config": bool, "files": N | null, "passages": N | null}],
               今の設定の source と、索引にだけ残っている source(in_config が偽)。files が null は、まだ索引に無い
    "embedding": {"enabled": bool, "device": "auto" | "cpu" | ..., "provider": "<GPU の実行先>" | "",
                  "index_model": "<索引を作ったモデル>" | null, "index_provider": "..." | null,
                  "model": null | {"error": "..."} |
                           {"name", "revision", "license" | null, "dim" | null, "note" | null, "installed": bool,
                            "folder": "<置き場>", "folder_source": "config" | "user" | "cache"},
                  "user_settings": "<利用者ごとの設定のファイル>"},
    "auto_update": ..., "auto_update_text": ..., "build": ..., "busy": bool     status と同じ
  }

GET /api/search?q=<質問>&mode=<hybrid|keyword|semantic>&top_k=<N>&source=<id>(source は繰り返せる)
  q は必須(空・空白だけ → 400 empty_query。UTF-8 にできない文字(孤立したサロゲート)→ 400 bad_request。UTF-8 で 8,192 バイトを超える → 400 query_too_long)。
  mode を省くと設定の既定。知らない mode → 400 bad_mode。top_k は既定 20、1〜50 に丸める(整数でない → 400 bad_top_k)。
  知らない source → 400 unknown_source。索引が読めない → 503 no_index。
  200 → SearchResponse.to_dict() のすべての項目に、次を足したもの:
  {
    "query": "...", "added_terms": [...], "mode": "<実際に使った方法>", "requested_mode": "<頼まれた方法>",
    "notes": ["<英語の注意>", ...],          方法を切り替えたわけ、用語の対応表で足した語など
    "timings": {"total_ms": ..., ...},
    "elapsed_ms": 12.3,                      サーバーでかかった時間
    "index": {"created_at": ..., "files": N, "chunks": N, ...},
    "roots": {"<source>": "<絶対パス>"},     結果に出た source のルート
    "embedding": "ready" | "loading" | "unavailable",
    "fallback": null | {"from": "hybrid", "to": "keyword", "reason": "loading" | "unavailable"},
                                             埋め込みが使えず keyword に切り替えたとき(loading は、少し待って
                                             検索し直せば意味検索も使える)
    "passages": [{
        "rank": 1, "source": "engine", "source_id": "engine", "path": "Render/BufferPool.cpp",
        "start_line": 10, "end_line": 42, "kind": "function", "part": null,
        "scope": "...", "signature": "...", "symbols": [...], "text": "<索引を作ったときの本文>",
        "method": "<分け方: syntax など>", "score": 0.03, "ranks": {"keyword": 1 | null, "semantic": 3 | null},
        "stale": bool,        索引の後に変わった(か消えた)ファイル。本文と行番号は索引を作ったときのもの
        "missing": bool,      索引の後に消えたファイル
        "related": [...], "related_more": N   (上位の passage だけ。同じファイルのほかの名前)
    }]
  }

POST /api/open  (Content-Type: application/json、本文は 4 KB まで)
  本文 {"source": "<id>", "path": "<索引の path>", "line": N} のファイルを、その行で VS Code に開く(line は 1〜MAX_LINE)。
  (source, path) は索引にあるファイルで、今の設定のその source のルートの下にあり、今もあるものだけ
  (クライアントの渡すパスは信じない)。起動するのは VS Code だけ(シェルも、ファイルの関連付けも使わない)。
  200 {"ok": true}
  400 bad_request(本文が JSON でない・項目の型が違う)、413 too_large、415 bad_content_type、
  404 not_in_index(索引に無い)・file_missing(ディスクに無い・ルートの外)、
  409 no_editor(VS Code が見つからない。画面は `path:line` を写す形に替える)、500 launch_failed、503 no_index
  VS Code は PATH を自分でたどって探す(PATH の相対の項目と、作業フォルダ・索引の source のルートの下にあるものは
  使わない。そこに置かれた code.exe を起動しない)

CSP: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self';
     connect-src 'self'; base-uri 'none'; form-action 'none'
  インラインのスクリプトとスタイル(style 属性を含む)は動かない。すべて ui フォルダのファイルに置く。
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .config import MODES, Config

UI_DIR = Path(__file__).parent / "ui"
TOKEN_PLACEHOLDER = b"__CF_TOKEN__"
# 拡張子ごとの Content-Type。ここに無い拡張子のファイルは、ui フォルダにあっても出さない
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml; charset=utf-8", ".png": "image/png",
    ".json": "application/json; charset=utf-8", ".woff2": "font/woff2",
}
# frame-ancestors は付けない(付けなくても困らない)。canvas は、Copilot CLI もアプリも、この画面を最上位の遷移で開く
# (GET / は Sec-Fetch-Site: none・Dest: document・Mode: navigate、ほかは same-origin で来る。実測)
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'")
TOKEN_HEADER = "X-CF-Token"
# 静的なファイルは、ほかのサイトのページに読み込ませない
CORP = {"Cross-Origin-Resource-Policy": "same-origin"}
TRACE = os.environ.get("CF_UI_TRACE") == "1"     # 調べるとき用。要求ごとに 1 行を標準エラーへ(問いと合言葉は書かない)
DEFAULT_TOP_K, MAX_TOP_K = 20, 50
MAX_OPEN_BODY = 4096
MAX_LINE = 10_000_000       # /api/open の line の上限
REQUEST_TIMEOUT = 30        # 1 つのつながりで、要求を待つ秒数(来ないまま つながりを持ち続けない)
IDLE_MINUTES = 30.0
POLL_SECONDS = 2.0          # 使われていない時間と、親のプロセスを見る間隔
FORBIDDEN_TEXT = ("この URL では開けません。/context-find か `ctxf ui` で開き直してください。\n"
                  "This link is not valid. Reopen the search page with /context-find or `ctxf ui`.\n")


def _path_of(raw: str) -> str:
    """ログに書くための、要求のパス(問いを含まない)。分けられない形なら ?。"""
    try:
        return urlsplit(raw).path[:80]
    except ValueError:
        return "?"


def _max_query_bytes() -> int:
    from .mcp_server import MAX_QUERY_BYTES
    return MAX_QUERY_BYTES


def static_files(folder: Path = UI_DIR) -> dict[str, Path]:
    """出してよい静的なファイル(名前 → パス)。フォルダの直下の通常のファイルで、拡張子が CONTENT_TYPES に
    あるものだけ。リンク(シンボリックリンク・ジャンクション)は、たどらずに外す。起動したときに 1 回だけ作る。"""
    out: dict[str, Path] = {}
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return out
    for e in entries:
        try:
            if e.is_symlink() or not e.is_file(follow_symlinks=False):
                continue
        except OSError:
            continue
        if Path(e.name).suffix.lower() in CONTENT_TYPES and not e.name.startswith("."):
            out[e.name] = Path(e.path)
    return out


# ---- エディター(VS Code だけ)

def _file_id(p: Path | str) -> tuple[int, int] | None:
    """フォルダ・ファイルの実体を表す (装置, 番号)。os.path.samefile と同じもの。読めなければ None。"""
    try:
        st = os.stat(p)
    except (OSError, ValueError):
        return None
    return (st.st_dev, st.st_ino)


def _under_banned(p: Path, banned: set[tuple[int, int]]) -> bool:
    """p か、その祖先のどれかが、banned のフォルダと同じ実体か。文字の比較ではなく実体で比べるので、ジャンクション・
    シンボリックリンク・8.3 の短い名前のような別名のパスでも見落とさない。リンクを解決した先の祖先も見る。"""
    for q in (p, Path(os.path.realpath(p))):
        for a in (q, *q.parents):
            if _file_id(a) in banned:
                return True
    return False


def find_vscode(exclude: Iterable[Path | str] = (), path: str | None = None) -> list[str] | None:
    r"""VS Code を起動するコマンドの頭(ファイルの引数の前まで)。見つからなければ None。

    PATH(path を渡せばそれ)を自分でたどる。shutil.which は Windows で今のフォルダを先に探すので使わない。
    次の項目は使わない(検索するリポジトリに置かれた code.exe を起動しない):
    - 相対の項目と、\\ で始まる項目(\\?\C:\… や \\localhost\C$\… のような、別名になりうる形・共有のフォルダ)
    - 今のフォルダ・exclude(索引の source のルートなど)と同じ実体のフォルダの下にあるもの(os.stat で比べる。
      ジャンクション・8.3 の短い名前・今のフォルダと PATH のどちらかだけがリンク側、のどれでも見分ける)
    Windows の `code` は code.cmd(バッチ)なので、それは動かさずに、同じインストールの Code.exe を直に起動する
    (バッチを経ると、引数がシェルの規則で読み直される)。たどった Code.exe にも同じ検査をする。
    ほかの OS の `code` は、VS Code の起動用のスクリプト。"""
    # 今のフォルダが家のフォルダかドライブの根(Copilot の拡張は、子を家のフォルダで起こす)なら、それは禁じない
    # (禁じると、家の下に入る利用者ごとの VS Code まで使えなくなる)
    cwd = Path.cwd()
    neutral = {_file_id(Path.home()), _file_id(cwd.anchor or os.sep)}
    here = [cwd] if _file_id(cwd) not in neutral else []
    banned = {i for i in (_file_id(b) for b in (*here, *exclude)) if i is not None}
    names = ("code.exe", "code.cmd") if os.name == "nt" else ("code",)
    for entry in (os.environ.get("PATH", "") if path is None else path).split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not os.path.isabs(entry) or entry.startswith(("\\\\", "//")):
            continue
        folder = Path(entry)
        if _under_banned(folder, banned):
            continue
        for name in names:
            cand = folder / name
            if not cand.is_file() or _under_banned(cand, banned):
                continue
            if os.name != "nt":
                if os.access(cand, os.X_OK):
                    return [str(cand)]
                continue
            if name == "code.exe":
                return [str(cand)]
            exe = folder.parent / "Code.exe"     # <インストール先>\bin\code.cmd → <インストール先>\Code.exe
            if exe.is_file() and not _under_banned(exe, banned):
                return [str(exe)]
    return None


def launch_detached(argv: list[str]) -> None:
    """argv をシェルを通さずに起動し、待たない。標準入出力はつながない。"""
    env = dict(os.environ)
    env.pop("ELECTRON_RUN_AS_NODE", None)             # 残っていると、Code.exe が画面を出さずに node として動く
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                "close_fds": True, "env": env, "shell": False}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    else:
        kw["start_new_session"] = True
    subprocess.Popen(argv, **kw)


# ---- 検索の状態

class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# 応答の本文から伏せる、絶対パスの形(file: の URI・Windows のドライブ(\\?\・\\.\ つきも)・\\ で始まる共有・
# POSIX の 2 段以上。~/ の後ろも伏せる)。
# - 途中の段(後ろに区切りが続く段)は、空白や括弧を含んでよい(利用者名に空白のある家のフォルダや
#   「OneDrive - 所属」の形を途中で切らない)。「'」は、後ろに文字が続くとき(O'Brien)だけ段の中と見る(引用符で
#   囲んだパスの閉じの「'」は含めない)。POSIX の段は「:」も含んでよい(後ろに空白が続くときを除く)。Windows の
#   名前は「:」を含めないので、Windows の段では「:」で止める(後ろの 2 つめのパスのドライブをまたがない)
# - 最後の段は、空白・「:」・括弧・全角の句読点で終える(後ろに続く原因の文を残す)。そのため、最後の段に空白や
#   括弧があると、その後ろは残る(既定の索引の名前 .cf/index.db では起きない)
# - 前の文字は ASCII の英数字だけを見る(日本語の直後のパスも伏せる。「http:」の「p:」は伏せない)
_QUOTE_IN_NAME = r"'(?=\w)"
_WIN_MID = rf"(?:[^\s\\/\"'<>|:]|{_QUOTE_IN_NAME})(?:[^\\/\"'<>|:\n]|{_QUOTE_IN_NAME})*"
_POSIX_MID = rf"(?:[^\s\\/\"'<>|:]|{_QUOTE_IN_NAME})(?:[^\\/\"'<>|:\n]|{_QUOTE_IN_NAME}|:(?!\s))*"
_PATH_LAST = rf"(?:[^\s\\/\"'<>|:()、。:「」]|{_QUOTE_IN_NAME})*"
_ABS_PATH = re.compile(
    r"(?<![A-Za-z0-9_])file:[^\s\"'<>|()、。:「」]+"
    rf"|(?<![A-Za-z0-9_])(?:(?:\\\\+[?.][\\/]+)?[A-Za-z]:[\\/]+|\\\\+)(?:{_WIN_MID}[\\/]+)*{_PATH_LAST}"
    rf"|(?<![A-Za-z0-9_.:/\\])~?/+(?:{_POSIX_MID}/+)+{_PATH_LAST}")


def _hide_paths(text: str) -> str:
    return _ABS_PATH.sub("<path>", text)


def _no_index(e: Exception) -> ApiError:
    # 応答の本文には、例外の文の絶対パス(索引のファイルの場所)を伏せて入れる(原因の手がかりは残す)。
    # 伏せない詳しい文は、標準エラー(拡張から起こしたときは .cf/context-search.log)にだけ書く
    detail = (str(e).splitlines() or [""])[0] or type(e).__name__
    sys.stderr.write(f"検索の画面のサーバー: 索引を読めません: {type(e).__name__}: {detail[:500]}\n")
    return ApiError(503, "no_index", f"索引を読めません: {_hide_paths(detail)[:300]}"
                    "(/context-index か `ctxf index` で作り直すと直ることがあります。詳しい文は標準エラーにあります)")


class _index_errors:
    """with の中で索引が読めなかった(消えた・壊れた)ら、503 no_index の ApiError にする。
    索引の meta が JSON でない・項目が欠けている・形が違う(ValueError・KeyError・TypeError)も、壊れた索引として
    扱う(問いの誤りの 400 や、サーバーの誤りの 500 にしない)。ApiError はそのまま通す。"""
    def __enter__(self):
        return self

    def __exit__(self, kind, exc, tb):
        from .search import UnknownSourceError
        from .store import IndexError_
        if exc is None or isinstance(exc, (ApiError, UnknownSourceError)):   # 知らない source は問いの誤り(400)
            return False
        if isinstance(exc, (IndexError_, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError)):
            raise _no_index(exc) from None
        return False


def _check_text(text: str, what: str) -> None:
    """UTF-8 にできない文字(孤立したサロゲート)があれば 400。"""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise ApiError(400, "bad_request", f"{what}に、文字として読めないもの(孤立したサロゲート)があります") from None


class UiState:
    """索引 1 つに対する、画面の API の中身。HTTP には依らない(テストから直に呼べる)。

    検索は lock で 1 つずつ。埋め込みモデルは、裏のスレッドで別の Searcher に読み込み、済んだらそれに替える
    (読み込みの間の検索は、keyword だけの Searcher で答え、そう返す)。"""

    def __init__(self, cfg: Config, *, editor: list[str] | None | bool = True,
                 launch: Callable[[list[str]], None] = launch_detached):
        """editor: VS Code を起動するコマンドの頭。True なら find_vscode() で探す。None なら使えない。
        launch: argv を受けて起動する関数(テストでは差し替える)。"""
        from .search import Searcher
        self.cfg = cfg
        self.lock = threading.Lock()
        self.keyword_searcher = Searcher.from_config(cfg, workspace=cfg.workspace)
        self.searcher = self.keyword_searcher       # 埋め込みを読み込めたら、読み込んだ Searcher に替える
        self.embedding = "loading"
        self.embedding_reason: str | None = None
        roots = [s.root for s in cfg.sources] + [cfg.workspace]
        self.editor = find_vscode(exclude=roots) if editor is True else (editor or None)
        self.launch = launch
        self.warm_thread: threading.Thread | None = None
        self.warm_sig: tuple | None = None          # 埋め込みを読み込もうとしたときの、索引の署名

    def index_signature(self) -> tuple:
        """索引のファイルの署名(大きさと更新の時刻。WAL があればそれも)。作り直し・更新で替わる。
        利用者ごとの設定(`model use` で覚えたモデルのフォルダ)も合わせて見る(/context-setup でモデルを入れたとき)。"""
        from .embed import user_settings_path
        out = []
        idx = self.keyword_searcher.index_path
        for p in (idx, Path(str(idx) + "-wal"), user_settings_path()):
            try:
                st = os.stat(p)
                out.append((st.st_size, st.st_mtime_ns))
            except OSError:
                out.append(None)
        return tuple(out)

    # 索引が読めることを、起動の前に確かめる(読めなければ IndexError_)
    def check_index(self) -> None:
        self.keyword_searcher.meta()

    def start_warm_up(self) -> threading.Thread:
        self.warm_sig = self.index_signature()
        th = threading.Thread(target=self._warm_up, name="cf-ui-warm-up", daemon=True)
        self.warm_thread = th
        th.start()
        return th

    def _warm_up(self) -> None:
        from .embed import ModelUnavailable
        from .search import Searcher
        try:
            s = Searcher.from_config(self.cfg, workspace=self.cfg.workspace)
            emb_meta = s.meta().get("embedding")
            if not emb_meta:
                self._set_embedding("unavailable", "索引に埋め込みがありません(keyword だけで作った索引)")
                return
            try:
                emb = s._get_embedder()
            except ModelUnavailable as e:
                self._set_embedding("unavailable", "埋め込みモデルを読み込めません: " + (str(e).splitlines() or [""])[0])
                return
            mismatch = s._embedding_mismatch(emb, emb_meta)
            if mismatch:
                self._set_embedding("unavailable", "索引の埋め込みと、今の設定のモデルが合いません(索引を作り直すと直ります)")
                return
            s._load_vectors()
            emb.embed_query("warm up")
        except Exception as e:      # 誤りで裏のスレッドを黙って終わらせない(状態に、わけを残す)
            self._set_embedding("unavailable", f"埋め込みを読み込めませんでした: {type(e).__name__}: "
                                + (str(e).splitlines() or [""])[0])
            return
        with self.lock:
            self.searcher = s
            self.embedding, self.embedding_reason = "ready", None

    def _set_embedding(self, state: str, reason: str | None) -> None:
        with self.lock:
            self.embedding, self.embedding_reason = state, reason

    # ---- API の中身
    def retry_warm_up_if_index_changed(self) -> bool:
        """埋め込みが使えない(unavailable)まま索引が替わっていたら、読み込みをやり直す(やり直したら True)。
        サーバーは使い回されるので、keyword だけの索引で開いた後に /context-setup・/context-index で埋め込みを
        足しても、そのままでは keyword だけのままになる。"""
        with self.lock:
            if self.embedding != "unavailable" or (self.warm_thread is not None and self.warm_thread.is_alive()):
                return False
            if self.index_signature() == self.warm_sig:
                return False
            self.embedding, self.embedding_reason = "loading", None
            self.searcher = self.keyword_searcher
        self.start_warm_up()
        return True

    def index_stamp(self) -> str:
        """索引のファイルが替わったかを見る印(大きさと更新の時刻)。読めなければ ""。"""
        try:
            st = os.stat(self.keyword_searcher.index_path)
        except OSError:
            return ""
        return f"{st.st_size}-{st.st_mtime_ns}"

    def activity(self) -> dict:
        """索引を書き直しているものの様子(自動の更新と、手動の索引づくり)。索引は開かない(軽い)。例外は出さない
        (read_state・read_build が出さない)。"""
        from .autoindex import read_build, read_state
        from .render import _auto_update_human
        au = read_state(self.cfg)
        build = read_build(self.cfg, au)
        return {
            "busy": bool(build) or bool(au and au.get("state") == "running"),
            "auto_update": au,
            "auto_update_text": "\n".join(line.strip() for line in _auto_update_human(au)) or None,
            "build": build,
            "index_stamp": self.index_stamp(),
        }

    def status(self) -> dict:
        self.retry_warm_up_if_index_changed()
        with self.lock, _index_errors():
            st = self.searcher.status()
            info = self.searcher.index_info()
            embedding, reason = self.embedding, self.embedding_reason
            stats = st.get("stats") or {}
            if not isinstance(stats, dict) or not isinstance(st.get("sources", []), list):
                raise ValueError("索引の meta の stats・sources の形が違います")
        act = self.activity()
        emb = st.get("embedding") or {}
        return {
            "version": __version__,
            "workspace": {"name": self.cfg.workspace.name or str(self.cfg.workspace),
                          "path": str(self.cfg.workspace)},
            "config": str(self.cfg.config_path),
            "index": {"created_at": st.get("created_at"), "files": stats.get("files", 0),
                      "passages": stats.get("chunks", 0), "bytes": st.get("index_bytes", 0),
                      "tool_version": st.get("tool_version"), "embedding_model": emb.get("model"),
                      "embedding_provider": emb.get("provider"),
                      "revision": info.get("revision", ""), "snapshot": bool(st.get("snapshot")),
                      "sources": [{"id": s["id"], "root": s.get("root"), "folder": s.get("folder"),
                                   "files": s.get("files", 0), "passages": s.get("chunks", 0)}
                                  for s in st.get("sources", [])]},
            "modes": list(st.get("modes", [])) if embedding == "ready" else ["keyword"],
            "default_mode": self.cfg.search.mode,
            "top_k": {"default": DEFAULT_TOP_K, "max": MAX_TOP_K},
            "max_query_bytes": _max_query_bytes(),
            "embedding": {"state": embedding, "reason": reason},
            "auto_update": act["auto_update"],
            "auto_update_text": act["auto_update_text"],
            "editor": {"available": bool(self.editor), "name": "VS Code" if self.editor else None},
            "build": act["build"],
            "busy": act["busy"],
            "index_stamp": act["index_stamp"],
        }

    def settings(self) -> dict:
        """設定の表示の中身(読み取りだけ)。索引・検索するフォルダ・埋め込みモデル・自動の更新。
        モデルは読み込まない(ファイルの有無だけを見る)。索引が読めなければ、status と同じ 503。"""
        from .config import source_root
        from .embed import (MODEL_PRESETS, ModelUnavailable, gpu_provider, model_files, model_folder, resolve_model,
                            user_settings_path)
        st = self.status()
        cfg = self.cfg
        counted = {s["id"]: s for s in st["index"]["sources"]}
        sources = []
        for s in cfg.sources:
            c = counted.pop(s.id, None) or {}
            sources.append({"id": s.id, "root": str(s.root), "folder": source_root(s.root, cfg.workspace),
                            "exists": s.root.is_dir(), "in_config": True,
                            "files": c.get("files"), "passages": c.get("passages")})
        for sid, c in counted.items():           # 設定からは外したが、索引にはまだ残っているもの
            sources.append({"id": sid, "root": c.get("root"), "folder": c.get("folder"),
                            "exists": bool(c.get("root")) and os.path.isdir(c["root"]), "in_config": False,
                            "files": c.get("files"), "passages": c.get("passages")})
        ecfg = cfg.embedding
        model, provider = None, ""
        if ecfg.enabled:
            try:
                spec = resolve_model(ecfg)
                preset = MODEL_PRESETS.get(spec.name)
                model = {"name": spec.name, "revision": spec.revision[:12], "license": spec.license or None,
                         "dim": spec.dim or None, "note": preset.note if preset else None, "installed": True,
                         "folder": str(model_folder(spec)), "folder_source": spec.model_dir_source or "cache"}
                try:
                    model_files(spec)
                except ModelUnavailable:
                    model["installed"] = False
            except ModelUnavailable as e:
                model = {"error": (str(e).splitlines() or [""])[0][:300]}
            provider = (gpu_provider() or "") if ecfg.device != "cpu" else ""
        return {
            "workspace": st["workspace"],
            "config": st["config"],
            "config_kind": "toml" if cfg.config_path.suffix.lower() == ".toml" else "stored",
            "index": dict(st["index"], path=str(self.keyword_searcher.index_path)),
            "sources": sources,
            "embedding": {"enabled": bool(ecfg.enabled), "device": ecfg.device, "provider": provider,
                          "index_model": st["index"]["embedding_model"],
                          "index_provider": st["index"]["embedding_provider"],
                          "model": model, "user_settings": str(user_settings_path())},
            "auto_update": st["auto_update"],
            "auto_update_text": st["auto_update_text"],
            "build": st["build"],
            "busy": st["busy"],
        }

    def search(self, params: dict[str, list[str]]) -> dict:
        from .search import UnknownSourceError
        q = (params.get("q") or [""])[0].strip()
        if not q:
            raise ApiError(400, "empty_query", "質問を入れてください")
        _check_text(q, "質問")
        size = len(q.encode("utf-8", "surrogatepass"))
        if size > _max_query_bytes():
            raise ApiError(400, "query_too_long",
                           f"質問が長すぎます({size:,} バイト。{_max_query_bytes():,} バイトまで)")
        mode = (params.get("mode") or [""])[0] or None
        if mode is not None and mode not in MODES:
            raise ApiError(400, "bad_mode", f"mode は {' / '.join(MODES)} のどれかです")
        raw_k = (params.get("top_k") or [""])[0]
        top_k = DEFAULT_TOP_K
        if raw_k:
            try:
                top_k = int(raw_k)
            except ValueError:
                raise ApiError(400, "bad_top_k", "top_k は整数です") from None
        top_k = max(1, min(top_k, MAX_TOP_K))
        sources = [s for s in params.get("source", []) if s] or None
        t0 = time.perf_counter()
        with self.lock:
            embedding = self.embedding
            requested = mode or self.cfg.search.mode
            fallback = None
            use_mode = requested
            if requested != "keyword" and embedding != "ready":
                # 読み込みの途中・使えないときは、待たせずに keyword で答える
                use_mode = "keyword"
                fallback = {"from": requested, "to": "keyword", "reason": embedding}
            # 問いの誤り(知らない source)だけを 400 にし、ほかの読めなさは壊れた索引(503)にする。mode と top_k は
            # 上で確かめてあるので、ここで ValueError が出るのは、索引の中身が読めないとき
            try:
                with _index_errors():
                    resp = self.searcher.search(q, mode=use_mode, top_k=top_k, source_ids=sources)
                    meta = self.searcher.meta()
            except UnknownSourceError as e:
                raise ApiError(400, "unknown_source", str(e)) from None
        if fallback:
            resp.requested_mode = requested
            resp.notes.insert(0, "The embedding model is still loading; searched by keyword only. Search again in "
                                 "a few seconds for meaning-based results." if embedding == "loading" else
                              "Meaning-based search is not available here; searched by keyword only.")
        elif resp.mode != resp.requested_mode:
            fallback = {"from": resp.requested_mode, "to": resp.mode, "reason": "unavailable"}
        out = resp.to_dict()
        for p in out["passages"]:
            p["source"] = p["source_id"]
            p["stale"] = bool(p.get("stale"))
            p["missing"] = bool(p.get("missing"))
        out["roots"] = {sid: self.searcher._root(sid, meta) for sid in dict.fromkeys(
            p["source_id"] for p in out["passages"])}
        out["embedding"] = embedding
        out["fallback"] = fallback
        out["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return out

    def open_in_editor(self, body: object) -> dict:
        from .search import _outside_root
        from .store import open_readonly
        if not isinstance(body, dict):
            raise ApiError(400, "bad_request", "本文は {\"source\", \"path\", \"line\"} の JSON です")
        source, path, line = body.get("source"), body.get("path"), body.get("line")
        if (not isinstance(source, str) or not isinstance(path, str) or not source or not path
                or isinstance(line, bool) or not isinstance(line, int) or not 1 <= line <= MAX_LINE):
            raise ApiError(400, "bad_request", f"source と path は文字列、line は 1〜{MAX_LINE:,} の整数です")
        _check_text(source, "source")
        _check_text(path, "path")
        with self.lock, _index_errors():
            meta = self.keyword_searcher.meta()
            with closing(open_readonly(self.keyword_searcher.index_path)) as db:
                row = db.execute("SELECT 1 FROM files WHERE source_id = ? AND path = ?", (source, path)).fetchone()
            root = self.keyword_searcher._root(source, meta)
        if row is None:
            raise ApiError(404, "not_in_index", "索引に無いファイルです")
        if _outside_root(path) or not root:
            raise ApiError(404, "file_missing", "ファイルが見つかりません")
        try:
            base = Path(root).resolve(strict=True)
            target = (base / path).resolve(strict=True)
        except (OSError, RuntimeError):
            raise ApiError(404, "file_missing", "ファイルが見つかりません(索引の後に消えたか、動いた)") from None
        if not target.is_relative_to(base) or not target.is_file():
            raise ApiError(404, "file_missing", "ファイルが見つかりません")
        if not self.editor:
            raise ApiError(409, "no_editor", "VS Code が見つかりません(PATH に code がありません)。"
                                             "場所を写して、手で開いてください")
        argv = [*self.editor, "--goto", f"{target}:{line}"]
        try:
            self.launch(argv)
        except OSError as e:
            raise ApiError(500, "launch_failed", f"VS Code を起動できませんでした: {e}") from None
        return {"ok": True}


# ---- HTTP

class UiServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, state: UiState, port: int = 0, ui_dir: Path = UI_DIR, token: str | None = None):
        self.state = state
        self.token = token or secrets.token_urlsafe(32)
        self.ui_dir = ui_dir
        self.files = static_files(ui_dir)
        self.last_seen = time.monotonic()
        super().__init__(("127.0.0.1", port), Handler)
        self.port = self.server_address[1]
        self.hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.origins = {f"http://{h}" for h in self.hosts}

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?t={self.token}"

    def handle_error(self, request, client_address):
        # 相手が先に切ったつながりは、誤りとして書かない。ほかの誤りも、要求の中身(質問の文)は書かずに 1 行だけ
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return
        sys.stderr.write(f"検索の画面のサーバー: 要求を処理できませんでした: {type(exc).__name__}\n")

    def token_ok(self, given: str | None) -> bool:
        return given is not None and hmac.compare_digest(given.encode("utf-8", "surrogatepass"),
                                                         self.token.encode("ascii"))


class Handler(BaseHTTPRequestHandler):
    server: UiServer
    server_version = "context-foundation"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = REQUEST_TIMEOUT

    def log_message(self, format, *args):     # 要求ごとには何も書かない(質問の文を残さない)
        pass

    # ---- 応答
    def _send(self, status: int, body: bytes, ctype: str, cache: str = "no-store", extra: dict | None = None):
        self.send_response(status)
        if status != 200:
            # 読まなかった本文が残っていても、次の要求として読まない(つながりを閉じる)
            self.close_connection = True
            self.send_header("Connection", "close")
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", cache)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        if TRACE:
            self._trace(status)

    def _trace(self, status: int):
        # 調べるときだけ(CF_UI_TRACE=1)。問い(query)と合言葉は書かない。パスと、どこから来た要求かだけ
        h = getattr(self, "headers", None) or {}
        sys.stderr.write("trace {} {} {} origin={} site={} dest={} mode={} ua={}\n".format(
            self.command, _path_of(getattr(self, "path", "") or ""), status, h.get("Origin"), h.get("Sec-Fetch-Site"),
            h.get("Sec-Fetch-Dest"), h.get("Sec-Fetch-Mode"), (h.get("User-Agent") or "")[-60:]))
        sys.stderr.flush()

    def _text(self, status: int, text: str, extra: dict | None = None):
        self._send(status, text.encode("utf-8"), "text/plain; charset=utf-8", extra=extra)

    def _json(self, status: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, e: ApiError):
        self._json(e.status, {"error": {"code": e.code, "message": e.message}})

    def send_error(self, code, message=None, explain=None):
        # 形の崩れた要求など、基底のクラスが返す誤りも、同じヘッダーで返す
        self.close_connection = True
        try:
            self._text(code, f"{code} {message or ''}\n".strip() + "\n")
        except OSError:
            pass

    # ---- 受け付け
    def _guard(self) -> bool:
        # ほかのサイトから起こされた要求(Sec-Fetch-Site: cross-site)は、合言葉が合っていても受けない。
        # 最上位の遷移(none)と、この画面の中から(same-origin)は通す。古いブラウザーは送らない(無ければ通す)
        if (self.headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
            self._text(403, "forbidden site\n")
            return False
        if self.headers.get("Host") not in self.server.hosts:
            self._text(403, "forbidden host\n")
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin not in self.server.origins:
            self._text(403, "forbidden origin\n")
            return False
        return True

    def _seen(self):
        # 使われていない時間は、token が合った要求でだけ数え直す(外からの要求で、終わるのを引き延ばさない)
        self.server.last_seen = time.monotonic()

    def _api_token_ok(self, seen: bool = True) -> bool:
        if self.server.token_ok(self.headers.get(TOKEN_HEADER)):
            if seen:
                self._seen()
            return True
        self._error(ApiError(403, "forbidden", "合言葉(X-CF-Token)が無いか、違います。画面を開き直してください"))
        return False

    def do_HEAD(self):
        self.do_GET()

    def _url(self):
        """要求行のパスを分ける。分けられない形(http://[ のような)なら 400 を返して None。"""
        try:
            return urlsplit(self.path)
        except ValueError:
            self._text(400, "bad request\n")
            return None

    def do_GET(self):
        if not self._guard():
            return
        url = self._url()
        if url is None:
            return
        if url.path == "/":
            given = (parse_qs(url.query).get("t") or [None])[0]
            if not self.server.token_ok(given):
                self._text(403, FORBIDDEN_TEXT)
                return
            self._seen()
            self._index()
            return
        if url.path == "/favicon.ico":
            # canvas のホストやブラウザーが取りに来る。アイコンは無いので、本文なしで答える(404 を出さない)
            self._send(204, b"", "image/x-icon", cache="no-cache", extra=CORP)
            return
        if url.path.startswith("/api/"):
            # 見ているだけの問い合わせ(/api/activity?watch=1)は、何も走っていなければ、使われていない時間を
            # 数え直さない(開いたままの画面が、サーバーを終わらせなくしない)
            watching = url.path == "/api/activity" and parse_qs(url.query).get("watch") == ["1"]
            if not self._api_token_ok(seen=not watching):
                return
            try:
                if url.path == "/api/status":
                    self._json(200, self.server.state.status())
                elif url.path == "/api/activity":
                    act = self.server.state.activity()
                    if watching and act["busy"]:
                        self._seen()
                    self._json(200, act)
                elif url.path == "/api/settings":
                    self._json(200, self.server.state.settings())
                elif url.path == "/api/search":
                    self._json(200, self.server.state.search(parse_qs(url.query, keep_blank_values=True)))
                else:
                    self._error(ApiError(404, "not_found", "知らない API です"))
            except ApiError as e:
                self._error(e)
            except Exception as e:      # 思わぬ誤りでも、つながりを黙って切らずに JSON で答える(中身は書かない)
                self._error(ApiError(500, "internal", f"サーバーの誤りです: {type(e).__name__}"))
            return
        name = url.path[1:]
        path = self.server.files.get(name)
        if path is None or name == "index.html":
            self._text(404, "not found\n")
            return
        try:
            body = path.read_bytes()
        except OSError:
            self._text(404, "not found\n")
            return
        self._send(200, body, CONTENT_TYPES[path.suffix.lower()], cache="no-cache", extra=CORP)

    def _index(self):
        path = self.server.files.get("index.html")
        try:
            body = path.read_bytes() if path else b""
        except OSError:
            body = b""
        if not body:
            self._text(500, "index.html が見つかりません(入れ直してください)\n")
            return
        body = body.replace(TOKEN_PLACEHOLDER, self.server.token.encode("ascii"))
        self._send(200, body, CONTENT_TYPES[".html"])

    def do_POST(self):
        if not self._guard():
            return
        url = self._url()
        if url is None:
            return
        if not url.path.startswith("/api/"):
            self._text(404, "not found\n")
            return
        if not self._api_token_ok():
            return
        if url.path != "/api/open":
            self._error(ApiError(404, "not_found", "知らない API です"))
            return
        try:
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                raise ApiError(415, "bad_content_type", "Content-Type は application/json です")
            try:
                length = int(self.headers.get("Content-Length") or "-1")
            except ValueError:
                length = -1
            if length < 0:
                raise ApiError(400, "bad_request", "Content-Length が要ります")
            if length > MAX_OPEN_BODY:
                self.close_connection = True       # 読まない本文が残るので、つながりは閉じる
                raise ApiError(413, "too_large", f"本文が大きすぎます({MAX_OPEN_BODY:,} バイトまで)")
            raw = self.rfile.read(length)
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                raise ApiError(400, "bad_request", "本文が JSON ではありません") from None
            self._json(200, self.server.state.open_in_editor(body))
        except ApiError as e:
            self._error(e)                         # 200 のほかは、つながりを閉じる(_send)
        except Exception as e:
            self._error(ApiError(500, "internal", f"サーバーの誤りです: {type(e).__name__}"))

    def _not_allowed(self):
        if not self._guard():
            return
        self.close_connection = True
        self._text(405, "method not allowed\n", extra={"Allow": "GET, HEAD, POST"})

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_allowed


# ---- 起動から終わりまで

def parent_gone(pid: int, started: str | None, alive: Callable[[int], bool | None],
                started_of: Callable[[int], str | None]) -> bool:
    """親のプロセスが終わったか。pid が無い、または起動の識別子(sysinfo.process_start_id)が起動のときに見たものと
    違う(pid が別のプロセスに使い回された)なら True。分からなければ False(使われない時間で終わる)。"""
    if alive(pid) is False:
        return True
    if started is not None:
        now = started_of(pid)
        if now is not None and now != started:
            return True
    return False


def run(cfg: Config, *, port: int = 0, as_json: bool = False, open_browser: bool = True,
        idle_minutes: float = IDLE_MINUTES, parent_pid: int | None = None, out=None,
        poll_seconds: float = POLL_SECONDS) -> int:
    """サーバーを動かし、終わる条件(使われない時間・親のプロセス・Ctrl+C)まで待つ。終わったら 0。"""
    from .sysinfo import pid_alive, process_start_id
    out = out or sys.stdout
    # 親の pid が、親が終わった後に別のプロセスに使い回されても取り違えないように、起動の識別子も合わせて見る
    parent_started = process_start_id(parent_pid) if parent_pid is not None else None
    state = UiState(cfg)
    state.check_index()
    server = UiServer(state, port=port)
    state.start_warm_up()
    th = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.5}, name="cf-ui-http", daemon=True)
    th.start()
    try:
        if as_json:
            out.write(json.dumps({"url": server.url, "port": server.port, "pid": os.getpid()}) + "\n")
            out.flush()
        else:
            out.write(f"検索の画面を開きました: {server.url}\n"
                      f"(この URL は、このサーバーが動いている間だけ使えます。止めるには Ctrl+C。"
                      + (f"{idle_minutes:g} 分使わなければ、自分で終わります" if idle_minutes > 0 else "")
                      + ")\n")
            out.flush()
            if open_browser:
                import webbrowser
                webbrowser.open(server.url)
        idle = idle_minutes * 60
        while True:
            time.sleep(min(poll_seconds, idle) if idle > 0 else poll_seconds)
            if idle > 0 and time.monotonic() - server.last_seen >= idle:
                break
            if parent_pid is not None and parent_gone(parent_pid, parent_started, pid_alive, process_start_id):
                break
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return 0
