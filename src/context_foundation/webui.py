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
  - 入口(ctxf.py ui)から起こしたときは、入口が見張り役になる(0.7.5 から)。合言葉は入口が作って環境変数
    CF_UI_TOKEN で渡し、サーバーは待ち受けた番号を CF_UI_HANDOVER のファイルに書く。サーバーが終了コード 75
    (UI_RESTART)で終わると、入口は用意の様子を見直して、同じ番号・同じ合言葉で起こし直す(開いている画面の
    URL は、そのまま使える)。起こし直した側(CF_UI_RESTARTED=1)は、用意ができた知らせを出さない
  - 用意の前の画面(0.7.5 から): この PC の用意(setup)が済んでいないとき、入口は、標準ライブラリだけで動く
    サーバーを、入口と同じ python で起こす(環境変数 CF_UI_BARE に、わけの名前)。出すのは同じ画面で、status と
    settings は "runtime": false で答え、用意を始める POST /api/setup だけを受ける(search・open・index・model は
    409 not_set_up)。用意が済むと 75 で終わり、入口が本来のサーバーに替える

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
  画面(ui/index.html)。中の文字列 __CF_TOKEN__ を token に、<!--__CF_WS__--> を作業フォルダの名前(HTML の文字に
  直したもの)に置き換えて返す。画面は <meta name="cf-token" content="__CF_TOKEN__"> から token を読み、API の要求に
  X-CF-Token ヘッダーで付ける。名前は、状態を読む前から上の段に出しておくため(名前が後から入って、検索欄などが
  ずれないように)。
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
  (作業フォルダの .cf の設定で開いていて、索引のファイルが消えたときは、下の「索引がまだ無い」形に戻る。0.8.1 から)
  PC のメモリが足りず、答えられない → 503 {"error": {"code": "no_memory"}}(どれも。索引は壊れていない。0.8.21 から)
  索引がまだ無い作業フォルダで開いたとき(`ui --workspace`。0.7.4 から): status と settings は "no_index": true で
  答える(index と config は null、modes は空)。search と open は 409 no_index_yet。索引ができたら、次の問い合わせ
  から、その索引を使う(開き直さなくてよい)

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
    "embedding": {"state": "ready" | "loading" | "unavailable", "reason": "<日本語の短い文>" | null,
                  "cause": "memory"},                            cause は、メモリが足りずに使えないときだけ付く
    "auto_update": null | {"enabled": bool, "state": "running" | "stopped" | ..., "result": ..., "started": ...,
                          "finished": ..., "progress": {...}},   autoindex.read_state のまま
    "auto_update_text": "<日本語の 1〜2 行>" | null,             auto_update を人が読む形にしたもの
    "editor": {"available": bool, "name": "VS Code" | null},     /api/open が使えるか
    "build": null | {"pid": N, "progress": {...}},               自動の更新ではない索引づくり(autoindex.read_build)
                  | {"pid": N, "action": "...", "stoppable": true, "progress": {...}}   この画面から始めたもの
    "busy": bool,                                                索引を書き直しているものがあるか
    "job": null | {"id", "state": "running" | "done" | "stopped", "action", "pid", "started", "finished",
                   "seconds", "result": "ok" | "failed" | "stopped", "code", "message", "cause": "memory"},
                                                                 この画面から始めた、いちばん新しい索引づくり
                                                                 (indexjob.read_job。message はログの終わりの行)。
                                                                 result が stopped のとき、state が done なら利用者が
                                                                 止めたもの、stopped なら途中で消えたもの(cause は、
                                                                 分かったときだけ付く、消えたわけ)
    "no_index": bool,                                            索引がまだ無い(0.7.4 から)
    "index_stamp": "<大きさ>-<更新の時刻>",                       索引のファイルが替わったかを見る印
    "freshness": null | {"state": "checking"}                    索引の古さ(0.8.7 から。索引がまだ無ければ null)。
                  | {"state": "done", "checked_at": "...", "whole": null | "tool_version" | "config" | "chunking"
                                                                    | "missing" | "pending" | "unreadable",
                     "reason": "<日本語の文>" | null, "changed": N, "added": N, "removed": N, "problems": N,
                     "checked": N, "examples": [{"kind", "where": "<source>:<パス>"}]}
                  | {"state": "snapshot" | "failed", "checked_at": "...", "message"?}
                                                                 索引の後に変わったファイルの数(autoindex.count_changes。
                                                                 中身は読まず、大きさと更新日時で比べる)。裏で数えるので
                                                                 待たない。索引か設定が替わったとき・5 分たったときに
                                                                 数え直す。索引を書き直している間は始めない
    "runtime": bool,                                             偽は、用意の前の画面(0.7.5 から)
    "setup": null | {"ready": bool, "reason": null | "not_set_up" | "unfinished" | "outdated" | "python_lost"
                                              | "packages_lost" | "requested",
                     "kind": "runtime" | "local_venv" | "custom",   仮想環境が、どこのものか
                     "managed": bool,          画面から用意をやり直せるか(利用者ごとの置き場の仮想環境だけ)
                     "gpu": bool, "gpu_supported": bool, "home": "<利用者ごとの置き場>",
                     "python": "<用意に使った Python の版>" | null, "log": "<用意のログ>",
                     "job": null | {"id", "state": "running" | "done" | "stopped", "pid", "started", "finished",
                                    "seconds", "gpu": bool | null, "result": "ok" | "failed" | "stopped", "code",
                                    "message", "progress": {"phase": "start" | "venv" | "packages" | "packaged"
                                                                     | "done"}}}
                                                                 この PC の用意の様子(0.7.5 から。setupjob.info。
                                                                 入口のスクリプトが見つからなければ null)
  }

GET /api/activity[?watch=1] → 200(0.7.3 から)
  {"busy": bool, "auto_update": ..., "auto_update_text": ..., "build": ..., "job": ..., "index_stamp": ...,
   "runtime": bool, "setup": ..., "freshness": ...}
  (status と同じ項目。busy は、用意が走っている間も真)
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
                  "user_settings": "<利用者ごとの設定のファイル>",
                  "models": [{"name", "license", "note", "size_mb": N, "default": bool, "url"}],
                             選べるモデルの候補(0.7.5 から。default は、いま既定のもの)
                  "remembered": {"<モデルの名前>": "<覚えたフォルダ>"},    利用者ごとの設定で覚えたフォルダ
                  "download_command": "<モデルを取得するコマンド>"},       画面は取得しない。案内して、写せるようにする(0.8.5 から)
    "folders": {"items": [{"path": "<作業フォルダからの相対か絶対>", "checked": bool, "exists": bool,
                           "listed": bool}], "whole": bool, "omitted": N},
               フォルダ選びの候補(0.7.4 から)。作業フォルダの直下のフォルダ(道具のフォルダと . で始まるものを
               除く。40 個まで。omitted は出せなかった数)と、直下に無い今の source(listed が偽)。checked は、今の
               検索するフォルダ(索引がまだ無ければ、直下のすべて)。whole は、作業フォルダ全体が source か
    "no_index": bool,
    "index_place": "<索引ができる場所>", "preset": null | {"config": "<設定ファイル>", "error": "..." | null,
               "sources": [{"id", "root", "folder", "exists"}]}
               索引がまだ無いときだけ。preset は、設定ファイル(.cf/config.toml)が先にあるときの、その中身
    "auto_update": ..., "auto_update_text": ..., "build": ..., "busy": bool, "job": ...,
    "runtime": bool, "setup": ...                                                           status と同じ
  }
  用意の前の画面では、workspace・runtime・setup と、空の項目だけを返す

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
    "fallback": null | {"from": "hybrid", "to": "keyword", "reason": "loading" | "unavailable" | "memory"},
                                             埋め込みが使えず keyword に切り替えたとき(loading は、少し待って
                                             検索し直せば意味検索も使える。memory は、この検索の途中で PC のメモリが
                                             足りなくなったとき。空けば、次の検索から戻る)
    "rerank_skipped": null | "unavailable" | "memory",   [search] rerank = true なのに、並べ直せなかったとき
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

