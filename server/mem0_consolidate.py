"""Memory consolidation: analysis that PROPOSES clean-ups. Pure, deterministic.

Nothing here changes a memory. Each analyzer returns proposals with the evidence
that triggered them; the server stores them as `pending`, and only an explicit
review_consolidation(approve) applies one -- through the same non-destructive
primitives the tools use (supersede, status, layer, alias config), with the
prior state logged so it can be reverted. Pins are never changed, nothing is
deleted.

Kinds:
  merge_duplicates    memories that say the same -> keep one, supersede the rest
  resolve_conflict    same subject, disagreeing number/day/boolean, or the same wording
                      but for some words -> newer supersedes older (the client must
                      confirm that it is a change and not two separate facts)
  merge_preferences   the same preference stated repeatedly -> keep the newest
  retire_expired      a working memory past its validity -> retire it
  reclassify_episodic a one-off run log stored as a plain fact -> layer episodic
  project_alias       a rename statement ("X renamed to Y") -> alias in projects.json
  correction          (created by memory_feedback) add the corrected fact,
                      superseding the wrong one
Approving a proposal called a merge must not cost a fact: only what is on a short list counts
as another way to write the same (same_statement), and every proposal shows the words that
differ. When only one of two near-identical memories names a number or weekday, neither merge
replaces one by the other: both stay.
"""
import difflib
import functools
import re
import hashlib
import unicodedata

from mem0_retrieval import cluster_by_pairs, is_conflict_pair, statement
from mem0_text import is_korean, norm_key, stem_en, strip_josa

KINDS = ("merge_duplicates", "resolve_conflict", "merge_preferences", "retire_expired",
         "reclassify_episodic", "project_alias", "correction", "retire_flagged")
# Kinds that supersede a memory only while its survivor can stand in for it (see
# stands_in). merge_duplicates has a stricter rule of its own: equal windows.
HOLD_TOGETHER = ("resolve_conflict", "merge_preferences")


def text_hash(text: str) -> str:
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()[:16]


def proposal_id(kind: str, members) -> str:
    """Stable id from the kind and the exact member versions: re-running the
    analysis finds the same proposal; editing a member yields a new one."""
    key = kind + "|" + "|".join(sorted(f"{mid}:{h}" for mid, h in members))
    return "p_" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def _newest(docs: list) -> dict:
    return max(docs, key=lambda d: (d.get("updated") or d.get("created") or "", d["id"]))


def _rank(d: dict) -> tuple:
    """Sort key of the member a preference merge keeps: the pinned one, else the newest."""
    return bool(d.get("pinned")), d.get("updated") or d.get("created") or "", d["id"]


def _proposal(kind, docs, evidence, action, summary) -> dict:
    members = [(d["id"], d["hash"]) for d in docs]
    return {"id": proposal_id(kind, members), "kind": kind,
            "member_ids": [d["id"] for d in docs], "fingerprint": ",".join(h for _, h in members),
            "evidence": evidence, "action": action, "summary": summary}


def _active(d: dict) -> bool:
    return d.get("status", "active") == "active"


def _scope(d: dict) -> frozenset:
    """The tag keys that decide where a memory is found (project scopes and tag
    filters): `scope` when the caller resolved project aliases into it, else the
    normalized tags."""
    if d.get("scope") is not None:
        return frozenset(d["scope"])
    return frozenset(k for k in (norm_key(t) for t in d.get("tags") or []) if k)


def _same_scope(a: dict, b: dict) -> bool:
    """A supersede keeps only the survivor's tags, so it is proposed only between
    memories found in the same places; copies tagged for different projects
    stay apart."""
    return _scope(a) == _scope(b)


