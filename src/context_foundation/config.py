"""設定(.cf/index.db 内、または旧形式の .cf/config.toml)の読み込みと探索。

設定と索引は、作業フォルダの `.cf` フォルダに置く。探し方は次の順:
  1. 引数で渡されたパス(`--config`。ファイルか、`.cf` フォルダか、その親フォルダ)
  2. 環境変数 `CF_CONFIG`
  3. 作業フォルダから親へさかのぼって、最初に見つかった `.cf/config.toml` または `.cf/index.db`
     同じ `.cf` に両方ある場合は、旧形式との互換のため `config.toml` を優先する

git には頼らない(Perforce などの作業フォルダでも同じ)。
"""
from __future__ import annotations

import os
import re
import sqlite3
import stat
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

CONFIG_DIR_NAME = ".cf"
CONFIG_FILE_NAME = "config.toml"
INDEX_FILE_NAME = "index.db"

SOURCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MODES = ("hybrid", "keyword", "semantic")
FUSIONS = ("auto", "rank", "score")


# 索引が無いときに、エージェントへの文の終わりに付ける。索引は利用者が自分で作ると決めたときだけのもので、無い作業
# フォルダでは、この道具のことを持ち出させない(入口 ctxf.py の NO_INDEX_ADVICE と同じ文。テストで確かめる)
NO_INDEX_ADVICE = ("Search with grep as usual. Do not build an index, and do not suggest building one, unless the "
                   "user asks for it.")
# PC のメモリが足りずに、答えられなかったとき(MemoryError)に、エージェントと人に返す文
NO_MEMORY_AGENT = "This PC has too little free memory right now. Close other programs, then try again"
NO_MEMORY_HUMAN = "PC のメモリが足りません。ほかのプログラムを閉じてから、もう一度試してください"


class ConfigError(Exception):
    """設定の誤り。利用者に見せる文面をそのまま持つ。"""


@dataclass
class SourceConfig:
    id: str
    root: Path
    include: list[str] = field(default_factory=list)   # 空なら既定の拡張子
    exclude: list[str] = field(default_factory=list)   # 既定の除外に足す
    default_excludes: bool = True


@dataclass
class IndexConfig:
    path: Path = Path(INDEX_FILE_NAME)
    max_file_bytes: int = 1_000_000
    max_line_chars: int = 5_000        # これより長い行があるファイルは、生成物(minify など)として除く
    skip_generated: bool = True
    auto_update: bool = True           # Copilot のセッションの始まりに、差分更新を裏で流す(0.4.6 から)


@dataclass
class ChunkConfig:
    # 大きさは UTF-8 のバイト数で数える(英数字は 1 文字 1、日本語は 1 文字 3)。埋め込みモデルが一度に読める量
    # (512 トークン)に、英語のコードでも日本語の文書でも、だいたい収まるようにするため
    max_bytes: int = 1500              # 1 つの passage の上限(これを超える単位は分ける)
    min_bytes: int = 300               # これより短い単位は、隣とまとめる
    line_window: int = 60              # 行で分けるときの 1 つの上限(行)
    macro_hints: bool = True           # C・C++ の解析の前に、属性のようなマクロを伏せる
    attribute_macros: list[str] = field(default_factory=list)  # 伏せる名前を足す(正規表現)


@dataclass
class EmbeddingConfig:
    enabled: bool = True
    model: str = ""                    # 空なら既定のモデル(embed.DEFAULT_MODEL)
    model_dir: str = ""                # 手元に置いたモデルのフォルダ(指定すると取得しない)
    cache_dir: str = ""                # 取得したモデルの置き場(空なら既定)
    onnx_file: str = ""                # 既定と違う ONNX を使うとき(量子化したものなど)
    revision: str = ""
    pooling: str = ""                  # cls / mean(既定のモデル以外で指定する)
    query_prefix: str | None = None
    passage_prefix: str | None = None
    max_tokens: int = 512
    batch_size: int = 8                # 1 回に計算する passage の数(小さいほうが、埋め草が減って速い)
    threads: int = 0                   # 1 プロセスのスレッド数。0 なら自動
    workers: int = 0                   # 索引づくりで埋め込みを計算するプロセスの数。0 と 1 は 1 プロセス
    device: str = "auto"               # 索引づくりの埋め込みの計算先: auto(GPU が使えれば GPU)/ cpu / gpu
    vector_dtype: str = "float16"      # 保存の形(float16 / float32)
    # model_dir・cache_dir が相対のときに数える起点(設定の作業フォルダ)。設定を読んだときに入れる。保存はしない
    # (今のフォルダから数えると、どこで動かすかで指す先が変わる)
    base_dir: str = field(default="", compare=False, repr=False)


