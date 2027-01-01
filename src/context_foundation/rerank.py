"""検索の上位を、質問と passage を一緒に読むモデル(reranker)で並べ直す。`[search] rerank = true` のときだけ使う。

- 手元の CPU で動かす。モデルの取得は、利用者が `model download --reranker` を実行したときだけ
- 使うのは、文書が主の範囲の hybrid だけ(コードでは差が小さかった。docs/design.md の「reranker」)
- モデルは 1 つに決めてある。設定ファイルからは、使うかどうかだけを選べる(コードやモデルは名指しできない)
"""
from __future__ import annotations

import numpy as np

from . import command_hint
from .config import EmbeddingConfig
from .embed import (CPU_PROVIDER, ModelNeedsMemory, ModelPreset, ModelSpec, ModelUnavailable, OnnxEmbedder,
                    _config_path, _sha256, as_memory_error, model_files)

RERANKER = ModelPreset(
    repo="hotchpotch/japanese-reranker-xsmall-v2",
    revision="de99fd2f16c7b5df1df1bcc1d9ad2c16d88ce93a",
    onnx_file="onnx/model_qint8_avx2.onnx", pooling="", dim=1, license="MIT",
    files={
        "onnx/model_qint8_avx2.onnx": (37367189, "34d4657df53c875f970dbf87e584a21d59e6cfcd9368f9828d69a09ed152168f"),
        "tokenizer.json": (6724873, "0a94ac9a0a02c067bdef25b72ae9f4ee33f48f552e55988d444f6d25eeb1d062"),
    },
    note="日本語の文書の検索結果を並べ直すモデル(8 ビットに量子化したもの)")
# 並べ直す候補の数と、モデルの点の重み(残りは元の順位)。調整用の質問で決めた(docs/design.md)
CANDIDATES = 30
WEIGHT = 0.5
MAX_TOKENS = 512               # 質問と passage を合わせた長さの上限
BATCH_SIZE = 8


def reranker_spec(cfg: EmbeddingConfig) -> ModelSpec:
    """並べ直しのモデルの指定。置き場は、埋め込みモデルの取得先と同じ。"""
    p = RERANKER
    return ModelSpec(name=p.repo, repo=p.repo, revision=p.revision, onnx_file=p.onnx_file,
                     tokenizer_file=p.tokenizer_file, pooling=p.pooling, query_prefix="", passage_prefix="",
                     max_tokens=MAX_TOKENS, dim=p.dim, license=p.license, files=dict(p.files), model_dir="",
                     cache_dir=_config_path(cfg.cache_dir, cfg.base_dir))


class OnnxReranker(OnnxEmbedder):
    """(質問, passage) の組に点を付ける。メモリが足りないときの備えは、埋め込みの計算と同じものを使う。"""

    def _length(self, item) -> int:
        return len(item[1])

    def _encode(self, item):
        # tokenizers 1.0 は組を 1 つの引数で、0.x は 2 つの引数で受け取る(load_tokenizer が返すものが違う)
        return self.tok.encode(*item) if hasattr(self.tok, "enable_truncation") else self.tok.encode(item)

    def _output(self, out: np.ndarray, mask: np.ndarray) -> np.ndarray:
        return out.reshape(len(mask), -1)[:, :1].astype(np.float32)

    def scores(self, query: str, texts: list[str]) -> np.ndarray:
        return self._embed([(query, t) for t in texts])[:, 0]


def check_files(spec: ModelSpec) -> None:
    """モデルのファイルが手元にあり、控えてある大きさ・sha256 と同じかを確かめる。違えば ModelUnavailable。"""
    try:
        found = model_files(spec)
    except ModelUnavailable:
        raise ModelUnavailable(f"{spec.name} is not installed; the user can get it with "
                               f"`{command_hint('model download --reranker')}`") from None
    for path, name in zip(found, (spec.onnx_file, spec.tokenizer_file)):
        size, digest = spec.files[name]
        try:
            same = path.stat().st_size == size and _sha256(path) == digest
        except OSError as e:
            raise ModelUnavailable(f"{path.name} of {spec.name} cannot be read ({type(e).__name__})") from None
        if not same:
            raise ModelUnavailable(f"{path.name} is not the expected file of {spec.name}; the user can delete it and "
                                   f"run `{command_hint('model download --reranker')}`")


def make_reranker(cfg: EmbeddingConfig) -> OnnxReranker:
    """並べ直しのモデルを読み込む。手元に無い・読めない・控えてある中身と違うなら ModelUnavailable。

    置き場は設定の cache_dir で変えられるので、読み込む前に中身を確かめる(別のファイルは読み込まない)。"""
    spec = reranker_spec(cfg)
    check_files(spec)
    try:
        return OnnxReranker(spec, threads=cfg.threads, batch_size=BATCH_SIZE)
    except Exception as e:
        kind = ModelNeedsMemory if as_memory_error(e, CPU_PROVIDER) is not None else ModelUnavailable
        raise kind(f"{spec.name} could not be loaded ({type(e).__name__})") from None


def rerank_order(scores: np.ndarray) -> list[int]:
    """元の順位の順に並んだ点から、新しい並び(元の位置のリスト)を作る。点は 0〜1 にそろえ、元の順位の逆数と足す。"""
    z = np.asarray(scores, dtype=np.float64)
    if not len(z) or not np.isfinite(z).all():
        return list(range(len(z)))
    near = (z - z.min()) / (np.ptp(z) + 1e-9)
    mixed = WEIGHT * near + (1.0 - WEIGHT) / (1.0 + np.arange(len(z)))
    return [int(i) for i in np.argsort(-mixed, kind="stable")]
