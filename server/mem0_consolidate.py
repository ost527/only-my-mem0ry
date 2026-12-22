"""Memory consolidation: analysis that PROPOSES clean-ups. Pure, deterministic.

Nothing here changes a memory. Each analyzer returns proposals with the evidence
that triggered them; the server stores them as `pending`, and only an explicit
review_consolidation(approve) applies one -- through the same non-destructive
primitives the tools use (supersede, status, layer, alias config), with the
prior state logged so it can be reverted. Pins are never changed, nothing is
deleted.

Kinds:
  merge_duplicates    near-identical memories -> keep one, supersede the rest
  resolve_conflict    same subject, disagreeing number/day/boolean -> newer
                      supersedes older (the client must confirm which is right)
  merge_preferences   the same preference stated repeatedly -> keep the newest
  retire_expired      a working memory past its validity -> retire it
  reclassify_episodic a one-off run log stored as a plain fact -> layer episodic
  project_alias       a rename statement ("X renamed to Y") -> alias in projects.json
  correction          (created by memory_feedback) add the corrected fact,
                      superseding the wrong one
When only one of two near-identical memories names a number or weekday, neither merge
replaces one by the other: both stay.
"""
import re
import hashlib

from mem0_retrieval import _DAYS, is_conflict_pair, cluster_by_pairs, tokenize
from mem0_text import norm_key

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


def disagreeing(texts) -> bool:
    """True when two of `texts` disagree on a number, day, boolean or negation
    (is_conflict_pair). Such memories are never merged as duplicates, even when a
    third copy links them into one group: the merge would hide one of the values."""
    texts = list(texts)
    return any(is_conflict_pair(a, b) for n, a in enumerate(texts) for b in texts[n + 1:])


_DAY_NAMES = (*_DAYS, *(day + "요일" for day in "월화수목금토일"))


def named_values(text: str) -> tuple:
    """The numbers (words with a digit: 30, 30m, v1) and the weekdays a memory names."""
    low = (text or "").lower()
    return ({t for t in tokenize(low) if any(ch.isdigit() for ch in t)},
            {day for day in _DAY_NAMES if day in low})


def loses_value(keep: tuple, other: tuple) -> bool:
    """True when `other` names a number or weekday that `keep` leaves out and does not
    replace by another one (named_values of each): a merge into `keep` would lose it."""
    return any(a < b for a, b in zip(keep, other))


def duplicates(docs: list, dup_pairs: list) -> list:
    """dup_pairs: [(i, j, cosine)] at/above the duplicate threshold."""
    sims = {}
    for i, j, s in dup_pairs:
        if _active(docs[i]) and _active(docs[j]) and _same_scope(docs[i], docs[j]):
            sims[(min(i, j), max(i, j))] = s
    out = []
    for cl in cluster_by_pairs(list(sims)):
        group = [docs[i] for i in cl]
        pinned = [d for d in group if d.get("pinned")]
        if len(pinned) > 1:
            continue                       # two pinned twins: a human decision
        if disagreeing(d["text"] for d in group):
            continue                       # linked through a third copy: resolve_conflict asks
        keep = pinned[0] if pinned else _newest(group)
        others = [d for d in group if d["id"] != keep["id"]]
        pair_ev = [{"a": docs[i]["id"], "b": docs[j]["id"], "cosine": round(s, 3)}
                   for (i, j), s in sims.items() if i in cl and j in cl]
        out.append(_proposal(
            "merge_duplicates", group,
            {"pairs": pair_ev, "reason": "near-identical text (cosine >= threshold)"},
            {"op": "supersede", "keep": keep["id"], "supersede": [d["id"] for d in others]},
            f"{len(group)} near-duplicates; keep {keep['id'][:8]} "
            f"({'pinned' if keep.get('pinned') else 'newest'}), supersede the others"))
    return out