def stands_in(keep: dict, other: dict) -> bool:
    """True when `keep` can take the place of `other`. A supersede hides `other` from
    current recall at once and for good, so `keep` must be shown from the same moment on
    and at least as long: if it starts later, ends first, has expired or is no longer
    active, a fact would be missing now or later. Values whose windows never overlap are
    a change over time, not a contradiction. The server fills in `shown_from` (when
    current recall starts to show the memory; None: never again) and `window` (start,
    end; a working memory's TTL is its end); docs without them hold now and never end."""
    windows = [d.get("window") or (None, None) for d in (keep, other)]
    (_, end), (_, other_end) = windows
    if keep.get("shown_from") != other.get("shown_from"):
        return False
    if keep.get("shown_from") and end is not None and (other_end is None or other_end > end):
        return False
    starts = [start for start, _ in windows if start is not None]
    ends = [end for _, end in windows if end is not None]
    return not (starts and ends) or max(starts) < min(ends)


def joined_labels(docs: list) -> "dict | None":
    """The type, origin, confidence and layer the survivor of a merge gets, or None when two
    of the memories were given different ones: a search by what is lost would miss the fact.
    Marks the survivor lacks are handed on, but not a layer that expires it or takes it out
    of ordinary recall."""
    if len({(d.get("explicit_layer") or ("episodic" if d.get("type") == "event" else ""))
            == "episodic" for d in docs}) > 1:
        return None
    out = {}
    for key in ("type", "origin", "confidence", "explicit_layer"):
        given = {d[key] for d in docs if d.get(key)}
        if len(given) > 1:
            return None
        out[key] = "".join(given)
    if out["explicit_layer"] == "working":
        out["explicit_layer"] = ""
    return out


def disagreeing(texts) -> bool:
    """True when two of `texts` disagree on a number, day, boolean or negation
    (is_conflict_pair). Such memories are never merged as duplicates, even when a
    third copy links them into one group: the merge would hide one of the values."""
    texts = list(texts)
    return any(is_conflict_pair(a, b) for n, a in enumerate(texts) for b in texts[n + 1:])


def named_values(text: str) -> tuple:
    """The numbers (30, v1, s3) and the weekdays a memory names."""
    st = statement(text)
    return st.numbers | st.names, st.days


def loses_value(keep: tuple, other: tuple) -> bool:
    """True when `other` names a number or weekday that `keep` leaves out and does not
    replace by another one (named_values of each): a merge into `keep` would lose it."""
    return any(a < b for a, b in zip(keep, other))


# ---- do two statements say the same? ---------------------------------------------------
# They are compared as written. Only what is on the lists here counts as another way to write
# the same; that two words begin alike or have to do with each other is no reason. Whatever is
# written differently is shown with the proposal in any case (difference), so that no mistake
# in the lists can hide a change.
#
# The same (same_statement): spaces, punctuation, letter case, an article, "now" (the present
# tense says it), 꼭 and 반드시, and a Korean sentence ending in any style (한다, 합니다, 함).
# Not the same, as they can change what is said: -s (one server, two servers), -ed (was, is),
# -ing (a train, a training), 현재 (현재 위치), another particle (고객은 지원한다 can be 고객이 or
# 고객을), and words that were added or moved. Such pairs are asked about (reworded).

_QUOTES = re.compile(r"[\"“”„`´‘]|(?<![A-Za-z0-9])['’]|['’](?![A-Za-z])")       # it's stays
# Next to a space or a Hangul letter these only set words apart; 10,20 and f(a;b) are one word.
_BREAKS = re.compile(r"(?<![!-~])[,;·]|[,;·](?![!-~])|(?<=[가-힣])(?=[(\[{])")
_BRACKETS = dict(zip(")]}", "([{"))


def _bare(word: str) -> str:
    """A word without the punctuation around it: "(beta)." is beta; f(x), {id}.log, .env, -5
    and "..", a path, stay."""
    while word.strip("."):
        first, last = word[0], word[-1]
        if last in ".,;!?…。，、！？":
            word = word[:-1]
        elif last in _BRACKETS and (word.count(last) > word.count(_BRACKETS[last])
                                    or word.find(last) == len(word) - 1 and first == _BRACKETS[last]):
            word = word[:-1]
        elif first in "([{" and not any(ch in _BRACKETS for ch in word):
            word = word[1:]
        else:
            break
    return word


