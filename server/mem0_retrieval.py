"""Pure, local, deterministic retrieval primitives: tokenizer + BM25 + fusion.

Extracted from the server so they can be unit-tested in isolation -- this module
imports ONLY the stdlib (no mem0, no Chroma, no embedder), so importing it is
free and side-effect-free. The dense (vector) path stays in the server because it
needs the live embedding model + vector store; everything here operates on plain
[{"id", "memory", "score"?}] dicts.

Why hybrid retrieval: developer memories are full of exact identifiers -- file
paths, env-var names, IPs, function names (e.g. ~/.ssh/oracle/oracle-demo.key,
COUPANG_SEARCH_RESULT_PRICE_ENABLED, 203.0.113.21, crawlSearchResultCard). Pure
dense (semantic) retrieval often misses exact tokens; a lexical BM25 signal nails
them. We then fuse the two rankings.
"""
import re
import math
import functools
from collections import namedtuple

# Okapi BM25 defaults (server can override per call).
BM25_K1 = 1.5
BM25_B = 0.75
BM25_MAX_DOCS = 5000
# Reciprocal Rank Fusion constant.
RRF_K = 60


def tokenize(text: str):
    """ASCII identifier parts split on _-./ etc.: COUPANG_SEARCH_RESULT ->
    [coupang, search, result]; 203.0.113.21 -> [203, 0, 113, 21]. Non-ASCII
    runs (e.g. Korean 쿠팡, 화면공유) are kept as their own tokens so lexical
    search helps a bilingual store too. camelCase stays one token, matching a
    same-cased query token."""
    return re.findall(r"[a-z0-9]+|[^\x00-\x7f]+", (text or "").lower())


def bm25_rank(query: str, corpus: list, limit: int,
              k1: float = BM25_K1, b: float = BM25_B, max_docs: int = BM25_MAX_DOCS):
    """Rank corpus docs ([{id, memory}]) against the query with Okapi BM25.
    Returns ranked [{id, memory, score}], score > 0 only (docs sharing >=1 query
    term). Pure-Python, deterministic."""
    q_terms = tokenize(query)
    if not q_terms or not corpus:
        return []
    docs = corpus[:max_docs]
    tokenized = [tokenize(d.get("memory", "")) for d in docs]
    n_docs = len(docs)
    avgdl = (sum(len(t) for t in tokenized) / n_docs) if n_docs else 0.0
    df = {term: sum(1 for toks in tokenized if term in toks) for term in set(q_terms)}
    scored = []
    for d, toks in zip(docs, tokenized):
        if not toks:
            continue
        dl = len(toks)
        score = 0.0
        for term in q_terms:
            n_qi = df.get(term, 0)
            if n_qi == 0:
                continue
            f = toks.count(term)
            if f == 0:
                continue
            idf = math.log(1 + (n_docs - n_qi + 0.5) / (n_qi + 0.5))
            denom = f + k1 * (1 - b + b * dl / avgdl) if avgdl else f + k1
            score += idf * (f * (k1 + 1)) / denom
        if score > 0:
            scored.append({"id": d.get("id"), "memory": d.get("memory", ""), "score": score})
    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:limit]


def rrf_merge(ranked_lists: list, limit: int, k: int = RRF_K):
    """Reciprocal Rank Fusion: combine ranked [{id, memory}] lists into one.
    fused(id) = sum over lists of 1/(k + rank), rank starting at 1. Robust to the
    different score scales of dense vs BM25; rewards items ranked high in either."""
    fused = {}
    text_by_id = {}
    for lst in ranked_lists:
        for rank, item in enumerate(lst, start=1):
            mid = item.get("id")
            if mid is None:
                continue
            fused[mid] = fused.get(mid, 0.0) + 1.0 / (k + rank)
            text_by_id.setdefault(mid, item.get("memory", ""))
    out = [{"id": mid, "memory": text_by_id.get(mid, ""), "score": s} for mid, s in fused.items()]
    out.sort(key=lambda x: x["score"], reverse=True)
    return out[:limit]


