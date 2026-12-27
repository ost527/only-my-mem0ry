#!/usr/bin/env python3
"""
only-my-mem0ry — a local Mem0 MCP server: mem0 storage + the CALLING AGENT as the intelligence.

mem0's headline value is "smart memory": extract facts from text, then
automatically ADD / UPDATE / DELETE related memories (dedup, conflict
resolution, merge). That normally needs an LLM. This server has **no LLM** and
needs **no API key and no local model**: the MCP client driving these tools is
*already* a capable LLM, so IT performs that reasoning and calls the primitives
below. Embeddings + storage stay local (sentence-transformers + Chroma).

Intended workflow (the agent performs it; encoded in the tool descriptions):
  1. Extract atomic facts from the user's text (one clear fact per memory).
  2. For each fact, `search_memories` to find related / duplicate / contradicting ones.
  3. Reconcile:
       - new info            -> add_memory
       - refines/merges one  -> update_memory(id, merged_text)
       - outdated/contradicted -> delete_memory(id)
`add_memory` also returns nearby existing memories so step 3 is easy even if you
skip the explicit search.

Env vars (all optional):
  MEM0_EMBEDDER_MODEL    HF sentence-transformers model (default: intfloat/multilingual-e5-small)
  MEM0_EMBEDDER_DIMS     embedding dims (default: 384)
  MEM0_CHROMA_PATH       Chroma persist dir (default: ~/.only-my-mem0ry/chroma)
  MEM0_COLLECTION        collection name (default: mem0)
  MEM0_DEFAULT_USER      default user_id (default: developer_workspace)
  MEM0_RELATED_TOPK      how many nearest existing memories add_memory surfaces for
                         reconciliation (default: 3)
  MEM0_SEARCH_TOPK       how many results search_memories returns (default: 10)
  MEM0_CORE_BUDGET       max total chars of pinned (core) memories (default: 4000)
  MEM0_CORE_FILE         always-on core file mirror (default: <store parent>/CORE_MEMORY.md)
  MEM0_META_FILE         pin/usage-stats sidecar (default: <store parent>/memory_meta.json)
  MEM0_MCP_TRANSPORT     'stdio' (default) or 'http'
  MEM0_MCP_HOST          http host (default: 127.0.0.1)
  MEM0_MCP_PORT          http port (default: 8765)
  MEM0_IDLE_TIMEOUT      seconds of no MCP activity before the HTTP backend exits
                         to free RAM (default: 600; 0 disables). The per-client
                         stdio proxy keeps it warm while a client is open.

Recall v2 (see docs/recall-v2.ko.md for the full list and defaults):
  MEM0_RECALL_PIPELINE   'v2' (default) or 'legacy' (exact pre-v2 search ranking)
  MEM0_RECALL_BUDGET     default token_budget of recall_context (default: 1200)
  MEM0_PROJECTS_FILE     project aliases / shared tags (default: <store parent>/projects.json)
  MEM0_AUX_DB            feedback / proposals / relations DB (default: <store parent>/memory_aux.sqlite3)
  MEM0_RERANKER          optional local reranker: '' (off, default) or 'bge-m3'
  MEM0_TELEMETRY         mem0's anonymous usage telemetry; forced OFF unless set to True
  MEM0_HISTORY_DB        mem0's own history DB (default: <store parent>/mem0_history.db)
"""
import os
import re
import math
import atexit
import hashlib
import time
import json
import datetime
import functools
import signal
import errno
import asyncio
import logging
import threading
from contextlib import asynccontextmanager

from mem0_store import private_umask
if __name__ == "__main__":
    private_umask()          # before any import below creates a file

# mem0 ships anonymous PostHog telemetry ON by default; this server is local-only,
# so it is off unless the operator explicitly opts in. Must precede the mem0 import.
os.environ.setdefault("MEM0_TELEMETRY", "False")
# FastMCP's start banner checks PyPI for updates; a local backend has no use for it.
os.environ.setdefault("FASTMCP_CHECK_FOR_UPDATES", "off")
# A cached embedder needs no Hub lookups: offline for this process unless the
# operator chose otherwise (see mem0_startup). Must precede the ML imports.
from mem0_startup import offline_default, embedder_failed, cache_repair_hint  # noqa: E402
_OFFLINE_MODE = offline_default(os.environ.get("MEM0_EMBEDDER_MODEL",
                                               "intfloat/multilingual-e5-small"))

from fastmcp import FastMCP  # noqa: E402
from fastmcp.server.middleware import Middleware  # noqa: E402
from fastmcp.tools import ToolResult  # noqa: E402
from mem0 import Memory  # noqa: E402

from mem0_instructions import instructions_for  # noqa: E402
from mem0_store import (  # noqa: E402
    expand as _expand,
    atomic_write,
    acquire_single_writer_lock,
    SingleWriterLockError,
    load_meta,
    save_meta,
    empty_meta,
    StateUnreadable,
    StateWriteError,
    make_private_dir,
    interrupted_migration,
    journal_path,
    write_journal,
    read_journal,
    clear_journal,
    settle_journal,
    push_history,
    forget_memory,
    apply_labels,
    content_hash,
    render_core_file,
    core_until,
    core_used,
    normalize_tags,
    normalize_type,
    MEMORY_TYPES,
    normalize_origin,
    PROVENANCE_ORIGINS,
    normalize_confidence,
    CONFIDENCE_LEVELS,
    CONFIDENCE_RANK,
    normalize_status,
    MEMORY_STATUSES,
    DEFAULT_SEARCH_STATUSES,
    status_of,
    record_supersede,
    change_status,
    relations_of,
    parse_date,
    date_of,
)
from mem0_retrieval import (  # noqa: E402
    bm25_rank, rrf_merge, fuse_rescue, cluster_by_pairs, rerank_with_bias, is_conflict_pair,
)
from mem0_text import (  # noqa: E402
    doc_tokens, doc_words, analyze_query, norm_key, glossary_index, load_user_glossary,
    concept_keys, translit_map, is_korean,
)
import mem0_recall as recall  # noqa: E402
from mem0_budget import estimate_tokens, ESTIMATOR, extract_evidence  # noqa: E402
from mem0_lifecycle import (  # noqa: E402
    MEMORY_LAYERS, SETTABLE_LAYERS, normalize_layer, effective_layer, normalize_when,
    check_validity, query_window, interval, overlaps, in_gap, links_of, not_current, state_mark,
    replacers_of, cannot_replace, bring_back, local_day, local_iso, moment, iso as _iso_dt, parse_when,
)
from mem0_projects import (  # noqa: E402
    Projects, with_aliases, scope_class, names_project, DEFAULT_SHARED_TAGS,
)
from mem0_aux import (  # noqa: E402
    open_aux, FEEDBACK_SIGNALS, DUPLICATE_VALIDITY_MISMATCH, APART_IN_TIME, WITHDRAWN,
    MEMBER_CHANGED,
)
from mem0_graph import mention_keys, mention_surfaces, spread, hubs_of  # noqa: E402
from mem0_rerank import Reranker  # noqa: E402
from mem0_consolidate import (  # noqa: E402
    text_hash as _thash, analyze as _consolidation_analyze, proposal_id as _proposal_id,
    expired_working as _expired_working, duplicates as _duplicates, disagreeing as _disagreeing,
    named_values as _named_values, loses_value as _loses_value, difference as _difference,
    same_statement as _same_statement, both_preferences as _both_preferences,
    stands_in as _stands_in, joined_labels as _joined_labels, HOLD_TOGETHER as _HOLD_TOGETHER,
)
import mem0_schemas as schemas  # noqa: E402

logger = logging.getLogger("mem0-mcp")


CHROMA_PATH = _expand(os.environ.get("MEM0_CHROMA_PATH", "~/.only-my-mem0ry/chroma"))
make_private_dir(CHROMA_PATH)

# Single Chroma writer, enforced at the OS level. The in-process _store_lock only
# serializes calls WITHIN this backend; it cannot protect against a *second*
# backend process (or an offline tool) opening the same store (the worst
# corruption/data-loss vector). An advisory file lock (fcntl.flock) on a lockfile
# inside the store dir closes that gap: a second writer simply refuses to start.
# The acquire/retry/truncate logic is shared in mem0_store so the backend and the
# offline tools (migrate_*/ingest_file) enforce the exact same lock.
_single_writer_fh = None  # held open for the process lifetime; OS frees it on exit


def _acquire_single_writer_lock(retry_seconds: float = 10.0) -> None:
    """Acquire the store's exclusive single-writer lock BEFORE Chroma is opened so
    a second backend can never open the same store concurrently. On contention we
    retry briefly to ride out the restart race where an old backend is still
    exiting (launchd KeepAlive=false won't relaunch us, but the proxy re-kickstarts
    on the next call); if still locked, we log and exit rather than become a second
    writer. The fd is held for the whole process; the OS releases it on exit."""
    global _single_writer_fh
    try:
        _single_writer_fh = acquire_single_writer_lock(CHROMA_PATH, retry_seconds)
    except SingleWriterLockError:
        logger.error(
            "another mem0 backend already holds the writer lock on %s; "
            "refusing to start a second Chroma writer", CHROMA_PATH,
        )
        raise SystemExit(1)
    logger.info("acquired single-writer lock on %s (pid %d)", CHROMA_PATH, os.getpid())


DEFAULT_USER = os.environ.get("MEM0_DEFAULT_USER", "developer_workspace").strip() or "developer_workspace"


def _user_id(value="") -> str:
    """The one spelling used for a user at every store, cache and query boundary."""
    return str(value or DEFAULT_USER).strip()


# How many nearest existing memories add_memory surfaces for reconciliation.
RELATED_TOPK = max(0, int(os.environ.get("MEM0_RELATED_TOPK", "3")))

# Idle auto-shutdown: the HTTP backend exits after this many seconds with no MCP
# activity, so RAM is freed once every client (proxy) has disconnected. The
# per-client stdio proxy keeps it warm while a client is open. 0 disables.
IDLE_TIMEOUT = float(os.environ.get("MEM0_IDLE_TIMEOUT", "600"))
_idle_enabled = False           # set True for the HTTP backend in __main__
_last_activity = time.monotonic()
_active_calls = 0


def _touch() -> None:
    global _last_activity
    _last_activity = time.monotonic()


class _ActivityMiddleware(Middleware):
    """Refresh the activity timestamp on every incoming MCP message -- on both
    arrival and completion, so a long-running operation can't let the idle timer
    expire while it is still in flight."""
    async def __call__(self, context, call_next):
        global _active_calls
        _active_calls += 1
        _touch()
        try:
            return await call_next(context)
        finally:
            _touch()
            _active_calls -= 1


async def _idle_watchdog() -> None:
    interval = min(30.0, max(5.0, IDLE_TIMEOUT / 4))
    while True:
        await asyncio.sleep(interval)
        if time.monotonic() - _last_activity <= IDLE_TIMEOUT or _active_calls:
            continue
        # Data-loss safety: never *start* idle-exit while a store operation is in
        # flight. A non-blocking acquire that fails means a tool holds the lock
        # (mid read/write), so defer shutdown to the next cycle rather than risk
        # interrupting it. (uvicorn's SIGTERM path also drains in-flight requests,
        # so this is belt-and-suspenders.)
        if not _store_lock.acquire(blocking=False):
            continue
        _store_lock.release()
        # Graceful shutdown; launchd won't relaunch (KeepAlive=false).
        signal.raise_signal(signal.SIGTERM)
        return


# The process owns the store writer lock. Serialize due checks across overlapping
# lifespans too, without holding a SQLite transaction during the analysis.
_schedule_lock = threading.Lock()


def _analysis_interval():
    try:
        minutes = int(os.environ.get("MEM0_CONSOLIDATE_MINUTES", "0"))
        if 0 <= minutes <= 525600:
            return minutes * 60
    except ValueError:
        pass
    logger.warning("Invalid MEM0_CONSOLIDATE_MINUTES (0..525600), scheduling disabled")
    return 0


def _analysis_tick(period):
    with _schedule_lock:
        aux, error = _aux_or_error(retry=True)
        if error:
            raise RuntimeError(error)
        last = aux.last_analysis(DEFAULT_USER)
        if last is not None and time.time() < last + period:
            return
        data = propose_consolidation(user_id=DEFAULT_USER).structured_content
        if "pending" not in data:
            raise RuntimeError(data["message"])
        aux.finish_analysis(DEFAULT_USER, time.time())
        logger.info("Scheduled consolidation: %s, skipped=%s", data["message"],
                    data.get("not_analyzed", []))


def _analysis_loop(stop, period):
    while not stop.is_set():
        try:
            _analysis_tick(period)
        except Exception:
            logger.exception("Scheduled consolidation failed")
        stop.wait(60)


@asynccontextmanager
async def _lifespan(server):
    task = None
    period = _analysis_interval()
    if period:
        stop = threading.Event()
        worker = threading.Thread(target=_analysis_loop, args=(stop, period), daemon=True)
        worker.start()
    if _idle_enabled and IDLE_TIMEOUT > 0:
        _touch()
        task = asyncio.create_task(_idle_watchdog())
    try:
        yield {}
    finally:
        if task:
            task.cancel()
        if period:
            stop.set()
            await asyncio.to_thread(worker.join)
        _flush_access_now(5.0)        # usage stats are not lost on a normal shutdown
        c = _corpus_cache.get(DEFAULT_USER)
        if c is not None and _index_cache_dirty:
            _save_index_cache(c)      # memories added since start skip tokenizing next time


config = {
    # Inert stub: mem0's Memory() constructs an LLM client at init, but this
    # server never calls it (every write uses infer=False; the agent does the
    # reasoning). Dummy key + dead local base_url => never reachable, never used.
    "llm": {
        "provider": "openai",
        "config": {
            "model": "unused",
            "openai_base_url": "http://127.0.0.1:1/v1",
            "api_key": "unused-agent-is-the-llm",
        },
    },
    "embedder": {
        "provider": "huggingface",
        "config": {
            "model": os.environ.get("MEM0_EMBEDDER_MODEL", "intfloat/multilingual-e5-small"),
            "embedding_dims": int(os.environ.get("MEM0_EMBEDDER_DIMS", "384")),
        },
    },
    "vector_store": {
        "provider": "chroma",
        "config": {
            "collection_name": os.environ.get("MEM0_COLLECTION", "mem0"),
            "path": CHROMA_PATH,
        },
    },
    # mem0 keeps its own history DB (unused by this server, which versions in the
    # sidecar). Keep it next to THIS store instead of the shared ~/.mem0/history.db,
    # so a test or a second store never writes into the live store's file.
    "history_db_path": _expand(os.environ.get(
        "MEM0_HISTORY_DB", os.path.join(os.path.dirname(CHROMA_PATH), "mem0_history.db"))),
}

# Enforce single-writer BEFORE opening Chroma -- but only when this file is run as
# the backend entry point. Importing the module (tooling/tests, e.g. anything that
# just wants the tool defs) must not take the lock or block on a running backend.
if __name__ == "__main__":
    _acquire_single_writer_lock()

# A migration that was cut off leaves only a part of the memories: say so instead of
# serving (and writing to) that part as if it were everything.
_partial_store = interrupted_migration(CHROMA_PATH)
if _partial_store:
    raise SystemExit(f"ERROR: {_partial_store}")

try:
    m = Memory.from_config(config)
except Exception as _e:
    # Models load from local files only at runtime (AGENTS.md): nothing here is retried
    # against the Hub. A cached model that does not load (damaged / partial) stops the
    # start with the repair step; from_config also opens the vector store and the
    # history DB, and those keep their own error.
    if _OFFLINE_MODE == "auto" and embedder_failed(_e):
        raise RuntimeError(cache_repair_hint(config["embedder"]["config"]["model"], _e)) from _e
    raise


def _ensure_cosine_for_new_store() -> None:
    """For a brand-new (empty) store, (re)create the collection with cosine
    distance so semantic ranking is optimal out of the box. Never touches a
    populated store -- existing installs upgrade via server/migrate_cosine.py.
    (mem0 2.0.4 creates Chroma collections with the default L2 space.)"""
    try:
        vs = m.vector_store
        cname = getattr(vs, "collection_name", os.environ.get("MEM0_COLLECTION", "mem0"))
        if (vs.collection.metadata or {}).get("hnsw:space") != "cosine" and vs.collection.count() == 0:
            vs.client.delete_collection(cname)
            vs.collection = vs.client.create_collection(cname, metadata={"hnsw:space": "cosine"})
            logger.info("initialized empty Chroma collection '%s' with cosine distance", cname)
    except Exception as e:
        logger.debug("cosine-ensure skipped: %s", e)


_ensure_cosine_for_new_store()

# MEM0_TOOLSET=lean hides the management tools (see _LEAN_HIDDEN below).
_TOOLSET = "lean" if os.environ.get("MEM0_TOOLSET", "full").strip().lower() == "lean" else "full"


def _full_only(words: str):
    """Leaves `words` (a pointer to a tool that lean hides) out of the lean description."""
    def edit(fn):
        assert words in fn.__doc__
        if _TOOLSET == "lean":
            fn.__doc__ = fn.__doc__.replace(words, "")
        return fn
    return edit


mcp = FastMCP("only-my-mem0ry", lifespan=_lifespan, instructions=instructions_for(_TOOLSET))
mcp.add_middleware(_ActivityMiddleware())

# Per-process boot id: lets the per-client proxy reuse one MCP session and notice a
# restart (new id) before it sends the next call; the pid lets it notice that this
# process died DURING a call. Plain HTTP, not an MCP tool, so it does not count as
# activity for the idle timer.
_BOOT_ID = os.urandom(8).hex()


@mcp.custom_route("/health", methods=["GET"])
async def _health(request):
    from starlette.responses import JSONResponse
    return JSONResponse({"ok": True, "boot": _BOOT_ID, "pid": os.getpid(), "toolset": _TOOLSET})


class _NoArgumentValues(logging.Filter):
    """FastMCP logs a call with bad arguments together with the arguments themselves
    ('input'), i.e. the memory text of an add_memory that missed a parameter. Keep what
    was wrong (error type, parameter name), drop the values."""

    def filter(self, record):
        if str(record.msg).startswith("Invalid arguments for tool"):
            name, detail = (list(record.args or ()) + ["?", ""])[:2]
            errors = [f"{'.'.join(map(str, e.get('loc') or ()))}: {e.get('type')}"
                      for e in detail if isinstance(e, dict)] if isinstance(detail, list) else []
            record.args = (name, "; ".join(errors) or "(details not logged)")
        return True


def _install_log_filter() -> None:
    import fastmcp.server.server as _fs
    getattr(_fs, "logger", logger).addFilter(_NoArgumentValues())


_install_log_filter()


_FALSE_ENV = ("0", "false", "no", "off", "none", "")


def _env_enabled(value, default=True) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() not in _FALSE_ENV


# Plain-text tools: FastMCP wraps each `-> str` result as structuredContent
# {"result": <the same text>} under a declared outputSchema. That stays the DEFAULT:
# MCP clients cache a tool's outputSchema from tools/list and reject results that
# lack structuredContent, so dropping it would break every session that is open
# while the backend is upgraded. MEM0_WRAP_TEXT_RESULTS=0 is an explicit opt-in for
# clients that list tools afresh and forward both blocks to the model (it halves
# what such clients pay per text answer).
_WRAP_TEXT = os.environ.get("MEM0_WRAP_TEXT_RESULTS", "1").strip().lower() not in (
    "0", "false", "no", "off")


def _text_tool(**kw):
    return mcp.tool(**kw) if _WRAP_TEXT else mcp.tool(output_schema=None, **kw)


def _results(resp):
    return resp.get("results", []) if isinstance(resp, dict) else (resp or [])


# How many results search_memories returns.
SEARCH_TOPK = max(1, int(os.environ.get("MEM0_SEARCH_TOPK", "10")))
# Token budget (estimate) for the memory texts in a search_memories answer; long
# memories are cut to key sentences with a marker. 0 = unlimited (pre-budget output).
_SEARCH_BUDGET = int(os.environ.get("MEM0_SEARCH_BUDGET", "1500"))
_SEARCH_ITEM_MIN = 40

# Near-duplicate detection (pure cosine over stored vectors; NO LLM). Used to nudge
# reconciliation: add_memory warns when a new entry is near-identical to an existing
# one, and curate_memories surfaces duplicate clusters to merge. The default is tuned
# for the default e5 embedder, whose cosine sims run high (median ~0.83 on a real
# store), so the threshold is high; retune if you change MEM0_EMBEDDER_MODEL.
_DUP_THRESHOLD = float(os.environ.get("MEM0_DUP_THRESHOLD", "0.92"))
# Skip the O(n^2) duplicate scan above this many memories (curate_memories only).
_DUP_MAX_DOCS = int(os.environ.get("MEM0_DUP_MAX_DOCS", "2000"))
# Optionally refuse a near-duplicate add unless the caller says what it replaces
# (supersedes=) or that it is genuinely new (force=True).
#
# OFF by default, because cosine alone cannot carry this decision. Measured on a
# real 776-memory store with the e5 embedder: overall similarity is high and tight
# (median 0.845, p99 0.913, max 0.971), and eight hand-verified supersede pairs
# landed at 0.896-0.952 -- i.e. squarely inside the noise. Every threshold is a bad
# trade: 0.92 catches 62% of real replacements but blocks 53% of ALL adds, while
# 0.95 blocks a tolerable 4.9% and catches only 12%. There is no separating value,
# so a hard gate here would mostly obstruct legitimate writes.
#
# The leak it was meant to plug (corrections written as new memories while the
# stale one keeps ranking) is instead addressed by making the RIGHT action cheap:
# add_memory(..., supersedes=<ids>) does the store and the retirement in one call.
# Turn the gate on with MEM0_DUP_GATE=1 if your embedder separates duplicates
# better; retune MEM0_DUP_GATE_THRESHOLD with the same measurement before trusting it.
_DUP_GATE = os.environ.get("MEM0_DUP_GATE", "0").strip().lower() in ("1", "true", "yes")
# Kept separate from _DUP_THRESHOLD (which drives curate_memories' clustering) so
# tuning the gate cannot silently change what curation reports.
_DUP_GATE_THRESHOLD = float(os.environ.get("MEM0_DUP_GATE_THRESHOLD", "0.96"))

# Versioning (no silent overwrite): update_memory / delete_memory archive the prior
# text to the sidecar `history` map before mutating, so a change is never lost.
# Capped at this many entries per memory to keep the sidecar small; 0 disables.
_HISTORY_DEPTH = int(os.environ.get("MEM0_HISTORY_DEPTH", "5"))

# Conflict-candidate detection (curate_memories): two memories whose cosine sim is
# in the "same topic" band [LOW, DUP_THRESHOLD) AND that disagree on a discriminator
# (number/weekday/boolean/negation) are flagged for the client to confirm. The
# upper bound is _DUP_THRESHOLD (>= that is a duplicate, not a conflict).
_CONFLICT_LOW = float(os.environ.get("MEM0_CONFLICT_LOW", "0.80"))

# Opt-in ranking tie-breaks (BOTH default 0 = OFF, so ranking is byte-identical to
# before and eval_recall is non-regressing by construction). When > 0 they add a
# small recency / confidence nudge over the fused ranking; a weight < 1 only breaks
# near-ties (see rerank_with_bias). Turn on and MEASURE with server/eval_recall.py
# before trusting a value > 0.
_RECENCY_BIAS = float(os.environ.get("MEM0_RECENCY_BIAS", "0"))
_CONFIDENCE_BIAS = float(os.environ.get("MEM0_CONFIDENCE_BIAS", "0"))


# Serialize ALL store access (reads AND writes) across every client. FastMCP runs
# these sync tools in a worker threadpool (run_in_thread=True), so two tool calls
# can execute concurrently; and because every per-client proxy forwards to this one
# backend process, this single in-process lock makes every memory operation mutually
# exclusive -- no concurrent add/search/update/delete can corrupt the shared Chroma
# index or interleave a non-atomic embed->store. Data-loss safety first: we serialize
# reads too (a query during an index mutation can crash some HNSW builds). It is a
# plain Lock: mutual exclusion only, not FIFO fairness (arrival order is not needed).
# Hold it ONLY at the tool-body level; helpers like _semantic_search must stay
# lock-free so add_memory (search + add) doesn't deadlock on a non-reentrant Lock.
_store_lock = threading.Lock()


def _dense_search(query: str, uid: str, limit: int):
    """Dense vector ranking: memories by ascending vector distance (lower = more
    similar). We query the vector store directly instead of m.search() because
    mem0 2.0.4's Chroma path returns the raw distance as the score while its
    score_and_rank() clamps every result to 1.0 -- destroying ranking (all tie,
    relevant ones drop). Sorting by distance ourselves restores nearest-first."""
    try:
        emb = m.embedding_model.embed(query, "search")
        raw = m.vector_store.search(
            query=query, vectors=emb, top_k=max(limit, 1), filters={"user_id": uid}
        )
    except Exception:
        return []
    items = []
    for r in (raw or []):
        payload = getattr(r, "payload", None) or {}
        items.append({
            "id": getattr(r, "id", None),
            "memory": payload.get("data", ""),
            "created_at": payload.get("created_at", ""),
            "score": getattr(r, "score", None),
        })
    items.sort(key=lambda x: x["score"] if x["score"] is not None else float("inf"))
    return items[:limit]


# ---- lexical (BM25) + hybrid fusion ------------------------------------------
# Why hybrid: developer memories are full of exact identifiers -- file paths,
# env-var names, IPs, function names (e.g. ~/.ssh/oracle/oracle-demo.key,
# COUPANG_SEARCH_RESULT_PRICE_ENABLED, 203.0.113.21, crawlSearchResultCard).
# Pure dense (semantic) retrieval often misses exact tokens; a lexical BM25 signal
# nails them. The pure tokenizer/BM25/fusion primitives live in mem0_retrieval;
# the env-driven knobs below configure them. All local, deterministic, no extra dep.
_HYBRID = _env_enabled(os.environ.get("MEM0_HYBRID_SEARCH", "1"))
_RRF_K = int(os.environ.get("MEM0_RRF_K", "60"))
# Fusion mode: "rescue" (default, non-regressing -- dense order is preserved and
# lexical only appends exact matches dense missed) or "rrf" (aggressive Reciprocal
# Rank Fusion that can reorder dense results -- verify with server/eval_recall.py
# on your own data before enabling, since it may demote a strong dense match).
_FUSION = os.environ.get("MEM0_FUSION", "rescue").strip().lower()
# Cap the lexical scan so a huge store can't slow a search; dense still covers it.
_BM25_MAX_DOCS = int(os.environ.get("MEM0_BM25_MAX_DOCS", "5000"))
_BM25_K1 = 1.5
_BM25_B = 0.75

# mem0 2.0.4's Memory.get_all() silently defaults top_k to 20, which would
# truncate the BM25 corpus, listings, and curation to 20 memories. Always pass an
# explicit generous limit through this helper instead.
_GET_ALL_TOPK = max(_BM25_MAX_DOCS, 10000)


def _get_all(uid: str):
    """ALL memories for uid as [{id, memory, created_at, ...}] (no 20-row cap, and no
    other one: a store larger than the usual limit is still listed in full)."""
    return _results(m.get_all(filters={"user_id": uid},
                              top_k=max(_GET_ALL_TOPK, m.vector_store.collection.count())))


def _semantic_search(query: str, uid: str, limit: int):
    """Hybrid retrieval (default ON): combine dense vector ranking with a lexical
    BM25 ranking so both semantic paraphrases and exact-identifier matches surface.
    The tokenizer/BM25/fusion primitives are in mem0_retrieval (pure, unit-tested).
    Fusion is `rescue` by default (non-regressing) or `rrf` (aggressive) via
    MEM0_FUSION. Falls back to dense-only if the lexical path fails or hybrid is
    disabled (MEM0_HYBRID_SEARCH=0). An OPT-IN recency/confidence tie-break may
    re-order the final list (OFF by default; see _apply_optional_bias). Returns
    [{id, memory, score}]."""
    limit = max(limit, 1)
    # Pull more candidates than `limit` from each signal so fusion has room to work.
    cand = max(limit * 4, 20)
    dense = _dense_search(query, uid, cand)
    if not _HYBRID:
        return _apply_optional_bias(dense[:limit], uid)
    try:
        corpus = _get_all(uid)
        lexical = bm25_rank(query, corpus, cand, k1=_BM25_K1, b=_BM25_B, max_docs=_BM25_MAX_DOCS)
    except Exception:
        return _apply_optional_bias(dense[:limit], uid)
    if not lexical:
        return _apply_optional_bias(dense[:limit], uid)
    if _FUSION == "rrf":
        fused = rrf_merge([dense, lexical], limit, _RRF_K)
    else:
        fused = fuse_rescue(dense, lexical, limit)
    return _apply_optional_bias(fused, uid)


def _time_index(uid: str) -> dict:
    """{id: (created_at, updated_at)} for every memory of uid, from the store.
    created_at/updated_at already live in the Chroma payload (no extra storage)."""
    idx = {}
    for r in _get_all(uid):
        mid = r.get("id")
        if mid:
            idx[mid] = (r.get("created_at") or "", r.get("updated_at") or "")
    return idx


def _recency_norm(ids: list, tindex: dict) -> dict:
    """Map each id -> recency score in [0, 1] (newest = 1.0) by ORDINAL rank of its
    effective timestamp (max of created/updated). Ordinal (not raw delta) so a
    single old/new outlier can't dominate -- it stays a gentle tie-break."""
    eff = {mid: max(tindex.get(mid, ("", ""))) for mid in ids}
    ordered = sorted(set(ids), key=lambda i: eff.get(i, ""))
    k = len(ordered)
    if k <= 1:
        return {i: 1.0 for i in ids}
    return {mid: pos / (k - 1) for pos, mid in enumerate(ordered)}


def _apply_optional_bias(results: list, uid: str):
    """Apply the OPT-IN recency / confidence tie-break to a ranked result list.
    No-op (returns the input unchanged) unless MEM0_RECENCY_BIAS / MEM0_CONFIDENCE_BIAS
    is > 0, so the default ranking -- and server/eval_recall.py -- is unaffected."""
    if len(results) < 2 or (_RECENCY_BIAS <= 0 and _CONFIDENCE_BIAS <= 0):
        return results
    ids = [r.get("id") for r in results]
    out = results
    if _RECENCY_BIAS > 0:
        out = rerank_with_bias(out, _recency_norm(ids, _time_index(uid)), _RECENCY_BIAS)
    if _CONFIDENCE_BIAS > 0:
        conf = _meta_view().get("confidence", {})
        cnorm = {mid: CONFIDENCE_RANK.get(conf.get(mid), 0) / 3.0 for mid in ids}
        out = rerank_with_bias(out, cnorm, _CONFIDENCE_BIAS)
    return out