@functools.lru_cache(maxsize=20_000)
def _words(text: str) -> tuple:
    """The words of a text as written, without the punctuation around them."""
    text = _BREAKS.sub(" ", _QUOTES.sub("", unicodedata.normalize("NFC", text or "")))
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text.replace("’", "'"))                # 3,000
    text = re.sub(r"(?<=\w):(?=\s+\S)", "", text)             # Default branch: main; not app: at the end
    return tuple(filter(None, map(_bare, text.split())))


def _joined(words) -> str:
    """Words in small letters without the spaces between them (but 1 0 is not 10)."""
    return re.sub(r"(?<!\d) | (?!\d)", "", " ".join(words)).lower()


def _gaps(a: tuple, b: tuple) -> list:
    """The places where two lists of words differ: [(words of a, words of b), ...]. Where words
    only changed their order, that is one place."""
    n, short = 0, min(len(a), len(b))
    while n < short and a[n] == b[n]:
        n += 1
    m = 0
    while m < short - n and a[-1 - m] == b[-1 - m]:
        m += 1
    a, b = a[n:len(a) - m], b[n:len(b) - m]
    if set(a).isdisjoint(b) or sorted(a) == sorted(b):
        return [(a, b)] if a or b else []
    return [(a[i:j], b[k:n]) for what, i, j, k, n in
            difflib.SequenceMatcher(None, a, b, False).get_opcodes() if what != "equal"]


def difference(older: str, newer: str) -> str:
    """The words in which two texts differ, for the person who decides: '서울 → 도쿄; 8080을 →
    9090을'. It does not ask what the words mean. '' only when both have the same words, letter
    for letter, whatever punctuation is around them."""
    return "; ".join(" → ".join(" ".join(side) or "(nothing)" for side in gap)
                     for gap in _gaps(_words(older), _words(newer)))


@functools.lru_cache(maxsize=20_000)
def _told(text: str) -> tuple:
    """The words of a text without those that may be missing from one of two statements. "A" is
    an article only at the beginning and before a word: Plan A, 창고 A. In a denial 꼭 has a
    meaning of its own: 꼭 필요하지는 않다."""
    words, out = _words(text), []
    for n, word in enumerate(words):
        low = word.lower()
        article = low in ("a", "an", "the") and (word == low or n == 0) and re.match(
            "[a-z0-9]", "".join(words[n + 1:n + 2]), re.I)
        if not (article or low in ("now", "currently")
                or low in ("꼭", "반드시") and not statement(text).negations):
            out.append(word)
    return tuple(out)


def _final(ch: str) -> int:
    """The final consonant of a Hangul syllable (0: none; -1: not a syllable)."""
    return (ord(ch) - 0xAC00) % 28 if "가" <= ch <= "힣" else -1


