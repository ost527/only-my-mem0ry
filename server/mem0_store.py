"""Shared, lightweight store/meta utilities used by the server, the migration
scripts, and the HTML viewer.

Design constraint: this module imports ONLY the stdlib at top level (no mem0,
Chroma, or sentence-transformers), so importing it is cheap and side-effect-free
and it can be unit-tested without the embedder. Functions that need Chroma
(backup/recreate during migrations) take an already-constructed client as an
argument, so chromadb is never imported here.
"""
import os
import re
import json
import glob
import time
import fcntl
import shutil
import socket
import logging
import datetime

logger = logging.getLogger("mem0-mcp.store")


def expand(p: str) -> str:
    """Absolute, user-expanded path."""
    return os.path.abspath(os.path.expanduser(p))


def atomic_write(path: str, text: str) -> None:
    """Write text durably: write to a temp file (flushed + fsync'd so the bytes
    reach disk), then atomically rename over the target. A reader never sees a
    half-written file, and the content survives a crash/power-loss after we
    return -- not just an in-flight tear."""
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


# ---- single-writer lock (one process may write the Chroma store at a time) ---
# The in-process lock in the server only serializes calls WITHIN one backend; it
# cannot stop a SECOND process (a second backend, or an offline tool like
# migrate_*/ingest_file) from opening the same store and corrupting the HNSW
# index with two concurrent writers. An advisory OS file lock on a lockfile inside
# the store dir closes that gap for EVERY writer: whoever holds it writes; anyone
# else refuses. Shared here so the backend and the offline tools enforce the very
# same lock (not two different guards).
WRITER_LOCKFILE = ".writer.lock"


class SingleWriterLockError(RuntimeError):
    """Raised when the store's single-writer lock is already held by another
    process, so the caller must refuse to write rather than risk corruption."""

    def __init__(self, chroma_path: str):
        self.chroma_path = chroma_path
        super().__init__(
            f"another process holds the single-writer lock on {chroma_path}")


def acquire_single_writer_lock(chroma_path: str, retry_seconds: float = 10.0):
    """Acquire an exclusive, non-blocking advisory lock on the store dir so only
    ONE process ever writes the Chroma store at a time (the backend OR an offline
    tool -- never both). Returns the held-open file handle; the CALLER MUST keep a
    reference for as long as it may write (the OS releases the lock when the handle
    is closed or the process exits). On contention we retry briefly to ride out a
    backend-restart race, then raise SingleWriterLockError. The pid is written to
    the lockfile only AFTER the lock is held (the file is opened append+read and
    truncated post-acquire), so a loser can never clobber the winner's pid."""
    os.makedirs(chroma_path, exist_ok=True)
    lockfile = os.path.join(chroma_path, WRITER_LOCKFILE)
    fh = open(lockfile, "a+")                 # append+read: never truncates on open
    deadline = time.monotonic() + max(0.0, retry_seconds)
    while True:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if time.monotonic() >= deadline:
                fh.close()
                raise SingleWriterLockError(chroma_path)
            time.sleep(0.25)
    # We hold the lock now: safe to record our pid (overwriting any stale content).
    fh.seek(0)
    fh.truncate(0)
    fh.write(str(os.getpid()))
    fh.flush()
    return fh


# ---- pin/usage sidecar (memory_meta.json) ------------------------------------

def load_meta(path: str) -> dict:
    """Load the pin/usage sidecar, tolerating a missing or corrupt file. Always
    returns a dict with at least {"pinned": [...], "access": {...}, "tags": {...},
    "types": {...}, "provenance": {...}, "confidence": {...}, "history": {...},
    "status": {...}, "supersedes": {...}, "layers": {...}, "validity": {...},
    "status_ts": {...}}."""
    try:
        with open(path, encoding="utf-8") as f:
            meta = json.load(f)
        if not isinstance(meta, dict):
            meta = {}
    except (OSError, ValueError):
        meta = {}
    meta.setdefault("pinned", [])
    meta.setdefault("access", {})
    meta.setdefault("tags", {})
    meta.setdefault("types", {})
    meta.setdefault("provenance", {})
    meta.setdefault("confidence", {})
    meta.setdefault("history", {})
    meta.setdefault("status", {})
    meta.setdefault("supersedes", {})
    # recall v2 (absent in older sidecars; missing == derived/default)
    meta.setdefault("layers", {})       # id -> explicit layer (semantic/episodic/...)
    meta.setdefault("validity", {})     # id -> {"from": ..., "to": ...} valid time
    meta.setdefault("status_ts", {})    # id -> when its status last changed
    return meta


