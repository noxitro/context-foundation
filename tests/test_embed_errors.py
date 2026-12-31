"""埋め込みの計算(モデルの実行)が途中で誤りになったときの続け方。

GPU とモデルの実物は使わない(偽のセッションで、誤りの道筋だけを通す)。確かめること:
- 誤りのわけを、読める 1 行にする(onnxruntime が UnicodeDecodeError にした、OS の文字コードの文も)
- GPU の実行の誤りは、同じ束をもう一度 → GPU のセッションを作り直す → CPU に替える、の順で続ける
- `device = "gpu"` と決めたときは、CPU に替えずに、1 つの文面で止まる
- 止まっても、計算した分は残り、次の索引づくりが続きから計算する(終了コードは 5)
- メモリの割り当てに失敗したときは、GPU の誤りとして扱わず、待ってから、束を小さくしてやり直す。だめなら、
  することの分かる文で止まる(終了コードは 5。計算した分は残る)
"""
from __future__ import annotations

import gc
import json
import threading
import weakref
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import context_foundation.embed as embed
from context_foundation import indexer
from context_foundation.cli import main as cli_main
from context_foundation.config import EmbeddingConfig, load_config
from context_foundation.embed import CPU_PROVIDER, EmbedRunError, HashEmbedder, error_text
from context_foundation.indexer import BuildError, EmbedError, build_index
from context_foundation.render import status_human
from context_foundation.store import load_meta

from conftest import write_config

GPU = "DmlExecutionProvider"


def test_error_text_is_one_readable_line():
    assert error_text(RuntimeError("the device\n  was removed")) == "RuntimeError: the device was removed"
    # 長い文は、頭と末尾を残す(DirectML の誤りの番号と OS の文は、末尾に来る)
    long = error_text(ValueError("x" * 2000 + " 887A0006 the end"))
    assert len(long) == embed.ERROR_TEXT_LIMIT + 1 and long.startswith("ValueError: xxx") and "x…x" in long
    assert long.endswith(" 887A0006 the end")
    assert error_text(EmbedRunError("887A0006 already one line")) == "887A0006 already one line"   # 型の名前を足さない
    # onnxruntime は、OS の文字コード(日本語の Windows なら cp932)の文を UTF-8 として読もうとして、こうなる
    raw = b"Status Message: 887A0005 " + "GPU デバイスが中断されました。".encode("cp932") + b"\r\n"
    with pytest.raises(UnicodeDecodeError) as caught:
        raw.decode("utf-8")
    text = error_text(caught.value)
    assert text.startswith("Status Message: 887A0005 ") and "\n" not in text and "\r" not in text
    assert "UnicodeDecodeError" not in text and "codec" not in text      # もとのわけを出す(読めなかった、ではなく)
    if embed.os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetACP() == 932:
            assert text == "Status Message: 887A0005 GPU デバイスが中断されました。"


class _Tok:
    def encode(self, text):
        return SimpleNamespace(ids=list(range(1, len(text) + 2)))

    def encode_batch(self, texts):
        return [self.encode(t) for t in texts]


class _Session:
    """onnxruntime のセッションの代わり。failures の数だけ、実行が誤りになる(None なら、いつも誤り)。"""

    def __init__(self, provider: str, failures: int | None = 0):
        self.provider, self.failures, self.runs, self.shapes, self.options = provider, failures, 0, [], []

    def run(self, outputs, feeds, options=None):
        self.runs += 1
        self.shapes.append(feeds["input_ids"].shape)
        self.options.append(options)
        if self.failures is None or self.failures > 0:
            if self.failures:
                self.failures -= 1
            raise RuntimeError(f"887A0005 device removed\n(run {self.runs})")
        ids = feeds["input_ids"]
        return [np.ones((ids.shape[0], ids.shape[1], 4), dtype=np.float32)]

    # 下は、本物の OnnxEmbedder.__init__ と _open_session が呼ぶもの
    def get_providers(self):
        return [self.provider]

    def get_inputs(self):
        return [SimpleNamespace(name="input_ids"), SimpleNamespace(name="attention_mask")]

    def get_outputs(self):
        return [SimpleNamespace(name="last_hidden_state")]

    def disable_fallback(self):
        self.fallback_disabled = True


def _embedder(first: _Session, later: list, cpu_batch_size: int = 8):
    """GPU で動いている OnnxEmbedder(モデルは読まない)。later は、作り直しで渡すセッション(誤りなら、作れない)。"""
    emb = object.__new__(embed.OnnxEmbedder)
    emb.spec = SimpleNamespace(pooling="mean", passage_prefix="", query_prefix="")
    emb.tok, emb.pad_id = _Tok(), 0
    emb.input_names, emb.output_name, emb.dim = ["input_ids", "attention_mask"], "last_hidden_state", 4
    emb.batch_size, emb.cpu_batch_size = 32, cpu_batch_size
    emb.notes = []
    emb.log = emb.notes.append
    emb.gpu_reopens, emb.gpu_fallback, emb._started, emb._dead, emb._gpu_full = 0, "", True, "", False
    emb._stretched, emb._caller = True, threading.local()          # スタックは、もう伸ばしたことにする
    emb._caller.stretched = True
    emb.session, emb.provider = first, first.provider
    emb.opened = []

    def open_session(provider):
        emb.opened.append(provider)
        made = later.pop(0)
        if isinstance(made, Exception):
            raise made
        assert made.provider == provider
        return made
    emb._open_session = open_session
    return emb


def test_a_passing_gpu_error_is_retried_on_the_same_session():
    gpu = _Session(GPU, failures=1)
    emb = _embedder(gpu, [])
    vecs = emb.embed_passages(["a", "bcd"])
    assert vecs.shape == (2, 4) and np.allclose(np.linalg.norm(vecs, axis=1), 1.0)
    assert gpu.runs == 2 and emb.opened == [] and emb.provider == GPU and emb.gpu_fallback == ""
    assert len(emb.notes) == 1 and "やり直して続けます" in emb.notes[0] and "887A0005 device removed (run 1)" in emb.notes[0]
    assert "\n" not in emb.notes[0]
    emb.embed_passages(["e"])
    assert gpu.runs == 3 and len(emb.notes) == 1                 # 通っている間は、何も言わない


def test_a_gpu_error_that_stays_reopens_the_gpu_session():
    broken, fresh = _Session(GPU, failures=None), _Session(GPU)
    emb = _embedder(broken, [fresh])
    assert emb.embed_passages(["a"]).shape == (1, 4)
    assert broken.runs == 2 and fresh.runs == 1 and emb.opened == [GPU]
    assert emb.provider == GPU and emb.session is fresh and emb.gpu_fallback == "" and emb.batch_size == 32
    assert len(emb.notes) == 1 and "GPU の用意をやり直して続けます" in emb.notes[0]