@functools.lru_cache(maxsize=20_000)
def _ending(word: str) -> frozenset:
    """What the last word of a Korean sentence says in any style: {(stem, kind)}. 막는다,
    막습니다 and 막음 have one in common, so do 크다 and 큽니다, 8080이다 and 8080입니다; 크다 (is
    big) and 큰다 (grows), 한다 and 했다 have none. Empty for any other word."""
    out = set()

    def reads(cut: int, kinds: str, end: str = "", opened: bool = False):
        """The word without its last `cut` syllables (`opened`: and without the final consonant
        of the one before), with `end`, is the stem of these kinds."""
        stem = word[:len(word) - cut]
        if opened:
            stem = stem[:-1] + chr(ord(stem[-1]) - _final(stem[-1]))
        out.update((stem + end, kind) for kind in kinds.split() if stem + end)
    before = _final(word[-2:-1])                                # of the syllable before the last
    if word.endswith("습니다"):
        reads(3, "does is")
    elif word.endswith("니다") and _final(word[-3:-2]) == 17:                               # ㅂ니다
        reads(2, "does is", opened=True)
        if word.endswith("입니다"):
            reads(3, "noun")
    elif word.endswith("는다") and len(word) > 2:
        reads(2, "does")
    elif word.endswith("다") and before == 4:                                              # ㄴ다
        reads(1, "does", opened=True)
    elif word.endswith("다"):
        reads(1, "is")
        if word.endswith("이다"):
            reads(2, "noun")
        elif before < 1 and len(word) > 2:                                  # 서버다, 8080다; not 보다
            reads(1, "noun")
    elif word.endswith(("이에요", "예요")):
        reads(3 if word.endswith("이에요") else 2, "noun")
    elif word.endswith("해요"):
        reads(2, "does is", "하")
    elif word.endswith("음") and before > 0:
        reads(1, "does is")
    elif _final(word[-1:]) == 16:                                                         # ㅁ
        reads(0, "does is", opened=True)
        if word.endswith("임"):
            reads(1, "noun")
    return frozenset(out)


# A preference can be said in other words too. These are all of them; each is put in its
# plainest form, and those are compared. (Not by the glossary of the search, in which "fast"
# has to do with "slow" as well.)
_HOW = r"(?:(\S{2,}?)(?:으로|로|에)|(짧은))"
_PLAINER = [(re.compile(said), plain) for said, plain in (
    (r"(?<!\S)(?:concise|brief|terse)(?!\S)", "short"),
    (r"(?<!\S)(?:answers|repl(?:y|ies)|responses?)(?!\S)", "answer"),
    # for the code editor the user prefers a dark theme: whose it is need not be said
    (r"^(?:for|in) (.+?) ((?:user |i )?(?:prefer|like|love|want)s? .+)$", r"\2 in \1"),
    (r"(?<!\S)(?:user |i )?(?:prefer|like|love|want)s?(?= )", "likes"),
    (r"^(?:사용자|유저|나|저)는 ", ""),
    (r"(?:선호|좋아|원)(?:한다(?:고 (?:다시 )?말했다)?|합니다|함|해요)$", "likes"),
    (r"(?<!\S)(?:(?:짧은|짧게|짧고|간결한|간결하게|간결하고)(?: |$))+", "짧은 "),
    (r"(?<!\S)(?:답|응답|대답)을(?!\S)", "답변을"),
    (r"(?<!\S)답하는 (?:것을|걸)", "답변을 하는 것을"),
    # 답변을 짧게 받는 것을, 회의를 오전에 잡는 것을: 짧은 답변을, 오전 회의를
    (rf"^(.+[을를]) {_HOW} (?:받는|하는|쓰는|잡는) (?:것을|걸)", r"\2\3 \1"),
    (rf"^{_HOW} (.+[을를]) (?:받는|하는|쓰는|잡는) (?:것을|걸)", r"\1\2 \3"))]


@functools.lru_cache(maxsize=20_000)
def _plainest(text: str) -> tuple:
    """The words of a preference in its plainest wording."""
    said = " ".join(_told(text)).lower()
    for pattern, plain in _PLAINER:
        said = pattern.sub(plain, said)
    return tuple(said.split())


def same_statement(a: str, b: str, preference: bool = False) -> bool:
    """Do two texts say the same, by the lists above? `preference`: also in other words."""
    if all(_joined(x) == _joined(y) or _ending(_joined(x)) & _ending(_joined(y))
           for x, y in _gaps(_told(a), _told(b))):
        return True
    liked = _plainest(a) if preference else ()
    return "likes" in liked and _joined(liked) == _joined(_plainest(b))


def _same_topic(a: str, b: str) -> bool:
    """Do two preferences share at least half of the words of one of them? If not, they are about
    different things, and it is not worth asking whether one became the other."""
    a, b = ({strip_josa(w) if is_korean(w) else stem_en(w) for w in _plainest(x) if w != "likes"}
            for x in (a, b))
    return 2 * len(a & b) >= min(len(a), len(b)) > 0


