"""Recall v2 ranking core. Pure stdlib (no numpy, no model), unit-testable.

The server computes dense cosine similarities (it owns the embedder) and hands
them in as plain lists; everything else -- lexical scoring, normalization,
fusion, relevance gating, priors and de-duplication -- lives here.

Signals per candidate memory:
  dense  z = robust z-score of its cosine vs. ALL of the user's memories for this
         query (median / MAD). A relevant memory stands out from the crowd; with
         the e5 embedder raw cosines are high and tight (median ~0.8), so a raw
         threshold means nothing while "how far above the crowd" does.
  lex    concept BM25 (each query concept counts once, through its best
         alternative: stem, glossary translation, Hangul bigram, identifier part)
  cov    idf-weighted share of the query's content concepts the memory contains;
         a concept that occurs nowhere in the store weighs as much as the rarest
         term, so "CDN" asked of a store without any CDN note keeps coverage low.

fused = W_DENSE * max(z, 0) / Z_SCALE + W_COV * cov + W_LEX * lex / max(lex)
        + priors (project, layer/event, feedback, relations)

A candidate is RELEVANT when the evidence is strong on its own (dense outlier,
or most of the rare content concepts present) or the fused score clears F_GATE.
Feedback and relation priors can reorder relevant candidates but never make an
irrelevant one relevant: the gate looks at query evidence only.
"""
import math
from collections import Counter
import os


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# Tunables (env-overridable for experiments; defaults chosen on the dev split of
# bench/recall_dataset.py and then checked on the held-out test split).
W_DENSE = _env_float("MEM0_W_DENSE", 1.0)
W_COV = _env_float("MEM0_W_COV", 0.8)
W_LEX = _env_float("MEM0_W_LEX", 0.4)
Z_SCALE = 4.0
Z_GATE = _env_float("MEM0_Z_GATE", 3.0)
COV_GATE = _env_float("MEM0_COV_GATE", 0.55)
# The gate score uses ABSOLUTE evidence only: dense z and idf coverage. The
# relative lexical term (lex / max lex) helps ordering but always gives the best
# lexical match of ANY query a bonus, so it must not decide relevance.
F_GATE = _env_float("MEM0_F_GATE", 0.6)
LENIENT_F_GATE = _env_float("MEM0_LENIENT_F_GATE", 0.45)
# A memory sharing NO content concept with the question passes only as a strong
# dense outlier: with e5, any short Korean note is fairly close to any short
# Korean question, which is how "birthday?" used to surface reply preferences.
Z_DENSE_ONLY = _env_float("MEM0_Z_DENSE_ONLY", 3.5)
# Below this many memories the crowd statistics behind z are meaningless: the
# strict gate then trusts coverage or a raw cosine floor (tuned for the default
# e5 embedder), and the lenient one does not reject at all.
MIN_GATE_DOCS = int(_env_float("MEM0_MIN_GATE_DOCS", 20))
RAW_COS_GATE = _env_float("MEM0_RAW_COS_GATE", 0.86)

BM25_K1 = 1.5
BM25_B = 0.75


class LexicalIndex:
    """Inverted index over token lists (one per document); documents can be
    appended (`add`) so a new memory does not force a rebuild."""

    def __init__(self, docs_tokens: list):
        self.N = 0
        self.dl = []
        self._total = 0
        self.postings = {}
        for toks in docs_tokens:
            self.add(toks)

    @property
    def avgdl(self) -> float:
        return (self._total / self.N) if self.N else 0.0

    def add(self, toks: list) -> int:
        """Append one document; returns its index."""
        i = self.N
        post = self.postings
        for t, c in Counter(toks).items():
            lst = post.get(t)
            if lst is None:
                post[t] = [(i, c)]
            else:
                lst.append((i, c))
        self.dl.append(len(toks))
        self._total += len(toks)
        self.N += 1
        return i

    def df(self, t: str) -> int:
        return len(self.postings.get(t, ()))

    def idf(self, t: str) -> float:
        n = self.df(t)
        return math.log(1 + (self.N - n + 0.5) / (n + 0.5))

    def max_idf(self) -> float:
        return math.log(1 + (self.N + 0.5) / 0.5) if self.N else 0.0

    def score(self, concepts: list, allowed=None) -> tuple:
        """Concept-level BM25 + coverage.

        Returns (lex, cov, hits): dicts doc_index -> lexical score, -> coverage in
        [0, 1], -> list of matched concept surfaces. Only docs with at least one
        match appear. `allowed` (a set of doc indices) restricts the scan."""
        lex, hits, matched_mass = {}, {}, {}
        total_mass = 0.0
        for c in concepts:
            best_idf = 0.0
            per_doc = {}
            for alt, aw in c.alts.items():
                plist = self.postings.get(alt)
                if not plist:
                    continue
                idf = self.idf(alt)
                best_idf = max(best_idf, idf * aw)
                for i, tf in plist:
                    if allowed is not None and i not in allowed:
                        continue
                    dl = self.dl[i]
                    denom = tf + BM25_K1 * (1 - BM25_B + BM25_B * dl / self.avgdl) if self.avgdl \
                        else tf + BM25_K1
                    s = aw * idf * tf * (BM25_K1 + 1) / denom
                    if s > per_doc.get(i, 0.0):
                        per_doc[i] = s
            # a concept present nowhere weighs like the rarest possible term
            c_idf = best_idf if best_idf > 0 else self.max_idf()
            mass = getattr(c, "cov_weight", c.weight) * c_idf
            total_mass += mass
            for i, s in per_doc.items():
                lex[i] = lex.get(i, 0.0) + c.weight * s
                matched_mass[i] = matched_mass.get(i, 0.0) + mass
                hits.setdefault(i, []).append(c.surface)
        cov = {i: (m / total_mass if total_mass > 0 else 0.0) for i, m in matched_mass.items()}
        return lex, cov, hits


