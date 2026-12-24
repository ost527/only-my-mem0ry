"""Memory consolidation: analysis that PROPOSES clean-ups. Pure, deterministic.

Nothing here changes a memory. Each analyzer returns proposals with the evidence
that triggered them; the server stores them as `pending`, and only an explicit
review_consolidation(approve) applies one -- through the same non-destructive
primitives the tools use (supersede, status, layer, alias config), with the
prior state logged so it can be reverted. Pins are never changed, nothing is
deleted.

Kinds:
  merge_duplicates    near-identical memories of which the kept one says all the others
                      say -> keep one, supersede the rest
  resolve_conflict    same subject, disagreeing number/day/boolean, or the same wording
                      with a word replaced -> newer supersedes older (the client must
                      confirm that it is a change and not two separate facts)
  merge_preferences   the same preference stated repeatedly -> keep the newest
  retire_expired      a working memory past its validity -> retire it
  reclassify_episodic a one-off run log stored as a plain fact -> layer episodic
  project_alias       a rename statement ("X renamed to Y") -> alias in projects.json
  correction          (created by memory_feedback) add the corrected fact,
                      superseding the wrong one
Approving a proposal called a merge must not cost a fact: the kept memory covers what the
others say (covers), and a pinned one stands for a newer one only when that differs in
spelling alone. When only one of two near-identical memories names a number or weekday,
neither merge replaces one by the other: both stay.
"""
import difflib
import functools
import re
import hashlib
from collections import Counter, namedtuple

from mem0_retrieval import (
    PLAIN_ENDS, cluster_by_pairs, disagreement, is_conflict_pair, statement, tokenize,
)
from mem0_text import OWNER, glossary_index, is_korean, norm_key, stem_en, strip_josa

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


# ---- does one statement say all that another one says? -------------------------------
# Words that carry no fact of their own. Those on one line say the same; a word of another
# line in their place is a change (is -> was, us -> them, likes -> avoids; see _replaced).
# Those on the first line say nothing at all.
_FILLER = {word: n for n, line in enumerate("""
the of it its as so just very please 걸 것 것을 것은 것이 거 게 수 등 좀 더 때 중
an
is are been being am do does have has having 이다 입니다 있다 있는 있습니다 된다 됩니다 \
한다 합니다 하는 하고 해서 진행한다 진행합니다 실시한다 수행한다 시행한다
be
was were did done had 했다 됐다 진행했다 실시했다 수행했다 시행했다
prefer prefers preferred like likes love loves want wants \
선호한다 선호합니다 선호함 좋아한다 좋아합니다 좋아함 원한다 원합니다 원함
i my me
we our us
you your
they their them
he his him
she her
this these 이
that those 그 저
here
there
to into
in at
for
by
with
from
and 및 또
then
now currently 이제 지금 현재
동안 한동안 한참 오랫동안
잠시
over than rather instead 대신 보다
""".strip().splitlines()) for word in line.split()}
_ARTICLE, _DOES, _PREFERS, _I = (_FILLER[w] for w in ("an", "is", "prefers", "i"))
_PREFERRING = re.compile("(?:선호|좋아)[하한함합]|원(?:하|한다|함|합니다)")      # 선호한다고, 좋아하는
# "a plan" and, at the start of a sentence, "A plan" have an article; "Plan A", "창고 A의",
# "node-a" and "A is" a name. The article is read as "an", and "a" is a name from then on.
_NO_NOUN = r"(?!(?:is|are|was|were|and|or|to|in|on|at|for|by|with|from|of|has|had|can|will)\b)"
_AN = re.compile(rf"(?<![^\s(\[\"'“‘])a(?=\s+{_NO_NOUN}[A-Za-z])|((?:^|[.!?:\n])\W*)A(?=\s+{_NO_NOUN}[a-z]{{2}})")
# "(답변을) 받는 것을 선호한다" says no more than "답변을 선호한다"
_LIGHT = frozenset("받는 하는 쓰는 잡는 보는 두는".split())
# Words that make the order of the others matter.
_SEQUENCE = re.compile(
    r"먼저|다음|이후|이전|나서|대신|보다|에서.*로(?:\s|$)|(?<!오)[전후뒤]에|"
    r"\b(?:over|than|rather|instead|to|from|before|after|then|first)\b", re.I)