def fuse_rescue(dense: list, lexical: list, limit: int):
    """Dense-anchored fusion (default): keep dense's ranking as the backbone -- it
    never demotes a doc dense found -- then append lexical-only hits (exact matches
    the vector model missed entirely) in lexical order. Provably non-regressing vs
    dense: it can only ADD recall (rescue overlooked identifiers), never reorder
    dense's results. The visible payoff grows with store size, where dense starts
    dropping exact tokens out of top-k."""
    out, seen = [], set()
    for it in list(dense) + list(lexical):
        mid = it.get("id")
        if mid is None or mid in seen:
            continue
        seen.add(mid)
        out.append(it)
    return out[:limit]


def cluster_by_pairs(pairs):
    """Group ids into connected components from (id_a, id_b) similarity pairs, via
    union-find. Returns clusters (each a sorted list of >=2 ids), ordered by
    descending size then first id. Pure + deterministic; used to surface
    near-duplicate memory clusters for curation."""
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:  # path compression
            parent[x], x = root, parent[x]
        return root

    for a, b in pairs:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    groups = {}
    for node in list(parent):
        groups.setdefault(find(node), []).append(node)
    clusters = [sorted(g) for g in groups.values() if len(g) >= 2]
    clusters.sort(key=lambda g: (-len(g), g[0]))
    return clusters


def rerank_with_bias(results: list, bias_by_id: dict, weight: float):
    """Optional, OFF-by-default tie-break re-rank. `results` is the current ranked
    list ([{id, ...}]); `bias_by_id` maps id -> a score in [0, 1] (e.g. recency or
    confidence). Each item gets `(n - position) + weight*bias`, then a STABLE sort
    by that score re-orders. Because adjacent rank scores differ by exactly 1, a
    weight < 1 can only break (near-)ties -- it never reorders a clear ranking, so
    it is provably non-regressing; weight >= 1 can reorder (measure first). weight
    == 0 (the default everywhere) is a no-op. Pure + deterministic."""
    if not weight or not results:
        return results
    n = len(results)
    decorated = []
    for pos, r in enumerate(results):
        bias = bias_by_id.get(r.get("id"), 0.0) or 0.0
        decorated.append(((n - pos) + weight * bias, pos, r))
    decorated.sort(key=lambda t: (-t[0], t[1]))
    return [r for _, _, r in decorated]


# ---- conflict-candidate heuristic (pure, deterministic, NO LLM) --------------
# A real semantic contradiction can't be decided without an LLM. Instead we flag
# *candidates*: two memories that are MOSTLY about the same thing (high overlap of
# non-discriminator tokens) yet DISAGREE on a discriminator -- a number, a weekday,
# a boolean/antonym, or a negation. The CLIENT (the brain) confirms or dismisses,
# exactly like the duplicate clusters. The cosine "same topic" band is computed by
# the server (it has the vectors); this function applies the lexical disagreement
# test to a candidate pair's texts.
_NEGATIONS = frozenset({
    "not", "no", "never", "none", "without", "cannot", "cant", "dont",
    "doesnt", "isnt", "arent", "wont", "wasnt", "disabled", "didnt", "shouldnt",
    "couldnt", "mustnt", "hasnt", "havent", "werent",
})
_ANTONYMS = (
    frozenset({"enabled", "disabled"}), frozenset({"enable", "disable"}),
    frozenset({"true", "false"}), frozenset({"on", "off"}),
    frozenset({"yes", "no"}), frozenset({"allow", "deny"}),
    frozenset({"allowed", "denied"}), frozenset({"up", "down"}),
    frozenset({"active", "inactive"}), frozenset({"present", "absent"}),
    frozenset({"success", "failure"}), frozenset({"pass", "fail"}),
    frozenset({"open", "closed"}), frozenset({"before", "after"}),
    frozenset({"above", "below"}), frozenset({"over", "under"}), frozenset({"minimum", "maximum"}),
    frozenset({"public", "private"}), frozenset({"required", "optional"}),
)
_ANTONYM_MEMBERS = frozenset().union(*_ANTONYMS)
_DAYS = frozenset({
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
})

