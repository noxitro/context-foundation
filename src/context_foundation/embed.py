"""埋め込み(意味検索のベクトル)を、手元の CPU で計算する。

- モデルは ONNX の形のものを onnxruntime で動かす(PyTorch は使わない)。外部の API は呼ばない
- モデルの取得は、利用者が明示的に頼んだときだけ(`ctxf model download`、索引づくりの `--download`)。
  setup・検索・索引づくりでは取得しない(PyPI の外の OSS なので、使ってよいかは利用者の環境で確かめる)。
  モデルが無ければ「インストールされていません」と知らせ、呼び出し側が keyword だけに切り替える
- モデルは設定で差し替えられる。既定の候補は、下の MODEL_PRESETS(入手先・版・ライセンス・大きさを固定)
- 索引づくりの埋め込みは、入っている onnxruntime に GPU の実行先があれば、GPU で計算する(GPU_PROVIDERS)。
  検索のときの質問の埋め込みは、いつも CPU(短い文 1 つなので速さは変わらず、GPU のセッションは作るのが遅い)
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np

from . import command_hint
from .config import EmbeddingConfig


class ModelUnavailable(Exception):
    """モデルが手元に無い・読めない。文面は利用者に見せる。"""


class ModelNeedsMemory(ModelUnavailable):
    """モデルは手元にあるが、PC のメモリが足りずに読めない。"""


class EmbedRunError(RuntimeError):
    """埋め込みの計算(モデルの実行)が誤りになった。文面は、わけを 1 行にしたもの(利用者に見せる)。"""


ERROR_TEXT_LIMIT = 500


def error_text(e: BaseException) -> str:
    """誤りのわけを、1 行の文にして返す。

    onnxruntime は、OS が返した誤りの文を UTF-8 として読む。Windows の文は、その PC の文字コード(日本語の
    Windows なら cp932)なので、読めずに UnicodeDecodeError になり、もとのわけが見えなくなる(DirectML の実行の
    誤りで起きた)。そのときは、UnicodeDecodeError が持っている元のバイト列を、その PC の文字コードで読み直す。
    """
    raw = getattr(e, "object", None)
    if isinstance(e, UnicodeDecodeError) and isinstance(raw, (bytes, bytearray)):
        import locale
        try:
            text = bytes(raw).decode("mbcs" if os.name == "nt" else locale.getpreferredencoding(False), "replace")
        except LookupError:
            text = bytes(raw).decode("utf-8", "replace")
    elif isinstance(e, EmbedRunError):
        text = str(e)                      # すでに、わけを 1 行にしてある(型の名前は足さない)
    else:
        text = f"{type(e).__name__}: {e}"
    text = " ".join(text.split())
    if len(text) <= ERROR_TEXT_LIMIT:
        return text
    # 頭と末尾を残す(DirectML の誤りの文は、頭に場所、末尾に誤りの番号と OS の文が来る)
    head = ERROR_TEXT_LIMIT // 3
    return text[:head] + "…" + text[-(ERROR_TEXT_LIMIT - head):]


class GpuMemoryError(MemoryError):
    """GPU での実行が、割り当てに失敗した。PC のメモリが足りないときも、GPU のメモリが足りないときも、同じ誤りになる
    (DirectML の 8007000E)。"""


# onnxruntime は、割り当ての失敗を MemoryError にせず、文だけの誤りにして返す(文は、割り当てに上限を付けて確かめた。
# docs/design.md の「メモリが足りないとき」)。始めのものは C++ の std::bad_alloc で、いつも PC のメモリ。次のものは
# 計算先のメモリで、CPU で計算しているなら PC のメモリ
_BAD_ALLOC = re.compile(r"bad allocation|bad_alloc")
_NO_BUFFER = re.compile(r"\b8007000E\b|Failed to allocate memory for requested buffer")


def as_memory_error(e: BaseException, provider: str) -> MemoryError | None:
    """割り当ての失敗なら MemoryError(GPU の側かもしれなければ GpuMemoryError)、ほかの誤りなら None。
    e をそのままは返さない(受け取った側の変数と、e に付いている呼び出しの記録が互いをつかんで、読みかけのモデルの
    メモリが、すぐには放されなくなる)。"""
    if isinstance(e, MemoryError):
        return (GpuMemoryError if isinstance(e, GpuMemoryError) else MemoryError)(str(e))
    text = error_text(e)
    if _BAD_ALLOC.search(text):
        return MemoryError(text)
    if _NO_BUFFER.search(text):
        return MemoryError(text) if provider == CPU_PROVIDER else GpuMemoryError(text)
    return None


def _why(e: BaseException) -> str:
    """誤りのわけの 1 行目(知らせに添える短い形)。"""
    if isinstance(e, EmbedRunError):
        return str(e)
    first = (str(e).strip().splitlines() or [""])[0][:200]
    return f"{type(e).__name__}: {first}"


def _join_reasons(reasons: list[str]) -> str:
    """続けて起きた誤りのわけを、起きた順に並べる(同じ文は 1 度だけ)。始めのわけを、後のわけで消さない。"""
    seen: list[str] = []
    for r in reasons:
        if r and r not in seen:
            seen.append(r)
    return " → ".join(seen)


@dataclass(frozen=True)
class ModelPreset:
    repo: str                      # 配布元(Hugging Face)のリポジトリ
    revision: str                  # 固定するコミット
    onnx_file: str
    pooling: str                   # cls / mean
    dim: int
    license: str
    query_prefix: str = ""
    passage_prefix: str = ""
    tokenizer_file: str = "tokenizer.json"
    # ファイル名 → (バイト数, sha256)。取得したものを確かめる
    files: dict[str, tuple[int, str]] = field(default_factory=dict)
    note: str = ""


MODEL_PRESETS: dict[str, ModelPreset] = {
    "ibm-granite/granite-embedding-97m-multilingual-r2": ModelPreset(
        repo="ibm-granite/granite-embedding-97m-multilingual-r2",
        revision="835ad14087e140460703cf0fae09f97d469d65c2",
        onnx_file="onnx/model.onnx", pooling="cls", dim=384, license="Apache-2.0",
        files={
            "onnx/model.onnx": (390004608, "68e592b160673d30250824c1116bc6ab33f70efb22b97c9e1d7ce1e69c1c9d70"),
            "onnx/model_quint8_avx2.onnx": (98247878,
                                            "a6022dd8220ea6f6595562a1328ee216f4a94faa55362f2f4747c80f1e78772e"),
            "tokenizer.json": (25301672, "4f2842d568e2724370aec203652a42ac783c7937f8347a1a2cc7506d71f1582f"),
        },
        note="多言語(日本語を含む)とプログラムのコード(C・C++ など)で学習。97M パラメータ・384 次元"),
    "intfloat/multilingual-e5-small": ModelPreset(
        repo="intfloat/multilingual-e5-small",
        revision="614241f622f53c4eeff9890bdc4f31cfecc418b3",
        onnx_file="onnx/model.onnx", pooling="mean", dim=384, license="MIT",
        query_prefix="query: ", passage_prefix="passage: ",
        files={
            "onnx/model.onnx": (470268510, "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665"),
            "onnx/model_qint8_avx512_vnni.onnx": (118346824,
                                                  "dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88"),
            "tokenizer.json": (17082730, "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"),
        },
        note="多言語の汎用モデル。118M パラメータ・384 次元。入力は 512 トークンまで"),
}
# 既定は multilingual-e5-small。公開の C++ のコードで 2 つを比べると、英語の質問と、日本語に英語の語を足した
# 質問で、こちらのほうが上位に当たった。日本語だけの質問では、どちらも弱く、差は小さかった(docs/design.md)。
DEFAULT_MODEL = "intfloat/multilingual-e5-small"


@dataclass
class ModelSpec:
    """設定と既定値を合わせた、実際に使うモデルの指定。"""
    name: str
    repo: str
    revision: str
    onnx_file: str
    tokenizer_file: str
    pooling: str
    query_prefix: str
    passage_prefix: str
    max_tokens: int
    dim: int                       # 0 なら読み込んでから決まる
    license: str
    files: dict[str, tuple[int, str]]
    model_dir: str                 # 利用者が置いたフォルダ(空なら取得先のキャッシュ)
    cache_dir: str
    model_dir_source: str = ""     # model_dir の出どころ: "config"([embedding] model_dir)/ "user"(`model use`)


def data_home() -> Path:
    """利用者ごとの置き場(モデル・ctxf.py setup の仮想環境・.bat の覚え書き)。環境変数 CF_HOME で変えられる。
    ctxf.py の data_home と同じ決め方にする。"""
    env = os.environ.get("CF_HOME")
    if env:
        return Path(env)
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "context-foundation"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "context-foundation"


def default_cache_dir() -> Path:
    env = os.environ.get("CF_MODEL_CACHE")
    if env:
        return Path(env)
    if os.environ.get("CF_HOME") or os.name == "nt":
        return data_home() / "models"
    return Path.home() / ".cache" / "context-foundation" / "models"     # 0.1 と同じ場所(Windows 以外)


USER_SETTINGS_FILE = "settings.json"
USE_HINT = 'model use "<フォルダ>"'


def user_settings_path() -> Path:
    """利用者ごとの設定(どの作業フォルダにも効く)。`model use` で覚えたモデルの名前・フォルダ・ONNX のファイルを
    書く。環境変数 CF_SETTINGS で、ファイルの場所を変えられる(テストが、利用者の設定を読まないため)。"""
    env = os.environ.get("CF_SETTINGS")
    return Path(env) if env else data_home() / USER_SETTINGS_FILE


class SettingsUnreadable(ModelUnavailable):
    """利用者ごとの設定のファイルが、読めない形になっている。上書きしない。"""


def _read_user_settings(strict: bool = False) -> dict:
    """利用者ごとの設定。無ければ {}。壊れていれば、strict なら SettingsUnreadable、そうでなければ {}
    (検索や索引づくりは、設定が無いものとして動く。書き換えるときだけ止める)。"""
    path = user_settings_path()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as e:
        if strict:
            raise SettingsUnreadable(f"利用者ごとの設定 {path} を読めません({e})") from None
        return {}
    try:
        d = json.loads(text)
    except ValueError:
        d = None
    if not isinstance(d, dict):
        if strict:
            raise SettingsUnreadable(f"利用者ごとの設定 {path} が JSON の形ではないので、上書きしません。"
                                     "中身を直すか、ファイルを消してから、もう一度実行してください")
        return {}
    return d


def _str_map(d: dict, key: str) -> dict[str, str]:
    m = d.get(key)
    if not isinstance(m, dict):
        return {}
    return {k: v for k, v in m.items() if isinstance(k, str) and isinstance(v, str) and v}


def user_model_dirs() -> dict[str, str]:
    """`model use` で覚えた、モデルの名前 → 手元のフォルダ。"""
    return _str_map(_read_user_settings(), "model_dirs")


def user_model(st: dict | None = None) -> str:
    """`model use` で最後に選んだモデルの名前(作業フォルダの設定に model が無いときに使う)。既定の候補のモデル
    だけ(ほかのモデルは、作業フォルダの設定の pooling などが要る)。無ければ ""。"""
    st = _read_user_settings() if st is None else st
    name = st.get("model")
    ok = isinstance(name, str) and name in MODEL_PRESETS and name in _str_map(st, "model_dirs")
    return name if ok else ""


def save_user_model_dir(name: str, folder: str | None, onnx_file: str = "") -> Path:
    """モデル name の手元のフォルダを覚え、使うモデルにする(folder が None なら忘れる)。onnx_file は、既定と
    違う名前の ONNX を使うとき(フォルダからの相対パス)。書いた設定ファイルの場所を返す。"""
    st = _read_user_settings(strict=True)
    dirs, onnx = _str_map(st, "model_dirs"), _str_map(st, "onnx_files")
    if folder is None:
        dirs.pop(name, None)
        onnx.pop(name, None)
        if st.get("model") == name:
            st.pop("model")
    else:
        dirs[name] = folder
        if onnx_file:
            onnx[name] = onnx_file
        else:
            onnx.pop(name, None)
        if name in MODEL_PRESETS:      # 既定の候補でないモデルは、作業フォルダの設定(pooling など)が要るので選ばない
            st["model"] = name
    st["model_dirs"], st["onnx_files"] = dirs, onnx
    path = user_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    from .indexjob import _replace
    # 途中のファイルの名前に pid を入れる(2 つの画面から同時に書いても、互いの途中のファイルを踏まない)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    try:
        _replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    return path


def _config_path(value: str, base: str) -> str:
    """設定に書かれたフォルダ(model_dir・cache_dir)。相対なら、設定の作業フォルダ(base)から数えた絶対パスにする
    (今のフォルダには依らない)。base が無い(設定を読んでいない)ときは、そのまま。"""
    if not value:
        return value
    p = Path(value).expanduser()
    if p.is_absolute() or p.anchor or value.startswith("~"):   # 絶対パス・根から書いたもの・~ は、書いたまま
        return value
    return str(Path(base) / p) if base else value


def resolve_model(cfg: EmbeddingConfig, user_settings: bool = True) -> ModelSpec:
    """設定([embedding])と既定値から、使うモデルを決める。

    - モデル: 設定の model、`model use` で選んだモデル(設定に model_dir も onnx_file も無いときだけ)、既定の
      モデルの順
    - フォルダ: 設定の model_dir、`model use` で覚えたフォルダ、取得先のキャッシュの順
    - ONNX のファイル: 設定の onnx_file、`model use` で覚えたもの(フォルダの設定が無いときだけ)、既定の順

    user_settings が False なら、`model use` で覚えたものを読まない(`model use` が、覚え直すモデルを決めるとき)。"""
    st = _read_user_settings() if user_settings else {}
    dirs = _str_map(st, "model_dirs")
    # 設定がフォルダか ONNX を名指ししているときは、そのモデルは設定の model(無ければ既定のモデル)。`model use` で
    # 選んだモデルの設定(pooling・接頭辞・ファイルの名前)を、別のモデルのフォルダに当てない
    chosen = "" if cfg.model_dir or cfg.onnx_file else user_model(st)
    name = cfg.model or chosen or DEFAULT_MODEL
    p = MODEL_PRESETS.get(name)
    model_dir, source = _config_path(cfg.model_dir, cfg.base_dir), ("config" if cfg.model_dir else "")
    user_onnx = ""
    if not model_dir:
        model_dir = dirs.get(name, "")
        source = "user" if model_dir else ""
        user_onnx = _str_map(st, "onnx_files").get(name, "") if model_dir else ""
    onnx_file = cfg.onnx_file or user_onnx
    if p is None and not (cfg.pooling and (model_dir or onnx_file)):
        raise ModelUnavailable(
            f"モデル {name} は既定の候補にありません。[embedding] に pooling(cls / mean)と、"
            "onnx_file か model_dir を書いてください")
    return ModelSpec(
        name=name, repo=p.repo if p else name, revision=cfg.revision or (p.revision if p else "main"),
        onnx_file=onnx_file or (p.onnx_file if p else "onnx/model.onnx"),
        tokenizer_file=p.tokenizer_file if p else "tokenizer.json",
        pooling=cfg.pooling or (p.pooling if p else "mean"),
        query_prefix=cfg.query_prefix if cfg.query_prefix is not None else (p.query_prefix if p else ""),
        passage_prefix=cfg.passage_prefix if cfg.passage_prefix is not None else (p.passage_prefix if p else ""),
        max_tokens=cfg.max_tokens, dim=p.dim if p else 0, license=p.license if p else "",
        files=dict(p.files) if p else {}, model_dir=model_dir, cache_dir=_config_path(cfg.cache_dir, cfg.base_dir),
        model_dir_source=source)


def model_folder(spec: ModelSpec) -> Path:
    if spec.model_dir:
        return Path(spec.model_dir).expanduser()
    root = Path(spec.cache_dir).expanduser() if spec.cache_dir else default_cache_dir()
    return root / spec.repo.replace("/", "__") / spec.revision[:12]


def model_files(spec: ModelSpec) -> tuple[Path, Path]:
    """(ONNX, tokenizer.json) の場所。どちらかが無ければ ModelUnavailable。"""
    folder = model_folder(spec)
    onnx, tok = folder / spec.onnx_file, folder / spec.tokenizer_file
    if not onnx.is_file() and (folder / Path(spec.onnx_file).name).is_file():
        onnx = folder / Path(spec.onnx_file).name     # フォルダの直下に置かれた場合
    missing = [str(x) for x in (onnx, tok) if not x.is_file()]
    if missing and spec.model_dir_source == "user":
        redo = command_hint(USE_HINT)
        raise ModelUnavailable(
            f"`model use` で覚えたフォルダ {folder} に、埋め込みモデルのファイルがありません: " + ", ".join(missing) +
            f"\nフォルダを確かめて `{redo}` をやり直すか、"
            f"`{command_hint('model forget')}` で外してください。モデル無しでも keyword(BM25)の検索は使えます")
    if missing:
        raise ModelUnavailable(
            "埋め込みモデルがインストールされていません: " + ", ".join(missing) +
            "\nこのモデルは PyPI の外の OSS なので、setup では入れません。入手先とライセンスを確かめ、この PC で"
            f"使ってよければ `{command_hint('model download')}` で取得します。すでに手元にあれば "
            f"`{command_hint(USE_HINT)}` でそのフォルダを指定します。モデル無しでも keyword(BM25)の検索は使えます")
    return onnx, tok


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download_failure_message(name: str, e: Exception) -> str:
    """モデルの取得に失敗したときの文面。パスが長すぎて書けなかったときは、そう言う(いつも「ネットワーク」とは言わない)。

    hf_hub_download は、取得の途中のファイルを <フォルダ>/.cache/huggingface/download/ の下に、長い名前
    (<28 文字>=.<64 文字>.incomplete)で置く。Windows の長いパスが無効だと、そこで FileNotFoundError になる。"""
    first = (str(e).strip().splitlines() or [""])[0][:200]
    head = f"{name} を取得できませんでした({type(e).__name__}: {first})。"
    if os.name == "nt" and isinstance(e, OSError) and len(str(getattr(e, "filename", None) or "")) > 259:
        return (head + "取得の途中のファイルのパスが、Windows の上限(260 文字)を超えるようです。環境変数 CF_HOME を"
                "短いフォルダ(例 C:\\cf)にするか、Windows の長いパスを有効にしてから、もう一度取得してください")
    return head + "ネットワークかプロキシ(HTTPS_PROXY)の設定を確かめてから、もう一度取得してください"


def download_model(spec: ModelSpec, log=print) -> Path:
    """モデルを配布元(Hugging Face)から取得して、sha256 を確かめる。取得先のフォルダを返す。

    送るのは、取得するファイルの名前だけ(利用者のソースや質問は送らない)。
    """
    if spec.model_dir_source == "user":
        try:
            model_files(spec)
            log(f"`model use` で指定したフォルダにあります: {spec.model_dir}")
            return Path(spec.model_dir)
        except ModelUnavailable:
            pass
        raise ModelUnavailable(f"`model use` で手元のフォルダ({spec.model_dir})を使うように覚えているので、取得しません。"
                               f"取得するときは、先に `{command_hint('model forget')}` で外してください")
    if spec.model_dir:
        raise ModelUnavailable("[embedding] model_dir を指定しているときは、取得しません(そのフォルダに置いてください)")
    from huggingface_hub import hf_hub_download

    folder = model_folder(spec)
    folder.mkdir(parents=True, exist_ok=True)
    # 既定の候補は、誰でも取得できる公開のモデル。PC に保存された Hugging Face の鍵(利用者が分かる)を付けない。
    # 別の配布元(HF_ENDPOINT のミラー)は、鍵が要ることがあるので、そのまま
    from .rerank import RERANKER
    public = any(p.repo == spec.repo for p in (*MODEL_PRESETS.values(), RERANKER)) and not os.environ.get("HF_ENDPOINT")
    for name in (spec.onnx_file, spec.tokenizer_file):
        target = folder / name
        want = spec.files.get(name)
        if target.is_file() and (want is None or target.stat().st_size == want[0]):
            log(f"あります: {target}")
        else:
            size = f"(約 {want[0] / 1e6:.0f} MB)" if want else ""
            log(f"取得します: {spec.repo} {name} {size}")
            try:
                hf_hub_download(repo_id=spec.repo, filename=name, revision=spec.revision, local_dir=str(folder),
                                token=False if public else None)
            except Exception as e:      # 素の traceback では、何をすればよいかが分からないので、1 つの文にする
                raise ModelUnavailable(download_failure_message(name, e)) from None
        if want is not None:
            got = _sha256(target)
            if got != want[1]:
                target.unlink(missing_ok=True)
                raise ModelUnavailable(f"取得した {name} の sha256 が、控えてある値と違います(消しました)。取り直してください")
    (folder / "cf-model.json").write_text(json.dumps({
        "repo": spec.repo, "revision": spec.revision, "onnx_file": spec.onnx_file, "license": spec.license,
        "downloaded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, ensure_ascii=False, indent=1), encoding="utf-8")
    return folder


def _hf_snapshots(folder: Path, revision: str) -> list[Path]:
    """Hugging Face のキャッシュの形(models--<組織>--<名前>/snapshots/<コミット>/)なら、その snapshot の
    フォルダ(revision と同じものを先に、ほかは新しい順)。"""
    snaps = folder / "snapshots"
    if not snaps.is_dir():
        return []
    try:
        found = [d for d in snaps.iterdir() if d.is_dir()]
    except OSError:
        return []
    found.sort(key=lambda d: (d.name != revision, -d.stat().st_mtime))
    return found


def _find_onnx(base: Path, max_depth: int = 6, max_dirs: int = 5000, max_files: int = 200) -> tuple[list[Path], bool]:
    """base の下の .onnx ファイルと、上限で打ち切ったか(深さ・見るフォルダの数・見つける数に上限。ドライブの根を
    渡されても待たせない)。"""
    found: list[Path] = []
    seen = 0
    for root, dirs, files in os.walk(base, followlinks=True):
        seen += 1
        depth = len(Path(root).relative_to(base).parts)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".")) if depth < max_depth else []
        found += [Path(root) / f for f in sorted(files) if f.lower().endswith(".onnx")]
        if seen >= max_dirs or len(found) >= max_files:
            return found[:max_files], True
    return found, False


@dataclass(frozen=True)
class LocatedModel:
    folder: Path
    onnx_file: str = ""            # 既定と違う ONNX を使うとき(フォルダからの相対パス)。"" なら spec のもの


def locate_model_folder(given: str, spec: ModelSpec) -> LocatedModel:
    """利用者が入れたパスから、spec のモデル(ONNX と tokenizer.json)が入ったフォルダを探す。渡せるのは、モデルの
    フォルダ・その中のファイル(model.onnx や、量子化したものなど別の名前の .onnx)・Hugging Face のキャッシュの
    フォルダ(models--<組織>--<名前>)・それらの上のフォルダ(下にモデルが 1 つだけあるとき)。既定の名前の ONNX が
    無く、tokenizer.json の隣に .onnx が 1 つだけあれば、それを使う。見つからなければ ModelUnavailable。"""
    p = Path(given.strip().strip('"').strip("'")).expanduser()
    if not p.exists():
        raise ModelUnavailable(f"そのパスはありません: {p}")
    named = p.absolute()                # Hugging Face のキャッシュの .onnx は blobs/ へのリンク。名前は、たどる前に見る
    p = p.resolve()
    inner = Path(spec.onnx_file)

    def holds_model(folder: Path) -> bool:
        try:
            model_files(replace(spec, model_dir=str(folder), model_dir_source="check"))
            return True
        except ModelUnavailable:
            return False

    def own_onnx(folder: Path, onnx: Path) -> LocatedModel:
        # 既定の場所(onnx/model.onnx)そのものでなければ、名前を覚える。直下の model.onnx を名指ししたのに、隣の
        # onnx/model.onnx が使われないように
        rel = onnx.relative_to(folder).as_posix()
        return LocatedModel(folder, "" if rel == inner.as_posix() else rel)

    if p.is_file() and named.suffix.lower() == ".onnx":   # 使う ONNX のファイルを名指しした
        for c in (named.parent, named.parent.parent):
            if (c / spec.tokenizer_file).is_file():
                found = own_onnx(c, named)
                return LocatedModel(c.resolve(), found.onnx_file)
        raise ModelUnavailable(f"{named} の隣にも 1 つ上のフォルダにも、{spec.tokenizer_file} がありません")
    # ファイルを渡されたら、リンクをたどる前の場所から探す(Hugging Face のキャッシュの snapshot の中のファイルは、
    # blobs/ へのリンク。たどると、利用者が選んだ snapshot が分からなくなる)
    cands = [named.parent, named.parent.parent] if p.is_file() else [p]
    for c in list(cands):
        cands += _hf_snapshots(c, spec.revision)
    for c in cands:
        if holds_model(c):
            return LocatedModel(c.resolve())
    # tokenizer.json はあるが、既定の名前の ONNX が無い: 隣(onnx フォルダを含む)の .onnx が 1 つだけなら、それを使う
    for c in cands:
        if (c / spec.tokenizer_file).is_file():
            near = _find_onnx(c, max_depth=1)[0]
            if len(near) == 1:
                found = own_onnx(c, near[0])
                return LocatedModel(c.resolve(), found.onnx_file)
            if near:
                raise ModelUnavailable(
                    f"{c} に、{inner.as_posix()} が無く、ほかの ONNX が {len(near)} つあります: " +
                    ", ".join(f.relative_to(c).as_posix() for f in near[:10]) +
                    "。使う ONNX のファイルのパスを渡してください")
    # 上のフォルダ(D:\models など)を渡されたとき: 下にある ONNX から、モデルの入ったフォルダを探す
    base, below = cands[0], []
    onnx, truncated = _find_onnx(base)
    for f in onnx:
        for d in ((f.parent.parent,) if f.parent.name == inner.parent.name and inner.parent.name else ()) + (f.parent,):
            if d not in below and holds_model(d):
                below.append(d)
    # 同じ Hugging Face のキャッシュの、いくつもの snapshot は、1 つ(spec の版のもの、無ければ新しいもの)にまとめる
    picked: list[Path] = []
    for d in below:
        if d.parent.name == "snapshots":
            d = next(x for x in _hf_snapshots(d.parent.parent, spec.revision) if x in below)
        if d not in picked:
            picked.append(d)
    if len(picked) == 1:
        return LocatedModel(picked[0])
    if picked:
        raise ModelUnavailable(f"{base} の下に、モデル {spec.name} の入ったフォルダが {len(picked)} つあります。"
                               "使うものを 1 つ選んで、そのフォルダを渡してください: " +
                               ", ".join(str(d) for d in picked[:10]))
    msg = (f"{base} に、モデル {spec.name} のファイルが見つかりません。要るのは {inner.as_posix()}"
           f"(フォルダの直下に {inner.name} でもよい)と {spec.tokenizer_file} です")
    if onnx:
        msg += ("。このフォルダの下にある ONNX: " + ", ".join(f.relative_to(base).as_posix() for f in onnx[:10]) +
                "。別の名前の ONNX(量子化したものなど)を使うときは、その .onnx のファイルのパスを渡します"
                f"({spec.tokenizer_file} が、その隣か 1 つ上のフォルダに要ります)")
    if truncated:
        msg += "。フォルダが多いので、途中までしか探していません。モデルの入ったフォルダを、もっと近くで渡してください"
    raise ModelUnavailable(msg)


def size_notes(spec: ModelSpec) -> list[str]:
    """既定の候補のモデルなら、手元のファイルの大きさを、控えてある値と比べる。違うものの説明の並び。"""
    notes = []
    for path, name in zip(model_files(spec), (spec.onnx_file, spec.tokenizer_file)):
        want = spec.files.get(name)
        if want and path.stat().st_size != want[0]:
            notes.append(f"{path.name} の大きさ({path.stat().st_size:,} バイト)が、{spec.name} の版 {spec.revision[:12]} "
                         f"の値({want[0]:,} バイト)と違います。別の版か、別のモデルかもしれません")
    return notes


def probe_model_folder(cfg: EmbeddingConfig, folder: str, *, model: str = "", onnx_file: str = "",
                       check: bool = True, log=None) -> tuple[ModelSpec, LocatedModel, str, int, list[str]]:
    """利用者が入れたフォルダを、`model use` で覚える前に確かめる(覚えはしない)。CLI の `model use` と、検索の画面の
    設定の表示が使う。(覚えるモデルの指定, 見つけたフォルダ, ONNX のファイル(既定と同じなら ""), 次元(確かめを
    省いたら 0), 気づいたことの並び)。使えなければ ModelUnavailable。
    覚えるのは、名指ししたモデル(無ければ作業フォルダの設定のモデル、前に `model use` で選んだモデル、既定の
    モデルの順)。log は、読み込む前に 1 行を受け取る関数。"""
    name = model or cfg.model or user_model() or DEFAULT_MODEL
    # フォルダは、渡されたものを仮に入れて決める(既定の候補でないモデルは、フォルダか ONNX が無いと決まらない)
    spec = resolve_model(replace(cfg, model=name, model_dir=folder, onnx_file=onnx_file or ""), user_settings=False)
    spec = replace(spec, model_dir="", model_dir_source="")
    located = locate_model_folder(folder, spec)
    onnx = located.onnx_file or (onnx_file or "")
    found = replace(spec, model_dir=str(located.folder), model_dir_source="user", onnx_file=onnx or spec.onnx_file)
    if not check:
        return spec, located, onnx, 0, size_notes(found)
    if log is not None:
        log(f"モデルを読み込んで確かめます: {located.folder}" + (f"(ONNX: {onnx})" if onnx else ""))
    dim, notes = check_model(found)
    return spec, located, onnx, dim, notes


def check_model(spec: ModelSpec) -> tuple[int, list[str]]:
    """モデルを読み込んで、文を 1 つ埋め込んでみる。(次元, 気づいたことの並び) を返す。読めなければ ModelUnavailable。
    既定の候補のモデルなら、ファイルの大きさと次元を、控えてある値と比べる(違っても誤りにはしない)。"""
    notes = size_notes(spec)
    try:
        emb = OnnxEmbedder(replace(spec, dim=0))
        dim = len(emb.embed_query("test"))
    except ModelUnavailable:
        raise
    except Exception as e:
        if as_memory_error(e, CPU_PROVIDER) is not None:         # ファイルのせいにしない(取り直しても直らない)
            raise ModelNeedsMemory(f"PC のメモリが足りず、モデルを確かめられませんでした({_why(e)})。"
                                   "ほかのプログラムを閉じてから、もう一度試してください") from None
        raise ModelUnavailable(f"モデルを読み込めませんでした({_why(e)})。ファイルが壊れているか、"
                               "ONNX の形ではないようです") from None
    if spec.dim and dim != spec.dim:     # 索引のベクトルの長さが合わなくなるので、--yes でも覚えない
        raise ModelUnavailable(f"埋め込みの次元が {dim} で、{spec.name} の {spec.dim} と違います。別のモデルのよう"
                               "です。モデルを選び直す(--model)か、別のフォルダを渡してください")
    return dim, notes


class Embedder:
    """埋め込みを計算するものの共通の形。ベクトルは float32 で、長さ 1 にそろえて返す。"""
    name = ""
    dim = 0
    revision = ""

    def embed_passages(self, texts: list[str]) -> np.ndarray:
        raise NotImplementedError

    def embed_query(self, text: str) -> np.ndarray:
        raise NotImplementedError

    def info(self) -> dict:
        return {"model": self.name, "revision": self.revision, "dim": self.dim}


CPU_PROVIDER = "CPUExecutionProvider"
# GPU で計算するときの実行先(onnxruntime での名前)。入っている onnxruntime が持っているものを、この順で使う。
# DirectML は Windows の DirectX 12 の GPU(メーカーを問わない)、CUDA は NVIDIA の GPU。
# 確かめたのは DirectML だけ(onnxruntime-directml 1.24.4。docs/design.md の「GPU で計算する」)
GPU_PROVIDERS = ("DmlExecutionProvider", "CUDAExecutionProvider")
GPU_BATCH_SIZE = 32                # GPU では、束を大きくしたほうが速い(CPU の既定は 8)
# 実行の誤りで GPU のセッションを作り直す回数の上限(超えたら CPU に替える)。実測の誤りは、GPU が応答しなくなる
# もの(DXGI の 887A0006)で、OS が GPU をリセットする。画面を使っているほかのプログラムにも響くので、
# 同じ索引づくりで何度も起こさない
GPU_REOPEN_LIMIT = 1
# 索引づくりの途中でメモリの割り当てに失敗したときに、やり直すまで待つ秒数(この回数だけやり直す)。1 回目は同じ
# 束で、2 回目からは束を半分ずつにする。どれも通らなければ MemoryError で止まる(GPU での割り当ての失敗なら、GPU の
# 誤りの続け方に進む)
MEMORY_RETRY_WAITS = (2, 10, 30)
# onnxruntime と tokenizers を初めて読み込む前に、取れるかを確かめる大きさ(読み込みで増えるのは、合わせて 12 MB ほど)。
# 足りないまま読み込むと、入っていないときと同じ ImportError になるか、プロセスごと終わる
LOAD_ROOM = 32 << 20
# 質問の文を分ける前に、取れるかを確かめる大きさ。1 つの塊で取るのは、放すとすぐ OS に返るから(小さく分けて取ると、放しても
# プロセスに残り、keyword で答える分が減る)
TEXT_ROOM = 2 << 20
# 計算のスレッドのスタックを先に伸ばす(_stretch_stacks)前に、取れるかを確かめる大きさ。伸びるのは 1 スレッドで 64 KB(96 スレッド
# でも 6 MB)で、そのための小さな計算に 2〜4 MB を使う
STACK_ROOM = 16 << 20
# 残りがこれより少なければ、計算が終わるたびに、使ったメモリを OS に返す(_run_options)。計算に要る分より大きくする(実測で、
# 512 トークンの文 8 つの計算で 350 MB ほど。同じ形を続けると 560 MB ほど)
SPARE_ROOM = 1 << 30
GPU_HOWTO = ("GPU で計算するには、仮想環境の onnxruntime を、GPU の実行先を持つもの(Windows なら onnxruntime-directml)"
             "に入れ替えます。手順は docs/design.md の「GPU で計算する」")


def _check_room_to_import(name: str) -> None:
    """部品(name)を初めて読み込む前に、メモリが足りるかを確かめる(LOAD_ROOM)。足りなければ MemoryError。"""
    if name not in sys.modules:
        np.empty(LOAD_ROOM, np.uint8)


def load_onnxruntime():
    """onnxruntime を読み込み、動作の記録(テレメトリ)を切って返す。onnxruntime は、いつもここから読み込む。

    Microsoft へ直接送る版(1.29 から。Windows 版は 1.31 から)は、環境変数(__init__.py の NO_TELEMETRY)で止まって
    いる。それより前の Windows 版は、Windows の診断データの仕組みに記録を渡すので、ここで切る(読み込んだときの、版の
    番号などの 1 件だけは、切る前に出る)。"""
    _check_room_to_import("onnxruntime")
    import onnxruntime as ort
    disable = getattr(ort, "disable_telemetry_events", None)
    if disable is not None:
        disable()
    return ort


def gpu_provider() -> str | None:
    """入っている onnxruntime が持つ、GPU の実行先の名前(無ければ None)。"""
    try:
        available = load_onnxruntime().get_available_providers()
    except Exception:
        return None
    return next((p for p in GPU_PROVIDERS if p in available), None)


def _tokenizer_need(text: bytes, compiled: bool) -> int:
    """tokenizer.json(中身は text)を読む間に要るメモリの見積もり。compiled は、tokenizers が 1.0 から。

    ファイルの大きさでは決まらない(字下げの有無で、同じ中身でも 2 倍違う)。語の数と、方式と、tokenizers の版から
    見積もる。1 語あたりの値は、本物のモデルで測ったものに少し足した(docs/design.md の「メモリが足りないとき」)。
    知らない方式は、多いほうに合わせる"""
    head = text[:max(0, text.find(b'"vocab"'))]          # 方式の名前は、"model" の中の、語彙より前に書いてある
    if re.search(rb'"type"\s*:\s*"(?:BPE|WordPiece)"', head[head.rfind(b'"model"'):]):
        pairs = re.search(rb'"merges"\s*:\s*\[\s*\[', text)      # 語の組を ["a", "b"] で書いた形(前は "a b")
        size = 450 if compiled and not pairs else 300
    else:                                                # Unigram
        size = 1700 if compiled else 1200
    return text.count(b'"') // 2 * size


def load_tokenizer(path: Path, max_length: int):
    """tokenizer.json を読み、max_length トークンで切って、埋め草を足さない形で返す。返すものは、encode・
    encode_batch・token_to_id を持つ。

    tokenizers は 1.0 で使い方が変わった。読んだもの(Tokenizer)は設定だけを持ち、切り方と埋め方は属性で
    決めて、compile() が返すもの(CompiledTokenizer)で文を分ける(0.x の enable_truncation・no_padding は無い)。
    0.x(上限より前に用意した仮想環境や、依存を下限にした CI)では、前と同じ形で使う"""
    _check_room_to_import("tokenizers")
    import tokenizers

    compiled = hasattr(tokenizers.Tokenizer, "compile")  # 1.0 から
    # tokenizers は、メモリを割り当てられないと、例外にせずにプロセスを終わらせる。読むのに要る分を先に 1 度だけ
    # 確保して(すぐ放す)、足りなければ、ここで MemoryError にする
    np.empty(_tokenizer_need(path.read_bytes(), compiled), np.uint8)
    tok = tokenizers.Tokenizer.from_file(str(path))
    if compiled:
        tok.truncation = tokenizers.Truncation(max_length=max_length)
        tok.padding = None
        return tok.compile()
    tok.enable_truncation(max_length=max_length)
    tok.no_padding()
    return tok


class OnnxEmbedder(Embedder):
    def __init__(self, spec: ModelSpec, threads: int = 0, batch_size: int = 16, provider: str = CPU_PROVIDER,
                 cpu_batch_size: int = 0, log=None):
        """cpu_batch_size は、GPU の実行が途中で誤りになり、やり直しても通らないときに、CPU に替えて続けるための
        束の大きさ(0 なら、替えずに EmbedRunError で止まる)。log は、そのときと、メモリが足りなくて待つときの
        知らせの出し先。"""
        onnx_path, tok_path = model_files(spec)
        self.spec, self.name, self.revision, self.batch_size = spec, spec.name, spec.revision, max(1, batch_size)
        self.onnx_file = onnx_path.name
        self.onnx_bytes = onnx_path.stat().st_size     # 同じ名前のまま中身を差し替えたモデルを見分ける(差分更新)
        self._onnx_path, self._threads = str(onnx_path), threads
        self.cpu_batch_size, self.log = max(0, cpu_batch_size), log
        self.gpu_reopens = 0               # GPU のセッションを作り直した回数
        self.gpu_fallback = ""             # 途中で GPU から CPU に替えたときの、わけ(替えていなければ空)
        self._dead = ""                    # 続けられなくなったときの文面(空でなければ、計算せずに止まる)
        self._gpu_full = False             # 待っても GPU で割り当てられないので、GPU の誤りとして扱う(_embed が決める)
        self._stretched = False            # onnxruntime のスレッドのスタックを伸ばしたか(_stretch_stacks)
        self._caller = threading.local()   # 計算を呼んだスレッドのスタックを伸ばしたか(同)
        self.session = self._open_session(provider)
        self.provider = provider
        # tokenizer は、セッションの後に読む。既定のモデルでは、セッションを作る間がいちばん多くメモリを使い、足りなければ
        # 例外になる。先に作れば、足りないときに、わけを知らせて止まれる(tokenizers は、例外にせずに終わる。load_tokenizer)
        tok = load_tokenizer(tok_path, spec.max_tokens)
        self.pad_id = next((tok.token_to_id(t) for t in ("<pad>", "[PAD]", "<|pad|>") if tok.token_to_id(t) is not None), 0)
        self.tok = tok
        self.input_names = [i.name for i in self.session.get_inputs()]
        outs = [o.name for o in self.session.get_outputs()]
        self.output_name = "last_hidden_state" if "last_hidden_state" in outs else outs[0]
        self._started = False              # 始めの 1 回の誤りは、作れなかったものとして呼び出し側に返す
        self.dim = spec.dim or len(self._run(["x"])[0])
        self._started = True

    def _open_session(self, provider: str):
        ort = load_onnxruntime()
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        if self._threads > 0:
            opts.intra_op_num_threads = self._threads
        if provider == "DmlExecutionProvider":
            # DirectML は、メモリの使い回しの最適化と並列の実行に対応していない。切らないと誤りになる(公式文書)
            opts.enable_mem_pattern = False
            opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        providers = [provider] if provider == CPU_PROVIDER else [provider, CPU_PROVIDER]
        session = ort.InferenceSession(self._onnx_path, sess_options=opts, providers=providers)
        # onnxruntime は、GPU の実行先を始められないと、何も言わずに CPU のセッションを返す。実際の実行先を確かめる
        used = session.get_providers()[0]
        if used != provider:
            raise RuntimeError(f"{provider} を使えませんでした(使われるのは {used})")
        # onnxruntime は、実行が誤りになると、自分で CPU に替えて計算し直すことがある(誤りの型による)。替わった
        # ことが外から分からないので、切る。実行の誤りは、下の _infer_on_gpu が受けて、知らせを出して続ける
        if hasattr(session, "disable_fallback"):
            session.disable_fallback()
        return session

    def _run(self, texts: list[str]) -> np.ndarray:
        if self._dead:
            raise EmbedRunError(self._dead)
        # encode_batch は、初めに CPU の数だけスレッドを作る。メモリが足りないと、そのスレッドが、例外にせずにプロセスを終わらせる
        # (動き始めたところで、計算にメモリを取られることもある)。CPU で計算するときは使わない: 1 つずつ分けても、結果は同じで、
        # 索引づくりは 1〜2% 遅くなるだけ(GPU では、計算が速いので、7% ほど遅くなる)
        if self.provider == CPU_PROVIDER:
            encs = [self._encode(t) for t in texts]
        else:
            encs = self.tok.encode_batch(texts)
        width = max(len(e.ids) for e in encs)
        ids = np.full((len(encs), width), self.pad_id, dtype=np.int64)
        mask = np.zeros((len(encs), width), dtype=np.int64)
        for i, e in enumerate(encs):
            ids[i, :len(e.ids)] = e.ids
            mask[i, :len(e.ids)] = 1
        if self.provider == CPU_PROVIDER or not self._started:
            return self._infer(ids, mask)
        return self._infer_on_gpu(ids, mask)

    def _encode(self, item):
        return self.tok.encode(item)

    def _length(self, item) -> int:
        return len(item)

    def _say(self, text: str) -> None:
        if self.log:
            self.log(text)

    def _infer_on_gpu(self, ids: np.ndarray, mask: np.ndarray) -> np.ndarray:
        """GPU で 1 つの束を計算する。実行が誤りになったら、次の順で続ける(長い索引づくりを、1 度の誤りで
        止めないため。実測で、5 万件のうち 4.7 万件を計算したところで、GPU が応答しなくなる誤りで止まった。
        その後は、同じセッションでは何度やり直しても通らなかった)。

        1. 同じ束を、もう一度計算する(一時的な誤り)
        2. GPU のセッションを作り直して、もう一度計算する(GPU_REOPEN_LIMIT 回まで)
        3. CPU に替えて、残りを計算する(cpu_batch_size が 0 なら、替えずに止まる)

        割り当ての失敗(MemoryError)では、どれもせずに _embed に返す。待って、束を小さくしても GPU で通らないときだけ、
        ここに来る(_gpu_full)。
        """
        gpu = self.provider
        reasons: list[str] = []            # 起きた順の、誤りのわけ(始めのわけを、後のわけで消さない)
        try:
            return self._infer(ids, mask)
        except EmbedRunError as e:
            reasons.append(str(e))
        try:
            vec = self._infer(ids, mask)
        except EmbedRunError as e:
            reasons.append(str(e))
        else:
            self._say(f"注意: GPU({gpu})での埋め込みが誤りになりましたが、同じところをやり直して続けます"
                      f"({_join_reasons(reasons)})")
            return vec
        if self.gpu_reopens < GPU_REOPEN_LIMIT:
            self.gpu_reopens += 1
            self.session = None                     # 前のセッションを手放してから作る(GPU のメモリを空ける)
            try:
                self.session = self._open_session(gpu)
            except Exception as e:                  # セッションを作り直せない
                reasons.append("GPU の用意のやり直し: " + error_text(e))
            else:
                try:
                    vec = self._infer(ids, mask)
                except EmbedRunError as e:
                    reasons.append(str(e))
                else:
                    self._say(f"注意: GPU({gpu})での埋め込みが誤りになったので、GPU の用意をやり直して続けます"
                              f"({_join_reasons(reasons)})")
                    return vec
        reason = _join_reasons(reasons)
        if not self.cpu_batch_size:
            raise self._stopped(f"GPU({gpu})での埋め込みが誤りになり、やり直しても通りません({reason})")
        self.session = None
        try:
            self.session = self._open_session(CPU_PROVIDER)
        except Exception as e:
            raise self._stopped(f"GPU({gpu})での埋め込みが誤りになり({reason})、CPU にも替えられません"
                                f"({error_text(e)})") from e
        self.provider, self.batch_size, self.gpu_fallback = CPU_PROVIDER, self.cpu_batch_size, reason
        self._say(f"注意: GPU({gpu})での埋め込みが誤りになり、やり直しても通らないので、残りは CPU で計算します"
                  f"({reason})")
        return self._infer(ids, mask)

    def _stopped(self, text: str) -> EmbedRunError:
        """続けられなくなったことを覚える(この後に呼ばれても、同じ文面で止まる。使えないセッションで計算しない)。"""
        self._dead = text
        return EmbedRunError(text)

    def _infer(self, ids: np.ndarray, mask: np.ndarray) -> np.ndarray:
        """1 つの束を、いまのセッションで計算する。モデルの実行の誤りは、わけを 1 行にした EmbedRunError にする。
        割り当ての失敗は MemoryError にする(_infer_on_gpu は受けない。_embed が受けて、待ってからやり直す)。"""
        feeds = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self.input_names:
            feeds["token_type_ids"] = np.zeros_like(ids)
        try:
            out = self.session.run([self.output_name], {k: v for k, v in feeds.items() if k in self.input_names},
                                   self._run_options())[0]
        except MemoryError:
            raise
        except Exception as e:
            raise self._run_error(e) from e
        return self._output(out, mask)

    def _output(self, out: np.ndarray, mask: np.ndarray) -> np.ndarray:
        """モデルの出力を、長さ 1 のベクトルにする。"""
        if out.ndim == 3:
            if self.spec.pooling == "cls":
                vec = out[:, 0, :]
            else:
                m = mask[:, :, None].astype(np.float32)
                vec = (out * m).sum(axis=1) / np.maximum(m.sum(axis=1), 1.0)
        else:
            vec = out                                   # すでに文のベクトルを出すモデル
        vec = vec.astype(np.float32)
        return vec / np.maximum(np.linalg.norm(vec, axis=1, keepdims=True), 1e-12)

    def _run_options(self):
        """計算の設定。残りが少ない(SPARE_ROOM を取れない)ときは、計算が終わるたびに(足りずに止まったときも)、使ったメモリを OS に
        返させる(できた結果の入った塊だけは、次の計算まで残る)。何もしないと、onnxruntime は次の計算のために持ち続けるので、足りずに
        止まった後に、残りがほとんど無くなる(束を小さくしてやり直す分も、keyword で答える分も無く、プロセスごと終わることもある)。
        いつも返すと、計算が 1 割ほど遅い。"""
        if self.provider != CPU_PROVIDER:
            return None
        try:
            np.empty(SPARE_ROOM, np.uint8)
            return None
        except MemoryError:
            options = load_onnxruntime().RunOptions()
            options.add_run_config_entry("memory.enable_memory_arena_shrinkage", "cpu:0")
            return options

    def _stretch_stacks(self) -> None:
        """計算に加わるスレッドのスタックを、小さな計算で先に伸ばしておく。計算の途中で足りなくなると、onnxruntime が残りのほとんどを
        取るので、スタックを伸ばせないスレッドが、例外にせずにプロセスを終わらせる。伸ばしてあれば、例外で済む。

        onnxruntime のスレッドは、初めの計算の前に 1 度。スタックを深く使う計算は、文の数 × ヘッドの数に分けて配られるので、短い文を
        いくつか並べると、全部のスレッドに行き渡る。くり返すのは、PC が混んでいると、1 回では出遅れるスレッドがあるから。計算を
        呼んだスレッドも加わるので、初めて呼ぶスレッドごとに 1 度(画面のサーバーは、つながりごとに別のスレッドで呼ぶ)。"""
        if getattr(self._caller, "stretched", False):
            return
        shape, times = (1, 1), 1
        if not self._stretched:
            np.empty(STACK_ROOM, np.uint8)
            shape, times = (8, 8), 4
        ids = np.ones(shape, dtype=np.int64)
        with contextlib.suppress(EmbedRunError):        # この形で計算できないモデルもある。本当の誤りなら、この後の計算で分かる
            for _ in range(times):
                self._infer(ids, np.ones_like(ids))
        self._stretched = self._caller.stretched = True

    def _run_error(self, e: Exception) -> Exception:
        """モデルの実行の誤り e を、投げ直す形にして返す(割り当ての失敗なら MemoryError、ほかは EmbedRunError)。
        _infer の中で変数に入れてから投げると、誤りと _infer の変数が互いをつかみ、計算が終わった後も、モデルのメモリが
        しばらく残る(実測で、索引ができた後の要約が、足りずに出せないことがあった)。"""
        short = as_memory_error(e, self.provider)
        if short is None or (self._gpu_full and isinstance(short, GpuMemoryError)):
            return EmbedRunError(error_text(e))
        return short

    def _embed(self, texts: list[str], progress=None, memory_waits: tuple = ()) -> np.ndarray:
        """memory_waits は、メモリの割り当てに失敗したときに、やり直すまで待つ秒数の並び(空なら、やり直さない)。"""
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        # 長さの近いものを同じ束にして、埋め草を減らす
        order = sorted(range(len(texts)), key=lambda i: self._length(texts[i]))
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        done = failures = 0
        while done < len(order):
            # 束の大きさは、毎回読む(GPU から CPU に替えたときと、メモリが足りないときに、計算の途中で小さくなる。
            # 始めに刻みを決めてしまうと、小さくなった後の束が、刻みの一部しか計算しない)
            idx = order[done:done + self.batch_size]
            short = None
            try:
                # 足りないまま文を分けると、わけを残さずに、プロセスごと終わる(tokenizers は、例外にしない)ので、先に確かめる。
                # 質問は、keyword で答えられるので、いつも。索引づくりは、やり直すときだけ(いつも確かめると、通るはずのものまで
                # 止まる)で、小さく分けて取る(放した後も手元に残り、やり直しに使えるので、通りやすい)
                if failures:
                    [bytearray(32 << 10) for _ in range(64)]
                elif not memory_waits:
                    np.empty(TEXT_ROOM, np.uint8)
                if self.provider == CPU_PROVIDER:
                    self._stretch_stacks()
                out[idx] = self._run([texts[i] for i in idx])
            except MemoryError as e:
                short, gpu = " ".join(str(e).split()), isinstance(e, GpuMemoryError)
            if short is not None:
                # except の外で待つ(中で待つと、誤りがつかんでいる途中の配列が、メモリに残ったままになる)
                if failures < len(memory_waits):
                    self._wait_for_memory(memory_waits[failures], len(idx), failures > 0, short)
                    failures += 1
                elif gpu:                  # GPU のメモリが足りないのかもしれない。GPU の誤りの続け方(CPU など)に進む
                    self._gpu_full = True
                else:
                    raise MemoryError(short)
                continue
            failures, self._gpu_full = 0, False
            done += len(idx)
            if progress:
                progress(done, len(texts))
        return out

    def _wait_for_memory(self, seconds: float, size: int, shrink: bool, why: str) -> None:
        """メモリの割り当てに失敗した束(size 件)を、やり直す前に待つ。ほかのプログラムが一時的に使っているだけなら、
        待つと通る。shrink なら、束を半分にする(その後の束も、その大きさで計算する。戻すと、足りない間、何度も待つ)。"""
        if shrink:
            self.batch_size = max(1, size // 2)
        self._say(f"注意: メモリが足りないので、{seconds:g} 秒待ってから"
                  + (f"、束を {self.batch_size} 件にして" if shrink else "") + "やり直します"
                  + (f"({why})" if why else ""))
        time.sleep(seconds)

    def embed_passages(self, texts: list[str], progress=None) -> np.ndarray:
        return self._embed([self.spec.passage_prefix + t for t in texts], progress, MEMORY_RETRY_WAITS)

    def embed_query(self, text: str) -> np.ndarray:
        return self._embed([self.spec.query_prefix + text])[0]

    def info(self) -> dict:
        return {"model": self.name, "revision": self.revision, "dim": self.dim, "onnx_file": self.onnx_file,
                "onnx_bytes": self.onnx_bytes, "pooling": self.spec.pooling, "max_tokens": self.spec.max_tokens,
                "license": self.spec.license}


class HashEmbedder(Embedder):
    """テスト用: 語をハッシュで 256 次元に散らすだけのもの(意味は見ない)。モデル無しで通しの動作を確かめる。"""
    name = "hash-256-test-only"
    dim = 256

    def _vec(self, text: str) -> np.ndarray:
        from .textproc import tokenize
        v = np.zeros(self.dim, dtype=np.float32)
        for t in tokenize(text):
            h = int.from_bytes(hashlib.blake2b(t.encode("utf-8"), digest_size=4).digest(), "little")
            v[h % self.dim] += 1.0 if (h >> 16) & 1 else -1.0
        n = float(np.linalg.norm(v))
        return v / n if n else v

    def embed_passages(self, texts: list[str], progress=None) -> np.ndarray:
        return np.stack([self._vec(t) for t in texts]) if texts else np.zeros((0, self.dim), dtype=np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        return self._vec(text)


# --- 索引づくり用: 複数のプロセスで計算する(既定では使わない) ---
# [embedding] workers を 2 以上にしたときだけ使う。計測した PC(16 コア)では、1 プロセスで毎秒 45〜50 件、
# 3 プロセスに分けても合計で毎秒 60 件ほどで、プロセスの数には比例しなかった(スレッドを増やしても同じ)。
# ほかの PC で効くかは確かめていないので、既定は 1 プロセスにしている。
WORKER_THREADS = 4
_worker: Embedder | None = None


def _worker_init(cfg: EmbeddingConfig) -> None:
    global _worker
    _worker = make_embedder(cfg)


def _worker_embed(texts: list[str]) -> np.ndarray:
    assert _worker is not None
    return _worker.embed_passages(texts)


class EmbedPool:
    """passage の束を、複数のプロセスで埋め込む。結果は、渡した順に返す。"""

    def __init__(self, cfg: EmbeddingConfig, workers: int):
        from concurrent.futures import ProcessPoolExecutor
        from dataclasses import replace
        self.workers = workers
        self.cfg = replace(cfg, threads=cfg.threads or WORKER_THREADS)
        self.pool = ProcessPoolExecutor(max_workers=workers, initializer=_worker_init, initargs=(self.cfg,))

    def map(self, batches):
        """batches(文のリストを順に出すもの)を埋め込み、同じ順でベクトルの配列を返す。"""
        from collections import deque
        pending: deque = deque()
        for texts in batches:
            pending.append(self.pool.submit(_worker_embed, texts))
            if len(pending) >= self.workers * 2:
                yield pending.popleft().result()
        while pending:
            yield pending.popleft().result()

    def close(self) -> None:
        self.pool.shutdown(wait=True, cancel_futures=True)


def make_embedder(cfg: EmbeddingConfig, for_index: bool = False, log=None) -> Embedder:
    """設定に合う埋め込み器を作る。モデルが無ければ ModelUnavailable。

    for_index が真(索引づくり)のときだけ、設定の device に従って GPU を使う。auto は、GPU の実行先があれば GPU、
    無ければ CPU。GPU でセッションを作れなかったとき(ドライバーが古いなど)も、auto なら CPU で続ける。
    gpu は、GPU を使えなければ ModelUnavailable。
    索引づくりでは、PC のメモリの割り当てに失敗したら MemoryError(CPU にも、keyword だけの索引にも替えない)。
    """
    if os.environ.get("CF_TEST_EMBEDDER") == "hash" or cfg.model == HashEmbedder.name:
        return HashEmbedder()
    spec = resolve_model(cfg)
    try:
        gpu = gpu_provider() if for_index and cfg.device != "cpu" else None
        if for_index and cfg.device == "gpu" and gpu is None:
            load_onnxruntime()           # 読み込めなかったのなら、そのわけ(メモリが足りないなど)で止まる
            raise ModelUnavailable('[embedding] device = "gpu" ですが、入っている onnxruntime に GPU の実行先がありません。'
                                   + GPU_HOWTO)
        if gpu is not None:
            try:
                # 途中の誤りで CPU に替えるのは auto のときだけ(gpu と決めた人には、黙って遅くしない)
                return OnnxEmbedder(spec, threads=cfg.threads, batch_size=max(cfg.batch_size, GPU_BATCH_SIZE),
                                    provider=gpu, cpu_batch_size=0 if cfg.device == "gpu" else max(1, cfg.batch_size),
                                    log=log)
            except ModelUnavailable:
                raise
            except Exception as e:
                short = as_memory_error(e, gpu)
                if cfg.device == "gpu" or (short is not None and not isinstance(short, GpuMemoryError)):
                    raise
                if log:
                    log(f"注意: GPU({gpu})で埋め込みを始められないので、CPU で計算します({_why(e)})")
        return OnnxEmbedder(spec, threads=cfg.threads, batch_size=cfg.batch_size, log=log)
    except ModelUnavailable:
        raise
    except Exception as e:   # onnxruntime が入っていない・モデルが壊れている など
        short = as_memory_error(e, CPU_PROVIDER)
        if short is not None and for_index:
            raise MemoryError(str(short)) from e
        why = str(e) if isinstance(e, EmbedRunError) else f"{type(e).__name__}: {e}"
        if short is not None:
            raise ModelNeedsMemory(f"PC のメモリが足りません({why})") from e
        raise ModelUnavailable(f"埋め込みモデルを読み込めません({why})") from e
