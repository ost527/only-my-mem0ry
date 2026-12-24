"""Unit tests for the token estimate and key-evidence extraction."""
from mem0_budget import estimate_tokens, truncate_to_tokens, extract_evidence, split_sentences
from mem0_text import doc_tokens


class TestEstimate:
    def test_empty(self):
        assert estimate_tokens("") == 0 and estimate_tokens(None) == 0

    def test_hangul_counts_per_syllable(self):
        assert estimate_tokens("한국어") == 3

    def test_english_words_are_cheaper_than_letters(self):
        assert estimate_tokens("embedding benchmark") < len("embedding benchmark") / 2

    def test_monotone_in_length(self):
        assert estimate_tokens("abc def") <= estimate_tokens("abc def ghi")


class TestTruncate:
    def test_short_text_untouched(self):
        assert truncate_to_tokens("short", 10) == "short"

    def test_cut_fits_budget_and_marks_ellipsis(self):
        text = "word " * 200
        out = truncate_to_tokens(text, 20)
        assert out.endswith("…") and estimate_tokens(out) <= 20

    def test_zero_budget(self):
        assert truncate_to_tokens("anything", 0) == ""


class TestEvidence:
    LONG = ("The project uses PostgreSQL 15. Backups run nightly at 03:30. "
            "The cache is Redis with a 30 minute TTL. Deploys happen on Tuesdays. "
            "Logs go to /var/log/app.log and rotate weekly.")

    def test_fits_returns_full_text(self):
        out, cut = extract_evidence("one short fact", {"fact"}, 50, doc_tokens)
        assert out == "one short fact" and cut is False

    def test_prefers_sentences_with_query_terms(self):
        out, cut = extract_evidence(self.LONG, set(doc_tokens("redis cache ttl")), 18,
                                    doc_tokens)
        assert cut and "Redis" in out and estimate_tokens(out) <= 20

    def test_keeps_original_order_and_marks_gaps(self):
        out, _ = extract_evidence(self.LONG, set(doc_tokens("postgresql logs")), 40, doc_tokens)
        assert out.index("PostgreSQL") < out.index("Logs")
        assert "…" in out

    def test_korean_sentences_split(self):
        assert len(split_sentences("첫 문장이다. 둘째 문장이다. 셋째.")) == 3