POST /api/index  (Content-Type: application/json、本文は 32 KB まで。0.7.4 から)
  索引づくりを始める。本文 {"action": "create" | "update" | "rebuild" | "folders", "folders"?: ["<フォルダ>", ...],
  "dry_run"?: true}。
    create   索引がまだ無いときだけ。folders(1〜64 個)で作る。設定ファイルが先にあれば、その source で作る
             (folders は見ない)
    update   変わったファイルだけを読み直す    rebuild  すべて読み直す(--full)
    folders  検索するフォルダを folders に替えて、索引を更新する(索引に持たせた設定は --reconfigure、
             設定ファイルは [[source]] を書き直してから)
  受けるのは、合言葉に加えて、この画面の中からの要求だけ(Origin がこのサーバーのものか、Sec-Fetch-Site が
  same-origin。どちらも無ければ 403 not_from_page)。流すのは、ここで組み立てた決まった CLI のコマンドだけで、
  本文から入るのは、フォルダの名前だけ(- で始まる名前には ./ を付ける)。索引づくりは、切り離したプロセスで
  動く(indexjob.py。サーバーや Copilot が終わっても続く)。canvas の actions には載せない(エージェントが
  呼べる操作にしない)。
  200 {"started": true, "job": {...}, "plan": {...}}
      {"started": false, "result": "would_start", "plan": {...}}   dry_run のとき(始めない・書き換えない)
      {"started": false, "result": "unchanged", "plan": {...}}     folders が今と同じ
      plan は {"keep": [{"id", "root"}], "add": [...], "remove": [...]}(create は add だけ。update と rebuild は空)
  400 bad_request(action や folders の形)・bad_folder(無いフォルダ、ほかの source の中、など)、
  409 busy(索引を書き直しているものがある)・no_index_yet・has_index・snapshot(保存用の索引は書き直さない)・
  index_unreadable(読めない索引で、設定も索引の中にある。作り直せない。index.db を消せば、作る形に戻る)・
      config_error(設定を読めない・書き換えられない)、500 job_failed(始められなかった)

POST /api/index/stop  (本文は {}。受ける条件は /api/index と同じ。0.7.4 から)
  この画面から始めた索引づくりを止める。200 {"stopped": bool}(走っていなければ false)。途中のファイルは、次の
  索引づくりが片づける。前の索引は、そのまま使える

POST /api/setup  (本文は {} か {"gpu": true | false}。受ける条件は /api/index と同じ。0.7.5 から)
  この PC の用意(仮想環境と Python のパッケージ。`ctxf.py setup --no-model` と同じ)を始める。gpu を省くと、
  前の選び方のまま(初めては CPU 用)。モデルは取得しない。用意は、切り離したプロセスで動く(setupjob.py。
  様子は <利用者ごとの置き場>/context-setup.json、出力は context-setup.log)。止める操作は無い。
  200 {"started": true, "job": {...}}             用意の前の画面で頼んだとき
      {"started": false, "restarting": true}     用意が済んでいる画面で頼んだとき(入れ替え)。動いている仮想環境は
                                                 書き直せないので、頼みをファイルに書いて 75 で終わる。入口が
                                                 用意の前の画面を起こし、その画面が頼みを読んで用意を始める
                                                 (頼みは、頼んだ画面の見張り役だけが拾う。10 分で捨てる)
  400 bad_request(gpu の形、GPU 用が使えない OS)、
  409 setup_busy(用意が走っている)・busy(索引づくりが走っている)・restarting(用意が済んで、サーバーが入れ替わる
  ところ)・not_managed(隣の .venv や CF_PYTHON の環境。入口の見張りが無い)、
  500 job_failed(始められなかった)

POST /api/model  (本文は 32 KB まで。受ける条件は /api/index と同じ。0.7.5 から)
  埋め込みモデルのフォルダを、確かめて覚える・外す(CLI の `model use`・`model forget` と同じ。取得はしない)。
  覚える先は利用者ごとの設定で、この PC のどの作業フォルダにも効く。
  本文 {"action": "use", "folder": "<フォルダ>", "model"?: "<候補の名前>", "yes"?: true}
       {"action": "forget", "model"?: "<候補の名前>"}
  use は、モデルを読み込んで文を 1 つ埋め込んでみる(数秒)。folder が相対なら、作業フォルダから数える。
  200 {"saved": true, "name", "folder", "dim", "notes": [...], "default_changed": bool}
      {"saved": false, "result": "warnings", "name", "notes": [...]}   気になる点がある。yes を付けると覚える
      {"forgotten": bool, "name"}
  400 bad_request(本文の形・知らない model)・model_error(フォルダにモデルが無い・読み込めない。message に、
      何が足りないか。利用者が入れたフォルダのことなので、パスは伏せない)、
  409 busy・model_error(設定を書けない)・not_set_up(用意の前の画面)、
  503 model_memory(PC のメモリが足りず、確かめられなかった。フォルダのせいではない)

CSP: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self';
     connect-src 'self'; base-uri 'none'; form-action 'none'
  インラインのスクリプトとスタイル(style 属性を含む)は動かない。すべて ui フォルダのファイルに置く。