def _when(d: dict) -> tuple:
    return d.get("updated") or d.get("created") or "", d["id"]


def _differing(keep: dict, others: list) -> tuple:
    """({id: difference}, what to add to the summary) for the person who decides on a merge."""
    diffs = {d["id"]: difference(d["text"], keep["text"]) for d in others}
    diffs = {mid: x for mid, x in diffs.items() if x}
    shown = " | ".join(f"{mid[:8]}: {x}" for mid, x in diffs.items())
    return diffs, ("; differing words, replaced → kept: " + shown if shown else "")


def duplicates(docs: list, dup_pairs: list) -> list:
    """dup_pairs: [(i, j, cosine)] at/above the duplicate threshold. Only memories that say the
    same are called duplicates (see reworded for the others)."""
    sims = {}
    for i, j, s in dup_pairs:
        if _active(docs[i]) and _active(docs[j]) and _same_scope(docs[i], docs[j]):
            sims[(min(i, j), max(i, j))] = s
    out = []
    for cl in _groups(docs, list(sims)):
        group = [docs[i] for i in cl]
        pinned = [d for d in group if d.get("pinned")]
        if len(pinned) > 1:
            continue                       # two pinned twins: a human decision
        keep = pinned[0] if pinned else _newest(group)
        others = [d for d in group if d["id"] != keep["id"]]
        pair_ev = [{"a": docs[i]["id"], "b": docs[j]["id"], "cosine": round(s, 3)}
                   for (i, j), s in sims.items() if i in cl and j in cl]
        diffs, shown = _differing(keep, others)
        out.append(_proposal(
            "merge_duplicates", group,
            {"pairs": pair_ev, "reason": "near-identical text (cosine >= threshold)",
             "differs": diffs},
            {"op": "supersede", "keep": keep["id"], "supersede": [d["id"] for d in others]},
            f"{len(group)} near-duplicates; keep {keep['id'][:8]} "
            f"({'pinned' if keep.get('pinned') else 'newest'}), supersede the others{shown}"))
    return out


def _older_newer(a: dict, b: dict) -> tuple:
    return tuple(sorted((a, b), key=_when))


def reworded(docs: list, dup_pairs: list, similar_preferences=()) -> list:
    """The near-identical pairs that do not say the same: a word was replaced (서울 → 도쿄),
    added, dropped or moved. That can be a change just as well as two facts, so it is asked, not
    merged; the same for preferences that are about the same thing. Several statements with one
    wording and another word each (the port of every service) are facts side by side: nothing is
    asked about them."""
    pairs, partners = [], {}
    for near, group in ((True, dup_pairs), (False, similar_preferences)):
        for i, j, s in group:
            older, newer = (d["text"] for d in _older_newer(docs[i], docs[j]))
            if same_statement(older, newer, both_preferences(docs[i], docs[j])):
                continue
            if not near and (not _same_topic(older, newer) or any(
                    loses_value(named_values(x), named_values(y))
                    for x, y in ((older, newer), (newer, older)))):
                continue
            pairs.append((i, j, s))
            for n in (i, j):
                partners[n] = partners.get(n, 0) + 1
    closest = {}
    for i, j, s in pairs:
        if max(partners[i], partners[j]) > 2:
            continue
        older = _older_newer(docs[i], docs[j])[0]["id"]
        if s > closest.get(older, (0, 0, 0))[2]:
            closest[older] = (i, j, s)
    return list(closest.values())