@dataclass
class SearchConfig:
    mode: str = "hybrid"
    top_k: int = 8
    candidates: int = 50               # keyword・semantic それぞれから取る候補の数
    rrf_k: int = 60
    hybrid_weighting: str = "coverage"  # coverage: 質問の語が索引にある割合で keyword の重みを決める / equal
    # hybrid のまとめ方。rank: 順位でまとめる(RRF)/ score: 点でまとめる / auto: 文書が主の範囲を探すときだけ score
    fusion: str = "auto"
    semantic_weight: float = 0.7       # score でまとめるときの、意味検索の点の重み(残りが keyword)
    per_file: int = 2                  # score でまとめるとき、上位に続けて出す、同じファイルの passage の数(0 なら制限なし)
    rerank: bool = False               # 文書が主の範囲の hybrid で、上位を並べ直すか(モデルは `model download --reranker`)
    weight_body: float = 1.0           # BM25 の列ごとの重み
    weight_symbols: float = 4.0
    weight_path: float = 2.0
    max_output_bytes: int = 12_000     # エージェント向けの出力の上限
    glossary: str = ""                 # 用語の対応表(.cf からの相対か絶対パス)。空なら .cf/glossary.tsv があれば使う
    builtin_glossary: bool = True      # 既定の対応表(日本語 → 英語の一般の語)も使うか
    preload: bool = True               # MCP サーバーが、起動のときに埋め込みモデルとベクトルを先に読み込むか
    related: int = 8                   # 上位の passage に、同じファイルのほかの名前をいくつ添えるか(0 なら添えない)


@dataclass
class Config:
    config_path: Path
    workspace: Path                    # .cf の親フォルダ
    sources: list[SourceConfig]
    index: IndexConfig = field(default_factory=IndexConfig)
    chunk: ChunkConfig = field(default_factory=ChunkConfig)
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)
    search: SearchConfig = field(default_factory=SearchConfig)

    @property
    def cf_dir(self) -> Path:
        return self.config_path.parent

    @property
    def index_path(self) -> Path:
        return self.cf_dir / self.index.path

    def source(self, source_id: str) -> SourceConfig | None:
        for s in self.sources:
            if s.id == source_id:
                return s
        return None


def _resolve_explicit(explicit: str) -> Path:
    p = Path(explicit).expanduser()
    if p.is_file():
        return p.resolve()
    if p.is_dir():
        # 作業フォルダ(.cf の親)を渡されたときは、その .cf を先に見る(0.6.0 から。作業フォルダの直下に、索引と
        # 関係の無い config.toml があっても取り違えない)。無ければ、.cf フォルダそのものを渡されたとみなす
        for cand in (p / CONFIG_DIR_NAME / CONFIG_FILE_NAME, p / CONFIG_DIR_NAME / INDEX_FILE_NAME,
                     p / CONFIG_FILE_NAME, p / INDEX_FILE_NAME):
            if cand.is_file():
                return cand.resolve()
    raise ConfigError(f"設定または索引が見つかりません: {explicit}")


def find_config(explicit: str | None = None, start: str | os.PathLike | None = None) -> Path | None:
    """設定または索引の場所を返す。explicit を渡して見つからなければ ConfigError。"""
    if explicit:
        return _resolve_explicit(explicit)
    env = os.environ.get("CF_CONFIG")
    if env:
        return _resolve_explicit(env)
    d = Path(start or os.getcwd()).resolve()
    while True:
        for name in (CONFIG_FILE_NAME, INDEX_FILE_NAME):
            cand = d / CONFIG_DIR_NAME / name
            if cand.is_file():
                return cand
        if d.parent == d:
            return None
        d = d.parent


