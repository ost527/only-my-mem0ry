"""Local relation memory: entity mentions + bounded multi-hop expansion. Pure.

Two kinds of edges, both grounded in memories (evidence):
  explicit   subject -predicate-> object recorded by the client with add_relation
             (the client is the brain); stored in the aux DB with the evidence
             memory ids and the hash of the text each was read from;
  mention    two entities mentioned by the same memory. Computed from the CURRENT
             texts every time the corpus is rebuilt, so an edited, deleted,
             superseded or out-of-scope memory can never keep an edge alive.

Entities found in a memory without any model: identifiers (chroma-main,
vault-sync, ~/.x/y paths, host:port, ENV_VARS, camelCase), configured project
names and aliases (mapped to the canonical project), and the names of entities
the client created explicitly (substring match, >= 4 chars).

Expansion is query-guided spreading activation: start at the entities named in
the question (or the scoped project); a memory that mentions an active entity
passes activation to the other entities it mentions, scaled by how relevant that
bridging memory is to the question; explicit relations pass it at full
strength. Hubs (entities mentioned by too many memories) are not traversed.
Only memories reached through at least one hop receive the relation prior.
"""
import re
import heapq

from mem0_text import norm_key

_IDENT = re.compile(r"[a-z0-9]+(?:[._/:\-][a-z0-9]+)+")
_CAMEL = re.compile(r"\b[a-z]+(?:[A-Z][a-z0-9]+)+\b|\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b")
_ENVVAR = re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b")
_DATE = re.compile(r"^\d{4}-\d{2}(-\d{2})?$")
_TIME = re.compile(r"^\d{1,2}:\d{2}(:\d{2})?$")
_NUMERIC = re.compile(r"^[\d._:/\-]+$")
# Capitalized proper nouns inside a sentence (Alembic, PostgreSQL, TipTap, Redis):
# typical entity names in developer notes. Sentence-initial words are skipped.
_PROPER = re.compile(r"\b[A-Z][a-z][A-Za-z0-9]+\b")
_PROPER_STOP = frozenset("""
the this that these those then there when where what which while after before during
decision lesson results result conclusion candidates download remote shared user commit
nobody follow follow-ups raw index latency three two one first second next last also
""".split())


def _noise(ident: str) -> bool:
    if len(ident) <= 3 or _DATE.match(ident) or _TIME.match(ident):
        return True
    if _NUMERIC.match(ident):            # decimals / versions / ranges; keep IPs
        return ident.count(".") < 3
    return False


def mention_surfaces(text: str, alias_map: dict, known: dict) -> dict:
    """{entity key: display name} for the entities mentioned by `text`.

    alias_map: norm key -> canonical project name (configured names + aliases)
    known:     norm key -> display name of explicit entities (matched by substring)
    """
    low = (text or "").lower()
    out = {}

    def put(key, name):
        if key and key not in out:
            out[key] = name

    def project(k):
        canon = alias_map[k]
        put(norm_key(canon), canon)

    for m in _IDENT.finditer(low):
        ident = m.group(0).strip("./:-_")
        if _noise(ident):
            continue
        k = norm_key(ident)
        if k in alias_map:
            project(k)
        else:
            put(k, ident)
        # a path or host:port also mentions its project-like components
        for part in re.split(r"[/:]", ident):
            if norm_key(part) in alias_map:
                project(norm_key(part))
    src = text or ""
    for rx in (_CAMEL, _ENVVAR):
        for m in rx.finditer(src):
            put(norm_key(m.group(0)), m.group(0))
    for m in _PROPER.finditer(src):
        before = src[:m.start()].rstrip()
        if not before or before[-1] in ".!?:;\n" or m.group(0).lower() in _PROPER_STOP:
            continue
        put(norm_key(m.group(0)), m.group(0))
    nlow = norm_key(low)
    for k in alias_map:
        if len(k) >= 4 and k in nlow:
            project(k)
    for k, name in known.items():
        if len(k) >= 4 and k in nlow:
            put(k, name)
    out.pop("", None)
    return out


def mention_keys(text: str, alias_map: dict, known: dict) -> set:
    """Entity keys mentioned by `text` (see mention_surfaces)."""
    return set(mention_surfaces(text, alias_map, known))