def conflicts(docs: list, band_pairs: list) -> list:
    out = []
    for i, j, s in band_pairs:
        a, b = docs[i], docs[j]
        if not (_active(a) and _active(b) and _same_scope(a, b)) or \
                not is_conflict_pair(a["text"], b["text"]):
            continue
        older, newer = sorted((a, b), key=lambda d: (d.get("created") or "", d["id"]))
        if older.get("pinned") or not stands_in(newer, older):
            continue
        out.append(_proposal(
            "resolve_conflict", [older, newer],
            {"cosine": round(s, 3), "reason": "same subject, disagreeing number/day/boolean",
             "older": older["id"], "newer": newer["id"]},
            {"op": "supersede", "keep": newer["id"], "supersede": [older["id"]]},
            f"possible contradiction; if the newer one ({newer['id'][:8]}) is right, it "
            f"supersedes {older['id'][:8]} -- confirm before approving"))
    return out


_PREF_CUE = re.compile(r"선호|좋아|싫어|원한다|바란다|prefer|likes?\b|dislikes?\b|wants?\b", re.I)


def preferences(docs: list, band_pairs: list, min_sim: float, apart=()) -> list:
    pairs = []
    for i, j, s in band_pairs:
        a, b = docs[i], docs[j]
        if s < min_sim or not (_active(a) and _active(b) and _same_scope(a, b)):
            continue
        is_pref = all(d.get("type") == "preference" or _PREF_CUE.search(d["text"]) for d in (a, b))
        if is_pref:
            pairs.append((i, j))
    out = []
    for cl in _groups(docs, pairs, apart):
        group = [docs[i] for i in cl]
        if sum(1 for d in group if d.get("pinned")) > 1:
            continue
        pinned = [d for d in group if d.get("pinned")]
        keep = pinned[0] if pinned else _newest(group)
        out.append(_proposal(
            "merge_preferences", group,
            {"reason": "the same preference recorded more than once",
             "texts": {d["id"]: d["text"][:160] for d in group}},
            {"op": "supersede", "keep": keep["id"],
             "supersede": [d["id"] for d in group if d["id"] != keep["id"]],
             "merged_text_allowed": True},
            f"{len(group)} statements of one preference; keep {keep['id'][:8]} (optionally "
            f"with merged_text), supersede the rest"))
    return out


def _groups(docs: list, pairs: list, apart=()) -> list:
    """The clusters of `pairs`, split where the survivor cannot stand in for a member or
    must stay `apart` from it: the pinned or newest one takes the members it can, reaching
    further only through those; then the next one left does the same. So a survivor that
    ends first does not cost the others their proposal."""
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
                        and (min(i, keep), max(i, keep)) not in apart:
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
    """configured: canonical project -> set of aliases already in projects.json."""
    edges, evidence = {}, {}
    for d in docs:
        if not _active(d):
            continue
        for old, new in rename_pairs(d["text"]):
            edges[old] = new
            evidence.setdefault((old, new), []).append(d)

    def final(name, hops=0):
        return final(edges[name], hops + 1) if name in edges and hops < 10 else name

    groups = {}
    for old in edges:
        groups.setdefault(final(old), set()).add(old)
    out = []
    known = {norm_key(a) for als in configured.values() for a in als} | {
        norm_key(p) for p in configured}
    for canon, olds in sorted(groups.items()):
        new_aliases = sorted(o for o in olds if norm_key(o) not in known)
        if not new_aliases:
            continue
        ev_docs, seen = [], set()
        for (old, new), ds in evidence.items():
            if old in olds:
                for d in ds:
                    if d["id"] not in seen:
                        seen.add(d["id"])
                        ev_docs.append(d)
        out.append(_proposal(
            "project_alias", ev_docs,
            {"reason": "rename statement(s) found", "renames": sorted(
                f"{o} -> {edges[o]}" for o in olds)},
            {"op": "add_aliases", "project": canon, "aliases": new_aliases},
            f"treat {', '.join(new_aliases)} as former name(s) of {canon} "
            f"(adds aliases to projects.json; memories are not retagged)"))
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
        out += conflicts(docs, band_pairs)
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