def robust_stats(values: list) -> tuple:
    """(median, sigma) with sigma = 1.4826 * MAD, floored so a degenerate corpus
    (all equal) cannot blow up the z-scores."""
    if not values:
        return 0.0, 1.0
    s = sorted(values)
    n = len(s)
    med = s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2])
    dev = sorted(abs(v - med) for v in s)
    mad = dev[n // 2] if n % 2 else 0.5 * (dev[n // 2 - 1] + dev[n // 2])
    return med, max(1.4826 * mad, 0.01)


def fuse(cands: list, dense: list, lex: dict, cov: dict, priors: dict, stats: tuple) -> list:
    """Score candidate doc indices. `dense` is the cosine list over the WHOLE
    corpus (indexable by doc index); stats = robust_stats(dense). Returns dicts
    sorted by fused score: {idx, score, z, cov, lex, prior}."""
    med, sigma = stats
    lmax = max((lex.get(i, 0.0) for i in cands), default=0.0) or 1.0
    out = []
    for i in cands:
        z = (dense[i] - med) / sigma if dense else 0.0
        c = cov.get(i, 0.0)
        lx = lex.get(i, 0.0)
        gate = W_DENSE * max(z, 0.0) / Z_SCALE + W_COV * c
        base = gate + W_LEX * lx / lmax
        pr = priors.get(i, 0.0)
        out.append({"idx": i, "score": base + pr, "base": base, "gate": gate, "z": z,
                    "cov": c, "lex": lx, "prior": pr})
    out.sort(key=lambda d: (-d["score"], d["idx"]))
    return out


def is_relevant(c: dict, lenient: bool = False) -> bool:
    """Query-evidence gate (priors and relative lexical score excluded on purpose)."""
    z, cov, g = c["z"], c["cov"], c["gate"]
    if lenient:
        if cov >= 0.34 or (cov > 0 and (g >= LENIENT_F_GATE or z >= Z_GATE - 1.0)):
            return True
        return z >= Z_DENSE_ONLY - 0.5
    if cov >= COV_GATE or (cov > 0 and (g >= F_GATE or z >= Z_GATE)):
        return True
    return z >= Z_DENSE_ONLY


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _said(d: dict) -> str:
    """The text of a ranked memory without the period that ends it. Nothing else is left
    out: letter case, spacing and marks can belong to a name or a value."""
    text = d.get("text", "").strip()
    return text[:-1] if text.endswith(".") and text[-2:-1].isalnum() else text


def dedup(ranked: list, token_sets: dict, cos_fn=None, cos_min: float = 0.97,
          jac_min: float = 0.9, about=None) -> tuple:
    """Fold copies into the better-ranked one. `token_sets` maps idx -> set of
    tokens; `cos_fn(i, j)` optionally gives the embedding cosine. Both only find
    similar memories: one is dropped when it also has the same text and, if
    `about(i)` tells what a memory applies to, applies to the same, so nothing it
    says is lost. Returns (kept, dups) where dups maps kept idx -> [dropped idx]."""
    kept, dups = [], {}
    for c in ranked:
        i = c["idx"]
        twin = None
        for k in kept:
            j = k["idx"]
            a, b = token_sets.get(i, set()), token_sets.get(j, set())
            if jaccard(a, b) >= jac_min or (
                    cos_fn is not None and cos_fn(i, j) >= cos_min):
                # "every Monday" and "every Tuesday", 켜져 and 꺼져, or a path in another letter
                # case are this similar too, and the better-ranked one may be the outdated
                # one: keep both.
                if _said(c) != _said(k) or (about is not None and about(i) != about(j)):
                    continue
                twin = j
                break
        if twin is None:
            kept.append(c)
        else:
            dups.setdefault(twin, []).append(i)
    return kept, dups


# ---- priors ------------------------------------------------------------------------

P_PROJECT = _env_float("MEM0_P_PROJECT", 0.25)      # memory belongs to the hinted project
P_OTHER_PROJECT = _env_float("MEM0_P_OTHER_PROJECT", -0.5)  # tagged for a different one
P_SHARED = _env_float("MEM0_P_SHARED", -0.15)       # shared/untagged under a project scope
P_EPISODIC = _env_float("MEM0_P_EPISODIC", -0.15)   # run log / event, question not about one
P_EVENT = _env_float("MEM0_P_EVENT", 0.15)          # event question, episodic memory
P_FEEDBACK_MAX = _env_float("MEM0_P_FEEDBACK_MAX", 0.4)
P_GRAPH_MAX = _env_float("MEM0_P_GRAPH_MAX", 0.35)


def layer_prior(layer: str, event_query: bool) -> float:
    if layer != "episodic":
        return 0.0
    return P_EVENT if event_query else P_EPISODIC


def clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x