_SPELLED = {"cplusplus": "c++", "csharp": "c#", "fsharp": "f#", "jsharp": "j#"}
_ROLES = {form: role for role, forms in {
    "who": "이 가 께서 은 는 도", "what": "을 를", "whom": "에게 한테 께",
    "from": "에서 에게서 한테서 부터", "to": "로 으로 까지"}.items() for form in forms.split()}
# "서울에서" is not "서울로", nor "민수가" "민수에게"; 이/가 and 을/를 can stand for one another.
_OTHER_ROLE = [{"from", "to"}, {"from", "whom"}, {"who", "whom"}]
# Behind a number or day these add nothing; any other one does: 금요일까지, 30분마다, 10%로.
_PLAIN = PLAIN_ENDS | {"임"}
_NO_END = {"이", "가", "다", "은", "과"}       # 이 부장, 가 구역: words where nothing stands before them


def _role(end: str) -> str:
    """What a Korean particle makes of its word: who, what, whom, from, to ('': neither)."""
    return _ROLES.get(re.sub(r"(?<=.)[은는도만]$", "", end), "")


def _final(ch: str) -> int:
    return (ord(ch) - 0xAC00) % 28


def _open(ch: str) -> str:
    return chr(ord(ch) - _final(ch))


def _vowel(ch: str, vowel: int) -> str:
    code = ord(ch) - 0xAC00
    return chr(0xAC00 + code // 588 * 588 + vowel * 28)


_CONTRACTED_PAST = {14: 13, 6: 20, 9: 8, 10: 11, 4: 18}      # 웠→우, 렸→리, 왔→오, 됐→되, 썼→쓰


def _verb_stem(run: str) -> str:
    """The stem of a plain Korean verb in a final form ('' for anything else): 비운다 and
    비웁니다 -> 비우, 막는다 -> 막, 돈다 -> 도; the past ends in a mark: 비웠다 -> 비우'.
    Not 캐나다 or 빠르다."""
    if run.endswith("습니다") and len(run) > 3:
        run = run[:-3] + ("다" if _final(run[-4]) == 20 else "는다")
    elif run.endswith("니다") and len(run) > 2 and _final(run[-3]) == 17:
        return run[:-3] + _open(run[-3])
    if not run.endswith("다") or len(run) < 2:
        return ""
    last, stem = run[-2], run[:-2]
    if _final(last) == 4:                                    # ㄴ다
        return stem if last == "는" and stem else stem + _open(last)
    if _final(last) != 20:                                   # ㅆ다
        return ""
    if last in "있겠":
        return stem and stem + last
    if last in "었았" and stem:
        return stem + "'"
    vowel = (ord(last) - 0xAC00) % 588 // 28
    return stem + _vowel(last, _CONTRACTED_PAST.get(vowel, vowel)) + "'"


# One word of a statement: `key` is the same for its forms (a plain Korean verb: its stem
# behind a "~"), `end` its particle, `filler` its line in _FILLER (None: a word with a
# meaning of its own), `value` a number, day or name.
_Term = namedtuple("_Term", "key word end filler value")


@functools.lru_cache(maxsize=20_000)
def _terms(text: str) -> tuple:
    """What a statement says, in order (_Term). Articles and particles are no terms."""
    out, glossary = [], glossary_index()
    run = statement(_AN.sub(lambda m: (m.group(1) or "") + "an", text or "")).order
    for n, (kind, word) in enumerate(run):
        if kind == "value":
            out.append(_Term("#" + word, word, "", None, True))
            continue
        behind = n and (run[n - 1][0] == "value" or run[n - 1][1].isascii())
        if (kind == "end" and (behind or word not in _NO_END)) or (behind and (
                _role(word) or word in _PLAIN or re.fullmatch("만[이은을]?", word))):
            if out and not out[-1].end and not (out[-1].value and word in _PLAIN):
                out[-1] = out[-1]._replace(end=word)
            continue
        filler = _FILLER.get(word)
        if filler is not None:
            if filler:                                        # not on the first line
                out.append(_Term(f"~{filler}", "a" if word == "an" else word, "", filler, False))
            continue
        of_thing = n + 1 < len(run) and run[n + 1][1].startswith(("것", "걸", "게"))
        if of_thing and word in _LIGHT:
            continue
        key, bare = word, strip_josa(word) if is_korean(word) else word
        if not is_korean(word):
            key = stem_en(word) if word.isalpha() else word
        elif _verb_stem(word) and bare == word:
            key = "~" + _verb_stem(word)
        elif word[1:3] in ("하는", "하고", "하면", "하기", "해서", "하게"):
            key = "~" + word[0] + "하"
        elif of_thing and word[-1] in "는은을던" and len(word) > 1:              # 넣는 것
            key = "~" + word[:-1]
        elif word in glossary or strip_josa(word, strict=True) in glossary:       # 짧은, 짧게
            key = word if word in glossary else strip_josa(word, strict=True)
        else:
            key = bare = re.sub(r"^(.)(?:보다|에서|으로|까지|부터|처럼|이나|하고)$", r"\1", bare)
            for ending in ("한", "할", "된", "될", "적인", "스러운", "로운"):
                if key.endswith(ending) and len(key) - len(ending) >= 2:
                    key = key[:-len(ending)]
                    break
        out.append(_Term(key, _SPELLED.get(word, word), word[len(bare):], None, False))
    return tuple(out)


@functools.lru_cache(maxsize=20_000)
def _words(text: str) -> tuple:
    """The words of a statement that have a meaning of their own, in order: ((key, word), ...)"""
    return tuple((t.key, t.word) for t in _terms(text) if t.filler is None and not t.value)


@functools.lru_cache(maxsize=20_000)
def _keys(text: str) -> tuple:
    """(the text without spacing, marks and case, the set of its content words)"""
    return norm_key(text), frozenset(k for k, _ in _words(text))


# A piece of a text that looks like code: a sign in it is part of the value (API_KEY, ~/.config,
# !=, 10%, *.log, --force, api.example.com). Times and plain numbers are compared as such.
_CODE = re.compile(r"[_/\\~$%^*=<>!#@:+|]|&&|^--?[a-z]|^\.\w|\w\w\.[a-z]\w", re.I)
_NUMERIC = re.compile(r"[-+]?\d[\d.,:]*(?:[ap]m)?", re.I)


def _pieces(text: str) -> list:
    """The words of a text as written, without the quotes, brackets and punctuation around them."""
    out, words = [], text.split()
    for n, word in enumerate(words, 1):
        word = word.lstrip("([{\"'`“‘").rstrip(")]}\"'`”’.,;")
        word = re.sub(r"(?<=\w)[!?]+$", "", word)
        out.append(word.rstrip(":") if n < len(words) and word[-2:-1].isalnum() else word)
    return out


@functools.lru_cache(maxsize=20_000)
def _code(text: str) -> tuple:
    """(the pieces that look like code, letter by letter; the acronyms that spell a word
    without a meaning of its own: US, IT)"""
    code = {run.strip("\"'`()[]{}").rstrip(".,;")
            for piece in _pieces(text) for run in re.findall("[!-~]+", piece)}
    short = {w for w in re.findall(r"(?<!\w)[A-Z]{2}(?![A-Za-z0-9_])", text)            # also IT팀
             if w.lower() in _FILLER} - {"AM"}
    return (frozenset(c for c in code if _CODE.search(c) and not _NUMERIC.fullmatch(c)),
            frozenset(short))


def _recoded(text: str, other: str) -> set:
    """The pieces of `text` that look like code and are written another way in `other`, or
    not at all. One with nothing of it in `other` is an addition when only `text` has code."""
    (code, short), (theirs, _) = _code(text), _code(other)
    said = set(tokenize(other))
    return {c for c in code - theirs if theirs - code or not tokenize(c) or said & set(tokenize(c))
            } | {w for w in short if w.lower() not in said}


def same_spelling(a: str, b: str) -> bool:
    """Do two texts differ in spacing, punctuation and letter case only? Marks that change a
    value (-5, <100, C++, app/) are no spelling."""
    if "".join(a.split()) != "".join(b.split()) and (_recoded(a, b) or _recoded(b, a)):
        return False
    return _keys(a)[0] == _keys(b)[0] and not disagreement(a, b) and (
        [w for _, w in _words(a) if w in _SPELLED.values()]
        == [w for _, w in _words(b) if w in _SPELLED.values()])


_ENDING = re.compile(r"(?:고|게|은|는|며|아|어|지|면|서|던)$")


@functools.lru_cache(maxsize=50_000)
def _alike(a: str, b: str, loose: bool = False) -> bool:
    """Two forms of one word: 설정/설정값, deploy/deployment, 짧고/짧게, 비우고/비운다,
    돈다/돌아간다; `loose`: also 답하다/답변. Not 비운다/비웠다: what was is not what is."""
    if not is_korean(a) or not is_korean(b):
        short, long = sorted((a, b), key=len)
        return len(short) >= 4 and long.startswith(short)
    stems = [w.strip("~'") for w in (a, b)]
    if a[0] == "~" or b[0] == "~":
        if a[0] == b[0] and a.endswith("'") != b.endswith("'"):
            return False
        for verb, word, other in ((a, *stems), (b, *stems[::-1])):
            if loose and verb[0] == "~" and word[1:] == "하" and other[0] == word[0]:
                return True
        # an l at the end of a stem comes and goes: 만든다, 만들고
        short, long = sorted(("".join(_open(ch) if _final(ch) == 8 else ch for ch in _ENDING.sub(
            "", w) or w) for w in stems), key=len)
        return short == long or long.startswith((short + "아", short + "어"))
    short, long = sorted(stems, key=len)
    if len(short) >= 2 and long.startswith(short):
        return True
    cut = [_ENDING.sub("", w) for w in stems]
    return bool(cut[0]) and cut[0] == cut[1]


def _misses(text: str, other: str, loose: bool = False) -> bool:
    """Has `text` a content word that `other` does not say in any form, nor its translation?
    `loose`: another word for it (short/concise, 답변/응답) will do as well, and whose it is
    need not be said."""
    said = _keys(other)[1]
    for key in _keys(text)[1] - said:
        if (loose and key in OWNER) or any(_alike(key, x, loose) for x in said):
            continue
        if not any(loose or is_korean(x) != is_korean(key)
                   for x in glossary_index().get(key, ()) if x in said):
            return True
    return False


def _limited(terms: tuple) -> dict:
    """What "only" is said of: {관리자: its place} for 관리자만, 관리자뿐이다, 관리자밖에."""
    out = {}
    for n, t in enumerate(terms):
        m = None if t.value else re.fullmatch(
            r"(.+?)(?:(?:에서|에게|한테|에|으로|로|까지|부터)?만(?:이|은|을|의)?|"
            r"뿐(?:이다|입니다|이며|이고)?|밖에는?)",
            t.word + t.end if t.word.isascii() else t.word)
        if m or t.word == "only":
            out[m.group(1) if m else "only"] = n
    return out


def _gaps(a: list, b: list) -> list:
    """Where two lists differ: [(what, from, to, from, to), ...] (difflib)."""
    return [op for op in difflib.SequenceMatcher(None, a, b, False).get_opcodes() if op[0] != "equal"]


@functools.lru_cache(maxsize=20_000)
def _replaced(text: str, other: str, loose: bool = False) -> tuple:
    """What _misses cannot see, as it looks at the words of `text` one by one and not at
    fillers: `other` has another word in the place of one (is -> was, for us -> for them,
    한 달에 한 번 -> 두 번), a particle gives a shared word another role (민수가 -> 민수에게) or a
    shared value another limit (금요일까지 -> 금요일부터), or only one of them says "only".
    Returns the places of these words among the _terms of both, two empty sets for none.
    `loose`: "prefers X" and "is X" are the same."""
    both, out = (_terms(text), _terms(other)), (set(), set())
    values = {(t.key, t.end) for terms in both for t in terms if t.value}
    if [(t.value or t.key, t.end) for t in both[0]] == [(t.value or t.key, t.end) for t in both[1]] \
            and len({key for key, _ in values}) == len(values):      # only other values: no words
        return out
    likes = f"~{_PREFERS}"
    keys = [[f"~{_I}" if t.key in OWNER else likes if _PREFERRING.match(t.word) else t.key
             for t in terms] for terms in both]
    if is_korean(text) != is_korean(other):          # two languages: no places to compare
        come = {n for n, t in enumerate(both[1])
                if t.filler is None and not t.value and _misses(t.word, text, loose=True)}
        if come and likes in keys[0] and likes not in keys[1]:
            return {n for n, key in enumerate(keys[0]) if key == likes}, come
        return out
    count = [Counter(k) for k in keys]

    def odd(side, places, across):
        """The places on one side of a gap that the other side of it does not say."""
        there = {keys[1 - side][n] for n in across}
        for n in places:
            t, key = both[side][n], keys[side][n]
            if t.value or key in there or (loose and key == likes and f"~{_DOES}" in there):
                continue
            if t.filler == _ARTICLE:                 # a -> B; but "a", then "our", is nothing
                if any(re.fullmatch("[b-z]", both[1 - side][n].word) for n in across):
                    yield n
            elif t.filler is not None or (count[side][key] > count[1 - side][key] and (
                    count[1 - side][key] or _misses(t.word, (other, text)[side], loose))):
                yield n
    for what, i, j, k, n in _gaps(*keys):
        gone, come = list(odd(0, range(i, j), range(k, n))), list(odd(1, range(k, n), range(i, j)))
        if what == "replace" and gone and come:
            out[0].update(gone)
            out[1].update(come)
    ends = {}
    for side, terms in enumerate(both):
        for n, t in enumerate(terms):
            if t.value or (t.end and not (loose and t.key in OWNER)):
                ends.setdefault(t.key, ([], []))[side].append((n, _role(t.end), t.end))
    turned = []
    for pair in ends.values():
        for (n, r, x), (k, q, y) in zip(*pair):
            if both[0][n].value and x != y:
                out[0].add(n)
                out[1].add(k)
            elif r and q:
                turned.append((n, k, (r, q)))
    for n, k, roles in turned:
        if set(roles) in _OTHER_ROLE or roles[0] != roles[1] and roles[::-1] in {
                r for _, _, r in turned}:
            out[0].add(n)
            out[1].add(k)
    only = [_limited(terms) for terms in both]                 # 관리자만 is not 관리자도
    for side in (0, 1):
        for what in only[side].keys() - only[1 - side].keys():
            out[side].add(only[side][what])
            out[1 - side].update(n for n, t in enumerate(both[1 - side]) if t.word.startswith(what))
    return out


def _orders(a: str, b: str) -> list:
    """The words and values two texts share, in the order of each."""
    keys = [dict.fromkeys(t.key for t in _terms(x) if t.filler is None) for x in (a, b)]
    return [[k for k in x if k in y] for x, y in (keys, keys[::-1])]


def _same_order(a: str, b: str, loose: bool = False) -> bool:
    """Do the words two texts share stand in the same order, or in one that says the same? In
    Korean the particle tells the role, so there one part may stand elsewhere, with its
    particles; `loose`: in English too. Not two words that changed places (민수는 앞, 지영은
    뒤), nor where a word is about the order (먼저, 보다, over, then)."""
    order = _orders(a, b)
    if order[0] == order[1]:
        return True
    if not (loose or (is_korean(a) and is_korean(b))) or _SEQUENCE.search(a) or _SEQUENCE.search(b):
        return False
    moved = {what: (order[0][i:j], order[1][k:n]) for what, i, j, k, n in _gaps(*order)}
    if len(_gaps(*order)) != 2 or set(moved) != {"delete", "insert"} \
            or moved["delete"][0] != moved["insert"][1]:
        return False
    ends = [{t.key: t.end for t in _terms(x)} for x in (a, b)]
    pairs = {(ends[0][k], ends[1][k]) for k in order[0] if ends[0][k] != ends[1][k]}
    return not any((y, x) in pairs or (x.strip("은는도") and y.strip("은는도")) for x, y in pairs)


def covers(keep: str, other: str, loose: bool = False, values: bool = True) -> bool:
    """Does `keep` say everything `other` says? Then it can stand for it. `loose`: also in
    other words (_misses). `values=False`: numbers and days that only `other` names are
    looked at elsewhere."""
    if same_spelling(keep, other):
        return True
    a, b = statement(keep), statement(other)
    if (_misses(other, keep, loose) or disagreement(keep, other) or _recoded(other, keep)
            or _recoded(keep, other) or any(_replaced(other, keep, loose))):
        return False
    if values and (b.numbers - a.numbers or b.names - a.names or b.days - a.days
                   or b.halves - a.halves):
        return False
    return _same_order(keep, other, loose)


def _same_topic(a: str, b: str) -> bool:
    """Does one of two texts share at least half of its content words with the other (whose it
    is apart)? Then the rest may be what changed; else they are about different things."""
    return any(side and 2 * sum(not _misses(w, other, loose=True) for w in side) >= len(side)
               for side, other in (([w for k, w in _words(x) if k not in OWNER], y)
                                   for x, y in ((a, b), (b, a))))


def _own_words(text: str, other: str, odd=()) -> list:
    """The words of `text`, as written, with something in them that `other` does not say; `odd`:
    the places of _terms to show in any case."""
    if same_spelling(text, other):
        return [w for w in _pieces(text) if w not in _pieces(other)]
    theirs, out, recoded = statement(other), [], _recoded(text, other)
    said = {w for _, w in _words(text)}
    missing = {w for w in said if _misses(w, other)}
    nth, at = Counter(), set()                   # {(word, how manieth of its kind)}
    for n, t in enumerate(_terms(text)):
        nth[t.word] += 1
        if n in odd:
            at.add((t.word, nth[t.word]))
    nth.clear()
    for word in _pieces(text):
        st, places = statement(word), []
        for token in tokenize(word):
            nth[token] += 1
            places.append((token, nth[token]))
        if (st.numbers - theirs.numbers or st.names - theirs.names or st.days - theirs.days
                or st.halves - theirs.halves or (st.negations and not theirs.negations)
                or any(st.units[n] != theirs.units.get(n, st.units[n]) for n in st.units)
                or any(st.sides[n] - theirs.sides.get(n, st.sides[n]) for n in st.sides)
                or any(_SPELLED.get(w, w) in missing for w in st.words) or at & set(places)
                or any(c in word for c in recoded)):
            out.append(word)
    return out


def difference(older: str, newer: str) -> str:
    """The words in which two texts differ, for the person who decides: '서울 → 도쿄'
    ('' when they have the same words in the same order)."""
    odd = _replaced(older, newer)
    gone, come = _own_words(older, newer, odd[0]), _own_words(newer, older, odd[1])
    limit = any(_terms(older)[n].value for n in odd[0])                  # 금요일까지 -> 금요일부터
    if limit or bool(gone) != bool(come) and (_recoded(older, newer) or _recoded(newer, older)):
        a, b = _pieces(older), _pieces(newer)        # the US -> our: also what stands in its place
        gaps = _gaps(a, b)
        gone = [w for m, w in enumerate(a) if w in gone or any(g[1] <= m < g[2] for g in gaps)]
        come = [w for m, w in enumerate(b) if w in come or any(g[3] <= m < g[4] for g in gaps)]
    if gone or come:
        return f"{' '.join(gone[:8]) or '(nothing)'} → {' '.join(come[:8]) or '(nothing)'}"
    same = _orders(older, newer)
    return "" if same[0] == same[1] else "the same words in another order"


def _when(d: dict) -> tuple:
    return d.get("updated") or d.get("created") or "", d["id"]


def may_replace(keep: dict, other: dict, **how) -> bool:
    """May `keep` take the place of `other` in a merge? It has to say all that `other` says
    (covers); a pinned one does not replace a newer memory for being pinned, only its
    misspelling."""
    if keep.get("pinned") and _when(other) > _when(keep):
        return same_spelling(keep["text"], other["text"])
    return covers(keep["text"], other["text"], **how)


def _differing(keep: dict, others: list) -> tuple:
    """({id: difference}, what to add to the summary) for the person who decides on a merge."""
    diffs = {d["id"]: difference(d["text"], keep["text"]) for d in others}
    diffs = {mid: x for mid, x in diffs.items() if x}
    shown = [f"{mid[:8]}: {x}" for mid, x in list(diffs.items())[:3]]
    return diffs, ("; differing words, replaced → kept: " + " | ".join(shown) if shown else "")


def duplicates(docs: list, dup_pairs: list) -> list:
    """dup_pairs: [(i, j, cosine)] at/above the duplicate threshold. Only memories of which
    the kept one says all the others say are called duplicates (see reworded)."""
    sims = {}
    for i, j, s in dup_pairs:
        if _active(docs[i]) and _active(docs[j]) and _same_scope(docs[i], docs[j]):
            sims[(min(i, j), max(i, j))] = s
    agreeing = {i for cl in cluster_by_pairs(list(sims))
                # else linked through a third copy: resolve_conflict asks
                if not disagreeing(docs[i]["text"] for i in cl) for i in cl}
    out = []
    for cl in _groups(docs, [pair for pair in sims if pair[0] in agreeing], values=False):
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
    """The near-identical pairs in which the newer one does not say all the older one says: a
    word was replaced (서울 → 도쿄), dropped or moved. That can be a change just as well as two
    facts, so it is asked, not merged; the same for preferences that are about the same
    thing. Several statements with one wording and another word each (the port of every
    service) are facts side by side: nothing is asked about them."""
    pairs, partners = [], {}
    for near, group in ((True, dup_pairs), (False, similar_preferences)):
        for i, j, s in group:
            older, newer = (d["text"] for d in _older_newer(docs[i], docs[j]))
            pref = both_preferences(docs[i], docs[j])
            if covers(newer, older, values=False) or (pref and covers(newer, older, loose=True)):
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
            {"cosine": round(s, 3), "reason": "the same wording with other words" if words else
             "same subject, disagreeing number/day/boolean",
             "older": older["id"], "newer": newer["id"], "differs": diff,
             **({"pinned": pinned} if pinned else {})},
            {"op": "supersede", "keep": newer["id"], "supersede": [older["id"]]},
            (f"same wording except {diff}{note}: if this changed, approve and the newer one "
             f"({newer['id'][:8]}) supersedes {older['id'][:8]}; if both are true, reject" if words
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
    dark mode" are as close as two wordings of one. The kept one must cover the others."""
    out = []
    pairs = [(i, j) for i, j, _ in _similar_preferences(docs, band_pairs, min_sim)]
    for cl in _groups(docs, pairs, apart, loose=True):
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


def _groups(docs: list, pairs: list, apart=(), **how) -> list:
    """The clusters of `pairs`, split where the survivor cannot stand in for a member, does
    not say all it says (may_replace) or must stay `apart` from it: the pinned or newest one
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
                        and (i == keep or may_replace(docs[keep], docs[i], **how)) \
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