def conflicts(docs: list, band_pairs: list, changed=()) -> list:
    """`band_pairs`: similar pairs, of which those that disagree on a number, day or yes/no are
    asked about; `changed`: near-identical ones to ask about in any case (reworded)."""
    out, seen = [], set()
    for i, j, s, words in [(*p[:3], False) for p in band_pairs] + [(*p[:3], True) for p in changed]:
        a, b = docs[i], docs[j]
        if (i, j) in seen or not (_active(a) and _active(b) and _same_scope(a, b)) or not (
                words or is_conflict_pair(a["text"], b["text"])):
            continue
        seen.add((i, j))
        older, newer = _older_newer(a, b)
        if not stands_in(newer, older):
            continue
        pinned = [d["id"] for d in (older, newer) if d.get("pinned")]
        note = (f"; {older['id'][:8]} is pinned, so after an approval pin {newer['id'][:8]} instead"
                if older["id"] in pinned else "")
        diff = difference(older["text"], newer["text"])
        out.append(_proposal(
            "resolve_conflict", [older, newer],
            {"cosine": round(s, 3), "reason": "the same wording but for some words" if words else
             "same subject, disagreeing number/day/boolean",
             "older": older["id"], "newer": newer["id"], "differs": diff,
             **({"pinned": pinned} if pinned else {})},
            {"op": "supersede", "keep": newer["id"], "supersede": [older["id"]]},
            (f"same wording except {diff}{note}: if this changed or says the same, approve and "
             f"the newer one ({newer['id'][:8]}) supersedes {older['id'][:8]}; if each is a fact "
             "of its own, reject" if words
             else f"possible contradiction ({diff}){note}; if the newer one ({newer['id'][:8]}) is right, "
                  f"it supersedes {older['id'][:8]} -- confirm before approving")))
    return out


_PREF_CUE = re.compile(r"선호|좋아|싫어|원한다|바란다|prefer|likes?\b|dislikes?\b|wants?\b", re.I)


def both_preferences(a: dict, b: dict) -> bool:
    return all(d.get("type") == "preference" or _PREF_CUE.search(d["text"]) for d in (a, b))


def _similar_preferences(docs: list, pairs: list, min_sim: float) -> list:
    return [(i, j, s) for i, j, s in pairs if s >= min_sim
            and _active(docs[i]) and _active(docs[j]) and _same_scope(docs[i], docs[j])
            and both_preferences(docs[i], docs[j])]


def preferences(docs: list, band_pairs: list, min_sim: float, apart=()) -> list:
    """Similar is not enough to be the same preference: with e5 "prefers tabs" and "prefers
    dark mode" are as close as two wordings of one."""
    out = []
    pairs = [(i, j) for i, j, _ in _similar_preferences(docs, band_pairs, min_sim)]
    for cl in _groups(docs, pairs, apart, preference=True):
        group = [docs[i] for i in cl]
        if sum(1 for d in group if d.get("pinned")) > 1:
            continue
        pinned = [d for d in group if d.get("pinned")]
        keep = pinned[0] if pinned else _newest(group)
        others = [d for d in group if d["id"] != keep["id"]]
        diffs, shown = _differing(keep, others)
        out.append(_proposal(
            "merge_preferences", group,
            {"reason": "the same preference recorded more than once",
             "texts": {d["id"]: d["text"][:160] for d in group}, "differs": diffs},
            {"op": "supersede", "keep": keep["id"], "supersede": [d["id"] for d in others],
             "merged_text_allowed": True},
            f"{len(group)} statements of one preference; keep {keep['id'][:8]} (optionally "
            f"with merged_text), supersede the rest{shown}"))
    return out


def _groups(docs: list, pairs: list, apart=(), preference: bool = False) -> list:
    """The clusters of `pairs`, split where the survivor cannot stand in for a member, does
    not say the same (same_statement) or must stay `apart` from it: the pinned or newest one
    takes the members it can, reaching further only through those; then the next one left
    does the same. So a survivor that ends first does not cost the others their proposal."""
    links = {}
    for i, j in pairs:
        links.setdefault(i, []).append(j)
        links.setdefault(j, []).append(i)
    out = []
    for cl in cluster_by_pairs(pairs):
        left = set(cl)
        for keep in sorted(cl, key=lambda i: _rank(docs[i]), reverse=True):
            group, todo = [], [keep]
            while todo:
                i = todo.pop()
                if i in left and stands_in(docs[keep], docs[i]) \
                        and (min(i, keep), max(i, keep)) not in apart \
                        and same_statement(docs[keep]["text"], docs[i]["text"], preference) \
                        and joined_labels([docs[k] for k in (*group, i)]) is not None:
                    left.remove(i)
                    group.append(i)
                    todo += links[i]
            if len(group) > 1:
                out.append(sorted(group))
    return out