def _take(table: dict, name: str, typ, default):
    """table から name を取り出す。型が違えば ConfigError。"""
    if name not in table:
        return default
    v = table[name]
    if typ is float and isinstance(v, int) and not isinstance(v, bool):
        v = float(v)
    if typ is int and isinstance(v, bool):
        raise ConfigError(f"設定 {name} は整数で書いてください")
    if not isinstance(v, typ):
        raise ConfigError(f"設定 {name} の型が違います(期待: {typ.__name__})")
    return v


def _str_list(table: dict, name: str) -> list[str]:
    v = table.get(name, [])
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigError(f"設定 {name} は文字列の配列で書いてください")
    return list(v)


# 0.4.0 で外した項目。作業フォルダの設定は、誰が書いたか分からない(取ってきたリポジトリに入っていることもある)
# ので、Python のコードを読み込ませる項目は持たない。reranker は Searcher(reranker=関数)で渡す
_REMOVED_KEYS = {"search": ("reranker", "rerank_candidates")}


def _check_keys(table: dict, allowed: set[str], where: str) -> None:
    if not isinstance(table, dict):
        raise ConfigError(f"設定 [{where}] は表([{where}] の見出しの下に項目を並べる形)で書いてください")
    removed = [k for k in _REMOVED_KEYS.get(where, ()) if k in table]
    if removed:
        raise ConfigError(f"設定 [{where}] の {', '.join(removed)} は 0.4.0 で無くなりました"
                          "(作業フォルダの設定からコードを読み込ませないため)。設定ファイルから消してください")
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ConfigError(f"設定 [{where}] に知らない項目があります: {', '.join(unknown)}")