# The same for Korean, where the word is the head of a run with its endings (꺼져, 비활성화된):
# (one side, the other side), matched at the start of a run.
_KO_OPPOSITES = tuple((re.compile(a), re.compile(b)) for a, b in (
    ("켜|켠|켤|켰|켬", "꺼|끄[는다고기지며]|끈|끌|껐|끔"), ("활성", "비활성"), ("사용(?!자)", "미사용"),
    ("허용|허가", "금지|차단|불허|거부"), ("공개", "비공개"), ("포함", "제외|미포함"), ("성공", "실패"),
    ("가능", "불가"), ("필수", "선택"), ("유료", "무료"), ("열[려린림어]|연다|여[는]", "닫"),
    ("있", "없"), ("승인", "거절|반려|미승인"), ("자동(?!차)", "수동"), ("내부", "외부"), ("이상|초과", "이하|미만"),
    ("최소", "최대"), ("좋아|선호", "싫어|기피"), ("늘[리어린]", "줄[이여인어]"), ("시작", "종료|중단"),
))
_KO_NEGATION = re.compile(r"않|없|아니|못하|못한|금지")
_KO_NOT = frozenset({"안", "못"})             # "안 쓴다": a word of its own
_KO_DAY = re.compile(r"([월화수목금토일])요일")
_KO_DAY_LIST = re.compile(r"(?<![가-힣])[월화수목금토일](?:\s?[·,/~]\s?[월화수목금토일])+(?![가-힣])")
_EN_OF_KO_DAY = dict(zip("월화수목금토일", ("monday", "tuesday", "wednesday", "thursday", "friday",
                                      "saturday", "sunday")))
_HANGUL_RUN = re.compile(r"[가-힣]+")

# A number with its sign and unit. Clock times are read as hour and minute, the half of
# the day apart: "오후 3시", 15:00 and 3pm are one time; without a half, 3시 is either.
_UNITS = {}
for _name, _forms in (
        ("ms", "ms msec millisecond milliseconds 밀리초"), ("s", "s sec secs second seconds 초"),
        ("m", "m min mins minute minutes 분"), ("h", "h hr hrs hour hours 시간"),
        ("d", "d day days 일"), ("w", "w wk week weeks 주 주일"), ("mo", "month months 개월 달 월"),
        ("y", "y yr year years 년"), ("%", "% percent 퍼센트 프로"), ("kb", "kb kib"), ("mb", "mb mib"),
        ("gb", "gb gib 기가"), ("tb", "tb tib 테라"), ("x", "x times 회 번 배"), ("px", "px pixel pixels 픽셀"),
        ("line", "line lines 줄"), ("char", "char chars character characters 자 글자"),
        ("people", "people persons 명 사람"), ("item", "item items 개 건"), ("deg", "도 degrees °c"),
        ("won", "원 krw"), ("k", "k"), ("usd", "usd dollars 달러")):
    for _form in _forms.split():
        _UNITS[_form] = _name
_CLOCK = re.compile(
    r"(?:(?P<ko>오전|오후|새벽|아침|저녁|밤|낮)에?\s?)?(?<![\d.])(?P<h>[01]?\d|2[0-4])"
    r"(?:시(?!간)\s?(?:(?P<m>\d{1,2})분|(?P<half>반))?|:(?P<m2>[0-5]\d)(?::[0-5]\d)?(?!\d))"
    r"(?:\s?(?P<en>am|pm)\b)?|(?<![\w.:])(?P<h3>1[0-2]|[1-9])\s?(?P<en3>am|pm)\b")
_NUMBER = re.compile(
    r"(?:(?<![\w.,:/\-−–])[-−–]|영하\s?)?(?<![a-z0-9.])\d+(?:[.,:/\-]\d+)*"
    r"(?:\s?(?:%|°c|[a-z]+|[가-힣]+))?|(?<![a-z0-9])[a-z]+\d[a-z0-9]*(?:\.\d+)*")