def save_meta(path: str, meta: dict) -> None:
    """Persist the sidecar atomically. Best-effort: a write failure is logged, not
    raised, because stats/pin bookkeeping must never crash a memory operation."""
    try:
        atomic_write(path, json.dumps(meta, ensure_ascii=False, indent=1))
    except OSError as e:
        logger.warning("could not persist memory meta %s: %s", path, e)


# ---- tags (lightweight labels for scoping search) ----------------------------

def normalize_tags(tags) -> list:
    """Normalize a tag spec into a sorted, deduped, lowercased list. Accepts a
    comma/space-separated string or a list; drops empties and a leading '#'.
    e.g. "Proj-32min, #infra infra" -> ["infra", "proj-32min"]."""
    if not tags:
        return []
    parts = []
    items = [tags] if isinstance(tags, str) else list(tags)
    for it in items:
        parts.extend(re.split(r"[,\s]+", str(it)))
    seen = set()
    for p in parts:
        t = p.strip().lstrip("#").strip().lower()
        if t:
            seen.add(t)
    return sorted(seen)


# ---- memory type (single semantic category per memory) -----------------------
# A controlled vocabulary (memanto-style) so the agent can categorize WHAT a
# memory is and later scope recall to one kind -- e.g. "show me my decisions" or
# "recall the user's preferences". Unlike tags (free-form, many per memory), a
# memory has at most ONE type, drawn from this fixed set, so the categorization
# stays consistent and filterable. Stored in the sidecar (memory_meta.json) like
# tags, so it survives mem0's update() and never affects embeddings/ranking.
MEMORY_TYPES = (
    "fact",          # an objective, verifiable statement
    "preference",    # how the user likes things done
    "decision",      # a choice that was made (and ideally why)
    "instruction",   # a standing directive the agent should follow
    "goal",          # a desired future outcome
    "commitment",    # a promise/obligation with a due expectation
    "relationship",  # how entities (people, systems, projects) relate
    "context",       # background/situational information
    "event",         # something that happened at a point in time
    "learning",      # an insight/lesson derived from experience
    "observation",   # a noted state of the world (less certain than a fact)
    "artifact",      # a concrete output/asset (file, path, link, snippet)
    "error",         # a recorded mistake/failure to avoid repeating
)


def normalize_type(mem_type) -> "str | None":
    """Normalize a memory type to one of MEMORY_TYPES.

    Returns:
      - ""   when the input is empty/None (i.e. "no type"),
      - the canonical lowercase type when it is recognized (leading '#' and
        surrounding whitespace tolerated, e.g. " #Decision " -> "decision"),
      - None when the input is non-empty but NOT a recognized type, so callers
        can reject it (or warn) with the valid list.

    Pure and deterministic (no aliases/fuzzy matching) so behaviour is
    predictable; the caller surfaces MEMORY_TYPES on a None result."""
    if not mem_type:
        return ""
    s = str(mem_type).strip().lstrip("#").strip().lower()
    if not s:
        return ""
    return s if s in MEMORY_TYPES else None


# ---- provenance (where a memory came from) -----------------------------------
# memanto-style provenance so the agent can tell EXPLICIT facts (the user said it)
# from INFERRED ones (deduced from context) or IMPORTED ones (ingested from a
# file/doc), plus a free-text source ref. Like tags/types this lives in the sidecar
# as provenance[id] = {"origin": <one of PROVENANCE_ORIGINS or "">, "source": <str>},
# so it survives mem0's update() and never affects embeddings/ranking.
PROVENANCE_ORIGINS = (
    "explicit",   # stated directly by the user / an authoritative source
    "inferred",   # deduced by the agent from context (less certain)
    "imported",   # ingested from an external artifact (file, doc, page)
)


def normalize_origin(origin) -> "str | None":
    """Normalize a provenance origin to one of PROVENANCE_ORIGINS.

    Same 3-way contract as normalize_type: "" for empty/None, the canonical
    lowercase origin when recognized (leading '#'/whitespace tolerated), or None
    when non-empty but unrecognized so the caller can reject/warn with the list."""
    if not origin:
        return ""
    s = str(origin).strip().lstrip("#").strip().lower()
    if not s:
        return ""
    return s if s in PROVENANCE_ORIGINS else None


# ---- confidence (how sure we are a memory is true) ---------------------------
# A COARSE, deterministic enum -- not a float -- so there is no fake precision and
# the CLIENT (the brain) assigns it by judgement. Stored in the sidecar like
# tags/types/provenance, so it survives mem0's update() and never affects
# embeddings/ranking. Used to (a) render a label, (b) hint curation (low + old +
# unused = re-review candidate), (c) optionally scope recall with
# search_memories(min_confidence=...) and an opt-in confidence tie-break.
CONFIDENCE_LEVELS = ("low", "medium", "high")
# Ordinal rank for the min_confidence comparison and the optional tie-break.
CONFIDENCE_RANK = {"low": 1, "medium": 2, "high": 3}


