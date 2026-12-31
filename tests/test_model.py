"""埋め込みモデルの実物を使うテスト(モデルが手元に無ければ飛ばす。CI はモデルを取らないので、いつも飛ぶ)。

ほかのテストは、語のハッシュで作るテスト用の埋め込み(HashEmbedder)を使う。ONNX で計算する道筋(質問と
passage の接頭辞、埋め草を除いた平均の pooling、長さの切り詰め)は、ここでだけ確かめる。
手元で流すには、先に `ctxf.py setup`(か `model download`)でモデルを取得しておく: pytest -m model
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from context_foundation.config import EmbeddingConfig
from context_foundation.embed import ModelUnavailable, OnnxEmbedder, model_files, resolve_model

pytestmark = pytest.mark.model


@pytest.fixture(scope="module")
def e5() -> OnnxEmbedder:
    spec = resolve_model(EmbeddingConfig())        # 既定のモデル(multilingual-e5-small)
    try:
        model_files(spec)
    except ModelUnavailable:
        pytest.skip("埋め込みモデルが手元にありません(取得すると流れます)")
    return OnnxEmbedder(spec)


# tokenizer.json を読む前に確かめる量と、読む間に増えたメモリ(Windows は割り当て、ほかは実際に使った分)
TOKENIZER_ROOM = """
import json, os, sys
from types import SimpleNamespace
import tokenizers
from context_foundation import embed
if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (n, ctypes.c_size_t) for n in ("peak_ws", "ws", "a", "b", "c", "d", "commit", "peak_commit")]
    k32 = ctypes.WinDLL("kernel32")
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    def used():
        c = Counters(cb=ctypes.sizeof(Counters))
        assert k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(c), c.cb)
        return c.commit, c.peak_commit
else:
    def used():
        lines = dict(ln.split(":", 1) for ln in open("/proc/self/status"))
        return tuple(int(lines[n].split()[0]) * 1024 for n in ("VmRSS", "VmHWM"))
asked = []
embed.np = SimpleNamespace(empty=lambda size, dtype: asked.append(size), uint8=None)
before = used()[0]
embed.load_tokenizer(embed.Path(sys.argv[1]), 512)
print(json.dumps([asked[0], used()[1] - before]))
"""


@pytest.mark.skipif(os.name != "nt" and not Path("/proc/self/status").exists(), reason="使ったメモリを読む /proc が無い")
def test_the_room_checked_before_reading_the_tokenizer_is_what_it_takes(e5):
    """入っている tokenizers で、見積もりが合っている。少なければ、足りない PC で、わけを残さずにプロセスごと消える。
    多すぎれば、読める PC で止まる。"""
    src = str(Path(__file__).resolve().parents[1] / "src")
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", TOKENIZER_ROOM, str(model_files(e5.spec)[1])],
                       env={**os.environ, "PYTHONPATH": src}, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert r.returncode == 0, r.stderr
    asked, used = json.loads(r.stdout)
    # Windows のほかでは、読み込んだ部品そのものの分も、使った分に入る(割り当ての上限も、ふつうは無い)
    assert used * (1.0 if os.name == "nt" else 0.9) <= asked <= used * 1.5, f"{asked:,} {used:,}"


def cos(a, b) -> float:
    return float(np.dot(a, b))                     # どちらも長さ 1


def test_vectors_have_the_model_dimension_and_unit_length(e5):
    q = e5.embed_query("where are GPU buffers pooled and reused")
    p = e5.embed_passages(["BufferPool keeps released GPU buffers and hands them out again.", "short"])
    assert q.shape == (384,) and p.shape == (2, 384)
    assert np.allclose(np.linalg.norm(p, axis=1), 1.0, atol=1e-5) and abs(np.linalg.norm(q) - 1.0) < 1e-5


def test_query_and_passage_get_their_own_prefix(e5):
    text = "release a buffer back to the pool"
    assert e5.spec.query_prefix == "query: " and e5.spec.passage_prefix == "passage: "
    q, p = e5.embed_query(text), e5.embed_passages([text])[0]
    assert np.allclose(q, e5._run(["query: " + text])[0], atol=1e-5)
    assert np.allclose(p, e5._run(["passage: " + text])[0], atol=1e-5)
    assert not np.allclose(q, p, atol=1e-3)        # 接頭辞が入れ替わったり落ちたりすると、ここで分かる


def test_padding_does_not_change_the_vector(e5):
    """長さの違う文を同じ束で計算しても、短い文のベクトルは 1 つで計算したときと同じ(埋め草を平均に入れない)。"""
    short = "passage: buffer pool"
    long = "passage: " + "the job scheduler hands work to idle worker threads and balances the queues " * 6
    together = e5._run([short, long])
    assert np.allclose(together[0], e5._run([short])[0], atol=1e-4)
    assert np.allclose(together[1], e5._run([long])[0], atol=1e-4)


def test_long_text_is_cut_at_the_token_limit(e5):
    long = "passage: " + "voice mixer channel gain " * 400          # 512 トークンを大きく超える
    assert len(e5.tok.encode(long).ids) == e5.spec.max_tokens == 512
    assert np.allclose(e5._run([long])[0], e5._run([long + " and more words after the limit" * 50])[0], atol=1e-5)


def test_a_related_passage_ranks_above_an_unrelated_one(e5):
    q = e5.embed_query("where are released GPU buffers kept and reused")
    related, unrelated = e5.embed_passages([
        "BufferPool keeps GPU buffers that were released and hands them out again instead of allocating new ones.",
        "The voice mixer adds the audio channels together and applies the master gain."])
    assert cos(q, related) > cos(q, unrelated)
