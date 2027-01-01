"""検索の上位を並べ直す機能([search] rerank)。モデルの実物を使うのは、終わりの 1 つだけ(手元に無ければ飛ばす)。"""
from __future__ import annotations

import time

import numpy as np
import pytest
from test_document_ranking import LONG, OTHER, make_docs

from context_foundation import embed, rerank, search
from context_foundation.cli import main as cli_main
from context_foundation.config import ConfigError, EmbeddingConfig, config_data, load_config
from context_foundation.embed import EmbedRunError, ModelNeedsMemory, ModelUnavailable, model_files, model_folder
from context_foundation.evalkit.runner import RerankSkipped, run_retrieval
from context_foundation.search import NO_MEMORY, Searcher
from context_foundation.webui import UiState

PAGES = {f"p{i}.md": f"# 申請 {i}\n\n有給休暇の申請の手順、その {i}。{'正解' if i == 7 else ''}\n" for i in range(12)}
Q = "有給休暇の申請"


class Fake:
    """「正解」のある passage に高い点を付ける。"""
    calls = 0

    def scores(self, query, texts):
        Fake.calls += 1
        return np.array([5.0 if "正解" in t else 0.0 for t in texts], dtype=np.float32)


@pytest.fixture
def fake(monkeypatch):
    Fake.calls = 0
    monkeypatch.setattr(search, "make_reranker", lambda cfg: Fake())


def searcher(tmp_path, extra="[search]\nrerank = true\n"):
    return Searcher.from_config(load_config(make_docs(tmp_path, PAGES, extra=extra)))


def paths(resp):
    return [p["path"] for p in resp.passages]


def test_order_mixes_the_score_with_the_original_rank():
    assert rerank.rerank_order(np.array([0.0, 0.0, 0.0])) == [0, 1, 2]               # 点が同じなら、元の順
    assert rerank.rerank_order(np.array([0.0, 1.0, 9.0, 0.0])) == [2, 0, 1, 3]
    assert rerank.rerank_order(np.array([8.0, 9.0])) == [1, 0]
    assert rerank.rerank_order(np.array([1.0, np.nan])) == [0, 1]
    assert rerank.rerank_order(np.zeros(0)) == []


def test_reranks_documents_only_when_asked(tmp_path, fake):
    off = searcher(tmp_path, extra="").search(Q, top_k=12)
    assert Fake.calls == 0 and "rerank_ms" not in off.timings and "rerank_score" not in off.passages[0]
    s = searcher(tmp_path)
    on = s.search(Q, top_k=12)
    assert Fake.calls == 1 and "rerank_ms" in on.timings and sorted(paths(on)) == sorted(paths(off))
    assert "p7.md" in paths(on)[:2] and on.passages[paths(on).index("p7.md")]["rerank_score"] == 5.0
    assert [p["rank"] for p in on.passages] == list(range(1, 13))
    assert "p7.md" in paths(s.search(Q, top_k=2))           # 返す数より下の候補も、並べ直しの対象
    for mode in ("keyword", "semantic"):
        assert "rerank_ms" not in s.search(Q, mode=mode).timings


def test_does_not_rerank_code(indexed_workspace, fake):
    cfg = load_config(indexed_workspace / ".cf" / "config.toml")
    cfg.search.rerank = True
    s = Searcher.from_config(cfg)
    q = "a worker takes a job from the queue"
    assert "rerank_ms" not in s.search(q).timings
    assert s.warm_up() is True and Fake.calls == 0
    assert "rerank_ms" in s.search(q, source_ids=["docs"]).timings


def test_keeps_the_original_order_when_it_cannot_rerank_and_recovers(tmp_path, monkeypatch):
    want = paths(searcher(tmp_path, extra="").search(Q, top_k=12))
    s = searcher(tmp_path)
    monkeypatch.setenv("CF_MODEL_CACHE", str(tmp_path / "no-models"))
    resp = s.search(Q, top_k=12)
    assert paths(resp) == want and resp.mode == "hybrid"
    assert any("rerank was skipped" in n and "model download --reranker" in n for n in resp.notes)
    for error in (ModelNeedsMemory("x"), ModelUnavailable("broken")):
        monkeypatch.setattr(search, "make_reranker", lambda cfg, e=error: (_ for _ in ()).throw(e))
        resp = s.search(Q, top_k=12)
        assert paths(resp) == want and any("rerank was skipped" in n for n in resp.notes)
    monkeypatch.setattr(search, "make_reranker", lambda cfg: Fake())
    assert "rerank_ms" in s.search(Q).timings               # 取得した後・メモリが空いた後は、次の検索から
    for error in (MemoryError("bad allocation"), EmbedRunError("failed"), TypeError("x")):
        monkeypatch.setattr(Fake, "scores", lambda self, q, t, e=error: (_ for _ in ()).throw(e))
        resp = s.search(Q, top_k=12)
        assert paths(resp) == want and resp.mode == "hybrid" and any("rerank was skipped" in n for n in resp.notes)
        assert not any(NO_MEMORY in n for n in resp.notes)   # keyword に切り替えたときの印と混同されない


def test_one_long_page_does_not_fill_the_top_after_reranking(tmp_path, monkeypatch):
    class LikesLong:
        def scores(self, query, texts):
            return np.array([5.0 if "その" in t else 0.0 for t in texts], dtype=np.float32)
    monkeypatch.setattr(search, "make_reranker", lambda cfg: LikesLong())
    path = make_docs(tmp_path, {"long.md": LONG, "a.md": OTHER, "b.md": OTHER}, extra="[search]\nrerank = true\n")
    resp = Searcher.from_config(load_config(path)).search(Q, top_k=7)
    assert "rerank_ms" in resp.timings and len(resp.passages) == 7
    assert sorted(paths(resp)[:4]) == ["a.md", "b.md", "long.md", "long.md"]


