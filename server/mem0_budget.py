"""Token budgeting for recall output: estimate, extract key evidence, pack.

Pure stdlib (no tokenizer download, no model), so it is cheap to import and
unit-test. The token count here is an ESTIMATE, never a measurement: the server
does not know which tokenizer the calling client uses. Every caller that reports
a number labels it with ESTIMATOR so the client can tell the two apart; the
benchmark measures real counts separately with a local tokenizer.

Heuristic (deliberately simple and conservative-ish for mixed Korean/English):
  - Hangul syllable / CJK char      -> 1 token each
  - ASCII letter run                -> 1 token per started 6 letters
  - digit run                       -> 1 token per started 3 digits
  - other non-space ASCII symbol    -> 1 token each
  - emoji / other non-ASCII         -> 1 token each (2 for astral-plane symbols)
"""
import re

# Calibrated on bench outputs against tiktoken o200k/cl100k: text estimate/actual
# median 0.97-1.07 (range 0.71-1.44), JSON ~1.2x. Callers pack to 90% of a budget.
ESTIMATOR = "heuristic-v1 (estimate, not a tokenizer count)"

_TOKEN_RE = re.compile(
    r"[가-힣ᄀ-ᇿ㄰-㆏]"     # Hangul syllables + jamo
    r"|[一-鿿぀-ヿ]"         # CJK ideographs + kana
    r"|[A-Za-z]+"
    r"|[0-9]+"
    r"|[!-/:-@\[-`{-~]"      # ASCII punctuation / symbols
    r"|[^\x00-\x7f]"         # anything else non-ASCII (emoji, arrows, ...)
)


def estimate_tokens(text: str) -> int:
    """Estimated token count of `text` (see module doc). Deterministic, O(len)."""
    if not text:
        return 0
    total = 0
    for m in _TOKEN_RE.finditer(text):
        s = m.group(0)
        c = s[0]
        if c.isascii():
            if c.isalpha():
                total += 1 + (len(s) - 1) // 6
            elif c.isdigit():
                total += 1 + (len(s) - 1) // 3
            else:
                total += 1
        elif ord(c) > 0xFFFF:
            total += 2
        else:
            total += 1
    return total


# ---- key-evidence extraction --------------------------------------------------

_SENT_SPLIT = re.compile(r"(?<=[.!?。])\s+|(?<=다\.)\s*|(?<=[;:])\s+(?=[A-Z가-힣])|\n+")


def split_sentences(text: str) -> list:
    """Split a memory into sentence-ish units (Korean '…다.' endings, English
    terminators, line breaks). Empty pieces are dropped; order is preserved."""
    parts = [p.strip() for p in _SENT_SPLIT.split(text or "")]
    return [p for p in parts if p]


def truncate_to_tokens(text: str, max_tokens: int, ellipsis: str = "…") -> str:
    """Longest prefix of `text` whose estimate fits `max_tokens` (cut on a word
    boundary when possible), with an ellipsis when something was cut."""
    if max_tokens <= 0:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    lo, hi = 0, len(text)
    while lo < hi:                      # binary search on the char length
        mid = (lo + hi + 1) // 2
        if estimate_tokens(text[:mid]) + 1 <= max_tokens:
            lo = mid
        else:
            hi = mid - 1
    cut = text[:lo]
    sp = cut.rfind(" ")
    if sp > len(cut) * 0.6:
        cut = cut[:sp]
    return cut.rstrip() + ellipsis if cut else ""


def extract_evidence(text: str, query_terms: set, max_tokens: int, tokenize) -> tuple:
    """Pick the sentences of `text` most relevant to `query_terms` that fit in
    `max_tokens`, keeping their original order. Returns (snippet, truncated).

    Sentence score = number of distinct query terms it contains (ties: earlier
    sentence first, since memories usually lead with the point). The first
    sentence is always a candidate so a snippet never loses the subject. If even
    one sentence does not fit, it is cut to the budget. `tokenize` is the caller's
    term normalizer so scoring matches retrieval."""
    if estimate_tokens(text) <= max_tokens:
        return text, False
    sents = split_sentences(text)
    if not sents:
        return truncate_to_tokens(text, max_tokens), True
    scored = []
    for i, s in enumerate(sents):
        terms = set(tokenize(s))
        scored.append((len(terms & query_terms), -i, i, s))
    scored.sort(reverse=True)
    chosen, used = set(), 0
    sep_cost = 1
    for _score, _neg, i, s in scored:
        cost = estimate_tokens(s) + sep_cost
        if used + cost <= max_tokens:
            chosen.add(i)
            used += cost
    if not chosen:
        best = scored[0][3]
        return truncate_to_tokens(best, max_tokens), True
    out, prev = [], None
    for i in sorted(chosen):
        if prev is not None and i != prev + 1:
            out.append("…")
        out.append(sents[i])
        prev = i
    if max(chosen) != len(sents) - 1:
        out.append("…")
    return " ".join(out), True