def normalize_confidence(value) -> "str | None":
    """Normalize a confidence to one of CONFIDENCE_LEVELS.

    Same 3-way contract as normalize_type/normalize_origin: "" for empty/None, the
    canonical lowercase level when recognized (leading '#'/whitespace tolerated), or
    None when non-empty but unrecognized so the caller can reject/warn with the list."""
    if not value:
        return ""
    s = str(value).strip().lstrip("#").strip().lower()
    if not s:
        return ""
    return s if s in CONFIDENCE_LEVELS else None


# ---- status (is this memory still current?) ----------------------------------
# The store is append-only in practice: when a fact changes, the agent writes a NEW
# memory saying "the old one was wrong" and the stale one keeps ranking in search.
# Status makes that supersession explicit WITHOUT deleting anything, so the store
# can do what a curated wiki does -- answer with current truth by default while
# keeping the trail of how we got there. Stored in the sidecar like
# tags/types/provenance/confidence, so it survives mem0's update() and never
# affects embeddings/ranking.
MEMORY_STATUSES = (
    "active",      # current truth (the default; absent == active)
    "superseded",  # a later memory replaced this one (see supersedes map)
    "retired",     # no longer relevant at all (project dead, tool removed)
)
# Only these are returned by search unless the caller opts in.
DEFAULT_SEARCH_STATUSES = ("active",)


def normalize_status(value) -> "str | None":
    """Normalize a status to one of MEMORY_STATUSES.

    Same 3-way contract as normalize_type/normalize_origin/normalize_confidence:
    "" for empty/None (meaning "unset", which reads as active), the canonical
    lowercase status when recognized, or None when non-empty but unrecognized."""
    if not value:
        return ""
    s = str(value).strip().lstrip("#").strip().lower()
    if not s:
        return ""
    return s if s in MEMORY_STATUSES else None


def status_of(statusmap: dict, mid: str) -> str:
    """Effective status of a memory. An absent entry means 'active' so the whole
    existing store reads as current without a migration."""
    return (statusmap or {}).get(mid) or "active"


def is_visible(statusmap: dict, mid: str, allowed=DEFAULT_SEARCH_STATUSES) -> bool:
    """Whether a memory should surface in a recall scoped to `allowed` statuses."""
    return status_of(statusmap, mid) in allowed


def forget_supersede(meta: dict, mid: str) -> None:
    """Drop every trace of `mid` from the status/supersedes maps.

    Called when a memory is deleted. Without this the sidecar keeps growing stale
    entries: the id stays marked `superseded` forever, and other memories keep
    claiming to replace something that no longer exists -- which then renders as
    'SUPERSEDED by <dead id>'. A relation left with no remaining targets is removed
    entirely rather than kept as an empty shell."""
    (meta.get("status") or {}).pop(mid, None)
    (meta.get("status_ts") or {}).pop(mid, None)
    supmap = meta.get("supersedes") or {}
    supmap.pop(mid, None)                       # it replaced things: relation goes
    for owner in list(supmap):
        entry = supmap[owner]
        replaces = entry.get("replaces") if isinstance(entry, dict) else entry
        if not replaces or mid not in replaces:
            continue
        left = [x for x in replaces if x != mid]
        if left:
            if isinstance(entry, dict):
                entry["replaces"] = left
            else:
                supmap[owner] = left
        else:
            supmap.pop(owner, None)


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def record_supersede(meta: dict, new_id: str, old_ids, reason: str = "") -> list:
    """Mark `old_ids` as superseded BY `new_id` and record the relation.

    Nothing is deleted -- the old memories stay in Chroma and stay reachable via
    search_memories(include_superseded=True) and memory_history. Returns the ids
    that actually changed (already-superseded ones are skipped) so callers can
    report honestly. Pure sidecar bookkeeping: vectors and text are untouched."""
    statusmap = meta.setdefault("status", {})
    supmap = meta.setdefault("supersedes", {})
    stamps = meta.setdefault("status_ts", {})
    now = _now_iso()
    changed = []
    for oid in old_ids:
        if not oid or oid == new_id:
            continue
        if statusmap.get(oid) == "superseded":
            continue
        statusmap[oid] = "superseded"
        stamps[oid] = now
        changed.append(oid)
    if changed:
        entry = supmap.setdefault(new_id, {"replaces": [], "reason": ""})
        # tolerate an older list-shaped value from a hand-edited sidecar
        if isinstance(entry, list):
            entry = {"replaces": entry, "reason": ""}
            supmap[new_id] = entry
        merged = sorted(set(entry.get("replaces") or []) | set(changed))
        entry["replaces"] = merged
        entry["ts"] = now
        if reason:
            entry["reason"] = reason
    return changed