_HALF = {"오전": "am", "새벽": "am", "아침": "am", "am": "am",
         "오후": "pm", "저녁": "pm", "밤": "pm", "낮": "pm", "pm": "pm"}
_HALF_RUN = re.compile(r"(오전|오후|새벽|아침|저녁|밤)(에|마다|부터|까지|의|에만|에는)?")


def _unit(word: str) -> tuple:
    """(the canonical unit a word starts with or '', the rest of it): 분마다 -> m, 마다;
    minutes -> m; 초과 is no unit."""
    if word.isascii() or word == "°c":
        return (_UNITS[word], "") if word in _UNITS else ("", word)
    for n in (3, 2, 1):
        if word[:n] in _UNITS and not word.startswith("초과"):
            return _UNITS[word[:n]], word[n:]
    return "", word


# Particles left standing where a number or day was taken out ("3시에"). The first ones add
# nothing to it.
PLAIN_ENDS = frozenset("에 에는 은 는 이 가 을 를 의 과 와 이다 다 입니다 이에요 예요 이야 야 이죠 죠 "
                       "이며 이고 이고요".split())
_LOOSE = PLAIN_ENDS | frozenset("에서 에만 까지 부터 마다 간 씩 로 으로".split())

Statement = namedtuple(
    "Statement", "words content turned numbers names units days halves negations sides order")


@functools.lru_cache(maxsize=20_000)
def statement(text: str) -> Statement:
    """A text split into what it is about and what two statements about one subject can
    recognizably disagree on:
      words      the other words, in order; `turned`: the ones that carry a negation or an
                 opposite (off, 꺼져), `content`: the rest
      numbers    with their sign, `units` {number: units}; clock times as hour:minute with
                 the half of the day in `halves` ("오후 3시", 15:00 and 3pm are one time)
      names      names with a digit in them (s3, e5)
      days       weekdays, both languages, also 월·수
      negations, sides   {opposite pair: {side}}
      order      all of it as it stands in the text: ("word" | "end" | "value", text), an
                 "end" being a particle that stands alone ("Redis에서")"""
    low = re.sub(r"n['’]t\b", "nt", re.sub("[\ue000-\uf8ff]", " ", (text or "").lower()))
    low = re.sub(r"\b([cfj])(?:\+\+|#)", lambda m: m.group(1) + (
        "plusplus" if "+" in m.group(0) else "sharp"), low)
    numbers, names, units, days, halves, negations, sides = (
        set(), set(), {}, set(), set(), set(), {})
    values = []

    def mark(*found):
        """Values leave the words; a private-use character keeps the place of each."""
        values.extend(found)
        first = 0xE000 + len(values) - len(found)
        return f" {' '.join(chr(first + n) for n in range(len(found)))} "

    def clock(m):
        hour = int(m["h"] or m["h3"])
        half = _HALF.get(m["ko"] or m["en"] or m["en3"] or "", "")
        if not half and (hour > 12 or (m["h"] or "").startswith("0")):
            half = "pm" if hour > 12 else "am"
        halves.update({half} - {""})
        time = f"{hour % 12}:{30 if m['half'] else int(m['m'] or m['m2'] or 0):02d}"
        numbers.add(time)
        return mark(*filter(None, (half, time)))

    def number(m):
        tok = m.group(0)
        if tok[0].isascii() and tok[0].isalpha():
            version = re.fullmatch(r"v(\d.*)", tok)
            (numbers if version else names).add(version.group(1) if version else tok)
            return mark(version.group(1) if version else tok)
        value = re.match(r"(?:영하\s?|[-−–])?\d+(?:[.,:/\-]\d+)*", tok).group(0)
        rest = tok[len(value):]
        value = re.sub(r"^(?:영하\s?|[-−–])", "-", value)
        value = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", value)
        numbers.add(value)
        unit, tail = _unit(rest.strip())
        if unit:
            units.setdefault(value, set()).add(unit)
        return f"{mark(value)}{tail} "                       # 5분전에 is 5분 전에

    for m in _KO_DAY.finditer(low):
        days.add(_EN_OF_KO_DAY[m.group(1)])
    for m in _KO_DAY_LIST.finditer(low):
        days.update(_EN_OF_KO_DAY[ch] for ch in m.group(0) if ch in _EN_OF_KO_DAY)
    low = _KO_DAY_LIST.sub(lambda m: mark(*(_EN_OF_KO_DAY[ch] for ch in m.group(0)
                                            if ch in _EN_OF_KO_DAY)), low)
    low = _KO_DAY.sub(lambda m: mark(_EN_OF_KO_DAY[m.group(1)]), low)
    for signs, side in (("[<≤]", 1), ("[>≥]", 0)):
        if re.search(rf"(?<![-=]){signs}\s?=?\s?\d", low):
            sides.setdefault("size", set()).add(side)
    low = _NUMBER.sub(number, _CLOCK.sub(clock, low))
    words, turned, order = [], set(), []
    for tok in tokenize(low):
        half, place = _HALF_RUN.fullmatch(tok), ord(tok[0]) - 0xE000
        if 0 <= place < len(values) and len(tok) == 1:
            order.append(("value", values[place]))
            continue
        if tok.rstrip("s") in _DAYS:
            days.add(tok.rstrip("s"))
            order.append(("value", tok.rstrip("s")))
            continue
        if half:
            halves.add(_HALF[half.group(1)])
            order.append(("value", _HALF[half.group(1)]))
            if half.group(2):
                order.append(("end", half.group(2)))
            continue
        if tok in _LOOSE:
            order.append(("end", tok))
            continue
        words.append(tok)
        order.append(("word", tok))
        for n, group in enumerate(_ANTONYMS):
            if tok in group:
                sides.setdefault(n, set()).add(tok)
                turned.add(tok)
        for n, pair in enumerate(_KO_OPPOSITES):
            for side in (1, 0):
                if pair[side].match(tok):
                    sides.setdefault(f"ko{n}", set()).add(side)
                    turned.add(tok)
                    break
        if tok in _NEGATIONS or tok in _KO_NOT or _KO_NEGATION.search(tok):
            negations.add(tok)
            turned.add(tok)
    return Statement(tuple(words), frozenset(words) - turned, frozenset(turned), frozenset(numbers),
                     frozenset(names), units, frozenset(days), frozenset(halves),
                     frozenset(negations), sides, tuple(order))


