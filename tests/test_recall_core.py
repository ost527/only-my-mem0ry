"""Unit tests for the v2 ranking core: concept BM25, coverage, gate, dedup."""
import mem0_recall as R
from mem0_text import analyze_query, doc_tokens


def _index(*texts):
    return R.LexicalIndex([doc_tokens(t) for t in texts])


class TestLexicalIndex:
    def test_korean_query_matches_english_memory_through_glossary(self):
        idx = _index("local embedder benchmark: e5 wins", "office cat naps")
        lex, cov, hits = idx.score(analyze_query("임베딩 비교")["concepts"])
        assert 0 in lex and 1 not in lex
        assert cov[0] == 1.0

    def test_concept_absent_from_store_keeps_coverage_low(self):
        idx = _index("harbor deploy window is tue-thu", "harbor uses postgres")
        lex, cov, _ = idx.score(analyze_query("harbor CDN provider")["concepts"])
        # 'harbor' matches, but 'cdn' and 'provider' occur nowhere -> low coverage
        assert max(cov.values()) < 0.5

    def test_allowed_restricts_scan(self):
        idx = _index("alpha token", "alpha other")
        lex, _, _ = idx.score(analyze_query("alpha")["concepts"], allowed={1})
        assert set(lex) == {1}

    def test_cov_weight_zero_excludes_concept_from_coverage(self):
        idx = _index("nova notes sync every 5 minutes", "unrelated")
        cs = analyze_query("nova sync")["concepts"]
        for c in cs:
            if c.surface == "nova":
                c.cov_weight = 0.0
        _, cov, _ = idx.score(cs)
        assert cov[0] == 1.0          # only 'sync' counts, and it matched

    def test_bigram_match_is_weaker_than_word_match(self):
        idx = _index("비밀번호 관리자", "포트 번호는 9443")
        lex, _, _ = idx.score(analyze_query("번호")["concepts"])
        assert lex[1] > lex[0]


class TestStatsAndGate:
    def test_robust_stats(self):
        med, sig = R.robust_stats([0.8, 0.81, 0.82, 0.83, 0.95])
        assert abs(med - 0.82) < 1e-9 and sig > 0
        assert R.robust_stats([]) == (0.0, 1.0)
        assert R.robust_stats([0.5, 0.5, 0.5])[1] == 0.01     # floored

    def test_fuse_orders_and_reports_parts(self):
        dense = [0.80, 0.80, 0.95, 0.81, 0.79]
        out = R.fuse([0, 2], dense, {0: 1.0}, {0: 0.2}, {2: 0.1}, R.robust_stats(dense))
        assert [d["idx"] for d in out] == [2, 0]
        assert out[0]["prior"] == 0.1 and out[0]["gate"] <= out[0]["base"]

    def test_dense_only_needs_a_strong_outlier(self):
        weak = {"z": 3.0, "cov": 0.0, "gate": 0.75, "base": 0.75}
        strong = {"z": R.Z_DENSE_ONLY + 0.1, "cov": 0.0, "gate": 0.9, "base": 0.9}
        assert not R.is_relevant(weak)
        assert R.is_relevant(strong)

    def test_lexical_coverage_alone_can_pass(self):
        assert R.is_relevant({"z": -1.0, "cov": R.COV_GATE, "gate": 0.44, "base": 0.6})

    def test_lenient_is_more_permissive(self):
        c = {"z": 2.1, "cov": 0.2, "gate": 0.5, "base": 0.7}
        assert R.is_relevant(c, lenient=True) and not R.is_relevant(c)

    def test_layer_prior(self):
        assert R.layer_prior("episodic", False) < 0 < R.layer_prior("episodic", True)
        assert R.layer_prior("semantic", False) == 0.0


class TestDedup:
    def test_drops_near_identical_wording(self):
        ranked = [{"idx": 0}, {"idx": 1}, {"idx": 2}]
        sets = {0: {"a", "b", "c"}, 1: {"a", "b", "c"}, 2: {"x"}}
        kept, dups = R.dedup(ranked, sets)
        assert [d["idx"] for d in kept] == [0, 2] and dups == {0: [1]}

    def test_cosine_does_not_hide_conflicts_or_prevent_real_dedup(self):
        texts = ["Session expires after 30 minutes", "Session expires after 60 minutes",
                 "Session expires after 60 minutes."]
        ranked = [{"idx": i, "text": t} for i, t in enumerate(texts)]
        sets = {i: set(doc_tokens(t)) for i, t in enumerate(texts)}
        kept, dups = R.dedup(ranked, sets, cos_fn=lambda a, b: 0.99)
        assert [d["idx"] for d in kept] == [0, 1] and dups == {1: [2]}

    def test_similar_wording_does_not_hide_negation(self):
        text = "The gateway is allowed to forward customer requests to the billing service"
        ranked = [{"idx": 0, "text": text}, {"idx": 1, "text": text.replace("is ", "is not ")}]
        sets = {d["idx"]: set(doc_tokens(d["text"])) for d in ranked}
        assert R.jaccard(sets[0], sets[1]) >= 0.9
        assert R.dedup(ranked, sets) == (ranked, {})

    def test_standalone_korean_negation_keeps_both_answers(self):
        text = "회사 보안 정책에 따라 웹 포털 계정의 외부 네트워크 접근을 기본으로 허용합니다"
        negative = text.replace("허용", "안 허용")
        ranked = [{"idx": i, "text": t} for i, t in enumerate((text, negative, negative + "."))]
        sets = {d["idx"]: set(doc_tokens(d["text"])) for d in ranked}
        assert R.dedup(ranked, sets) == (ranked[:2], {1: [2]})

    def test_cosine_hook(self):
        ranked = [{"idx": 0}, {"idx": 1}]
        kept, _ = R.dedup(ranked, {0: {"a"}, 1: {"b"}}, cos_fn=lambda a, b: 0.99)
        assert [d["idx"] for d in kept] == [0]