def entity_keys_in_query(query: str, alias_map: dict, known_keys) -> set:
    """Entities named in a question: identifiers in it plus any known entity /
    project / alias whose key occurs in it."""
    found = mention_keys(query, alias_map, {k: k for k in known_keys})
    return found


def spread(start: set, mem_entities: list, ent_mems: dict, visible: set, base: dict,
           explicit: dict, depth: int = 2, decay: float = 0.6, gate: float = 1.0,
           hubs=frozenset(), fanout: int = 10, visible_explicit=None, names=None,
           frontier_max: int = 24, ent_per_mem: int = 12, offer_df_max: int = 30) -> dict:
    """Multi-hop expansion. Returns {memory index: (activation, via)} for memories
    reached through >= 1 hop (activation in (0, 1]).

    mem_entities[i]  entity keys mentioned by memory i
    ent_mems[e]      memory indices mentioning entity e
    visible          memory indices allowed as bridges/evidence (scope, status, time)
    base[i]          query evidence score of memory i (bridges pass activation
                     proportionally to min(1, base/gate))
    explicit[e]      [(other entity, predicate, [evidence memory indices])] (both
                     directions already included by the caller)
    visible_explicit evidence allowed for explicit relations (defaults to `visible`)

    Bounded on purpose: real notes mention dozens of identifiers each, and an
    unbounded walk reached ~every memory of a 2k-memory store in ~0.2-0.8 s. Per
    hop only the `fanout` most relevant bridges of an entity, the `ent_per_mem`
    rarest entities of a bridge and the `frontier_max` strongest entities go on;
    an entity points at its memories only if it is specific (<= offer_df_max).
    """
    vis_x = visible if visible_explicit is None else visible_explicit
    reached = {}
    seen = set(start)
    frontier = {e: (1.0, e, frozenset()) for e in start}
    name = names or {}

    def df(e):
        return len(ent_mems.get(e, ()))

    def _offer(i, a, via):
        if a > reached.get(i, (0.0, ""))[0]:
            reached[i] = (a, via)

    for _hop in range(max(0, depth)):
        nxt = {}
        for e, (a, path, _src) in frontier.items():
            cands = [i for i in ent_mems.get(e, ()) if i in visible and base.get(i, 0.0) > 0]
            for i in heapq.nlargest(fanout, cands, key=lambda i: (base[i], -i)):
                g = min(1.0, base[i] / gate) if gate > 0 else 0.0
                ents = sorted((x for x in mem_entities[i] if x not in seen and x not in hubs),
                              key=lambda x: (df(x), x))[:ent_per_mem]
                for e2 in ents:
                    a2 = a * decay * g
                    prev = nxt.get(e2)
                    if prev is None or a2 > prev[0]:
                        nxt[e2] = (a2, f"{path} ~ {name.get(e2, e2)}", frozenset({i}))
                    elif abs(a2 - prev[0]) < 1e-12:
                        nxt[e2] = (prev[0], prev[1], prev[2] | {i})
            for e2, predicate, evidence in explicit.get(e, ()):
                ev = [i for i in evidence if i in vis_x]
                if not ev:
                    continue
                for i in ev:
                    _offer(i, a * decay, f"{path} -{predicate}-> {name.get(e2, e2)}")
                if e2 in seen:
                    continue
                a2 = a * decay
                if a2 > nxt.get(e2, (0.0, "", frozenset()))[0]:
                    nxt[e2] = (a2, f"{path} -{predicate}-> {name.get(e2, e2)}", frozenset())
        if len(nxt) > frontier_max:
            nxt = dict(heapq.nlargest(frontier_max, nxt.items(),
                                      key=lambda kv: (kv[1][0], kv[0])))
        for e2, (a2, via, bridged_by) in nxt.items():
            if df(e2) > offer_df_max:
                continue                    # too generic to point at specific evidence
            for i in ent_mems.get(e2, ()):
                # a memory is not "reached" through an entity it activated itself
                if i in visible and i not in bridged_by:
                    _offer(i, a2, via)
        seen |= set(nxt)
        frontier = nxt
        if not frontier:
            break
    return reached


def hubs_of(ent_mems: dict, n_docs: int, share: float = 0.08, floor: int = 25) -> set:
    limit = max(floor, int(share * n_docs))
    return {e for e, mems in ent_mems.items() if len(mems) > limit}
