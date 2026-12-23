"""Unit tests for the v2 ranking core: concept BM25, coverage, gate, dedup."""
import random

import pytest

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

    def test_sharing_only_the_owner_word_is_no_coverage(self):
        docs = ("사용자는 새우 알레르기가 있다", "사용자의 자전거는 파란색이다", "자전거 보관소는 지하에 있다")
        _, cov, _ = _index(*docs).score(analyze_query("사용자 자전거")["concepts"])
        assert cov[0] == 0.0 and cov[1] == 1.0 and 0 < cov[2] < 1
        _, cov, _ = _index(*docs).score(analyze_query("사용자 혈액형")["concepts"])
        assert not any(cov.values())

    def test_the_coverage_alone_is_the_one_that_comes_with_the_scores(self):
        docs = ("사용자의 자전거는 파란색이다", "자전거 보관소는 지하에 있다", "local embedder benchmark: e5 wins",
                "임베딩 모델과 자전거 번호를 비교한다", "office cat naps")
        idx = _index(*docs)
        for question in ("사용자 자전거", "임베딩 비교", "자전거 번호 색상", "cat of the user", "혈액형"):
            concepts = analyze_query(question)["concepts"]
            for allowed in (None, {1, 3}):
                _, cov, hits = idx.score(concepts, allowed)
                lex, alone, names = idx.score(concepts, allowed, lexical=False)
                assert not lex and alone == cov and [names(i) for i in range(5)] == [
                    hits(i) for i in range(5)]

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

    @pytest.mark.parametrize("tuned", [{}, {"COV_GATE": 0.25}, {"Z_DENSE_ONLY": 1.5}, {"F_GATE": 0.3}])
    def test_relevant_only_leaves_out_what_clears_no_gate_and_nothing_else(self, monkeypatch, tuned):
        for name, value in tuned.items():
            monkeypatch.setattr(R, name, value)
        rnd = random.Random(3)
        dense = [rnd.gauss(0.8, 0.02) for _ in range(500)]
        cov = {i: rnd.choice((0.1, 0.27, 0.3, 0.34, 0.5, 0.56)) for i in range(0, 500, 2)}
        asked = (range(500), dense, {}, cov, {}, R.robust_stats(dense))
        clear = [d for d in R.fuse(*asked) if R.is_relevant(d) or R.is_relevant(d, lenient=True)]
        assert R.fuse(*asked, relevant_only=True) == clear and 0 < len(clear) < 500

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

    def test_only_copies_are_folded(self):
        # shared words and the cosine only say "similar": folding must not hide what the other
        # one says, least of all a newer fact behind the outdated one
        def fold(*texts):
            ranked = [{"idx": i, "text": t} for i, t in enumerate(texts)]
            sets = {i: set(doc_tokens(t)) for i, t in enumerate(texts)}
            return R.dedup(ranked, sets, cos_fn=lambda a, b: 0.99)
        for pair in (("백업은 매주 월요일 밤에 실행된다", "백업은 매주 화요일 밤에 실행된다"),
                     ("원격 로그 수집은 켜져 있다", "원격 로그 수집은 꺼져 있다"),
                     ("세션은 30분 뒤에 만료된다", "세션은 얼마 뒤에 만료된다"),
                     ("알림은 메일과 문자로 보낸다", "알림은 메일로 보낸다"),
                     ("실제 결제 키 사용", "실제 결제 키 사용 안 함"),
                     ("외부 저장소에 접속한다", "외부 저장소에 못 접속한다"),
                     ("Redis replaced Memcached", "Memcached replaced Redis"),
                     ("The job can write to the bucket", "The job can't write to the bucket"),
                     ("The alert fires at <100ms", "The alert fires at >100ms"),
                     ("The firmware is built with C++", "The firmware is built with C"),
                     ("The export folder is my data", "The export folder is mydata"),
                     ("한도는 10(5)명이다", "한도는 105명이다"),
                     # letter case, spacing and marks can belong to a name
                     ("파일은 /srv/App/Uploads 폴더에 둔다", "파일은 /srv/app/uploads 폴더에 둔다"),
                     ("The switch is enableCache", "The switch is ENABLECACHE"),
                     ("모임 장소는 서울대 공원이다", "모임 장소는 서울 대공원이다"),
                     ("초기화할 때는 setup 을 쓴다", "초기화할 때는 setup() 을 쓴다"),
                     ("설정은 a:\n  b: 1\n  c: 2", "설정은 a:\n  b: 1\nc: 2"),
                     ("The build context is ..", "The build context is .")):
            for texts in (pair, pair[::-1]):
                kept, dups = fold(*texts)
                assert [d["idx"] for d in kept] == [0, 1] and dups == {}, texts
        kept, dups = fold("로그 수집은 30분마다 돈다", "로그 수집은 30분마다 돈다.", "로그 수집은 30분마다 돈다\n")
        assert [d["idx"] for d in kept] == [0] and dups == {0: [1, 2]}

    def test_the_same_text_about_something_else_is_kept(self):
        ranked = [{"idx": i, "text": "The API listens on port 3000"} for i in range(3)]
        sets = {i: set(doc_tokens(ranked[i]["text"])) for i in range(3)}
        kept, dups = R.dedup(ranked, sets, about={0: "alpha", 1: "beta", 2: "alpha"}.get)
        assert [d["idx"] for d in kept] == [0, 1] and dups == {0: [2]}


def test_in_turns_starts_with_the_half_that_has_the_best_one():
    ranked = [{"t": t, "score": s} for t, s in (("k1", 9), ("k2", 8), ("k3", 7), ("e1", 3), ("e2", 2))]

    def order(ds, ko=lambda d: d["t"][0] == "k"):
        return [d["t"] for d in R.in_turns(ds, ko)]
    assert order(ranked) == order(ranked, lambda d: d["t"][0] == "e") == ["k1", "e1", "k2", "e2", "k3"]
    assert order(ranked[:3]) == ["k1", "k2", "k3"] and order([]) == []
