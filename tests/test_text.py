"""Unit tests for the bilingual text analysis (no embedder needed)."""
from mem0_text import (
    analyze_query, concept_keys, doc_tokens, glossary_index, load_user_glossary,
    norm_key, stem_en, strip_josa, BIGRAM, W_PREDICATE, W_GENERIC,
)


def _alts(q, surface, scope=()):
    for c in analyze_query(q, scope)["concepts"]:
        if c.surface == surface:
            return c.alts
    raise AssertionError(f"no concept {surface!r} in {q!r}")


class TestNormalize:
    def test_strip_josa_keeps_two_syllables(self):
        assert strip_josa("임베딩은") == "임베딩"
        assert strip_josa("모델을") == "모델"
        assert strip_josa("회의") == "회의"          # 의 is part of the word here
        assert strip_josa("백업한다") == "백업"

    def test_strict_mode_does_not_cut_two_syllable_words(self):
        assert strip_josa("평가", strict=True) == "평가"
        assert strip_josa("큐는") == "큐"

    def test_stem_en_conflates_inflections_conservatively(self):
        assert stem_en("embeddings") == stem_en("embedding") == "embed"
        assert stem_en("deployed") == stem_en("deploys") == "deploy"
        assert stem_en("embed") == "embed"            # -ed must not eat a short stem
        assert stem_en("status") == "status"
        assert stem_en("caching") == stem_en("cache")

    def test_norm_key_is_separator_and_case_insensitive(self):
        assert norm_key("Only-My_Mem0ry") == norm_key("only my mem0ry") == "onlymymem0ry"

    def test_norm_key_treats_macos_decomposed_hangul_as_the_same(self):
        import unicodedata
        assert norm_key(unicodedata.normalize("NFD", "회의록")) == norm_key("회의록") == "회의록"


class TestDocTokens:
    def test_identifier_kept_whole_and_split(self):
        toks = doc_tokens("Set PROXY_ROTATE_EVERY=50 in .env")
        assert "proxy_rotate_every" in toks and "proxy" in toks and "50" in toks

    def test_hangul_stem_surface_and_bigrams(self):
        toks = doc_tokens("화면공유 런처는")
        assert "화면공유" in toks and "런처" in toks and "런처는" in toks
        assert BIGRAM + "화면" in toks and BIGRAM + "공유" in toks

    def test_lone_particle_after_ascii_is_dropped(self):
        assert "을" not in doc_tokens("RAM을 돌려준다")

    def test_alnum_tokens_stay_whole(self):
        toks = doc_tokens("mem0 e5 32min")
        assert {"mem0", "e5", "32min"} <= set(toks)

    def test_value_shapes_emit_marker_tokens(self):
        toks = doc_tokens("backend on 127.0.0.1:8765 at 03:30 in ~/.app/data")
        assert {"ip", "port", "time", "path"} <= set(toks)

    def test_phrasal_verbs_join(self):
        assert "backup" in doc_tokens("the job backs up the volume")


class TestAnalyzeQuery:
    def test_korean_concepts_expand_to_english(self):
        alts = _alts("임베딩 모델은 어떤 걸 비교했지?", "비교")
        assert "benchmark" in alts and "comparison" in alts
        assert "embed" in _alts("임베딩 모델", "임베딩")

    def test_english_concepts_expand_to_korean(self):
        assert "배포" in _alts("deploy window", "deploy")

    def test_scope_terms_are_not_content(self):
        a = analyze_query("nova-recall에서 임베딩 비교", {norm_key("nova-recall")})
        assert a["scope_hits"] == ["nova-recall"]
        assert all("nova" not in c.surface for c in a["concepts"])
        assert "nova-recall" not in a["content_text"]

    def test_translated_variant_uses_glossary_heads(self):
        a = analyze_query("임베딩 모델 비교")
        assert a["translated"].split() == ["embedding", "model", "compare"]

    def test_event_cues(self):
        assert analyze_query("벤치마크 마지막으로 언제 돌렸어?")["event"]
        assert analyze_query("when did the deploy fail")["event"]
        assert analyze_query("2026-09-03 장애")["event"]
        assert not analyze_query("기본 임베더를 뭘로 정했지?")["event"]

    def test_predicates_and_generic_nouns_weigh_less(self):
        cs = {c.surface: c for c in analyze_query("락은 어떻게 막아? 포트 번호")["concepts"]}
        assert cs["막아"].weight == W_PREDICATE
        assert cs["번호"].weight == W_GENERIC
        assert cs["락"].weight == 1.0

    def test_stopwords_only_query_has_no_concepts(self):
        assert analyze_query("뭐였지 어떻게?")["concepts"] == []

    def test_concept_keys_match_across_languages(self):
        assert concept_keys("임베딩 모델 비교") == concept_keys("embedding model comparison")


class TestUserGlossary:
    def test_extra_groups_extend_expansion(self, tmp_path):
        p = tmp_path / "g.json"
        p.write_text('{"groups": [["frobnicator", "프로브"]]}', encoding="utf-8")
        gidx = glossary_index(load_user_glossary(str(p)))
        alts = [c for c in analyze_query("프로브 설정", (), gidx)["concepts"] if c.surface == "프로브"]
        assert alts and "frobnicator" in alts[0].alts

    def test_broken_file_is_ignored(self, tmp_path):
        p = tmp_path / "g.json"
        p.write_text("{nope", encoding="utf-8")
        assert load_user_glossary(str(p)) == []
        assert load_user_glossary("") == []


class TestWhose:
    """The owner of the notes says whose, not what: any note may name the user."""

    def test_the_owner_word_counts_only_next_to_another_one(self):
        for q, owner in (("user bicycle", "user"), ("the user's bike", "user"),
                         ("사용자의 자전거", "사용자"), ("유저 생일이 언제야?", "유저")):
            a = analyze_query(q)
            assert [c.surface for c in a["concepts"] if c.whose] == [owner], q
            assert a["cut"] and "user" not in a["content_text"] and "사용자" not in a["content_text"]

    def test_a_question_about_the_user_keeps_it_as_content(self):
        for q in ("사용자 정보", "user info", "what do we know about the user?", "사용자"):
            a = analyze_query(q)
            assert a["concepts"] and not any(c.whose for c in a["concepts"]) and not a["cut"], q
        for q in ("users table name", "user-service port"):       # a product's users, a name
            assert not any(c.whose for c in analyze_query(q)["concepts"]), q

    def test_contractions_leave_no_word_behind(self):
        surfaces = {c.surface for q in ("what's my dog's name?", "why don't we use gzip?",
                                        "what’s the default branch?") for c in
                    analyze_query(q)["concepts"]}
        assert surfaces == {"dog", "name", "gzip", "default", "branch"}