def test_invalid_scores_are_not_shown(tmp_path, monkeypatch):
    monkeypatch.setattr(search, "make_reranker", lambda cfg: Fake())
    monkeypatch.setattr(Fake, "scores", lambda self, q, t: np.full(len(t), np.nan, dtype=np.float32))
    resp = searcher(tmp_path).search(Q)
    assert any("rerank was skipped" in n for n in resp.notes) and "rerank_score" not in resp.passages[0]


def test_a_different_file_is_not_loaded(tmp_path, monkeypatch, capsys, outside_any_workspace):
    cfg = EmbeddingConfig(cache_dir=str(tmp_path))
    spec = rerank.reranker_spec(cfg)
    for name in spec.files:
        (model_folder(spec) / name).parent.mkdir(parents=True, exist_ok=True)
        (model_folder(spec) / name).write_bytes(b"other")
    with pytest.raises(ModelUnavailable, match="not the expected file") as e:
        rerank.make_reranker(cfg)
    assert str(tmp_path) not in str(e.value)
    monkeypatch.setenv("CF_MODEL_CACHE", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert cli_main(["model", "info", "--reranker"]) == 0
    out = capsys.readouterr().out
    assert "配布元のものと違う" in out and "手元にあります" not in out


def test_eval_stops_instead_of_mixing_and_records_the_model(tmp_path, fake, monkeypatch):
    s = searcher(tmp_path)
    assert s.reranker_name("hybrid") == rerank.RERANKER.repo and s.reranker_name("keyword") is None
    cases = {"c": {"question": Q}}
    assert len(run_retrieval(cases, s, ["keyword", "hybrid"], "r", 5)) == 2
    s = searcher(tmp_path)
    monkeypatch.setattr(search, "make_reranker", lambda cfg: (_ for _ in ()).throw(ModelUnavailable("x")))
    assert len(run_retrieval(cases, s, ["keyword"], "r", 5)) == 1
    with pytest.raises(RerankSkipped):
        run_retrieval(cases, s, ["hybrid"], "r", 5)


def test_an_open_page_picks_up_the_setting(tmp_path, fake, monkeypatch):
    path = make_docs(tmp_path, PAGES)
    state = UiState(load_config(path))
    assert state.refresh_config() is False
    path.write_text(path.read_text(encoding="utf-8") + "[search]\nrerank = true\n", encoding="utf-8")
    assert state.refresh_config() is True and state.cfg.search.rerank is True
    for _ in range(200):                       # 読み直しは、裏のスレッドで終わる
        if state.embedding == "ready":
            break
        time.sleep(0.05)
    assert state.search({"q": [Q]})["rerank_skipped"] is None
    for error, want in ((ModelUnavailable("x"), "unavailable"), (MemoryError(), "memory")):
        monkeypatch.setattr(search, "make_reranker", lambda cfg, e=error: (_ for _ in ()).throw(e))
        state.searcher._rerank_model = None
        assert state.search({"q": [Q]})["rerank_skipped"] == want


def test_index_without_reranking_stays_readable_by_older_versions(tmp_path):
    cfg = load_config(make_docs(tmp_path, PAGES))
    assert "rerank" not in config_data(cfg)["search"]             # 0.8 は、知らない項目があると止まる
    cfg.search.rerank = True
    assert config_data(cfg)["search"]["rerank"] is True


def test_config_takes_only_true_or_false(tmp_path):
    with pytest.raises(ConfigError):
        searcher(tmp_path, extra="[search]\nrerank = 'some/model'\n")


def test_model_command(tmp_path, monkeypatch, capsys, outside_any_workspace):
    monkeypatch.setenv("CF_MODEL_CACHE", str(tmp_path / "models"))
    monkeypatch.chdir(tmp_path)
    assert cli_main(["model", "info", "--reranker"]) == 0
    out = capsys.readouterr().out
    assert rerank.RERANKER.repo in out and "MIT" in out and "約 44 MB" in out and "model download --reranker" in out
    got = []
    monkeypatch.setattr(embed, "download_model", lambda spec, log: got.append(spec) or model_folder(spec))
    assert cli_main(["model", "download", "--reranker"]) == 0
    assert got[0].repo == rerank.RERANKER.repo and set(got[0].files) == {got[0].onnx_file, got[0].tokenizer_file}
    assert "rerank = true" in capsys.readouterr().out
    assert cli_main(["model", "use", "--reranker", str(tmp_path)]) == 2
    assert cli_main(["model", "info", "--reranker", "--model", "x"]) == 2


@pytest.mark.model
def test_real_model_puts_the_answer_first(monkeypatch):
    spec = rerank.reranker_spec(EmbeddingConfig())
    try:
        model_files(spec)
    except ModelUnavailable:
        pytest.skip("並べ直しのモデルが手元にありません(`model download --reranker` で取得すると流れます)")
    r = rerank.make_reranker(EmbeddingConfig())
    texts = ["休日の駐車場の利用は、事前の連絡が要ります。", "有給休暇は、三日前までに上長へ申請してください。" * 200, ""]
    z = r.scores("有給休暇はいつまでに申請しますか", texts)
    assert z.shape == (3,) and z.argmax() == 1
    # 8 ビットの計算なので、点は、一緒に計算する本文の長さで 0.5 ほど動く。順は変わらない
    alone = [r.scores("有給休暇はいつまでに申請しますか", [t])[0] for t in texts]
    assert np.argsort(alone).tolist() == np.argsort(z).tolist()
    assert np.isfinite(r.scores("長い質問 " * 2000, texts)).all()
