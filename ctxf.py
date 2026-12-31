"""context-foundation の入口(標準ライブラリだけで動く)。

  python -I ctxf.py setup                初回の用意: 依存の入った仮想環境(埋め込みモデルは入れない。有無だけを出す)
  python -I ctxf.py search "<質問>"      検索(init / index / status などのコマンドも同じ形で渡す)
  python -I ctxf.py session-hint         Copilot の sessionStart の hook 用(標準入力に JSON。索引の差分更新も裏で始める)
  python -I ctxf.py path-hint            Copilot の postToolUse の hook 用(道具が触れた別のフォルダに索引があれば知らせる)
  python -I ctxf.py auto-index-start <作業フォルダ>  Copilot CLI の拡張用(起動したときに、同じ差分更新を裏で始める)
  python -I ctxf.py where                使う python と置き場、モデル、索引を出す(うまく動かないときの確認)

埋め込みモデル(Hugging Face の OSS)は、setup では取得しない。使ってよいかは利用者の環境(ライセンス・利用の条件・
ネットワーク)で確かめる必要があるので、setup は「インストールされていません」と入手先を出すだけに
する。取得は、利用者が確かめたうえで `model download` を自分で実行する。pip の依存は setup が入れる。

Python の依存(約 200 MB)は、次のどちらかに置く。プラグインの中には置かない(プラグインを更新しても、
依存が変わらなければ作り直さないため。プラグインのフォルダは、更新のたびに置き換わる)。

  1. この入口の隣の .venv            リポジトリを取得して使う人(setup.bat が作る)
  2. 利用者ごとの置き場の runtime      プラグインとして入れた人(`ctxf.py setup` が作る)。
                                        %LOCALAPPDATA%\\context-foundation\\runtime(環境変数 CF_HOME で変えられる)

パッケージのソースは、この入口の隣の src から読む(プラグインを更新すると、そのまま新しいソースで動く)。
2 の仮想環境は、作ったときの依存の一覧(pyproject.toml の dependencies)を覚えておき、一覧が変わったら
「もう一度 setup を」と知らせる。環境変数 CF_PYTHON で、使う python を差し替えられる。
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time

# 動作の記録を外へ送る部品を止める(中身と理由は src/context_foundation/__init__.py の NO_TELEMETRY。同じにする)。
# パッケージを読まずに onnxruntime を確かめる子のプロセス(IMPORT_CHECK・GPU_CHECK)にも引き継ぐ
NO_TELEMETRY = {"ORT_DISABLE_TELEMETRY": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
os.environ.update(NO_TELEMETRY)
# numpy が読み込みだけで取るメモリを減らす(わけは、同じファイルの NUMPY_THREADS。同じにする)
NUMPY_THREADS = {"OPENBLAS_DEFAULT_NUM_THREADS": "1"}
for _name, _value in NUMPY_THREADS.items():
    os.environ.setdefault(_name, _value)

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "src")
PYPROJECT = os.path.join(HERE, "pyproject.toml")
MIN_PYTHON = (3, 11)
# 確かめた最も新しい版。3.15 には onnxruntime の配布物(wheel)がまだ無く、pip が入れられない。
# onnxruntime が出したら、CI の版の並び(.github/workflows/ci.yml)と pyproject の requires-python と一緒に上げる
MAX_PYTHON = (3, 14)
SETUP_SIZE_NOTE = "about 200 MB of Python packages from PyPI"


def data_home():
    env = os.environ.get("CF_HOME")
    if env:
        return env
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return os.path.join(os.environ["LOCALAPPDATA"], "context-foundation")
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "context-foundation")


def runtime_dir():
    return os.path.join(data_home(), "runtime")


def _venv_python(venv):
    for rel in (os.path.join("Scripts", "python.exe"), os.path.join("bin", "python")):
        p = os.path.join(venv, rel)
        if os.path.isfile(p):
            return p
    return None


def dependencies():
    """pyproject.toml の [project] dependencies(依存の一覧)。読めなければ None。"""
    try:
        import tomllib
    except ImportError:          # Python 3.10 以前: この入口だけは動かせるよう、配列を簡単に読む
        try:
            with open(PYPROJECT, encoding="utf-8") as f:
                text = f.read()
        except OSError:
            return None
        m = re.search(r"^dependencies\s*=\s*\[(.*?)^\]", text, re.S | re.M)
        return re.findall(r'"([^"]+)"', re.sub(r"#[^\n]*", "", m.group(1))) if m else None
    try:
        with open(PYPROJECT, "rb") as f:
            return list(tomllib.load(f)["project"]["dependencies"])
    except (OSError, KeyError, ValueError):
        return None


def deps_hash(deps):
    return hashlib.sha256(json.dumps(sorted(deps), ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _stamp_path():
    return os.path.join(runtime_dir(), "deps.json")


def _read_stamp():
    try:
        with open(_stamp_path(), encoding="utf-8") as f:
            stamp = json.load(f)
    except (OSError, ValueError):
        return {}
    return stamp if isinstance(stamp, dict) else {}       # 形の違うものは、無いのと同じ(用意をやり直せば直る)


def _base_python_missing(venv):
    """仮想環境を作った python(pyvenv.cfg の home)が、もう無いか(別の版に置き換わったときも含む)。読めない・
    書き方が違うときは False(今までどおり使えるものとして扱う)。プロセスは起こさない(hook を遅くしないため)。"""
    try:
        with open(os.path.join(venv, "pyvenv.cfg"), encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return False
    cfg = {}
    for line in lines:
        key, sep, value = line.partition("=")
        if sep:
            cfg.setdefault(key.strip().lower(), value.strip())
    home = cfg.get("home")
    if not home:
        return False
    if not os.path.isdir(home):
        return True
    if os.name != "nt":
        # 仮想環境の bin/python は元の python へのリンクなので、元が消えればリンクの先が無くなる(_venv_python が
        # 見つけない)。OS の更新で python3 が別の版(3.12 から 3.13 など)を指すようになると、リンクは切れないが、
        # 仮想環境の lib/python3.12 は読まれない。リンクの先の名前に版があれば、作ったときの版と比べる
        return _venv_version_changed(venv, cfg.get("version") or cfg.get("version_info") or "")
    if os.path.isfile(os.path.join(home, "python.exe")):
        return False
    try:                          # 中を読めないフォルダ(Microsoft Store の Python など)は、あるものとみなす
        names = os.listdir(home)
    except OSError:
        return False
    return "python.exe" not in (n.lower() for n in names)


def _venv_version_changed(venv, version):
    """Windows 以外: 仮想環境の bin/python のリンクの先(python3.13 など)の版が、pyvenv.cfg の版(3.12.3)と違うか。
    どちらかの版が分からなければ False。"""
    made = re.match(r"(\d+)\.(\d+)", version)
    real = re.fullmatch(r"python(\d+)\.(\d+)", os.path.basename(os.path.realpath(os.path.join(venv, "bin", "python"))))
    return bool(made and real) and made.groups() != real.groups()


LOCAL_VENV = "local .venv"
PYTHON_LOST = "set up with a Python that is no longer installed"
# 子(--run)が、要るパッケージを読めずに終わったときの終了コード(仮想環境の python が別の版に替わったときなど)
VENV_IMPORT_FAILED = 104
PACKAGES_LOST = "set up in a virtual environment whose packages can no longer be loaded (its Python was replaced)"


def find_python():
    """(python のパス, どこのものか, 理由)。使える python が無ければ、パスは None で、理由に次にすべきことを入れる。
    隣の .venv が壊れているときは、どこのものかを "local .venv" にして返す(直すコマンドが違うため)。"""
    env = os.environ.get("CF_PYTHON")
    if env:
        return env, "CF_PYTHON", ""
    local_venv = os.path.join(HERE, ".venv")
    local = _venv_python(local_venv)
    if local:
        # 隣の .venv が壊れていても、利用者ごとの置き場へは落ちない(直すのは setup.bat。文面もそれを案内する)
        if _base_python_missing(local_venv):
            return None, LOCAL_VENV, PYTHON_LOST
        return local, LOCAL_VENV, ""
    venv = os.path.join(runtime_dir(), "venv")
    py = _venv_python(venv)
    if py is None:
        return None, "", "not set up"
    if _base_python_missing(venv):
        return None, "", PYTHON_LOST
    stamp = _read_stamp()
    if not stamp.get("deps_hash"):
        return None, "", "not set up completely (the last setup did not finish)"
    deps = dependencies()
    if deps is None or stamp["deps_hash"] != deps_hash(deps):
        return None, "", "set up for an older version (its dependencies changed)"
    return py, "runtime", ""


def entry_command():
    """この入口の呼び方。子のプロセスには環境変数 CF_ENTRY で渡し、文面が案内するコマンドに使う
    (`ctxf` は PATH に無く、プラグインの置き場の仮想環境には入っていないため)。"""
    return 'python -I "' + os.path.join(HERE, "ctxf.py") + '"'


def setup_command():
    return entry_command() + " setup"


def repair_command(kind=""):
    """用意をやり直すコマンド。隣の .venv(リポジトリを取得した人)は setup.bat で作り直す(`ctxf.py setup` は
    利用者ごとの置き場に作るだけで、隣の .venv が先に選ばれ続けるため)。"""
    if kind != LOCAL_VENV:
        return setup_command()
    if os.name == "nt":
        return '"' + os.path.join(HERE, "setup.bat") + '"'
    return 'cd "' + HERE + '" && python3 -m venv --clear .venv && .venv/bin/python -m pip install -e .'


NEW_SESSION_NOTE = ("A Copilot session that is already running does not get the search tool after setup: "
                    "start a new session (until then, `ctxf.py search` in the shell works).")
# setup の終わりに出す(setup の文面は日本語。上の NEW_SESSION_NOTE は、エージェント向けの英語の文に入る)
SETUP_NEW_SESSION_NOTE = ("動いている Copilot のセッションには、setup の後も検索の道具が出ません。新しいセッションを"
                          "始めてください(それまでは、シェルの ctxf.py search が使えます)。")
# Copilot の拡張の /context-find(利用者が打つ)。用意がまだなら、検索の画面が「設定」の表示で開き、そこから用意を
# 始められる(モデルを呼ばない)。隣の .venv のときは直らないので、そのときは書かない
PAGE_SETUP_NOTE = ("In Copilot with extensions on, the user can instead type /context-find and start the same "
                   "setup from the page it opens, without the agent.")
# 隣の .venv が壊れているときは、シェルの検索も同じ python で動くので、勧めない
LOCAL_VENV_NEW_SESSION_NOTE = ("A Copilot session that is already running does not get the search tool after setup: "
                               "start a new session.")


def not_ready_message(reason, kind=""):
    return ("context-foundation is " + reason + " on this PC. Search with grep meanwhile. To set it up, ask the user "
            "first (it downloads " + SETUP_SIZE_NOTE + " and takes a few minutes), then run: " + repair_command(kind)
            + "\n"
            + (LOCAL_VENV_NEW_SESSION_NOTE if kind == LOCAL_VENV else PAGE_SETUP_NOTE + " " + NEW_SESSION_NOTE) + "\n")


# 索引が無いときに、エージェントへの文の終わりに付ける(src/context_foundation/config.py の NO_INDEX_ADVICE と同じ文)
NO_INDEX_ADVICE = ("Search with grep as usual. Do not build an index, and do not suggest building one, unless the "
                   "user asks for it.")


def no_index_for_agent(argv):
    """用意(setup)が済んでいない PC で、エージェントが、索引の無い作業フォルダから search・status を呼んだときの文。
    索引は利用者が自分で作ると決めたときだけのもの。無いところでは、用意も索引づくりも促さない。ほかのとき(索引が
    ある・索引を名指しした・人が端末で打った)は None(用意のしかたを知らせる)。"""
    if argv[:1] not in (["search"], ["status"]) or os.environ.get("CF_CONFIG"):
        return None
    if any(a == "--config" or a.startswith("--config=") for a in argv[1:]):
        return None
    fmt = next((a[len("--format="):] for a in argv[1:] if a.startswith("--format=")), None)
    if fmt is None and "--format" in argv[1:-1]:
        fmt = argv[argv.index("--format") + 1]
    if fmt != "agent" and (fmt is not None or sys.stdout.isatty()):
        return None
    if find_index(os.getcwd()) is not None:
        return None
    return ("No context-foundation index: no .cf" + os.sep + "index.db in " + os.getcwd() + " or above it. "
            + NO_INDEX_ADVICE + "\n")


# プラグインに skill は入れない(0.8.12 から)。skill の一覧は、どの作業フォルダでもモデルに送られ、索引の無いところ
# でも読まれて、索引づくりの話になっていたため。MCP の道具が使えないときの検索は、コマンドそのものを、索引のある
# ところでだけ出すこの 1 文に書く
def shell_search():
    """シェルで検索するコマンド。入口のパスに、シェルが別の意味に読む文字があれば、コマンドの形では書かない。"""
    entry = os.path.join(HERE, "ctxf.py")
    if _HINT_COMMAND_SAFE_RE.fullmatch(entry):
        return 'python -I "' + entry + '" search --format agent "<question>"'
    return "the `search` command of ctxf.py in this plugin's folder"


SESSION_HINT = (
    "This workspace has a context-foundation index (.cf folder: the code and design docs, searchable by meaning "
    "and keywords). When you need to find where something is implemented or documented and do not know its exact "
    "name or file, search the index before grepping. For a known identifier, grep as usual. To search it, run")
# MCP サーバーも入っているとき(プラグインと一緒に入る)の 1 文。検索の道具を、grep より先に呼ぶように促す。
# grep を先にするのは、質問の文が関数・クラス・マクロを名指ししているときだけ、と書く。「名前を知っているなら
# grep」とは書かない: 公開のコードでは、モデルが名前を覚えているつもりで grep から始め、検索を 1 回も
# 使わなかった(docs/benchmarks.md)。検索は keyword も見るので、識別子でも引ける
SESSION_HINT_MCP = (
    "This workspace has a context-foundation index (.cf folder: the code and design docs, searchable by meaning "
    "and keywords). If the question already names the exact function, class or macro, grep that name first. "
    "Otherwise, to find where something is implemented or documented, call the context-foundation-search tool "
    "first, before grepping: describe what the code does in English, add identifiers you expect, and keep the "
    "user's own terms when they are not English. One call returns ranked passages with source:path:start-end and "
    "their text: use them to find the right place, not as the whole answer. Before answering, cover related code "
    "(the other variant, the caller, the next step): each top passage lists the other names in its file ('same "
    "file also has'); open the relevant ones, and grep only for what they do not cover. If that tool is not "
    "available, run")
SESSION_HINT_SHELL_END = " in the shell, as a command of its own."


def session_hint_not_ready(reason, kind=""):
    """索引はあるが、検索の道具が使えないときの 1 文。理由(find_python の理由)をそのまま入れる。隣の .venv が
    壊れているときは、シェルの検索も同じ python で動くので使えない。直すコマンド(setup.bat)を書く。"""
    if kind == LOCAL_VENV:
        return ("This workspace has a context-foundation index (.cf folder), but the search tool is " + reason +
                " on this PC. Search with grep meanwhile. To repair it, ask the user to run " + repair_command(kind) +
                "; after that, the search tool appears in a new session.")
    return ("This workspace has a context-foundation index (.cf folder), but the search tool is " + reason +
            " on this PC. Search with grep meanwhile. If you need to find code or docs without knowing their names, ask "
            "the user whether to set it up (it downloads " + SETUP_SIZE_NOTE + " and takes a few minutes); if they agree, "
            "run " + repair_command(kind) + " in the shell. " + PAGE_SETUP_NOTE + " After setup, the search tool appears "
            "in a new session.")


def find_index(cwd, max_depth=None):
    """cwd かその親にある索引(.cf/index.db)のパス。無ければ None。リンクは解決せず、字面のまま親へたどる。
    max_depth を渡すと、cwd を含めてその数のフォルダまでしか見ない。"""
    d = os.path.abspath(cwd) if isinstance(cwd, str) and cwd else None
    depth = 0
    while d:
        if max_depth is not None and depth >= max_depth:
            return None
        depth += 1
        path = os.path.join(d, ".cf", "index.db")
        if os.path.isfile(path):
            return path
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent
    return None


INDEX_AGE_ENV = "CF_INDEX_AGE_WARN_DAYS"
INDEX_AGE_DEFAULT_DAYS = 7


def index_age_note(path, now=None):
    """索引が作ってから INDEX_AGE_DEFAULT_DAYS 日(環境変数 CF_INDEX_AGE_WARN_DAYS。0 で出さない)以上たって
    いれば、そのことの 1 文。そうでなければ空。古さは索引のファイルの更新日時で見る(作り直しはファイルを置き
    換えるので、作った時刻になる)。ソースが変わったかは見ない(フォルダを歩くと、セッションの始まりが遅くなる
    ため)。sqlite も開かない(Windows で、作り直しの置き換えを妨げないため)。何が起きても空を返す。"""
    try:
        try:
            limit = int(os.environ.get(INDEX_AGE_ENV, "").strip())
        except ValueError:                             # 無い・読めない値は既定の日数
            limit = INDEX_AGE_DEFAULT_DAYS
        if limit <= 0:
            return ""
        days = int(((time.time() if now is None else now) - os.stat(path).st_mtime) // 86400)
        if days < limit:
            return ""
        return (" Note: this index was built %d day%s ago. Files added since then do not appear in search results, "
                "so for recently added code, grep as well, and tell the user once that rebuilding the index "
                "(the Settings view of /context-find in Copilot, or `ctxf.py index`) brings it up to date." % (days, "" if days == 1 else "s"))
    except (OSError, ValueError, OverflowError):
        return ""


def session_hint(mcp=False):
    """Copilot の sessionStart の hook から呼ばれる。索引のある作業フォルダでだけ、検索の使いどころと、
    シェルで検索するコマンドを知らせる(道具を置くだけでは、grep から始めるモデルがあるため)。索引が無ければ何も足さない。
    mcp が真なら(`session-hint --mcp`。MCP サーバーも入れているとき)、検索の道具を先に呼ぶように促す。
    用意ができていれば、索引の差分更新を切り離したプロセスで始める(_start_auto_index。待たない)。
    仮想環境の python で動かすのは、その切り離したプロセスだけ(セッションの始まりを遅くしないため)。
    何が起きても 0 で終わる。"""
    try:
        raw = sys.stdin.buffer.read() if sys.stdin is not None else b""
        try:
            data = json.loads(raw.decode("utf-8", "replace") or "{}")
        except ValueError:
            data = {}
        cwd = data.get("cwd") if isinstance(data, dict) else None
        index = find_index(cwd or os.getcwd())
        if index is not None:
            py, kind, reason = find_python()
            # 自動の更新が有効なら、索引は今から更新される(変わったファイルが無ければ書き直さないので、更新日時の
            # 古さは、古い索引とは限らない)。古さの知らせは、自動の更新が無効のときだけ
            age = "" if _auto_update_config(index) else index_age_note(index)
            hint = ((SESSION_HINT_MCP if mcp else SESSION_HINT) + " " + shell_search() + SESSION_HINT_SHELL_END + age
                    if py is not None
                    else session_hint_not_ready(reason, kind))
            sys.stdout.write(json.dumps({"additionalContext": hint}))
            sys.stdout.flush()
            if py is not None:
                _start_auto_index(index, py)
    except BaseException:        # hook はセッションを止めない
        pass
    return 0


# セッションの始まりの差分更新(0.4.6 から)。名前と決まりは src/context_foundation/autoindex.py と同じ
def auto_index_start(argv):
    """Copilot CLI の拡張が、拡張を起動したときに呼ぶ(`auto-index-start <作業フォルダ>`。0.5.2 から)。
    対話の画面の Copilot CLI は、sessionStart の hook を最初の依頼を送ったときに動かすので、それより先に、hook と
    同じ差分更新を切り離して始める(_start_auto_index。同じロックを使うので、後から hook が動いても 2 つは走らない)。
    結果を 1 行の JSON で出す: {"index": 索引のパスか null, "started": 始めたプロセスの pid か null}。
    索引が無い・用意ができていない・自動の更新を切ってある・ほかの更新が動いているときは、始めない。何が起きても 0 で終わる。"""
    index = started = None
    try:
        index = find_index(argv[0] if argv else os.getcwd())
        if index is not None:
            py, _kind, _reason = find_python()
            if py is not None:
                started = _start_auto_index(index, py)
    except BaseException:        # 拡張を止めない
        pass
    try:
        sys.stdout.write(json.dumps({"index": index, "started": started}) + "\n")
        sys.stdout.flush()
    except (OSError, ValueError):
        pass
    return 0


# --- 別のフォルダの索引を知らせる(postToolUse の hook。0.6.0 から) ---
# エージェントが道具(view・grep・シェルなど)で別のフォルダに触れたら、そこから親へたどって .cf/index.db を探し、
# 見つかれば「そのフォルダには索引がある。検索にそのフォルダを渡す」と、道具の結果に 1 文を添える。同じ索引は
# セッションごとに 1 回だけ。道具ごとに動くので、標準ライブラリだけで、ファイルの有無を見るだけにする
PATH_HINT_ENV = "CF_PATH_HINT"                 # 0 で何もしない(切る手段)
PATH_HINT_MAX_INPUT = 1 << 20                  # 標準入力を読む上限(これより大きい入力では何もしない)
# パスを書く項目。ほかの項目(file_text・old_str・new_str・pattern・query・description・glob など)は見ない
# (本文や検索の語の中の、パスに見える文字列を拾わないため)
PATH_HINT_KEYS = frozenset(("path", "paths", "file_path", "filePath", "root", "dir", "directory", "directories",
                            "folder", "cwd", "command"))
PATH_HINT_OWN_TOOL = "context-foundation-"     # このプラグインの MCP の道具(Copilot CLI では <サーバー>-<道具>)
PATH_HINT_OWN_KEYS = frozenset(("directory", "directories"))
PATH_HINT_MAX_STRINGS = 64                     # 集める文字列の数
PATH_HINT_MAX_CHARS = 4096                     # 1 つの文字列の長さ(超えた分は見ない)
PATH_HINT_MAX_NESTING = 16                     # 引数の入れ子の深さ
PATH_HINT_MAX_PATHS = 16                       # 調べるパスの数
PATH_HINT_MAX_DEPTH = 64                       # 親へたどる段数
PATH_HINT_MAX_DIR_CHARS = 400                  # これより長いフォルダは知らせない
PATH_HINT_MAX_INDEXES = 8                      # 1 回に知らせる索引の数
PATH_HINT_MAX_TEXT = 3000                      # 知らせる文の長さ(postToolUse の additionalContext は合計 10 KB まで)
PATH_HINT_KEEP_SECONDS = 7 * 86400             # セッションの記録を残す期間(フォルダの更新日時で見る)
PATH_HINT_NO_SESSION_SECONDS = 2 * 3600        # sessionId の無い入力での、記録の期限(過ぎたら、また知らせる)
PATH_HINT_CLEAN_SCAN, PATH_HINT_CLEAN_REMOVE = 1000, 32
_HINT_WORD_RE = re.compile(r'"([^"]*)"|\'([^\']*)\'|([^\s"\']+)')
_HINT_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_HINT_MSYS_RE = re.compile(r"^/([A-Za-z])/")
# 1 文字の区切りだけが並ぶ語(/s/b・/s/i/n)。cmd のスイッチを詰めて書いたもので、msys のパスとは読まない
_HINT_SWITCHES_RE = re.compile(r"(?:/[A-Za-z0-9]){2,}/?")
# 案内するコマンドに入れてよい文字(英数字、空白、\ / : . _ - ( ) + , ~ と非 ASCII)。$ ` " ' ; & | % ! などを含む
# パスは、シェルが別の意味に読むので、コマンドの形では書かない。非 ASCII のうち、PowerShell が引用符として読む
# 文字(U+2018〜U+201F。‘ ’ “ ” など)は除く
_HINT_COMMAND_SAFE_RE = re.compile(r"[A-Za-z0-9 \\/:._\-()+,~\u0080-‗†-\U0010ffff]+")


def _hint_unc(path):
    """UNC・デバイスのパス(\\\\server\\share、\\\\?\\、\\\\.\\、//depot/... など)か。これらは、ファイルに触れずに捨てる
    (ネットワークへの問い合わせで hook を待たせない。depot のパスもここで落ちる)。"""
    if path[:2] in ("\\\\", "//", "\\/", "/\\"):
        return True
    if os.name == "nt":
        drive = os.path.splitdrive(path)[0]
        return drive[:2] in ("\\\\", "//", "\\/", "/\\")
    return False


def _hint_strings(args, keys):
    """toolArgs から、keys の項目の文字列を (項目名, 文字列) で集める(入れ子もたどる。数と長さに上限)。"""
    out = []

    def take(key, value, depth):
        if len(out) >= PATH_HINT_MAX_STRINGS or depth > PATH_HINT_MAX_NESTING:
            return
        if isinstance(value, str):
            out.append((key, value[:PATH_HINT_MAX_CHARS]))
        elif isinstance(value, list):
            for item in value:
                take(key, item, depth + 1)

    def walk(value, depth):
        if len(out) >= PATH_HINT_MAX_STRINGS or depth > PATH_HINT_MAX_NESTING:
            return
        if isinstance(value, dict):
            for key, item in value.items():
                if key in keys:
                    take(key, item, depth + 1)
                else:
                    walk(item, depth + 1)
        elif isinstance(value, list):
            for item in value:
                walk(item, depth + 1)

    walk(args, 0)
    return out


def _hint_inner_command(quoted):
    """引用符の中身が、それ自体コマンドの列か(bash -c "cd X && ls"・cmd /c "type X" など)。空白を含み、最初の語が
    パスの形(\\ か / を含む、ドライブ文字・~・. で始まる)でないとき。空白を含むパスそのものは、切り直さない。"""
    parts = quoted.split()
    if len(parts) < 2:
        return False
    first = parts[0]
    return not ("\\" in first or "/" in first or first[:1] in ("~", ".") or _HINT_DRIVE_RE.match(first))


def _hint_command_words(command, nested=False, configs=None):
    """シェルのコマンドから、パスらしい語を取り出す。引用符(" と ')の中を先に 1 語として切り出し、残りを空白で切る
    (shlex の posix の形は \\ を消すので使わない)。\\ か / を含むか、ドライブ文字で始まる語だけ。ただし
    --config の値は、区切りが無くても取る(シェルの検索の `--config sub`)。--name=<パス> と -Name:<パス>
    (PowerShell)は値を取る(--config="a b" のように、値が次の引用符の語のときも)。引用符の中身がコマンドの列
    なら、1 語のまま残したうえで、中身からも同じ決まりで取る(1 段まで)。configs にリストを渡すと、--config の
    値だった語をそこにも足す。"""
    words = []
    take_next = False
    for m in _HINT_WORD_RE.finditer(command):
        quoted = m.group(1) if m.group(1) is not None else m.group(2)
        word = quoted
        forced, take_next = take_next, False
        if word is None:
            word = m.group(3).strip(";,|&<>()")
            if word == "--config":
                take_next = True
                continue
            if word.startswith("-"):
                name, sep, value = word.partition("=")          # --name=<パス>
                if not sep and word.find(":") > 2:              # -Name:<パス>(-C:\x のような 1 文字は割らない)
                    name, sep, value = word.partition(":")
                if sep and not value:                           # --config="a b": 値は、続く引用符の語
                    take_next = name == "--config" and m.end() < len(command) and command[m.end()] in "\"'"
                    continue
                if sep:
                    word, forced = value, name == "--config"
                elif forced:                                    # --config の後がオプションなら、値ではない
                    forced = False
        if word and (forced or "\\" in word or "/" in word or _HINT_DRIVE_RE.match(word)):
            words.append(word)
            if forced and configs is not None:
                configs.append(word)
        if quoted is not None and not nested and _hint_inner_command(quoted):
            words.extend(_hint_command_words(quoted, nested=True, configs=configs))
    return words


def _hint_path(word, cwd):
    """1 つの語を、調べる絶対パスにする。調べないもの(URL・UNC・デバイス・Windows のドライブの無い根付きの語)は
    None。ファイルには触れない。"""
    if not word or "://" in word or "\x00" in word or _hint_unc(word):
        return None
    for mark in ("*", "?"):
        if mark in word:
            word = word[:word.index(mark)]
    if not word.strip():
        return None
    if word.startswith("~"):
        word = os.path.expanduser(word)
        if word.startswith("~") or _hint_unc(word):
            return None
    if os.name == "nt":
        if _HINT_SWITCHES_RE.fullmatch(word):   # dir /s/b・findstr /s/i: cmd のスイッチ
            return None
        m = _HINT_MSYS_RE.match(word)
        if m:                                   # /c/dev/... (Git Bash の形) は C:\dev\...
            word = m.group(1).upper() + ":\\" + word[3:]
        drive, rest = os.path.splitdrive(word)
        if not drive and rest[:1] in ("\\", "/"):          # /s・\foo: コマンドの指定か、どのドライブか分からない
            return None
        if drive and rest[:1] not in ("\\", "/"):          # C:foo: そのドライブの作業フォルダからの相対
            return None
    if not os.path.isabs(word):
        word = os.path.join(cwd, word)
    path = os.path.abspath(word)
    return None if _hint_unc(path) else path


def _hint_under(path, folder):
    a, b = os.path.normcase(path), os.path.normcase(folder)
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def _hint_drive_type(root):
    """Windows のドライブの種類(GetDriveTypeW。4 がネットワークドライブ)。調べられなければ 0。"""
    try:
        import ctypes                            # ドライブ文字が作業フォルダと違うときだけ読む
        return int(ctypes.windll.kernel32.GetDriveTypeW(root))
    except Exception:
        return 0


def _hint_remote(path, cwd, cache):
    """Windows: path が、作業フォルダとは別の、割り当てたネットワークドライブ(Z:\\ など)にあるか。そこは調べない
    (切れたドライブでは、ファイルの有無を見るたびに待たされるため)。作業フォルダと同じドライブは調べる。"""
    if os.name != "nt":
        return False
    drive = os.path.splitdrive(path)[0].upper()
    if not drive or drive == os.path.splitdrive(cwd)[0].upper():
        return False
    if drive not in cache:
        cache[drive] = _hint_drive_type(drive + "\\") == 4           # DRIVE_REMOTE
    return cache[drive]


def _hint_paths(strings, cwd, own_tool=False):
    """集めた文字列から、調べるパス(重ならない絶対パス。数に上限)を、(パス, このプラグインの検索に渡したものか)
    で返す。このプラグインの道具の引数と、シェルで ctxf.py を動かしたときの --config の値は、検索に渡したもの。
    入口のフォルダ(HERE)の下と、作業フォルダとは別のネットワークドライブは調べない。"""
    out, seen, remote = [], {}, {}
    for key, text in strings:
        configs = []
        words = _hint_command_words(text, configs=configs) if key == "command" else [text]
        runs_entry = key == "command" and "ctxf.py" in text
        for word in words:
            path = _hint_path(word.strip(), cwd)
            if path is None or _hint_under(path, HERE) or _hint_remote(path, cwd, remote):
                continue
            own = own_tool or (runs_entry and word in configs)
            norm = os.path.normcase(path)
            if norm in seen:
                if own:                          # 同じパスが、検索に渡したものとしても出てきた
                    out[seen[norm]] = (path, True)
                continue
            seen[norm] = len(out)
            out.append((path, own))
            if len(out) >= PATH_HINT_MAX_PATHS:
                return out
    return out


def _hint_key(index):
    """索引を比べる・記録する鍵(リンク・ジャンクションを解決し、Windows では大文字小文字をそろえる)。"""
    return os.path.normcase(os.path.realpath(index))


def _hint_digest(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _workspace_index(cwd):
    """作業フォルダの索引(.cf/index.db)のパスか None。MCP サーバーと同じ決め方: cwd から親へたどって最初の .cf
    (config.toml か index.db を持つもの)で止まり、そこに index.db があればそれ。config.toml だけの .cf で
    止まったときは、その親の索引を作業フォルダのものとはみなさない(サーバーも使わないため)。"""
    d = cwd
    for _ in range(PATH_HINT_MAX_DEPTH):
        cf = os.path.join(d, ".cf")
        index = os.path.join(cf, "index.db")
        if os.path.isfile(index):
            return index
        if os.path.isfile(os.path.join(cf, "config.toml")):
            return None
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent
    return None


def _hint_record(data, cwd):
    """(このセッションの記録のフォルダ, 記録の期限の秒数か None)。sessionId が無ければ、作業フォルダで分け、
    期限を短くする(同じ作業フォルダの別のセッションにも、しばらくすると知らせる)。"""
    base = os.path.join(data_home(), "path-hint")
    session = data.get("sessionId")
    if isinstance(session, str) and session:
        return os.path.join(base, _hint_digest(session)), None
    return os.path.join(base, _hint_digest("cwd:" + os.path.normcase(cwd))), PATH_HINT_NO_SESSION_SECONDS


def _hint_marked(record, key, ttl):
    try:
        age = time.time() - os.stat(os.path.join(record, _hint_digest(key))).st_mtime
    except OSError:
        return False
    return ttl is None or age <= ttl


def _hint_clean(base, keep):
    """古いセッションの記録(フォルダの更新日時が PATH_HINT_KEEP_SECONDS より前)を消す。数に上限。失敗は無視する。"""
    removed = 0
    try:
        names = os.listdir(base)[:PATH_HINT_CLEAN_SCAN]
    except OSError:
        return
    now = time.time()
    for name in names:
        folder = os.path.join(base, name)
        if folder == keep or removed >= PATH_HINT_CLEAN_REMOVE:
            continue
        try:
            if now - os.stat(folder).st_mtime <= PATH_HINT_KEEP_SECONDS:
                continue
            for item in os.listdir(folder)[:256]:
                os.remove(os.path.join(folder, item))
            os.rmdir(folder)
            removed += 1
        except OSError:
            pass


def _hint_mark(record, key, ttl):
    """この索引を「知らせた」と記録する。記録を新しく作れたときだけ真(並列に動いた hook のうち、1 つだけが知らせる)。
    記録の置き場に書けないときは偽(知らせない。知らせたことを覚えられないと、道具のたびに繰り返すため)。"""
    try:
        base = os.path.dirname(record)
        os.makedirs(base, exist_ok=True)
        try:
            os.mkdir(record)
            _hint_clean(base, record)            # 新しいセッションの始めにだけ、古い記録を片づける
        except FileExistsError:
            pass
        path = os.path.join(record, _hint_digest(key))
        for _ in range(2):
            try:
                os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                return True
            except FileExistsError:
                if ttl is None:
                    return False
                try:
                    if time.time() - os.stat(path).st_mtime <= ttl:
                        return False
                    os.remove(path)              # 期限の過ぎた印は作り直す
                except FileNotFoundError:
                    pass
        return False
    except OSError:
        return False


def _hint_display(folder, cwd):
    """知らせる文に書くフォルダ: 作業フォルダの下なら、そこからの相対パス。"""
    try:
        rel = os.path.relpath(folder, cwd)
    except ValueError:                           # ドライブが違う
        return folder
    if rel == os.curdir or rel == os.pardir or rel.startswith(os.pardir + os.sep):
        return folder
    return rel


def _hint_folder_ok(folder):
    """文に書けるフォルダか: 400 文字まで、制御文字・書式文字・行区切りを含まない。空白(全角スペース・NBSP
    など。isprintable は偽にする)は通す。"""
    if len(folder) > PATH_HINT_MAX_DIR_CHARS:
        return False
    for c in folder:
        if not c.isprintable():
            import unicodedata                   # 印字できない文字があるときだけ読む
            if unicodedata.category(c) != "Zs":
                return False
    return True


def path_hint_text(items, tools):
    """知らせる文(英語)。items は (文に書くフォルダ, 絶対パス) の並び。tools は、検索の道具が出ているか。"""
    names = [json.dumps(shown, ensure_ascii=False) for shown, _ in items]
    if len(names) == 1:
        name = names[0]
        text = name + " has its own context-foundation index. To find where something is implemented or documented "
        if tools:
            return (text + "there, call the context-foundation-search tool with directory " + name + " before grepping "
                    "it. If that tool is not available, run `ctxf.py search` in the shell with --config " + name + ".")
        text += "there, run `ctxf.py search` in the shell with --config " + name + " before grepping it."
        folder = items[0][1]
    else:
        text = (", ".join(names[:-1]) + " and " + names[-1] + " each have their own context-foundation index. To find "
                "where something is implemented or documented in one of them, ")
        if tools:
            return (text + "call the context-foundation-search tool with that folder as directory (several as "
                    "directories) before grepping it. If that tool is not available, run `ctxf.py search` in the "
                    "shell with --config and that folder.")
        text += "run `ctxf.py search` in the shell with --config and that folder before grepping it."
        folder = "<folder>"
    entry = os.path.join(HERE, "ctxf.py")
    # \ で終わるフォルダ(ドライブの根 P:\)は、"P:\" の \" が閉じ引用符を打ち消すので、コマンドの形では書かない
    if (all(_HINT_COMMAND_SAFE_RE.fullmatch(p) for p in [entry] + [full for _, full in items])
            and not any(full.endswith("\\") for _, full in items)):
        text += (' The command is python -I "' + entry + '" search --config "' + folder + '" "<question>", run as a '
                 "command of its own.")
    elif _hint_folder_ok(entry):                 # コマンドを書けないときは、入口の場所だけを書く
        text += " ctxf.py is " + json.dumps(entry, ensure_ascii=False) + "."
    return text


def _path_hint_text(data, mcp):
    cwd = data.get("cwd")
    if not isinstance(cwd, str) or not cwd.strip():
        cwd = os.getcwd()
    if _hint_unc(cwd):
        return ""
    cwd = os.path.abspath(cwd)
    tool = data.get("toolName") if isinstance(data.get("toolName"), str) else ""
    args = data.get("toolArgs")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:                       # JSON でない文字列からは、何も拾わない
            return ""
    if not isinstance(args, (dict, list)):
        return ""
    own_tool = tool.startswith(PATH_HINT_OWN_TOOL)
    strings = _hint_strings(args, PATH_HINT_OWN_KEYS if own_tool else PATH_HINT_KEYS)
    paths = _hint_paths(strings, cwd, own_tool)
    if not paths:
        return ""
    workspace = _workspace_index(cwd)
    skip = {_hint_key(workspace)} if workspace else set()
    found, owns = {}, set()
    for path, own in paths:
        index = find_index(path, PATH_HINT_MAX_DEPTH)
        if index is None:
            continue
        key = _hint_key(index)
        if key in skip:
            continue
        found.setdefault(key, os.path.dirname(os.path.dirname(index)))
        if own:
            owns.add(key)
    if not found:
        return ""
    record, ttl = _hint_record(data, cwd)
    for key in owns:                              # 検索に渡した索引は、知らせ済みにするだけ(もう使っている)
        _hint_mark(record, key, ttl)
    found = [(key, folder) for key, folder in found.items()
             if key not in owns and _hint_folder_ok(folder) and not _hint_marked(record, key, ttl)]
    if not found:
        return ""
    if find_python()[0] is None:                  # 用意ができていなければ、検索を勧めない
        return ""
    tools = mcp and workspace is not None
    items = []
    for key, folder in found[:PATH_HINT_MAX_INDEXES]:
        item = (_hint_display(folder, cwd), folder)
        if len(path_hint_text(items + [item], tools)) > PATH_HINT_MAX_TEXT:
            break
        if _hint_mark(record, key, ttl):
            items.append(item)
    return path_hint_text(items, tools) if items else ""


def path_hint(mcp=False, stdin=None):
    """Copilot の postToolUse の hook から呼ばれる(`path-hint [--mcp]`)。道具の引数のパスから親へたどって、作業
    フォルダのものではない索引を見つけたら、そのフォルダを検索に渡すように 1 文で知らせる(標準出力に JSON 1 つ)。
    環境変数 CF_CONFIG があれば(MCP サーバーは常にその索引を使う)、または CF_PATH_HINT が 0 なら、何もしない。
    何が起きても 0 で終わり、出すのは JSON 1 つか、何も出さないか。"""
    try:
        if os.environ.get("CF_CONFIG") or os.environ.get(PATH_HINT_ENV) == "0":
            return 0
        if stdin is None:
            stdin = sys.stdin.buffer if sys.stdin is not None else None
        if stdin is None:
            return 0
        raw = stdin.read(PATH_HINT_MAX_INPUT + 1)
        if len(raw) > PATH_HINT_MAX_INPUT:
            # 残りは読み捨てる(読まずに終わると、書き込んでいるホストの側でパイプが切れる)
            while stdin.read(PATH_HINT_MAX_INPUT):
                pass
            return 0
        data = json.loads(raw.decode("utf-8", "replace") or "null")
        if not isinstance(data, dict):
            return 0
        text = _path_hint_text(data, mcp)
        if text:
            sys.stdout.write(json.dumps({"additionalContext": text}))
            sys.stdout.flush()
    except BaseException:        # hook は道具の結果を止めない
        pass
    return 0


AUTO_INDEX_LOCK, AUTO_INDEX_LOG = "auto-index.lock", "auto-index.log"
AUTO_LOCK_GRACE_SECONDS = 60             # 中身(pid)をまだ書いていないロックを、使われているとみなす秒数
# Windows: 窓を出さない・Ctrl+C を受けない・低い優先度・hook を呼んだプロセスのジョブから外す
_CREATE_NO_WINDOW, _CREATE_NEW_PROCESS_GROUP, _BELOW_NORMAL_PRIORITY_CLASS = 0x08000000, 0x200, 0x4000
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def _start_auto_index(index, py):
    """索引の差分更新(`ctxf auto-index`)を、切り離したプロセスで始める(待たない)。始めたら、その pid。

    始めないとき: 環境変数 CF_AUTO_INDEX が 0、設定の [index] auto_update が偽(設定を読めないときも)、
    ほかの自動の更新が動いている(ロック .cf/auto-index.lock)、手動の索引づくりが動いている(<索引>.tmp-<pid>)。
    子の標準入出力は hook につながない(出力は .cf/auto-index.log。毎回書き直す)。DETACHED_PROCESS は使わない
    (子が始めるプロセスの並び(埋め込みの並列)が、それぞれ窓を開くため)。"""
    try:
        config = _auto_update_config(index)
        if config is None or _index_build_running(index):
            return None
        cf = os.path.dirname(index)
        lock = os.path.join(cf, AUTO_INDEX_LOCK)
        fd = _take_auto_index_lock(lock)
        if fd is None:
            return None
    except BaseException:
        return None
    child = None
    try:
        log_path = os.path.join(cf, AUTO_INDEX_LOG)
        try:
            os.unlink(log_path)
        except FileNotFoundError:
            pass
        log_fd = os.open(log_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600)
        log = os.fdopen(log_fd, "wb")
        try:
            env = dict(os.environ, CF_AUTO_INDEX_LOCKED="1")
            argv = [py, "-I", os.path.abspath(__file__), "--run", "auto-index", "--config", config]
            kw = dict(stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env, cwd=os.path.dirname(cf),
                      close_fds=True)
            if os.name == "nt":
                flags = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP | _BELOW_NORMAL_PRIORITY_CLASS
                try:
                    child = subprocess.Popen(argv, creationflags=flags | _CREATE_BREAKAWAY_FROM_JOB, **kw)
                except OSError:      # ジョブから外すことを許さないジョブの中
                    child = subprocess.Popen(argv, creationflags=flags, **kw)
            else:
                child = subprocess.Popen(argv, start_new_session=True, **kw)
        finally:
            log.close()
        identity = _process_start_id(child.pid)
        owner = f"{child.pid}|{identity}" if identity else str(child.pid)
        os.write(fd, owner.encode("ascii"))
        return child.pid
    except BaseException as e:
        try:
            sys.stderr.write(f"context-foundation: auto-index could not start: {e}\n")
        except (OSError, ValueError):
            pass
        return None
    finally:
        try:
            os.close(fd)
            if child is None:
                os.remove(lock)
        except OSError:
            pass


def _auto_update_config(index):
    """自動の差分更新が有効なら、その設定の場所(config.toml があればそれ、無ければ索引そのもの)。無効なら None
    (環境変数 CF_AUTO_INDEX が 0、設定の [index] auto_update が偽、設定を読めない)。"""
    if os.environ.get("CF_AUTO_INDEX") == "0":
        return None
    config = os.path.join(os.path.dirname(index), "config.toml")
    if os.path.isfile(config):
        return config if _auto_update_enabled(config) else None
    return index if _auto_update_enabled_index(index) else None


def _auto_update_enabled(config):
    """設定の [index] auto_update(既定は入)。設定を読めなければ偽。"""
    try:
        with open(config, "rb") as f:
            raw = f.read()
    except OSError:
        return False
    if not any(b"auto_update" in line and not line.lstrip().startswith(b"#") for line in raw.splitlines()):
        return True              # 書いていなければ既定の入(TOML を読む部品の読み込み(数 ms)を省く)
    try:
        import tomllib
        data = tomllib.loads(raw.decode("utf-8"))
    except (ImportError, ValueError):
        return False
    index = data.get("index")
    return (index.get("auto_update", True) if isinstance(index, dict) else True) is True


def _auto_update_enabled_index(index):
    """索引に保存された設定を読み取る。壊れている場合は自動更新しない。"""
    import sqlite3
    from contextlib import closing
    from pathlib import Path

    try:
        with closing(sqlite3.connect(Path(index).resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT value FROM meta WHERE key = 'config'").fetchone()
        stored = json.loads(row[0]) if row else None
        if not isinstance(stored, dict) or stored.get("version") != 1:
            return False
        data = stored.get("data")
        settings = data.get("index") if isinstance(data, dict) else None
        return isinstance(settings, dict) and settings.get("auto_update") is True
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return False


def _index_build_running(index):
    """手動の索引づくり(<索引>.tmp-<pid> のプロセスが生きている。生死が分からないときも)が動いているか。"""
    head = os.path.basename(index) + ".tmp-"
    try:
        names = os.listdir(os.path.dirname(index))
    except OSError:
        return False
    for name in names:
        pid = name[len(head):]
        if name.startswith(head) and pid.isascii() and pid.isdigit() and len(pid) <= 10 \
                and _pid_alive(int(pid)) is not False:
            return True
    return False


def _auto_index_lock_held(lock):
    """ロックが使われているか。無ければ偽。読めなければ真(消さない)。"""
    try:
        age = time.time() - os.path.getmtime(lock)
        with open(lock, "rb") as f:
            text = f.read(256).decode("ascii", "replace").strip()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    pid_text, separator, identity = text.partition("|")
    if not (pid_text.isascii() and pid_text.isdigit() and len(pid_text) <= 10):
        return age <= AUTO_LOCK_GRACE_SECONDS
    pid = int(pid_text)
    if separator and identity.isascii() and identity and not any(c.isspace() for c in identity):
        current = _process_start_id(pid)
        if current is not None and current != identity:
            return False
    alive = _pid_alive(pid)
    return alive is not False


def _take_auto_index_lock(lock):
    """ロックを O_EXCL で作る。作れたら、その fd(中の pid は、子を始めてから書く)。

    古いロックは、消す役の印(<ロック>.break。これも O_EXCL)を取ったプロセスだけが、もう一度確かめてから消して
    作り直す(2 つのセッションが同時に同じ古いロックを見ても、片方が作り直したロックを、もう片方が消さない)。"""
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        return os.open(lock, flags, 0o644)
    except FileExistsError:
        pass
    if _auto_index_lock_held(lock):
        return None
    breaker = lock + ".break"
    try:
        os.close(os.open(breaker, flags, 0o644))
    except FileExistsError:
        try:                     # 消す役が途中で止められて残った印は、しばらくしたら消す
            if time.time() - os.path.getmtime(breaker) > AUTO_LOCK_GRACE_SECONDS:
                os.remove(breaker)
        except OSError:
            pass
        return None
    try:
        if _auto_index_lock_held(lock):
            return None
        try:
            os.remove(lock)
        except FileNotFoundError:
            pass
        return os.open(lock, flags, 0o644)
    except OSError:
        return None
    finally:
        try:
            os.remove(breaker)
        except OSError:
            pass


def _say(text):
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


SETUP_USAGE = """使い方: python -I ctxf.py setup [--no-model] [--gpu | --cpu] | --status

検索に要る Python のパッケージ(PyPI から約 200 MB)を入れた仮想環境を、利用者ごとの置き場に作ります。
動かす前に、利用者に確かめてください。
埋め込みモデル(Hugging Face の OSS)は入れません。使ってよいかは、利用者の環境(ライセンス・利用の条件・
ネットワーク)によるので、setup は、入っているかと入手先を知らせるだけです。利用者が確かめたうえで、自分で
`model download` を実行します。モデルが無ければ、検索は keyword だけです。
--no-model: モデルの有無も知らせません。
--gpu: (Windows)onnxruntime の代わりに onnxruntime-directml を入れ、索引づくりの埋め込みを GPU(DirectX 12 の
GPU)で計算します。選び方は次の setup に引き継ぎます。--cpu で戻します。
--status: 何も入れずに、今の状態(用意が済んでいるか・GPU の選び方・埋め込みモデルの有無)を 1 行の JSON で出します。
setup には Python 3.11 から 3.14 が要ります(3.15 からは、まだ onnxruntime の配布物がありません)。
"""
SETUP_OPTIONS = ("--no-model", "--gpu", "--cpu")
ORT_CPU, ORT_GPU = "onnxruntime", "onnxruntime-directml"
GPU_CHECK = "import onnxruntime as o; raise SystemExit(0 if 'DmlExecutionProvider' in o.get_available_providers() else 1)"
IMPORT_CHECK = "import numpy, onnxruntime, tokenizers, tree_sitter, jsonschema"
LOCK_STALE_SECONDS = 6 * 3600        # プロセスの生死が分からないときに、古いとみなすまでの時間


def _pid_alive(pid):
    """そのプロセスが動いているか。分からなければ None。"""
    if pid <= 0 or pid > 0xFFFFFFFF:   # プロセスの番号になりえない値(Windows の ctypes は、32 ビットを超えると例外)
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k32.OpenProcess(0x1000, False, pid)       # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                # 断られた(ほかの利用者のプロセス・システムのプロセス)のは、いる。分からないとして返す
                return None if ctypes.get_last_error() == 5 else False
            try:
                code = wintypes.DWORD()
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return None
                return code.value == 259                  # STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except (AttributeError, OSError):
            return None
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, OverflowError):
        return False
    except OSError:
        return None


def _process_start_id(pid):
    """PID が同じ別プロセスかを見分ける識別子。取得できない OS・権限では None。"""
    if pid <= 0:
        return None
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class FileTime(ctypes.Structure):
                _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.GetProcessTimes.argtypes = [wintypes.HANDLE, ctypes.POINTER(FileTime),
                                            ctypes.POINTER(FileTime), ctypes.POINTER(FileTime),
                                            ctypes.POINTER(FileTime)]
            k32.GetProcessTimes.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return None
            try:
                created = FileTime()
                exited, kernel, user = FileTime(), FileTime(), FileTime()
                if not k32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                           ctypes.byref(kernel), ctypes.byref(user)):
                    return None
                ticks = (created.high << 32) | created.low
                return f"windows:{ticks:x}"
            finally:
                k32.CloseHandle(handle)
        except (AttributeError, OSError):
            return None
    if sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/stat", encoding="ascii") as f:
                stat = f.read()
            fields = stat[stat.rfind(")") + 2:].split()
            if len(fields) <= 19 or not fields[19].isdigit():
                return None
            with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as f:
                boot_id = f.read().strip()
            return f"linux:{boot_id}:{fields[19]}" if boot_id else None
        except OSError:
            return None
    return None


def _lock_is_stale(lock):
    try:
        with open(lock, encoding="ascii", errors="replace") as f:
            pid = int(f.read().strip() or "0")
    except (OSError, ValueError):
        pid = 0
    alive = _pid_alive(pid)
    if alive is False:
        return True
    return alive is None and time.time() - os.path.getmtime(lock) > LOCK_STALE_SECONDS


def _write_stamp(deps, gpu=False):
    os.makedirs(runtime_dir(), exist_ok=True)
    tmp = _stamp_path() + ".tmp-%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"deps_hash": deps_hash(deps), "dependencies": deps, "gpu": bool(gpu),
                   "python": sys.version.split()[0]}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _stamp_path())


def _keep_only_gpu_choice(gpu):
    """覚え書きを「用意が済んでいない」(deps_hash なし)にして、--gpu の選び方だけを残す。仮想環境を作り直す
    途中で pip が失敗したり止められたりしても、次の setup が選び方を引き継げるように。"""
    os.makedirs(runtime_dir(), exist_ok=True)
    tmp = _stamp_path() + ".tmp-%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"gpu": bool(gpu)}, f)
    os.replace(tmp, _stamp_path())


def wants_gpu(argv, stamp):
    """GPU 用の onnxruntime を入れるか。--gpu か --cpu の指定が無ければ、前の setup の選び方を引き継ぐ。"""
    if "--gpu" in argv:
        return True
    if "--cpu" in argv:
        return False
    return bool(stamp.get("gpu"))


def default_model_name():
    """既定の埋め込みモデルの名前(embed.py の DEFAULT_MODEL)。仮想環境が無いうち(embed.py は numpy を読むので
    動かせない)でも、どのモデルを置けばよいかを知らせられるよう、ソースの 1 行から読む。読めなければ空。"""
    try:
        with open(os.path.join(SRC, "context_foundation", "embed.py"), encoding="utf-8") as f:
            m = re.search(r'^DEFAULT_MODEL\s*=\s*"([^"]+)"', f.read(), re.M)
    except OSError:
        return ""
    return m.group(1) if m else ""


def setup_status():
    """今の用意の状態を 1 行の JSON で書く(何も入れない・取得しない。手で確かめるためのもの。0.7 までは、拡張の
    /context-setup が、尋ねる前に読んでいた)。
    ready: 今の依存の一覧で用意が済んでいるか(覚え書きと仮想環境の python で見る。読み込みまでは確かめない)、
    gpu: 前の setup で GPU 用を選んだか(次の setup が引き継ぐ選び方)、gpu_supported: GPU 用を選べる OS か
    (Windows)、model: 埋め込みモデルの有無(setup の終わりに出すものと同じ形)。仮想環境の python があれば、用意が
    古くても読む(依存の一覧が変わった版への更新の後でも、覚えたモデルと設定の model_dir を尋ねる前に知るため。
    読めなければ state が unknown)。仮想環境が無ければ null。default_model: 既定のモデルの名前(仮想環境が無くても出す)。"""
    stamp = _read_stamp()
    deps = dependencies()
    py = _venv_python(os.path.join(runtime_dir(), "venv"))
    ready = bool(deps and py and stamp.get("deps_hash") == deps_hash(deps))
    out = {"ready": ready, "gpu": bool(stamp.get("gpu")), "gpu_supported": os.name == "nt",
           "home": data_home(), "model": _setup_model_info(py) if py else None,
           "default_model": default_model_name()}
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    return 0


def install_requirements(deps, gpu):
    """pip に渡す依存の一覧。gpu なら、onnxruntime を onnxruntime-directml に読み替える(版の条件はそのまま)。

    2 つは同じ名前のモジュール(onnxruntime)を入れるので、両方を入れることはできない。"""
    if not gpu:
        return list(deps)
    return [ORT_GPU + d[len(ORT_CPU):] if re.match(ORT_CPU + r"(?![A-Za-z0-9_.-])", d) else d for d in deps]


def _check_env():
    """パッケージを読めるかを確かめる子に渡す環境変数。numpy は、利用者がスレッドの数を決めていても 1 スレッドで読む:
    メモリが足りずに読めないのを「パッケージが壊れている」と取り違えて、仮想環境を作り直さない(setup.bat も同じ)。"""
    return dict(os.environ, OPENBLAS_NUM_THREADS="1")


def _healthy(py, check):
    try:
        return subprocess.call([py, "-I", "-c", check], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               env=_check_env()) == 0
    except OSError:
        return False


def _import_error(py):
    """仮想環境の python で依存を読んだときの誤りの 1 行(読めれば空)。"""
    try:
        p = subprocess.run([py, "-I", "-X", "utf8", "-c", IMPORT_CHECK], stdout=subprocess.DEVNULL,
                           stderr=subprocess.PIPE, timeout=120, env=_check_env())
    except (OSError, subprocess.SubprocessError) as e:
        return str(e)
    if p.returncode == 0:
        return ""
    lines = [x.strip() for x in (p.stderr or b"").decode("utf-8", "replace").splitlines() if x.strip()]
    return lines[-1] if lines else "終了コード %s" % p.returncode


# _install の終わり方: pip は 0 で終わったが、入れたパッケージを読めない(Python を同じフォルダのまま別の版に
# 置き換えた・パッケージが壊れた。pip は dist-info だけを見て「入っている」とみなすので、入れ直さない)
INSTALLED_BUT_BROKEN = 5


def setup(argv):
    """利用者ごとの置き場に、依存の入った仮想環境を作る(依存が変わっていれば入れ直す)。埋め込みモデルは取得せず、
    有無だけを知らせる。
    引数を検査してから始める(--help で、何も取得せずに説明だけ出す)。2 つの setup が同時に走らないよう排他する。"""
    if any(a in ("-h", "--help") for a in argv):
        sys.stdout.write(SETUP_USAGE)
        return 0
    if "--status" in argv:
        if argv != ["--status"]:
            sys.stdout.write("--status は、ほかの指定と一緒には使えません\n" + SETUP_USAGE)
            return 2
        return setup_status()
    unknown = [a for a in argv if a not in SETUP_OPTIONS]
    if unknown:
        sys.stdout.write("知らない指定です: " + " ".join(unknown) + "\n" + SETUP_USAGE)
        return 2
    if "--gpu" in argv and "--cpu" in argv:
        sys.stdout.write("--gpu と --cpu は一緒に指定できません\n" + SETUP_USAGE)
        return 2
    if "--gpu" in argv and os.name != "nt":
        sys.stdout.write("--gpu が入れる onnxruntime-directml は、Windows にしかありません。ほかの OS では、GPU を使える "
                         "onnxruntime を、仮想環境に自分で入れてください。\n")
        return 2
    if not python_supported(sys.version_info) and not os.environ.get(SETUP_REDIRECTED):
        found = find_supported_python()
        if found is not None:
            exe, ver = found
            _say("Python %s(%s)は使えないので、代わりに Python %s で setup をします: %s"
                 % ("%d.%d.%d" % tuple(sys.version_info[:3]), sys.executable, ver, exe))
            # 子(対応する版)が排他と仮想環境づくりをする。子が見つけ直さないよう印を付ける
            env = dict(os.environ, **{SETUP_REDIRECTED: "1"})
            try:
                return _run_child([exe, "-I", os.path.abspath(__file__), "setup"] + list(argv), env=env)
            except OSError as e:
                # 見つけた版はあるので「見つからない」とは言わない(python_range_message は言う)
                _say("  起動できませんでした(%s)。その Python で、自分で setup を実行してください: \"%s\" -I \"%s\" setup"
                     % (e, exe, os.path.abspath(__file__)))
                return 2
    os.makedirs(runtime_dir(), exist_ok=True)
    lock = os.path.join(runtime_dir(), "setup.lock")
    try:
        if os.path.exists(lock) and _lock_is_stale(lock):
            os.remove(lock)                  # 前の setup が途中で止まった(打ち切られた)ときの残り
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        _say("別の setup が動いています(" + lock + ")。終わるのを待ってから、もう一度 setup を実行してください。"
             "動いている setup が無いなら、そのファイルを消してください。")
        return 3
    try:
        os.write(fd, str(os.getpid()).encode("ascii"))
        os.close(fd)
        return _setup(argv)
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass


# setup を、対応する版の python で起こし直したことの印(子が、さらに探し直さないため)
SETUP_REDIRECTED = "CF_SETUP_REDIRECTED"
# 探す python が、仮想環境を作れるか(Debian 系は python3-venv を入れないと ensurepip が無い)も一緒に確かめる
PYTHON_PROBE = "import sys, venv, ensurepip; print(sys.executable); print('%d.%d.%d' % sys.version_info[:3])"


def python_supported(version_info):
    return MIN_PYTHON <= tuple(version_info[:2]) <= MAX_PYTHON


def python_candidates():
    """setup に使えそうな python の起動のしかたを、新しい版から順に返す。PATH の python3.14 など(Windows の
    Python install manager も、この名前を PATH に置く)と、Windows では py ランチャーの py -3.14 など。"""
    py = which_on_path("py") if os.name == "nt" else None
    out = []
    for minor in range(MAX_PYTHON[1], MIN_PYTHON[1] - 1, -1):
        exe = which_on_path("python%d.%d" % (MAX_PYTHON[0], minor))
        if exe:
            out.append([exe])
        if py:
            out.append([py, "-%d.%d" % (MAX_PYTHON[0], minor)])
    return out


def _probe_python(cmd):
    """cmd が、対応する版の、仮想環境を作れる python なら (実行ファイルのパス, 版)。でなければ None。
    標準入力は渡さない(入っていない版を py が「入れますか」と聞いて止まらないように)。"""
    try:
        p = subprocess.run(cmd + ["-I", "-c", PYTHON_PROBE], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = (p.stdout or "").strip().splitlines()
    if p.returncode != 0 or len(lines) != 2 or not re.fullmatch(r"\d+\.\d+\.\d+", lines[1]):
        return None
    exe, ver = lines[0].strip(), lines[1]
    if not exe or not python_supported(tuple(int(x) for x in ver.split(".")[:2])):
        return None
    return exe, ver


def find_supported_python():
    """この PC にある、setup に使える python のうち、いちばん新しい版の (実行ファイルのパス, 版)。無ければ None。"""
    for cmd in python_candidates():
        found = _probe_python(cmd)
        if found is not None:
            return found
    return None


def python_range_message():
    """この python では setup ができないときの文面。使える版と、その版で setup を流すコマンドを書く。"""
    want = "%d.%d" % MAX_PYTHON
    this = "%d.%d.%d" % tuple(sys.version_info[:3])
    cmd = ("py -" + want if os.name == "nt" else "python" + want) + ' -I "' + os.path.join(HERE, "ctxf.py") + '" setup'
    why = ("(検索に要る onnxruntime の、この版向けの配布物がまだありません)" if sys.version_info[:2] > MAX_PYTHON
           else "")
    manager = ("(Python install manager なら `py install %s`)" % want) if os.name == "nt" else ""
    return ("Python %s は使えません%s。setup には Python %d.%d から %s が要りますが、この PC には見つかりませんでした。"
            "https://www.python.org/downloads/ から Python %s を入れて%s、もう一度 setup を実行してください"
            "(入れた Python で実行するなら: %s)\n"
            "(`python` そのものは、そのままで構いません。プラグインはそれでこの入口を起動し、入口は setup が作った"
            "仮想環境を使います)" % ((this, why) + MIN_PYTHON + (want, want, manager, cmd)))


# 仮想環境の中で、いちばん深いファイルまでの文字数(onnxruntime の中のもの。実測 143 に余裕を足す)。
# Windows の長いパスが無効(既定)だと、仮想環境のパスにこれを足して 260 を超えると、pip が入れられない
VENV_DEEPEST = 145
WINDOWS_MAX_PATH = 259


def long_paths_disabled():
    """Windows で、長いパス(260 文字を超えるもの)が使えない設定か。Windows 以外は False。"""
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as k:
            return winreg.QueryValueEx(k, "LongPathsEnabled")[0] != 1
    except OSError:              # 値が無い = 既定の無効
        return True


NETWORK_MARKERS = ("newconnectionerror", "proxyerror", "connecttimeout", "readtimeout", "max retries exceeded",
                   "sslerror", "certificate verify failed", "name resolution", "getaddrinfo failed",
                   "connection refused", "connection reset", "timed out")
NO_BUILD_MARKERS = ("no matching distribution", "could not find a version that satisfies",
                    "requires a different python")
LONG_PATH_MARKERS = ("long path", "winerror 206", "filename or extension is too long")


def pip_failure_hint(err):
    """pip の誤りの出力から、利用者が次にすべきことを 1 文で選ぶ(いつも「ネットワーク」とは言わない)。"""
    text = (err or "").lower()
    if any(m in text for m in LONG_PATH_MARKERS) or ("oserror" in text and "no such file or directory" in text):
        return ("仮想環境の中のパスが、Windows には長すぎる見込みです(長いパスが無効)。環境変数 CF_HOME を短い"
                "フォルダ(C:\\cf など)にするか、長いパスを有効にしてから、もう一度 setup を実行してください。")
    if any(m in text for m in NETWORK_MARKERS):
        return ("pip が PyPI に届きませんでした。ネットワークかプロキシの設定(HTTPS_PROXY)を確かめてから、もう一度 "
                "setup を実行してください。")
    if any(m in text for m in NO_BUILD_MARKERS):
        import platform          # ここでだけ読む(hook のたびに起動が遅くならないよう、先頭では読まない)
        return ("pip が、入れられるパッケージの配布物を見つけられませんでした。パッケージの置き場に届かなかった"
                "(ネットワーク・プロキシ・そのパッケージの無い pip の置き場)か、この OS の Python %s(%s)向けの"
                "配布物が無いかです。setup は、Windows x64 と Linux x64 の Python %d.%d から %d.%d で確かめています。"
                % ((sys.version.split()[0], platform.machine() or "不明な CPU") + MIN_PYTHON + MAX_PYTHON))
    return "わけは、上の pip の出力にあります。直してから、もう一度 setup を実行してください。"


def _pip(pip, args):
    """pip を動かす。(終了コード, 誤りの出力)。誤りの出力は、そのまま見せたうえで、原因を選ぶのに使う。"""
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    try:
        p = subprocess.run(pip + args, stderr=subprocess.PIPE, env=env)
    except OSError as e:
        return 1, str(e)
    err = (p.stderr or b"").decode("utf-8", "replace")
    if err:
        sys.stderr.write(err)
        sys.stderr.flush()
    return p.returncode, err


def _ort_requirements(deps, gpu):
    """依存の一覧のうち、onnxruntime(gpu なら onnxruntime-directml に読み替えたもの)の行。"""
    pattern = (ORT_GPU if gpu else ORT_CPU) + r"(?![A-Za-z0-9_.-])"
    return [d for d in install_requirements(deps, gpu) if re.match(pattern, d)]


def _ort_name(gpu):
    return ORT_GPU + " (the GPU build)" if gpu else ORT_CPU + " (the CPU build)"


def _ort_name_ja(gpu):
    """setup の文面に出す名前(where は英語の _ort_name)。"""
    return ORT_GPU + "(GPU 版)" if gpu else ORT_CPU + "(CPU 版)"


def _install(py, deps, stamp, gpu):
    """依存を入れる。成功なら 0。CPU 用と GPU 用を入れ替えるときは、入れられることを確かめてから今のものを外し、
    入れられなかったら前のものに戻す(onnxruntime が無いと、keyword の検索も動かないため)。
    pip が 0 で終わっても入れたものを読めないとき(戻したほうも読めないとき)は INSTALLED_BUT_BROKEN(文面は出さない。
    呼ぶ側が仮想環境を作り直す)。"""
    pip = [py, "-m", "pip", "--disable-pip-version-check"]
    swap = bool(stamp.get("deps_hash")) and bool(stamp.get("gpu")) != gpu
    if swap:
        r, err = _pip(pip, ["install", "--quiet", "--dry-run", "--no-deps", "--ignore-installed",
                            "--only-binary=:all:", *_ort_requirements(deps, gpu)])
        if r != 0:
            _say("  " + _ort_name_ja(gpu) + " は、この PC に入れられません。" + pip_failure_hint(err) +
                 " 何も変えていません。" + _ort_name_ja(not gpu) + " のままで、検索はこれまでどおり動きます。")
            return 1
        # CPU 用と GPU 用は、同じ名前のモジュールを入れる。入れ替えるときは、先に両方を外す
        try:
            os.remove(_stamp_path())
        except OSError:
            pass
        subprocess.call(pip + ["uninstall", "--quiet", "--yes", ORT_CPU, ORT_GPU])
    r, err = _pip(pip, ["install", "--quiet", *install_requirements(deps, gpu)])
    if r == 0 and _healthy(py, IMPORT_CHECK):
        _write_stamp(deps, gpu)
        return 0
    hint = pip_failure_hint(err)
    if swap:
        r2, _ = _pip(pip, ["install", "--quiet", *install_requirements(deps, not gpu)])
        if r2 == 0 and _healthy(py, IMPORT_CHECK):
            _write_stamp(deps, not gpu)
            _say("  pip が %s を入れられませんでした(終了コード %s)。%s %s に戻したので、検索はこれまでどおり動きます。"
                 % (_ort_name_ja(gpu), r, hint, _ort_name_ja(not gpu)))
            return 1
        if r == 0 and r2 == 0:
            return INSTALLED_BUT_BROKEN
        _say("  pip が %s を入れられず(終了コード %s)、%s にも戻せませんでした。%s setup が済むまで、検索は動きません。"
             "`%s --cpu` で CPU 版を入れ直せます。" % (_ort_name_ja(gpu), r, _ort_name_ja(not gpu), hint, setup_command()))
        return 1
    if r == 0:
        return INSTALLED_BUT_BROKEN
    _say("  pip が失敗しました(終了コード %s)。%s" % (r, hint))
    return 1


def _setup(argv):
    report_model = "--no-model" not in argv
    if not python_supported(sys.version_info):
        _say(python_range_message())
        return 2
    deps = dependencies()
    if not deps:
        _say("依存の一覧を読めません: " + PYPROJECT)
        return 2
    rt = runtime_dir()
    venv = os.path.join(rt, "venv")
    _say("== context-foundation の用意(setup)")
    _say("  利用者ごとの置き場: " + rt)
    if long_paths_disabled() and len(os.path.abspath(venv)) + VENV_DEEPEST > WINDOWS_MAX_PATH:
        _say("  注意: 置き場のパスが長く(%d 文字)、Windows の長いパスが無効なので、pip が「No such file or directory」"
             "で失敗することがあります。そのときは、CF_HOME を短いフォルダ(C:\\cf など)にするか、長いパスを有効にして"
             "から、もう一度 setup を実行してください。" % len(os.path.abspath(venv)))
    # GPU の選び方は、覚え書きを消す(仮想環境を作り直す)前に 1 回だけ決める。作り直しで --gpu の選び方を失わないため
    gpu = wants_gpu(argv, _read_stamp())
    py = _venv_python(venv)
    if py is not None and not _healthy(py, "import pip"):
        _say("  仮想環境が壊れています(前の setup が途中で止まったか、その Python が消された)。作り直します ...")
        py = None
    for attempt in (1, 2):
        if py is None:
            _say("  仮想環境を作ります ...")
            try:
                _keep_only_gpu_choice(gpu)
            except OSError:
                pass
            r = subprocess.call([sys.executable, "-m", "venv", "--clear", venv])
            py = _venv_python(venv)
            if r != 0 or py is None:
                _say("  仮想環境を作れませんでした(終了コード %s)" % r)
                return 1
        stamp = _read_stamp()
        if stamp.get("deps_hash") == deps_hash(deps) and bool(stamp.get("gpu")) == gpu and _healthy(py, IMPORT_CHECK):
            _say("  Python のパッケージ: 入っています" + ("(onnxruntime-directml、GPU 用)" if gpu else ""))
            break
        _say("  Python のパッケージを PyPI から入れます(初めては約 200 MB)...")
        r = _install(py, deps, stamp, gpu)
        if r == 0:
            _say("  Python のパッケージ: 入れました" + ("(onnxruntime-directml、GPU 用)" if gpu else ""))
            break
        if r != INSTALLED_BUT_BROKEN:
            return 1
        why = _import_error(py)
        if attempt == 2:
            _say("  pip はパッケージを入れましたが、読み込めません(%s)。フォルダ %s を消してから、もう一度 setup を実行"
                 "してください。それでも直らなければ、Python を入れ直してください。" % (why, venv))
            return 1
        # pip は dist-info だけを見て「入っている」とみなすので、入れ直さない。仮想環境ごと作り直す(1 回だけ)
        _say("  入れたパッケージを読み込めません(%s。仮想環境の Python が入れ替わった見込み)。仮想環境を作り直します ..."
             % why)
        py = None
    if gpu and not _healthy(py, GPU_CHECK):
        _say("  注意: onnxruntime-directml は入りましたが、この PC では DirectML を使えないと報告しています。"
             "索引づくりは CPU で計算します。")
    # 埋め込みモデルは取得しない(OSS を利用者の PC に勝手に入れない)。有無と入手先だけを出す
    if report_model:
        _say(model_report(_setup_model_info(py)))
    _say("用意ができました。検索は、索引を作った作業フォルダでだけ動きます(索引は自動では作りません)。作るときは、その"
         "作業フォルダで: " + entry_command()
         + " index <フォルダ> [<フォルダ> ...](Copilot では、/context-find の画面の「設定」からも作れます)\n"
         + SETUP_NEW_SESSION_NOTE)
    return 0


# 用意の前の MCP サーバーが答えられる仕様の版。新しいものが先。src/context_foundation/mcp_server.py の
# PROTOCOL_VERSIONS と同じにする(用意の前は、パッケージを読めないので、ここにも持つ)
MCP_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def serve_not_ready(reason="not set up", kind=""):
    """用意(setup)が済んでいない PC で、MCP サーバーとして起動されたとき。

    プラグインは MCP サーバーも一緒に登録するので、用意の前でも起動される。ここで誤りの文を標準出力に書いて
    終わると、エージェントの側では「サーバーが壊れている」としか見えない。そこで、道具を 1 つも出さない
    サーバーとして答え続ける(用意のしかたは、索引のある作業フォルダでだけ、始めの 1 文が伝える)。標準ライブラリだけで動く。
    理由は、標準エラー(ホストの MCP のログに残る)と、道具を呼ばれたときの誤りの文に書く。
    """
    # コマンドの直後に句点を置かない(POSIX の直し方は `pip install -e .` で終わり、`-e ..` と読めてしまう)
    text = ("context-foundation is " + reason + " on this PC. Ask the user, then run: " + repair_command(kind) +
            "\nThe search tool appears in a new session after that.")
    sys.stderr.write(text + "\n")
    sys.stderr.flush()
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    while True:
        line = stdin.readline()
        if not line:
            return 0
        try:                                          # NaN・Infinity は JSON ではない。深い入れ子の行でも落ちない
            msg = json.loads(line.decode("utf-8"), parse_constant=_not_json)
        except (ValueError, RecursionError):
            continue
        if not isinstance(msg, dict) or msg.get("id") is None or not msg.get("method"):
            continue                                  # 通知には答えない
        method, params = msg["method"], msg.get("params")
        reply = {"jsonrpc": "2.0", "id": msg["id"]}
        if method == "initialize":
            want = params.get("protocolVersion") if isinstance(params, dict) else None
            if want not in MCP_PROTOCOL_VERSIONS:     # 知らない版を、そのまま返さない(対応していると読まれる)
                want = MCP_PROTOCOL_VERSIONS[0]
            reply["result"] = {"protocolVersion": want,
                               "capabilities": {"tools": {"listChanged": False}},
                               "serverInfo": {"name": "context-foundation", "version": "0"}}
        elif method == "ping":
            reply["result"] = {}
        elif method == "tools/list":
            reply["result"] = {"tools": []}
        else:
            reply["error"] = {"code": -32601, "message": text}
        try:                                          # 標準出力には JSON の行だけを書く(id が 1e999 などなら答えない)
            out = json.dumps(reply, allow_nan=False).encode("utf-8")
        except (ValueError, RecursionError):
            continue
        stdout.write(out + b"\n")
        stdout.flush()


def _not_json(name):
    raise ValueError("not JSON: " + name)


def which_on_path(name):
    """PATH の項目だけを順に見て、実行ファイル name を探す。shutil.which と違い、Windows でも今のフォルダを見ない
    (作業フォルダに置かれた python.bat などを起動しないため)。空の項目と相対の項目も飛ばす。"""
    exts = [""]
    if os.name == "nt":
        pathext = [e for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep) if e]
        if os.path.splitext(name)[1].lower() not in [e.lower() for e in pathext]:
            exts = pathext
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not folder or not os.path.isabs(folder):
            continue
        for ext in exts:
            p = os.path.join(folder, name + ext)
            if os.path.exists(p) and not os.path.isdir(p) and os.access(p, os.X_OK):
                return p
    return None


# PATH の `python` で Python が起動しないときの直し方(where が出す。setup.bat は同じことを日本語で書く)
PATH_PYTHON_FIX = ("The Copilot MCP server and session hook start with `python`, so Copilot gets no search tool. "
                   "Add Python to PATH (the python.org installer has the option \"Add python.exe to PATH\").")
STORE_ALIAS_NOTE = ("This is the Windows shortcut that offers Python from the Microsoft Store, not Python. "
                    + PATH_PYTHON_FIX + " Or turn off python.exe under Settings > Apps > Advanced app settings > "
                    "App execution aliases, so that the Python on PATH is found.")


def is_store_alias(exe):
    """Windows の、Microsoft Store へ案内する python.exe(%LOCALAPPDATA%\\Microsoft\\WindowsApps の)か。
    Store から入れた Python もここに置かれるので、起動しなかったときにだけ使う。"""
    return os.name == "nt" and os.path.basename(os.path.dirname(exe)).lower() == "windowsapps"


def _python_version(exe):
    """その python の版("3.13.1")。起動できなければ None。"""
    try:
        p = subprocess.run([exe, "-I", "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])"],
                           capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    out = (p.stdout or "").strip()
    return out if p.returncode == 0 and re.fullmatch(r"\d+\.\d+\.\d+", out) else None


# where から、仮想環境の python で動かす: 今のフォルダの設定で使うモデルが、手元にあるか
MODEL_CHECK = r"""
import sys
sys.path.insert(0, sys.argv[1])
try:
    from context_foundation.config import EmbeddingConfig, find_config, load_config
    from context_foundation.embed import ModelUnavailable, model_files, model_folder, resolve_model
    path = find_config(None)
    emb = load_config(path).embedding if path else EmbeddingConfig()
    if not emb.enabled:
        print("not used (embedding is off in " + str(path) + ")")
        raise SystemExit(0)
    spec = resolve_model(emb)
    by_use = getattr(spec, "model_dir_source", "") == "user"
    try:
        model_files(spec)
        print("present: " + spec.name + "  " + str(model_folder(spec)) + ("  (set with `model use`)" if by_use else ""))
    except ModelUnavailable:
        print("missing: " + spec.name + "  " + str(model_folder(spec)) +
              ("  (the folder set with `model use` no longer has the model files. Check it and run "
               "`model use \"<folder>\"` again, or `model forget`. Without it, search is keyword-only)" if by_use else
               "  (not installed. Setup does not install it; to use it, check its source and licence, then run "
               "`model download`, or `model use \"<folder>\"` if it is already on this PC. Without it, search is "
               "keyword-only)"))
except SystemExit:
    raise
except Exception as e:
    print("unknown (" + type(e).__name__ + ": " + (str(e).splitlines() or [""])[0] + ")")
"""


# setup から、仮想環境の python で動かす: 既定のモデル(今のフォルダの設定があればそのモデル)が手元にあるか。
# 取得はしない。1 行の JSON を書く
MODEL_SETUP_CHECK = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
out = {}
try:
    from context_foundation.config import EmbeddingConfig, find_config, load_config
    from context_foundation.embed import MODEL_PRESETS, ModelUnavailable, model_files, model_folder, resolve_model
    path = find_config(None)
    emb = load_config(path).embedding if path else EmbeddingConfig()
    if not emb.enabled:
        out = {"state": "off", "config": str(path)}
    else:
        spec = resolve_model(emb)
        p = MODEL_PRESETS.get(spec.name)
        size = sum(p.files[n][0] for n in (spec.onnx_file, spec.tokenizer_file) if n in p.files) if p else 0
        out = {"name": spec.name, "license": spec.license, "size_mb": round(size / 1e6),
               "url": "" if spec.model_dir else "https://huggingface.co/" + spec.repo,
               "folder": str(model_folder(spec)), "own_folder": bool(spec.model_dir),
               "dir_source": spec.model_dir_source}
        try:
            model_files(spec)
            out["state"] = "installed"
        except ModelUnavailable:
            out["state"] = "missing"
except Exception as e:
    out = {"state": "unknown", "error": type(e).__name__ + ": " + (str(e).splitlines() or [""])[0]}
print(json.dumps(out, ensure_ascii=False))
"""


def _setup_model_info(py):
    """setup の終わりに出す、埋め込みモデルの有無(取得はしない)。読めなければ state が unknown。"""
    try:
        p = subprocess.run([py, "-I", "-X", "utf8", "-c", MODEL_SETUP_CHECK, SRC], capture_output=True, timeout=120)
        lines = (p.stdout or b"").decode("utf-8", "replace").strip().splitlines()
        info = json.loads(lines[-1]) if lines else {}
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return {"state": "unknown", "error": str(e)}
    return info if isinstance(info, dict) and info.get("state") else {"state": "unknown",
                                                                      "error": "終了コード %s" % p.returncode}


def model_report(info):
    """setup が出す、埋め込みモデルの行。入っていなければ、入手先と、利用者が自分で取得するコマンドを書く。
    頭の行(「  埋め込みモデル: 」)の形は、スモークテスト(.github/scripts/plugin_smoke.py)が読む。"""
    state = info.get("state")
    if state == "installed":
        return "  埋め込みモデル: 入っています(" + info.get("name", "") + "、" + info.get("folder", "") + ")"
    if state == "off":
        return "  埋め込みモデル: 使いません(" + info.get("config", "") + " で、埋め込みを切っています)"
    if state == "unknown":
        return ("  埋め込みモデル: 分かりません(" + info.get("error", "") + ")。`" + entry_command() + " model info` "
                "で確かめられます。")
    by_use = info.get("dir_source") == "user"
    where_from = ("入手先 " + info.get("url", "") if not info.get("own_folder")
                  else "`model use` で覚えたフォルダ: " + info.get("folder", "") if by_use
                  else "[embedding] model_dir のフォルダ: " + info.get("folder", ""))
    about = [info.get("name", ""), "ライセンス " + (info.get("license") or "不明")]
    if info.get("size_mb"):
        about.append("約 %s MB" % info["size_mb"])
    lines = ["  埋め込みモデル: インストールされていません(" + "、".join(about + [where_from]) + ")",
             "    setup では入れません。PyPI の外の OSS で、使ってよいかは、この PC の環境(ライセンス・利用の条件・"
             "ネットワーク)によるためです。入るまで、検索は keyword(BM25)だけです。"]
    if by_use:
        lines.append("    そのフォルダに、モデルのファイルがもうありません。確かめてから、次を実行します: " + entry_command() +
                     ' model use "<フォルダ>"(使うのをやめるなら `model forget`)')
    elif info.get("own_folder"):
        lines.append("    使うには、そのフォルダにモデルのファイルを置きます。")
    else:
        lines.append("    使うには、モデルの入手先とライセンスを確かめてから、次を実行します: " + entry_command() +
                     " model download")
        lines.append("    この PC にモデルが置いてあれば、代わりに次を実行します: " + entry_command() +
                     ' model use "<フォルダ>"')
    return "\n".join(lines)


def _model_state(py):
    # -I は PYTHONIOENCODING を見ないので、子の標準出力は -X utf8 で UTF-8 にする(日本語の設定の誤りやパスを読めるように)
    try:
        p = subprocess.run([py, "-I", "-X", "utf8", "-c", MODEL_CHECK, SRC], capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        return "unknown (" + str(e) + ")"
    out = (p.stdout or b"").decode("utf-8", "replace").strip()
    return out or "unknown (exit code %s)" % p.returncode


def _index_state(start):
    path = find_index(start)
    if path is None:
        return "none (no .cf" + os.sep + "index.db in " + os.path.abspath(start) + " or above it)"
    try:
        built = time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(path)))
    except OSError:
        built = "?"
    return path + "  (written " + built + ")"


def where():
    """使う python と置き場、モデル、索引を 1 回で出す(検索の道具が出ない・効かないときに確かめる)。"""
    py, kind, reason = find_python()
    _say("ctxf.py:   " + os.path.abspath(__file__))
    _say("launcher:  " + sys.executable + "  (Python " + sys.version.split()[0] + ")")
    on_path = which_on_path("python")
    if on_path:
        ver = _python_version(on_path)
        _say("PATH python: " + on_path + "  (" + ("Python " + ver if ver else "does not start") + ")")
        if not ver:
            _say("  " + PATH_PYTHON_FIX if not is_store_alias(on_path) else "  " + STORE_ALIAS_NOTE)
    else:
        _say("PATH python: none. " + PATH_PYTHON_FIX)
    _say("python:    " + (py + "  (" + kind + ")" if py else "none: " + reason))
    stamp = _read_stamp()
    rt = runtime_dir()
    if stamp.get("deps_hash"):
        rt += "  (set up with Python " + str(stamp.get("python") or "?") + ", " + _ort_name(bool(stamp.get("gpu"))) + ")"
    _say("runtime:   " + rt)
    _say("model:     " + (_model_state(py) if py else "unknown (needs the setup first)"))
    _say("index:     " + _index_state(os.getcwd()))
    session = os.environ.get("COPILOT_SESSION_CWD")
    if session:
        _say("index (COPILOT_SESSION_CWD): " + _index_state(session))
    _say("setup:     " + repair_command(kind))
    return 0 if py else 4


LAUNCHER_HELP = """context-foundation launcher. Its own commands:
  setup [--no-model] [--gpu | --cpu]   install the Python packages; reports the model (setup --help says more)
  where                                show the Python, runtime folder, model and index in use (troubleshooting)
  session-hint [--mcp]                 used by the Copilot sessionStart hook (also starts a background index update)
  path-hint [--mcp]                    used by the Copilot postToolUse hook: notes another folder's own index
  auto-index-start [<folder>]          used by the Copilot CLI extension: starts the same background index update
  ui ...                               the search page. Before setup it opens a page that can run setup (0.7.5)
Every other command goes to the tool:"""
# Windows の仮想環境の python.exe が、仮想環境を作った python を見つけられないときの終了コード
VENV_LAUNCHER_LOST = 103


def run_inner(argv):
    """仮想環境の python で動いているとき: 隣の src からパッケージを読み、CLI を動かす。
    .bat から直接 --run で呼ばれたときは、文面が案内するコマンドを、この python とこの入口の形にする。"""
    os.environ.setdefault("CF_ENTRY", '"' + sys.executable + '" -I "' + os.path.abspath(__file__) + '" --run')
    os.environ.setdefault("CF_LAUNCHER", os.path.abspath(__file__))
    sys.path.insert(0, SRC)
    try:
        from context_foundation.cli import main as cli_main
    except ImportError as e:
        if _own_import_error(e):
            raise
        return _import_failed(e)
    if argv[:1] == ["serve"]:
        return cli_main(argv)    # serve は、標準入力を読む前の import の失敗だけを、自分で VENV_IMPORT_FAILED にする
    try:
        return cli_main(argv)
    except ImportError as e:     # 依存のパッケージを読めない(仮想環境の python が別の版に替わったなど)
        if _own_import_error(e):
            raise
        return _import_failed(e)


def _own_import_error(e):
    """隣の src にある道具そのものの import の誤り(名前の取り違えなど)か。依存を読めないのではないので、
    「用意をやり直す」とは言わずに traceback を残す。"""
    return ((getattr(e, "name", None) or "").split(".")[0] == "context_foundation"
            and os.path.isdir(os.path.join(SRC, "context_foundation")))


def _import_failed(e):
    sys.stderr.write("context-foundation cannot load a package it needs (" + type(e).__name__ + ": " + str(e) + ")\n")
    sys.stderr.flush()
    return VENV_IMPORT_FAILED



# ---- 検索の画面(ui)の見張り役(0.7.5 から)
#
# ui は、この入口が見張りながら動かす。用意(setup)が済んでいれば、今までどおり仮想環境の python で動かす。
# 済んでいなければ、標準ライブラリだけで動く「用意の前の画面」を、この入口と同じ python で動かす(画面から用意を
# 始められる)。子が UI_RESTART で終わったら、用意の様子を見直して、同じ番号・同じ合言葉で起こし直す(開いている
# 画面の URL は、そのまま使える)。
#   - 合言葉は、ここで作って環境変数で子に渡す(コマンド行には出さない)
#   - 子は、待ち受けた番号を UI_HANDOVER_ENV のファイルに書く。起こし直すときは、その番号を --port で渡す
#   - 用意が済んでいる画面から用意をやり直すとき(GPU と CPU の入れ替えなど)は、画面のサーバーが頼みのファイル
#     (ui_setup_request_path)を書いて UI_RESTART で終わる。仮想環境の python が動いたままでは、その仮想環境を
#     書き直せないため。用意の前の画面が、そのファイルを読んで用意を始める。頼みには、合言葉のハッシュを印として
#     付け、頼んだ画面の見張り役だけが拾う
UI_RESTART = 75
UI_BARE_ENV = "CF_UI_BARE"                 # 値は、用意の前の画面で動かすわけ(下の UI_BARE_REASONS)
UI_KIND_ENV = "CF_UI_KIND"                 # 仮想環境の python が、どこのものか(runtime・local_venv・custom)
UI_TOKEN_ENV = "CF_UI_TOKEN"
UI_HANDOVER_ENV = "CF_UI_HANDOVER"
UI_RESTARTED_ENV = "CF_UI_RESTARTED"       # 起こし直した子(用意ができた知らせを、もう一度は出さない)
UI_SETUP_REQUEST = "ui-setup-request.json"
UI_RESTART_LIMIT = 5                       # すぐ終わる起こし直しが続いたら、やめる回数
UI_RESTART_QUICK_SECONDS = 3.0


def ui_setup_request_path():
    return os.path.join(runtime_dir(), UI_SETUP_REQUEST)


def ui_requested(token):
    """この見張り役が見ている画面から、用意のやり直しを頼まれているか(頼みのファイルの印が、この合言葉のもの)。"""
    try:
        with open(ui_setup_request_path(), encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return False
    return isinstance(raw, dict) and raw.get("session") == hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def ui_bare_reason(reason):
    """find_python の理由(英語の文)を、画面に渡す短い名前にする。"""
    if reason == PYTHON_LOST:
        return "python_lost"
    if reason == PACKAGES_LOST:
        return "packages_lost"
    if reason.startswith("not set up completely"):
        return "unfinished"
    if reason.startswith("set up for an older version"):
        return "outdated"
    return "not_set_up"


def ui_bare_python():
    """用意の前の画面を動かす python(標準ライブラリだけで動く。tomllib が要るので 3.11 から)。無ければ None。"""
    if tuple(sys.version_info[:2]) >= MIN_PYTHON:
        return sys.executable
    found = find_supported_python()
    return found[0] if found else None


def ui_with_port(argv, port):
    """ui の引数の --port を、port に置き換える(無ければ足す)。"""
    out, skip = [], False
    for a in argv:
        if skip:
            skip = False
            continue
        if a == "--port":
            skip = True
            continue
        if a.startswith("--port="):
            continue
        out.append(a)
    return out + ["--port", str(port)]


def _ui_handover_port(path):
    try:
        with open(path, encoding="utf-8") as f:
            port = json.load(f).get("port")
    except (OSError, ValueError, AttributeError):
        return None
    return port if isinstance(port, int) and 0 < port < 65536 else None


UI_HANDOVER_PREFIX = "cf-ui-"
UI_HANDOVER_OLD_SECONDS = 30 * 86400       # 見張り役の pid が名前に無い(0.8.0 までの)引き継ぎのファイルを、消すまでの時間


def _ui_sweep_handovers(folder):
    """止められた見張り役が残した、引き継ぎのファイルを消す。拡張は、終わるときに見張り役をプロセスごと止めるので、
    見張り役は自分のファイルを消せない(0.8.0 までは、検索の画面を開くたびに 1 つ残った)。
    名前に入れた pid のプロセスがもう無いものと、pid の無い古いものだけを消す。"""
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        m = re.fullmatch(re.escape(UI_HANDOVER_PREFIX) + r"(?:(\d{1,10})-)?[A-Za-z0-9_]+\.json", name)
        if not m:
            continue
        path = os.path.join(folder, name)
        try:
            if m.group(1):
                gone = int(m.group(1)) != os.getpid() and _pid_alive(int(m.group(1))) is False
            else:
                gone = time.time() - os.stat(path).st_mtime > UI_HANDOVER_OLD_SECONDS
            if gone:
                os.remove(path)
        except OSError:
            pass


def ui(argv):
    """検索の画面を、見張りながら動かす(上の説明)。終了コードは、最後の子のもの。隣の .venv が壊れているときと、
    用意の前の画面を動かせる python が無いときは、今までどおり 4。"""
    import secrets
    import tempfile
    me = os.path.abspath(__file__)
    _ui_sweep_handovers(tempfile.gettempdir())
    fd, handover = tempfile.mkstemp(prefix=UI_HANDOVER_PREFIX + str(os.getpid()) + "-", suffix=".json")
    os.close(fd)
    env = dict(os.environ)
    env[UI_TOKEN_ENV] = secrets.token_urlsafe(32)
    env[UI_HANDOVER_ENV] = handover
    env.pop(UI_BARE_ENV, None)
    hold = ""                    # 用意が済んでいるように見えても、用意の前の画面で動かすわけ
    quick = 0
    try:
        while True:
            py, kind, reason = find_python()
            requested = ui_requested(env[UI_TOKEN_ENV])
            t0 = time.monotonic()
            if py is not None and not hold and not (requested and kind == "runtime"):
                name = {"runtime": "runtime", LOCAL_VENV: "local_venv"}.get(kind, "custom")
                try:
                    rc = _run_child([py, "-I", me, "--run"] + argv, env=dict(env, **{UI_KIND_ENV: name}))
                except OSError as e:
                    sys.stdout.write("context-foundation could not start (" + str(e) + "). Search with grep meanwhile.\n")
                    return 4
                lost = None
                if rc == VENV_LAUNCHER_LOST and os.name == "nt":
                    lost = PYTHON_LOST
                elif rc == VENV_IMPORT_FAILED:
                    lost = PACKAGES_LOST
                if lost and kind == "runtime":
                    hold = ui_bare_reason(lost)      # 用意をやり直せば直る。用意の前の画面を出す
                    continue
                if lost and kind != "CF_PYTHON":
                    sys.stdout.write(not_ready_message(lost, kind))
                    return 4
            else:
                bare = None if kind == LOCAL_VENV else ui_bare_python()
                if bare is None:
                    if requested:                    # 読む画面を起こせない。頼みを残さない
                        try:
                            os.remove(ui_setup_request_path())
                        except OSError:
                            pass
                    sys.stdout.write(not_ready_message(reason or hold or "not set up", kind))
                    return 4
                why = hold or ("requested" if py is not None else ui_bare_reason(reason))
                try:
                    rc = _run_child([bare, "-I", me, "--run"] + argv, env=dict(env, **{UI_BARE_ENV: why}))
                except OSError as e:
                    sys.stdout.write("context-foundation could not start (" + str(e) + ").\n")
                    return 4
                hold = ""
            if rc != UI_RESTART:
                return rc
            quick = quick + 1 if time.monotonic() - t0 < UI_RESTART_QUICK_SECONDS else 0
            port = _ui_handover_port(handover)
            if port is None or quick >= UI_RESTART_LIMIT:
                sys.stderr.write("context-foundation: the search page could not be restarted.\n")
                return 1
            argv = ui_with_port(argv, port)
            env[UI_RESTARTED_ENV] = "1"
    finally:
        try:
            os.remove(handover)
        except OSError:
            pass


def _wait(child):
    """子の終わりを待って、終了コードを返す。Windows の wait() は、時間を決めないと Ctrl+C で割り込めない
    (子が終わるまで KeyboardInterrupt が上がらない)ので、短い間隔で待ち直す。"""
    while True:
        try:
            return child.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            pass


def _run_child(cmd, env=None):
    """子を起こして終わりを待ち、終了コードを返す。起こせなければ OSError。"""
    child = subprocess.Popen(cmd, **({} if env is None else {"env": env}))
    try:
        return _wait(child)
    except KeyboardInterrupt:
        # Ctrl+C は子にも届いている。子を止めずに後始末(途中までの埋め込みを書き残すなど)を待ち、子の終了コード
        # (130)を返す。2 回目の Ctrl+C では、子を残さないように止めてから上げる
        try:
            return _wait(child)
        except KeyboardInterrupt:
            child.kill()
            child.wait()
            raise


STOPPED = 0xFFFFFFFF     # Windows で、PowerShell の Stop-Process(.NET の Process.Kill)で止められたときの終了コード


def _died(rc):
    """子が、自分で終わったのではなく、部品の中で異常終了したか(終了コードで見る)。人が止めたもの(Ctrl+C、終わらせる信号、
    Stop-Process)は入れない。"""
    if os.name == "nt":
        return rc >= 0x80000000 and rc not in (0xC000013A, STOPPED)     # NTSTATUS の誤り。0xC000013A は Ctrl+C
    return rc < 0 and -rc not in (1, 2, 15)              # SIGHUP・SIGINT・SIGTERM


def _say_index_died(rc):
    """索引づくりが途中で消えたことを書いて、終了コードを返す(1)。構文の解析器のように、何も書かずに消える部品がある。
    Windows の異常終了の数は、cmd の `if errorlevel 1` では成功と区別できない(負の数になる)ので、そのままは返さない。"""
    code = "0x%08X" % rc if rc >= 0 else str(rc)
    sys.stderr.write("索引づくりが途中で止まりました(プログラムの異常終了。終了コード " + code + ")。PC のメモリが足りないとき"
                     "に、起きることがあります。\nほかのプログラムを閉じてから、もう一度実行してください。前の索引があれば、"
                     "そのまま使えます。\n")
    return 1


def _say_not_ready(argv, reason, kind):
    """用意が済んでいないことを書いて、終了コードを返す(4)。エージェントが索引の無い作業フォルダで呼んだときは、索引が
    無いことだけを書く(3。CLI の EXIT_NO_INDEX と同じ)。"""
    quiet = no_index_for_agent(argv)
    sys.stdout.write(not_ready_message(reason, kind) if quiet is None else quiet)
    return 4 if quiet is None else 3


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    argv = sys.argv[1:]
    if argv[:1] == ["--run"]:
        return run_inner(argv[1:])
    os.environ["CF_ENTRY"] = entry_command()     # 子が出す文面は、この入口の呼び方でコマンドを案内する
    os.environ["CF_LAUNCHER"] = os.path.abspath(__file__)     # 画面のサーバーが、用意の様子を読み、用意を起こす
    if argv[:1] == ["session-hint"]:
        return session_hint(mcp="--mcp" in argv[1:])
    if argv[:1] == ["path-hint"]:
        return path_hint(mcp="--mcp" in argv[1:])
    if argv[:1] == ["auto-index-start"]:
        return auto_index_start(argv[1:])
    if argv[:1] == ["setup"]:
        return setup(argv[1:])
    if argv[:1] == ["where"]:
        return where()
    if argv[:1] == ["ui"] and not any(a in ("-h", "--help") for a in argv[1:]):
        return ui(argv)
    if not argv or argv[0] in ("-h", "--help"):
        _say(LAUNCHER_HELP)
        argv = ["--help"]
    py, kind, reason = find_python()
    if py is None:
        if argv[:1] == ["serve"]:
            return serve_not_ready(reason, kind)
        return _say_not_ready(argv, reason, kind)
    try:
        rc = _run_child([py, "-I", os.path.abspath(__file__), "--run"] + argv)
    except OSError as e:
        sys.stdout.write("context-foundation could not start (" + str(e) + "). Search with grep meanwhile.\n")
        return 4
    lost = None
    if rc == VENV_LAUNCHER_LOST and os.name == "nt":
        lost = PYTHON_LOST       # 仮想環境を作った python が消えた(pyvenv.cfg から前もって気づけなかった)
    elif rc == VENV_IMPORT_FAILED:
        lost = PACKAGES_LOST     # 子が、要るパッケージを読めなかった(理由は子が標準エラーに書いた)
    if lost and kind != "CF_PYTHON":
        # どちらのときも、子は標準入力を読む前に終わっている
        if argv[:1] == ["serve"]:
            return serve_not_ready(lost, kind)
        return _say_not_ready(argv, lost, kind)
    if argv[:1] == ["index"] or argv[:2] == ["wizard", "index"]:
        if _died(rc):
            return _say_index_died(rc)
        if rc == STOPPED:
            return 1             # そのまま返すと -1 になり、cmd の `if errorlevel 1` で成功と区別できない
    return rc


if __name__ == "__main__":
    sys.exit(main())