def _reject_path_link(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & \
            getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
        raise ConfigError(f"参照一覧ではリンクやリパースポイントを読みません: {path}")


def _index_file(value: str, cf_dir: Path, *, reject_links: bool = False) -> Path:
    """[index] path を確かめる。索引は .cf の中にだけ置ける(作業フォルダの外のファイルを、索引で上書きしないため)。"""
    p = Path(value)
    parts = Path(os.path.normpath(value)).parts if value else ()
    if not parts or p.is_absolute() or p.drive or p.root or ".." in parts:
        raise ConfigError(f"[index] path は .cf の中のファイル名にしてください(絶対パスと .. は使えません): {value!r}")
    if reject_links:
        if ".." in p.parts:
            raise ConfigError("[index] path に .. を含む索引は参照一覧では読みません")
        current = cf_dir
        for part in p.parts:
            current = current / part
            _reject_path_link(current)
    target = cf_dir / p
    try:
        inside = target.parent.resolve().is_relative_to(cf_dir.resolve())
    except OSError:
        inside = False
    if not inside:
        raise ConfigError(f"[index] path が .cf の外を指しています: {value!r}")
    return p


def typed_path(text: str) -> Path:
    """設定やコマンドに書かれたフォルダ。~ で始まるものだけ、家のフォルダに読み替える。
    ./~ のように書いたものは、読み替えない(pathlib は ./ を落とすので、文字で見る)。"""
    return Path(text).expanduser() if text.startswith("~") else Path(text)


def written_root(rel: str) -> str:
    """作業フォルダからの相対パスを、設定に書く形にする。~ で始まるもの(~ という名前のフォルダなど)には ./ を付ける。
    付けないと、読むときに家のフォルダに読み替えられ、関係のないフォルダが検索の対象になる(0.8.0 までは、
    そう書いていた)。"""
    return "./" + rel if rel.startswith("~") else rel


def config_data(cfg: Config) -> dict:
    """設定を索引に保存できる形にする。作業フォルダ内の source は移動に備えて相対パスにする。"""
    sources = []
    for source in cfg.sources:
        data = asdict(source)
        try:
            data["root"] = written_root(str(source.root.relative_to(cfg.workspace))) or "."
        except ValueError:
            data["root"] = str(source.root)
        sources.append(data)
    index = asdict(cfg.index)
    index["path"] = str(index["path"])
    embedding = {key: value for key, value in asdict(cfg.embedding).items()
                 if value is not None and key != "base_dir"}
    search = asdict(cfg.search)
    if not search["rerank"]:          # 使わない索引は、この項目を知らない 0.8 でも読めるようにする
        del search["rerank"]
    return {"source": sources, "index": index, "chunk": asdict(cfg.chunk),
            "embedding": embedding, "search": search}


def new_config(workspace: Path, folders: list[str]) -> Config:
    workspace = Path(workspace).resolve()
    if not workspace.is_dir():
        raise ConfigError(f"作業フォルダがありません: {workspace}")
    used: set[str] = set()
    sources = []
    picked: list[Path] = []
    for raw in folders:
        path = typed_path(raw)
        # リンク・ジャンクションは解決しない(external/Engine のようなものを、そのパスで持つ)
        path = Path(os.path.normpath(workspace / path if not path.is_absolute() else path))
        if not path.is_dir():
            raise ConfigError(f"フォルダがありません: {path}")
        sid = source_id_for(path, used)
        used.add(sid)
        sources.append(SourceConfig(sid, path))
        picked.append(path)
    if not sources:
        raise ConfigError("検索するフォルダを指定してください")
    # 渡したフォルダの中のリンク・ジャンクションは、索引づくりがたどらないので、それを root にした source に足す
    for sid, root in linked_sources(picked, workspace, used):
        sources.append(SourceConfig(sid, Path(os.path.normpath(workspace / root))))
    return Config(workspace / CONFIG_DIR_NAME / INDEX_FILE_NAME, workspace, sources)


def apply_overrides(cfg: Config, settings: list[str]) -> Config:
    """Apply TOML-valued SECTION.KEY=VALUE overrides to a copy of the saved settings."""
    data = config_data(cfg)
    for setting in settings:
        key, separator, raw = setting.partition("=")
        section, dot, name = key.strip().partition(".")
        if not separator or not dot or not section or not name or not raw.strip():
            raise ConfigError(f"--set は SECTION.KEY=VALUE の形で指定してください: {setting!r}")
        source_id, _, source_key = name.rpartition(".")
        try:
            # source は source.<ID>.<設定名>=値。ID に "." があっても、設定名は最後の "." の後ろ
            value = (tomllib.loads(f"value = {raw.strip()}") if section == "source"
                     else tomllib.loads(f"{name} = {raw.strip()}"))
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"--set の値が TOML として読めません({setting!r}): {e}") from e
        if section == "source":
            if not source_id:
                raise ConfigError(f"--set の source は source.<ID>.<設定名>=値 の形で指定してください: {setting!r}")
            source = next((row for row in data["source"] if row["id"] == source_id), None)
            if source is None:
                raise ConfigError(f"--set の source ID がありません: {source_id}")
            if source_key not in {"root", "include", "exclude", "default_excludes"}:
                raise ConfigError(f"--set で変更できない source 設定です: {source_key}")
            source[source_key] = value["value"]
        elif section in {"index", "chunk", "embedding", "search"}:
            if section == "index" and name == "path":
                raise ConfigError("--set では索引の保存場所(index.path)を変更できません")
            data.setdefault(section, {}).update(value)
        else:
            raise ConfigError(f"--set の設定区分が不正です: {section}")
    return _config_from_data(data, cfg.config_path)