# ---- temporal filtering (day-grained, deterministic) -------------------------
# created_at / updated_at already live in the Chroma payload, so since/until/
# changed_since filters are a pure post-filter over the search pool -- ranking is
# never touched. We compare at DATE granularity to keep the contract simple and
# predictable regardless of the time/zone suffix on a stored ISO timestamp.

def parse_date(value) -> "str | None":
    """Parse a date filter into a canonical 'YYYY-MM-DD' string for day-grained
    temporal comparison. Accepts 'YYYY-MM-DD' or any ISO-8601 prefix (e.g.
    '2026-06-14T10:00:00' -> '2026-06-14'; the time part is ignored). Returns ""
    for empty/None, the normalized date when valid, or None when non-empty but
    unparseable so the caller can reject it."""
    if not value:
        return ""
    s = str(value).strip()
    if not s:
        return ""
    head = s[:10]
    try:
        datetime.date.fromisoformat(head)
    except ValueError:
        return None
    return head


def date_of(ts) -> str:
    """Local-calendar 'YYYY-MM-DD' of an ISO timestamp (or '' if missing/blank).
    mem0 stores created_at/updated_at in UTC (e.g. '...+00:00'); we convert to the
    machine's LOCAL timezone before taking the day, so since/until/changed_since
    match the calendar day the user means (the server runs on the user's machine;
    in UTC CI this is a no-op). Naive or date-only values are used as-is; an
    unparseable value falls back to its first 10 chars."""
    if not ts:
        return ""
    s = str(ts)
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        return s[:10]
    if dt.tzinfo is not None:
        dt = dt.astimezone()
    return dt.date().isoformat()


# ---- core (always-on) memory mirror ------------------------------------------

def render_core_file(items: list) -> str:
    """Render the always-on CORE_MEMORY.md mirror from resolved core items
    ([{id, memory}]). Pure (no I/O) so it is easy to test."""
    body = ("\n".join(f"- {it['memory']}  (id: {it['id']})" for it in items)
            if items else "(core memory is empty -- pin_memory adds entries)")
    return (
        "# Core memory (always-on) — only-my-mem0ry\n"
        "<!-- Auto-generated; do not edit. Manage with pin_memory / unpin_memory. -->\n\n"
        f"{body}\n"
    )


def core_used(items: list) -> int:
    """Total characters consumed by the given core items (for budget checks)."""
    return sum(len(it["memory"]) for it in items)


# ---- backend liveness (used by proxy + migration guards) ---------------------

def is_backend_up(host: str, port: int, timeout: float = 0.3) -> bool:
    """True if something is listening on host:port (the shared HTTP backend)."""
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


# ---- offline migration helpers (Chroma client passed in by the caller) -------

def backup_store(path: str) -> str:
    """Copy the Chroma store dir to <path>.bak.<timestamp> and return the backup
    path. Call before any in-place migration."""
    backup = f"{path}.bak.{int(time.time())}"
    shutil.copytree(path, backup)
    return backup


def prune_old_backups(path: str, keep: int) -> list:
    """Delete all but the newest `keep` '<path>.bak.<ts>' backups, returning the
    removed paths. No-op when keep is falsy or <= 0 (the default behaviour: keep
    everything). Opt-in; the migration scripts call it via MEM0_BACKUP_KEEP."""
    if not keep or keep <= 0:
        return []
    # 10-digit unix timestamps -> lexical sort == chronological (oldest first).
    backups = sorted(glob.glob(f"{path}.bak.*"))
    removed = []
    for b in backups[:-keep]:
        try:
            shutil.rmtree(b)
            removed.append(b)
        except OSError:
            pass
    return removed


def recreate_collection_cosine(client, name: str, ids, embeddings, metadatas, documents=None):
    """Drop and recreate the named collection with cosine distance, re-adding the
    given vectors/payloads (preserving ids + metadata). `client` is an already-open
    chromadb client, so this module never imports chromadb. The re-add is CHUNKED
    so a large store can't exceed Chroma's max add-batch size (a single add() of
    every vector throws above that limit). Returns the new collection; the caller
    is responsible for any count assertion."""
    client.delete_collection(name)
    col = client.create_collection(name, metadata={"hnsw:space": "cosine"})
    try:
        max_bs = int(client.get_max_batch_size())
    except Exception:
        max_bs = 5000
    batch = max(1, min(max_bs, 5000))
    for start in range(0, len(ids), batch):
        end = start + batch
        kw = dict(ids=ids[start:end], embeddings=embeddings[start:end],
                  metadatas=metadatas[start:end])
        if documents is not None:
            kw["documents"] = documents[start:end]
        col.add(**kw)
    return col