def expired_working(docs: list) -> list:
    out = []
    for d in docs:
        if d.get("layer") == "working" and d.get("expired") and _active(d) and not d.get("pinned"):
            out.append(_proposal(
                "retire_expired", [d], {"valid_to": d.get("valid_to"),
                                        "reason": "working memory past its validity"},
                {"op": "set_status", "ids": [d["id"]], "status": "retired"},
                f"working memory {d['id'][:8]} expired ({d.get('valid_to')}); retire it"))
    return out


_RUNLOG_DATE = re.compile(r"^\W{0,3}(20\d\d-\d\d-\d\d|\d{1,2}월\s*\d{1,2}일)")
_RUNLOG_CUE = re.compile(r"실행|돌렸|결과|실패|장애|로그|re-?ran|\bran\b|re-run|results?\b|failed|"
                         r"incident|logs?\b|benchmark run", re.I)


def runlogs(docs: list) -> list:
    out = []
    for d in docs:
        if d.get("explicit_layer") or d.get("layer") != "semantic" or not _active(d):
            continue
        if d.get("pinned") or d.get("type") in ("decision", "preference", "instruction", "goal"):
            continue
        t = d["text"]
        if _RUNLOG_DATE.search(t) and _RUNLOG_CUE.search(t):
            out.append(_proposal(
                "reclassify_episodic", [d],
                {"reason": "starts with a date and reads like a run log / incident",
                 "head": t[:120]},
                {"op": "set_layer", "ids": [d["id"]], "layer": "episodic"},
                f"{d['id'][:8]} looks like a one-off run record; mark it episodic so it stops "
                f"competing with standing knowledge (still found by event questions)"))
    return out


_NAME = r"([A-Za-z][A-Za-z0-9._-]{2,})"
_RENAME_PATTERNS = [
    # EN: renamed X to Y / rebrand X -> Y / rename from X to Y
    (re.compile(r"(?:renamed|rebranded|rebrand|rename)\s+(?:from\s+)?" + _NAME +
                r"\s*(?:to|->|→|=>|as)\s*" + _NAME, re.I), False),
    # EN: Y is the new name of X / Y (formerly X)
    (re.compile(_NAME + r"\s+is the new name (?:of|for)\s+" + _NAME, re.I), True),
    (re.compile(_NAME + r"\s*\((?:formerly|previously|ex-)\s*" + _NAME + r"\)", re.I), True),
    # KO: X에서 Y로 (이름을) 변경/바꿨 ; X는 ... Y로 이름을 바꿨다 ; X -> Y 리브랜딩
    (re.compile(_NAME + r"\s*(?:에서|->|→)\s*" + _NAME +
                r"\s*(?:로|으로)?\s*(?:프로젝트\s*)?(?:이름|명칭)?\s*(?:을|를)?\s*"
                r"(?:변경|바꿨|바꾸|바뀌|개명|리브랜딩)"), False),
    (re.compile(_NAME + r"\s*(?:는|은)\s*[^.\n]{0,40}?" + _NAME +
                r"\s*(?:로|으로)\s*(?:이름|명칭)(?:을|를)?\s*(?:바꿨|변경|바꾸)"), False),
]


def rename_pairs(text: str) -> list:
    """[(old, new)] rename statements found in a text."""
    out = []
    for rx, reverse in _RENAME_PATTERNS:
        for m in rx.finditer(text or ""):
            a, b = m.group(1).strip(".-_").lower(), m.group(2).strip(".-_").lower()
            old, new = (b, a) if reverse else (a, b)
            if norm_key(old) and norm_key(new) and norm_key(old) != norm_key(new):
                out.append((old, new))
    return out


