"""文書が主の索引での、hybrid のまとめ方(点の加重平均・1 ファイルの上限)と、既定の対応表の当て方。"""
from __future__ import annotations

import numpy as np
import pytest
from conftest import write_config

from context_foundation.config import ConfigError, load_config
from context_foundation.indexer import build_index
from context_foundation.search import Searcher, fuse_scores


def make_docs(ws, files: dict[str, str], extra: str = ""):
    docs = ws / "docs"
    for name, text in files.items():
        (docs / name).parent.mkdir(parents=True, exist_ok=True)
        (docs / name).write_text(text, encoding="utf-8")
    cf = ws / ".cf"
    cf.mkdir(exist_ok=True)
    path = cf / "config.toml"
    path.write_text(f"[[source]]\nid = 'docs'\nroot = '{docs}'\n\n{extra}", encoding="utf-8")
    build_index(load_config(path), progress=False, log=lambda s: None)
    return path


def test_fuse_scores_weighs_both_sides():
    scores = np.array([0.9, 0.8, 0.5, 0.4], dtype=np.float32)
    sem = [(1, 0.9), (2, 0.8), (3, 0.5)]
    kw = [(2, 10.0), (4, 5.0)]
    ranked = fuse_scores(kw, sem, scores, 0.7)
    got = dict(ranked)
    assert got[1] == pytest.approx(0.7)                              # 意味検索の 1 位、keyword には無い
    assert got[2] == pytest.approx(0.7 * 0.75 + 0.3)
    # keyword だけで見つかった passage にも、実際の近さ(候補のいちばん低い点より下なら負)を入れる
    assert got[4] == pytest.approx(0.7 * (0.4 - 0.5) / 0.4 + 0.3 * 0.5)
    assert [c for c, _ in ranked] == [2, 1, 3, 4]


def test_fuse_scores_handles_empty_and_unembedded():
    kw = [(1, 4.0), (2, 2.0)]
    assert fuse_scores(kw, [], np.zeros(0, dtype=np.float32), 0.7) == kw
    scores = np.array([-np.inf, 0.6], dtype=np.float32)              # 1 は埋め込みの無い passage
    got = dict(fuse_scores(kw, [(2, 0.6)], scores, 0.7))
    assert got[1] == pytest.approx(0.3) and all(np.isfinite(v) for v in got.values())
    assert [c for c, _ in fuse_scores([], [(2, 0.6)], scores, 0.7)] == [2]


LONG = "".join(f"## 有給休暇の申請 その{i}\n\n有給休暇の申請は、上長の承認を受けてから出す。{'手続きの説明。' * 50}\n\n" for i in range(5))
OTHER = "# 休暇の種類\n\n有給休暇と特別休暇がある。申請の期限は、それぞれ違う。\n"


def test_long_page_does_not_fill_the_top(tmp_path):
    path = make_docs(tmp_path, {"long.md": LONG, "other.md": OTHER})
    s = Searcher.from_config(load_config(path))
    pages = [p["path"] for p in s.search("有給休暇の申請", top_k=6).passages]
    assert len(pages) == 6 and pages.count("long.md") == 5           # 超えた分は後ろに回すだけで、捨てない
    assert "other.md" in pages[:3]
    path = make_docs(tmp_path, {}, extra="[search]\nper_file = 1\n")
    pages = [p["path"] for p in Searcher.from_config(load_config(path)).search("有給休暇の申請", top_k=6).passages]
    assert set(pages[:2]) == {"long.md", "other.md"}


def test_code_index_keeps_rank_fusion_and_document_source_uses_scores(indexed_workspace):
    s = Searcher.from_config(load_config(indexed_workspace / ".cf" / "config.toml"))
    q = "a worker takes a job from the queue of another worker"
    assert s._document_query(q, None) == (False, True, False)             # コードが主: 前のまま
    assert s._document_query(q, ["docs"])[0] is True                 # 文書の source だけを探すとき
    assert s.search(q, source_ids=["docs"]).timings["keyword_weight"] == pytest.approx(0.3)
    assert s.search(q).timings["keyword_weight"] > 0.5
    assert s.search(q, mode="keyword", source_ids=["docs"]).mode == "keyword"


@pytest.mark.parametrize(("fusion", "sources", "weight"), [("rank", ["docs"], 1.0), ("score", None, 0.3)])
def test_fusion_can_be_fixed(tmp_path, corpus_copy, fusion, sources, weight):
    path = write_config(tmp_path / "ws", corpus_copy, extra=f"[search]\nfusion = '{fusion}'\n")
    build_index(load_config(path), progress=False, log=lambda s: None)
    r = Searcher.from_config(load_config(path)).search("worker queue job", source_ids=sources)
    assert r.timings["keyword_weight"] == pytest.approx(weight)


def test_builtin_glossary_is_for_documents_in_another_language(tmp_path):
    """日本語の文書に日本語で聞くときは、既定の対応表の英語の語を足さない。作業フォルダの対応表は当てる。"""
    ja = make_docs(tmp_path / "ja", {"lock.md": "# 排他制御の設計方針\n\n共有の資源は、排他制御で守る。\n"})
    assert Searcher.from_config(load_config(ja)).search("排他制御の設計方針").added_terms == []
    (ja.parent / "glossary.tsv").write_text("排他制御\t相互排除\n", encoding="utf-8")
    assert Searcher.from_config(load_config(ja)).search("排他制御の設計方針").added_terms == ["相互排除"]
    en = make_docs(tmp_path / "en", {"lock.md": "# Lock design\n\nShared resources are guarded by a mutex.\n"})
    assert Searcher.from_config(load_config(en)).search("排他制御の設計方針").added_terms


@pytest.mark.parametrize("line", ["fusion = 'best'", "semantic_weight = 1.5", "per_file = -1"])
def test_bad_values_are_rejected(tmp_path, line):
    with pytest.raises(ConfigError, match=line.split()[0]):
        load_config(write_config(tmp_path, extra=f"[search]\n{line}\n"))