def test_a_gpu_that_keeps_failing_hands_the_rest_to_the_cpu():
    cpu = _Session(CPU_PROVIDER)
    emb = _embedder(_Session(GPU, failures=None), [_Session(GPU, failures=None), cpu])
    # 束(32)より多い文を渡す。替えた後は束が小さく(8)なるが、どの文も計算から漏れない(漏れると、0 のまま残る)
    vecs = emb.embed_passages(["x" * (i % 7 + 1) for i in range(70)])
    assert vecs.shape == (70, 4) and np.allclose(np.linalg.norm(vecs, axis=1), 1.0)
    assert emb.opened == [GPU, CPU_PROVIDER] and emb.session is cpu
    assert cpu.runs == 1 + -(-(70 - 32) // 8)                     # 誤りになった束(32)と、残りを 8 ずつ
    assert emb.provider == CPU_PROVIDER and emb.batch_size == 8
    # わけは、起きた順に残す(始めのわけを、やり直しのわけで消さない)。作り直した後の誤りは、始めと同じ文なので 1 度
    assert emb.gpu_fallback == ("RuntimeError: 887A0005 device removed (run 1)"
                                " → RuntimeError: 887A0005 device removed (run 2)")
    assert len(emb.notes) == 1 and "残りは CPU で計算します" in emb.notes[0] and GPU in emb.notes[0]
    assert emb.gpu_fallback in emb.notes[0]
    before = cpu.runs
    emb.embed_passages(["c"])                                     # 替えた後は、CPU でそのまま計算する
    assert cpu.runs == before + 1 and emb.opened == [GPU, CPU_PROVIDER] and len(emb.notes) == 1


def test_the_gpu_session_is_reopened_only_a_few_times():
    emb = _embedder(_Session(GPU, failures=None),
                    [_Session(GPU) for _ in range(embed.GPU_REOPEN_LIMIT)] + [_Session(CPU_PROVIDER)])
    for _ in range(embed.GPU_REOPEN_LIMIT):                       # 作り直すと 1 度は通るが、次の束でまた誤りになる
        emb.session.failures = None
        emb.embed_passages(["a"])
        assert emb.provider == GPU
    emb.session.failures = None
    emb.embed_passages(["a"])                                     # 上限を超えたら、作り直さずに CPU に替える
    assert emb.opened == [GPU] * embed.GPU_REOPEN_LIMIT + [CPU_PROVIDER] and emb.provider == CPU_PROVIDER


def test_a_gpu_session_that_cannot_be_reopened_also_ends_on_the_cpu():
    emb = _embedder(_Session(GPU, failures=None), [OSError("no adapter"), _Session(CPU_PROVIDER)])
    assert emb.embed_passages(["a"]).shape == (1, 4)
    assert emb.provider == CPU_PROVIDER
    assert emb.gpu_fallback.startswith("RuntimeError: 887A0005 device removed (run 1) → ")   # 始めのわけも残す
    assert emb.gpu_fallback.endswith(" → GPU の用意のやり直し: OSError: no adapter")


def test_device_gpu_stops_instead_of_moving_to_the_cpu():
    emb = _embedder(_Session(GPU, failures=None), [_Session(GPU, failures=None)], cpu_batch_size=0)
    with pytest.raises(EmbedRunError, match="やり直しても通りません.*887A0005") as caught:
        emb.embed_passages(["a"])
    assert "\n" not in str(caught.value)
    assert "(run 1)" in str(caught.value) and "(run 2)" in str(caught.value)
    assert emb.opened == [GPU] and emb.provider == GPU and emb.notes == []
    with pytest.raises(EmbedRunError) as again:                   # 止まった後に呼ばれても、同じ文面で止まる
        emb.embed_passages(["b"])
    assert str(again.value) == str(caught.value) and emb.opened == [GPU]


def test_a_stop_is_remembered_when_no_session_can_be_made():
    emb = _embedder(_Session(GPU, failures=None), [OSError("no adapter")], cpu_batch_size=0)
    with pytest.raises(EmbedRunError, match="やり直しても通りません.*GPU の用意のやり直し: OSError: no adapter") as caught:
        emb.embed_passages(["a"])
    assert emb.session is None
    with pytest.raises(EmbedRunError) as again:                   # 無いセッションで計算しようとしない
        emb.embed_passages(["b"])
    assert str(again.value) == str(caught.value) and "NoneType" not in str(again.value)

    emb = _embedder(_Session(GPU, failures=None), [_Session(GPU, failures=None), OSError("no memory")])
    with pytest.raises(EmbedRunError, match=r"CPU にも替えられません\(OSError: no memory\)") as caught:
        emb.embed_passages(["a"])
    assert emb.provider == GPU and emb.gpu_fallback == "" and emb.notes == []
    with pytest.raises(EmbedRunError) as again:
        emb.embed_passages(["b"])
    assert str(again.value) == str(caught.value) and emb.opened == [GPU, CPU_PROVIDER]


def test_an_error_on_the_cpu_is_one_line_and_is_not_retried():
    cpu = _Session(CPU_PROVIDER, failures=None)
    emb = _embedder(cpu, [])
    with pytest.raises(EmbedRunError, match=r"^RuntimeError: 887A0005 device removed \(run 1\)$"):
        emb.embed_passages(["a"])
    assert cpu.runs == 1 and emb.opened == []


NO_ROOM = "Unable to allocate 22.2 MiB for an array with shape (32, 474, 384) and data type float32"


class _NoRoom(np.ndarray):
    """掛け算の結果を置くメモリを取れない配列(実測で止まったのは、_infer の平均を取る行の掛け算)。"""
    def __mul__(self, other):
        raise MemoryError(NO_ROOM)


class _Tight(_Session):
    """メモリが足りない PC でのセッション。始めの short 回と、room 件より大きい束は、計算の後の掛け算で失敗する。"""

    def __init__(self, provider: str, short: int = 0, room: int = 10 ** 6):
        super().__init__(provider)
        self.short, self.room, self.sizes = short, room, []

    def run(self, outputs, feeds, options=None):
        out = super().run(outputs, feeds, options)[0]
        self.sizes.append(len(out))
        if self.short > 0 or len(out) > self.room:
            self.short -= 1
            return [out.view(_NoRoom)]
        return [out]


@pytest.fixture
def waits(monkeypatch):
    """待った秒数の並び(ほんとうには待たない)。"""
    slept: list[float] = []
    monkeypatch.setattr(embed, "time", SimpleNamespace(sleep=slept.append))
    return slept


@pytest.mark.parametrize("provider", [GPU, CPU_PROVIDER])
def test_a_short_lack_of_memory_waits_and_runs_the_same_batch_again(waits, provider):
    session = _Tight(provider, short=1)
    emb = _embedder(session, [])
    vecs = emb.embed_passages(["a", "bcd"])
    assert vecs.shape == (2, 4) and np.allclose(np.linalg.norm(vecs, axis=1), 1.0)
    assert session.sizes == [2, 2] and waits == [2] and emb.batch_size == 32
    assert emb.opened == [] and emb.provider == provider and emb.gpu_fallback == ""      # GPU の誤りとして扱わない
    assert emb.notes == [f"注意: メモリが足りないので、2 秒待ってからやり直します({NO_ROOM})"]


def test_a_lasting_lack_of_memory_makes_the_batches_smaller(waits):
    gpu = _Tight(GPU, room=8)
    emb = _embedder(gpu, [])
    vecs = emb.embed_passages(["x" * (i % 7 + 1) for i in range(70)])
    assert np.allclose(np.linalg.norm(vecs, axis=1), 1.0)          # 束が小さくなっても、どの文も計算から漏れない
    # 同じ束 → 半分 → その半分。通った大きさのまま続けるので、次の束からは待たない
    assert gpu.sizes == [32, 32, 16] + [8] * 8 + [6] and waits == [2, 10, 30] and emb.batch_size == 8
    assert emb.opened == [] and emb.provider == GPU
    assert "10 秒待ってから、束を 16 件にしてやり直します" in emb.notes[1] and "束を 8 件にして" in emb.notes[2]


def test_memory_that_never_comes_back_stops_without_moving_to_the_cpu(waits):
    gpu = _Tight(GPU, room=0)
    emb = _embedder(gpu, [])
    with pytest.raises(MemoryError, match="Unable to allocate 22.2 MiB"):
        emb.embed_passages(["a"] * 3)
    assert gpu.sizes == [3, 3, 1, 1] and waits == list(embed.MEMORY_RETRY_WAITS)
    assert emb.opened == [] and emb.provider == GPU and emb._dead == ""


def test_a_retry_first_checks_that_small_allocations_go_through(waits, monkeypatch):
    """文を分ける tokenizers は、メモリを割り当てられないと、例外にせずにプロセスを終わらせる。足りないままやり直すと、
    わけを残さずに消える(実測)。小さな割り当てが通らない間は、文を分けずに、次の待ちに進む。"""
    asked: list[int] = []

    def small(size):
        asked.append(len(waits))
        if len(waits) < 3:
            raise MemoryError
        return b""
    monkeypatch.setattr(embed, "bytearray", small, raising=False)
    session = _Tight(CPU_PROVIDER, short=1)
    emb = _embedder(session, [])
    assert emb.embed_passages(["a"] * 40).shape == (40, 4)
    assert waits == [2, 10, 30] and session.sizes == [32, 8, 8, 8, 8, 8]
    assert asked[:2] == [1, 2] and set(asked[2:]) == {3}          # 始めの計算と、通った後の束の前では、確かめない

    asked.clear(), waits.clear()
    session = _Tight(CPU_PROVIDER, short=1)                       # 最後まで通らなければ、文を分けずに止まる
    monkeypatch.setattr(embed, "bytearray", lambda size: asked.append(size) or bytes(1 << 60), raising=False)
    with pytest.raises(MemoryError):
        _embedder(session, []).embed_passages(["a"])
    assert session.sizes == [1] and len(asked) == 3 and waits == [2, 10, 30]


def test_a_question_first_checks_that_there_is_room_to_split_it(waits, monkeypatch):
    """質問は、やり直さずに keyword で答える。文を分けるところで、プロセスごと消えないように、いつも先に確かめる。"""
    session = _Tight(CPU_PROVIDER)
    emb = _embedder(session, [])
    assert emb.embed_query("a").shape == (4,) and session.sizes == [1]
    monkeypatch.setattr(embed, "TEXT_ROOM", 1 << 60)              # どの PC でも取れない大きさ
    assert emb.embed_passages(["a", "b"]).shape == (2, 4)         # 索引づくりは、確かめずに進む(足りなければ待てる)
    monkeypatch.setattr(emb.tok, "encode", lambda text: pytest.fail("文を分けた"))
    with pytest.raises(MemoryError):
        emb.embed_query("a")
    assert session.sizes == [1, 2] and waits == []


def test_the_cpu_splits_texts_one_by_one(monkeypatch):
    """encode_batch は、初めの 1 回に、CPU の数だけスレッドを作る。メモリが足りないと、そのスレッドが、わけを残さずにプロセスを
    終わらせる(実測)。GPU では、計算が速く、1 つずつ分ける時間が目立つので、まとめて分ける。"""
    texts = ["abc", "d", "ef"]
    gpu, cpu = _embedder(_Session(GPU), []), _embedder(_Session(CPU_PROVIDER), [])
    together, real = [], _Tok.encode_batch
    monkeypatch.setattr(gpu.tok, "encode_batch", lambda t: together.append(len(t)) or real(gpu.tok, t))
    monkeypatch.setattr(cpu.tok, "encode_batch", lambda t: pytest.fail("encode_batch を呼んだ"))
    assert np.array_equal(cpu.embed_passages(texts), gpu.embed_passages(texts)) and together == [3]
    assert cpu.session.shapes == gpu.session.shapes == [(3, 4)] and cpu.embed_query("abc").shape == (4,)


def _fresh(session, later=()):
    """読んだばかりで、まだ何も計算していない OnnxEmbedder。"""
    emb = _embedder(session, list(later))
    emb._stretched, emb._caller = False, threading.local()
    return emb


def _in_a_new_thread(work):
    got: list = []

    def run():
        try:
            got.append(work())
        except BaseException as e:                                 # スレッドの中の誤りを、テストの失敗にする
            got.append(e)
    thread = threading.Thread(target=run)
    thread.start()
    thread.join()
    if isinstance(got[0], BaseException):
        raise got[0]
    return got[0]


SMALL = [(8, 8)] * 4                                               # onnxruntime のスレッドのスタックを伸ばす、小さな計算


def test_the_stacks_are_stretched_before_the_first_run(monkeypatch):
    """計算の途中でメモリが足りなくなったときに、スタックを伸ばせないスレッドが、わけを残さずにプロセスを終わらせる(実測)。
    小さな計算で先に伸ばしておく。onnxruntime のスレッドは 1 度、計算を呼んだスレッドは、初めて呼ぶときに 1 度ずつ。"""
    session = _Session(CPU_PROVIDER)
    emb = _fresh(session)
    first = emb.embed_query("ab")
    assert session.shapes == SMALL + [(1, 3)]
    emb.embed_query("ab"), emb.embed_passages(["a", "bcd"])
    assert session.shapes[5:] == [(1, 3), (2, 4)]                  # 同じスレッドからは、もうしない
    del session.shapes[:]
    monkeypatch.setattr(embed, "STACK_ROOM", 1 << 60)              # 大きな空きが要るのは、初めの 1 度だけ

    def twice():
        return [emb.embed_query("ab"), emb.embed_query("abc")]
    assert np.array_equal(_in_a_new_thread(twice)[0], first)
    assert session.shapes == [(1, 1), (1, 3), (1, 4)]
    gpu = _Session(GPU)
    _fresh(gpu).embed_passages(["a"])
    assert gpu.shapes == [(1, 2)]                                  # GPU の計算には要らない


def test_the_rest_on_the_cpu_also_starts_with_stretching(waits):
    """途中で GPU から CPU に替わったときは、次の束の前に伸ばす。"""
    cpu = _Session(CPU_PROVIDER)
    emb = _fresh(_Session(GPU, failures=None), [_Session(GPU, failures=None), cpu])
    emb.embed_passages(["a"] * 48)
    assert cpu.shapes == [(32, 2)] + SMALL + [(8, 2)] * 2 and waits == []


def test_a_lack_of_memory_while_stretching_is_tried_again(waits, monkeypatch):
    room = embed.STACK_ROOM
    session = _Tight(CPU_PROVIDER)
    emb = _fresh(session)
    monkeypatch.setattr(embed, "STACK_ROOM", 1 << 60)              # どの PC でも取れない大きさ
    with pytest.raises(MemoryError):
        emb.embed_query("a")                                       # 質問は keyword で答える
    with pytest.raises(MemoryError):
        emb.embed_passages(["a"])                                  # 索引づくりは、待ってもだめなら、わけを出して止まる
    assert session.sizes == [] and waits == [2, 10, 30]
    monkeypatch.setattr(embed, "STACK_ROOM", room)
    session.short = 2                                              # 小さな計算が、途中で足りなくなる
    with pytest.raises(MemoryError):
        emb.embed_query("a")
    del waits[:]
    assert emb.embed_passages(["a"]).shape == (1, 4) and waits == [2]
    assert session.sizes == [8, 8] + [8] * 4 + [1]                 # 空いた後は、初めから伸ばし直す


def test_a_model_that_cannot_compute_the_small_shape_still_works(waits):
    """1 度に計算する件数や長さを決めて書き出したモデルでは、小さな計算が誤りになる。本物の計算は、そのまま進める。"""
    session = _Failing(CPU_PROVIDER, RuntimeError("INVALID_ARGUMENT: Got: 8 Expected: 1"))
    emb = _fresh(session)
    assert emb.embed_query("a").shape == emb.embed_query("b").shape == (4,)
    assert session.sizes == [8, 1, 1] and waits == [] and emb.notes == []


class _RunOptions:
    def __init__(self):
        self.entries = {}

    def add_run_config_entry(self, key, value):
        self.entries[key] = value


def test_a_run_gives_its_memory_back_while_little_is_left(monkeypatch):
    """onnxruntime は、計算に使ったメモリを、次のために持ち続ける(足りずに止まったときも)。残りが少ないときは、計算が終わる
    たびに返させないと、束を小さくしてやり直す分も、keyword で答える分も無くなる(実測)。"""
    monkeypatch.setattr(embed, "load_onnxruntime", lambda: SimpleNamespace(RunOptions=_RunOptions))
    cpu, gpu = _Session(CPU_PROVIDER), _Session(GPU)
    on_cpu, on_gpu = _embedder(cpu, []), _embedder(gpu, [])
    for room, entries in ((1, None), (1 << 60, {"memory.enable_memory_arena_shrinkage": "cpu:0"}), (1, None)):
        monkeypatch.setattr(embed, "SPARE_ROOM", room)             # 1 バイトは必ず取れる。1 << 60 は、どの PC でも取れない
        on_cpu.embed_query("a"), on_cpu.embed_passages(["a", "b"]), on_gpu.embed_passages(["a"])
        assert [o and o.entries for o in cpu.options] == [entries] * 2 and gpu.options == [None]
        del cpu.options[:], gpu.options[:]


def _field(number: int, value) -> bytes:
    """protobuf の 1 つの項目(整数か、バイト列・文字列)。"""
    if isinstance(value, int):
        return bytes([number << 3, value])
    data = value.encode() if isinstance(value, str) else value
    return bytes([number << 3 | 2, len(data)]) + data


def test_the_real_runtime_can_give_memory_back(monkeypatch):
    """返させる設定の名前と値が、入っている onnxruntime で通る(通らなければ、残りが少ない間、計算がいつも誤りになる)。"""
    import onnxruntime as ort
    value = _field(2, _field(1, _field(1, 1) + _field(2, _field(1, _field(2, "n")))))      # float の、長さ n の並び
    graph = (_field(1, _field(1, "x") + _field(1, "x") + _field(2, "y") + _field(4, "Add")) + _field(2, "g")
             + _field(11, _field(1, "x") + value) + _field(12, _field(1, "y") + value))
    session = ort.InferenceSession(_field(1, 8) + _field(7, graph) + _field(8, _field(2, 13)), providers=[CPU_PROVIDER])
    emb = _embedder(_Session(CPU_PROVIDER), [])
    monkeypatch.setattr(embed, "SPARE_ROOM", 1 << 60)
    options = emb._run_options()
    assert isinstance(options, ort.RunOptions)
    for _ in range(2):
        assert session.run(["y"], {"x": np.ones(3, np.float32)}, options)[0].tolist() == [2, 2, 2]
    options.add_run_config_entry("memory.enable_memory_arena_shrinkage", "cpu:9")          # 値を読んでいる(黙って無視しない)
    with pytest.raises(Exception, match="arena"):
        session.run(["y"], {"x": np.ones(3, np.float32)}, options)


def test_a_question_does_not_wait_for_memory(waits):
    emb = _embedder(_Tight(CPU_PROVIDER, short=1), [])
    with pytest.raises(MemoryError):                              # 検索を何十秒も待たせない
        emb.embed_query("a")
    assert waits == [] and emb.notes == []


BAD_ALLOC = "[ONNXRuntimeError] : 1 : FAIL : bad allocation"
NO_BUFFER = ("[ONNXRuntimeError] : 6 : RUNTIME_EXCEPTION : Non-zero status code returned while running Add node. "
             "Status Message: bfc_arena.cc:358 onnxruntime::BFCArena::AllocateRawInternal "
             "Failed to allocate memory for requested buffer of size 100663296\n")
# DirectML の文は、末尾が OS の言葉(UTF-8 として読めず、UnicodeDecodeError で来る)
DML_FULL = "Status Message: MLOperatorAuthorImpl.cpp(2578) Exception(3) tid(c0dc) 8007000E メモリ リソースが不足しています。"


class _Failing(_Session):
    """実行が、渡した誤りになる。並びを使い切ったら通る(last を渡すと、その誤りが続く)。"""

    def __init__(self, provider: str, *errors: Exception, last: Exception | None = None):
        super().__init__(provider)
        self.errors, self.last, self.sizes = list(errors), last, []

    def run(self, outputs, feeds, options=None):
        self.sizes.append(len(feeds["input_ids"]))
        error = self.errors.pop(0) if self.errors else self.last
        if error is not None:
            raise error
        return super().run(outputs, feeds, options)


@pytest.mark.parametrize("provider, text", [(CPU_PROVIDER, BAD_ALLOC), (CPU_PROVIDER, NO_BUFFER), (GPU, BAD_ALLOC),
                                            (GPU, NO_BUFFER), (GPU, DML_FULL)])
def test_an_allocation_error_from_the_runtime_waits_on_the_same_session(waits, provider, text):
    """onnxruntime は、割り当ての失敗を、文だけの誤りにして返す(文は実物のもの)。メモリが空けば、同じセッションで通る。"""
    session = _Failing(provider, RuntimeError(text))
    emb = _embedder(session, [])
    assert emb.embed_passages(["a"]).shape == (1, 4)
    assert session.sizes == [1, 1] and waits == [2] and emb.opened == [] and emb.provider == provider
    assert len(emb.notes) == 1 and "メモリが足りない" in emb.notes[0] and "\n" not in emb.notes[0]


def test_a_gpu_that_never_has_room_ends_on_the_cpu(waits):
    """GPU のメモリが足りないだけのとき(小さい GPU と大きいモデル)は、待っても通らない。GPU の誤りの続け方に進む。"""
    full, cpu = RuntimeError(DML_FULL), _Session(CPU_PROVIDER)
    first = _Failing(GPU, last=full)
    emb = _embedder(first, [_Failing(GPU, last=full), cpu])
    vecs = emb.embed_passages(["x" * (i % 7 + 1) for i in range(40)])
    assert np.allclose(np.linalg.norm(vecs, axis=1), 1.0)
    assert waits == [2, 10, 30] and first.sizes == [32, 32, 16, 8, 8, 8]      # 待つ間は作り直さない
    assert emb.opened == [GPU, CPU_PROVIDER] and emb.provider == CPU_PROVIDER and "8007000E" in emb.gpu_fallback

    emb = _embedder(_Failing(GPU, last=full), [_Failing(GPU, last=full)], cpu_batch_size=0)
    with pytest.raises(EmbedRunError, match="やり直しても通りません.*8007000E"):         # device = "gpu"
        emb.embed_passages(["a"])


def test_the_pc_running_out_of_memory_on_the_gpu_does_not_end_on_the_cpu(waits):
    gpu = _Failing(GPU, RuntimeError("887A0005 device removed"), last=RuntimeError(BAD_ALLOC))
    emb = _embedder(gpu, [])                                      # GPU の誤りの後のやり直しで足りなくなっても同じ
    with pytest.raises(MemoryError, match="bad allocation"):
        emb.embed_passages(["a"])
    assert waits == [2, 10, 30] and emb.opened == [] and emb.provider == GPU


def test_only_auto_lets_a_running_gpu_fall_back(monkeypatch):
    made = []

    class Fake:
        def __init__(self, spec, threads=0, batch_size=16, provider=CPU_PROVIDER, cpu_batch_size=0, log=None):
            self.provider, self.batch_size = provider, batch_size
            made.append((provider, cpu_batch_size, log))

    monkeypatch.delenv("CF_TEST_EMBEDDER")
    monkeypatch.setattr(embed, "OnnxEmbedder", Fake)
    monkeypatch.setattr(embed, "gpu_provider", lambda: GPU)
    notes: list[str] = []
    embed.make_embedder(EmbeddingConfig(), for_index=True, log=notes.append)
    embed.make_embedder(EmbeddingConfig(batch_size=4), for_index=True, log=notes.append)
    embed.make_embedder(EmbeddingConfig(device="gpu"), for_index=True, log=notes.append)
    embed.make_embedder(EmbeddingConfig(batch_size=0), for_index=True, log=notes.append)   # 0 は「替えない」ではない
    assert made == [(GPU, 8, notes.append), (GPU, 4, notes.append), (GPU, 0, notes.append), (GPU, 1, notes.append)]


class _Stopping(HashEmbedder):
    """GPU で動いているふりをして、fail_at 回目の呼び出しで、モデルの実行の誤りになる。"""
    provider = GPU

    def __init__(self, fail_at: int | None = None, fall_back_at: int | None = None):
        self.calls = self.passages = 0
        self.fail_at, self.fall_back_at, self.gpu_fallback = fail_at, fall_back_at, ""

    def embed_passages(self, texts, progress=None):
        self.calls += 1
        if self.calls == self.fail_at:
            raise EmbedRunError("887A0005 the device was removed")
        if self.calls == self.fall_back_at:
            self.gpu_fallback = "887A0005 the device was removed"
        self.passages += len(texts)
        return super().embed_passages(texts)


def _build(ws: Path, corpus: Path, log=None, **kw) -> dict:
    return build_index(load_config(write_config(ws, corpus)), progress=False, log=log or (lambda s: None), **kw)


def test_a_failed_embedding_run_keeps_what_was_computed(tmp_path, corpus_copy, monkeypatch, capsys):
    monkeypatch.setattr(indexer, "EMBED_TASK", 2)
    ws = tmp_path / "ws"
    index = ws / ".cf" / "index.db"
    with pytest.raises(EmbedError) as caught:
        _build(ws, corpus_copy, embedder=_Stopping(fail_at=3))
    text = str(caught.value)
    assert isinstance(caught.value, BuildError)
    assert "埋め込みの計算が途中で止まりました(887A0005 the device was removed)" in text
    assert "今回計算した 4 passage の埋め込みは残してある" in text and "続きから計算します" in text
    assert '[embedding] device を "cpu"' in text                  # GPU で止まったときだけ、CPU での作り方を添える
    assert not index.exists() and not list(index.parent.glob("index.db.tmp-*"))
    assert index.with_name("index.db.partial").exists()

    again = _Stopping()
    result = _build(ws, corpus_copy, embedder=again)
    assert result["timings"]["reused_passages"] == 4             # 止まる前に計算した分は、計算し直さない
    assert again.passages == result["timings"]["embedded_passages"] > 0
    assert not index.with_name("index.db.partial").exists()

    # コマンドでは、traceback を出さずに 5 で終わる(前の索引は、そのまま)
    before = index.read_bytes()
    (corpus_copy / "docs" / "added.md").write_text("# added\n\nnew text to embed\n", encoding="utf-8")
    monkeypatch.setattr(indexer, "make_embedder", lambda *a, **kw: _Stopping(fail_at=1))
    assert cli_main(["index", "--config", str(ws), "--quiet"]) == 5
    err = capsys.readouterr().err
    assert "Traceback" not in err and "埋め込みの計算が途中で止まりました" in err
    assert index.read_bytes() == before


class _OutOfMemory(_Stopping):
    """fail_at 回目の呼び出しで、メモリの割り当てに失敗する。"""
    def embed_passages(self, texts, progress=None):
        if self.calls + 1 == self.fail_at:
            raise MemoryError(NO_ROOM)
        return super().embed_passages(texts)


def test_a_lack_of_memory_keeps_what_was_computed_and_says_what_to_do(tmp_path, corpus_copy, monkeypatch, capsys):
    monkeypatch.setattr(indexer, "EMBED_TASK", 2)
    ws = tmp_path / "ws"
    index = ws / ".cf" / "index.db"
    write_config(ws, corpus_copy)
    monkeypatch.setattr(indexer, "make_embedder", lambda *a, **kw: _OutOfMemory(fail_at=3))
    assert cli_main(["index", "--config", str(ws), "--quiet"]) == 5
    err = capsys.readouterr().err
    assert "Traceback" not in err and f"メモリが足りないので、索引づくりを止めました({NO_ROOM})。" in err
    assert "ほかのプログラムを閉じて、もう一度" in err
    assert "今回計算した 4 passage の埋め込みは残してあるので、続きから計算します" in err
    assert "[embedding]" not in err                               # CPU での作り方は勧めない(メモリは空かない)
    assert not index.exists() and not list(index.parent.glob("index.db.tmp-*"))

    again = _Stopping()
    result = _build(ws, corpus_copy, embedder=again)
    assert result["timings"]["reused_passages"] == 4              # 続きから作る
    assert again.passages == result["timings"]["embedded_passages"] > 0
    assert not index.with_name("index.db.partial").exists()


def test_a_lack_of_memory_does_not_claim_what_could_not_be_saved(tmp_path, corpus_copy, monkeypatch):
    monkeypatch.setattr(indexer, "EMBED_TASK", 2)

    def flush(self):
        raise MemoryError
    monkeypatch.setattr(indexer._Resume, "flush", flush)
    with pytest.raises(EmbedError) as caught:
        _build(tmp_path / "ws", corpus_copy, embedder=_OutOfMemory(fail_at=3))
    text = str(caught.value)
    assert text.startswith("メモリが足りないので") and "今回計算した" not in text


def test_a_lack_of_memory_outside_the_embedding_loop_keeps_the_partial_file(tmp_path, corpus_copy, monkeypatch):
    """止まった後の索引づくりが、残した分を読むところでまた足りなくなっても、残した分を消さない。"""
    monkeypatch.setattr(indexer, "EMBED_TASK", 2)
    ws = tmp_path / "ws"
    index = ws / ".cf" / "index.db"
    with pytest.raises(EmbedError):
        _build(ws, corpus_copy, embedder=_OutOfMemory(fail_at=3))
    with monkeypatch.context() as m:
        def empty(*a, **kw):
            raise MemoryError
        m.setattr(indexer.np, "empty", empty)
        with pytest.raises(EmbedError, match="^メモリが足りないので、索引づくりを止めました。\n") as caught:
            _build(ws, corpus_copy, embedder=_Stopping())
    assert "続きから計算します" in str(caught.value)
    assert index.with_name("index.db.partial").exists() and not list(index.parent.glob("index.db.tmp-*"))
    assert _build(ws, corpus_copy, embedder=_Stopping())["timings"]["reused_passages"] == 4


def test_an_error_on_the_cpu_does_not_suggest_the_cpu(tmp_path, corpus_copy):
    stopping = _Stopping(fail_at=1)
    stopping.provider = CPU_PROVIDER
    with pytest.raises(EmbedError) as caught:
        _build(tmp_path / "ws", corpus_copy, embedder=stopping)
    text = str(caught.value)
    assert "計算し直します" in text and "0 passage" not in text and "[embedding]" not in text


def test_an_error_after_the_cpu_took_over_does_not_suggest_the_cpu(tmp_path, corpus_copy, monkeypatch):
    monkeypatch.setattr(indexer, "EMBED_TASK", 2)

    class Switching(_Stopping):
        def embed_passages(self, texts, progress=None):
            vecs = super().embed_passages(texts)
            if self.gpu_fallback:
                self.provider = CPU_PROVIDER                      # OnnxEmbedder は、替えたときに実行先も替える
            return vecs

    with pytest.raises(EmbedError) as caught:
        _build(tmp_path / "ws", corpus_copy, embedder=Switching(fail_at=3, fall_back_at=1))
    assert "今回計算した 4 passage" in str(caught.value) and "[embedding]" not in str(caught.value)


def test_the_index_says_when_the_cpu_finished_what_the_gpu_started(tmp_path, corpus_copy, monkeypatch):
    monkeypatch.setattr(indexer, "EMBED_TASK", 2)
    ws = tmp_path / "ws"
    lines: list[str] = []
    _build(ws, corpus_copy, log=lines.append, embedder=_Stopping(fall_back_at=2))
    done = [s for s in lines if s.startswith("埋め込み: ")]
    assert len(done) == 1 and done[0].endswith(f"GPU({GPU})、途中から CPU)")
    meta = load_meta(ws / ".cf" / "index.db")["embedding"]
    assert meta["provider"] == GPU and meta["provider_fallback"] == CPU_PROVIDER
    # 途中の知らせを見ていなくても(--quiet)、終わりの要約と status で分かる
    assert f"埋め込みの計算: GPU({GPU})の実行が途中で誤りになり、残りを CPU で計算しました" in status_human({"embedding": meta})

    lines.clear()
    (corpus_copy / "docs" / "added.md").write_text("# added\n\nnew text to embed\n", encoding="utf-8")
    _build(ws, corpus_copy, log=lines.append, embedder=_Stopping())
    done = [s for s in lines if s.startswith("埋め込み: ")]
    assert len(done) == 1 and done[0].endswith(f"GPU({GPU}))")
    meta = load_meta(ws / ".cf" / "index.db")["embedding"]
    assert "provider_fallback" not in meta and "埋め込みの計算" not in status_human({"embedding": meta})


class _FakeTokenizer(_Tok):
    """tokenizers 0.x の形。切り方と埋め方は、読んだものの関数で決める。"""
    @staticmethod
    def from_file(path):
        return _FakeTokenizer()

    def __init__(self):
        self.max_length, self.padding = None, "tokenizer.json の埋め方"

    def enable_truncation(self, max_length):
        self.max_length = max_length

    def token_to_id(self, token):
        return None

    def no_padding(self):
        self.padding = None


class _FakeTokenizer1:
    """tokenizers 1.0 の形。読んだものは設定だけを持ち、切り方と埋め方は属性で決め、compile() が返すもので文を分ける。"""
    @staticmethod
    def from_file(path):
        return _FakeTokenizer1()

    def __init__(self):
        self.truncation, self.padding = None, "tokenizer.json の埋め方"

    def compile(self):
        return _Compiled(self.truncation, self.padding)


class _Compiled(_Tok):
    def __init__(self, truncation, padding):
        self.truncation, self.padding = truncation, padding

    def token_to_id(self, token):
        return 1 if token == "<pad>" else None


@pytest.fixture
def fake_runtime(monkeypatch, tmp_path):
    """onnxruntime と tokenizers を偽物にして、本物の OnnxEmbedder を作れるようにする。返すのは、これから作られる
    セッションの並び(作るたびに、頭から 1 つ使う)と、作ったときに頼まれた実行先の並び。"""
    import sys
    onnx, tok = tmp_path / "model.onnx", tmp_path / "tokenizer.json"
    onnx.write_bytes(b"onnx")
    tok.write_text("{}", encoding="utf-8")
    sessions: list[_Session] = []
    asked: list[list[str]] = []

    def inference_session(path, sess_options=None, providers=None):
        asked.append(list(providers))
        return sessions.pop(0)

    ort = SimpleNamespace(SessionOptions=lambda: SimpleNamespace(), InferenceSession=inference_session,
                          ExecutionMode=SimpleNamespace(ORT_SEQUENTIAL=0), RunOptions=_RunOptions,
                          get_available_providers=lambda: [GPU, CPU_PROVIDER])
    monkeypatch.setitem(sys.modules, "onnxruntime", ort)
    monkeypatch.setitem(sys.modules, "tokenizers", SimpleNamespace(Tokenizer=_FakeTokenizer))
    monkeypatch.setattr(embed, "model_files", lambda spec: (onnx, tok))
    spec = SimpleNamespace(name="org/model", revision="r1", max_tokens=16, dim=0, pooling="mean", license="",
                           passage_prefix="", query_prefix="")
    monkeypatch.setattr(embed, "resolve_model", lambda cfg: spec)
    monkeypatch.delenv("CF_TEST_EMBEDDER")
    return SimpleNamespace(sessions=sessions, asked=asked, spec=spec)


def test_the_tokenizer_cuts_at_the_model_limit_and_does_not_pad_with_tokenizers_0_and_1(fake_runtime, monkeypatch):
    """tokenizers 0.x(enable_truncation・no_padding)でも、1.0(属性で決めて compile())でも、同じ設定で文を分ける。"""
    import sys
    fake_runtime.sessions[:] = [_Session(CPU_PROVIDER)]
    emb = embed.OnnxEmbedder(fake_runtime.spec)
    assert isinstance(emb.tok, _FakeTokenizer) and emb.tok.max_length == 16 and emb.tok.padding is None
    assert emb.pad_id == 0

    monkeypatch.setitem(sys.modules, "tokenizers", SimpleNamespace(
        Tokenizer=_FakeTokenizer1, Truncation=lambda max_length: SimpleNamespace(max_length=max_length)))
    fake_runtime.sessions[:] = [_Session(CPU_PROVIDER)]
    emb = embed.OnnxEmbedder(fake_runtime.spec)
    assert isinstance(emb.tok, _Compiled) and emb.tok.truncation.max_length == 16 and emb.tok.padding is None
    assert emb.pad_id == 1 and emb.embed_passages(["a", "longer"]).shape == (2, 4)


def test_a_real_embedder_checks_the_provider_and_turns_off_the_silent_fallback(fake_runtime):
    gpu = _Session(GPU)
    fake_runtime.sessions[:] = [gpu]
    emb = embed.OnnxEmbedder(fake_runtime.spec, provider=GPU, cpu_batch_size=8)
    assert emb.provider == GPU and emb.dim == 4 and gpu.runs == 1 and gpu.fallback_disabled
    assert fake_runtime.asked == [[GPU, CPU_PROVIDER]]

    # onnxruntime は、GPU の実行先を始められないと、何も言わずに CPU のセッションを返す。GPU のものとして使わない
    fake_runtime.sessions[:] = [_Session(CPU_PROVIDER)]
    with pytest.raises(RuntimeError, match="DmlExecutionProvider を使えませんでした"):
        embed.OnnxEmbedder(fake_runtime.spec, provider=GPU)

    # 作り直すときも同じ(黙って CPU になったセッションで続けず、知らせを出して CPU に替える)
    notes: list[str] = []
    cpu = _Session(CPU_PROVIDER)
    fake_runtime.sessions[:] = [_Session(GPU), _Session(CPU_PROVIDER), cpu]
    emb = embed.OnnxEmbedder(fake_runtime.spec, provider=GPU, cpu_batch_size=8, log=notes.append)
    emb.session.failures = None
    assert emb.embed_passages(["a"]).shape == (1, 4)
    assert emb.provider == CPU_PROVIDER and emb.session is cpu and emb.batch_size == 8
    assert len(notes) == 1 and "残りは CPU で計算します" in notes[0] and "使えませんでした" in notes[0]


def test_an_error_in_the_first_run_is_a_gpu_that_cannot_start(fake_runtime, monkeypatch):
    monkeypatch.setattr(embed, "gpu_provider", lambda: GPU)
    notes: list[str] = []
    broken, cpu = _Session(GPU, failures=None), _Session(CPU_PROVIDER)
    fake_runtime.sessions[:] = [broken, cpu]
    emb = embed.make_embedder(EmbeddingConfig(), for_index=True, log=notes.append)
    # 始めの 1 回は、やり直しも作り直しもしない(作れなかったものとして、前からの形で CPU に替える)
    assert broken.runs == 1 and fake_runtime.asked == [[GPU, CPU_PROVIDER], [CPU_PROVIDER]]
    assert emb.provider == CPU_PROVIDER and emb.batch_size == 8 and emb.gpu_fallback == ""
    assert notes == [f"注意: GPU({GPU})で埋め込みを始められないので、CPU で計算します"
                     "(RuntimeError: 887A0005 device removed (run 1))"]                # 内部の型の名前は出さない

    fake_runtime.sessions[:] = [_Session(GPU, failures=None)]
    with pytest.raises(embed.ModelUnavailable, match=r"読み込めません\(RuntimeError: 887A0005 device removed"):
        embed.make_embedder(EmbeddingConfig(device="gpu"), for_index=True)


def test_the_session_is_made_before_the_tokenizer_is_read(fake_runtime, monkeypatch):
    """tokenizers は、メモリを割り当てられないと、例外にせずにプロセスを終わらせる。足りなければ例外になるセッションを
    先に作り、足りないときは tokenizer を読まずに止まる(索引づくりは MemoryError、検索は keyword だけで答える)。"""
    read: list[int] = []
    real = embed.load_tokenizer
    monkeypatch.setattr(embed, "load_tokenizer", lambda path, limit: read.append(len(fake_runtime.asked)) or real(path, limit))
    fake_runtime.sessions[:] = [_Session(CPU_PROVIDER)]
    embed.OnnxEmbedder(fake_runtime.spec)
    assert read == [1]                                            # セッションを 1 つ作った後

    def no_room(self, provider):
        raise RuntimeError("[ONNXRuntimeError] : 6 : RUNTIME_EXCEPTION : Exception during initialization: bad allocation")
    monkeypatch.setattr(embed.OnnxEmbedder, "_open_session", no_room)
    with pytest.raises(MemoryError, match="bad allocation"):
        embed.make_embedder(EmbeddingConfig(device="cpu"), for_index=True)
    with pytest.raises(embed.ModelNeedsMemory, match=r"^PC のメモリが足りません\(.*bad allocation"):
        embed.make_embedder(EmbeddingConfig())
    assert read == [1]


def test_a_tokenizer_that_would_not_fit_is_not_read(fake_runtime, monkeypatch):
    """量子化したモデルでは、セッションより tokenizer のほうが多く使う。読む前に、要る分を取れるかを確かめて止まる。"""
    monkeypatch.setattr(embed, "_tokenizer_need", lambda text, compiled: 1 << 60)      # どの PC でも取れない大きさ
    monkeypatch.setattr(_FakeTokenizer, "from_file", staticmethod(lambda path: pytest.fail("tokenizer を読んだ")))
    fake_runtime.sessions[:] = [_Session(CPU_PROVIDER), _Session(CPU_PROVIDER)]
    with pytest.raises(MemoryError, match="Unable to allocate"):
        embed.make_embedder(EmbeddingConfig(device="cpu"), for_index=True)
    with pytest.raises(embed.ModelNeedsMemory, match="Unable to allocate"):
        embed.make_embedder(EmbeddingConfig())


@pytest.mark.parametrize("name", ["onnxruntime", "tokenizers"])
def test_a_library_that_would_not_fit_is_not_imported(fake_runtime, monkeypatch, name):
    """足りないまま読み込むと、入っていないときと同じ ImportError になる(実測)。取り違えると、索引づくりは keyword だけの索引を
    作り、検索は「モデルが無い」と答える。初めて読み込む前に、足りるかを確かめる。"""
    import sys
    monkeypatch.setattr(embed, "LOAD_ROOM", 1 << 60)              # どの PC でも取れない大きさ
    fake_runtime.sessions[:] = [_Session(CPU_PROVIDER)]
    assert embed.make_embedder(EmbeddingConfig()).dim == 4        # 読み込んだ後は、確かめない
    monkeypatch.delitem(sys.modules, name)
    for device in ("cpu", "auto", "gpu"):
        fake_runtime.sessions[:] = [_Session(CPU_PROVIDER if device == "cpu" else GPU), _Session(CPU_PROVIDER)]
        with pytest.raises(MemoryError, match="Unable to allocate"):
            embed.make_embedder(EmbeddingConfig(device=device), for_index=True)
    fake_runtime.sessions[:] = [_Session(CPU_PROVIDER)]
    with pytest.raises(embed.ModelNeedsMemory, match="Unable to allocate"):
        embed.make_embedder(EmbeddingConfig())


WORDS = [f"w{i}" for i in range(1000)]
MERGES = [[a, "x"] for a in WORDS]
TOKENIZERS = {
    "Unigram": {"type": "Unigram", "unk_id": 0, "vocab": [[w, -1.5] for w in WORDS]},
    "BPE": {"type": "BPE", "vocab": {w: i for i, w in enumerate(WORDS)}, "merges": MERGES},
    "BPE(前の形)": {"type": "BPE", "vocab": {w: i for i, w in enumerate(WORDS)}, "merges": [" ".join(m) for m in MERGES]},
    "WordPiece": {"type": "WordPiece", "unk_token": "[UNK]", "vocab": {w: i for i, w in enumerate(WORDS)}},
    "知らない方式": {"type": "New", "vocab": {w: i for i, w in enumerate(WORDS)}},
}


@pytest.mark.parametrize("kind, words, old, new", [            # 1 語あたりのバイト数(tokenizers 0.x・1.0)
    ("Unigram", 1000, 1200, 1700), ("BPE", 3000, 300, 300), ("BPE(前の形)", 2000, 300, 450), ("WordPiece", 1000, 300, 450),
    ("知らない方式", 1000, 1200, 1700)])
def test_the_room_for_the_tokenizer_is_counted_from_its_words(fake_runtime, monkeypatch, kind, words, old, new):
    """要る量は、ファイルの大きさ(字下げの有無で 2 倍違う)では決まらない。語の数と、方式と、tokenizers の版で見積もる。"""
    import sys
    asked: list[int] = []
    monkeypatch.setattr(embed.np, "empty", lambda size, dtype: asked.append(size))
    path = embed.model_files(fake_runtime.spec)[1]
    data = {"version": "1.0", "added_tokens": [{"id": 0, "content": "BPE"}], "decoder": {"type": "WordPiece"},
            "model": TOKENIZERS[kind]}
    one = SimpleNamespace(Tokenizer=_FakeTokenizer1, Truncation=lambda max_length: SimpleNamespace(max_length=max_length))
    for lib in (sys.modules["tokenizers"], one):
        monkeypatch.setitem(sys.modules, "tokenizers", lib)
        for indent in (None, 2):
            path.write_text(json.dumps(data, indent=indent), encoding="utf-8")
            embed.load_tokenizer(path, 16)
    # ファイルの頭と、項目の名前の分だけ、語の数より少し多い
    for need, size in zip(asked, (old, old, new, new), strict=True):
        assert words * size <= need <= (words + 20) * size


def test_a_model_is_let_go_at_once_even_after_a_lack_of_memory(fake_runtime, waits, monkeypatch):
    """誤りと、それを受けた関数の変数が互いをつかむと、使い終わったモデルのメモリが、次のごみ集めまで残る(実測で、
    索引ができた後の要約を、足りずに出せないことがあった)。"""
    class Full(_Session):
        def run(self, outputs, feeds, options=None):
            if self.failures:
                self.failures -= 1
                raise RuntimeError(BAD_ALLOC) if self.failures % 2 else MemoryError(NO_ROOM)
            return super().run(outputs, feeds, options)

    gc.collect()
    gc.disable()
    try:
        fake_runtime.sessions[:] = [Full(CPU_PROVIDER)]
        emb = embed.make_embedder(EmbeddingConfig(device="cpu"), for_index=True)
        emb.session.failures = 3
        assert emb.embed_passages(["a"]).shape == (1, 4) and waits == [2, 10, 30]
        left = weakref.ref(emb)
        del emb
        assert left() is None

        monkeypatch.setattr(embed, "_tokenizer_need", lambda text, compiled: 1 << 60)      # tokenizer の分が足りない
        for for_index, kind in ((True, MemoryError), (False, embed.ModelNeedsMemory)):
            fake_runtime.sessions[:] = [Full(CPU_PROVIDER)]
            left = weakref.ref(fake_runtime.sessions[0])
            try:
                embed.make_embedder(EmbeddingConfig(device="cpu"), for_index=for_index)
            except kind:
                pass
            assert fake_runtime.sessions == [] and left() is None
    finally:
        gc.enable()


def test_waiting_for_memory_is_shown_on_the_cpu_too(fake_runtime, waits):
    notes: list[str] = []
    fake_runtime.sessions[:] = [_Tight(CPU_PROVIDER)]
    emb = embed.make_embedder(EmbeddingConfig(device="cpu"), for_index=True, log=notes.append)
    emb.session.short = 1
    assert emb.embed_passages(["a"]).shape == (1, 4)
    assert waits == [2] and len(notes) == 1 and "メモリが足りないので、2 秒待って" in notes[0]


def test_a_lack_of_memory_at_the_start_neither_moves_to_the_cpu_nor_gives_up_embeddings(fake_runtime, monkeypatch):
    monkeypatch.setattr(embed, "gpu_provider", lambda: GPU)
    notes: list[str] = []
    fake_runtime.sessions[:] = [_Tight(GPU, short=1), _Session(CPU_PROVIDER)]
    with pytest.raises(MemoryError, match="Unable to allocate"):  # ModelUnavailable だと、keyword だけの索引になる
        embed.make_embedder(EmbeddingConfig(), for_index=True, log=notes.append)
    assert fake_runtime.asked == [[GPU, CPU_PROVIDER]] and notes == []

    # GPU のメモリが足りないのかもしれないときは、前と同じ(CPU で計算する)。その CPU でも足りなければ止まる
    fake_runtime.sessions[:] = [_Failing(GPU, RuntimeError(DML_FULL)), _Session(CPU_PROVIDER)]
    assert embed.make_embedder(EmbeddingConfig(), for_index=True, log=notes.append).provider == CPU_PROVIDER
    assert len(notes) == 1 and "GPU(DmlExecutionProvider)で埋め込みを始められないので" in notes[0]
    fake_runtime.sessions[:] = [_Failing(GPU, RuntimeError(DML_FULL)), _Failing(CPU_PROVIDER, RuntimeError(NO_BUFFER))]
    with pytest.raises(MemoryError, match="Failed to allocate memory"):
        embed.make_embedder(EmbeddingConfig(), for_index=True)

    fake_runtime.sessions[:] = [_Tight(CPU_PROVIDER, short=1)]    # 検索では、前と同じ(keyword だけで答える)
    with pytest.raises(embed.ModelNeedsMemory, match="MemoryError: Unable to allocate"):
        embed.make_embedder(EmbeddingConfig())