def load_config(path: str | os.PathLike, *, reject_index_links: bool = False) -> Config:
    path = Path(path).resolve()
    if path.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
        from .store import IndexError_, load_meta

        try:
            metadata = load_meta(path)
        except (IndexError_, sqlite3.Error, OSError, ValueError, TypeError) as e:
            raise ConfigError(f"索引の設定を読めません({path}): {e}") from e
        stored = metadata.get("config")
        if not isinstance(stored, dict) or stored.get("version") != 1 or not isinstance(stored.get("data"), dict):
            raise ConfigError(f"索引に設定がありません: {path}。以前の .cf/config.toml を戻してください")
        cfg = _config_from_data(stored["data"], path, reject_index_links=reject_index_links)
        if cfg.index_path.resolve() != path:
            raise ConfigError(f"索引に記録されたパスが実際の索引と違います: {path}")
        return cfg
    try:
        # 先頭の BOM は読み飛ばす(Windows のメモ帳や PowerShell 5.1 が、UTF-8 で保存すると付ける。TOML は BOM を認めない)
        with open(path, "rb") as f:
            data = tomllib.loads(f.read().decode("utf-8-sig"))
    except FileNotFoundError:
        raise ConfigError(f"設定ファイルがありません: {path}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"設定ファイルを読めません({path}): {e}") from None
    except UnicodeDecodeError:
        raise ConfigError(f"設定ファイルが UTF-8 ではありません({path})。UTF-8 で保存し直してください") from None
    except OSError as e:
        raise ConfigError(f"設定ファイルを開けません({path}): {e.strerror or e}") from None
    return _config_from_data(data, path, reject_index_links=reject_index_links)


def _config_from_data(data: dict, path: Path, *, reject_index_links: bool = False) -> Config:
    _check_keys(data, {"source", "index", "chunk", "embedding", "search"}, "全体")
    cf_dir = path.parent
    workspace = cf_dir.parent if cf_dir.name == CONFIG_DIR_NAME else cf_dir

    raw_sources = data.get("source", [])
    if not isinstance(raw_sources, list) or not raw_sources:
        raise ConfigError("設定に [[source]] が 1 つも無いので、検索の対象がありません")
    sources: list[SourceConfig] = []
    seen: set[str] = set()
    for i, s in enumerate(raw_sources, 1):
        if not isinstance(s, dict):
            raise ConfigError(f"{i} 番目の [[source]] の書き方が違います")
        _check_keys(s, {"id", "root", "include", "exclude", "default_excludes"}, "source")
        sid = _take(s, "id", str, "")
        if not SOURCE_ID_RE.match(sid):
            raise ConfigError(f"{i} 番目の [[source]] の id が使えません: {sid!r}(英数字と . _ - だけ。先頭は英数字)")
        if sid in seen:
            raise ConfigError(f"[[source]] の id が重なっています: {sid}")
        seen.add(sid)
        root_s = _take(s, "root", str, "")
        if not root_s:
            raise ConfigError(f"[[source]] {sid} に root がありません")
        root = typed_path(root_s)
        if not root.is_absolute():
            root = workspace / root
        sources.append(SourceConfig(
            id=sid, root=Path(os.path.normpath(root)),
            include=_str_list(s, "include"), exclude=_str_list(s, "exclude"),
            default_excludes=_take(s, "default_excludes", bool, True)))

    cfg = Config(config_path=path, workspace=workspace, sources=sources)

    t = data.get("index", {})
    _check_keys(t, {"path", "max_file_bytes", "max_line_chars", "skip_generated", "auto_update"}, "index")
    cfg.index = IndexConfig(
        path=_index_file(_take(t, "path", str, INDEX_FILE_NAME), cf_dir, reject_links=reject_index_links),
        max_file_bytes=_take(t, "max_file_bytes", int, 1_000_000),
        max_line_chars=_take(t, "max_line_chars", int, 5_000),
        skip_generated=_take(t, "skip_generated", bool, True),
        auto_update=_take(t, "auto_update", bool, True))

    t = data.get("chunk", {})
    _check_keys(t, {"max_bytes", "min_bytes", "line_window", "macro_hints", "attribute_macros"}, "chunk")
    cfg.chunk = ChunkConfig(
        max_bytes=_take(t, "max_bytes", int, 1500), min_bytes=_take(t, "min_bytes", int, 300),
        line_window=_take(t, "line_window", int, 60), macro_hints=_take(t, "macro_hints", bool, True),
        attribute_macros=_str_list(t, "attribute_macros"))
    if cfg.chunk.max_bytes < 200 or cfg.chunk.min_bytes < 0 or cfg.chunk.min_bytes >= cfg.chunk.max_bytes:
        raise ConfigError("[chunk] は max_bytes >= 200、0 <= min_bytes < max_bytes にしてください")

    t = data.get("embedding", {})
    _check_keys(t, {"enabled", "model", "model_dir", "cache_dir", "onnx_file", "revision", "pooling", "query_prefix",
                    "passage_prefix", "max_tokens", "batch_size", "threads", "workers", "device",
                    "vector_dtype"}, "embedding")
    cfg.embedding = EmbeddingConfig(
        enabled=_take(t, "enabled", bool, True), model=_take(t, "model", str, ""),
        model_dir=_take(t, "model_dir", str, ""), cache_dir=_take(t, "cache_dir", str, ""),
        onnx_file=_take(t, "onnx_file", str, ""), revision=_take(t, "revision", str, ""),
        pooling=_take(t, "pooling", str, ""),
        query_prefix=_take(t, "query_prefix", str, None), passage_prefix=_take(t, "passage_prefix", str, None),
        max_tokens=_take(t, "max_tokens", int, 512), batch_size=_take(t, "batch_size", int, 8),
        threads=_take(t, "threads", int, 0), workers=_take(t, "workers", int, 0),
        device=_take(t, "device", str, "auto"), vector_dtype=_take(t, "vector_dtype", str, "float16"),
        base_dir=str(workspace))
    if cfg.embedding.device not in ("auto", "cpu", "gpu"):
        raise ConfigError("[embedding] device は auto・cpu・gpu のどれかです")
    if cfg.embedding.vector_dtype not in ("float16", "float32"):
        raise ConfigError("[embedding] vector_dtype は float16 か float32 です")
    if cfg.embedding.pooling not in ("", "cls", "mean"):
        raise ConfigError("[embedding] pooling は cls か mean です")

    t = data.get("search", {})
    _check_keys(t, {"mode", "top_k", "candidates", "rrf_k", "hybrid_weighting", "fusion", "semantic_weight",
                    "per_file", "rerank", "weight_body", "weight_symbols",
                    "weight_path", "glossary", "builtin_glossary", "preload", "max_output_bytes", "related"}, "search")
    cfg.search = SearchConfig(
        mode=_take(t, "mode", str, "hybrid"), top_k=_take(t, "top_k", int, 8),
        candidates=_take(t, "candidates", int, 50), rrf_k=_take(t, "rrf_k", int, 60),
        hybrid_weighting=_take(t, "hybrid_weighting", str, "coverage"),
        fusion=_take(t, "fusion", str, "auto"), semantic_weight=_take(t, "semantic_weight", float, 0.7),
        per_file=_take(t, "per_file", int, 2), rerank=_take(t, "rerank", bool, False),
        weight_body=_take(t, "weight_body", float, 1.0), weight_symbols=_take(t, "weight_symbols", float, 4.0),
        weight_path=_take(t, "weight_path", float, 2.0),
        max_output_bytes=_take(t, "max_output_bytes", int, 12_000),
        glossary=_take(t, "glossary", str, ""), builtin_glossary=_take(t, "builtin_glossary", bool, True),
        preload=_take(t, "preload", bool, True), related=_take(t, "related", int, 8))
    if cfg.search.related < 0:
        raise ConfigError("[search] related は 0 以上です")
    if cfg.search.hybrid_weighting not in ("coverage", "equal"):
        raise ConfigError("[search] hybrid_weighting は coverage か equal です")
    if cfg.search.fusion not in FUSIONS:
        raise ConfigError(f"[search] fusion は {' / '.join(FUSIONS)} のどれかです")
    if not 0.0 <= cfg.search.semantic_weight <= 1.0:
        raise ConfigError("[search] semantic_weight は 0 から 1 です")
    if cfg.search.per_file < 0:
        raise ConfigError("[search] per_file は 0 以上です")
    if cfg.search.mode not in MODES:
        raise ConfigError(f"[search] mode は {' / '.join(MODES)} のどれかです")
    return cfg


def source_id_for(path: Path, used: set[str]) -> str:
    """フォルダの名前から、source の呼び名(英数字と . _ -)を作る。使った名前とは重ならないようにする。"""
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", path.name).strip("-._") or "source"
    if not base[0].isalnum():
        base = "s" + base
    sid, n = base[:40], 2
    while sid in used:
        sid = f"{base[:36]}-{n}"
        n += 1
    return sid


def _relative_inside(path: str, base: str) -> str | None:
    """path が base の中なら、base からの相対パス。外か、ドライブが違えば None。"""
    try:
        rel = os.path.relpath(path, base)
    except ValueError:                      # ドライブが違う
        return None
    if rel == os.pardir or rel.startswith(os.pardir + os.sep):
        return None
    return rel


def source_root(folder: str | os.PathLike, workspace: str | os.PathLike) -> str:
    """設定の [[source]] root に書くパス。作業フォルダの中なら相対パス、外なら絶対パス。

    フォルダのリンク・ジャンクションは解決せず、渡されたパスの字面のまま書く(external の下に置いた
    ジャンクションなら 'external/Engine')。指示ファイルなどに書いたパスと、検索結果の roots: の行をそろえる
    ため。字面で作業フォルダの外でも、リンクを解決すると中にあるとき(作業フォルダそのものがリンクの先など)は、
    解決したもの同士の相対パスにする(0.4.13 までと同じ)。"""
    plain = os.path.abspath(folder)
    rel = _relative_inside(plain, os.path.abspath(workspace))
    if rel is None:
        rel = _relative_inside(str(Path(folder).resolve()), str(Path(workspace).resolve()))
    return plain if rel is None else written_root(rel)


def linked_sources(folders: list[Path], workspace: Path, used: set[str]) -> list[tuple[str, str]]:
    """folders の中にあるフォルダのリンク・ジャンクション(ingest.linked_folders)を、足す source の
    (呼び名, root)の並びにする。呼び名はリンクの名前から作り、used に足す。"""
    from .ingest import linked_folders
    out: list[tuple[str, str]] = []
    for link in linked_folders(folders):
        sid = source_id_for(link, used)
        used.add(sid)
        out.append((sid, source_root(link, workspace)))
    return out


def toml_string(s: str) -> str:
    """TOML の文字列にする。Windows のパスを読みやすく書くため、使えるなら '…'(中をそのまま読む形)にする。"""
    if "'" not in s and "\n" not in s and "\r" not in s:
        return f"'{s}'"
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r") + '"'


def _source_block(sid: str, root: str) -> list[str]:
    """設定ファイルの [[source]] 1 つ分の行(終わりに空行)。"""
    return [
        "[[source]]",
        f"id = {toml_string(sid)}          # 検索結果に出る名前(英数字と . _ -)",
        f"root = {toml_string(root)}",
        "# include = ['**/*.cpp', '**/*.h']   # 省くと、既定の拡張子(C・C++・C#・Markdown・その他の文字のファイル)",
        "# exclude = ['**/ThirdParty/**']     # 既定の除外(build・.git など)に足す",
        "# 実装の場所を探すのが主なら、テスト・サンプルを除くと検索が当たりやすい(docs/production.md):",
        "# exclude = ['**/Tests/**', '**/Test/**', '**/Mocks/**', '**/Samples/**', '**/Benchmarks/**']",
        "",
    ]


_TABLE_RE = re.compile(r"^\s*\[\[?\s*[^\[\]]+?\s*\]\]?\s*(#.*)?$")
_SOURCE_TABLE_RE = re.compile(r"^\s*\[\[\s*source\s*\]\]\s*(#.*)?$")


def rewrite_sources(text: str, keep: set[str], add: list[tuple[str, str]]) -> str:
    """設定ファイルの中身(text)の [[source]] だけを替えたものを返す。keep は残す source の id、add は足す
    (id, ルートのパス)の並び。ほかの表([embedding] など)と、残す source の中身(exclude やコメント)は、
    1 文字も変えない。足す source は、残した最後の source の後ろ(1 つも残さなければ、最初の source のあった場所)。

    TOML を全部は読まず、行の頭の表の見出しで区切る。複数行の文字列の中に見出しの形の行があるような設定は
    区切りを誤るので、呼ぶ側が、書く前に結果を tomllib で読んで確かめる(cli の cmd_sources)。source の 1 つ分を
    読めなければ ConfigError。

    コメントの分け方: source の終わりで、空行の後ろにコメントだけが続いて次の表(かファイルの終わり)になるなら、
    そのコメントは次の表のもの(source を外しても残す)。空行を挟まずに続くコメントは、その source のもの
    (外すと一緒に消える)。外す source の見出しのすぐ上のコメント(上が空行か、前の source の終わり)も、
    一緒に外す。改行の形が混ざった設定は、CRLF にそろう。"""
    crlf = "\r\n" in text
    lines = text.replace("\r\n", "\n").split("\n")
    heads = [i for i, line in enumerate(lines) if _TABLE_RE.match(line)]
    comment = lambda i: lines[i].lstrip().startswith("#")     # noqa: E731
    out: list[str] = []
    insert_at: int | None = None
    pos = 0
    for n, start in enumerate(heads):
        if not _SOURCE_TABLE_RE.match(lines[start]):
            continue
        end = heads[n + 1] if n + 1 < len(heads) else len(lines)
        # 次の表の前のコメント: 終わりの空行を飛ばし、その上のコメントの塊の前が空行なら、塊から後ろは次の表のもの
        k = end
        while k > start + 1 and not lines[k - 1].strip():
            k -= 1
        j = k
        while j > start + 1 and comment(j - 1):
            j -= 1
        if start + 1 < j < k and not lines[j - 1].strip():
            end = j
        try:
            sid = tomllib.loads("\n".join(lines[start:end]))["source"][0]["id"]
        except (tomllib.TOMLDecodeError, KeyError, IndexError, TypeError):
            raise ConfigError(f"{start + 1} 行目からの [[source]] を読めません") from None
        # この source の見出しのすぐ上のコメント(外すときは、一緒に外す。ファイルの始めのコメントは残す)
        lead = start
        while lead > pos and comment(lead - 1):
            lead -= 1
        if lead == 0 or not (lead == pos or not lines[lead - 1].strip()):
            lead = start
        out += lines[pos:(start if sid in keep else lead)]
        if insert_at is None:
            insert_at = len(out)
        if sid in keep:
            out += lines[start:end]
            insert_at = len(out)
        pos = end
    out += lines[pos:]
    if insert_at is None:                   # [[source]] が 1 つも無い(読める設定には、必ずある)
        raise ConfigError("設定に [[source]] がありません")
    new: list[str] = []
    for sid, root in add:
        new += _source_block(sid, root)
    if new and insert_at > 0 and out[insert_at - 1].strip():
        new.insert(0, "")
    out[insert_at:insert_at] = new
    return ("\r\n" if crlf else "\n").join(out)


def config_template(sources: list[tuple[str, str]], embedding_enabled: bool = True) -> str:
    """新しい設定ファイルの中身を作る。sources は (id, ルートのパス) の並び。"""
    out = [
        "# context-foundation の設定(このフォルダ .cf は、索引と一緒に手元だけに置く)",
        "# 書き方: https://github.com/noxitro/context-foundation の readme-ja.md「設定ファイル」",
        "",
    ]
    for sid, root in sources:
        out += _source_block(sid, root)
    out += [
        "[index]",
        "# auto_update = false   # Copilot のセッションの始まりに、索引の差分更新を裏で流さない(既定は流す)",
        "",
        "[embedding]",
        f"enabled = {'true' if embedding_enabled else 'false'}        # false にすると keyword(BM25)だけで動く",
        "",
        "[search]",
        'mode = "hybrid"       # hybrid / keyword / semantic',
        "top_k = 8",
        "# related = 8         # 上位の passage に添える、同じファイルのほかの名前の数(0 で添えない)",
        "",
    ]
    return "\n".join(out)