"""
from __future__ import annotations

import hmac
import html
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

from . import NUMPY_THREADS, __version__
from .config import CONFIG_DIR_NAME, CONFIG_FILE_NAME, INDEX_FILE_NAME, MODES, NO_MEMORY_HUMAN, Config

UI_DIR = Path(__file__).parent / "ui"
TOKEN_PLACEHOLDER = b"__CF_TOKEN__"
WS_PLACEHOLDER = b"<!--__CF_WS__-->"   # 上の段の作業フォルダの名前(状態を読む前から出す)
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
MAX_INDEX_BODY = 32 * 1024  # /api/index の本文の上限
MAX_SKIP_BODY = MAX_INDEX_BODY  # 断った要求の本文を、読み捨てる大きさの上限(超えるものは、読まずに閉じる)
SKIP_SECONDS = 2.0          # 断った要求の本文を、読み捨てるのにかける秒数の上限(全部で)
MAX_MODEL_FOLDER_CHARS = 2000   # /api/model の folder の字数の上限
# 入口(ctxf.py の ui)との取り決め。値は ctxf.py の UI_* と同じ(tests/test_webui.py が比べる)
UI_RESTART = 75                 # 「用意の様子を見直して、起こし直して」と頼む終了コード
UI_BARE_ENV = "CF_UI_BARE"      # 用意の前の画面として動かす(値は、わけ)
UI_KIND_ENV = "CF_UI_KIND"      # このサーバーを動かしている python の出どころ(runtime・local_venv・custom)
UI_TOKEN_ENV = "CF_UI_TOKEN"    # 入口が決めた合言葉(起こし直しても、同じ URL で開ける)
UI_HANDOVER_ENV = "CF_UI_HANDOVER"      # 待ち受けた番号を書くファイル
UI_RESTARTED_ENV = "CF_UI_RESTARTED"    # 起こし直された(用意ができた知らせは、もう出さない)
BARE_HOLD = frozenset(("requested", "packages_lost", "python_lost"))   # 用意が終わるまで、起こし直さないわけ
BIND_RETRY_SECONDS = 10.0       # 起こし直したとき、前のサーバーが番号を手放すのを待つ時間
DEFAULT_MAX_QUERY_BYTES = 8192  # mcp_server.MAX_QUERY_BYTES と同じ(用意の前は、そちらを読めない)
MAX_FOLDERS = 64            # /api/index の folders の数の上限
MAX_FOLDER_CHARS = 8000     # folders の字数の合計の上限(子に引数で渡すので、コマンド行の長さの内に収める)
MAX_FOLDER_CHOICES = 40     # 設定の表示に並べる、作業フォルダの直下のフォルダの数
# フォルダ選びの候補に出さない名前(小文字で比べる)
SKIP_DIRS = frozenset((
    ".git", ".svn", ".hg", ".p4", ".vs", ".vscode", ".idea", ".cf", ".index", ".cache", ".venv", "venv",
    "__pycache__", "node_modules", "build", "out", "bin", "obj", "dist", "target", "intermediate", "binaries",
    "deriveddatacache", "saved", ".gradle", "packages",
))
MAX_LINE = 10_000_000       # /api/open の line の上限
REQUEST_TIMEOUT = 30        # 1 つのつながりで、要求を待つ秒数(来ないまま つながりを持ち続けない)
IDLE_MINUTES = 30.0
FRESHNESS_MAX_AGE = 300.0   # 索引の古さ(変わったファイルの数)を数え直すまでの秒数(画面が見ている間)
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


def _setup_info(kind: str) -> dict | None:
    """用意の様子(setupjob.info)。失敗のわけの文からは、絶対パスを伏せる。"""
    from .setupjob import info
    out = info(kind)
    if out and out.get("job"):
        out["job"] = _hide_job(out["job"])
    return out


def _setup_gpu(body: object, info: dict | None) -> bool | None:
    """POST /api/setup の本文を確かめて、gpu(真・偽・指定なし)を返す。受けられなければ ApiError。"""
    if not isinstance(body, dict) or not isinstance(body.get("gpu", None), (bool, type(None))):
        raise ApiError(400, "bad_request", "本文は {\"gpu\": true | false} の JSON です(gpu は省ける)")
    if info is None or not info.get("managed"):
        raise ApiError(409, "not_managed", "この起動の形では、画面から用意はできません。ターミナルで用意をしてください")
    gpu = body.get("gpu")
    if gpu is True and not info.get("gpu_supported"):
        raise ApiError(400, "bad_request", "GPU 用のパッケージ(onnxruntime-directml)は、Windows にしかありません")
    job = info.get("job")
    if job and job.get("state") == "running":
        raise ApiError(409, "setup_busy", "いま、用意が動いています。終わってから始めてください")
    return gpu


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
    for name in [k for k in env if k.upper().startswith("CF_UI_")]:
        del env[name]                                 # この画面の合言葉・引き継ぎの印を、開いたエディターに渡さない
    for name, value in NUMPY_THREADS.items():         # この道具のための値。エディターの端末で動かす numpy を遅くしない
        # (利用者が、ちょうど同じ値に決めていたときも外れる。見分けられない)
        if env.get(name) == value:
            del env[name]
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
                "close_fds": True, "env": env, "shell": False}
    if os.name == "nt":
        kw["creationflags"] = (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
                               | subprocess.CREATE_DEFAULT_ERROR_MODE)     # エラー報告の設定(__init__.py)を渡さない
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


UNREADABLE_TEXT = ("この索引は読めず、検索するフォルダの設定も索引の中にあるので、作り直せません。.cf フォルダの "
                   "index.db を消すか、別の名前に変えると、この画面の「設定」から作り直せます(フォルダは選び直します)")


def _no_index(e: Exception) -> ApiError:
    # 応答の本文には、例外の文の絶対パス(索引のファイルの場所)を伏せて入れる(原因の手がかりは残す)。
    # 伏せない詳しい文は、標準エラー(拡張から起こしたときは .cf/context-search.log)にだけ書く
    detail = (str(e).splitlines() or [""])[0] or type(e).__name__
    sys.stderr.write(f"検索の画面のサーバー: 索引を読めません: {type(e).__name__}: {detail[:500]}\n")
    return ApiError(503, "no_index", f"索引を読めません: {_hide_paths(detail)[:300]}"
                    "(索引のファイル(.cf フォルダの index.db)を消すか、別の名前に変えると、設定の表示から作り直せます。"
                    "CF_CONFIG で索引を指しているときは、ターミナルで作り直してください。詳しい文は標準エラーにあります)")


def _unexpected(e: Exception) -> ApiError:
    """思わぬ誤りの答え(中身は書かない)。メモリが足りないだけのときは、そのことと、することを伝える。"""
    if isinstance(e, MemoryError):
        return ApiError(503, "no_memory", NO_MEMORY_HUMAN)
    return ApiError(500, "internal", f"サーバーの誤りです: {type(e).__name__}")


def _hide_job(job: dict | None) -> dict | None:
    """ジョブの様子の、失敗のわけの文から、絶対パスを伏せる。"""
    if job and job.get("message"):
        return dict(job, message=_hide_paths(str(job["message"])))
    return job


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

    def __init__(self, cfg: Config | None, *, workspace: Path | None = None,
                 editor: list[str] | None | bool = True,
                 launch: Callable[[list[str]], None] = launch_detached):
        """cfg: 索引の設定。None なら、索引がまだ無い作業フォルダ(workspace)で開く(設定の表示から索引を作れる。
        できたら、adopt が使い始める)。
        editor: VS Code を起動するコマンドの頭。True なら find_vscode() で探す。None なら使えない。
        launch: argv を受けて起動する関数(テストでは差し替える)。"""
        if cfg is None and workspace is None:
            raise ValueError("cfg か workspace が要ります")
        self.lock = threading.Lock()
        self.job_lock = threading.Lock()            # 索引づくりを、同時に 2 つ始めない
        self.stopping: str | None = None            # この画面から止めた(止めている)索引づくりの id
        self.restart = threading.Event()            # 用意をやり直すので、入口に起こし直してもらう
        self.kind = os.environ.get(UI_KIND_ENV) or "custom"
        self.cfg: Config | None = None
        self.workspace = Path(cfg.workspace if cfg is not None else workspace)
        self.cf_dir = Path(cfg.cf_dir) if cfg is not None else self.workspace / CONFIG_DIR_NAME
        self.keyword_searcher = None
        self.searcher = None                        # 埋め込みを読み込めたら、読み込んだ Searcher に替える
        self.embedding = "unavailable"
        self.embedding_reason: str | None = None
        self.embedding_cause: str | None = None     # メモリが足りずに使えないときだけ "memory"(_set_embedding)
        self._editor_arg = editor
        self.editor = None
        self.launch = launch
        self.warm_thread: threading.Thread | None = None
        self.warm_sig: tuple | None = None          # 埋め込みを読み込もうとしたときの、索引の署名
        self.cfg_stamp: tuple | None = None         # 設定を読んだときの、設定と索引のファイルの署名
        # 索引の古さ(変わったファイルの数)を数える裏のスレッドと、その結果(0.8.7 から)
        self.fresh_lock = threading.Lock()
        self.fresh_thread: threading.Thread | None = None
        self.fresh: dict | None = None
        self.fresh_key: tuple | None = None         # 数えたときの、設定の場所と、設定と索引のファイルの署名
        self.fresh_at = 0.0                         # 数え終えたときの time.monotonic()
        if cfg is not None:
            self._use(cfg)
        else:
            self.editor = find_vscode(exclude=[self.workspace]) if editor is True else (editor or None)

    def _use(self, cfg: Config) -> None:
        from .search import Searcher
        searcher = Searcher.from_config(cfg, workspace=cfg.workspace)
        self.cfg = cfg
        self.cf_dir = Path(cfg.cf_dir)
        self.keyword_searcher = searcher
        self.searcher = searcher
        self.embedding, self.embedding_reason = "loading", None
        roots = [s.root for s in cfg.sources] + [cfg.workspace]
        editor = self._editor_arg
        self.editor = find_vscode(exclude=roots) if editor is True else (editor or None)
        self.cfg_stamp = self._config_stamp()

    def _config_stamp(self) -> tuple:
        out: list = [self.index_stamp()]
        try:
            st = os.stat(self.cfg.config_path)
            out.append((st.st_size, st.st_mtime_ns))
        except OSError:
            out.append(None)
        return tuple(out)

    def refresh_config(self) -> bool:
        """検索するフォルダか、検索の設定([search])が替わっていたら(この画面やターミナルで変えた)、読み直す。
        読み直したら True。設定や索引のファイルが替わったときだけ、中を見る。"""
        if self.cfg is None:
            return False
        from .config import load_config
        stamp = self._config_stamp()
        if stamp == self.cfg_stamp:
            return False
        try:
            fresh = load_config(self.cfg.config_path)
        except Exception:               # 書きかけ・壊れた設定。前の設定のまま使う(次の問い合わせで見直す)
            return False
        key = lambda c: ([(s.id, str(s.root)) for s in c.sources], c.search)     # noqa: E731
        with self.lock:
            self.cfg_stamp = stamp
            if key(fresh) == key(self.cfg):
                return False
            self._use(fresh)
        self.start_warm_up()
        return True

    def release(self) -> bool:
        """使っていた索引のファイルが消えていたら、索引がまだ無い状態に戻る(戻ったら True)。読めなくなった索引を、
        消すか別の名前に変えれば、開いたままの画面から作り直せる(0.8.0 までは、サーバーを止めるまで 503 のまま。
        設定の表示も 503 なので、ボタンが出ず、画面からは直せなかった)。
        戻るのは、作業フォルダの .cf にある設定(索引の中に持つ形と、config.toml)だけ(索引がまだ無い作業フォルダで
        開いたときと同じ形。config.toml は残っているので、その検索するフォルダで作れる。preset)。CF_CONFIG で
        設定を指しているときは、戻らない(画面から作るコマンドは --workspace で、CF_CONFIG と同時には使えない)。"""
        cfg = self.cfg
        if cfg is None or os.environ.get("CF_CONFIG"):
            return False
        home = self.workspace / CONFIG_DIR_NAME
        if (Path(cfg.config_path) not in (home / INDEX_FILE_NAME, home / CONFIG_FILE_NAME)
                or os.path.lexists(cfg.index_path)):
            return False
        with self.lock:
            if self.cfg is not cfg:
                return False
            self.cfg = self.keyword_searcher = self.searcher = None
            self.embedding, self.embedding_reason = "unavailable", None
            self.cfg_stamp = self.warm_sig = None
        return True

    def adopt(self) -> bool:
        """索引がまだ無い状態で開いたとき、できた索引を使い始める(使い始めたら True)。あるときは何もしない
        (使っていた索引のファイルが消えていたら、先に、索引がまだ無い状態に戻る。release)。"""
        self.release()
        if self.cfg is not None:
            return False
        from .config import load_config
        with self.lock:
            if self.cfg is not None:
                return False
            path = next((q for q in (self.cf_dir / CONFIG_FILE_NAME, self.cf_dir / INDEX_FILE_NAME) if q.is_file()),
                        None)
            if path is None:
                return False
            try:
                cfg = load_config(path)
                if not cfg.index_path.is_file():
                    return False
                self._use(cfg)
                self.keyword_searcher.meta()
            except Exception:           # 書きかけ・壊れた索引など。まだ無いものとして扱う(次の問い合わせで見直す)
                self.cfg = self.keyword_searcher = self.searcher = None
                self.embedding, self.embedding_reason = "unavailable", None
                return False
        self.start_warm_up()
        return True

    def preset(self) -> tuple[Config | None, str | None]:
        """索引はまだ無いが、設定ファイル(.cf/config.toml)はあるときの、その設定。(設定, 読めないわけ)。
        設定ファイルが無ければ (None, None)。"""
        from .config import ConfigError, load_config
        path = self.cf_dir / CONFIG_FILE_NAME
        if not path.is_file():
            return None, None
        try:
            return load_config(path), None
        except (ConfigError, OSError, ValueError) as e:
            return None, _hide_paths((str(e).splitlines() or [""])[0])[:300]

    def index_signature(self) -> tuple:
        """索引のファイルの署名(大きさと更新の時刻。WAL があればそれも)。作り直し・更新で替わる。
        利用者ごとの設定(`model use` で覚えたモデルのフォルダ)も合わせて見る(モデルのフォルダを、後から覚えさせたとき)。"""
        from .embed import user_settings_path
        out = []
        idx = self._index_path()
        for p in (idx, Path(str(idx) + "-wal"), user_settings_path()):
            try:
                st = os.stat(p)
                out.append((st.st_size, st.st_mtime_ns))
            except OSError:
                out.append(None)
        return tuple(out)

    def _index_path(self) -> Path:
        return Path(self.keyword_searcher.index_path) if self.keyword_searcher is not None \
            else self.cf_dir / INDEX_FILE_NAME

    def _building_index_path(self) -> Path:
        """作っている索引の場所(止めるときに、途中のファイルを探す)。索引がまだ無く、設定ファイルが別の名前を
        指しているときは、そこ。"""
        if self.keyword_searcher is None:
            preset, _ = self.preset()
            if preset is not None:
                return Path(preset.index_path)
        return self._index_path()

    # 索引が読めることを、起動の前に確かめる(読めなければ IndexError_)。索引がまだ無いときは、確かめるものが無い
    def check_index(self) -> None:
        if self.keyword_searcher is not None:
            self.keyword_searcher.meta()

    def start_warm_up(self) -> threading.Thread:
        self.warm_sig = self.index_signature()
        th = threading.Thread(target=self._warm_up, name="cf-ui-warm-up", daemon=True)
        self.warm_thread = th
        th.start()
        return th

    def _warm_up(self) -> None:
        from .embed import ModelNeedsMemory, ModelUnavailable
        from .search import Searcher
        cfg = self.cfg
        try:
            s = Searcher.from_config(cfg, workspace=cfg.workspace)
            emb_meta = s.meta().get("embedding")
            if not emb_meta:
                self._set_embedding("unavailable", "索引に埋め込みがありません(keyword だけで作った索引)")
                return
            try:
                emb = s._get_embedder()
            except ModelUnavailable as e:
                self._set_embedding("unavailable", "埋め込みモデルを読み込めません: " + (str(e).splitlines() or [""])[0],
                                    "memory" if isinstance(e, ModelNeedsMemory) else None)
                return
            mismatch = s._embedding_mismatch(emb, emb_meta)
            if mismatch:
                self._set_embedding("unavailable", "索引の埋め込みと、今の設定のモデルが合いません(索引を作り直すと直ります)")
                return
            try:
                s._load_vectors()
                emb.embed_query("warm up")
                s._warm_up_reranker()
            except MemoryError:
                pass    # モデルは読めた。足りない間は、検索のたびに keyword で答え、メモリが空けば戻る(Searcher.search)
        except Exception as e:      # 誤りで裏のスレッドを黙って終わらせない(状態に、わけを残す)
            why = (str(e).splitlines() or [""])[0]
            self._set_embedding("unavailable", f"埋め込みを読み込めませんでした: {type(e).__name__}" + (f": {why}" if why else ""),
                                "memory" if isinstance(e, MemoryError) else None)
            return
        with self.lock:
            if self.cfg is not cfg:     # 読み込んでいる間に、設定が替わった(替わった設定で、読み込み直している)
                return
            self.searcher = s
            self.embedding, self.embedding_reason = "ready", None

    def _set_embedding(self, state: str, reason: str | None, cause: str | None = None) -> None:
        with self.lock:
            self.embedding, self.embedding_reason, self.embedding_cause = state, reason, cause

    # ---- API の中身
    def retry_warm_up_if_index_changed(self) -> bool:
        """埋め込みが使えない(unavailable)まま索引が替わっていたら、読み込みをやり直す(やり直したら True)。
        サーバーは使い回されるので、keyword だけの索引で開いた後に、モデルのフォルダの指定と索引の更新で埋め込みを
        足しても、そのままでは keyword だけのままになる。"""
        with self.lock:
            if self.cfg is None:
                return False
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
            st = os.stat(self._index_path())
        except OSError:
            return ""
        return f"{st.st_size}-{st.st_mtime_ns}"

    def activity(self) -> dict:
        """索引を書き直しているものの様子(自動の更新と、手動の索引づくり)。索引は開かない(軽い)。例外は出さない
        (read_state・read_build が出さない)。"""
        from types import SimpleNamespace

        from .autoindex import read_build, read_state
        from .indexjob import read_job
        from .render import _auto_update_human
        cfg = self.cfg
        au = read_state(cfg) if cfg is not None else None
        job = read_job(self.cf_dir)
        if job and job["state"] == "stopped" and self.stopping and job.get("id") == self.stopping:
            # 止める操作が、プロセスを止めてから結果を書くまでの間(stop_index)。途中で消えたのではない
            job = {k: v for k, v in job.items() if k != "cause"} | {"state": "done"}
        if job and job.get("state") == "running":
            # この画面から始めた索引づくり(止められる)
            build = {"pid": job.get("pid"), "action": job.get("action"), "stoppable": True}
            if job.get("progress"):
                build["progress"] = job["progress"]
        else:
            where = cfg if cfg is not None else SimpleNamespace(index_path=self._index_path(), cf_dir=self.cf_dir)
            build = read_build(where, au)
        job = _hide_job(job)
        setup = _setup_info(self.kind)
        out = {
            "runtime": True,
            "setup": setup,
            "busy": bool(build) or bool(au and au.get("state") == "running") or bool(
                setup and (setup.get("job") or {}).get("state") == "running"),
            "auto_update": au,
            "auto_update_text": ("\n".join(line.strip() for line in _auto_update_human(au)) or None) if au else None,
            "build": build,
            "job": job,
            "index_stamp": self.index_stamp(),
        }
        out["freshness"] = self.freshness(out["busy"])
        return out

    def freshness(self, busy: bool) -> dict | None:
        """索引の古さ。索引の後に変わったファイルの数を、裏のスレッドで数える(中身は読まない。autoindex.count_changes)。
        索引か設定のファイルが替わったとき・前に数えてから FRESHNESS_MAX_AGE 秒たったときに、数え直す。索引を書き
        直している間(busy)は始めない。待たない: 数えている間と、まだ数えていないときは {"state": "checking"}。
        索引がまだ無ければ None。"""
        cfg = self.cfg
        if cfg is None:
            return None
        key = (str(cfg.config_path), self._config_stamp())
        with self.fresh_lock:
            running = self.fresh_thread is not None and self.fresh_thread.is_alive()
            current = self.fresh is not None and self.fresh_key == key
            old = not current or time.monotonic() - self.fresh_at > FRESHNESS_MAX_AGE
            if old and not running and not busy:
                th = threading.Thread(target=self._count_changes, args=(cfg, key), name="cf-ui-freshness",
                                      daemon=True)
                self.fresh_thread = th
                th.start()
            return dict(self.fresh) if current else {"state": "checking"}

    def _count_changes(self, cfg: Config, key: tuple) -> None:
        from .autoindex import _is_snapshot, count_changes
        try:
            if _is_snapshot(cfg.index_path):
                res = {"state": "snapshot"}          # 保存用索引は、変わったものに合わせない
            else:
                res = {"state": "done", **count_changes(cfg)}
        except Exception as e:      # 誤りで裏のスレッドを黙って終わらせない(状態に、わけを残す)
            res = {"state": "failed", "message": _hide_paths(f"{type(e).__name__}: "
                                                              + (str(e).splitlines() or [""])[0])[:300]}
        res["checked_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        with self.fresh_lock:
            self.fresh, self.fresh_key, self.fresh_at = res, key, time.monotonic()

    def _workspace_info(self) -> dict:
        return {"name": self.workspace.name or str(self.workspace), "path": str(self.workspace)}

    def _status_without_index(self) -> dict:
        act = self.activity()
        return {
            "version": __version__,
            "workspace": self._workspace_info(),
            "config": None,
            "index": None,
            "no_index": True,
            "runtime": True,
            "setup": act["setup"],
            "modes": [],
            "default_mode": "hybrid",
            "top_k": {"default": DEFAULT_TOP_K, "max": MAX_TOP_K},
            "max_query_bytes": _max_query_bytes(),
            "embedding": {"state": "unavailable", "reason": None},
            "auto_update": None,
            "auto_update_text": None,
            "editor": {"available": bool(self.editor), "name": "VS Code" if self.editor else None},
            "build": act["build"],
            "busy": act["busy"],
            "job": act["job"],
            "index_stamp": act["index_stamp"],
            "freshness": act["freshness"],
        }

    def status(self) -> dict:
        self.adopt()
        if self.cfg is None:
            return self._status_without_index()
        self.refresh_config()
        self.retry_warm_up_if_index_changed()
        with self.lock, _index_errors():
            st = self.searcher.status(fallback=False)       # 画面は fallback_files を出さない(全走査を省く)
            info = self.searcher.index_info()
            embedding, reason = self.embedding, self.embedding_reason
            cause = self.embedding_cause if embedding == "unavailable" else None
            stats = st.get("stats") or {}
            if not isinstance(stats, dict) or not isinstance(st.get("sources", []), list):
                raise ValueError("索引の meta の stats・sources の形が違います")
        act = self.activity()
        emb = st.get("embedding") or {}
        return {
            "version": __version__,
            "workspace": self._workspace_info(),
            "config": str(self.cfg.config_path),
            "no_index": False,
            "runtime": True,
            "setup": act["setup"],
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
            "embedding": {"state": embedding, "reason": reason, **({"cause": cause} if cause else {})},
            "auto_update": act["auto_update"],
            "auto_update_text": act["auto_update_text"],
            "editor": {"available": bool(self.editor), "name": "VS Code" if self.editor else None},
            "build": act["build"],
            "busy": act["busy"],
            "job": act["job"],
            "index_stamp": act["index_stamp"],
            "freshness": act["freshness"],
        }

    def folder_choices(self, cfg: Config | None) -> dict:
        """フォルダ選びの候補。{items: [{path, checked, exists, listed}], whole, omitted}。
        items は、作業フォルダの直下のフォルダ(名前の順で MAX_FOLDER_CHOICES 個まで。omitted は出せなかった数)と、
        直下に無い今の source(listed: false)。checked は、今の検索するフォルダ(設定が無ければ、直下のすべて)。
        whole は、作業フォルダ全体(.)が source か(直下にフォルダが無く、設定も無ければ true)。
        ほかの source の中にある source は出さない(親を選べば残る)。無くなった source は、選ばない。"""
        from .cli import _is_inside, _path_key
        from .config import source_root, written_root
        try:
            names = sorted((e.name for e in os.scandir(self.workspace)
                            if not e.name.startswith(".") and e.name.lower() not in SKIP_DIRS and e.is_dir()),
                           key=str.casefold)
        except OSError:
            names = []
        omitted = max(0, len(names) - MAX_FOLDER_CHOICES)
        names = names[:MAX_FOLDER_CHOICES]
        # ~ で始まる名前は、設定に書く形(./~…)で出す(そのまま送り返されても、家のフォルダに読み替えられない)
        items = [{"path": written_root(n), "checked": cfg is None, "exists": True, "listed": True} for n in names]
        key = lambda v: str(v).replace("/", "\\").rstrip("\\").lower()     # noqa: E731
        by_key = {key(i["path"]): i for i in items}
        whole = cfg is None and not names
        if cfg is not None:
            keys = {s.id: _path_key(s.root) for s in cfg.sources}
            for s in cfg.sources:
                if any(o.id != s.id and _is_inside(keys[s.id], keys[o.id]) for o in cfg.sources):
                    continue
                root = source_root(s.root, cfg.workspace)
                exists = s.root.is_dir()
                if root == ".":
                    whole = whole or exists
                    continue
                item = by_key.get(key(root))
                if item is not None:
                    item["checked"] = exists
                else:
                    items.append({"path": root, "checked": exists, "exists": exists, "listed": False})
        return {"items": items, "whole": whole, "omitted": omitted}

    def _embedding_info(self, ecfg) -> tuple[dict | None, str]:
        """設定のモデルの様子(読み込まない。ファイルの有無だけ)と、索引づくりの計算先。"""
        from .embed import MODEL_PRESETS, ModelUnavailable, gpu_provider, model_files, model_folder, resolve_model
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
        return model, provider

    @staticmethod
    def _model_choices() -> tuple[list[dict], dict]:
        """モデルの候補(既定の候補の一覧)と、`model use` で覚えたフォルダ(モデルの名前 → フォルダ)。"""
        from .embed import DEFAULT_MODEL, MODEL_PRESETS, user_model_dirs
        models = []
        for name, p in MODEL_PRESETS.items():
            size = sum(p.files[n][0] for n in (p.onnx_file, p.tokenizer_file) if n in p.files)
            models.append({"name": name, "license": p.license or None, "note": p.note or None,
                           "size_mb": round(size / 1e6), "default": name == DEFAULT_MODEL,
                           "url": "https://huggingface.co/" + p.repo})
        return models, user_model_dirs()

    def _settings_without_index(self) -> dict:
        from . import command_hint
        from .config import EmbeddingConfig, source_root
        from .embed import user_settings_path
        act = self.activity()
        models, remembered = self._model_choices()
        cfg, error = self.preset()
        ecfg = cfg.embedding if cfg is not None else EmbeddingConfig()
        model, provider = self._embedding_info(ecfg)
        preset = None
        if cfg is not None or error:
            preset = {"config": str(self.cf_dir / CONFIG_FILE_NAME), "error": error,
                      "sources": [{"id": s.id, "root": str(s.root), "folder": source_root(s.root, cfg.workspace),
                                   "exists": s.root.is_dir()} for s in (cfg.sources if cfg is not None else [])]}
        return {
            "workspace": self._workspace_info(),
            "config": None,
            "config_kind": None,
            "no_index": True,
            "runtime": True,
            "setup": act["setup"],
            "index": None,
            "index_place": str(self._index_path()),
            "preset": preset,
            "sources": [],
            "folders": self.folder_choices(None),
            "embedding": {"enabled": bool(ecfg.enabled), "device": ecfg.device, "provider": provider,
                          "index_model": None, "index_provider": None,
                          "model": model, "user_settings": str(user_settings_path()),
                          "models": models, "remembered": remembered,
                          "download_command": command_hint("model download")},
            "auto_update": None,
            "auto_update_text": None,
            "build": act["build"],
            "busy": act["busy"],
            "job": act["job"],
        }

    def settings(self) -> dict:
        """設定の表示の中身(読み取りだけ)。索引・検索するフォルダ・埋め込みモデル・自動の更新。
        モデルは読み込まない(ファイルの有無だけを見る)。索引が読めなければ、status と同じ 503。"""
        from . import command_hint
        from .config import source_root
        from .embed import user_settings_path
        st = self.status()
        cfg = self.cfg
        if cfg is None:
            return self._settings_without_index()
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
        model, provider = self._embedding_info(ecfg)
        models, remembered = self._model_choices()
        return {
            "workspace": st["workspace"],
            "config": st["config"],
            "config_kind": "toml" if cfg.config_path.suffix.lower() == ".toml" else "stored",
            "no_index": False,
            "runtime": True,
            "setup": st["setup"],
            "index": dict(st["index"], path=str(self._index_path())),
            "sources": sources,
            "folders": self.folder_choices(cfg),
            "embedding": {"enabled": bool(ecfg.enabled), "device": ecfg.device, "provider": provider,
                          "index_model": st["index"]["embedding_model"],
                          "index_provider": st["index"]["embedding_provider"],
                          "model": model, "user_settings": str(user_settings_path()),
                          "models": models, "remembered": remembered,
                          "download_command": command_hint("model download")},
            "auto_update": st["auto_update"],
            "auto_update_text": st["auto_update_text"],
            "build": st["build"],
            "busy": st["busy"],
            "job": st["job"],
        }

    # ---- 索引づくり(画面のボタンから。決まった操作だけを、切り離したプロセスで流す)
    @staticmethod
    def _folders(body: dict) -> list[str]:
        raw = body.get("folders")
        if not isinstance(raw, list) or not raw or len(raw) > MAX_FOLDERS:
            raise ApiError(400, "bad_request", f"folders は、フォルダの並びです(1〜{MAX_FOLDERS} 個)")
        out: list[str] = []
        for f in raw:
            if not isinstance(f, str) or not f.strip() or any(ord(c) < 32 for c in f):
                raise ApiError(400, "bad_request", "folders の中身は、空でない文字列です")
            _check_text(f, "フォルダ")
            f = f.strip()
            f = "./" + f if f.startswith("-") else f     # オプションと読まれないように
            if f not in out:
                out.append(f)
        if sum(len(f) for f in out) > MAX_FOLDER_CHARS:
            raise ApiError(400, "bad_request", f"フォルダの指定が長すぎます(合わせて {MAX_FOLDER_CHARS:,} 字まで)")
        return out

    def _missing_folder(self, folders: list[str]) -> str | None:
        for f in folders:
            q = Path(f)
            q = q if q.is_absolute() else self.workspace / q
            try:
                found = q.is_dir()
            except (OSError, ValueError):            # パスとして読めない名前
                found = False
            if not found:
                return f
        return None

    def _literal(self, f: str) -> str:
        """~ で始まる名前を、作業フォルダの中の名前として渡す(絶対パスにする)。索引づくりの CLI は、フォルダの
        ~ を家のフォルダに読み替える。画面は、欄に打たれた名前も、作業フォルダから数えて確かめる(_missing_folder)
        ので、0.8.0 までは、確かめたのと違う場所(家のフォルダ全体)が索引に入ることがあった。"""
        return str(self.workspace / f) if f.startswith("~") else f

    def start_index(self, body: object) -> dict:
        """索引づくりを始める。本文は {"action": "create" | "update" | "rebuild" | "folders", "folders"?: [...],
        "dry_run"?: true}。dry_run は、始めずに、何が変わるか(plan)だけを返す。
        {"started": true, "job": {...}} か、{"started": false, "result": "would_start" | "unchanged", "plan": {...}}。"""
        from .cli import _rewritten_config, _sources_plan
        from .config import ConfigError, load_config, source_root
        from .indexjob import ACTIONS, JobBusy, JobError, start
        if not isinstance(body, dict) or body.get("action") not in ACTIONS:
            raise ApiError(400, "bad_request", "本文は {\"action\": \"create\" | \"update\" | \"rebuild\" | "
                                               "\"folders\", ...} の JSON です")
        action = body["action"]
        dry = body.get("dry_run", False)
        if not isinstance(dry, bool):
            raise ApiError(400, "bad_request", "dry_run は、true か false です")
        self.adopt()
        cfg = self.cfg
        plan: dict = {}
        if action == "create":
            if cfg is not None:
                raise ApiError(409, "has_index", "索引は、もうあります。更新か、作り直しを選んでください")
            preset, error = self.preset()
            if error:
                raise ApiError(409, "config_error", f"設定ファイルを読めません: {error}")
            if preset is not None:
                # 設定ファイルがあるときは、その検索するフォルダで作る(フォルダは受け取らない)
                commands = [["index", "--config", str(preset.config_path)]]
                plan = {"add": [{"id": s.id, "root": source_root(s.root, preset.workspace)} for s in preset.sources]}
            else:
                folders = self._folders(body)
                missing = self._missing_folder(folders)
                if missing is not None:
                    raise ApiError(400, "bad_folder", f"フォルダがありません: {_hide_paths(missing)}")
                commands = [["index", "--workspace", str(self.workspace), *map(self._literal, folders)]]
                plan = {"add": [{"id": "", "root": f} for f in folders]}
        else:
            if cfg is None:
                raise ApiError(409, "no_index_yet", "索引がまだありません。先に作ってください")
            try:
                snapshot = bool(self.status()["index"].get("snapshot"))
            except ApiError as e:
                # 索引を読めないときも、すべて作り直すのは通す(読めない索引を直す手として、画面が案内している)。
                # ただし、設定も索引の中にある形(既定)では、CLI も設定を読めずに終わるので、始める前に断る
                if e.code != "no_index" or action != "rebuild":
                    raise
                if Path(cfg.config_path) == Path(cfg.index_path):
                    raise ApiError(409, "index_unreadable", UNREADABLE_TEXT) from None
                snapshot = False
            if snapshot:
                raise ApiError(409, "snapshot", "保存用の索引(スナップショット)は、この画面からは書き直せません")
            config = str(cfg.config_path)
            if action == "update":
                commands = [["index", "--config", config]]
            elif action == "rebuild":
                commands = [["index", "--config", config, "--full"]]
            else:
                folders = self._folders(body)
                try:
                    fresh = load_config(cfg.config_path)
                    try:
                        made = _sources_plan(fresh, folders)
                    except ValueError:               # パスとして読めない名前
                        made = "フォルダの名前を読めません"
                    if isinstance(made, str):
                        raise ApiError(400, "bad_folder", _hide_paths(made))
                    keep, add, remove = made
                    stored = fresh.config_path.suffix.lower() != ".toml"
                    if (add or remove) and not stored:
                        # 設定ファイルを書き換えられる形かを、始める前に確かめる(書かない)
                        old = fresh.config_path.read_bytes()
                        bom = b"\xef\xbb\xbf" if old.startswith(b"\xef\xbb\xbf") else b""
                        _rewritten_config(fresh.config_path, old[len(bom):].decode("utf-8"), keep, add)
                except (ConfigError, OSError, UnicodeDecodeError) as e:
                    raise ApiError(409, "config_error",
                                   _hide_paths((str(e).splitlines() or [""])[0])[:300]) from None
                show = lambda srcs: [{"id": x.id, "root": source_root(x.root, fresh.workspace)}     # noqa: E731
                                     for x in srcs]
                plan = {"keep": show(keep), "add": [{"id": sid, "root": root} for sid, root in add],
                        "remove": show(remove)}
                if not add and not remove:
                    return {"started": False, "result": "unchanged", "plan": plan}
                commands = ([["index", "--config", config, "--reconfigure", *folders]] if stored else
                            [["sources", "--config", config, "--set", *folders, "--json"],
                             ["index", "--config", config]])
        if dry:
            return {"started": False, "result": "would_start", "plan": plan}
        with self.job_lock:
            if self.activity()["busy"]:
                raise ApiError(409, "busy", "いま、索引を書き直しているものがあります。終わってから始めてください")
            try:
                job = start(self.cf_dir, action, commands)
            except JobBusy:                          # 同じ作業フォルダの、ほかの画面から始めたものが走っている
                raise ApiError(409, "busy", "いま、索引を書き直しているものがあります。終わってから始めてください") from None
            except JobError as e:
                sys.stderr.write(f"検索の画面のサーバー: {e}\n")
                raise ApiError(500, "job_failed", _hide_paths(str(e))[:300]) from None
        return {"started": True, "job": _hide_job(job), "plan": plan}

    def stop_index(self) -> dict:
        """この画面から始めた索引づくりを止める。{"stopped": bool}(走っていなければ false)。"""
        from .indexjob import read_job, stop
        with self.job_lock:
            self.stopping = (read_job(self.cf_dir) or {}).get("id")
            done = stop(self.cf_dir, self._building_index_path())
            if not done:
                self.stopping = None
            return {"stopped": done}

    # ---- 用意(setup)とモデル(画面のボタンから。0.7.5 から)
    def start_setup(self, body: object) -> dict:
        """用意をやり直す(GPU と CPU の入れ替えなど)。本文は {"gpu"?: true | false}。
        このサーバーは、用意が作る仮想環境の python で動いているので、自分では流さない。頼みのファイルを書いて、
        入口に起こし直してもらう(用意の前の画面が、頼みを読んで用意を始める)。{"started": false, "restarting": true}。"""
        from .setupjob import write_request
        with self.job_lock:
            act = self.activity()
            gpu = _setup_gpu(body, act["setup"])
            if not os.environ.get(UI_HANDOVER_ENV):
                raise ApiError(409, "not_managed", "この起動の形では、画面から用意はできません。ターミナルで用意をしてください")
            if act["busy"]:
                raise ApiError(409, "busy", "いま、索引を書き直しているものがあります。終わってから始めてください")
            try:
                write_request(gpu)
            except OSError as e:
                raise ApiError(500, "job_failed", f"用意を頼めませんでした: {type(e).__name__}") from None
        self.restart.set()
        return {"started": False, "restarting": True}

    def _embedding_config(self):
        from .config import EmbeddingConfig
        cfg = self.cfg if self.cfg is not None else self.preset()[0]
        return cfg.embedding if cfg is not None else EmbeddingConfig()

    def reload_model(self) -> None:
        """使うモデルが替わったので、設定を読み直して、埋め込みを読み込み直す(索引と合わなければ、そう出る)。"""
        if self.cfg is None:
            return
        from .config import load_config
        with self.lock:
            try:
                fresh = load_config(self.cfg.config_path)
            except Exception:           # 読めなければ、前の設定のまま読み込み直す
                fresh = self.cfg
            self._use(fresh)
        self.start_warm_up()

    def model(self, body: object) -> dict:
        """埋め込みモデルのフォルダを、確かめて覚える・外す(CLI の `model use`・`model forget` と同じ。取得はしない)。
        覚えるのは利用者ごとの設定で、この PC のどの作業フォルダにも効く。
        本文 {"action": "use", "folder": "<フォルダ>", "model"?: "<候補の名前>", "yes"?: true}
             {"action": "forget", "model"?: "<候補の名前>"}
        use は、モデルを読み込んで文を 1 つ埋め込んでみる(数秒)。気になる点があれば、覚えずに
        {"saved": false, "result": "warnings", "notes": [...]} を返す(yes を付けて頼み直すと覚える)。"""
        from dataclasses import replace

        from .config import EmbeddingConfig
        from .embed import (MODEL_PRESETS, ModelNeedsMemory, ModelUnavailable, probe_model_folder, resolve_model,
                            save_user_model_dir)
        if not isinstance(body, dict) or body.get("action") not in ("use", "forget"):
            raise ApiError(400, "bad_request", "本文は {\"action\": \"use\" | \"forget\", ...} の JSON です")
        name = body.get("model") or ""
        if not isinstance(name, str) or (name and name not in MODEL_PRESETS):
            raise ApiError(400, "bad_request", "model は、候補のモデルの名前です")
        # わけの文は、利用者が入れたフォルダのことなので、パスを伏せない(伏せると、何が足りないかが読めなくなる)
        why = lambda e: (str(e).splitlines() or [""])[0][:400]     # noqa: E731
        ecfg = self._embedding_config()
        with self.job_lock:
            if self.activity()["busy"]:
                raise ApiError(409, "busy", "いま、索引を書き直しているものがあります。終わってから替えてください")
            if body["action"] == "forget":
                try:
                    spec = resolve_model(replace(ecfg, model=name or ecfg.model, model_dir="", onnx_file=""))
                    written = save_user_model_dir(spec.name, None) if spec.model_dir_source == "user" else None
                except ModelUnavailable as e:
                    raise ApiError(409, "model_error", why(e)) from None
                self.reload_model()
                return {"forgotten": written is not None, "name": spec.name}
            folder = body.get("folder")
            if (not isinstance(folder, str) or not folder.strip() or len(folder) > MAX_MODEL_FOLDER_CHARS
                    or any(ord(ch) < 32 for ch in folder)):
                raise ApiError(400, "bad_request", "folder は、モデルのフォルダのパスです")
            _check_text(folder, "フォルダ")
            given = Path(folder.strip().strip('"').strip("'")).expanduser()
            if not given.is_absolute():
                given = self.workspace / given          # 相対のパスは、作業フォルダから数える
            try:
                spec, located, onnx, dim, notes = probe_model_folder(ecfg, str(given), model=name)
            except ModelNeedsMemory as e:
                raise ApiError(503, "model_memory", why(e)) from None
            except ModelUnavailable as e:
                raise ApiError(400, "model_error", why(e)) from None
            except Exception as e:      # 読み込みの思わぬ誤り(壊れたファイルなど)も、わけを返す
                raise ApiError(400, "model_error", f"モデルを読み込めませんでした: {type(e).__name__}") from None
            notes = [str(n)[:400] for n in notes]
            if notes and body.get("yes") is not True:
                return {"saved": False, "result": "warnings", "name": spec.name, "notes": notes}
            try:
                before = resolve_model(EmbeddingConfig()).name
            except ModelUnavailable:
                before = ""
            try:
                save_user_model_dir(spec.name, str(located.folder), onnx)
            except ModelUnavailable as e:
                raise ApiError(409, "model_error", why(e)) from None
            try:
                after = resolve_model(EmbeddingConfig()).name
            except ModelUnavailable:
                after = before
            if ecfg.model_dir:
                notes.append("この作業フォルダの設定ファイルの [embedding] model_dir が、先に使われます。"
                             "このフォルダをここで使うときは、その行を消してください")
            if ecfg.model and ecfg.model != spec.name:
                notes.append(f"この作業フォルダの設定の [embedding] model は {ecfg.model} です。ここでは、そちらを使います")
            self.reload_model()
            return {"saved": True, "name": spec.name, "folder": str(located.folder), "dim": dim or None,
                    "notes": notes, "default_changed": bool(before and after != before)}

    def search(self, params: dict[str, list[str]]) -> dict:
        from .search import NO_MEMORY, RERANK_NO_MEMORY, RERANK_SKIPPED, UnknownSourceError
        self.adopt()
        if self.cfg is None:
            raise ApiError(409, "no_index_yet", "索引がまだありません。設定の表示で作れます")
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
            short = any(NO_MEMORY in n for n in resp.notes)
            fallback = {"from": resp.requested_mode, "to": resp.mode, "reason": "memory" if short else "unavailable"}
        out = resp.to_dict()
        for p in out["passages"]:
            p["source"] = p["source_id"]
            p["stale"] = bool(p.get("stale"))
            p["missing"] = bool(p.get("missing"))
        out["roots"] = {sid: self.searcher._root(sid, meta) for sid in dict.fromkeys(
            p["source_id"] for p in out["passages"])}
        out["embedding"] = embedding
        out["fallback"] = fallback
        skipped = next((n for n in resp.notes if n.startswith(RERANK_SKIPPED)), None)
        out["rerank_skipped"] = None if skipped is None else "memory" if RERANK_NO_MEMORY in skipped else "unavailable"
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
        if self.cfg is None:
            raise ApiError(409, "no_index_yet", "索引がまだありません。設定の表示で作れます")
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


class BareState:
    """用意(setup)が済んでいない PC での、画面の API の中身(0.7.5 から)。索引は開かず、標準ライブラリだけで動く。
    できるのは、用意の様子を出すことと、用意を始めること(setupjob)。用意が済んだら、poll が真を返し、サーバーは
    UI_RESTART で終わる(入口が、仮想環境の python で起こし直す。画面は開いたままでよい)。"""

    def __init__(self, workspace: Path, reason: str):
        self.workspace = Path(workspace)
        self.reason = reason or "not_set_up"
        self.job_lock = threading.Lock()
        self.restart = threading.Event()
        # 用意が済んでいるように見えても、用意が終わるまでは起こし直さない(やり直しを頼まれた・入れたものを読めない)
        self.hold = self.reason in BARE_HOLD
        self.watching: str | None = None            # この画面が見ている用意の id

    def begin(self) -> None:
        """起動のとき: 用意のやり直しを頼まれていれば(頼みのファイル)、すぐ始める。"""
        from .indexjob import JobBusy, JobError
        from .setupjob import read_job, start, take_request, write_failed
        want = take_request()
        if want is None:
            if self.reason == "requested":
                self.hold = False                   # 頼みが読めなかった。そのまま、元のサーバーに戻る
            return
        try:
            self.watching = start(want["gpu"]).get("id")
        except JobBusy:
            # ほかの画面から始めた用意が、もう走っている。その様子には触れず(「失敗」と書かない)、それが終わるのを
            # 待つ(hold はそのまま。書き直している最中の仮想環境で、起こし直さない)
            job = read_job()
            self.watching = (job or {}).get("id")
            if self.watching is None:
                self.hold = False
        except JobError as e:
            sys.stderr.write(f"検索の画面のサーバー: {e}\n")
            write_failed(want["gpu"], str(e))
            self.hold = False

    def poll(self) -> bool:
        """起こし直してよいか(用意が済んでいて、動いている用意が無い)。"""
        from .setupjob import read_job, ready
        job = read_job()
        if job and job.get("state") == "running":
            self.watching = job.get("id")
            return False
        if self.hold:
            if self.watching is None:
                return False
            self.hold = False
        return ready()

    def _setup(self) -> dict | None:
        info = _setup_info("runtime")
        if info is not None:
            if info["ready"]:                       # 済んでいるように見えるが、まだ使えない(self.reason のわけ)
                info["reason"] = self.reason
            info["ready"] = False
        return info

    def _workspace_info(self) -> dict:
        return {"name": self.workspace.name or str(self.workspace), "path": str(self.workspace)}

    def activity(self) -> dict:
        setup = self._setup()
        return {"busy": bool(setup and (setup.get("job") or {}).get("state") == "running"), "setup": setup,
                "runtime": False, "auto_update": None, "auto_update_text": None, "build": None, "job": None, "index_stamp": "",
                "freshness": None}

    def status(self) -> dict:
        act = self.activity()
        return {
            "version": __version__, "workspace": self._workspace_info(), "config": None, "index": None,
            "no_index": True, "runtime": False, "setup": act["setup"], "modes": [], "default_mode": "hybrid",
            "top_k": {"default": DEFAULT_TOP_K, "max": MAX_TOP_K}, "max_query_bytes": DEFAULT_MAX_QUERY_BYTES,
            "embedding": {"state": "unavailable", "reason": None}, "auto_update": None, "auto_update_text": None,
            "editor": {"available": False, "name": None}, "build": None, "busy": act["busy"], "job": None,
            "index_stamp": "",
            "freshness": None,
        }

    def settings(self) -> dict:
        act = self.activity()
        return {"workspace": self._workspace_info(), "config": None, "config_kind": None, "no_index": True,
                "runtime": False, "setup": act["setup"], "index": None, "sources": [], "embedding": None,
                "auto_update": None, "auto_update_text": None, "build": None, "busy": act["busy"], "job": None}

    def start_setup(self, body: object) -> dict:
        """用意を始める。本文は {"gpu"?: true | false}。{"started": true, "job": {...}}。"""
        from .indexjob import JobBusy, JobError
        from .setupjob import start
        with self.job_lock:
            gpu = _setup_gpu(body, self._setup())
            if self.poll():                          # 用意が済んだところ。すぐ、検索のサーバーに入れ替わる
                raise ApiError(409, "restarting", "用意は済みました。画面が切り替わるまで、少し待ってください")
            try:
                job = start(gpu)
            except JobBusy:                          # ほかの画面から始めた用意が、ちょうど走り出した
                raise ApiError(409, "setup_busy", "いま、用意が動いています。終わってから始めてください") from None
            except JobError as e:
                sys.stderr.write(f"検索の画面のサーバー: {e}\n")
                raise ApiError(500, "job_failed", _hide_paths(str(e))[:300]) from None
            self.watching = job.get("id")
        return {"started": True, "job": _hide_job(job)}

    def _not_set_up(self, *_args):
        raise ApiError(409, "not_set_up", "この PC の用意(setup)が済んでいません。設定の表示で用意をしてください")

    search = open_in_editor = start_index = stop_index = model = _not_set_up


# ---- HTTP

class UiServer(ThreadingHTTPServer):
    daemon_threads = True
    # SO_REUSEADDR。POSIX では、いつも付ける: 起こし直した側(前のサーバーの番号を使う)は、前のつながりが
    # 残っていても待ち受けられる。ただし Linux は、前のサーバーの側にも付いていないと断る(0.7.5 は、起こし直した
    # 側にだけ付けていて、用意のあとの起こし直しが「Address already in use」で失敗した。0.8.0 で直した)。
    # POSIX のこの設定は、待ち受けている番号をほかのプロセスに取らせない。
    # Windows では付けない(付けると、ほかのプロセスが同じ番号を横取りできる。付けなくても起こし直せる)
    allow_reuse_address = os.name != "nt"

    def __init__(self, state: UiState | BareState, port: int = 0, ui_dir: Path = UI_DIR, token: str | None = None):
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
    _body_read = False      # いまの要求の本文を、もう読んだ(読みはじめた)か

    def parse_request(self):
        self._body_read = False         # 同じつながりの、前の要求のものを引き継がない
        return super().parse_request()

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
        if status != 200:
            self._skip_body()

    def _content_length(self) -> int:
        """本文の長さ。無いか、数でなければ -1。"""
        headers = getattr(self, "headers", None)    # 要求行を読めなかったときは、まだ無い
        try:
            return int((headers.get("Content-Length") if headers else None) or "-1")
        except ValueError:
            return -1

    def _skip_body(self):
        """本文を読まずに断ったとき、つながりを閉じる前に読み捨てる。

        読んでいない本文が残ったまま閉じると、TCP は RST を送る。Windows の相手は、届いていた返事ごと捨てて
        しまい、断られたわけの代わりに ConnectionAbortedError(WinError 10053)を受け取る。相手を待ち続けない
        ように、大きさと時間に上限を付ける。長さが分からない本文と、上限を超える本文は、読まずに閉じる。"""
        left = self._content_length()
        if self._body_read or not 0 < left <= MAX_SKIP_BODY:
            return
        self._body_read = True
        deadline = time.monotonic() + SKIP_SECONDS
        try:
            while left > 0 and (wait := deadline - time.monotonic()) > 0:
                self.connection.settimeout(wait)
                got = self.rfile.read1(min(left, 8192))
                if not got:                         # 相手が、途中で送り終えた
                    return
                left -= len(got)
        except OSError:                             # 時間切れか、相手が先に切った。返事は、もう送ってある
            pass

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
        # UTF-8 にできない文字(名前やパスの、対になっていないサロゲート)は、JSON の \uXXXX にして返す。
        # 文字列の中にしか出ないので JSON として正しく、画面が送り返しても同じ文字に戻る
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8", "backslashreplace")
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

    def _from_this_page(self) -> bool:
        # ブラウザーは、ページの中からの POST に Origin を付ける(新しいものは Sec-Fetch-Site: same-origin も)。
        # ほかの origin は _guard が断っているので、ここでは「どちらかがある」ことを確かめる
        if (self.headers.get("Sec-Fetch-Site") or "").lower() == "same-origin":
            return True
        return self.headers.get("Origin") in self.server.origins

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
                self._error(_unexpected(e))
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
        name = self.server.state._workspace_info()["name"]
        # 名前に UTF-8 にできない文字(対になっていないサロゲートなど)があっても、「?」に替えてページは返す
        body = body.replace(WS_PLACEHOLDER, html.escape(name, quote=False).encode("utf-8", "replace"))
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
        state = self.server.state
        routes = {"/api/open": (MAX_OPEN_BODY, state.open_in_editor),
                  "/api/index": (MAX_INDEX_BODY, state.start_index),
                  "/api/index/stop": (MAX_OPEN_BODY, lambda _body: state.stop_index()),
                  "/api/setup": (MAX_OPEN_BODY, state.start_setup),
                  "/api/model": (MAX_INDEX_BODY, state.model)}
        if url.path not in routes:
            self._error(ApiError(404, "not_found", "知らない API です"))
            return
        limit, handle = routes[url.path]
        # 索引・用意・モデルの設定を書き換える要求は、この画面の中から来たものだけを受ける(Origin か
        # Sec-Fetch-Site が要る。合言葉だけでは受けない)
        if url.path != "/api/open" and not self._from_this_page():
            self._error(ApiError(403, "not_from_page", "この画面の中からの要求だけを受けます"))
            return
        try:
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                raise ApiError(415, "bad_content_type", "Content-Type は application/json です")
            length = self._content_length()
            if length < 0:
                raise ApiError(400, "bad_request", "Content-Length が要ります")
            if length > limit:
                self.close_connection = True       # 読まない本文が残るので、つながりは閉じる
                raise ApiError(413, "too_large", f"本文が大きすぎます({limit:,} バイトまで)")
            self._body_read = True
            raw = self.rfile.read(length)
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                raise ApiError(400, "bad_request", "本文が JSON ではありません") from None
            self._json(200, handle(body))
        except ApiError as e:
            self._error(e)                         # 200 のほかは、つながりを閉じる(_send)
        except Exception as e:
            self._error(_unexpected(e))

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


def _given_token() -> str | None:
    """入口が環境変数で渡した合言葉(形が合うものだけ)。無ければ None(自分で作る)。"""
    token = os.environ.get(UI_TOKEN_ENV) or ""
    return token if re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token) else None


def _bind(state, port: int, token: str | None, restarted: bool) -> UiServer:
    """待ち受ける。起こし直されたときは、前のサーバーが番号を手放すまで、少しの間 試し直す。"""
    deadline = time.monotonic() + (BIND_RETRY_SECONDS if restarted and port else 0)
    while True:
        try:
            return UiServer(state, port=port, token=token)
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)


def _write_handover(port: int) -> None:
    """待ち受けた番号を、入口に知らせる(起こし直すときに、同じ番号を渡してもらう)。"""
    path = os.environ.get(UI_HANDOVER_ENV)
    if not path:
        return
    try:
        Path(path).write_text(json.dumps({"port": port}), encoding="utf-8")
    except OSError:
        pass


def run(cfg: Config | None, *, port: int = 0, as_json: bool = False, open_browser: bool = True,
        idle_minutes: float = IDLE_MINUTES, parent_pid: int | None = None, out=None,
        poll_seconds: float = POLL_SECONDS, workspace: Path | None = None, bare: str | None = None) -> int:
    """サーバーを動かし、終わる条件(使われない時間・親のプロセス・Ctrl+C)まで待つ。終わったら 0。
    cfg が None なら、索引がまだ無い作業フォルダ(workspace)で開く。
    bare(わけの名前)があれば、用意の前の画面として動かす(BareState)。用意が済んだら UI_RESTART で終わる。
    用意が済んでいる画面から用意をやり直すとき(UiState.start_setup)も、UI_RESTART で終わる。"""
    from .sysinfo import pid_alive, process_start_id
    out = out or sys.stdout
    # 親の pid が、親が終わった後に別のプロセスに使い回されても取り違えないように、起動の識別子も合わせて見る
    parent_started = process_start_id(parent_pid) if parent_pid is not None else None
    restarted = os.environ.get(UI_RESTARTED_ENV) == "1"
    if bare:
        state: UiState | BareState = BareState(workspace or Path.cwd(), bare)
    else:
        state = UiState(cfg, workspace=workspace)
        state.check_index()
    server = _bind(state, port, _given_token(), restarted)
    _write_handover(server.port)
    if bare:
        state.begin()
    elif cfg is not None:
        state.start_warm_up()
    th = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.5}, name="cf-ui-http", daemon=True)
    th.start()
    code = 0
    try:
        if restarted:
            pass                # 同じ URL で起こし直した。用意ができた知らせは、前のサーバーが出している
        elif as_json:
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
            if state.restart.wait(min(poll_seconds, idle) if idle > 0 else poll_seconds):
                time.sleep(0.3)             # 頼みへの答えを、送り終えてから終わる
                code = UI_RESTART
                break
            if bare and state.poll():
                code = UI_RESTART
                break
            if idle > 0 and time.monotonic() - server.last_seen >= idle:
                break
            if parent_pid is not None and parent_gone(parent_pid, parent_started, pid_alive, process_start_id):
                break
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
    return code