def disagreement(text_a: str, text_b: str) -> str:
    """What two texts recognizably disagree on: 'number', 'weekday', 'time of day',
    'opposite', 'negation', or ''. Whether they have one subject is not looked at."""
    a, b = statement(text_a), statement(text_b)
    if a.numbers and b.numbers and (a.numbers != b.numbers or any(
            a.units[n] != b.units[n] for n in a.units if n in b.units)):
        return "number"
    if a.names - b.names and b.names - a.names:
        return "number"
    if a.days and b.days and a.days != b.days:
        return "weekday"
    if a.halves and b.halves and a.halves != b.halves:
        return "time of day"
    if any(a.sides[n] != b.sides[n] for n in a.sides if n in b.sides):
        return "opposite"
    return "negation" if bool(a.negations) != bool(b.negations) else ""


def is_conflict_pair(text_a: str, text_b: str, min_overlap: float = 0.5) -> bool:
    """True if two memories look like a CONFLICT candidate: they share most of
    their content tokens (subject overlap >= min_overlap) but disagree on a
    discriminator (see disagreement) -- differing numbers or units, differing
    weekdays, morning against afternoon, an antonym flip (enabled/disabled,
    켜짐/꺼짐), or a negation asymmetry ("is set" vs "is not set"). Identical or
    merely-similar texts return False (no disagreement). Pure + deterministic;
    intended to be applied only to pairs already in the cosine "same topic" band
    so it stays cheap and precise."""
    a, b = statement(text_a), statement(text_b)
    both = len(a.turned & b.turned) if a.turned and b.turned else 0
    shared = len(a.content & b.content) + both
    total = len(a.content) + len(b.content) + 2 * both - shared
    return shared > 0 and shared / total >= min_overlap and bool(disagreement(text_a, text_b))