def _duplicate_clusters(uid: str, threshold: float, max_docs: int):
    """Likely-duplicate memory clusters, via cosine similarity over the stored
    embeddings (pure vector math; NO LLM, no new model call -- reuses the vectors
    already in Chroma). Returns [[{id, memory}, ...], ...] for clusters of >=2.
    Best-effort: returns [] on any error or if the store exceeds max_docs (the
    O(n^2) scan is for the occasional curation pass, not the hot path)."""
    try:
        import numpy as np
        data = m.vector_store.collection.get(include=["embeddings", "metadatas"])
    except Exception as e:
        logger.debug("duplicate-cluster scan skipped: %s", e)
        return []
    ids_all = data.get("ids") or []
    embs_all = data.get("embeddings")
    metas_all = data.get("metadatas") or []
    if embs_all is None or len(ids_all) < 2:
        return []
    sel = [k for k in range(len(ids_all)) if (metas_all[k] or {}).get("user_id") == uid]
    if len(sel) < 2 or len(sel) > max_docs:
        return []
    ids = [ids_all[k] for k in sel]
    text_by_id = {ids_all[k]: (metas_all[k] or {}).get("data", "") for k in sel}
    try:
        V = np.asarray([embs_all[k] for k in sel], dtype=float)
        norms = np.linalg.norm(V, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        V = V / norms
        sims = V @ V.T
    except Exception as e:
        logger.debug("duplicate-cluster math skipped: %s", e)
        return []
    n = len(ids)
    pairs = [(ids[i], ids[j]) for i in range(n) for j in range(i + 1, n)
             if sims[i, j] >= threshold]
    return [[{"id": cid, "memory": text_by_id.get(cid, "")} for cid in cl]
            for cl in cluster_by_pairs(pairs)]


def _conflict_candidates(uid: str, low: float, high: float, max_docs: int):
    """Conflict CANDIDATES (the client confirms; we never declare a contradiction
    on our own). Memory pairs whose cosine sim is in the "same topic" band
    [low, high) AND that disagree on a discriminator (number / weekday / boolean /
    negation, via is_conflict_pair). Pure vector math for the band (reuses the
    stored embeddings; NO LLM, no new model call), then the lexical disagreement
    test. Returns [{"a": {id, memory}, "b": {id, memory}, "sim": float}, ...] sorted
    by descending sim. Best-effort: [] on any error or above max_docs (this O(n^2)
    scan is for the occasional curation pass, not the hot path)."""
    try:
        import numpy as np
        data = m.vector_store.collection.get(include=["embeddings", "metadatas"])
    except Exception as e:
        logger.debug("conflict-candidate scan skipped: %s", e)
        return []
    ids_all = data.get("ids") or []
    embs_all = data.get("embeddings")
    metas_all = data.get("metadatas") or []
    if embs_all is None or len(ids_all) < 2:
        return []
    sel = [k for k in range(len(ids_all)) if (metas_all[k] or {}).get("user_id") == uid]
    if len(sel) < 2 or len(sel) > max_docs:
        return []
    ids = [ids_all[k] for k in sel]
    text_by_id = {ids_all[k]: (metas_all[k] or {}).get("data", "") for k in sel}
    try:
        V = np.asarray([embs_all[k] for k in sel], dtype=float)
        norms = np.linalg.norm(V, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        V = V / norms
        sims = V @ V.T
    except Exception as e:
        logger.debug("conflict-candidate math skipped: %s", e)
        return []
    n = len(ids)
    out = []
    for i in range(n):
        for j in range(i + 1, n):
            s = float(sims[i, j])
            if low <= s < high and is_conflict_pair(text_by_id[ids[i]], text_by_id[ids[j]]):
                out.append({"a": {"id": ids[i], "memory": text_by_id[ids[i]]},
                            "b": {"id": ids[j], "memory": text_by_id[ids[j]]},
                            "sim": s})
    out.sort(key=lambda d: -d["sim"])
    return out


# ---- core memory (pinned, bounded, always-on) + usage stats -------------------
# Retrieval-based memory has one structural weakness: the agent must *decide* to
# search. A small curated set of PINNED memories closes that gap, Hermes-style:
# it is mirrored to a markdown file (CORE_FILE) the user references from an
# always-on rules file (AGENTS.md / CLAUDE.md / .cursorrules), so those facts
# enter context every session deterministically -- no tool call, no retrieval
# roulette. Core is strictly bounded (CORE_BUDGET chars): pinning beyond the
# budget is refused, so the always-on block can never bloat every session.
# Pin state and usage stats live in a JSON sidecar (META_PATH), NOT in Chroma
# payloads: mem0's update() rebuilds payload metadata (a pinned flag would be
# silently dropped), and stats bookkeeping must never mutate the vector index.
_STATE_DIR = os.path.dirname(CHROMA_PATH)
META_PATH = _expand(os.environ.get("MEM0_META_FILE", os.path.join(_STATE_DIR, "memory_meta.json")))
CORE_FILE = _expand(os.environ.get("MEM0_CORE_FILE", os.path.join(_STATE_DIR, "CORE_MEMORY.md")))
CORE_BUDGET = int(os.environ.get("MEM0_CORE_BUDGET", "4000"))


# The sidecar is several MB on a real store; parsing it on every call and
# rewriting it for every usage-stat bump was the largest per-call cost after the
# ranking itself. The backend is the single writer (OS lock), so it keeps ONE
# parsed copy for READERS (`_meta_view`), re-read only when the file changed on
# disk. Writers still parse a private copy (`_load_meta`) and save it as before.
# Usage stats (retrieval counts) are applied to the shared copy and flushed to
# disk within MEM0_ACCESS_FLUSH_SECONDS, before any other sidecar write, and at
# shutdown -- never dropped.
#
# A sidecar that exists but cannot be read (permissions, damaged JSON) is never taken
# for an empty one: readers keep the last good copy, writers are refused and nothing
# writes the file until it reads again. Without a good copy (the file was already
# unreadable at start) readers get empty maps and say so (`_tells_degraded`).
_ACCESS_FLUSH_S = float(os.environ.get("MEM0_ACCESS_FLUSH_SECONDS", "2"))
_meta_state = {"meta": None, "sig": None, "version": 0, "pending": {}, "dirty": False,
               "error": None,        # StateUnreadable while the file cannot be read
               "good": False,        # is there a good copy ("meta", or "saved" text)?
               "saved": None,        # what _save_meta last wrote, until it is read back
               "journaled": None,    # the writer's copy that holds the journal's change
               "core_due": None}     # when a pinned memory starts or stops holding next
_flush_timer = None


def _meta_sig():
    """Changes whenever the file does (ctime: also when only its mode did)."""
    try:
        st = os.stat(META_PATH)
        return (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)
    except OSError as e:
        return e.errno


def _meta_view() -> dict:
    """Shared parsed sidecar for READ-ONLY use (caller holds _store_lock; never
    mutate it). Re-read when the file changed on disk; unsaved usage-stat bumps
    are re-applied after such a reload. While the file cannot be read, or after it
    vanished under us, this is the last good copy."""
    st = _meta_state
    sig = _meta_sig()
    if st["meta"] is not None and sig == st["sig"]:
        return st["meta"]
    fresh, error = None, None
    if not (sig == errno.ENOENT and st["good"]):
        try:
            fresh = load_meta(META_PATH)
        except StateUnreadable as e:
            error = e
            if isinstance(e.__cause__, OSError):
                sig = None                    # may pass without a trace: look every time
            if st["error"] is None or st["error"].reason != e.reason:
                logger.error("%s. Memories stay readable; changing them is refused.", e)
    if fresh is None and st["meta"] is None:
        fresh = json.loads(st["saved"]) if st["saved"] else empty_meta()
    if fresh is not None:
        for mid, (inc, last) in st["pending"].items():
            ent = fresh["access"].get(mid) or {}
            ent["count"] = int(ent.get("count", 0)) + inc
            ent["last"] = last
            fresh["access"][mid] = ent
        st["good"] = error is None or bool(st["saved"])
        st["meta"] = fresh
        st["version"] += 1
    st["sig"], st["error"], st["saved"] = sig, error, None
    return st["meta"]


def _flush_access_locked() -> None:
    """Write pending usage-stat bumps (caller holds _store_lock). They are added to what
    is on disk NOW; while that cannot be read or written they stay pending."""
    st = _meta_state
    if not st["dirty"]:
        return
    try:
        meta = _meta_view()
        if st["error"] is not None:
            return
        save_meta(META_PATH, meta)
    except StateWriteError as e:
        logger.warning("usage stats not saved yet: %s", e)
        return
    st["sig"], st["dirty"], st["pending"] = _meta_sig(), False, {}
    _core_tick()


def _flush_access_bg() -> None:
    global _flush_timer
    with _store_lock:
        _flush_timer = None
        _flush_access_locked()


def _flush_access_now(timeout: float = -1) -> None:
    """Shutdown / idle-exit path (atexit uses a bounded wait for the lock)."""
    if _store_lock.acquire(timeout=timeout):
        try:
            _flush_access_locked()
        finally:
            _store_lock.release()


atexit.register(_flush_access_now, 5.0)


def _load_meta() -> dict:
    """A private, mutable copy of the sidecar for a WRITER (caller holds
    _store_lock and saves it with _save_meta). Pending usage stats are written
    first, so the copy is complete, and a change that was cut off is finished first.
    Raises StateUnreadable, before anything is changed, when the file cannot be read."""
    _flush_access_locked()
    view = _meta_view()
    if _meta_state["error"] is not None:
        raise _meta_state["error"]
    if os.path.exists(META_PATH):
        meta = load_meta(META_PATH)
    else:
        meta = json.loads(json.dumps(view))
    rec = read_journal(META_PATH)
    if rec is not None:
        logger.warning("finishing an interrupted change: %s",
                       settle_journal(meta, rec, _HISTORY_DEPTH, _memory_text, _find_added))
        _save_meta(meta)
        _settle_proposal(rec, meta)
        clear_journal(META_PATH)            # last: cut off before this, it is all done again
        _refresh_core(meta)
    return meta


def _meta_for_reading() -> dict:
    """_load_meta() for a reader that may tidy up; a copy of the last good view while
    the sidecar cannot be read or written."""
    try:
        return _load_meta()
    except (StateUnreadable, StateWriteError):
        return json.loads(json.dumps(_meta_view()))


def _holds_journal(meta: dict) -> None:
    """The change in the journal is now in `meta` too, so saving `meta` may remove it."""
    _meta_state["journaled"] = meta


def _save_meta(meta: dict) -> None:
    """Persist the sidecar to META_PATH; raises (disk unchanged) when that fails. The
    shared read copy is re-read on next use. The journal goes only when `meta` holds its
    change (_holds_journal): a reader that tidies up while a change is still unfinished
    saves a copy without it, and the journal then has the only copy of the prior text."""
    st = _meta_state
    if st["error"] is not None:
        raise st["error"]
    text = save_meta(META_PATH, meta)
    st["meta"], st["sig"], st["saved"], st["good"] = None, None, text, True
    if st["journaled"] is meta:
        clear_journal(META_PATH)
        st["journaled"] = None
    _core_tick(meta)


def _tells_degraded(fn):
    """For read tools/prompts/resources: when status, tags, pins... could not be read at
    all, the answer starts with a line saying so (and carries it as `warning`)."""
    @functools.wraps(fn)
    def run(*args, **kwargs):
        out = fn(*args, **kwargs)
        lines = []
        e = _meta_state["error"]
        if e is not None and not _meta_state["good"]:
            lines.append(f"⚠️ {e.path} cannot be read ({e.reason}): status, tags, pins, history and "
                         "validity are NOT applied, so replaced facts may be mixed in.")
        e = _projects.error
        if e is not None:
            lines.append(f"⚠️ {e.path} cannot be read ({e.reason}): project aliases may be missing.")
        if not lines:
            return out
        note = "\n".join(lines)
        if isinstance(out, str):
            return f"{note}\n{out}"
        data = dict(out.structured_content or {})
        if isinstance(data.get("budget"), dict):
            data["budget"] = {**data["budget"], "used_estimate":
                              data["budget"].get("used_estimate", 0) + estimate_tokens(note)}
        return _tool_result(f"{note}\n{out.content[0].text}", {**data, "warning": note})
    return run


def _bump_access(meta: dict, ids) -> None:
    """Mutate `meta` in place: bump per-memory usage stats (retrieval count +
    last-used date) for each id. Pure mutation, no I/O -- the caller persists. This
    lets a tool that already holds `meta` record access without a second load."""
    ids = [i for i in ids if i]
    if not ids:
        return
    today = time.strftime("%Y-%m-%d")
    for mid in ids:
        ent = meta["access"].get(mid) or {}
        ent["count"] = int(ent.get("count", 0)) + 1
        ent["last"] = today
        meta["access"][mid] = ent


def _record_access(ids) -> None:
    """Bump per-memory usage stats (caller holds _store_lock). Applied to the
    shared sidecar copy at once and written to disk shortly after (and at
    shutdown) instead of rewriting the whole file on every read. Best-effort:
    stats only feed curation hints and must never fail or slow a search."""
    global _flush_timer
    ids = [i for i in ids if i]
    if not ids:
        return
    try:
        meta = _meta_view()
        _bump_access(meta, ids)
        st, today = _meta_state, time.strftime("%Y-%m-%d")
        for mid in ids:
            inc, _ = st["pending"].get(mid, (0, today))
            st["pending"][mid] = (inc + 1, today)
        st["dirty"] = True
        if _ACCESS_FLUSH_S <= 0:
            _flush_access_locked()
        elif _flush_timer is None:
            _flush_timer = threading.Timer(_ACCESS_FLUSH_S, _flush_access_bg)
            _flush_timer.daemon = True
            _flush_timer.start()
    except Exception as e:
        logger.debug("access-stats update skipped: %s", e)


def _fmt_tags(tagmap: dict, mid) -> str:
    """Trailing '  #a #b' string for a memory's tags, or '' if it has none."""
    tg = tagmap.get(mid) or []
    return ("  " + " ".join(f"#{t}" for t in tg)) if tg else ""


def _fmt_type(typemap: dict, mid) -> str:
    """Leading ' [fact]' label for a memory's semantic type, or '' if untyped."""
    t = typemap.get(mid)
    return f" [{t}]" if t else ""


def _fmt_provenance(provmap: dict, mid) -> str:
    """Trailing ' «origin · source»' label for a memory's provenance, or '' if none."""
    p = provmap.get(mid) or {}
    origin, src = p.get("origin", ""), p.get("source", "")
    if origin and src:
        return f" «{origin} · {src}»"
    if origin:
        return f" «{origin}»"
    if src:
        return f" «↤ {src}»"
    return ""


def _fmt_confidence(confmap: dict, mid) -> str:
    """Trailing ' (conf: high)' label for a memory's confidence, or '' if unset."""
    c = confmap.get(mid)
    return f" (conf: {c})" if c else ""


def _mark(meta: dict, mid, created="", links=None) -> str:
    """Leading marker for a memory that does not hold now (superseded, retired, expired,
    not valid yet), '' for the normal case: a stale text shown without one reads as
    current truth."""
    mark = state_mark(mid, meta, {mid: created}, links)
    return f" {mark}" if mark else ""


def _labels(tags=None, mtype="", origin="", source="", conf="", layer="", vf="", vt="",
            sup_ids=(), sup_reason="") -> dict:
    """The sidecar entries of a memory that is about to be added (see apply_labels), {}
    when it has none. Shared by add_memory, the batch path and approved corrections."""
    out = {"tags": tags, "types": mtype, "confidence": conf, "layers": layer,
           "provenance": {"origin": origin, "source": source} if origin or source else None,
           "validity": {k: v for k, v in (("from", vf), ("to", vt)) if v},
           "supersedes": {"ids": list(sup_ids), "reason": sup_reason} if sup_ids else None}
    return {k: v for k, v in out.items() if v}


# ---- changing a memory's text -------------------------------------------------
# Order on disk: journal (what is about to change, with the prior text) -> vector store
# -> sidecar (history, labels) -> journal removed. See "journal" in mem0_store.
#
# mem0 writes the vector store first and its own history DB second, so an exception from
# m.add/update/delete does not say whether the memory changed (e.g. the history DB is
# locked). These wrappers look: they raise only when it did NOT change, or raise
# _Unsure when even that could not be read.

class _Unsure(RuntimeError):
    def __init__(self, what: str, cause, check):
        super().__init__(f"{cause}; and it could not be checked ({check}) whether {what}. Look it "
                         "up (search_memories, memory_history) before sending it again")


def _utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _payload(mid: str) -> "dict | None":
    """Stored payload of a memory (any user_id), None when there is no such memory.
    Raises when the store cannot be read: that is not the same as "deleted"."""
    try:
        rec = m.vector_store.get(mid)
    except IndexError:                      # mem0's way of saying "no such id"
        return None
    return None if rec is None else (getattr(rec, "payload", None) or {})


def _find_added(uid: str, text: str, since: str, taken) -> "str | None":
    """Id of a memory with exactly this text stored for uid since `since`, if any."""
    got = m.vector_store.collection.get(
        where={"$and": [{"user_id": uid}, {"hash": content_hash(text)}]}, include=["metadatas"])
    rows = sorted(((md or {}).get("created_at") or "", mid)
                  for mid, md in zip(got.get("ids") or [], got.get("metadatas") or [])
                  if mid not in taken and (md or {}).get("data") == text)
    return next((mid for created, mid in rows if created >= since), None)


def _put_memory(uid: str, text: str) -> str:
    """Store a new memory; returns its id."""
    since = _utc_now()
    try:
        added = _results(m.add(text, user_id=uid, infer=False))
    except Exception as e:
        _store_changed()
        try:
            mid = _find_added(uid, text, since, ())
        except Exception as e2:
            raise _Unsure("the memory was stored", e, e2) from e
        if mid is None:
            raise
        logger.warning("memory %s was stored although mem0 reported: %s", mid, e)
        return mid
    mid = added[0].get("id") if added else None
    if not mid:
        raise RuntimeError("mem0 stored nothing for this text")
    return mid


def _change_text(mid: str, text: str, before: dict) -> None:
    try:
        m.update(mid, text)
    except Exception as e:
        try:
            now = _payload(mid)
        except Exception as e2:
            raise _Unsure("the text was replaced", e, e2) from e
        if (now is None or now.get("data") != text
                or now.get("updated_at") == before.get("updated_at")):
            raise
        logger.warning("memory %s was updated although mem0 reported: %s", mid, e)
    finally:
        _store_changed()


def _drop_memory(mid: str) -> None:
    try:
        m.delete(mid)
    except Exception as e:
        try:
            left = _payload(mid)
        except Exception as e2:
            raise _Unsure("the memory was deleted", e, e2) from e
        if left is not None:
            raise
        logger.warning("memory %s was deleted although mem0 reported: %s", mid, e)
    finally:
        _store_changed()


def _journaled(record: dict, change):
    """Run change() with `record` on disk first. The journal goes when nothing changed;
    otherwise it stays until the caller put the change in its sidecar copy
    (_holds_journal) and saved that."""
    write_journal(META_PATH, record)
    try:
        return change()
    except _Unsure:
        raise
    except Exception:
        clear_journal(META_PATH)
        raise


def _version_entry(mid: str, op: str, payload: dict) -> "dict | None":
    """History entry holding the CURRENT text (principle: never destroy without a
    backup), or None when history is off (MEM0_HISTORY_DEPTH <= 0) or there is no text.
    Holds user_id too, so a deleted memory can be re-added under its original owner."""
    text = payload.get("data")
    if _HISTORY_DEPTH <= 0 or text is None:
        return None
    return {"text": text, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "op": op,
            "user_id": payload.get("user_id") or ""}


def _existing(mid: str) -> dict:
    payload = _payload(mid)
    if payload is None:
        raise ValueError(f"no memory with id '{mid}'")
    return payload


def _finish_change(meta: dict, core: bool = False) -> str:
    """Save the sidecar after a text change that already happened, and refresh the core
    file when `core`. A failure here does not undo the change, so it is returned as a
    note for the answer ('' = all saved), never raised."""
    notes = []
    try:
        _save_meta(meta)
    except (StateUnreadable, StateWriteError) as e:
        notes.append(f"⚠️ The memory itself was changed, but {e.path} could not be written "
                     f"({e.reason}). Its history and labels are kept in "
                     f"{journal_path(META_PATH)} and are completed by the next change that "
                     "can be saved. Do not send this again.")
    if core:
        notes.append(_refresh_core(meta))
    return "".join("\n" + n for n in notes if n)


def _memory_text_and_created(memory_id: str) -> tuple:
    """Read both fields together so approval can check validity without loading the
    corpus. (None, None) means the id does not exist; a failed read raises."""
    payload = _payload(memory_id) or {}
    return payload.get("data"), payload.get("created_at")


def _memory_text(memory_id: str):
    """Text of one memory straight from the vector store (any user_id), or None
    if the id no longer exists."""
    return _memory_text_and_created(memory_id)[0]


def _core_tick(meta: dict = None) -> None:
    """Called whenever something was saved: write the core file again when a pinned memory
    has begun or stopped holding since (or the last write failed)."""
    due = _meta_state["core_due"]
    if due is not None and due <= datetime.datetime.now().astimezone():
        _meta_state["core_due"] = None              # (_core_items may save, too)
        _refresh_core(json.loads(json.dumps(_meta_view())) if meta is None else meta)


def _core_later(meta: dict) -> list:
    """The pinned memories that do not hold yet: [{id, memory, since}]."""
    out, links = [], links_of(meta)
    for mid in meta.get("pinned", []):
        text, created = _memory_text_and_created(mid)
        if text is not None and not_current(mid, meta, {mid: created}, links=links) == "not_started":
            out.append({"id": mid, "memory": text,
                        "since": _clock(parse_when(meta["validity"][mid]["from"]))})
    return out


def _core_items(meta: dict) -> list:
    """The pinned memories that hold now. Missing ids are cleaned only in the default
    collection. With another collection open they may belong to the usual collection, so their
    pins stay in the sidecar until that collection is opened again. A memory that no longer
    holds, or not yet, also keeps its pin but is left out (`_core_note` tells)."""
    items, stale, links = [], [], links_of(meta)
    for mid in meta.get("pinned", []):
        text, created = _memory_text_and_created(mid)
        if text is None:
            stale.append(mid)
        elif not not_current(mid, meta, {mid: created}, links=links):
            end = parse_when((meta["validity"].get(mid) or {}).get("to"))
            items.append({"id": mid, "memory": text, **({"until": _clock(end)} if end else {})})
    collection = config["vector_store"]["config"]["collection_name"]
    if stale and collection == "mem0":
        meta["pinned"] = [mid for mid in meta["pinned"] if mid not in stale]
        try:
            _save_meta(meta)
        except (StateUnreadable, StateWriteError) as e:
            logger.warning("dropped pins not saved: %s", e)
    return items


def _clock(when: tuple) -> str:
    """A parsed date/time (parse_when) as local 'YYYY-MM-DD[ HH:MM]'."""
    dt, date_only = when
    dt = dt if date_only else dt.astimezone()
    return dt.strftime("%Y-%m-%d" if date_only or (dt.hour, dt.minute) == (0, 0) else
                       "%Y-%m-%d %H:%M")


def _aside(fn):
    """For notes in the answer of a change that is saved already: when one cannot be written,
    the answer goes without it instead of calling the change failed."""
    @functools.wraps(fn)
    def run(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            logger.warning("%s left out: %s", fn.__name__.strip("_"), e)
            return ""
    return run


@_aside
def _core_note(meta: dict, ids=None) -> str:
    """A line for every pinned memory (of `ids`) that core memory leaves out because it does
    not hold now, with the id to pin instead."""
    lines, links = [], links_of(meta)
    for mid in meta.get("pinned", []):
        text, created = _memory_text_and_created(mid) if ids is None or mid in ids else (None, None)
        mark = state_mark(mid, meta, {mid: created}, links) if text is not None else ""
        if not mark:
            continue
        new = next((x for x in replacers_of(mid, meta, links) if not not_current(
            x, meta, _created_of([x]), links=links)), None)
        lines.append(f"📌 '{mid}' is pinned but {mark}, so core memory leaves it out: "
                     + (f"pin_memory('{new}') instead and " if new and new not in meta["pinned"]
                        else "") + f"unpin_memory('{mid}').")
    return "\n".join(lines)


def _created_of(ids) -> dict:
    return {mid: _memory_text_and_created(mid)[1] for mid in ids}


@_aside
def _hidden_note(meta: dict, mid: str) -> str:
    """For the answer of a tool that set a date or layer: does the memory hold now? If not,
    it has just left normal recall ('' or one sentence to append)."""
    created = _created_of([mid])
    mark = _mark(meta, mid, created[mid])
    if not mark:
        return ""
    start, end, _ = interval(mid, meta, created)
    never = start is not None and end is not None and end <= start
    return (f" Not in normal recall now:{mark}; " + (
        "it ends before it begins, so as_of does not find it either." if never else
        "as_of=<date> or include_superseded=True finds it."))


@_aside
def _ends_note(meta: dict, new_id: str, olds) -> str:
    """'' or a warning that what replaced `olds` has an end itself."""
    end = interval(new_id, meta, _created_of([new_id]))[1] if olds else None
    return "" if end is None else (
        f"ℹ️ '{new_id}' itself holds only until {moment(end)}: after that none of them is "
        f"in normal recall. If the older fact holds again then: set_status('{olds[0]}', 'active').")


def _left_behind(meta: dict, mid: str) -> list:
    """The superseded memories for which `mid` alone stands (or would, if it held)."""
    links = links_of(meta)
    olds = {o: [x for x in replacers_of(o, meta, links) if x != mid]
            for o, new in links[0].items() if mid in new and status_of(meta["status"], o) == "superseded"}
    born = _created_of({x for others in olds.values() for x in others})
    return [o for o, others in olds.items()
            if all(not_current(x, meta, born, links=links) for x in others)]


def _both_hidden(olds: list) -> str:
    return (f"⚠️ It had replaced {', '.join(olds)}, still superseded: none of them is in normal "
            f"recall now. If the older fact holds again: set_status('{olds[0]}', 'active').")


@_aside
def _after_change(meta: dict, ids) -> str:
    """For the answer of a tool that changed whether memories hold ('' or lines to append):
    pinned ones are taken out of, or back into, core memory; and when one that had
    replaced others does not hold any more, or will not one day, neither fact is (then)
    left in normal recall."""
    notes = []
    if set(ids) & set(meta["pinned"]):
        used = core_used(_core_items(meta) + _core_later(meta))
        notes = [_refresh_core(meta), _core_note(meta, ids),
                 f"⚠️ Core memory is over its budget ({used}/{CORE_BUDGET} chars): unpin or shorten "
                 "an entry." if used > CORE_BUDGET else ""]
    for mid in ids:
        olds = _left_behind(meta, mid)
        if olds and not_current(mid, meta, _created_of([mid])):
            notes.append(_both_hidden(olds))
        elif olds:
            notes.append(_ends_note(meta, mid, olds))
    return "".join("\n" + n for n in notes if n)


def _sync_core_file(items: list, later: list = ()) -> str:
    """Mirror core memories to CORE_FILE so always-on rules files can include
    them. Must be called after every mutation that can change core content. Returns ''
    or a note for the answer. The file is left alone while the pins cannot be read."""
    if _meta_state["error"] is not None:
        return f"⚠️ {CORE_FILE} was not updated: {_meta_state['error']}"
    try:
        atomic_write(CORE_FILE, render_core_file(items, later))
    except (OSError, ValueError) as e:
        logger.warning("could not sync core memory file %s: %s", CORE_FILE, e)
        return f"⚠️ {CORE_FILE} was not updated ({e}); it still shows the previous core memories."
    return ""


def _refresh_core(meta: dict) -> str:
    now = datetime.datetime.now().astimezone()
    edges = [parse_when(v) for mid in meta["pinned"]
             for v in (meta["validity"].get(mid) or {}).values()]
    try:
        note = _sync_core_file(_core_items(meta), _core_later(meta))
    except Exception as e:
        logger.warning("could not refresh the core file: %s", e)
        note = f"⚠️ {CORE_FILE} was not updated ({e}); it still shows the previous core memories."
    _meta_state["core_due"] = now if note else min(
        (w[0] for w in edges if w and w[0] > now), default=None)
    return note


# ==== recall v2: scoped hybrid ranking, valid time, relations, feedback =======
# Everything below is additive. MEM0_RECALL_PIPELINE=legacy routes search back to
# the exact pre-v2 code path (_semantic_search) for an instant rollback.
AUX_PATH = _expand(os.environ.get("MEM0_AUX_DB", os.path.join(_STATE_DIR, "memory_aux.sqlite3")))
PROJECTS_PATH = _expand(os.environ.get("MEM0_PROJECTS_FILE",
                                       os.path.join(_STATE_DIR, "projects.json")))
_PIPELINE = os.environ.get("MEM0_RECALL_PIPELINE", "v2").strip().lower()
RECALL_BUDGET = int(os.environ.get("MEM0_RECALL_BUDGET", "1200"))
RECALL_MAX_ITEMS = int(os.environ.get("MEM0_RECALL_MAX_ITEMS", "8"))
LOAD_CONTEXT_BUDGET = int(os.environ.get("MEM0_LOAD_CONTEXT_BUDGET", "1500"))
_RERANK_TOPN = int(os.environ.get("MEM0_RERANK_TOPN", "16"))
_W_RERANK = float(os.environ.get("MEM0_W_RERANK", "0.3"))
_GRAPH_DEPTH = max(0, min(3, int(os.environ.get("MEM0_GRAPH_DEPTH", "2"))))
_FEEDBACK_MAX_PER_MEMORY = int(os.environ.get("MEM0_FEEDBACK_MAX_PER_MEMORY", "20"))
_PREF_SIM = float(os.environ.get("MEM0_PREF_SIM", "0.86"))
_CONSOLIDATE_JACCARD = float(os.environ.get("MEM0_CONSOLIDATE_JACCARD", "0.6"))
# An unscoped query that names a CONFIGURED project (or alias) is scoped to it.
_IMPLICIT_SCOPE = os.environ.get("MEM0_IMPLICIT_SCOPE", "1").strip().lower() not in (
    "0", "false", "no", "off")

_projects = Projects(PROJECTS_PATH)
_gidx = glossary_index(load_user_glossary(os.environ.get("MEM0_GLOSSARY_FILE", "")))
_reranker = Reranker()
_aux = None
_aux_error = None
_aux_open_lock = threading.Lock()


def _get_aux(*, retry=False):
    """The aux DB (feedback / proposals / relations), opened on first use. When it
    cannot be opened safely the error is remembered and those features report
    themselves unavailable; recall keeps working without them."""
    global _aux, _aux_error
    if _aux is None:
        with _aux_open_lock:
            if _aux is None and (_aux_error is None or retry):
                _aux, _aux_error = open_aux(AUX_PATH)
                if _aux_error:
                    logger.warning("aux store unavailable (feedback/proposals/relations off): %s",
                                   _aux_error)
    return _aux


def _aux_or_error(*, retry=False):
    aux = _get_aux(retry=retry)
    return aux, (None if aux else f"aux store unavailable: {_aux_error}")


# Every write path bumps this, so the in-process corpus cache (texts, vectors,
# lexical index, entity mentions) is rebuilt lazily on the next recall. Only this
# process writes the store (single-writer lock), so it cannot go stale silently.
_store_gen = 0
_corpus_cache = {}
# Derived per-memory data, keyed by its text hash, survives corpus rebuilds: after
# a write only the new/changed memories are re-tokenized. Entity mentions also
# depend on the alias map / known entities (msig), so only they are redone when
# aliases change. Bounded, LRU-ish.
_DOC_CACHE_MAX = 50_000
_doc_cache = {}


def _doc_derived(text: str, h: str, msig) -> tuple:
    """(tokens, words, mention surfaces) of one memory text; cached by hash."""
    global _index_cache_dirty
    hit = _doc_cache.get(h)
    if hit is None:
        if len(_doc_cache) >= _DOC_CACHE_MAX:
            for k in list(_doc_cache)[: _DOC_CACHE_MAX // 10]:
                _doc_cache.pop(k, None)
        hit = _doc_cache[h] = [doc_tokens(text), doc_words(text), None, None]
        _index_cache_dirty = True
    if hit[3] != msig[0]:
        hit[2], hit[3] = mention_surfaces(text, msig[1], msig[2]), msig[0]
        _index_cache_dirty = True
    return hit[0], hit[1], hit[2]


# ---- on-disk copy of the derived data (cold start) --------------------------------
# Tokenizing ~2k long memories took ~2.4 s on the first recall after every start.
# The derived tokens/words/entity mentions are kept next to the store (same private
# state dir as the memories, file mode 0600, never in the repo), keyed by text hash
# and by a fingerprint of the tokenizer/glossary code, so a code or glossary change
# simply rebuilds. A missing, damaged or foreign file is ignored and rewritten.
def _index_cache_setting(raw: str, state_dir: str) -> tuple:
    raw, value = str(raw or "").strip(), str(raw or "").strip().lower()
    path = (os.path.join(state_dir, "cache", "recall-index-v1.json")
            if value in (*_FALSE_ENV, "1", "true", "yes", "on") else raw)
    return (True if value == "" else _env_enabled(value)), _expand(path)


_INDEX_CACHE_ON, _INDEX_CACHE_PATH = _index_cache_setting(
    os.environ.get("MEM0_INDEX_CACHE", ""), _STATE_DIR)
_index_cache_dirty = False


def _index_fingerprint() -> str:
    import mem0_text as _t
    import mem0_graph as _g
    h = hashlib.sha256(b"recall-index-v1")
    for mod in (_t, _g):
        with open(mod.__file__, "rb") as f:
            h.update(f.read())
    gf = os.environ.get("MEM0_GLOSSARY_FILE", "")
    if gf and os.path.exists(gf):
        with open(gf, "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:20]


def _msig_json(msig0):
    return None if msig0 is None else [[list(p) for p in msig0[0]], list(msig0[1])]


def _msig_tuple(obj):
    return None if obj is None else (tuple(tuple(p) for p in obj[0]), tuple(obj[1]))


def _load_index_cache() -> int:
    """Seed _doc_cache from disk (caller holds _store_lock). Returns entries used."""
    global _index_cache_dirty
    if not _INDEX_CACHE_ON:
        return 0
    try:
        with open(_INDEX_CACHE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or data.get("fp") != _index_fingerprint():
            return 0
        msig0 = _msig_tuple(data.get("msig"))
        docs = dict(data.get("docs") or {})
    except FileNotFoundError:
        return 0
    except (OSError, ValueError, TypeError, IndexError, RecursionError) as e:
        logger.info("recall index cache unreadable (%s); it will be rebuilt", e)
        return 0
    n = 0
    for h, ent in docs.items():
        if h in _doc_cache or not isinstance(ent, list) or len(ent) != 3:
            continue
        toks, words, surf = ent
        if not (all(isinstance(x, list) and all(isinstance(t, str) for t in x)
                    for x in (toks, words)) and isinstance(surf, (dict, type(None)))):
            continue
        _doc_cache[h] = [toks, set(words), surf, msig0 if surf is not None else None]
        n += 1
    _index_cache_dirty = False
    return n


def _save_index_cache(c: "_Corpus") -> None:
    """Write the derived data of `c` (best-effort; callable outside the lock)."""
    global _index_cache_dirty
    if not _INDEX_CACHE_ON:
        return
    current = c.sig[1:] if c is not None else None
    docs = {}
    for h in list(c.hashes):
        ent = _doc_cache.get(h)
        if ent is not None:
            docs[h] = [ent[0], sorted(ent[1]), ent[2] if ent[3] == tuple(current) else None]
    payload = {"fp": _index_fingerprint(), "msig": _msig_json(tuple(current)), "docs": docs}
    try:
        os.makedirs(os.path.dirname(_INDEX_CACHE_PATH), mode=0o700, exist_ok=True)
        tmp = f"{_INDEX_CACHE_PATH}.{os.getpid()}.{threading.get_ident()}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _INDEX_CACHE_PATH)
        _index_cache_dirty = False
    except OSError as e:
        logger.info("could not write recall index cache %s: %s", _INDEX_CACHE_PATH, e)


def _store_changed() -> None:
    """Text/vectors changed in a way the cache cannot patch: rebuild on next use."""
    global _store_gen
    _store_gen += 1


def _store_added(uid: str, ids) -> None:
    """New memories were stored for `uid` (caller holds _store_lock): append them
    to the cached corpus instead of rebuilding it from the whole store (a rebuild
    cost ~0.4 s at ~2k memories, paid by the first read after EVERY write).
    Falls back to a rebuild whenever the append cannot be done exactly."""
    global _store_gen
    c = _corpus_cache.get(uid)
    # appending to a cache that a delete or edit already outdated would mark it current
    # again, and with it the text that is gone
    if c is not None and c.sig[0] != _store_gen:
        del _corpus_cache[uid]
        c = None
    _store_gen += 1
    ids = [i for i in ids or [] if i and i != "N/A"]
    if c is None or not ids:
        return
    try:
        ok = _corpus_append(c, ids)
    except Exception as e:
        logger.debug("incremental corpus update failed (%s); rebuilding", e)
        ok = False
    if ok:
        c.sig = (_store_gen,) + tuple(c.sig[1:])
    else:
        _corpus_cache.pop(uid, None)


def _corpus_append(c: "_Corpus", ids) -> bool:
    """Append memories to a cached corpus exactly as a rebuild would have placed
    them (rebuilds order by created_at, so only memories newer than the newest
    cached one can be appended; anything else -> False -> rebuild)."""
    import numpy as np
    new = [i for i in ids if i not in c.pos]
    if not new:
        return True
    if c.emb is None:
        return False
    data = m.vector_store.collection.get(ids=new, include=["embeddings", "metadatas"])
    got = list(data.get("ids") or [])
    metas = list(data.get("metadatas") or [])
    embs = data.get("embeddings")
    if sorted(got) != sorted(new) or embs is None:
        return False
    last = c.created.get(c.ids[-1], "") if c.ids else ""
    rows = sorted(range(len(got)), key=lambda k: ((metas[k] or {}).get("created_at") or "",
                                                  got[k]))
    for k in rows:
        md = metas[k] or {}
        if md.get("user_id") != c.uid or (md.get("created_at") or "") < last:
            return False
    alias_map = _projects.all_keys()
    known = _entity_vocab(c.uid)
    if (tuple(sorted(alias_map.items())), tuple(sorted(known))) != tuple(c.sig[1:]):
        return False
    msig = ((tuple(sorted(alias_map.items())), tuple(sorted(known))), alias_map, known)
    vecs = []
    for k in rows:
        md, mid = metas[k] or {}, got[k]
        text = md.get("data") or ""
        h = _thash(text)
        toks, words, surf = _doc_derived(text, h, msig)
        i = len(c.ids)
        c.ids.append(mid)
        c.texts.append(text)
        c.created[mid] = md.get("created_at") or ""
        c.updated[mid] = md.get("updated_at") or ""
        c.pos[mid] = i
        c.hashes.append(h)
        c.tokens.append(toks)
        c.tsets.append(set(toks))
        c.index.add(toks)
        c.mentions.append(set(surf))
        for e, name in surf.items():
            c.ent_names.setdefault(e, name)
            c.ent_mems.setdefault(e, []).append(i)
        for sk, forms in translit_map(words=words).items():
            slot = c.translit.setdefault(sk, {})
            for tk, surface in forms.items():
                slot.setdefault(tk, surface)
        vecs.append(embs[k])
    mat = np.asarray(vecs, dtype=np.float32)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    c.emb = np.vstack([c.emb, mat / norms])
    c.hubs = hubs_of(c.ent_mems, len(c.ids))
    return True


def _normtext(c: "_Corpus", i: int) -> str:
    """norm_key of a memory's text, computed once per corpus (was per query)."""
    nt = c.__dict__.setdefault("normtext", [])
    while len(nt) < len(c.ids):
        nt.append(None)
    if nt[i] is None:
        nt[i] = norm_key(c.texts[i])
    return nt[i]


def _naming(c: "_Corpus", scope_keys: set, alias_map: dict) -> set:
    """The memories (by index) that say the name of a project of this scope
    (names_project), looked up once per corpus and scope."""
    key = frozenset(scope_keys)
    known = c.__dict__.setdefault("named", {}).setdefault(key, {"upto": 0, "said": set()})
    for i in range(known["upto"], len(c.ids)):
        nt = _normtext(c, i)
        if any(k in nt for k in key) and names_project(c.texts[i], key, alias_map):
            known["said"].add(i)
    known["upto"] = len(c.ids)
    return known["said"]


def _scope_test(c: "_Corpus", meta: dict, scope_keys: set, shared: set, alias_map: dict):
    """scope_class() that also reads the text, as a function of the index of a memory: one
    that names the project belongs to it whatever its tags are ('in'; 'shared' when it is
    filed under another configured project). A tag can be an area (auth, database) just as
    well as a project."""
    tkeys, naming = _tag_keys(meta), _naming(c, scope_keys, alias_map)
    by_tags = {}                                # a store has few different sets of tags

    def scope_of(i: int) -> str:
        keys = tkeys.get(c.ids[i], frozenset())
        cls = by_tags.get(keys)
        if cls is None:
            cls = by_tags[keys] = scope_class(keys, scope_keys, shared)
        if cls == "in" or i not in naming:
            return cls
        return "shared" if cls == "out" and any(k in alias_map for k in keys) else "in"
    return scope_of


def _left_out(c: "_Corpus", meta: dict, left: dict, shared: set) -> dict:
    """Summary of the memories in `left` (index -> what keeps it out of the answer):
    {count, reasons, tags}, the tags only of what the project scope keeps out."""
    reasons, counts = {}, {}
    for i, why in left.items():
        reasons[why] = reasons.get(why, 0) + 1
        for t in (meta["tags"].get(c.ids[i]) or []) if why == "scope" else ():
            counts[t] = counts.get(t, 0) + 1
    tags = {t: n for t, n in counts.items() if norm_key(t) not in shared}
    out = {"count": len(left), "reasons": reasons} if left else {}
    if tags:
        out["tags"] = dict(sorted(tags.items(), key=lambda kv: -kv[1])[:8])
    return out


def _tag_keys(meta: dict) -> dict:
    """{memory id: frozenset of normalized tag keys}, cached per sidecar version
    for the shared read copy."""
    shared = meta is _meta_state["meta"]
    key = _meta_state["version"]
    if shared and _meta_state.get("tagkeys_v") == key:
        return _meta_state["tagkeys"]
    out = {mid: frozenset(norm_key(t) for t in ts or []) for mid, ts in meta.get("tags", {}).items()}
    if shared:
        _meta_state["tagkeys"], _meta_state["tagkeys_v"] = out, key
    return out


def _visibility(c: "_Corpus", meta: dict) -> list:
    """Per memory (status, interval start, interval end, created start, gaps) for the
    current sidecar version -- the date-parsing part of the visibility test,
    cached instead of redone for every memory on every query."""
    shared = meta is _meta_state["meta"]
    key = (_meta_state["version"], datetime.date.today().isoformat(), len(c.ids))
    cached = c.__dict__.get("vis")
    if shared and cached and cached[0] == key:
        return cached[1]
    smap, links = meta.get("status", {}), links_of(meta)
    rows = []
    for mid in c.ids:
        start, end, _ = interval(mid, meta, c.created, links)
        born = parse_when(c.created.get(mid))
        rows.append((status_of(smap, mid), start, end, born[0] if born else None,
                     links[1].get(mid)))
    if shared:
        c.vis = (key, rows)
    return rows


def _visible_row(row, view: dict) -> bool:
    """Is a memory (its _visibility row) visible in this view?"""
    st, start, end, born, gaps = row
    mode = view["mode"]
    if mode == "status":
        return st in view["statuses"]
    if mode == "all":
        return True
    if mode == "as_of" and view.get("all"):
        return born is None or born < view["window"][1]
    if mode == "current":
        # (a clock that was set back must not hide what was stored just before)
        return st == "active" and overlaps(None if start == born else start, end, view["window"])
    lo, hi = view["window"]
    if start is not None:
        lo = max(lo, start)
    if end is not None:
        hi = min(hi, end)
    return lo < hi and not in_gap(gaps, (lo, hi))


def _hidden_by(row, view: dict) -> str:
    """What hides a memory that _visible_row() leaves out, in a word for the answer."""
    st, start = row[:2]
    if view["mode"] != "current":
        return view["mode"]
    if st != "active":
        return st
    return "not_started" if start is not None and start >= view["window"][1] else "expired"


class _Corpus:
    pass


def _entity_vocab(uid: str) -> dict:
    aux = _get_aux()
    if not aux:
        return {}
    try:
        projects = _projects.all_keys()       # a project's old name is no entity of its own
        return {e["norm"]: e["name"] for e in aux.entities(uid)
                if norm_key(projects.get(e["norm"], e["norm"])) == e["norm"]}
    except Exception as e:
        logger.debug("entity vocabulary unavailable: %s", e)
        return {}


def _corpus(uid: str) -> "_Corpus":
    """All of uid's memories with vectors + derived indexes, cached per store
    generation (and per alias/entity vocabulary, which shapes the mentions)."""
    import numpy as np
    alias_map = _projects.all_keys()
    known = _entity_vocab(uid)
    sig = (_store_gen, tuple(sorted(alias_map.items())), tuple(sorted(known)))
    c = _corpus_cache.get(uid)
    if c is not None and c.sig == sig:
        return c
    data = m.vector_store.collection.get(where={"user_id": uid},
                                         include=["embeddings", "metadatas"])
    ids = list(data.get("ids") or [])
    metas = list(data.get("metadatas") or [])
    embs = data.get("embeddings")
    order = sorted(range(len(ids)), key=lambda k: ((metas[k] or {}).get("created_at") or "",
                                                   ids[k]))
    c = _Corpus()
    c.sig = sig
    c.uid = uid
    c.ids = [ids[k] for k in order]
    c.texts = [((metas[k] or {}).get("data") or "") for k in order]
    c.created = {ids[k]: (metas[k] or {}).get("created_at") or "" for k in order}
    c.updated = {ids[k]: (metas[k] or {}).get("updated_at") or "" for k in order}
    c.pos = {mid: i for i, mid in enumerate(c.ids)}
    c.hashes = [_thash(t) for t in c.texts]
    msig = ((tuple(sorted(alias_map.items())), tuple(sorted(known))), alias_map, known)
    derived = [_doc_derived(t, h, msig) for t, h in zip(c.texts, c.hashes)]
    c.tokens = [d[0] for d in derived]
    vocab = set()
    for d in derived:
        vocab |= d[1]
    c.translit = translit_map(words=vocab)
    c.tsets = [set(t) for t in c.tokens]
    c.index = recall.LexicalIndex(c.tokens)
    if embs is not None and len(ids):
        mat = np.asarray([embs[k] for k in order], dtype=np.float32)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        c.emb = mat / norms
    else:
        c.emb = None
    surf = [d[2] for d in derived]
    c.mentions = [set(s_) for s_ in surf]
    c.ent_names = {}
    for s_ in surf:
        for k, v in s_.items():
            c.ent_names.setdefault(k, v)
    c.ent_names.update(known)
    c.ent_mems = {}
    for i, ents in enumerate(c.mentions):
        for e in ents:
            c.ent_mems.setdefault(e, []).append(i)
    c.hubs = hubs_of(c.ent_mems, len(c.ids))
    _corpus_cache[uid] = c
    if _index_cache_dirty and uid == DEFAULT_USER and _INDEX_CACHE_ON:
        threading.Thread(target=_save_index_cache, args=(c,), name="index-cache-write",
                         daemon=True).start()
    return c


def _embed_queries(texts: list):
    import numpy as np
    model = getattr(m.embedding_model, "model", None)
    if model is not None and hasattr(model, "encode"):
        arr = model.encode(texts, convert_to_numpy=True, normalize_embeddings=True,
                           show_progress_bar=False)
        return np.asarray(arr, dtype=np.float32).reshape(len(texts), -1)
    rows = np.asarray([m.embedding_model.embed(t, "search") for t in texts], dtype=np.float32)
    n = np.linalg.norm(rows, axis=1, keepdims=True)
    n[n == 0] = 1.0
    return rows / n


def _dense_scores(c: "_Corpus", qa: dict, query: str) -> list:
    """Cosine of every memory to the query: max over the content-only query and a
    glossary-translated variant (slightly discounted)."""
    import numpy as np
    if c.emb is None or not c.ids:
        return []
    main = qa["content_text"] if qa["cut"] and qa["content_text"] else query
    variants = [main]
    if qa["translated"] and qa["translated"] != main:
        variants.append(qa["translated"])
    q = _embed_queries(variants)
    sims = c.emb @ q.T
    best = sims[:, 0]
    if sims.shape[1] > 1:
        best = np.maximum(best, sims[:, 1] - 0.02)
    return [float(x) for x in best]


def _view(as_of: str = "", include_superseded: bool = False, status: str = "") -> dict:
    """Which memories are visible: 'current' (active + valid now, the default),
    'as_of' (valid during that day/instant, status irrelevant), 'all', or one
    explicit status bucket."""
    if status:
        return {"mode": "status", "statuses": (status,), "label": f"status={status}"}
    if as_of:
        return {"mode": "as_of", "window": query_window(as_of), "all": include_superseded,
                "label": f"as_of={as_of}"}
    if include_superseded:
        return {"mode": "all", "label": "all (incl. superseded/expired)"}
    now = datetime.datetime.now().astimezone()
    return {"mode": "current", "window": (now, now + datetime.timedelta(microseconds=1)),
            "label": "current"}


def _query_keys(text: str) -> set:
    """norm keys of identifiers and words in a query (for tag/project mentions)."""
    low = (text or "").lower()
    keys = {norm_key(x) for x in re.findall(r"[a-z0-9]+(?:[._/:\-][a-z0-9]+)+", low)}
    keys |= {norm_key(x) for x in re.findall(r"[a-z0-9]+|[가-힣]+", low)}
    keys.discard("")
    return keys


def _feedback_priors(uid: str, c: "_Corpus", cand: list, qkeys: set, project_key: str) -> dict:
    """Bounded rank adjustment from EXPLICIT feedback only (never from reads).
    useful/irrelevant apply to the same question (concept-key Jaccard >= 0.5) in
    the same project scope; wrong/outdated/correction apply to every question.
    Feedback is bound to the memory version it was given for: once the text
    changes (e.g. it was corrected), the old judgement stops counting."""
    aux = _get_aux()
    if not aux or not cand:
        return {}
    try:
        rows = aux.active_feedback(uid, [c.ids[i] for i in cand])
    except Exception as e:
        logger.debug("feedback lookup skipped: %s", e)
        return {}
    per = {}
    for r in rows:
        i = c.pos.get(r["memory_id"])
        if i is None or (r["text_hash"] and r["text_hash"] != c.hashes[i]):
            continue
        sig = r["signal"]
        if sig in ("wrong", "correction"):
            w = -1.5
        elif sig == "outdated":
            w = -1.0
        else:
            if (r["project"] or "") != (project_key or ""):
                continue
            j = recall.jaccard(set(json.loads(r["query_keys"] or "[]")), qkeys)
            if j < 0.5:
                continue
            w = (1.0 if sig == "useful" else -1.5) * j
        per[i] = per.get(i, 0.0) + w
    return {i: recall.P_FEEDBACK_MAX * math.tanh(v) for i, v in per.items()}


def _relations(aux, uid: str) -> list:
    """aux.relations() between the names projects have NOW: a relation keeps the name it was
    recorded under. One between two names of a single project says nothing here."""
    projects, out = _projects.all_keys(), []
    for r in aux.relations(uid):
        for side in ("src", "dst"):
            name = projects.get(r[f"{side}_norm"])
            if name and norm_key(name) != r[f"{side}_norm"]:
                r[f"{side}_norm"], r[f"{side}_name"] = norm_key(name), name
        if r["src_norm"] != r["dst_norm"]:
            out.append(r)
    return out


def _explicit_edges(uid: str, c: "_Corpus", allowed: set, view: dict) -> tuple:
    """Explicit relations as adjacency (both directions), keeping only evidence
    that is visible and still the text the relation was read from."""
    aux = _get_aux()
    edges, stale = {}, 0
    if not aux:
        return edges, stale
    try:
        rels = _relations(aux, uid)
    except Exception as e:
        logger.debug("relations unavailable: %s", e)
        return edges, stale
    window = view.get("window")
    for r in rels:
        if window and (r["valid_from"] or r["valid_to"]):
            rs = parse_when(r["valid_from"])
            re_ = parse_when(r["valid_to"])
            if not overlaps(rs[0] if rs else None, re_[0] if re_ else None, window):
                continue
        ev = []
        for mid, h in r["evidence"]:
            i = c.pos.get(mid)
            if i is None or i not in allowed:
                continue
            if h and h != c.hashes[i]:
                stale += 1
                continue
            ev.append(i)
        if not ev:
            continue
        edges.setdefault(r["src_norm"], []).append((r["dst_norm"], r["predicate"], ev))
        edges.setdefault(r["dst_norm"], []).append((r["src_norm"], f"~{r['predicate']}", ev))
    return edges, stale


def _rank_v2(query: str, uid: str, *, view: dict, meta: dict = None, tags: str = "",
             project: str = "", mem_type: str = "", origin: str = "", min_conf: str = "",
             since: str = "", until: str = "", changed_since: str = "", layer: str = "",
             gate: str = "strict", relations: bool = True) -> dict:
    """Score every visible memory of `uid` for `query` (caller holds _store_lock).

    tags     strict tag filter (search_memories semantics), each tag expanded
             with its configured aliases
    project  recall scope: memories tagged for the project or an alias or naming it,
             plus untagged / shared-tag ones; memories tagged for something else are
             out (an explicit relation from in-scope evidence can still reach them)
    gate     'strict', 'tiered' (recall_context: strict -> ranked, lenient-only ->
             weak), 'lenient' (search_memories), 'none'

    `ranked` cleared the gate. `weak` (to be shown after it, marked as such) is what
    comes closest when nothing or only one memory did; `left_out` counts what would
    have cleared it but for the scope, a filter or its validity.
    """
    meta = meta if meta is not None else _meta_view()
    c = _corpus(uid)
    out = {"ranked": [], "weak": [], "candidates": 0, "rejected": 0, "strong": 0, "scope": {},
           "corpus": c, "analysis": None, "stale_evidence": 0, "left_out": {}}
    if not c.ids:
        return out
    tagmap, typemap = meta.get("tags", {}), meta.get("types", {})
    provmap, confmap = meta.get("provenance", {}), meta.get("confidence", {})
    shared = _projects.shared_keys()
    alias_map = _projects.all_keys()
    scope_keys, canon, aliases, implicit = set(), "", [], False
    qkeys_raw = _query_keys(query)
    if project:
        canon, aliases = _projects.resolve(project)
        scope_keys = _projects.scope_keys(project)
    elif _IMPLICIT_SCOPE:
        named = sorted({alias_map[k] for k in qkeys_raw if k in alias_map})
        if named:
            implicit = True
            for p_ in named:
                scope_keys |= _projects.scope_keys(p_)
            canon = named[0] if len(named) == 1 else ""
            aliases = [a for p_ in named for a in _projects.resolve(p_)[1]]
    tag_keys = _projects.expand_tags(normalize_tags(tags)) if tags else set()
    tkeys = _tag_keys(meta)
    all_tag_keys = set().union(*tkeys.values()) if tkeys else set()
    hint_keys = set()
    for k in qkeys_raw:
        if k in alias_map:
            hint_keys |= _projects.scope_keys(alias_map[k])
        elif k in all_tag_keys and k not in shared and len(k) >= 3:
            hint_keys.add(k)
    if scope_keys:
        hint_keys = set()
    # configured names/aliases (and the scope itself) say WHERE, not WHAT: they are
    # cut from the content; an unconfigured tag mentioned in the query stays content
    removable = scope_keys | {k for k in qkeys_raw if k in alias_map}
    qa = analyze_query(query, removable, _gidx, c.translit)
    for cpt in qa["concepts"]:        # tag names in the query rank, but are not coverage
        if norm_key(cpt.surface) in hint_keys or (cpt.weight < 1.0 and any(
                norm_key(cpt.surface) in k for k in hint_keys)):
            cpt.cov_weight = 0.0
    out["analysis"] = qa
    out["scope"] = {"project": canon or None, "aliases": aliases,
                    "tags": sorted(tag_keys), "hints": sorted(hint_keys), "view": view["label"]}
    if implicit:
        out["scope"]["implicit"] = True
    want_type = mem_type or ""
    min_rank = CONFIDENCE_RANK.get(min_conf, 0)
    want_layer = layer or ""
    temporal = bool(since or until or changed_since)

    visible_any, cand, cls_of = set(), [], {}
    vis = _visibility(c, meta)
    filtered = bool(want_type or origin or min_conf or want_layer or temporal or tag_keys)
    scope_of = _scope_test(c, meta, scope_keys, shared, alias_map) if scope_keys else None

    def filtered_by(mid: str) -> str:
        """The filter of this call that leaves a visible memory out, '' for none."""
        if want_type and typemap.get(mid) != want_type:
            return "mem_type"
        if origin and (provmap.get(mid) or {}).get("origin") != origin:
            return "origin"
        if min_conf and CONFIDENCE_RANK.get(confmap.get(mid), 0) < min_rank:
            return "min_confidence"
        if want_layer and effective_layer(mid, meta) != want_layer:
            return "layer"
        if temporal:
            cdate = date_of(c.created.get(mid))
            if since and cdate < since:
                return "since"
            if until and (not cdate or cdate > until):
                return "until"
            if changed_since and date_of(c.updated.get(mid) or c.created.get(mid)) < changed_since:
                return "changed_since"
        if tag_keys and not (tkeys.get(mid, frozenset()) & tag_keys):
            return "tags"
        return ""

    left, outside = {}, False     # index -> condition that leaves the memory out
    for i, mid in enumerate(c.ids):
        reason = (_hidden_by(vis[i], view) if not _visible_row(vis[i], view)
                  else filtered_by(mid) if filtered else "")
        if reason:
            left[i] = reason
            continue
        visible_any.add(i)
        if scope_of:
            cls_of[i] = scope_of(i)
            if cls_of[i] == "out":
                left[i], outside = "scope", True
                continue
        cand.append(i)

    dense = _dense_scores(c, qa, query)
    stats = recall.robust_stats(dense) if dense else (0.0, 1.0)
    # (matches outside the scope are always counted, others that are left out only when
    # nothing else matches well: see below)
    lex, cov, hits = c.index.score(qa["concepts"], None if outside or not left else set(cand))
    event_q = qa["event"]
    priors = {}
    for i in cand:
        mid = c.ids[i]
        p = recall.layer_prior(effective_layer(mid, meta), event_q)
        mkeys = tkeys.get(mid, frozenset())
        if scope_keys:
            p += recall.P_PROJECT if cls_of.get(i) == "in" else recall.P_SHARED
        elif hint_keys:
            if mkeys & hint_keys or any(k in _normtext(c, i) for k in hint_keys if len(k) >= 4):
                p += recall.P_PROJECT
            elif mkeys and not mkeys <= shared:
                p += recall.P_OTHER_PROJECT
        priors[i] = p
    project_key = canon or ""
    qconcepts = concept_keys(query, _gidx)
    for i, v in _feedback_priors(uid, c, cand, qconcepts, project_key).items():
        priors[i] = priors.get(i, 0.0) + v
    fb = {i: v for i, v in priors.items()}  # snapshot for "why" (incl. layer/project)

    scored = recall.fuse(cand, dense, lex, cov, priors, stats)
    graph = {}
    if relations and _GRAPH_DEPTH > 0 and qa["concepts"]:
        base = {d["idx"]: d["gate"] for d in scored}     # absolute evidence only
        start = {k for k in mention_keys(query, alias_map, {k: k for k in c.ent_mems})
                 if k in c.ent_mems}
        if canon:
            start.add(norm_key(canon))
        for k in hint_keys:
            if k in alias_map:
                start.add(norm_key(alias_map[k]))
        explicit, out["stale_evidence"] = _explicit_edges(uid, c, visible_any, view)
        start |= {k for k in explicit if k in qkeys_raw or k in start}
        if start:
            # mention edges stay inside the scope; explicit relations (a deliberate
            # client assertion) may lead to visible evidence outside it
            reached = spread(start, c.mentions, c.ent_mems, set(cand), base, explicit,
                             depth=_GRAPH_DEPTH, decay=0.6, gate=recall.F_GATE, hubs=c.hubs,
                             visible_explicit=visible_any, names=c.ent_names)
            for i, (a, via) in reached.items():
                graph[i] = (recall.P_GRAPH_MAX * a, via)
            cset = set(cand)
            extra = [i for i in graph if i not in cset and i in visible_any]
            if extra:
                for i in extra:
                    priors[i] = 0.0
                scored = recall.fuse(cand + extra, dense, lex, cov, priors, stats)
            for d in scored:
                g = graph.get(d["idx"])
                if g:
                    d["score"] += g[0]
                    d["graph"], d["via"] = g
            scored.sort(key=lambda d: (-d["score"], d["idx"]))
    ranked, near, strong = [], [], 0
    small = len(c.ids) < recall.MIN_GATE_DOCS     # too few memories for crowd statistics
    cset_all = set(cand)

    def clears(d: dict) -> bool:
        """The strict bar, on the evidence of the memory itself."""
        if small:
            return d["cov"] >= recall.COV_GATE or bool(dense) and (
                dense[d["idx"]] >= recall.RAW_COS_GATE)
        return recall.is_relevant(d)

    for d in scored:
        strict = clears(d)
        if not qa["concepts"] or gate == "none" or (small and gate == "lenient"):
            ok = True
        elif small:
            ok = strict
        else:
            # under a project HINT (unscoped query naming a project), a memory tagged
            # for another project must clear the strict bar even in lenient mode
            strict_here = gate in ("strict", "tiered") or (
                hint_keys and d["prior"] <= recall.P_OTHER_PROJECT + 1e-9)
            ok = strict if strict_here else recall.is_relevant(d, lenient=True)
            if not ok and d.get("graph"):
                # multi-hop evidence still needs a term in common with the question
                ok = strict = d["cov"] > 0 and d["gate"] + d["graph"] >= recall.F_GATE * 0.8
        i = d["idx"]
        if not ok:
            near.append(d)
            continue
        strong += strict
        why = []
        if d["z"] >= 2.0:
            why.append(f"semantic z={d['z']:.1f}")
        terms = hits(i)
        if terms:
            why.append("terms: " + ",".join(terms[:4]))
        if fb.get(i):
            why.append(f"prior {fb[i]:+.2f}")
        d.update(id=c.ids[i], text=c.texts[i], why=why)
        ranked.append(d)

    def about(i):
        """What a memory applies to: its projects (aliases resolved), its status and period,
        and the day of an event. Copies that differ in this are separate facts."""
        mid = c.ids[i]
        day = date_of(c.created.get(mid)) if effective_layer(mid, meta) == "episodic" else ""
        return (_consolidation_scope(tagmap.get(mid) or [], alias_map), vis[i][0],
                _duplicate_window(mid, meta, c.created), day)

    head, tail = ranked[:40], ranked[40:]          # copies: looked for at the top only
    kept, dups = recall.dedup(head, {d["idx"]: c.tsets[d["idx"]] for d in head},
                              cos_fn=(lambda a, b: float(c.emb[a] @ c.emb[b]))
                              if c.emb is not None else None, about=about)
    kept += tail
    for d in kept:
        copies = dups.get(d["idx"], [])
        if copies:
            # The newest one stands for all of them: a value can change and change back, and
            # with the older date it would look outdated.
            copies = [d["idx"], *copies]
            newest = max(copies, key=lambda j: c.created.get(c.ids[j]) or "")
            copies.remove(newest)
            d.update(id=c.ids[newest], text=c.texts[newest])
        d["duplicates"] = [c.ids[j] for j in copies]
    out.update(ranked=kept, candidates=len(cand), rejected=len(near), strong=strong)

    # Matches that a condition of this call leaves out: "not stored" would be wrong.
    missed, areas = [], []
    if left and (outside or not strong):
        if not outside:
            lex, cov, _ = c.index.score(qa["concepts"], lexical=False)      # just to count them
        seen = {d["idx"] for d in ranked}                  # reached by an explicit relation
        floor = min(recall.RAW_COS_GATE, stats[0] + (recall.Z_DENSE_ONLY - 0.5) * stats[1])
        maybe = [i for i in left if i not in seen and (left[i] == "scope" or not strong) and (
            cov.get(i) or bool(dense) and dense[i] >= floor)]
        for d in recall.fuse(maybe, dense, lex, cov, {}, stats, relevant_only=not small):
            d["clears"] = clears(d) or recall.is_relevant(d)
            if d["clears"]:
                missed.append(d)
            # a tag that is no configured project may be an area of this one (auth, database)
            if left[d["idx"]] == "scope" and recall.is_relevant(d, lenient=True) and not (
                    tkeys.get(c.ids[d["idx"]], frozenset()) - shared) & set(alias_map):
                d["outside"] = True
                areas.append(d)

    partial = bool(kept) and max(d["cov"] for d in kept) < recall.COV_HALF
    if not strong or len(kept) < 2 or partial:
        # Nothing or a single memory cleared the bar, or none that says half of what was
        # asked: add what comes closest.
        chosen = {}                             # text -> results shown with it
        for d in kept:
            chosen.setdefault(recall.said(d["text"]), []).append(d)

        def distinct(cands, n: int) -> list:
            """The first n of `cands` that say something not shown yet (of copies the newest
            one, as above; looked for at the top only)."""
            got = []
            for k, d in enumerate(cands):
                if len(got) >= n and k >= 40:
                    break
                mid, text = c.ids[d["idx"]], c.texts[d["idx"]]
                same = chosen.setdefault(recall.said(text), [])
                twin = next((t for t in same if about(t["idx"]) == about(d["idx"])), None)
                if twin is not None:
                    if mid == twin["id"] or mid in twin["duplicates"]:
                        continue                # met before, in an earlier list
                    twin["duplicates"].append(mid)
                    if any(twin is g for g in got) and (
                            c.created.get(mid, "") > c.created.get(twin["id"], "")):
                        twin["duplicates"][-1] = twin["id"]
                        twin.update(id=mid, text=text)
                elif len(got) < n:
                    d.update(id=mid, text=text, why=["weak match"], duplicates=[])
                    same.append(d)
                    got.append(d)
            return got

        near = [d for d in near if d["idx"] in cset_all]
        near = [d for d in near if d["prior"] > recall.P_OTHER_PROJECT + 1e-9] or near
        # first the ones that share a word with the question and miss the bar by little
        weak = distinct([d for d in near if d["cov"] > 0 and recall.is_relevant(d, lenient=True)],
                        2 - len(kept)) if gate == "tiered" else []
        if not strong:
            weak += distinct([d for d in areas if d["clears"]], recall.WEAK_FILL)
        if len(kept) < 2:
            if kept or weak:                      # only ones that stand out
                rest = [d for d in near if (d["z"] >= recall.Z_FILL or small and d["cov"] > 0)
                        and not any(d is w for w in weak)]
            else:                                 # nothing so far: the closest ones
                rest = sorted(near + areas, key=lambda d: -d["score"])
            weak += distinct(recall.in_turns(rest, lambda d: is_korean(c.texts[d["idx"]])),
                             recall.WEAK_FILL - len(kept) - len(weak))
        shown_in = {is_korean(d["text"]) for d in kept + weak}
        if partial and recall.WEAK_FILL and len(shown_in) == 1:
            # They may all be about the subject and miss the point, because the answer is in
            # the other language, which the embedder rates lower: add the best one of those.
            weak += distinct((d for d in near if (small or d["z"] >= 0 or d["cov"] > 0) and (
                is_korean(c.texts[d["idx"]]) not in shown_in)), 1)
        out["weak"] = weak
        shown = {mid for d in weak for mid in (d["id"], *d["duplicates"])}
        missed = [d for d in missed if c.ids[d["idx"]] not in shown]
    out["left_out"] = _left_out(c, meta, {d["idx"]: left[d["idx"]] for d in missed}, shared)
    return out


def _search_rows(res: dict) -> list:
    """What search_memories lists of a _rank_v2 result: [{id, memory, weak: mark}]."""
    rows = [{"id": d["id"], "memory": d["text"]} for d in res["ranked"][:SEARCH_TOPK]]
    return rows + [{"id": d["id"], "memory": d["text"], "weak": _weak_mark(d.get("outside"))}
                   for d in res["weak"][:max(0, SEARCH_TOPK - len(rows))]]


def _apply_rerank(res: dict, query: str, mode: str) -> dict:
    """Optionally re-order the top relevant candidates with the cross-encoder.
    Runs OUTSIDE the store lock (it only reads copied texts). Never changes which
    memories are relevant; on any problem the light order stays."""
    info = dict(_reranker.status())
    info["applied"] = False
    if mode == "off" or (mode == "auto" and not _reranker.enabled):
        info["reason"] = "off"
        res["reranker"] = info
        return res
    ranked = res["ranked"]
    top = ranked[:_RERANK_TOPN]
    if len(top) < 2:
        info["reason"] = "fewer than 2 candidates"
        res["reranker"] = info
        return res
    qa = res.get("analysis") or {}
    q = qa.get("content_text") or query
    terms = {t for cpt in qa.get("concepts", []) for t in cpt.alts}
    texts = [extract_evidence(d["text"], terms, 160, doc_tokens)[0] for d in top]
    scores = _reranker.score(q, texts)
    info.update(_reranker.status())
    if scores is None:
        info["reason"] = "fallback: " + (_reranker.error or _reranker.state)
        res["reranker"] = info
        return res
    order = sorted(range(len(top)), key=lambda k: -scores[k])
    n = len(top)
    for rank, k in enumerate(order):
        top[k]["rerank"] = round(scores[k], 4)
        top[k]["score"] += _W_RERANK * (1.0 - rank / (n - 1))
    top.sort(key=lambda d: (-d["score"], d["idx"]))
    res["ranked"] = top + ranked[_RERANK_TOPN:]
    info["applied"] = True
    res["reranker"] = info
    return res


def _item_meta(mid: str, meta: dict, c: "_Corpus", view: dict) -> dict:
    """Compact metadata of one memory for structured output (empty fields left
    out so the payload stays small)."""
    out = {}
    t = (meta.get("types") or {}).get(mid)
    if t:
        out["type"] = t
    layer_ = effective_layer(mid, meta)
    if layer_ != "semantic":
        out["layer"] = layer_
    created_map = c.created if c else {}
    st = status_of(meta.get("status", {}), mid)
    if st != "active":
        out["status"] = st
    elif view.get("mode") != "current" and not_current(mid, meta, created_map):
        out["validity"] = not_current(mid, meta, created_map)      # expired | not_started
    tags = (meta.get("tags") or {}).get(mid)
    if tags:
        out["tags"] = list(tags)
    created = (c.created.get(mid) if c else "") or ""
    if created:
        out["created"] = date_of(created)
    v = (meta.get("validity") or {}).get(mid) or {}
    if v.get("from") or v.get("to") or view.get("mode") == "as_of":
        start, end, _ = interval(mid, meta, created_map)

        def bound(given, when):        # a plain date as it was set, a time of day in local time
            p = parse_when(given)
            return given if p and p[1] and p[0] == when else local_iso(when)
        if v.get("from"):
            out["valid_from"] = bound(v["from"], start)
        elif view.get("mode") == "as_of":
            out["valid_from"] = local_day(_iso_dt(start))
        if end is not None:
            out["valid_to"] = bound(v.get("to"), end)
    p = (meta.get("provenance") or {}).get(mid) or {}
    if p.get("origin"):
        out["origin"] = p["origin"]
    if p.get("source"):
        out["source"] = p["source"]
    conf = (meta.get("confidence") or {}).get(mid)
    if conf:
        out["confidence"] = conf
    if mid in set(meta.get("pinned") or []):
        out["pinned"] = True
    return out


def _weak_mark(outside=False) -> str:
    return "(weak match, outside the scope)" if outside else "(weak match)"


_WEAK_ONLY = ("closest WEAK matches below -- verify before relying on them, else say it is "
              "not stored")


def _render_item(it: dict) -> str:
    bits = []
    if it.get("pinned"):
        bits.append("📌")
    kind = it.get("type") or ""
    if it.get("layer") and it["layer"] not in ("semantic", "core"):
        kind = f"{kind}·{it['layer']}" if kind else it["layer"]
    if kind:
        bits.append(f"[{kind}]")
    if it.get("status"):
        bits.append(f"⚠️{it['status'].upper()}")
    if it.get("validity"):
        bits.append("⌛EXPIRED" if it["validity"] == "expired" else "⏳NOT VALID YET")
    when = it.get("created", "")
    if it.get("valid_from") or it.get("valid_to"):
        when = (f"valid {local_day(it.get('valid_from')) or '…'}→"
                f"{local_day(it.get('valid_to')) or '…'}")
    if when:
        bits.append(f"({when})")
    if it.get("match") == "weak":
        bits.insert(0, _weak_mark(it.get("outside_scope")))
    head = f"{it['rank']}. [id: {it['id']}]" + (" " + " ".join(bits) if bits else "")
    tail = ""
    if it.get("truncated"):
        tail += f" [+{max(0, it.get('chars', len(it['text'])) - len(it['text']))} chars]"
    if it.get("tags"):
        tail += "  " + " ".join(f"#{t}" for t in it["tags"])
    if it.get("via"):
        tail += f"  ↳ {it['via']}"
    return f"{head} {it['text']}{tail}"


_LEFT_OUT_OLD = {"superseded": "superseded", "retired": "retired", "expired": "expired",
                 "not_started": "not valid yet"}


def _left_out_note(left: dict, old: str = "include_superseded=True shows them") -> str:
    """One line for an answer without a strong match: how many memories do match but are
    left out by this call, and how to see them ('' when there are none)."""
    if not left:
        return ""
    bits = []
    for why, n in left["reasons"].items():
        if why == "scope":
            tags = ", ".join(f"{t} {k}" for t, k in (left.get("tags") or {}).items())
            bits.append(f"{n} outside this project scope (tags: {tags}; use project=<name>)")
        elif why not in _LEFT_OUT_OLD:
            bits.append(f"{n} by {why}")
    past = [f"{n} {_LEFT_OUT_OLD[why]}" for why, n in left["reasons"].items()
            if why in _LEFT_OUT_OLD]
    if past:
        bits.append(f"{', '.join(past)} ({old})")
    return f"⚠️ Matching but left out: {'; '.join(bits)}. Do not call it \"not stored\"."


def _render_recall_text(data: dict, text_ids: int | None = None) -> str:
    """Compact text rendering of a recall_context result (what a text-only MCP
    client shows the model). Deterministic for a given result."""
    sc = data.get("scope") or {}
    scope_bits = []
    if sc.get("project"):
        al = sc.get("aliases") or []
        scope_bits.append(f"project {sc['project']}" + (f" (+{', '.join(al)})" if al else ""))
    if sc.get("tags"):
        scope_bits.append("tags " + ",".join(sc["tags"]))
    if sc.get("hints"):
        scope_bits.append("hint " + ",".join(sc["hints"]))
    if sc.get("view") and sc["view"] != "current":
        scope_bits.append(sc["view"])
    scope = (" [" + "; ".join(scope_bits) + "]") if scope_bits else ""
    b, om = data["budget"], data["omitted"]
    left_out = _left_out_note(data.get("left_out")) if data["no_answer"] else ""
    if data["no_answer"] and not data["items"] and not om["count"]:
        return (f"🧠 No relevant memory for '{data['query']}'{scope} "
                f"({data.get('candidates', 0)} checked, none cleared the relevance bar). "
                + (left_out or "Say it is not stored rather than guessing."))
    if data["no_answer"]:
        lines = [f"🧠 No strong match for '{data['query']}'{scope}; {_WEAK_ONLY}. "
                 f"~{b['used_estimate']}/{b['token_budget']} tokens (estimate)"]
    else:
        lines = [f"🧠 Recall '{data['query']}'{scope} — {len(data['items'])} shown, "
                 f"~{b['used_estimate']}/{b['token_budget']} tokens (estimate)"]
    lines += [_render_item(it) for it in data["items"]]
    if left_out:
        lines.append(left_out)
    if om["count"]:
        reasons = ", ".join(f"{k} {v}" for k, v in sorted(om["reasons"].items()))
        n_ids = text_ids if text_ids is not None else data.get("_text_ids", _OMIT_TEXT_IDS)
        shown_ids = om["ids"][:n_ids]
        lines.append(f"… {om['count']} more relevant omitted ({reasons})"
                     + (": " + ", ".join(shown_ids) if shown_ids else "")
                     + (" …" if len(om["ids"]) > len(shown_ids) else ""))
    if data.get("next"):
        lines.append(f"→ {data['next']}")
    return "\n".join(lines)


_BUDGET_MARGIN = 0.9      # pack to 90%: the client's tokenizer differs from the estimate
_WEAK_ITEM_TOKENS = 90    # a weak match is a hint: its key sentences are enough
_MIN_ITEM_TOKENS = 40     # below this much budget left no further item can fit
_est_text = functools.lru_cache(maxsize=4096)(estimate_tokens)
_OMIT_TEXT_IDS = 6        # omitted ids listed in the TEXT (structured lists up to 10)


def _fit_text(data: dict, budget: int) -> int:
    """Make the rendered text fit the budget after packing: list fewer omitted ids
    in the text, then move the last items to `omitted`. Returns how many omitted
    ids the text may list. (Packing reserves only a little for the omitted line;
    with many omissions the id list alone is ~150 tokens.)"""
    n_ids = _OMIT_TEXT_IDS
    data["budget"]["used_estimate"] = budget            # widest header while fitting
    item_lines = {it["id"]: _est_text(_render_item(it)) for it in data["items"]}
    for _ in range(64):
        rest = _render_recall_text({**data, "items": []}, n_ids)
        if estimate_tokens(rest) + sum(item_lines[it["id"]] for it in data["items"]) <= budget \
                and estimate_tokens(_render_recall_text(data, n_ids)) <= budget:
            break
        if data["omitted"]["count"] and n_ids > 0:
            n_ids -= 1
            continue
        if not data["items"]:
            break
        it = data["items"].pop()
        om = data["omitted"]
        om["ids"].insert(0, it["id"])
        del om["ids"][_OMIT_LIST_MAX:]
        om["count"] += 1
        om["reasons"]["budget"] = om["reasons"].get("budget", 0) + 1
        n_ids = _OMIT_TEXT_IDS
    return n_ids
def _fit_structured(data: dict, budget: int) -> None:
    """budget_scope='both': after packing, the JSON payload must fit as well (the
    omitted-id list, hints and budget fields are added after the items were
    costed). List fewer omitted ids (they stay counted), then drop the last items
    into the omitted count. The fixed envelope (~250 tokens) is the floor."""
    def size():
        return _json_tokens({k: v for k, v in data.items() if k != "_text_ids"})
    om = data["omitted"]
    for _ in range(64):
        if size() <= budget:
            return
        if om["ids"]:
            om["ids"].pop()
            om["ids_listed"] = len(om["ids"])
            continue
        if not data["items"]:
            break
        data["items"].pop()
        om["count"] += 1
        om["reasons"]["budget"] = om["reasons"].get("budget", 0) + 1
    if not data["items"] and om["count"]:
        data["budget"]["too_small"] = True
        data["next"] = ("token_budget too small for any text with budget_scope='both': "
                        "raise it, or use get_memories(ids=...)")


# The heuristic over-counts JSON punctuation: measured estimate/actual ~1.22 (median,
# o200k and cl100k) on recall payloads, so JSON estimates are scaled back by that.
_JSON_FACTOR = 1.2


def _json_tokens(obj) -> int:
    return int(estimate_tokens(json.dumps(obj, ensure_ascii=False)) / _JSON_FACTOR) + 1
_OMIT_LIST_MAX = 10       # ids listed for omitted items (all are counted)


def _pack(data: dict, cands: list, budget: int, max_items: int, terms: set,
          explain: bool = False, scope: str = "text") -> dict:
    """Fill data['items'] within the token budget, cutting long memories down to
    their most relevant sentences. The budget bounds the TEXT content (what a
    text-reading client shows the model); scope='both' bounds the larger of the
    text and the JSON payload. What does not fit is listed (ids) in
    data['omitted'] so the client can fetch it with get_memories. A budget too
    small for any text yields ids only (budget.too_small)."""
    def cost(text: str, obj) -> int:
        t = estimate_tokens(text)
        return max(t, _json_tokens(obj)) if scope == "both" else t

    def item_cost(it) -> int:
        # header/tail estimated per item, the (possibly long) text memoized by value:
        # recomputing it for every candidate made packing the slowest step
        if scope == "both":
            return cost(_render_item(it), it)
        return estimate_tokens(_render_item({**it, "text": ""})) + _est_text(it["text"])

    limit = int(budget * _BUDGET_MARGIN)
    data["items"] = []
    data["omitted"] = {"count": 0, "ids": [], "reasons": {}}

    def omit(cand, why):
        if len(data["omitted"]["ids"]) < _OMIT_LIST_MAX:
            data["omitted"]["ids"].append(cand["id"])
        data["omitted"]["reasons"][why] = data["omitted"]["reasons"].get(why, 0) + 1
        data["omitted"]["count"] += 1

    head = _render_recall_text({**data, "no_answer": False,
                                "budget": {**data["budget"], "used_estimate": budget}})
    used = cost(head, {k: v for k, v in data.items() if k != "items"}) + 25
    def fill_in(cand) -> bool:
        return cand["meta"].get("match") == "weak" and not data["no_answer"]

    if used + 40 > limit:
        for cand in cands:
            if fill_in(cand):
                break
            if data["omitted"]["count"] < 3:
                omit(cand, "budget")
            else:
                data["omitted"]["count"] += 1
                data["omitted"]["reasons"]["budget"] += 1
        data["budget"]["too_small"] = True
        return data
    cap = max(60, int(limit * 0.5))
    for cand in cands:
        if fill_in(cand) and (len(data["items"]) >= max_items
                              or limit - used < _MIN_ITEM_TOKENS):
            break                               # no room next to the strong ones: not missed
        item_cap = min(cap, _WEAK_ITEM_TOKENS) if cand["meta"].get("match") == "weak" else cap
        if len(data["items"]) >= max_items:
            omit(cand, "max_items")
            continue
        if limit - used < _MIN_ITEM_TOKENS:     # budget spent: count the rest, no costing
            omit(cand, "budget")
            continue
        it = {"id": cand["id"], "rank": len(data["items"]) + 1, "text": cand["text"],
              "truncated": False, "score": round(cand["score"], 2), **cand["meta"]}
        if explain and cand.get("why"):
            it["why"] = cand["why"][:3]
        if cand.get("via"):
            it["via"] = cand["via"][:80] if explain else "relation"
        if cand.get("duplicates"):
            it["duplicates"] = cand["duplicates"][:3]
        remaining = limit - used
        full = item_cost(it)
        if full <= min(remaining, item_cap):
            data["items"].append(it)
            used += full
            continue
        shell_it = {**it, "text": "", "truncated": True, "chars": len(cand["text"])}
        allow = min(remaining, item_cap) - item_cost(shell_it)
        if allow < 15:
            omit(cand, "budget")
            continue
        c2 = remaining + 1
        for _try in range(3):           # shrink until the rendered item really fits
            snippet, cut = extract_evidence(cand["text"], terms, allow, doc_tokens)
            it["text"], it["truncated"] = snippet, bool(cut)
            if cut:
                it["chars"] = len(cand["text"])
            c2 = item_cost(it)
            if c2 <= remaining or allow <= 15:
                break
            allow = max(15, allow - (c2 - remaining) - 3)
        if c2 > remaining:
            omit(cand, "budget")
            continue
        data["items"].append(it)
        used += c2
    return data


def _recall_context_impl(query: str, project: str = "", token_budget: int = 0,
                         user_id: str = "", tags: str = "", mem_type: str = "",
                         layer: str = "", as_of: str = "", include_superseded: bool = False,
                         max_items: int = 0, expand_relations: bool = True,
                         rerank: str = "auto", record_access: bool = True,
                         explain: bool = False, budget_scope: str = "text") -> dict:
    """recall_context without the MCP wrapper (also used by the prompts, the
    benchmark and the tests). Returns the structured result."""
    uid = _user_id(user_id)
    budget = int(token_budget) if token_budget and int(token_budget) > 0 else RECALL_BUDGET
    budget = max(40, min(budget, 20000))
    max_items = int(max_items) if max_items and int(max_items) > 0 else RECALL_MAX_ITEMS
    norm_t = normalize_type(mem_type)
    if norm_t is None:
        raise ValueError(f"unknown mem_type '{mem_type}' (valid: {', '.join(MEMORY_TYPES)})")
    if layer and layer not in MEMORY_LAYERS:
        raise ValueError(f"unknown layer '{layer}' (valid: {', '.join(MEMORY_LAYERS)})")
    view = _view(as_of, include_superseded)
    with _store_lock:
        meta = _meta_view()
        res = _rank_v2(query, uid, view=view, meta=meta, tags=tags, project=project,
                       mem_type=norm_t, layer=layer, gate="tiered", relations=expand_relations)
        c = res["corpus"]
        for d in res["ranked"] + res["weak"]:
            d["meta"] = _item_meta(d["id"], meta, c, view)
    res = _apply_rerank(res, query, rerank)
    qa = res.get("analysis") or {"concepts": []}
    terms = {t for cpt in qa["concepts"] for t in cpt.alts}
    scope = {k: v for k, v in res["scope"].items() if v not in (None, [], "")}
    if as_of:
        scope["as_of"] = as_of
    data = {
        "query": query, "scope": scope,
        "items": [], "omitted": {"count": 0, "ids": [], "reasons": {}},
        "budget": {"token_budget": budget, "used_estimate": 0, "structured_estimate": 0,
                   "estimator": "heuristic-v1",
                   "applies_to": "text+structured" if budget_scope == "both" else "text"},
        "no_answer": not res["ranked"], "candidates": res["candidates"],
        "rejected": res["rejected"], "pipeline": "v2",
    }
    rr = res.get("reranker") or {}
    if rerank != "off" and (rr.get("applied") or _reranker.enabled):
        data["reranker"] = {k: v for k, v in rr.items() if v not in (None, "")}
    if res["left_out"]:
        data["left_out"] = res["left_out"]
    # the closest memories, labelled and kept short, rather than a false "no answer"
    for d in res["ranked"]:
        d["meta"]["match"] = "strong"
    for d in res["weak"]:
        d["meta"]["match"] = "weak"
        if d.get("outside"):
            d["meta"]["outside_scope"] = True
    if res["ranked"] or res["weak"]:
        _pack(data, res["ranked"] + res["weak"], budget, max_items, terms, explain,
              "both" if budget_scope == "both" else "text")
        if any(it["truncated"] for it in data["items"]) or data["omitted"]["count"]:
            ids = [it["id"] for it in data["items"] if it["truncated"]] + data["omitted"]["ids"]
            data["next"] = ("get_memories(ids=...) with the ids above for the full text"
                            if ids else "")
            if data["budget"].get("too_small"):
                data["next"] = "token_budget too small for any text: raise it, or " + data["next"]
    if not data["omitted"]["count"]:
        data["omitted"] = {"count": 0, "ids": [], "reasons": {}}
    n_ids = _OMIT_TEXT_IDS
    if not data["budget"].get("too_small"):
        n_ids = _fit_text(data, budget)
        if data["omitted"]["count"] and not data.get("next"):
            data["next"] = "get_memories(ids=...) with the ids above for the full text"
        if budget_scope == "both":
            data["budget"]["used_estimate"] = budget        # widest value while fitting
            _fit_structured(data, budget)
            n_ids = min(n_ids, len(data["omitted"]["ids"]))
    text = _render_recall_text(data, n_ids)
    data["budget"]["used_estimate"] = estimate_tokens(text)
    data["_text_ids"] = n_ids        # internal: how the text lists omissions (not output)
    data["budget"]["structured_estimate"] = _json_tokens(
        {k: v for k, v in data.items() if k != "_text_ids"})
    if record_access and data["items"]:
        with _store_lock:                 # usage stats only; never a ranking signal
            _record_access([it["id"] for it in data["items"] if it.get("match") != "weak"])
    return data


@_text_tool()
@_full_only(" (see set_validity)")
def add_memory(text: str, user_id: str = "", tags: str = "", mem_type: str = "",
               origin: str = "", source: str = "", confidence: str = "",
               supersedes: str = "", force: bool = False, layer: str = "",
               valid_from: str = "", valid_to: str = "") -> str:
    """Store ONE durable fact the moment it appears (decision, preference, config
    value, path/identifier, environment quirk, recurring command) -- one atomic,
    self-contained fact per call; never secrets. Returns the new id plus nearby
    existing memories: if the new fact refines one, call update_memory instead; if
    it REPLACES older ones, pass their ids in `supersedes` (comma/space-separated)
    so they leave normal recall in the same call -- prose such as "this corrects
    the earlier note" leaves both ranking (superseded memories are never deleted;
    see search_memories(include_superseded=True)). `force=True` bypasses the
    optional near-duplicate gate (off by default).
    Optional: `tags` (e.g. a project name, for later scoping), `mem_type` (one of
    fact, preference, decision, instruction, goal, commitment, relationship,
    context, event, learning, observation, artifact, error), provenance `origin`
    (explicit | inferred | imported) + free-text `source`, `confidence` (low |
    medium | high), `layer` (semantic | episodic | procedural | working; a one-off
    run log -> episodic, a temporary task note -> working) and valid time
    `valid_from` / `valid_to` (see set_validity). Unknown values are dropped with a
    warning; the memory is still stored. `user_id` defaults to the default user."""
    if not text.strip():
        return "❌ Nothing stored: the text is empty."
    uid = _user_id(user_id)
    extra_warnings = []
    norm_layer = normalize_layer(layer)
    if norm_layer is None:
        extra_warnings.append(f"⚠️ Ignored unknown layer '{layer}'. Valid: "
                              f"{', '.join(SETTABLE_LAYERS)}.")
        norm_layer = ""
    vf, vt = normalize_when(valid_from), normalize_when(valid_to)
    if vf is None or vt is None or check_validity(vf or "", vt or ""):
        extra_warnings.append(f"⚠️ Ignored invalid validity ({valid_from!r} → {valid_to!r}); "
                              "send it as YYYY-MM-DD, from before to."
                              if _TOOLSET == "lean" else
                              f"⚠️ Ignored invalid validity ({valid_from!r} → {valid_to!r}); "
                              "set it later with set_validity.")
        vf = vt = ""
    norm_type = normalize_type(mem_type)
    type_warning = None
    if norm_type is None:                     # non-empty but not a recognized type
        type_warning = (f"⚠️ Ignored unknown type '{mem_type}'. Valid types: "
                        f"{', '.join(MEMORY_TYPES)}. Stored WITHOUT a type — set "
                        f"one later with set_memory_type(id, type).")
        norm_type = ""
    norm_origin = normalize_origin(origin)
    origin_warning = None
    if norm_origin is None:                   # non-empty but not a recognized origin
        origin_warning = (f"⚠️ Ignored unknown origin '{origin}'. Valid origins: "
                          f"{', '.join(PROVENANCE_ORIGINS)}. Stored WITHOUT an origin.")
        norm_origin = ""
    norm_conf = normalize_confidence(confidence)
    conf_warning = None
    if norm_conf is None:                     # non-empty but not a recognized level
        conf_warning = (f"⚠️ Ignored unknown confidence '{confidence}'. Valid: "
                        f"{', '.join(CONFIDENCE_LEVELS)}. Stored WITHOUT a confidence.")
        norm_conf = ""
    source = (source or "").strip()
    sup_ids = [t for t in re.split(r"[,\s]+", str(supersedes or "").strip()) if t]

    def _sim(r):
        s = r.get("score")
        return None if s is None else 1.0 - s  # cosine distance -> similarity

    try:
        superseded = []
        with _store_lock:
            # Dense nearest EXISTING memories (computed BEFORE the add) so we can
            # flag near-duplicates and nudge reconciliation instead of piling up.
            related = _dense_search(text, uid, RELATED_TOPK)
            top_sim = _sim(related[0]) if related else None

            # The gate: a near-duplicate must say what it replaces, or that it is
            # genuinely new. Nothing is stored on refusal.
            if (_DUP_GATE and not sup_ids and not force
                    and top_sim is not None and top_sim >= _DUP_GATE_THRESHOLD):
                dup, shown = related[0], _meta_view()
                did, links = dup.get("id", "N/A"), links_of(shown)
                born = {r.get("id"): r.get("created_at") or "" for r in related}
                state = not_current(did, shown, born, links=links)
                by = links[0].get(did, [""])[0]
                if state in ("expired", "not_started"):
                    side = "valid_to" if state == "expired" else "valid_from"
                    again = "" if _TOOLSET == "lean" else (
                        f"set_validity(\"{did}\", {side}=\"none\")"
                        if (shown["validity"].get(did) or {}).get(side[6:]) else
                        f"set_memory_layer(\"{did}\", \"semantic\")")      # working, and over
                elif state == "superseded" and by:
                    again = f"supersede_memory(\"{did}\", \"{by}\")"
                else:
                    again = f"set_status(\"{did}\", \"active\")" if state else ""
                lines = [
                    f"⛔ Not stored — this is a near-duplicate of an existing memory "
                    f"(cosine {top_sim:.2f} ≥ {_DUP_GATE_THRESHOLD}).",
                    f"   [id: {did}]{_mark(shown, did, born[did], links)} {dup.get('memory', '(empty)')}",
                    "",
                    "Pick one and call again:",
                    *([f"  • That fact holds AGAIN    → {again}"] if again else []),
                    f"  • It REPLACES that memory  → add_memory(text=…, supersedes=\"{did}\")",
                    f"  • It only REFINES it       → update_memory(\"{did}\", merged_text)",
                    "  • It is genuinely NEW      → add_memory(text=…, force=True)",
                ]
                others = [r for r in related[1:] if (_sim(r) or 0) >= _DUP_GATE_THRESHOLD]
                if others:
                    lines.append("")
                    lines.append("Other near-duplicates (supersedes takes several ids):")
                    for r in others:
                        lines.append(f"  • [sim {(_sim(r) or 0):.2f}] [id: {r.get('id','N/A')}]"
                                     f"{_mark(shown, r.get('id'), born[r.get('id')], links)} "
                                     f"{r.get('memory', '(empty)')}")
                return "\n".join(lines)

            if sup_ids:
                missing = [o for o in sup_ids if _memory_text(o) is None]
                if missing:
                    return (f"❌ Nothing stored: no memory with id(s) "
                            f"{', '.join(missing)} to supersede. Re-check the ids "
                            f"(search_memories returns them).")
                new = {"validity": {"new": {"from": vf, "to": vt}}, "layers": {"new": norm_layer}}
                gone = not_current("new", new, {})
                if gone:          # hiding the old fact would leave nothing in its place
                    old, (start, end, _) = ", ".join(sup_ids), interval("new", new, {})
                    return ("❌ Nothing stored: the new memory " + (
                        f"stopped being valid on {moment(end)}"
                        + ("" if vt else " (layer working is short-lived; counted from valid_from)")
                        + f", so it cannot replace {old} now. "
                        "Store it without supersedes." if gone == "expired" else
                        f"is not valid before {moment(start)}; until then {old} still holds. Store "
                        "it without supersedes and call " + (
                            f"supersede_memory(new id, '{sup_ids[0]}') then."
                            if _TOOLSET == "lean" else
                            f"set_validity('{sup_ids[0]}', valid_to='{vf}').")))

            norm = normalize_tags(tags)
            labels = _labels(norm, norm_type, norm_origin, source, norm_conf, norm_layer,
                             vf, vt, sup_ids)
            note = ""
            if labels:
                meta = _load_meta()
                new_id = _journaled({"op": "add", "user": uid, "since": _utc_now(),
                                     "items": [{"text": text, "labels": labels}]},
                                    lambda: _put_memory(uid, text))
                _store_added(uid, [new_id])
                superseded = apply_labels(meta, new_id, labels)
                _holds_journal(meta)
                note = _finish_change(meta)
            else:
                _meta_view()
                if _meta_state["error"] is not None:      # refuse like every other change
                    raise _meta_state["error"]
                new_id = _put_memory(uid, text)
                _store_added(uid, [new_id])
                _core_tick()
            if superseded:
                extra_warnings.append(_after_change(meta, [new_id, *superseded]).strip())
            elif labels.get("validity") or labels.get("layers"):
                extra_warnings.append(_hidden_note(meta, new_id).replace(" ", "⏳ ", 1))
            shown = _meta_view()                  # to mark what no longer holds below
            links = links_of(shown)
            for r in related:
                r["mark"] = _mark(shown, r.get("id"), r.get("created_at") or "", links)

        typestr = f" [{norm_type}]" if norm_type else ""
        if norm_origin and source:
            provstr = f" «{norm_origin} · {source}»"
        elif norm_origin:
            provstr = f" «{norm_origin}»"
        elif source:
            provstr = f" «↤ {source}»"
        else:
            provstr = ""
        confstr = f" (conf: {norm_conf})" if norm_conf else ""
        tagstr = (" " + " ".join(f"#{t}" for t in norm)) if norm else ""
        out = [f"✅ Stored (id: {new_id}){typestr}{provstr}{confstr}{tagstr}: {text}{note}"]
        for w in (type_warning, origin_warning, conf_warning, *extra_warnings):
            if w:
                out.append(w)
        if superseded:
            out.append(f"⚠️→✅ Superseded {len(superseded)} older memory(ies): "
                       f"{', '.join(superseded)}. They are hidden from normal recall "
                       f"but still stored (include_superseded=True to see them).")
        already = [o + (f" (by {links[0][o][0]})" if links[0].get(o) else "")
                   for o in sup_ids if o not in superseded]
        if already:
            out.append(f"ℹ️ Already superseded, left as-is: {', '.join(already)}")
        if top_sim is not None and top_sim >= _DUP_THRESHOLD and not sup_ids:
            # only reachable with force=True or the gate disabled
            dup = related[0]
            out.append(f"\n⚠️ LIKELY DUPLICATE of [id: {dup.get('id', 'N/A')}]{dup['mark']} "
                       f"(cosine {top_sim:.2f}): {dup.get('memory', '(empty)')}")
            reason = "you passed force=True" if force else "the near-duplicate gate is disabled"
            out.append(f"→ Stored anyway because {reason}. If it actually "
                       "replaces that memory, run supersede_memory(new_id, that id).")
        if related:
            out.append("\n🔎 Nearest existing memories (cosine) — if your new fact "
                       "duplicates / updates / contradicts any, reconcile it:")
            for r in related:
                sim = _sim(r)
                simstr = f"{sim:.2f}" if sim is not None else "?"
                out.append(f"  • [sim {simstr}] [id: {r.get('id', 'N/A')}]{r['mark']} "
                           f"{r.get('memory', '(empty)')}")
            out.append("→ update_memory(id, merged_text) to refine/merge, or "
                       "supersede_memory(new_id, id) if this new fact replaced it.")
        return "\n".join(out)
    except Exception as e:
        return f"❌ Save failed: {e}"


_ITEM_FIELDS = ("text", "tags", "mem_type", "origin", "source", "confidence", "layer",
                "valid_from", "valid_to")


def _parse_item(it: dict) -> dict:
    """One batch item, normalized. Lenient: an unknown value or field is dropped with a
    warning, the memory is still stored."""
    warnings = [f"unknown field '{k}' ignored" for k in it if k not in _ITEM_FIELDS]

    def norm(fn, field, what):
        value = fn(it.get(field))
        if value is None:
            warnings.append(f"unknown {what} '{it.get(field)}' ignored")
        return value or ""
    r = {"id": None, "text": (str(it.get("text") or "")).strip(), "warnings": warnings,
         "dup": None, "tags": normalize_tags(it.get("tags")),
         "type": norm(normalize_type, "mem_type", "type"),
         "origin": norm(normalize_origin, "origin", "origin"),
         "source": (str(it.get("source") or "")).strip(),
         "conf": norm(normalize_confidence, "confidence", "confidence")}
    layer = norm(normalize_layer, "layer", "layer")
    vf, vt = normalize_when(it.get("valid_from")), normalize_when(it.get("valid_to"))
    if vf is None or vt is None or check_validity(vf or "", vt or ""):
        warnings.append("invalid validity ignored")
        vf = vt = ""
    r["labels"] = _labels(r["tags"], r["type"], r["origin"], r["source"], r["conf"], layer, vf, vt)
    return r


def _add_many(items: list, uid: str) -> list:
    """Add many memories under a SINGLE lock pass (one meta load/save). `items` is a
    list of dicts: text (required) plus the optional _ITEM_FIELDS. Returns one result
    per item: {id, text, type, origin, source, conf, tags, warnings, dup}, plus `error`
    when it was NOT stored; an item with no text is skipped (id=None, no error). One
    failing item does not stop the others, and what was stored has its labels saved, so
    a caller sends only the failed ones again. Raises only when nothing was stored.
    Shared by the add_memories tool and the file-ingest CLI."""
    out = [_parse_item(it) for it in items]
    todo = [r for r in out if r["text"]]
    for r in out:
        if not r["text"]:
            r["warnings"] = ["empty text — skipped"]
    if not todo:
        return out
    with _store_lock:
        meta = _load_meta()
        write_journal(META_PATH, {"op": "add", "user": uid, "since": _utc_now(), "items": [
            {"text": r["text"], "labels": r["labels"]} for r in todo]})
        for r in todo:
            try:
                near = _dense_search(r["text"], uid, 1)
                if near and near[0].get("score") is not None and \
                        (1.0 - near[0]["score"]) >= _DUP_THRESHOLD:
                    r["dup"] = near[0].get("id")
                r["id"] = _put_memory(uid, r["text"])
            except Exception as e:
                r["error"] = str(e) or type(e).__name__
                continue
            _store_added(uid, [r["id"]])
            apply_labels(meta, r["id"], r["labels"])
            if r["labels"].get("validity") or r["labels"].get("layers"):
                hidden = _hidden_note(meta, r["id"]).strip()
                r["warnings"] += [hidden] if hidden else []
        _holds_journal(meta)
        note = _finish_change(meta).strip()
    if note:
        for r in todo:
            if r["id"] and r["labels"]:
                r["warnings"].append(note.removeprefix("⚠️ "))
    return out


def _inline_labels(mtype: str, origin: str, source: str, conf: str, tags: list) -> str:
    """Build the ' [type] «origin · source» (conf: x) #tags' label suffix from raw
    values (the batch/CLI counterpart of the _fmt_* map helpers)."""
    typestr = f" [{mtype}]" if mtype else ""
    if origin and source:
        provstr = f" «{origin} · {source}»"
    elif origin:
        provstr = f" «{origin}»"
    elif source:
        provstr = f" «↤ {source}»"
    else:
        provstr = ""
    confstr = f" (conf: {conf})" if conf else ""
    tagstr = (" " + " ".join(f"#{t}" for t in tags)) if tags else ""
    return f"{typestr}{provstr}{confstr}{tagstr}"


@_text_tool()
def add_memories(items_json: str, user_id: str = "") -> str:
    """Batch counterpart of add_memory in one locked pass. `items_json` is a JSON
    array of objects with a required `text` and add_memory's optional fields
    (`tags`, `mem_type`, `origin`, `source`, `confidence`, `layer`), e.g.
    [{"text":"We deploy on Fridays","mem_type":"decision"}]. Lenient: bad fields
    are dropped with a warning, items without text are skipped. Returns the new
    ids and near-duplicate flags to reconcile."""
    try:
        items = json.loads(items_json)
    except (ValueError, TypeError) as e:
        return f"❌ items_json is not valid JSON: {e}"
    if not isinstance(items, list) or not items:
        return "❌ items_json must be a non-empty JSON array of objects."
    if any(not isinstance(it, dict) for it in items):
        return "❌ each item must be a JSON object with at least a 'text' field."
    uid = _user_id(user_id)
    try:
        results = _add_many(items, uid)
    except Exception as e:
        return f"❌ Batch add failed: {e}"
    stored = [r for r in results if r.get("id")]
    failed = [i for i, r in enumerate(results, 1) if r.get("error")]
    skipped = len(results) - len(stored) - len(failed)
    dups = [r for r in stored if r.get("dup")]
    counts = [f"{len(failed)} FAILED"] * bool(failed) + [f"{skipped} skipped"] * bool(skipped)
    lines = [f"{('⚠️' if stored else '❌') if failed else '✅'} Stored {len(stored)}/{len(results)} "
             "memories" + (f" ({', '.join(counts)})" if counts else "") + ":"]
    for i, r in enumerate(results, 1):
        if r.get("error"):
            lines.append(f"  {i}. ❌ NOT stored — {r['error']}: {r['text']}")
            continue
        if not r.get("id"):
            lines.append(f"  {i}. ⏭️  skipped — {'; '.join(r.get('warnings') or [])}")
            continue
        label = _inline_labels(r["type"], r["origin"], r["source"], r["conf"], r["tags"])
        lines.append(f"  {i}. [id: {r['id']}]{label}: {r['text']}")
        for w in r.get("warnings") or []:
            lines.append(f"       ⚠️ {w}")
    if failed:
        lines.append(f"\n→ Send ONLY item(s) {', '.join(map(str, failed))} again; the others are "
                     "stored with their labels.")
    if dups:
        lines.append(f"\n⚠️ {len(dups)} look like near-duplicates of existing memories "
                     f"(cosine ≥ {_DUP_THRESHOLD}); review and reconcile:")
        with _store_lock:
            meta, born = _meta_view(), _created_of({r["dup"] for r in dups})
            marks = {mid: _mark(meta, mid, ts or "") for mid, ts in born.items()}
        for r in dups:
            lines.append(f"  • [id: {r['id']}] ≈ [id: {r['dup']}]{marks[r['dup']]}: {r['text']}")
    return "\n".join(lines)


def _apply_update(meta: dict, memory_id: str, text: str) -> None:
    """Replace a memory's text, its prior text on disk first. Shared by update_memory,
    restore_memory and consolidation. Adds the history entry to `meta`; the caller then
    persists it (_finish_change). Raises when the text did not change."""
    before = _existing(memory_id)
    entry = _version_entry(memory_id, "update", before)
    _journaled({"op": "update", "id": memory_id, "entry": entry},
               lambda: _change_text(memory_id, text, before))
    push_history(meta, memory_id, entry, _HISTORY_DEPTH)
    _holds_journal(meta)


def _core_after_edit(meta: dict, mid: str) -> str:
    return _after_change(meta, [mid]) if mid in meta["pinned"] else ""


@_text_tool()
def update_memory(memory_id: str, text: str) -> str:
    """Replace an existing memory's content (by id) with refined or merged text.
    Use this during reconciliation when new information updates/merges an existing
    memory, so you don't create duplicates. The prior text is archived to the
    memory's history first (no silent overwrite); see memory_history /
    restore_memory."""
    if not text.strip():
        return ("❌ Nothing changed: the new text is empty. To remove a memory use "
                "delete_memory.")
    try:
        with _store_lock:
            meta = _load_meta()
            _apply_update(meta, memory_id, text)
            note = _finish_change(meta) + _core_after_edit(meta, memory_id)
        return f"✅ Updated memory '{memory_id}': {text}{note}"
    except Exception as e:
        return f"❌ Update failed: {e}"


@_text_tool()
@_tells_degraded
def search_memories(query: str, user_id: str = "", tags: str = "", mem_type: str = "",
                    origin: str = "", min_confidence: str = "",
                    since: str = "", until: str = "", changed_since: str = "",
                    include_superseded: bool = False, status: str = "",
                    project: str = "", as_of: str = "", layer: str = "",
                    full_text: bool = False) -> str:
    """Search the user's long-term memory (shared by all their clients) and return
    matches WITH ids. Prefer recall_context for a budgeted, structured answer;
    use this to browse with filters. Korean and English are matched across
    languages, project tags expand to their aliases, and clearly irrelevant hits
    are dropped. Filters (all AND): `tags` (any of), `project` (project + aliases
    + shared tags), `mem_type`, `origin`, `min_confidence`, created `since` /
    `until`, `changed_since` (YYYY-MM-DD), `layer`, `as_of` (what was valid then).
    Only CURRENT memories by default; `include_superseded=True` or `status`
    (active | superseded | retired) shows stale ones, flagged.
    The answer is capped at MEM0_SEARCH_BUDGET (default 1500) estimated tokens of
    memory text: long memories are cut to their key sentences with
    "[+N chars: get_memories(id)]", results past the budget are listed by id;
    `full_text=True` returns every text in full (the pre-budget output)."""
    try:
        uid = _user_id(user_id)
        want = set(normalize_tags(tags))
        want_type = normalize_type(mem_type)
        if want_type is None:
            return (f"❌ Unknown memory type '{mem_type}'. Valid types: "
                    f"{', '.join(MEMORY_TYPES)} (or omit mem_type).")
        want_origin = normalize_origin(origin)
        if want_origin is None:
            return (f"❌ Unknown origin '{origin}'. Valid origins: "
                    f"{', '.join(PROVENANCE_ORIGINS)} (or omit origin).")
        want_conf = normalize_confidence(min_confidence)
        if want_conf is None:
            return (f"❌ Unknown confidence '{min_confidence}'. Valid: "
                    f"{', '.join(CONFIDENCE_LEVELS)} (or omit min_confidence).")
        since_d, until_d, changed_d = parse_date(since), parse_date(until), parse_date(changed_since)
        for label, raw, val in (("since", since, since_d), ("until", until, until_d),
                                ("changed_since", changed_since, changed_d)):
            if val is None:
                return f"❌ Invalid {label} date '{raw}'. Use YYYY-MM-DD."
        want_status = normalize_status(status)
        if want_status is None:
            return (f"❌ Unknown status '{status}'. Valid: "
                    f"{', '.join(MEMORY_STATUSES)} (or omit status).")
        if layer and layer not in MEMORY_LAYERS:
            return f"❌ Unknown layer '{layer}'. Valid: {', '.join(MEMORY_LAYERS)} (or omit layer)."
        try:
            v2_view = _view(as_of, include_superseded, want_status)
        except ValueError as e:
            return f"❌ {e}"
        if want_status:
            allowed = (want_status,)            # explicit bucket wins
        elif include_superseded:
            allowed = tuple(MEMORY_STATUSES)    # show everything
        else:
            allowed = DEFAULT_SEARCH_STATUSES   # current truth only
        min_rank = CONFIDENCE_RANK.get(want_conf, 0)
        temporal = bool(since_d or until_d or changed_d)
        with _store_lock:
            meta = _meta_view()
            tagmap = meta.get("tags", {})
            statusmap = meta.get("status", {})
            # Skip the status pass entirely while nothing has been marked -- the
            # whole existing store reads as active, so filtering would be a no-op
            # that only costs a bigger search pool.
            status_filtering = bool(statusmap) and set(allowed) != set(MEMORY_STATUSES)
            need_filter = bool(want or want_type or want_origin or want_conf
                               or temporal or status_filtering)
            typemap = meta.get("types", {})
            provmap = meta.get("provenance", {})
            confmap = meta.get("confidence", {})
            tindex = _time_index(uid) if (temporal and _PIPELINE == "legacy") else {}
            res = None
            if _PIPELINE != "legacy":
                # explicit narrowing filters mean "browse this bucket": rank, don't reject
                browsing = bool(tags or want_type or want_origin or want_conf or temporal
                                or layer or want_status)
                res = _rank_v2(query, uid, view=v2_view, meta=meta, tags=tags, project=project,
                               mem_type=want_type, origin=want_origin, min_conf=want_conf,
                               since=since_d, until=until_d, changed_since=changed_d,
                               layer=layer, gate="none" if browsing else "lenient")
                results = _search_rows(res)
            elif need_filter:
                # Pull a larger pool so the post-filter still fills SEARCH_TOPK.
                pool = _semantic_search(query, uid, max(SEARCH_TOPK * 10, 100))
                results = []
                for r in pool:
                    mid = r.get("id")
                    if status_filtering and status_of(statusmap, mid) not in allowed:
                        continue
                    if want and not (want & set(tagmap.get(mid) or [])):
                        continue
                    if want_type and typemap.get(mid) != want_type:
                        continue
                    if want_origin and (provmap.get(mid) or {}).get("origin") != want_origin:
                        continue
                    if want_conf and CONFIDENCE_RANK.get(confmap.get(mid), 0) < min_rank:
                        continue
                    if temporal:
                        created_raw, updated_raw = tindex.get(mid, ("", ""))
                        cdate = date_of(created_raw)
                        chdate = date_of(updated_raw or created_raw)
                        if since_d and cdate < since_d:
                            continue
                        if until_d and (not cdate or cdate > until_d):
                            continue
                        if changed_d and chdate < changed_d:
                            continue
                    results.append(r)
                    if len(results) >= SEARCH_TOPK:
                        break
            else:
                results = _semantic_search(query, uid, SEARCH_TOPK)
            _record_access([r.get("id") for r in results if not r.get("weak")])
            pinned = set(meta["pinned"])
        scope_bits = []
        if want_type:
            scope_bits.append(f"type: {want_type}")
        if want_origin:
            scope_bits.append(f"origin: {want_origin}")
        if want_conf:
            scope_bits.append(f"min_confidence: {want_conf}")
        if since_d:
            scope_bits.append(f"since: {since_d}")
        if until_d:
            scope_bits.append(f"until: {until_d}")
        if changed_d:
            scope_bits.append(f"changed_since: {changed_d}")
        if want:
            scope_bits.append("tags: " + ", ".join(sorted(want)))
        if project:
            scope_bits.append(f"project: {project}")
        if as_of:
            scope_bits.append(f"as_of: {as_of}")
        if layer:
            scope_bits.append(f"layer: {layer}")
        if want_status:
            scope_bits.append(f"status: {want_status}")
        elif include_superseded:
            scope_bits.append("incl. superseded")
        scope = (" [" + "; ".join(scope_bits) + "]") if scope_bits else ""
        left_out = _left_out_note(res["left_out"]) if res and not res["strong"] else ""
        if not results:
            return f"🔍 No results.{scope}" + (f"\n{left_out}" if left_out else "")
        out = f"🔍 Results for '{query}'{scope}:\n\n"
        if results[0].get("weak"):
            out = f"🔍 No strong match for '{query}'{scope}; {_WEAK_ONLY}:\n\n"
        # Default answer budget (MEM0_SEARCH_BUDGET tokens, estimated, for the memory
        # texts): long memories are cut to their most relevant sentences and marked
        # with the full length + how to fetch them; results past the budget are listed
        # by id. full_text=True (or MEM0_SEARCH_BUDGET=0) gives the old full output.
        budget = 0 if full_text else _SEARCH_BUDGET
        terms = ({a for cpt in res["analysis"]["concepts"] for a in cpt.alts}
                 if res and res.get("analysis") else set(doc_tokens(query)))
        used, cap, omitted = estimate_tokens(out), max(_SEARCH_ITEM_MIN, int(budget * 0.4)), []
        born, links = res["corpus"].created if res else {}, links_of(meta)
        for i, r in enumerate(results, 1):
            mid = r.get("id")
            mark = "" if res and v2_view["mode"] == "current" else _mark(
                meta, mid, born.get(mid) or r.get("created_at") or "", links)
            pin = " 📌" if mid in pinned else ""
            weak = f" {r['weak']}" if r.get("weak") else ""
            head = f"{i}. [id: {mid or 'N/A'}]{weak}{pin}{mark}{_fmt_type(typemap, mid)} "
            text = r.get("memory", "(empty)")
            tail = (f"{_fmt_provenance(provmap, mid)}{_fmt_confidence(confmap, mid)}"
                    f"{_fmt_tags(tagmap, mid)}\n")
            line = head + text + tail
            if budget:
                remaining = budget - used
                if remaining < _SEARCH_ITEM_MIN:
                    omitted.append(mid or "N/A")
                    continue
                cost = estimate_tokens(line)
                allow = min(remaining, cap, _WEAK_ITEM_TOKENS if weak else cap)
                if cost > allow:
                    room = max(20, allow - estimate_tokens(head + tail) - 16)
                    snippet, cut = extract_evidence(text, terms, room, doc_tokens)
                    if cut:
                        line = (head + snippet + f" [+{max(0, len(text) - len(snippet))} chars:"
                                f" get_memories(\"{mid}\")]" + tail)
                    cost = estimate_tokens(line)
                used += cost
            out += line
        if left_out:
            out += f"{left_out}\n"
        if omitted:
            out += (f"… {len(omitted)} more result(s) past the {budget}-token budget: "
                    f"{', '.join(omitted)} -> get_memories(ids) or full_text=True\n")
        return out
    except Exception as e:
        return f"❌ Search failed: {e}"


@_text_tool()
@_tells_degraded
def list_memories(user_id: str = "", since: str = "", until: str = "") -> str:
    """List all memories of the user with ids and markers (📌 pinned, [type],
    «provenance», (conf), #tags); optional created-date window `since` / `until`
    (YYYY-MM-DD)."""
    try:
        since_d, until_d = parse_date(since), parse_date(until)
        for label, raw, val in (("since", since, since_d), ("until", until, until_d)):
            if val is None:
                return f"❌ Invalid {label} date '{raw}'. Use YYYY-MM-DD."
        with _store_lock:
            results = _get_all(_user_id(user_id))
            meta = _meta_view()
            pinned = set(meta["pinned"])
            tagmap = meta.get("tags", {})
            typemap = meta.get("types", {})
            provmap = meta.get("provenance", {})
            confmap = meta.get("confidence", {})
            links = links_of(meta)
        if since_d or until_d:
            kept = []
            for r in results:
                cdate = date_of(r.get("created_at"))
                if since_d and (not cdate or cdate < since_d):
                    continue
                if until_d and (not cdate or cdate > until_d):
                    continue
                kept.append(r)
            results = kept
        if not results:
            if since_d or until_d:
                return "📋 No memories in that date range."
            return "📋 No memories stored."
        bits = []
        if since_d:
            bits.append(f"since {since_d}")
        if until_d:
            bits.append(f"until {until_d}")
        scope = (" (" + ", ".join(bits) + ")") if bits else ""
        out = f"📋 Memories (total {len(results)}){scope}:\n\n"
        for i, r in enumerate(results, 1):
            mid = r.get("id")
            pin = " 📌" if mid in pinned else ""
            # list_memories shows EVERYTHING (it is an inventory, not recall), so a
            # stale entry must carry its badge or it reads as current truth here.
            out += (f"{i}. [ID: {mid or 'N/A'}]{pin}"
                    f"{_mark(meta, mid, r.get('created_at') or '', links)}{_fmt_type(typemap, mid)} "
                    f"{r.get('memory', '(empty)')}"
                    f"{_fmt_provenance(provmap, mid)}{_fmt_confidence(confmap, mid)}"
                    f"{_fmt_tags(tagmap, mid)}\n")
        return out
    except Exception as e:
        return f"❌ List failed: {e}"


def _state_of(meta: dict, mid: str, created: str) -> dict:
    """Whether, since when and until when a memory held, for the history entry of its
    deletion (_revival reads it)."""
    start, _, _ = interval(mid, meta, {**_created_of(replacers_of(mid, meta)), mid: created})
    state = {"from": _iso_dt(start) or "", "status": meta["status"].get(mid),
             "inactive_spans": meta["inactive_spans"].get(mid),
             "status_ts": meta["status_ts"].get(mid), "layers": meta["layers"].get(mid),
             "validity": meta["validity"].get(mid), "relations": relations_of(meta, mid),
             "pinned": mid in meta["pinned"]}
    return json.loads(json.dumps({k: v for k, v in state.items() if v or k == "from"}))


def _revival(state: dict) -> dict:
    """The labels that give a restored memory the state it was deleted in (apply_labels). The
    ids of what it replaced or what replaced it are looked up again: they may have been
    deleted and restored as well. What is gone for good is left out."""
    aux = _get_aux()

    def now_known(mid):
        mid = aux.current_id(mid) if aux else mid
        return mid if _payload(mid) is not None else None

    rel = state.get("relations") or {}
    own, by = dict(rel.get("own") or {}), {}
    known = {x: now_known(x) for x in {*(own.get("replaces") or ()), *(own.get("undone") or ()),
                                       *(rel.get("by") or ())}}
    if own:                                     # (its keys that are not about ids stay)
        own["replaces"] = [known[x] for x in own.get("replaces") or () if known[x]]
        for key in ("undone", "at", "retired"):
            own[key] = {known[x]: v for x, v in (own.get(key) or {}).items() if known.get(x)}
    by = {known[x]: part for x, part in (rel.get("by") or {}).items() if known[x]}
    rel = {k: v for k, v in (
        ("own", own if own.get("replaces") or own.get("undone") else None), ("by", by)) if v}
    out = {k: state[k] for k in ("status", "status_ts", "layers", "inactive_spans") if state.get(k)}
    valid = dict(state.get("validity") or {})
    dated = (out.get("status") or out.get("inactive_spans") or valid or rel
             or out.get("layers") == "working")
    if state.get("from") and not valid.get("from") and dated and not check_validity(
            state["from"], valid.get("to", "")):
        valid["from"] = state["from"]           # it is stored anew, but held since then
    out.update({k: v for k, v in (("validity", valid), ("relations", rel)) if v})
    return out


@_aside
def _revived_note(meta: dict, mid: str, state: "dict | None", labels: dict) -> str:
    """What a restored memory is now, compared with the one that was deleted."""
    if state is None:
        return (f"\n⚠️ Its history does not say whether it still held when it was deleted (status, "
                f"validity, layer), so it is current now. If it does not hold: "
                f"set_status('{mid}', 'retired').")
    notes, mark = [], _mark(meta, mid, _created_of([mid])[mid])
    if mark:
        status, valid = status_of(meta["status"], mid), meta["validity"].get(mid) or {}
        side = "to" if "EXPIRED" in mark else "from"
        notes.append(f"It is back in the state it was deleted in:{mark}, so not in normal recall. If "
                     "it holds now: " + (
                         f"set_status('{mid}', 'active')." if status != "active" else
                         "store it again with add_memory." if _TOOLSET == "lean" else
                         f"set_validity('{mid}', valid_{side}='none')." if valid.get(side) else
                         f"set_memory_layer('{mid}', 'semantic')."))
    elif labels:
        notes.append("Its validity, layer and relations are back as they were.")
    had = ((labels.get("relations") or {}).get("own") or {}).get("replaces") or []
    left = [x for x in had if status_of(meta["status"], x) == "active"]
    if left and not mark:
        notes.append(f"{', '.join(left)}, which it had replaced, is current too: "
                     f"supersede_memory('{mid}', '{left[0]}') if that no longer holds.")
    if state.get("pinned"):
        notes.append(f"It was pinned: pin_memory('{mid}') if it belongs in core memory.")
    return "".join("\n" + n for n in notes) + _after_change(meta, [mid])


@_text_tool()
def delete_memory(memory_id: str) -> str:
    """Delete a memory by its ID. Use during reconciliation to remove an outdated
    or contradicted memory. The prior text is archived to history first, so a
    deleted memory can still be inspected (memory_history) and re-added
    (restore_memory)."""
    try:
        with _store_lock:
            meta = _load_meta()
            payload = _existing(memory_id)
            entry = _version_entry(memory_id, "delete", payload)
            if entry:
                entry["state"] = _state_of(meta, memory_id, payload.get("created_at") or "")
            olds = _left_behind(meta, memory_id)
            _journaled({"op": "delete", "id": memory_id, "entry": entry},
                       lambda: _drop_memory(memory_id))
            was_pinned = memory_id in meta["pinned"]
            push_history(meta, memory_id, entry, _HISTORY_DEPTH)   # kept: restore-after-delete
            forget_memory(meta, memory_id)
            _holds_journal(meta)
            note = _finish_change(meta, was_pinned) + (f"\n{_both_hidden(olds)}" if olds else "")
        return f"✅ Deleted memory '{memory_id}'.{note}"
    except Exception as e:
        return f"❌ Delete failed: {e}"


@_text_tool()
@_tells_degraded
def memory_history(memory_id: str) -> str:
    """Show a memory's change history — the prior versions archived by
    update_memory / delete_memory (most recent first), so an overwrite or delete is
    never silently lost. Restore one with restore_memory(id, n)."""
    try:
        with _store_lock:
            meta = _meta_for_reading()          # finishes a change that was cut off first
            hist = list(meta["history"].get(memory_id) or [])
            current, created = _memory_text_and_created(memory_id)
            mark = _mark(meta, memory_id, created or "")
        if not hist and current is None:
            return f"❌ No memory or history for id '{memory_id}'."
        lines = [f"🕓 History for '{memory_id}' ({len(hist)} archived version(s)):"]
        if current is not None:
            lines.append(f"  • CURRENT:{mark} {current}")
        else:
            lines.append("  • CURRENT: (deleted — restore re-adds it as a NEW id)")
        for n, ent in enumerate(reversed(hist), 1):    # n=1 == most recent prior
            lines.append(f"  • n={n} [{ent.get('op', '?')} @ {ent.get('ts', '?')}]: "
                         f"{ent.get('text', '')}")
        if len(hist) >= _HISTORY_DEPTH > 0:
            lines.append(f"  (only the last {_HISTORY_DEPTH} versions are kept: MEM0_HISTORY_DEPTH)")
        if hist:
            lines.append("→ restore_memory(id, n) restores version n (n=1 = most recent prior).")
        return "\n".join(lines)
    except Exception as e:
        return f"❌ History failed: {e}"


@_text_tool()
def restore_memory(memory_id: str, n: int = 1) -> str:
    """Restore a prior version from memory_history (`n`=1 is the latest archived
    text). An existing memory is updated in place (current text archived first,
    so this is reversible); a deleted one is re-added under a NEW id, as current or
    not as it was, without its tags/type/provenance/confidence."""
    try:
        with _store_lock:
            meta = _load_meta()
            hist = list(meta["history"].get(memory_id) or [])
            if not hist:
                return f"❌ No archived history for '{memory_id}'."
            if n < 1 or n > len(hist):
                return (f"❌ n={n} out of range; history has {len(hist)} version(s) "
                        f"(n=1..{len(hist)}).")
            entry = list(reversed(hist))[n - 1]
            text = entry.get("text", "")
            if _memory_text(memory_id) is not None:
                _apply_update(meta, memory_id, text)
                note = _finish_change(meta) + _core_after_edit(meta, memory_id)
                return f"♻️ Restored '{memory_id}' to version n={n}: {text}{note}"
            uid = _user_id(entry.get("user_id"))
            state = hist[-1].get("state") if hist[-1].get("op") == "delete" else None
            labels = _revival(state or {})
            new_id = _journaled({"op": "add", "user": uid, "since": _utc_now(),
                                 "items": [{"text": text, "labels": labels}]},
                                lambda: _put_memory(uid, text))
            _store_changed()
            apply_labels(meta, new_id, labels)
            _holds_journal(meta)
            note = _finish_change(meta) + _revived_note(meta, new_id, state, labels)
            aux = _get_aux()
            if aux:
                try:
                    aux.remap_memory(memory_id, new_id, _thash(text))
                except Exception as e:
                    logger.warning("relation evidence remap failed: %s", e)
                    note += f"\n⚠️ Its relations and feedback still point at the old id ({e})."
            return (f"♻️ '{memory_id}' had been deleted; re-added its version n={n} as a NEW "
                    f"memory (id: {new_id}): {text}\n"
                    f"(tags/type/provenance/confidence were not carried over — re-apply if needed.)"
                    f"{note}")
    except Exception as e:
        return f"❌ Restore failed: {e}"


@_text_tool()
def tag_memory(memory_id: str, tags: str = "") -> str:
    """Replace a memory's tags (comma/space-separated; empty clears), e.g. a
    project name or an area like "infra", used to scope search_memories(tags=...)
    and recall. Tags survive update_memory."""
    try:
        with _store_lock:
            if _memory_text(memory_id) is None:
                return f"❌ No memory with id '{memory_id}'."
            norm = normalize_tags(tags)
            meta = _load_meta()
            if norm:
                meta["tags"][memory_id] = norm
            else:
                meta["tags"].pop(memory_id, None)
            _save_meta(meta)
        if norm:
            return f"🏷️  Tagged '{memory_id}': {' '.join('#' + t for t in norm)}"
        return f"🏷️  Cleared all tags on '{memory_id}'."
    except Exception as e:
        return f"❌ Tag failed: {e}"


@_text_tool()
def set_memory_type(memory_id: str, mem_type: str = "") -> str:
    """Set or clear (empty) the semantic type: fact, preference, decision,
    instruction, goal, commitment, relationship, context, event, learning,
    observation, artifact, error. Scopes search_memories(mem_type=...)."""
    try:
        norm_type = normalize_type(mem_type)
        if norm_type is None:
            return (f"❌ Unknown memory type '{mem_type}'. Valid types: "
                    f"{', '.join(MEMORY_TYPES)} (empty string clears the type).")
        with _store_lock:
            if _memory_text(memory_id) is None:
                return f"❌ No memory with id '{memory_id}'."
            meta = _load_meta()
            if norm_type:
                meta["types"][memory_id] = norm_type
            else:
                meta["types"].pop(memory_id, None)
            _save_meta(meta)
        if norm_type:
            return f"🗂️  Set type of '{memory_id}' to [{norm_type}]."
        return f"🗂️  Cleared the type on '{memory_id}'."
    except Exception as e:
        return f"❌ Set type failed: {e}"


@_text_tool()
def set_provenance(memory_id: str, origin: str = "", source: str = "") -> str:
    """Set or clear where a memory came from: `origin` = explicit (the user said
    it) | inferred (you deduced it) | imported (from a file/doc), plus free-text
    `source`; both empty clears. Kept in the sidecar (survives update_memory);
    scope recall with search_memories(origin=...)."""
    try:
        norm_origin = normalize_origin(origin)
        if norm_origin is None:
            return (f"❌ Unknown origin '{origin}'. Valid origins: "
                    f"{', '.join(PROVENANCE_ORIGINS)} (empty string clears provenance).")
        source = (source or "").strip()
        with _store_lock:
            if _memory_text(memory_id) is None:
                return f"❌ No memory with id '{memory_id}'."
            meta = _load_meta()
            if norm_origin or source:
                meta["provenance"][memory_id] = {"origin": norm_origin, "source": source}
            else:
                meta["provenance"].pop(memory_id, None)
            _save_meta(meta)
        if norm_origin or source:
            shown = " · ".join(x for x in (norm_origin, source) if x)
            return f"🧭 Set provenance of '{memory_id}': «{shown}»."
        return f"🧭 Cleared provenance on '{memory_id}'."
    except Exception as e:
        return f"❌ Set provenance failed: {e}"


@_text_tool()
def set_confidence(memory_id: str, confidence: str = "") -> str:
    """Set or clear how sure you are a memory is true: low | medium | high (empty
    clears). Kept in the sidecar; gates recall via
    search_memories(min_confidence=...) and drives curation."""
    try:
        norm_conf = normalize_confidence(confidence)
        if norm_conf is None:
            return (f"❌ Unknown confidence '{confidence}'. Valid: "
                    f"{', '.join(CONFIDENCE_LEVELS)} (empty string clears it).")
        with _store_lock:
            if _memory_text(memory_id) is None:
                return f"❌ No memory with id '{memory_id}'."
            meta = _load_meta()
            if norm_conf:
                meta["confidence"][memory_id] = norm_conf
            else:
                meta["confidence"].pop(memory_id, None)
            _save_meta(meta)
        if norm_conf:
            return f"🎚️  Set confidence of '{memory_id}' to {norm_conf}."
        return f"🎚️  Cleared the confidence on '{memory_id}'."
    except Exception as e:
        return f"❌ Set confidence failed: {e}"


@_text_tool()
def supersede_memory(new_id: str, old_ids: str, reason: str = "") -> str:
    """Record that `new_id` REPLACES older memories (`old_ids`, comma/space-
    separated) so recall answers with current truth. Use it instead of
    delete_memory when a fact changed rather than was junk (a plan that shipped, a
    corrected estimate, a moved config): nothing is deleted -- old text, vectors
    and history stay reachable via search_memories(include_superseded=True).
    Optional `reason` notes what changed."""
    try:
        olds = [t for t in re.split(r"[,\s]+", str(old_ids or "").strip()) if t]
        if not olds:
            return "❌ No old_ids given. Pass the ids this memory replaces."
        with _store_lock:
            if _memory_text(new_id) is None:
                return f"❌ No memory with id '{new_id}' (the replacement)."
            missing = [o for o in olds if _memory_text(o) is None]
            if missing:
                return f"❌ No memory with id(s): {', '.join(missing)}."
            if new_id in olds:
                return "❌ A memory cannot supersede itself."
            meta = _load_meta()
            created = _created_of({new_id, *olds, *replacers_of(new_id, meta)})
            why = cannot_replace(new_id, olds, meta, created, dates=_TOOLSET != "lean")
            if why:
                return f"❌ Nothing changed: {why}. (Superseding now would hide every one of them.)"
            back = bring_back(new_id, meta, created)      # a decision that went back
            changed = record_supersede(meta, new_id, olds, reason.strip())
            if not changed and not back:
                return f"⚠️  Nothing to do: {', '.join(olds)} already superseded."
            _save_meta(meta)
            note = _after_change(meta, [new_id, *olds])
        skipped = [o for o in olds if o not in changed]
        msg = (f"⚠️→✅ Marked {len(changed)} memory(ies) superseded by '{new_id}': "
               f"{', '.join(changed)}. They stay stored and are still reachable "
               f"with search_memories(include_superseded=True).")
        if back:
            msg += f" '{new_id}' is current again (it had been replaced by {', '.join(back)})."
        if skipped:
            msg += f" (already superseded: {', '.join(skipped)})"
        return msg + note
    except Exception as e:
        return f"❌ Supersede failed: {e}"


@_text_tool()
def set_status(memory_id: str, status: str = "") -> str:
    """Set lifecycle status: active | superseded | retired (empty = active).
    `retired` = no longer relevant at all (dead project, removed tool); for a
    replaced fact prefer supersede_memory, which records the replacement. Hidden
    from normal recall, never deleted."""
    try:
        norm = normalize_status(status)
        if norm is None:
            return (f"❌ Unknown status '{status}'. Valid: "
                    f"{', '.join(MEMORY_STATUSES)} (empty string clears it).")
        with _store_lock:
            if _memory_text(memory_id) is None:
                return f"❌ No memory with id '{memory_id}'."
            meta = _load_meta()
            if norm and norm != "active":
                change_status(meta, memory_id, norm)
                msg = f"🏷️  Set status of '{memory_id}' to {norm}."
            else:
                created = _created_of({memory_id, *replacers_of(memory_id, meta)})
                by = [x for x in bring_back(memory_id, meta, created)
                      if not not_current(x, meta, created)]
                hidden = _mark(meta, memory_id, created[memory_id])
                msg = (f"🏷️  '{memory_id}' is active again (visible in normal recall)." if not hidden
                       else f"🏷️  '{memory_id}' is active, but not in normal recall:{hidden} "
                            + ("(set_validity changes that)." if _TOOLSET != "lean" else
                               "(if it holds now, store it again with add_memory)."))
                if by:
                    msg += (f" {', '.join(by)}, which had replaced it, is current too: "
                            f"supersede_memory('{memory_id}', '{by[0]}') if that no longer holds.")
            _save_meta(meta)
            return msg + _after_change(meta, [memory_id])
    except Exception as e:
        return f"❌ Set status failed: {e}"


@_text_tool()
def pin_memory(memory_id: str) -> str:
    """Pin a memory into CORE: the small always-on set mirrored to a file loaded
    in every session. Only identity-level facts needed in most sessions; core is
    bounded (unpin or shorten if over budget). Stays searchable."""
    try:
        with _store_lock:
            text = _memory_text(memory_id)
            if text is None:
                return f"❌ No memory with id '{memory_id}'."
            meta = _load_meta()
            if memory_id in meta["pinned"]:
                note = _core_note(meta, [memory_id])
                return f"📌 Already pinned: [id: {memory_id}] {text}" + (f"\n{note}" if note else "")
            items = _core_items(meta) + _core_later(meta)      # those take their place one day
            used = core_used(items)
            if used + len(text) > CORE_BUDGET:
                listing = "\n".join(
                    f"  • ({len(it['memory'])} chars) [id: {it['id']}] {it['memory']}"
                    for it in items
                )
                return (f"❌ Core budget exceeded: {used}+{len(text)} > {CORE_BUDGET} chars. "
                        f"Core loads into EVERY session, so it must stay small. "
                        f"Unpin or shorten one of:\n{listing}")
            meta["pinned"].append(memory_id)
            _save_meta(meta)
            note = _refresh_core(meta)
            left_out = _core_note(meta, [memory_id])
            if left_out:                      # pinned, but it does not hold now
                return left_out + (f"\n{note}" if note else "")
        return (f"📌 Pinned to core ({used + len(text)}/{CORE_BUDGET} chars used): {text}\n"
                f"Core file: {CORE_FILE} — reference it from an always-on rules file "
                f"(AGENTS.md / CLAUDE.md / .cursorrules) so it loads every session."
                + (f"\n{note}" if note else ""))
    except Exception as e:
        return f"❌ Pin failed: {e}"


@_text_tool()
def unpin_memory(memory_id: str) -> str:
    """Remove a memory from CORE (always-on); it stays stored and searchable."""
    try:
        with _store_lock:
            meta = _load_meta()
            if memory_id not in meta["pinned"]:
                return f"❌ Memory '{memory_id}' is not pinned."
            meta["pinned"] = [i for i in meta["pinned"] if i != memory_id]
            _save_meta(meta)
            note = _refresh_core(meta)
            hidden = _hidden_note(meta, memory_id)
            after = _after_change(meta, [memory_id])
        return (f"✅ Unpinned '{memory_id}' (still stored and searchable).{hidden}{after}"
                + (f"\n{note}" if note else ""))
    except Exception as e:
        return f"❌ Unpin failed: {e}"


# ---- recall v2 tools ------------------------------------------------------------
# These return structuredContent (with an outputSchema) AND a compact text block,
# so clients that only read text and clients that read JSON both work. Existing
# tools keep their exact text output.

def _tool_result(text: str, data: dict) -> ToolResult:
    return ToolResult(content=text, structured_content=data)


@mcp.tool(output_schema=schemas.RECALL_SCHEMA)
@_tells_degraded
@_full_only(" (project_aliases)")
def recall_context(query: str, project: str = "", token_budget: int = 0, user_id: str = "",
                   tags: str = "", mem_type: str = "", layer: str = "", as_of: str = "",
                   include_superseded: bool = False, max_items: int = 0,
                   expand_relations: bool = True, rerank: str = "auto",
                   explain: bool = False, budget_scope: str = "text") -> ToolResult:
    """Budgeted recall -- call this at the start of a task (instead of
    search_memories). Returns only memories that are actually relevant (or
    no_answer=true), within `token_budget` estimated tokens (default
    MEM0_RECALL_BUDGET=1200, applied to the text; budget_scope='both' also bounds
    the structured payload). Long memories are cut to key sentences; every item
    keeps its id, and anything cut or left out is listed for get_memories(ids).
    `project`: current project; its old names/aliases (project_aliases) and
    untagged/shared memories are included, other projects' memories are not.
    Korean/English are searched together. `as_of` (YYYY-MM-DD or ISO) answers
    with what was valid then; `layer` filters by layer; `rerank` auto|on|off uses
    the optional local reranker; `explain=True` adds why each item matched."""
    try:
        data = _recall_context_impl(query, project=project, token_budget=token_budget,
                                    user_id=user_id, tags=tags, mem_type=mem_type, layer=layer,
                                    as_of=as_of, include_superseded=include_superseded,
                                    max_items=max_items, expand_relations=expand_relations,
                                    rerank=rerank, explain=explain,
                                    budget_scope=budget_scope)
    except ValueError as e:
        data = {"query": query, "items": [], "omitted": {"count": 0, "ids": [], "reasons": {}},
                "budget": {"token_budget": int(token_budget or RECALL_BUDGET), "used_estimate": 0,
                           "estimator": ESTIMATOR}, "no_answer": True, "next": f"error: {e}"}
        return _tool_result(f"❌ recall_context: {e}", data)
    text = _render_recall_text(data)
    data.pop("_text_ids", None)
    return _tool_result(text, data)


_GET_MAX = 50


@mcp.tool(output_schema=schemas.GET_MEMORIES_SCHEMA)
@_tells_degraded
def get_memories(ids: str, user_id: str = "", max_chars: int = 0) -> ToolResult:
    """Full text + metadata of memories by id (comma/space-separated), e.g. the
    items recall_context truncated or omitted. Only the given user's memories are
    returned; unknown ids (or another user's) are listed under `missing`.
    `max_chars` > 0 caps each text."""
    uid = _user_id(user_id)
    want = list(dict.fromkeys(t for t in re.split(r"[,\s]+", str(ids or "").strip()) if t))
    want, omitted = want[:_GET_MAX], want[_GET_MAX:]
    items, missing = [], []
    with _store_lock:
        meta = _meta_view()
        c = _corpus(uid)
        view, links = {"mode": "all", "label": "all"}, links_of(meta)
        for mid in want:
            i = c.pos.get(mid)
            if i is None:
                missing.append(mid)
                continue
            text = c.texts[i]
            cut = bool(max_chars and max_chars > 0 and len(text) > max_chars)
            it = {"id": mid, "rank": len(items) + 1, "text": text[:max_chars] if cut else text,
                  "truncated": cut, "chars": len(text), **_item_meta(mid, meta, c, view)}
            if it.get("status") == "superseded" and links[0].get(mid):
                it["via"] = "superseded by " + ",".join(links[0][mid])
            items.append(it)
    lines = [f"📄 {len(items)} memor{'y' if len(items) == 1 else 'ies'}"
             + (f" · missing: {', '.join(missing)}" if missing else "")]
    lines += [_render_item(it) for it in items]
    data = {"items": items, "missing": missing}
    if omitted:
        lines.append(f"… {len(omitted)} more id(s) NOT fetched (at most {_GET_MAX} per call), ask "
                     f"for them in another call: {', '.join(omitted)}")
        data["omitted"] = omitted
    return _tool_result("\n".join(lines), data)


def _memory_owner(mid: str):
    payload = _payload(mid) or {}
    return payload.get("user_id"), payload.get("data")


@mcp.tool(output_schema=schemas.FEEDBACK_SCHEMA)
def memory_feedback(memory_id: str, signal: str, query: str = "", project: str = "",
                    note: str = "", correction: str = "", user_id: str = "",
                    feedback_id: int = 0) -> ToolResult:
    """Explicit feedback on a recalled memory (reading is NOT feedback). signal:
    useful | irrelevant (scoped to this `query` + `project`), wrong | outdated
    (every query, until the text changes), correction (`correction` = the right
    fact; creates a proposal, nothing changes until approved), withdraw
    (`feedback_id`). Bounded: re-orders relevant results, never surfaces an
    irrelevant memory."""
    uid = _user_id(user_id)
    sig = (signal or "").strip().lower()
    aux, err = _aux_or_error()
    if err:
        return _tool_result(f"❌ {err}", {"ok": False, "action": "error", "message": err})
    if sig == "withdraw":
        if not feedback_id:
            msg = "withdraw needs feedback_id (returned when the feedback was recorded)"
            return _tool_result(f"❌ {msg}", {"ok": False, "action": "error", "message": msg})
        with _store_lock:
            res, closed = aux.withdraw(uid, int(feedback_id))
        ok = res in ("withdrawn", "already")
        msg = {"withdrawn": f"feedback {feedback_id} withdrawn (no longer affects ranking)",
               "already": f"feedback {feedback_id} was already withdrawn",
               "not_found": f"no feedback {feedback_id} for this user"}[res]
        if closed:
            msg += f"; closed the pending proposal it had created: {', '.join(closed)}"
        return _tool_result(("↩️ " if ok else "❌ ") + msg,
                            {"ok": ok, "action": res, "feedback_id": int(feedback_id),
                             "message": msg})
    if sig not in FEEDBACK_SIGNALS:
        msg = f"unknown signal '{signal}' (use {', '.join(FEEDBACK_SIGNALS)} or withdraw)"
        return _tool_result(f"❌ {msg}", {"ok": False, "action": "error", "message": msg})
    if sig in ("useful", "irrelevant") and not query.strip():
        msg = f"'{sig}' is about a specific question: pass the `query` it was recalled for"
        return _tool_result(f"❌ {msg}", {"ok": False, "action": "error", "message": msg})
    if sig == "correction" and not correction.strip():
        msg = "correction needs the corrected fact in `correction`"
        return _tool_result(f"❌ {msg}", {"ok": False, "action": "error", "message": msg})
    with _store_lock:
        owner, text = _memory_owner(memory_id)
        if text is None or owner != uid:
            msg = f"no memory '{memory_id}' for this user"
            return _tool_result(f"❌ {msg}", {"ok": False, "action": "error", "message": msg})
        if aux.count_active_feedback(uid, memory_id) >= _FEEDBACK_MAX_PER_MEMORY:
            msg = (f"memory already has {_FEEDBACK_MAX_PER_MEMORY} active feedback records; "
                   "withdraw some first (guards against feedback loops)")
            return _tool_result(f"❌ {msg}", {"ok": False, "action": "refused", "message": msg})
        proj = _projects.resolve(project)[0] if project else ""
        res = aux.add_feedback(uid, memory_id, sig, query.strip(),
                               sorted(concept_keys(query, _gidx)) if query.strip() else [],
                               proj, note.strip(), _thash(text))
        pid = None
        # (also when the feedback was recorded before but its proposal never was)
        flag_pid = _proposal_id("retire_flagged", [(memory_id, _thash(text))])
        # (or went stale while the text was another one)
        if sig in ("wrong", "outdated") and (res["created"] or (
                aux.get_proposal(flag_pid) or {"status": "stale"})["status"] == "stale"):
            pid = flag_pid
            st = aux.upsert_proposal(
                pid, uid, "retire_flagged", [memory_id], _thash(text),
                {"reason": f"explicit '{sig}' feedback", "feedback_id": res["id"],
                 "note": note.strip()[:200]},
                {"op": "set_status", "ids": [memory_id], "status": "retired"},
                f"retire {memory_id[:8]} (flagged {sig}); or fix its text with update_memory, "
                f"which also lifts the flag")["status"]
            if st != "pending":                     # decided before: it is not asked again
                pid = None
        if sig == "correction":
            # even when the feedback record already exists (its identity has no correction
            # text): a revised correction is a new proposal, and only the latest one sent
            # for this memory stays pending, so two corrections can never both be applied
            meta = _meta_view()
            pid = _proposal_id("correction", [(memory_id, _thash(text)), ("new", _thash(correction))])
            st = aux.upsert_proposal(
                pid, uid, "correction", [memory_id], _thash(text),
                {"reason": "explicit correction feedback", "feedback_id": res["id"],
                 "old_text": text[:300]},
                {"op": "add_correction", "replace": memory_id, "text": correction.strip(),
                 "tags": list((meta.get("tags") or {}).get(memory_id) or []),
                 "mem_type": (meta.get("types") or {}).get(memory_id) or ""},
                f"replace {memory_id[:8]} with the corrected fact (adds it, supersedes the old)",
                reopen=True)["status"]              # sent before, then replaced: current again
            if st == "pending":
                for q in aux.list_proposals(uid, ("pending",), limit=-1):
                    if q["kind"] == "correction" and q["member_ids"] == [memory_id] \
                            and q["id"] != pid:
                        aux.set_proposal(q["id"], status="stale")
            else:                                   # already applied or rejected: nothing new
                pid = None
    verb = "recorded" if res["created"] else "already recorded (unchanged)"
    msg = f"{sig} feedback {verb} for {memory_id}"
    if res["replaced"]:
        msg += f"; withdrew opposite feedback {res['replaced']}"
    if pid:
        msg += f"; pending proposal {pid} -- " + (
            "approve with review_consolidation" if _TOOLSET == "full" else
            "review it after starting the server with the full tool set")
    return _tool_result(f"🗳️ {msg} (id {res['id']})",
                        {"ok": True, "action": "recorded" if res["created"] else "unchanged",
                         "feedback_id": res["id"], "memory_id": memory_id, "signal": sig,
                         "replaced": res["replaced"], "proposal_id": pid, "message": msg})


@_text_tool()
def set_validity(memory_id: str, valid_from: str = "", valid_to: str = "") -> str:
    """Set when a fact is TRUE (separate from when it was stored): [valid_from,
    valid_to) as YYYY-MM-DD (local midnight) or ISO; valid_to is exclusive. A side
    left empty keeps its value, 'none' clears it; both empty clears both (valid from
    creation until superseded/retired). Expired or future memories leave normal
    recall but are found with as_of=<date>."""
    try:
        given = {}
        for label, key, raw in (("valid_from", "from", valid_from), ("valid_to", "to", valid_to)):
            if str(raw or "").strip().lower() in ("none", "clear"):
                given[key] = ""
            elif normalize_when(raw) is None:
                return (f"❌ Invalid {label} '{raw}'. Use YYYY-MM-DD, an ISO datetime, or 'none' to "
                        "clear it.")
            elif normalize_when(raw):
                given[key] = normalize_when(raw)
        with _store_lock:
            if _memory_text(memory_id) is None:
                return f"❌ No memory with id '{memory_id}'."
            meta = _load_meta()
            now = {**(meta["validity"].get(memory_id) or {}), **given} if given else {}
            now = {k: now[k] for k in ("from", "to") if now.get(k)}
            bad = check_validity(now.get("from", ""), now.get("to", ""))
            if bad:
                kept = [f"valid_{k}" for k in ("from", "to") if k not in given]
                return f"❌ {bad}." + (f" ({kept[0]} was set before; pass {kept[0]}='none' to clear "
                                       "it.)" if kept else "")
            if now:
                meta["validity"][memory_id] = now
            else:
                meta["validity"].pop(memory_id, None)
            _save_meta(meta)
            msg = (f"⏳ Validity of '{memory_id}': [{now.get('from') or 'created'} → "
                   f"{now.get('to') or 'open'})." if now else
                   f"⏳ Cleared the validity of '{memory_id}' (valid from creation, open-ended).")
            return msg + _hidden_note(meta, memory_id) + _after_change(meta, [memory_id])
    except Exception as e:
        return f"❌ Set validity failed: {e}"


@_text_tool()
def set_memory_layer(memory_id: str, layer: str = "") -> str:
    """Set or clear (empty = derived from the type) the memory layer: semantic
    (standing knowledge), episodic (one-off run/incident, kept out of the way
    unless a question asks about an event), procedural (how-to/rules), working
    (short-lived; expires after MEM0_WORKING_TTL_DAYS unless it has valid_to).
    'core' is exactly the pinned set."""
    try:
        norm = normalize_layer(layer)
        if norm is None:
            return (f"❌ Unknown layer '{layer}'. Settable: {', '.join(SETTABLE_LAYERS)} "
                    f"(core = pin_memory).")
        with _store_lock:
            if _memory_text(memory_id) is None:
                return f"❌ No memory with id '{memory_id}'."
            meta = _load_meta()
            if norm:
                meta["layers"][memory_id] = norm
            else:
                meta["layers"].pop(memory_id, None)
            _save_meta(meta)
            eff = effective_layer(memory_id, meta)
            hidden = _hidden_note(meta, memory_id) + _after_change(meta, [memory_id])
        return f"🧩 Layer of '{memory_id}' is now {eff}" + ("" if norm else " (derived)") + "." + hidden
    except Exception as e:
        return f"❌ Set layer failed: {e}"


@mcp.tool(output_schema=schemas.PROJECTS_SCHEMA)
def project_aliases(project: str = "", aliases: str = "", shared_tags: str = "",
                    remove: bool = False) -> ToolResult:
    """List (no arguments) or set project identities: `project` + `aliases`
    (old names/tags) makes project-scoped recall/search also find memories under
    the old names (memories are not retagged); `remove=True` drops the entry;
    `shared_tags` sets domain tags a project scope may include ('default' resets)."""
    try:
        with _store_lock:
            edit = bool(shared_tags or (project and (aliases or remove)))
            data = _projects.editable() if edit else _projects.data()
            data.setdefault("projects", {})
            changed = []
            if project and remove:
                if data["projects"].pop(project.strip().lower(), None) is not None:
                    changed.append(f"removed {project}")
            elif project and aliases:
                als = sorted({a for a in normalize_tags(aliases)} - {project.strip().lower()})
                data["projects"].setdefault(project.strip().lower(), {})["aliases"] = als
                changed.append(f"{project} aliases = {', '.join(als)}")
            if shared_tags:
                if shared_tags.strip().lower() == "default":
                    data.pop("shared_tags", None)
                    changed.append("shared tags = default")
                else:
                    data["shared_tags"] = normalize_tags(shared_tags)
                    changed.append("shared tags = " + ", ".join(data["shared_tags"]))
            if changed:
                _projects.save(data)
                _store_changed()
            out = _projects.data()
        projs = out.get("projects") or {}
        shared = sorted(out.get("shared_tags")) if "shared_tags" in out else sorted(
            DEFAULT_SHARED_TAGS)
        lines = [("✅ " + "; ".join(changed)) if changed else f"🗂️ {len(projs)} project(s)"]
        for p, spec in sorted(projs.items()):
            lines.append(f"  • {p}: aliases {', '.join(spec['aliases']) or '—'}")
        lines.append("  shared tags: " + (", ".join(shared) or "—"))
        if _projects.error:
            lines.insert(0, f"⚠️ {_projects.error}")
        msg = lines[0]
        return _tool_result("\n".join(lines), {"projects": projs, "shared_tags": shared,
                                               "file": PROJECTS_PATH, "message": msg})
    except Exception as e:
        return _tool_result(f"❌ project_aliases failed: {e}",
                            {"projects": {}, "message": f"error: {e}"})


def _consolidation_scope(tags: list, projects: dict) -> frozenset:
    """Resolve aliases and normalize tag keys the same way at proposal and approval."""
    return frozenset(norm_key(projects.get(norm_key(t), t)) for t in tags) - {""}


def _duplicate_window(mid: str, meta: dict, created: dict) -> tuple:
    """Compare explicit starts and effective ends, including the working TTL.
    Ordinary copies can differ in storage time: superseding preserves their
    history up to the survivor's start. A TTL depends on the start itself."""
    start, end, why = interval(mid, meta, created)
    return (start if "valid_from" in why or "working-ttl" in why else None, end)


def _holds(mid: str, meta: dict, created: dict, now) -> dict:
    """What stands_in compares, read the same way at proposal and approval: the validity
    window (a working memory's TTL is its end), and from when on current recall shows
    the memory (`now` if it does already, None if it never will: expired or no
    longer active)."""
    start, end, _ = interval(mid, meta, created)
    shown = status_of(meta.get("status", {}), mid) == "active" and (end is None or end > now)
    return {"window": (start, end), "shown_from": max(start or now, now) if shown else None}


def _consolidation_docs(uid: str, meta: dict, c: "_Corpus") -> list:
    now = datetime.datetime.now().astimezone()
    pinned = set(meta.get("pinned") or [])
    projects = _projects.all_keys()
    docs = []
    for i, mid in enumerate(c.ids):
        start, end = _duplicate_window(mid, meta, c.created)
        tags = (meta.get("tags") or {}).get(mid) or []
        docs.append({
            "id": mid, "text": c.texts[i], "hash": c.hashes[i], "tags": tags,
            "scope": sorted(_consolidation_scope(tags, projects)),
            "duplicate_window": (start, end),
            "type": (meta.get("types") or {}).get(mid) or "",
            "origin": (meta["provenance"].get(mid) or {}).get("origin") or "",
            "confidence": meta["confidence"].get(mid) or "",
            "layer": effective_layer(mid, meta),
            "explicit_layer": (meta.get("layers") or {}).get(mid) or "",
            "status": status_of(meta.get("status", {}), mid),
            "pinned": mid in pinned, "created": c.created.get(mid) or "",
            "updated": c.updated.get(mid) or "",
            "expired": end is not None and end <= now, "valid_to": _iso_dt(end),
            **_holds(mid, meta, c.created, now),
        })
    return docs


def _still_expired_working(mid: str, meta: dict) -> bool:
    """retire_expired's own test (expired_working) on the memory as it is NOW: a
    validity extended, a layer changed, a pin or a status change since the
    proposal was made means it no longer applies."""
    try:
        payload = getattr(m.vector_store.get(mid), "payload", None) or {}
    except Exception:
        return False
    _, end, _ = interval(mid, meta, {mid: payload.get("created_at") or ""})
    doc = {"id": mid, "hash": "", "layer": effective_layer(mid, meta),
           "status": status_of(meta.get("status", {}), mid),
           "pinned": mid in set(meta.get("pinned") or []),
           "expired": end is not None and end <= datetime.datetime.now().astimezone()}
    return bool(_expired_working([doc]))


def _similar_pairs(c: "_Corpus", low: float, dup: float, max_docs: int) -> tuple:
    import numpy as np
    if c.emb is None or len(c.ids) < 2 or len(c.ids) > max_docs:
        return [], []
    sims = c.emb @ c.emb.T
    iu = np.triu_indices(len(c.ids), k=1)
    vals = sims[iu]
    dup_pairs, band = [], []
    for k in np.nonzero(vals >= low)[0]:
        i, j, s = int(iu[0][k]), int(iu[1][k]), float(vals[k])
        (dup_pairs if s >= dup else band).append((i, j, s))
    return dup_pairs, band


@mcp.tool(output_schema=schemas.PROPOSALS_SCHEMA)
def propose_consolidation(user_id: str = "", kinds: str = "", limit: int = 20,
                          analyze: bool = True) -> ToolResult:
    """Analyze memory for clean-ups and list PENDING proposals -- it never changes
    a memory. Finds near-duplicates, likely contradictions, the same preference
    stated repeatedly, expired working memories, run logs stored as plain
    facts, and project renames (alias suggestions); each proposal carries its
    evidence. Review one with review_consolidation(proposal_id, approve|reject).
    `kinds` restricts the analyzers (comma-separated); analyze=False only lists."""
    uid = _user_id(user_id)
    aux, err = _aux_or_error()
    if err:
        return _tool_result(f"❌ {err}", {"proposals": [], "message": err})
    created, stale, skipped = 0, 0, []
    with _store_lock:
        if analyze:
            meta = _meta_view()
            if _meta_state["error"] is not None:
                msg = f"no analysis: {_meta_state['error']} (analyze=False still lists)"
                return _tool_result(f"❌ {msg}", {"proposals": [], "message": msg})
            c = _corpus(uid)
            dup_pairs, band = _similar_pairs(c, _CONFLICT_LOW, _DUP_THRESHOLD, _DUP_MAX_DOCS)
            # a merge proposal needs near-identical WORDING too: with e5, cosine alone
            # cannot tell a duplicate from a same-topic memory (see CHANGELOG 0.9.0).
            # Near-identical wording with a different value (30 vs 60 minutes) is a
            # possible contradiction, not a duplicate: the conflict analysis gets it.
            # When only one of them names a value (30 minutes vs no number), a merge could
            # lose it or hide that it no longer holds: both stay (`apart`). The pair does not
            # go to `band` either, where the preference analysis would keep the newest.
            values = {n: _named_values(c.texts[n]) for n in {n for p in dup_pairs for n in p[:2]}}
            keep_dup, apart = [], set()
            for i, j, s_ in dup_pairs:
                if (_loses_value(values[i], values[j]) or _loses_value(values[j], values[i])) \
                        and not is_conflict_pair(c.texts[i], c.texts[j]):
                    apart.add((i, j))
                    continue
                same = not is_conflict_pair(c.texts[i], c.texts[j]) and (
                    recall.jaccard(c.tsets[i], c.tsets[j]) >= _CONSOLIDATE_JACCARD
                    or _same_statement(c.texts[i], c.texts[j]))      # 비운다/비웁니다
                (keep_dup if same else band).append((i, j, s_))
            dup_pairs = keep_dup
            configured = {p: set(s["aliases"]) for p, s in _projects.projects().items()}
            want = [k for k in re.split(r"[,\s]+", kinds.strip()) if k] if kinds else None
            docs = _consolidation_docs(uid, meta, c)
            blocked_by_validity = set()
            if not want or "merge_duplicates" in want:
                # Split incompatible pairs before clustering, without treating them as conflicts.
                dup_pairs = [(i, j, sim) for i, j, sim in dup_pairs
                             if docs[i]["duplicate_window"] == docs[j]["duplicate_window"]]
                if len(dup_pairs) != len(keep_dup):
                    # Remember only groups that would still qualify on every other check.
                    blocked_by_validity = {p["id"] for p in _duplicates(docs, keep_dup)}
            if len(c.ids) > _DUP_MAX_DOCS:         # _similar_pairs did not look
                skipped = [k for k in ("merge_duplicates", "resolve_conflict", "merge_preferences")
                           if not want or k in want]
            found = _consolidation_analyze(docs, dup_pairs, band, configured, _PREF_SIM, want,
                                           apart)
            live = {p["id"] for p in found}
            for p in found:
                r = aux.upsert_proposal(p["id"], uid, p["kind"], p["member_ids"], p["fingerprint"],
                                        p["evidence"], p["action"], p["summary"])
                created += int(r["new"])
            # a pending proposal whose members changed no longer matches the store
            for p in aux.list_proposals(uid, ("pending",), limit=-1):
                if p["id"] in live or (want and p["kind"] not in want) or p["kind"] in skipped:
                    continue
                if p["kind"] in _FROM_FEEDBACK:
                    if _still_flagged(p, c, meta):
                        continue
                    reason = MEMBER_CHANGED
                else:
                    reason = DUPLICATE_VALIDITY_MISMATCH if p["id"] in blocked_by_validity \
                        else WITHDRAWN
                aux.set_proposal(p["id"], status="stale", decision_note=reason)
                stale += 1
            created += _ask_again(aux, uid, c, meta, want)
        pending = aux.list_proposals(uid, ("pending",), limit=max(1, int(limit or 20)))
        total = aux.count_proposals(uid)
    props = [{"id": p["id"], "kind": p["kind"], "status": p["status"], "summary": p["summary"],
              "member_ids": p["member_ids"], "evidence": p["evidence"], "action": p["action"],
              "created_at": p["created_at"]} for p in pending]
    lines = [f"🧹 {total} pending proposal(s)" + (f" ({created} new" if analyze else "")
             + (f", {stale} went stale)" if analyze else "")
             + (f"; the oldest {len(props)} are listed, raise limit= for the rest"
                if total > len(props) else "")]
    if skipped:
        lines.append(f"ℹ️ {_too_many_note(len(c.ids))}")
    for p in props:
        lines.append(f"  • {p['id']} [{p['kind']}] {p['summary']}")
    if props:
        lines.append("→ review_consolidation(proposal_id, 'approve' | 'reject'); "
                     "approved changes are logged and can be reverted.")
    return _tool_result("\n".join(lines), {"proposals": props, "created": created,
                                           "pending": total, "stale": stale, "message": lines[0],
                                           **({"not_analyzed": skipped} if skipped else {})})


_FROM_FEEDBACK = ("correction", "retire_flagged")     # proposals the analysis does not find itself


def _still_flagged(p: dict, c: "_Corpus", meta: dict) -> bool:
    """Is the memory a feedback proposal is about still there, with the text that was judged,
    and still to be retired or corrected?"""
    mid = p["member_ids"][0]
    status = status_of(meta["status"], mid)
    return mid in c.pos and c.hashes[c.pos[mid]] == p["fingerprint"] and (
        status == "active" or (p["kind"] == "correction" and status == "retired"))


def _ask_again(aux, uid: str, c: "_Corpus", meta: dict, want) -> int:
    """Reopen the feedback proposals that went stale because their memory changed, when it is
    again what was judged (its text was restored) and the feedback still stands."""
    asked = {(p["kind"], *p["member_ids"]) for p in aux.list_proposals(uid, limit=-1)}
    reopened = 0
    for p in reversed(aux.list_proposals(uid, ("stale",), limit=-1)):        # the latest first
        key = (p["kind"], *p["member_ids"])
        if p["kind"] not in _FROM_FEEDBACK or p["decision_note"] != MEMBER_CHANGED or key in asked \
                or (want and p["kind"] not in want) or not _still_flagged(p, c, meta) \
                or p["evidence"].get("feedback_id") not in {
                    f["id"] for f in aux.active_feedback(uid, p["member_ids"])}:
            continue
        aux.set_proposal(p["id"], status="pending", decision_note=None)
        asked.add(key)
        reopened += 1
    return reopened


def _too_many_note(n: int) -> str:
    return (f"{n} memories are more than MEM0_DUP_MAX_DOCS={_DUP_MAX_DOCS}: near-duplicates, "
            "contradictions and repeated preferences were not looked for.")


def _merge_costs(p: dict, texts: dict, meta: dict) -> str:
    """What approving this merge could hide ('' for nothing): the words in which the memory to
    keep differs from one that does not say the same by the rules of the analysis. Proposals
    made before these rules are read by them as well."""
    docs = {mid: {"text": texts[mid], "type": meta["types"].get(mid) or ""}
            for mid in p["member_ids"]}
    keep = docs[p["action"]["keep"]]
    return "; ".join(f"{mid[:8]}: {_difference(texts[mid], keep['text'])}"
                     for mid in p["action"]["supersede"] if not _same_statement(
                         keep["text"], texts[mid], _both_preferences(keep, docs[mid])))


def _snapshot(meta: dict, ids: list) -> dict:
    snap = {}
    for mid in ids:
        sup = {n: e for n, e in (meta.get("supersedes") or {}).items()
               if n == mid or mid in ((e or {}).get("replaces") if isinstance(e, dict) else (e or []))}
        snap[mid] = {"status": (meta.get("status") or {}).get(mid),
                     "status_ts": (meta.get("status_ts") or {}).get(mid),
                     "layer": (meta.get("layers") or {}).get(mid),
                     "supersedes": json.loads(json.dumps(sup)),
                     "text": _memory_text(mid),
                     **{key: json.loads(json.dumps(meta[key].get(mid))) for key in _HANDED_ON},
                     "evidence": _aux.evidence_of(mid) if _get_aux() else []}
    return snap


_HANDED_ON = ("types", "provenance", "confidence")     # labels a merge may add to the survivor


def _same_state(a: dict, b: dict) -> bool:
    """Do two snapshots agree on what decides whether and how a memory holds? Labels and
    relation evidence are left out: changing those does not stand in the way of a revert,
    and logs of older versions do not have them."""
    return a.keys() == b.keys() and all(
        a[mid].get(k) == b[mid].get(k) for mid in a
        for k in ("status", "status_ts", "layer", "supersedes", "text"))


def _move_evidence(old: dict, new: dict) -> str:
    """Change the relations the memories are cited for from what snapshot `old` says to what
    `new` says. Repeating it is harmless, so a cut-off approval or revert does it again."""
    try:
        for mid in new:
            a, b = (old.get(mid) or {}).get("evidence"), new[mid].get("evidence")
            if a is not None and b is not None and a != b:
                _aux.change_evidence(mid, a, b)
    except Exception as e:
        logger.warning("relation evidence not moved: %s", e)
        return f"⚠️ The relations that cite these memories were not updated ({e})."
    return ""


def _hand_on(meta: dict, keep: str, olds: list) -> list:
    """Give the survivor of a merge the labels it lacks and the others have. Returns their
    names; the caller made sure that none differ (joined_labels)."""
    took = []
    for mid in olds:
        for key, name in (("types", "type"), ("confidence", "confidence"), ("layers", "layer")):
            value = meta[key].get(mid)
            if value and not meta[key].get(keep) and value != "working":
                meta[key][keep] = value
                took.append(f"{name} {value}")
        have, more = meta["provenance"].get(keep) or {}, meta["provenance"].get(mid) or {}
        new = {k: have.get(k) or more.get(k) or "" for k in ("origin", "source")}
        if any(new[k] and not have.get(k) for k in new):
            meta["provenance"][keep] = new
            took += [f"{k} {new[k]}" for k in new if new[k] and not have.get(k)]
    return took


def _applied_already(log: list, meta: dict) -> bool:
    """An earlier approval was cut off after it saved its result but before the proposal
    was marked: the logged "after" state is exactly what is there now."""
    if not log or log[-1]["op"] != "apply":
        return False
    after = log[-1]["after"]
    if "projects" in after:
        return _projects.data() == after["projects"]
    return _same_state(_snapshot(meta, list(after)), after)


def _undone_already(entry: dict, meta: dict) -> bool:
    """An earlier revert was cut off after it saved its result but before the proposal was
    marked: what the change log `entry` of an applied proposal changed is as it was before."""
    before, after = entry["before"], entry["after"]
    if "projects" not in before and _same_state(before, {k: after.get(k) or {} for k in before}) \
            or before == after:
        return False                             # it changed nothing, so nothing can tell
    if "projects" in before:
        return _projects.data() == before["projects"]
    return _same_state(_snapshot(meta, list(before)), before) and all(
        status_of(meta["status"], mid) == "retired" or _memory_text(mid) is None
        for mid in after if mid not in before)


def _settle_proposal(rec: dict, meta: dict) -> None:
    """An approval that was cut off has just been completed from the journal: log what it
    changed and mark the proposal, so that it is known as applied and can be reverted."""
    aux = _get_aux() if rec.get("proposal") and rec.get("added") else None
    if aux is None:
        return
    try:
        after = _snapshot(meta, [*rec["before"], *rec["added"]])
        aux.add_oplog(rec["proposal"], "apply", rec["before"], after)
        aux.set_proposal(rec["proposal"], status="applied", decided_at=_now_iso(),
                         applied_at=_now_iso())
    except Exception as e:                       # the memories matter more than the log
        logger.warning("proposal %s was completed but not marked: %s", rec["proposal"], e)


def _refuses_unreadable(fn):
    """review_consolidation answers a state file that cannot be read or written like every
    other refusal, not with an exception."""
    @functools.wraps(fn)
    def run(proposal_id, *args, **kwargs):
        try:
            return fn(proposal_id, *args, **kwargs)
        except (StateUnreadable, StateWriteError) as e:
            msg = f"not done: {e}"
            return _tool_result(f"❌ {msg}", {"ok": False, "proposal_id": proposal_id,
                                             "status": "error", "changes": [], "message": msg})
    return run


def _apply_proposal(p: dict, meta: dict, merged_text: str, log) -> tuple:
    """Apply an approved proposal through the normal non-destructive primitives and save
    it. log(before, after) records the change just before the save, so an applied change
    always has its log. Returns (changes, note for the answer)."""
    act = p["action"]
    op = act.get("op")
    changes, ids = [], list(p["member_ids"])
    if op == "add_aliases":
        before = {"projects": _projects.editable()}
        absorb = [q for q in act.get("absorb") or () if q in before["projects"].get("projects", {})]
        data = with_aliases(before["projects"], act["project"], act["aliases"], absorb)
        log(before, {"projects": data})
        _projects.save(data)
        name = _projects.resolve(act["project"])[0]
        changes.append(f"aliases of {name} += {', '.join(act['aliases'])}"
                       + (f" (moved from the project {', '.join(absorb)})" if absorb else ""))
        return changes, ""
    if op == "add_correction":
        ids = [act["replace"]]
    before = _snapshot(meta, ids)
    new_id, cited = None, []
    if op == "supersede":
        keep = act["keep"]
        # a contradiction with a pinned memory is asked about as such: approving it is a decision
        said = (p["evidence"].get("pinned") or ()) if p["kind"] == "resolve_conflict" else ()
        if set(meta["pinned"]) & set(act["supersede"]) - set(said):
            raise ValueError("refusing to supersede a pinned memory (pins are never changed "
                             "by consolidation); unpin it first if that is intended")
        if merged_text.strip():
            _apply_update(meta, keep, merged_text.strip())
            changes.append(f"rewrote {keep} with merged text (prior text archived)")
        done = record_supersede(meta, keep, act["supersede"], f"consolidation {p['id']}")
        changes.append(f"{keep} supersedes {', '.join(done) or 'nothing new'}")
        if p["kind"].startswith("merge_"):
            took = _hand_on(meta, keep, act["supersede"])
            changes += [f"{keep} takes over: {', '.join(took)}"] if took else []
            # the relations read from the others are stated by the survivor as well
            mine, h = before[keep]["evidence"], _thash(_memory_text(keep))
            cited = sorted({rid for mid in act["supersede"] for rid, was in before[mid]["evidence"]
                            if was in ("", _thash(before[mid]["text"]))} - {
                                rid for rid, was in mine if was in ("", h)})
            changes += [f"{keep} is now cited for {len(cited)} relation(s) of theirs"] if cited else []
    elif op == "set_status":
        for mid in act["ids"]:
            change_status(meta, mid, act["status"])
            changes.append(f"{mid} -> {act['status']}")
    elif op == "set_layer":
        for mid in act["ids"]:
            meta["layers"][mid] = act["layer"]
            changes.append(f"{mid} layer -> {act['layer']}")
    elif op == "add_correction":
        old = act["replace"]
        try:
            payload = getattr(m.vector_store.get(old), "payload", None) or {}
        except Exception:
            raise ValueError("could not read the original memory. Retry approval.") from None
        # Use the original's metadata at approval, including any tags or type cleared since.
        labels = {key: meta[key][old] for key in ("tags", "types", "layers", "validity")
                  if meta[key].get(old)}
        if "validity" not in labels and labels.get("layers") == "working" \
                and payload.get("created_at"):
            # Keep the original TTL start instead of restarting the clock at correction.
            labels["validity"] = {"from": payload["created_at"]}
        labels["provenance"] = {"origin": "explicit", "source": f"correction {p['id']}"}
        labels["supersedes"] = {"ids": [old], "reason": "explicit correction feedback"}
        labels = json.loads(json.dumps(labels))         # no lists shared between the two
        uid = _user_id(payload.get("user_id"))
        new_id = _journaled({"op": "add", "user": uid, "since": _utc_now(),
                             "items": [{"text": act["text"], "labels": labels}],
                             "proposal": p["id"], "before": before},
                            lambda: _put_memory(uid, act["text"]))
        _store_changed()
        apply_labels(meta, new_id, labels)
        _holds_journal(meta)
        changes.append(f"added {new_id} (corrected fact), superseding {old}")
        ids = [old, new_id]
    else:
        raise ValueError(f"unknown proposal action '{op}'")
    try:
        after = _snapshot(meta, ids)
        if cited:
            after[keep]["evidence"] = [e for e in mine if e[0] not in cited] + [[r, h] for r in cited]
        log(before, after)
        _save_meta(meta)
    except Exception as e:
        if new_id:                       # never leave a second, unlabelled version behind
            _drop_memory(new_id)
            clear_journal(META_PATH)
        done = (" The merged text was already written (prior text in memory_history)."
                if op == "supersede" and merged_text.strip() else "")
        raise ValueError(f"not applied: {e}.{done}") from e
    return changes, "\n".join(x for x in (_move_evidence(before, after),
                                          _after_change(meta, ids).strip()) if x)


def _restore_snapshot(meta: dict, snap: dict, after: dict) -> list:
    """Put status/status_ts/layer/supersede relations (and text) back, and the labels that are
    still what the approval (snapshot `after`) made them."""
    changes = []
    for mid, st in snap.items():         # texts first, each one saved: they archive history
        if st.get("text") is not None and _memory_text(mid) not in (None, st["text"]):
            _apply_update(meta, mid, st["text"])
            _save_meta(meta)
            changes.append(f"restored text of {mid}")
    for mid, st in snap.items():
        for key, field in (("status", "status"), ("status_ts", "status_ts"), ("layers", "layer")):
            if st.get(field) is None:
                meta[key].pop(mid, None)
            else:
                meta[key][mid] = st[field]
        for key in _HANDED_ON:
            if key in st and meta[key].get(mid) == (after.get(mid) or {}).get(key):
                if st[key] is None:
                    meta[key].pop(mid, None)
                else:
                    meta[key][mid] = st[key]
        for n in [n for n, e in (meta.get("supersedes") or {}).items()
                  if n == mid or mid in ((e or {}).get("replaces") if isinstance(e, dict) else (e or []))]:
            meta["supersedes"].pop(n, None)
        for n, e in (st.get("supersedes") or {}).items():
            meta["supersedes"][n] = e
        changes.append(f"restored {mid}")
    return changes


@mcp.tool(output_schema=schemas.REVIEW_SCHEMA)
@_refuses_unreadable
def review_consolidation(proposal_id: str, decision: str, note: str = "",
                         merged_text: str = "", user_id: str = "") -> ToolResult:
    """Decide a consolidation proposal: approve (apply it now), reject (never
    re-proposed unless its memories change), or revert (undo an applied one from
    its change log). Approval is idempotent and refuses a proposal whose memories
    changed since it was made (stale). Nothing is ever deleted and pins are never
    touched; merges are supersede relations (+ optional `merged_text` for the
    kept memory, prior text archived)."""
    uid = _user_id(user_id)
    dec = (decision or "").strip().lower()
    aux, err = _aux_or_error()

    def res(ok, status, msg, changes=()):
        return _tool_result(("✅ " if ok else "❌ ") + msg,
                            {"ok": ok, "proposal_id": proposal_id, "status": status,
                             "changes": list(changes), "message": msg})
    if err:
        return res(False, "error", err)
    if dec not in ("approve", "reject", "revert"):
        return res(False, "error", "decision must be approve, reject or revert")
    with _store_lock:
        p = aux.get_proposal(proposal_id)
        if not p or p["user_id"] != uid:
            return res(False, "not_found", f"no proposal '{proposal_id}' for this user")
        if dec == "reject":
            if p["status"] != "pending":
                return res(False, p["status"], f"proposal is {p['status']}, not pending")
            aux.set_proposal(proposal_id, status="rejected", decided_at=_now_iso(),
                             decision_note=note)
            return res(True, "rejected", "rejected; it will not be proposed again "
                                         "unless its memories change")
        log = [e for e in aux.oplog(proposal_id) if e["op"] == "apply"]
        if p["status"] == "applied" and log and _undone_already(log[-1], _load_meta()):
            if aux.oplog(proposal_id)[-1]["op"] != "revert":
                aux.add_oplog(proposal_id, "revert", log[-1]["after"], log[-1]["before"])
            _move_evidence(log[-1]["after"], log[-1]["before"])
            _store_changed()
            aux.set_proposal(proposal_id, status="reverted", reverted_at=_now_iso())
            return res(dec == "revert", "reverted", "already reverted: its memories are as they "
                       "were before it was applied (an earlier revert was cut off before it was "
                       "marked)")
        if dec == "approve":
            if p["status"] == "applied":
                return res(True, "applied", "already applied (nothing done twice)")
            if p["status"] != "pending":
                return res(False, p["status"], f"proposal is {p['status']}; only pending ones "
                                               "can be approved")
            meta = _load_meta()
            if aux.get_proposal(proposal_id)["status"] == "applied" or \
                    _applied_already(aux.oplog(proposal_id), meta):
                log = aux.oplog(proposal_id)
                _move_evidence(log[-1]["before"], log[-1]["after"])
                _store_changed()
                aux.set_proposal(proposal_id, status="applied", decided_at=_now_iso(),
                                 applied_at=_now_iso(), decision_note=note)
                return res(True, "applied", "already applied (an earlier approval was cut off "
                                            "before it was marked)")
            current, created = {}, {}
            for mid in p["member_ids"]:
                current[mid], created[mid] = _memory_text_and_created(mid)
            missing = [mid for mid, t in current.items() if t is None]
            changed = [mid for mid, t in current.items()
                       if t is not None and _thash(t) not in p["fingerprint"].split(",")]
            # an alias proposal's members are its rename statements: they must still stand
            inactive = [mid for mid, t in current.items() if t is not None and
                        status_of(meta.get("status", {}), mid) != "active"] \
                if p["kind"] == "project_alias" else []
            # what the analysis finds, or the feedback says, once more is asked once more
            passing = MEMBER_CHANGED if p["kind"] in _FROM_FEEDBACK else WITHDRAWN
            if missing or changed or inactive:
                aux.set_proposal(proposal_id, status="stale", decision_note=passing)
                return res(False, "stale", "memories changed since the proposal "
                                           f"(missing {missing}, edited {changed}"
                                           + (f", no longer active {inactive}" if inactive else "")
                                           + "); run propose_consolidation again")
            if p["action"].get("op") == "supersede":
                projects = _projects.all_keys()
                tags = meta.get("tags") or {}
                scopes = {_consolidation_scope(tags.get(mid) or [], projects)
                          for mid in p["member_ids"]}
                if len(scopes) > 1:
                    aux.set_proposal(proposal_id, status="stale", decision_note=passing)
                    return res(False, "stale", "memories no longer share the same scope "
                                               "(tags or project aliases changed)")
                if p["kind"].startswith("merge_") and _joined_labels([{
                        "type": meta["types"].get(mid), "confidence": meta["confidence"].get(mid),
                        "origin": (meta["provenance"].get(mid) or {}).get("origin"),
                        "explicit_layer": meta["layers"].get(mid)} for mid in p["member_ids"]]) is None:
                    aux.set_proposal(proposal_id, status="stale", decision_note=passing)
                    return res(False, "stale", "these memories have different types, origins, "
                                               "confidences or layers, so a search by the lost one "
                                               "would miss the fact; nothing was changed")
            if p["kind"] == "merge_duplicates":
                windows = {_duplicate_window(mid, meta, created) for mid in p["member_ids"]}
                if len(windows) > 1:
                    aux.set_proposal(proposal_id, status="stale",
                                     decision_note=DUPLICATE_VALIDITY_MISMATCH)
                    return res(False, "stale", DUPLICATE_VALIDITY_MISMATCH + "; nothing was changed")
                # a merge proposal made before differing values were kept apart
                if _disagreeing(current[mid] for mid in p["member_ids"]):
                    aux.set_proposal(proposal_id, status="stale", decision_note=passing)
                    return res(False, "stale", "these memories disagree on a value (number, day "
                                               "or yes/no), so a merge would hide one; run "
                                               "propose_consolidation again for a "
                                               "resolve_conflict proposal; nothing was changed")
            # a merge proposal made before the memories had to say the same
            costs = _merge_costs(p, current, meta) if p["kind"] in (
                "merge_duplicates", "merge_preferences") else ""
            if costs:
                aux.set_proposal(proposal_id, status="stale", decision_note=passing)
                return res(False, "stale", "the memory to keep does not say the same as the "
                                           f"others (replaced → kept, {costs}), so this may hide "
                                           "a fact that still holds; run propose_consolidation "
                                           "again; nothing was changed")
            if p["kind"] in _HOLD_TOGETHER:
                now, keep = datetime.datetime.now().astimezone(), p["action"]["keep"]
                holds = {mid: _holds(mid, meta, created, now) for mid in p["member_ids"]}
                # only a member that recall still shows, or will show, can go missing
                if not all(_stands_in(holds[keep], h) for h in holds.values() if h["shown_from"]):
                    aux.set_proposal(proposal_id, status="stale", decision_note=APART_IN_TIME)
                    return res(False, "stale", APART_IN_TIME + ", so approving would hide a fact "
                                               "that still stands; nothing was changed")
            if p["kind"] == "retire_expired":
                lapsed = [mid for mid in p["member_ids"] if not _still_expired_working(mid, meta)]
                if lapsed:
                    aux.set_proposal(proposal_id, status="stale", decision_note=passing)
                    return res(False, "stale", "no longer an expired, active working memory "
                                               "(validity, layer, status or pin changed): "
                                               f"{lapsed}; nothing was changed")
            if p["kind"] == "correction":
                # already replaced (e.g. by an earlier correction): adding this corrected
                # fact as well would leave two versions of it standing
                replaced = [mid for mid in p["member_ids"]
                            if status_of(meta.get("status", {}), mid) == "superseded"]
                if replaced:
                    aux.set_proposal(proposal_id, status="stale", decision_note=passing)
                    return res(False, "stale", f"already superseded: {replaced}; send the "
                                               "correction for the memory that replaced it "
                                               "(get_memories shows it); nothing was changed")
            try:
                changes, warn = _apply_proposal(
                    p, meta, merged_text,
                    lambda before, after: aux.add_oplog(proposal_id, "apply", before, after))
            except (ValueError, StateUnreadable, StateWriteError) as e:
                return res(False, "pending", str(e))
            finally:
                _store_changed()
            aux.set_proposal(proposal_id, status="applied", decided_at=_now_iso(),
                             applied_at=_now_iso(), decision_note=note)
            return res(True, "applied", "applied: " + "; ".join(changes)
                       + (f"\n{warn}" if warn else ""), changes)
        # revert
        if p["status"] != "applied":
            return res(False, p["status"], f"proposal is {p['status']}; only applied ones "
                                           "can be reverted")
        if not log:
            return res(False, "applied", "no change log for this proposal")
        entry = log[-1]
        meta = _load_meta()
        if "projects" in entry["before"]:
            if _projects.data() != entry["after"]["projects"]:
                return res(False, "applied", "projects.json changed after the proposal was "
                                             "applied (projects, aliases or shared tags); "
                                             "restoring it would drop those changes, so edit "
                                             "the aliases by hand (project_aliases)")
            _projects.editable()                  # refuses while the file cannot be read
            _projects.save(entry["before"]["projects"])
            changes, warn = ["restored projects.json"], ""
        else:
            now_state = _snapshot(meta, list(entry["after"]))
            # (a revert that was cut off may have put the text back already)
            drift = [mid for mid, was in entry["after"].items() if not any(
                _same_state({mid: now_state[mid]}, {mid: {**was, "text": text}})
                for text in (was["text"], (entry["before"].get(mid) or was)["text"]))]
            if drift:
                return res(False, "applied", "these memories changed after the proposal was "
                                             f"applied: {drift}; revert them by hand "
                                             "(memory_history / set_status)")
            changes = _restore_snapshot(meta, entry["before"], entry["after"])
            added = [mid for mid in entry["after"] if mid not in entry["before"]]
            for mid in added:           # a memory the proposal added: retire, never delete
                change_status(meta, mid, "retired")
                changes.append(f"retired {mid} (added by the proposal)")
            _save_meta(meta)
            warn = "\n".join(x for x in (_move_evidence(entry["after"], entry["before"]),
                                         _after_change(meta, entry["after"]).strip()) if x)
        _store_changed()
        aux.add_oplog(proposal_id, "revert", entry["after"], entry["before"])
        aux.set_proposal(proposal_id, status="reverted", reverted_at=_now_iso())
        return res(True, "reverted", "reverted: " + "; ".join(changes)
                   + (f"\n{warn}" if warn else ""), changes)


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


@mcp.tool(output_schema=schemas.RELATION_SCHEMA)
def add_relation(subject: str, predicate: str, object: str, evidence_ids: str,
                 user_id: str = "", valid_from: str = "", valid_to: str = "") -> ToolResult:
    """Record an evidence-backed relation between two entities (projects,
    services, hosts, files...), e.g. ("app", "stores_vectors_in", "db-volume");
    `evidence_ids` (memory ids stating it) is required. recall_context follows
    relations and co-mentions for up to 2 hops; a relation counts only while its
    evidence memory is visible and unchanged."""
    uid = _user_id(user_id)
    aux, err = _aux_or_error()

    def res(ok, msg, rid=None, created=False):
        return _tool_result(("🔗 " if ok else "❌ ") + msg,
                            {"ok": ok, "relation_id": rid, "message": msg, "created": created})
    if err:
        return res(False, err)
    s, p, o = subject.strip(), re.sub(r"\s+", "_", predicate.strip().lower()), object.strip()
    if not (s and p and o) or norm_key(s) == norm_key(o) or not norm_key(s) or not norm_key(o):
        return res(False, "subject, predicate and object are required (and must differ)")
    ev_ids = [t for t in re.split(r"[,\s]+", evidence_ids or "") if t]
    if not ev_ids:
        return res(False, "evidence_ids is required: the memory id(s) stating this relation")
    vf, vt = normalize_when(valid_from), normalize_when(valid_to)
    if vf is None or vt is None or check_validity(vf or "", vt or ""):
        return res(False, "invalid valid_from/valid_to")
    with _store_lock:
        evidence = []
        for mid in ev_ids:
            owner, text = _memory_owner(mid)
            if text is None or owner != uid:
                return res(False, f"no memory '{mid}' for this user (evidence must exist)")
            evidence.append((mid, _thash(text)))
        alias_map = _projects.all_keys()
        sk, ok_ = norm_key(alias_map.get(norm_key(s), s)), norm_key(alias_map.get(norm_key(o), o))
        src = aux.entity(uid, s, sk)
        dst = aux.entity(uid, o, ok_)
        r = aux.add_relation(uid, src, p, dst, vf or "", vt or "", evidence)
        _store_changed()
    verb = "recorded" if r["created"] else "already known; evidence added"
    return res(True, f"{s} -{p}-> {o} {verb} (relation {r['id']})", r["id"], r["created"])


@mcp.tool(output_schema=schemas.RELATION_SCHEMA)
def remove_relation(relation_id: int, user_id: str = "") -> ToolResult:
    """Retract an explicit relation (by the id add_relation returned). The memory
    it cited is untouched."""
    uid = _user_id(user_id)
    aux, err = _aux_or_error()
    if err:
        return _tool_result(f"❌ {err}", {"ok": False, "message": err})
    with _store_lock:
        r = aux.remove_relation(uid, int(relation_id))
        _store_changed()
    msg = {"removed": f"relation {relation_id} removed", "already": "already removed",
           "not_found": f"no relation {relation_id} for this user"}[r]
    return _tool_result(("✅ " if r != "not_found" else "❌ ") + msg,
                        {"ok": r != "not_found", "relation_id": int(relation_id), "message": msg})


@mcp.tool(output_schema=schemas.EXPLORE_SCHEMA)
@_tells_degraded
def explore_relations(entity: str, depth: int = 2, user_id: str = "", project: str = "",
                      as_of: str = "", limit: int = 20) -> ToolResult:
    """Walk the relation graph from an entity (name, identifier, project or alias)
    up to `depth` hops (max 3): explicit relations and entities co-mentioned in
    memories, each edge with the memory ids that support it. Only visible
    evidence counts (this user, `project` scope, current or `as_of` validity)."""
    uid = _user_id(user_id)
    depth = max(1, min(3, int(depth or 2)))
    try:
        view = _view(as_of)
    except ValueError as e:
        return _tool_result(f"❌ {e}", {"entity": entity, "edges": [], "memories": [],
                                        "message": str(e)})
    with _store_lock:
        meta = _meta_view()
        c = _corpus(uid)
        alias_map = _projects.all_keys()
        start_key = norm_key(alias_map.get(norm_key(entity), entity))
        scope_keys = _projects.scope_keys(project) if project else set()
        shared = _projects.shared_keys()
        visible, left = set(), {}                  # left: index -> what keeps it out
        scope_of = _scope_test(c, meta, scope_keys, shared, alias_map) if scope_keys else None
        for i, row in enumerate(_visibility(c, meta)):
            if not _visible_row(row, view):
                left[i] = _hidden_by(row, view)
            elif scope_of and scope_of(i) == "out":
                left[i] = "scope"
            else:
                visible.add(i)
        explicit, _stale = _explicit_edges(uid, c, visible, view)
        aux = _get_aux()
        rel_ids, about_it, outdated = {}, set(c.ent_mems.get(start_key, ())), 0
        if aux:
            for r in _relations(aux, uid):
                rel_ids[(r["src_norm"], r["predicate"], r["dst_norm"])] = r["id"]
                if start_key in (r["src_norm"], r["dst_norm"]):
                    known = [(c.pos[mid], h) for mid, h in r["evidence"] if mid in c.pos]
                    about_it |= {i for i, _h in known}
                    outdated += bool(known) and all(h and h != c.hashes[i] for i, h in known)
        left_out = _left_out(c, meta, {i: left[i] for i in about_it if i in left}, shared)
        edges, frontier, seen, mem_ids = [], {start_key}, {start_key}, []
        for hop in range(1, depth + 1):
            nxt = set()
            for e in sorted(frontier):
                for e2, pred, ev in explicit.get(e, ()):
                    rid = rel_ids.get((e, pred, e2)) or rel_ids.get((e2, pred.lstrip("~"), e))
                    edges.append({"hop": hop, "from": e, "relation": pred, "to": e2,
                                  "evidence": [c.ids[i] for i in ev], "kind": "explicit",
                                  "relation_id": rid})
                    mem_ids += [c.ids[i] for i in ev]
                    if e2 not in seen and e2 not in c.hubs:
                        nxt.add(e2)
                for i in c.ent_mems.get(e, ()):
                    if i not in visible:
                        continue
                    for e2 in sorted(c.mentions[i]):
                        if e2 == e or e2 in c.hubs:
                            continue
                        edges.append({"hop": hop, "from": e, "relation": "co_mentioned", "to": e2,
                                      "evidence": [c.ids[i]], "kind": "mention",
                                      "relation_id": None})
                        mem_ids.append(c.ids[i])
                        if e2 not in seen:
                            nxt.add(e2)
            seen |= nxt
            frontier = nxt
            if len(edges) >= limit * 4:
                break
        cap = max(1, int(limit or 20))
        uniq = list(dict.fromkeys(mem_ids))
        more_edges, more_mems = max(0, len(edges) - cap * 3), max(0, len(uniq) - cap)
        partial = hop < depth and bool(frontier)      # stopped before the asked depth
        edges, uniq = edges[:cap * 3], uniq[:cap]
        mems = []
        for mid in uniq:
            i = c.pos[mid]
            mems.append({"id": mid, "rank": len(mems) + 1, "text": c.texts[i][:240],
                         "truncated": len(c.texts[i]) > 240, "chars": len(c.texts[i]),
                         **_item_meta(mid, meta, c, view)})
    for e in edges:
        e["from"] = c.ent_names.get(e["from"], e["from"])
        e["to"] = c.ent_names.get(e["to"], e["to"])
    lines = [f"🕸️ {entity} → {len(edges)} edge(s), {len(mems)} evidence memor"
             f"{'y' if len(mems) == 1 else 'ies'} (depth {depth})"]
    for e in edges:
        lines.append(f"  {'  ' * (e['hop'] - 1)}{e['from']} -{e['relation']}-> {e['to']}  "
                     f"[{', '.join(x[:8] for x in e['evidence'])}]")
    if left_out and not edges:
        lines.append(_left_out_note(left_out, "as_of=<date> looks at another day"))
    if outdated:
        lines.append(f"⚠️ {outdated} recorded relation(s) of {entity} not followed: the memory they "
                     "were read from has changed since (add_relation records them again)")
    data = {"entity": entity, "resolved": [c.ent_names.get(start_key, start_key)],
            "edges": edges, "memories": mems, "message": lines[0]}
    if left_out:
        data["left_out"] = left_out
    if more_edges or more_mems or partial:
        data["omitted"] = {"edges": more_edges, "memories": more_mems, "deeper_hops": partial}
        lines.append(f"… not shown (limit={cap}): {more_edges} edge(s), {more_mems} evidence "
                     "memor" + ("y" if more_mems == 1 else "ies")
                     + (f"; stopped at hop {hop}, deeper ones were not walked" if partial else "")
                     + "; raise limit= to see them")
    return _tool_result("\n".join(lines), data)


# MEM0_TOOLSET=lean hides the management tools from the tool list (they cost
# context tokens in every session); recall/feedback/get stay. Default: full.
_LEAN_HIDDEN = ("set_validity", "set_memory_layer", "project_aliases", "add_relation",
                "remove_relation", "explore_relations", "propose_consolidation",
                "review_consolidation")
if _TOOLSET == "lean":
    for _name in _LEAN_HIDDEN:
        mcp.remove_tool(_name)


# ---- low-friction recall: MCP prompt + resources -----------------------------
# Tools require the agent to *decide* to search; these make recall first-class so a
# user (or the agent) can pull memory into context with one action. The per-client
# proxy mirrors prompts/resources, so every connected client gets them too.

@mcp.prompt()
@_tells_degraded
def load_context(query: str = "") -> str:
    """Pull relevant long-term memories into the conversation as context. Invoke at
    the START of a task -- optionally with a topic/query -- so the agent recalls what
    it already knows instead of asking you to re-explain. With no query, the core and
    the newest memories are listed."""
    uid = DEFAULT_USER
    if query.strip() and _PIPELINE != "legacy":
        with _store_lock:
            meta = _meta_for_reading()
            core = _core_items(meta)
            lines = _core_lines(core, _core_note(meta))
        data = _recall_context_impl(query, token_budget=LOAD_CONTEXT_BUDGET, user_id=uid)
        core_ids = {it["id"] for it in core}
        if not data["no_answer"]:       # (a weak match stays listed: that is the one to check)
            data["items"] = [it for it in data["items"] if it["id"] not in core_ids]
        lines.append(_render_recall_text(data) if data["no_answer"] or data["items"]
                     or data["omitted"]["count"] else
                     f"🧠 What matches '{query}' is in the core memory above.")
        lines += ["", ("Treat these as established context, except weak matches. " if
                       data["no_answer"] else "Treat these as established context. ")
                      + "If any is now wrong/outdated, "
                      "reconcile with update_memory/supersede_memory; save new durable facts "
                      "with add_memory; fetch truncated ones with get_memories."]
        return "\n".join(lines)
    with _store_lock:
        meta = _meta_for_reading()
        core = _core_items(meta)
        lines = _core_lines(core, _core_note(meta))
        if query.strip():
            results = _semantic_search(query, uid, SEARCH_TOPK)
            head = f"Relevant memories for '{query}' (most relevant first):"
        else:
            results = sorted(_get_all(uid), reverse=True, key=lambda r: (
                r.get("updated_at") or r.get("created_at") or "", r.get("id")))
            head = "Stored memories:"
        links = links_of(meta)                  # context is what holds now
        total, core_ids = len(results), {it["id"] for it in core}
        results = [r for r in results if not not_current(
            r.get("id"), meta, {r.get("id"): r.get("created_at") or ""}, links=links)]
        past = total - len(results)
        results = [r for r in results if r.get("id") not in core_ids]
        if not query.strip() and len(results) > SEARCH_TOPK:
            head = (f"The {SEARCH_TOPK} newest of {len(results)} stored memories (the others: "
                    "recall_context(query) or list_memories):")
        results = results[:SEARCH_TOPK]
        if query.strip():
            _record_access([r.get("id") for r in results])
    if not total:
        return ("No stored memories yet. As you work, call add_memory to save durable "
                "facts (decisions, configs, paths, preferences) for next time.")
    if past and not core and not results:
        lines += [f"Nothing here holds now: {past} memories are superseded, retired, expired or not "
                  "valid yet (list_memories shows them)."]
    if results:
        lines += [head, ""]
        lines += [f"- [id: {r.get('id', 'N/A')}] {r.get('memory', '(empty)')}" for r in results]
    lines += ["",
              "Treat these as established context. If any is now wrong/outdated, "
              "reconcile with update_memory/delete_memory; save new durable facts with "
              "add_memory."]
    return "\n".join(lines)


@mcp.prompt()
@_tells_degraded
def curate_memories() -> str:
    """Run a maintenance pass over long-term memory, driven by YOU (the agent).
    Invoke periodically -- or whenever memory feels noisy -- to merge duplicates,
    drop stale facts, tighten wording, and keep the always-on core small and
    current. Usage stats and likely-duplicate clusters are provided as hints."""
    uid = DEFAULT_USER
    with _store_lock:
        results = _get_all(uid)
        meta = _meta_for_reading()
        existing = {r.get("id") for r in results}
        stale_stats = [mid for mid in list(meta["access"])
                       if mid not in existing and _memory_text(mid) is None]
        if stale_stats:
            for mid in stale_stats:
                meta["access"].pop(mid, None)
            try:
                _save_meta(meta)
            except (StateUnreadable, StateWriteError) as e:
                logger.warning("stale usage stats not removed: %s", e)
        core_ids = {it["id"] for it in _core_items(meta)}
        core_note = _core_note(meta)
        clusters = _duplicate_clusters(uid, _DUP_THRESHOLD, _DUP_MAX_DOCS)
        conflicts = _conflict_candidates(uid, _CONFLICT_LOW, _DUP_THRESHOLD, _DUP_MAX_DOCS)
        links = links_of(meta)
        marks = {r.get("id"): _mark(meta, r.get("id"), r.get("created_at") or "", links)
                 for r in results}
    # what was replaced or has ended is settled already: no duplicate, no conflict
    clusters = [cl for cl in ([it for it in cl if not marks.get(it["id"])] for cl in clusters)
                if len(cl) > 1]
    conflicts = [x for x in conflicts if not marks.get(x["a"]["id"]) and not marks.get(x["b"]["id"])]
    if not results:
        return "Nothing to curate: no memories stored."
    lines = [
        f"Memory curation pass — {len(results)} memories, {len(core_ids)} pinned "
        f"to core (budget {CORE_BUDGET} chars).",
        "",
        "Inventory (📌 = pinned to core; ⚠️/🛑/⌛/⏳ = does not hold now, kept as history; "
        "[type] = semantic category; used = times retrieved, last = last retrieval):",
        "",
    ]
    typemap = meta.get("types", {})
    provmap = meta.get("provenance", {})
    confmap = meta.get("confidence", {})
    for r in results:
        mid = r.get("id")
        st = meta["access"].get(mid) or {}
        created = date_of(r.get("created_at")) or "?"
        pin = " 📌" if mid in core_ids else ""
        lines.append(f"- [id: {mid}]{pin}{marks[mid]}{_fmt_type(typemap, mid)}"
                     f"{_fmt_provenance(provmap, mid)}"
                     f"{_fmt_confidence(confmap, mid)} "
                     f"(created {created}, used {st.get('count', 0)}x, "
                     f"last {st.get('last') or 'never'}) {r.get('memory', '(empty)')}")
    if core_note:
        lines += ["", core_note]
    if len(results) > _DUP_MAX_DOCS:
        lines += ["", "ℹ️ " + _too_many_note(len(results))]
    if clusters:
        lines += [
            "",
            f"🔁 Likely-duplicate clusters (cosine ≥ {_DUP_THRESHOLD}) — prime merge "
            "candidates; confirm they are truly redundant before merging:",
        ]
        for cl in clusters:
            lines.append(f"  • {len(cl)} similar:")
            for it in cl:
                lines.append(f"      [id: {it['id']}] {it['memory'][:110]}")
    if conflicts:
        lines += [
            "",
            f"⚔️ Conflict suspects (cosine in [{_CONFLICT_LOW}, {_DUP_THRESHOLD}) and "
            "disagreeing on a number/weekday/boolean/negation) — these may CONTRADICT "
            "each other; confirm, then keep the current one and reconcile the stale one:",
        ]
        for c in conflicts:
            lines.append(f"  • (sim {c['sim']:.2f})")
            lines.append(f"      [id: {c['a']['id']}] {c['a']['memory'][:110]}")
            lines.append(f"      [id: {c['b']['id']}] {c['b']['memory'][:110]}")
    lines += [
        "",
        "Curate now, one change at a time, using the tools:",
        "1. MERGE near-duplicates (see the 🔁 clusters above when present): "
        "update_memory(keep_id, merged_text) then delete_memory(other_id). Skip a "
        "cluster whose members are genuinely distinct facts.",
        "2. RESOLVE conflicts (see the ⚔️ suspects when present): decide which side is "
        "current, update_memory the survivor and delete_memory the stale one. The flag "
        "is a heuristic — confirm a real contradiction before acting.",
        "3. DELETE memories that are wrong, obsolete, superseded, or one-off trivia.",
        "4. REWRITE vague or bloated entries into one atomic, self-contained fact (update_memory).",
        "5. TYPE: set_memory_type on memories whose [type] is missing or wrong "
        "(fact, preference, decision, instruction, goal, commitment, relationship, "
        "context, event, learning, observation, artifact, error) so recall can be "
        "scoped by kind.",
        "6. CONFIDENCE: set_confidence(id, low|medium|high) where it clarifies trust; a "
        "low-confidence + old + unused memory is a re-review candidate (verify before deleting).",
        "7. CORE: pin_memory the few durable facts needed in most sessions (a high "
        "'used' count is a hint); unpin_memory core entries that no longer earn their "
        "always-on slot. Stay within the budget.",
        "8. Low usage alone is NOT a reason to delete: keep facts that are still true and durable.",
    ]
    if _TOOLSET == "full":
        lines.append("9. For a reviewable, revertible pass, call propose_consolidation and "
                     "approve/reject its proposals with review_consolidation (supersede-based, "
                     "nothing deleted).")
    lines.append("Finish with a short summary of what changed.")
    return "\n".join(lines)


def _core_lines(core: list, note: str) -> list:
    """The core section of load_context."""
    lines = []
    if core:
        lines += ["Core memory (always-on):", ""]
        lines += [f"- [id: {it['id']}{core_until(it)}] 📌 {it['memory']}" for it in core]
        lines += [""]
    return lines + ([note, ""] if note else [])


def _answer_context(question: str, uid: str = "") -> str:
    """Build a grounded-answer prompt: retrieve the most relevant memories for
    `question` and frame them so the CALLING LLM answers FROM them (with [id]
    citations) instead of guessing. Pure retrieval + framing -- there is NO
    server-side LLM call (the client is the brain). Kept as a plain function so it
    is unit-testable independently of the MCP prompt wrapper."""
    uid = _user_id(uid)
    weak, left_out = False, ""
    if _PIPELINE != "legacy":
        data = _recall_context_impl(question, user_id=uid, token_budget=LOAD_CONTEXT_BUDGET)
        weak = data["no_answer"]
        left_out = _left_out_note(data.get("left_out")) if weak else ""
        found = ["- " + _render_item(it).split(". ", 1)[1] for it in data["items"]]
    else:
        with _store_lock:
            results, meta = _semantic_search(question, uid, SEARCH_TOPK), _meta_view()
            _record_access([r.get("id") for r in results])
            found = [f"- [id: {r.get('id', 'N/A')}]"
                     f"{_mark(meta, r.get('id'), r.get('created_at') or '')} "
                     f"{r.get('memory', '(empty)')}" for r in results]
    unsaved = ("tell the user nothing is saved on this yet — do NOT guess — and offer "
               "to add_memory the answer once it is known.")
    if left_out:
        unsaved = (f"do NOT guess and do not say that nothing is saved.\n{left_out} Tell the user "
                   "that, or look them up (recall_context).")
    if not found:
        return (f"No stored memory is relevant to: {question!r}\n\n"
                + unsaved[0].upper() + unsaved[1:])
    lines = [
        "Answer the question using ONLY the memories below. Do not use outside "
        "knowledge. Cite the [id] of every memory you rely on.",
        "",
        f"Question: {question}",
        "",
        "Relevant memories (most relevant first):" if not weak else
        "No strong match (no_answer). These WEAK matches are only the closest memories: use one "
        "only if it states the answer itself; otherwise " + unsaved,
        "",
    ]
    lines += found
    lines += [
        "",
        "Rules: be concise and cite [id]s; if the memories are insufficient or "
        "contradict each other, say so explicitly instead of guessing; if any is "
        "outdated, reconcile it with update_memory / delete_memory.",
    ]
    return "\n".join(lines)


@mcp.prompt()
@_tells_degraded
def answer(question: str) -> str:
    """Answer a question grounded ONLY in stored long-term memory. The server
    retrieves the most relevant memories and frames them; YOU (the calling LLM)
    write the answer from them, citing each [id] you use -- this is the local,
    no-LLM server's equivalent of a RAG `answer` (retrieval here, generation by
    you). If the memories don't contain the answer, say so rather than guessing."""
    return _answer_context(question)


@mcp.resource("memory://all")
@_tells_degraded
def memory_all() -> str:
    """All stored memories for the default user, as readable text (with IDs)."""
    uid = DEFAULT_USER
    with _store_lock:
        results, meta = _get_all(uid), _meta_view()
        links = links_of(meta)
        lines = [f"[id: {r.get('id', 'N/A')}]"
                 f"{_mark(meta, r.get('id'), r.get('created_at') or '', links)} "
                 f"{r.get('memory', '(empty)')}" for r in results]
    return "\n".join(lines) or "No memories stored."


@mcp.resource("memory://core")
@_tells_degraded
def memory_core() -> str:
    """Core (always-on) memories: the pinned set, also mirrored to the core file."""
    with _store_lock:
        meta = _meta_for_reading()
        items, note = _core_items(meta), _core_note(meta)
    lines = [f"[id: {it['id']}{core_until(it)}] {it['memory']}" for it in items]
    if not items:
        lines = ["Core memory is empty. Pin identity-level durable facts with pin_memory(id)."]
    return "\n".join(lines + ([note] if note else []))


@mcp.resource("memory://search/{query}")
@_tells_degraded
def memory_search(query: str) -> str:
    """Hybrid-ranked memories relevant to {query}; read memory://search/<your terms>."""
    uid = DEFAULT_USER
    with _store_lock:
        if _PIPELINE != "legacy":
            res = _rank_v2(query, uid, view=_view(), gate="lenient")
            results = _search_rows(res)
            left_out = "" if res["strong"] else _left_out_note(res["left_out"])
        else:
            results, left_out, meta = _semantic_search(query, uid, SEARCH_TOPK), "", _meta_view()
            for r in results:                          # this path does not look at the status
                r["mark"] = _mark(meta, r.get("id"), r.get("created_at") or "")
        _record_access([r.get("id") for r in results if not r.get("weak")])
    lines = [f"[id: {r.get('id', 'N/A')}]{r.get('mark', '')} "
             + (f"{r['weak']} " if r.get("weak") else "")
             + r.get("memory", "(empty)") for r in results]
    if not results:
        lines = [f"No results for '{query}'."]
    elif results[0].get("weak"):
        lines.insert(0, f"No strong match for '{query}'; {_WEAK_ONLY}:")
    return "\n".join(lines + ([left_out] if left_out else []))


if __name__ == "__main__":
    # Refresh the core file at startup so it reflects the store even after
    # offline changes (migrations, restores) or a deleted/missing file.
    try:
        _refresh_core(_load_meta())
    except Exception as e:
        logger.warning("core file startup sync failed: %s", e)
    _get_aux()
    if os.environ.get("MEM0_RERANKER_PRELOAD", "0").strip().lower() in ("1", "true", "yes"):
        _reranker.preload_async()

    def _warm_corpus():
        # build the default user's recall index and run one throwaway query
        # embedding in the background, so the first recall after a (re)start pays
        # neither the index build nor the accelerator's first-inference setup
        try:
            with _store_lock:            # same lock as tool bodies: one model user at a time
                _load_index_cache()
                _corpus(DEFAULT_USER)
                _embed_queries(["query: warm-up"])
        except Exception as e:
            logger.debug("corpus warm-up skipped: %s", e)
    if _PIPELINE != "legacy":
        threading.Thread(target=_warm_corpus, name="corpus-warmup", daemon=True).start()
    transport = os.environ.get("MEM0_MCP_TRANSPORT", "stdio")

    def _on_term(signum, frame):
        # Persist what only lives in memory (usage stats, new index entries), then go. The
        # waits are bounded: a tool holding the lock must not keep the process alive.
        #  http:  uvicorn captures SIGTERM, drains requests, then RE-RAISES it after its own
        #         shutdown; this handler runs at that point, so a normal exit is enough.
        #  stdio: nothing drains, and a normal exit would wait for the thread that is
        #         blocked reading stdin until the client closes it. Die by the signal.
        got = _store_lock.acquire(timeout=5.0 if transport == "http" else 1.0)
        if got:
            try:
                _flush_access_locked()
                c = _corpus_cache.get(DEFAULT_USER)
                # The cache is derived and can be rebuilt. On stdio, saving it here can delay
                # SIGTERM behind a large JSON write; only durable usage stats must finish.
                if transport == "http" and c is not None and _index_cache_dirty:
                    _save_index_cache(c)
            except Exception as e:
                logger.warning("state not saved on SIGTERM: %s", e)
            finally:
                _store_lock.release()
        if transport == "http":
            raise SystemExit(0)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        signal.raise_signal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, _on_term)
    if transport == "http":
        _idle_enabled = True   # enable idle auto-shutdown for the shared backend
        host = os.environ.get("MEM0_MCP_HOST", "127.0.0.1")
        from starlette.middleware import Middleware as AsgiMiddleware
        from mem0_http_guard import LoopbackOnly, is_loopback
        mcp.run(
            transport="http",
            # No server push. Avoid the SDK standalone GET stream racing session DELETE.
            stateless_http=True,
            host=host,
            middleware=[AsgiMiddleware(LoopbackOnly)] if is_loopback(host) else [],
            port=int(os.environ.get("MEM0_MCP_PORT", "8765")),
            show_banner=False,
        )
    else:
        mcp.run(show_banner=False)