def aliases(docs: list, configured: dict) -> list:
    """configured: canonical project -> set of aliases already in projects.json. A rename is
    followed to the last name, and from there to the project that has that name. A configured
    project that was itself renamed moves under its new name with its aliases (`absorb`)."""
    edges, spelled, evidence = {}, {}, {}        # by norm_key: old -> new; the name; its memories
    for d in sorted(docs, key=lambda d: (d.get("created") or "", d["id"])):
        for old, new in rename_pairs(d["text"]) if _active(d) else ():
            o, n = norm_key(old), norm_key(new)
            spelled.update({o: old, n: new})
            back = n                                # renamed back: the later statement holds
            while back in edges and back != o:
                back = edges[back]
            if back == o:
                edges.pop(n, None)
            edges[o] = n
            evidence.setdefault((o, n), []).append(d)
    owner = {norm_key(a): p for p, als in configured.items() for a in (p, *als)}
    groups = {}
    for old in edges:
        last = old
        while last in edges:
            last = edges[last]
        groups.setdefault(last, []).append(old)
    out = []
    for last, olds in sorted(groups.items()):
        renamed = {owner[o] for o in olds if o in owner and norm_key(owner[o]) == o}
        target, new = owner.get(last), set(olds)
        if target is None:
            others = {owner[o] for o in olds if o in owner} - renamed
            target = spelled[last]
            if not renamed and len(others) == 1:    # an alias of it was renamed: one more name
                target = others.pop()
                new.add(last)
        absorb = sorted(renamed - {target})
        names = {spelled[o] for o in new if o not in owner}.union(
            absorb, *(configured[p] for p in absorb))
        if not names:
            continue
        ev_docs = {d["id"]: d for (o, n), ds in evidence.items()
                   if o in olds and edges[o] == n for d in ds}
        names = sorted(names)
        out.append(_proposal(
            "project_alias", list(ev_docs.values()),
            {"reason": "rename statement(s) found", "renames": sorted(
                f"{spelled[o]} -> {spelled[edges[o]]}" for o in olds)},
            {"op": "add_aliases", "project": target, "aliases": names,
             **({"absorb": absorb} if absorb else {})},
            f"treat {', '.join(names)} as {'other' if last in new else 'former'} name(s) of {target} "
            + (f"(the project {', '.join(absorb)} moves under that name with its aliases" if absorb
               else "(adds aliases to projects.json") + "; memories are not retagged)"))
    return out


def analyze(docs: list, dup_pairs: list, band_pairs: list, configured_aliases: dict,
            pref_min_sim: float = 0.86, kinds=None, apart=()) -> list:
    """Run every analyzer; `kinds` (iterable) restricts which ones. `apart`: pairs (i < j) in
    neither list that a third memory must not join into one preference group either."""
    want = set(kinds) if kinds else set(KINDS)
    out = []
    if "merge_duplicates" in want:
        out += duplicates(docs, dup_pairs)
    if "resolve_conflict" in want:
        out += conflicts(docs, band_pairs, reworded(
            docs, dup_pairs, _similar_preferences(docs, band_pairs, pref_min_sim)))
    if "merge_preferences" in want:
        out += preferences(docs, band_pairs + dup_pairs, pref_min_sim, apart)
    if "retire_expired" in want:
        out += expired_working(docs)
    if "reclassify_episodic" in want:
        out += runlogs(docs)
    if "project_alias" in want:
        out += aliases(docs, configured_aliases)
    # a pair can be both a duplicate and a preference repeat: keep the first
    seen, uniq = set(), []
    for p in out:
        key = frozenset(p["member_ids"])
        if p["kind"] in ("merge_preferences",) and any(
                key == s for s in seen):
            continue
        seen.add(key)
        uniq.append(p)
    return uniq
