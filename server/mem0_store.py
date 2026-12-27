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
import shlex
import copy
import time
import fcntl
import shutil
import socket
import hashlib
import logging
import plistlib
import unicodedata
import datetime
import contextlib

logger = logging.getLogger("mem0-mcp.store")


def expand(p: str) -> str:
    """Absolute, user-expanded path."""
    return os.path.abspath(os.path.expanduser(p))


class StateUnreadable(RuntimeError):
    """A state file EXISTS but cannot be read as what it should be (permissions,
    damaged JSON, zero bytes, wrong shape). It must never be treated as empty, and
    must not be written until it reads again: the next save would erase it."""

    def __init__(self, path: str, reason, hint: str = ""):
        self.path, self.reason = path, str(reason)
        super().__init__(
            f"cannot read {path} ({self.reason}); nothing was changed. "
            + (hint or "Fix the file or its permissions, or put a backup of it back: it is "
                       "picked up again without a restart. To start over without it, "
                       "stop the server and move the file away"))


class StateWriteError(OSError):
    """A state file could not be written; what is on disk is unchanged."""

    def __init__(self, path: str, reason):
        self.path, self.reason = path, str(reason)
        super().__init__(f"cannot write {path} ({self.reason})")


def installed_server_env(path: str = "") -> dict:
    """The installed launchd server's environment, or {} when it is not installed.
    A present but unreadable plist is an error: silently using the default store would make
    offline tools read or write a different database while reporting success."""
    path = expand(path or os.environ.get(
        "MEM0_SERVER_PLIST", "~/Library/LaunchAgents/com.only-my-mem0ry.server.plist"))
    if not os.path.lexists(path):
        return {}
    try:
        with open(path, "rb") as f:
            data = plistlib.load(f)
        env = data.get("EnvironmentVariables") if isinstance(data, dict) else None
        if not isinstance(env, dict):
            raise ValueError("EnvironmentVariables is not a dictionary")
        return {str(k): str(v) for k, v in env.items() if str(k).startswith("MEM0_")}
    except (OSError, ValueError, TypeError, plistlib.InvalidFileException) as e:
        raise StateUnreadable(path, e, "Fix or remove the installed plist before running an "
                              "offline memory tool; no store was opened") from e


def apply_installed_server_env(path: str = "") -> dict:
    """Fill absent MEM0_* values from the installed plist. Explicit process env wins."""
    installed = installed_server_env(path)
    for key, value in installed.items():
        os.environ.setdefault(key, value)
    return installed


def private_umask() -> None:
    """Entry points call this first: whatever this process creates from here on (Chroma
    files, SQLite -wal/-shm, mem0's own state) is readable by the owner only."""
    os.umask(os.umask(0o077) | 0o077)


def make_private_dir(path: str) -> None:
    """Create a missing directory (and missing parents) with mode 0700. An existing
    directory keeps the mode its owner gave it."""
    path = os.path.abspath(path)
    if os.path.isdir(path):
        return
    parent = os.path.dirname(path)
    if parent != path:
        make_private_dir(parent)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        if not os.path.isdir(path):
            raise


def open_private(path: str):
    """open(path, "w"), but a new file gets mode 0600 (exports hold every memory)."""
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w",
                     encoding="utf-8")


def _fsync_dir(path: str) -> None:
    """Make a rename or unlink itself durable (best-effort: not every filesystem can)."""
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic_write(path: str, text: str) -> None:
    """Write text durably: write to a temp file (flushed + fsync'd so the bytes
    reach disk), then atomically rename over the target. A reader never sees a
    half-written file, and the content survives a crash/power-loss after we
    return -- not just an in-flight tear. A new file gets mode 0600; an existing
    one keeps its mode. A link stays a link: the file it points to is written."""
    data = text.encode("utf-8")
    path = os.path.realpath(path)
    try:
        mode = os.stat(path).st_mode & 0o777
    except OSError:
        mode = 0o600
    tmp = f"{path}.tmp"
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            with contextlib.suppress(OSError):      # exFAT, SMB: no file modes to keep
                os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _fsync_dir(os.path.dirname(path) or ".")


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
    make_private_dir(chroma_path)
    lockfile = os.path.join(chroma_path, WRITER_LOCKFILE)
    # append+read: never truncates on open
    fh = os.fdopen(os.open(lockfile, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600), "a+")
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

# key -> its type. An absent key or null reads as empty (older sidecars); a key of another
# type means this is not a file we wrote, so it is unreadable, not empty.
_META_KEYS = {
    "pinned": list, "access": dict, "tags": dict, "types": dict, "provenance": dict,
    "confidence": dict, "history": dict, "status": dict, "supersedes": dict,
    # recall v2 (absent in older sidecars; missing == derived/default)
    "layers": dict,      # id -> explicit layer (semantic/episodic/...)
    "validity": dict,    # id -> {"from": ..., "to": ...} valid time
    "inactive_spans": dict,  # id -> intervals before reactivation without a replacement
    "status_ts": dict,   # id -> when its status last changed
}


def read_json_state(path: str):
    """Parsed JSON of a state file, or None when there is no such file. Anything
    else that keeps it from being read raises StateUnreadable."""
    raw = None
    try:
        with open(path, "rb") as f:
            raw = f.read()
        return json.loads(raw.decode("utf-8"))
    except FileNotFoundError:
        if os.path.islink(path):
            raise StateUnreadable(path, "the link points to a missing file") from None
        return None
    except OSError as e:
        raise StateUnreadable(path, e.strerror or e) from e
    except (ValueError, RecursionError) as e:
        raise StateUnreadable(path, f"not valid JSON: {e}" if raw else "the file is empty") from e


def empty_meta() -> dict:
    return {key: kind() for key, kind in _META_KEYS.items()}


def load_meta(path: str) -> dict:
    """Load the pin/usage sidecar. A missing file is a new store: the result always
    has every key of _META_KEYS. A file that exists but cannot be read raises
    StateUnreadable -- taking it for empty would let the next save erase every tag,
    status, pin and history entry."""
    meta = read_json_state(path)
    if meta is None and not os.path.exists(path):
        meta = {}
    if not isinstance(meta, dict):
        raise StateUnreadable(path, "the top level is not a JSON object")
    for key, kind in _META_KEYS.items():
        if meta.get(key) is None:
            meta[key] = kind()
        if not isinstance(meta[key], kind):
            raise StateUnreadable(path, f"'{key}' is not a JSON "
                                        f"{'array' if kind is list else 'object'}")
        if kind is dict:                # a null entry reads as an absent one
            meta[key] = {k: v for k, v in meta[key].items() if v is not None}
    meta["pinned"] = [mid for mid in meta["pinned"] if isinstance(mid, str)]
    return meta


def save_meta(path: str, meta: dict) -> str:
    """Persist the sidecar atomically and return the saved text. Raises StateWriteError on failure (the file on
    disk is then unchanged), so no caller can report a change that was not saved."""
    text = json.dumps(meta, ensure_ascii=False, indent=1)
    try:
        atomic_write(path, text)
    except (OSError, ValueError) as e:
        logger.warning("could not persist memory meta %s: %s", path, e)
        raise StateWriteError(path, getattr(e, "strerror", None) or e) from e
    return text


# ---- journal: one change of memory texts, crash-safe --------------------------
# A memory's text lives in Chroma, its history and labels in the sidecar; nothing
# commits both at once. So the change is described in a small file next to the sidecar
# BEFORE the text is touched, and the file is removed only once a sidecar that holds the
# change is saved: until then it is the only copy of the prior text. After
# a crash settle_journal() looks at the actual text: changed -> the history entry and
# labels are completed; unchanged -> the record is dropped (no history of a change
# that never happened).

def journal_path(meta_path: str) -> str:
    return meta_path + ".journal"


def write_journal(meta_path: str, record: dict) -> None:
    path = journal_path(meta_path)
    try:
        atomic_write(path, json.dumps(record, ensure_ascii=False))
    except (OSError, ValueError) as e:
        raise StateWriteError(path, getattr(e, "strerror", None) or e) from e


def read_journal(meta_path: str) -> "dict | None":
    path = journal_path(meta_path)
    rec = read_json_state(path)
    if rec is None and not os.path.exists(path):
        return None
    if not (isinstance(rec, dict) and rec.get("op") in ("update", "delete", "add")):
        raise StateUnreadable(path, "not a change record")
    if rec["op"] == "add":
        shape = {"user": str, "since": str, "items": list}
    else:
        shape = {"id": str, "entry": (dict, type(None))}
    bad = [k for k, kind in shape.items() if k not in rec or not isinstance(rec[k], kind)]
    if not bad and rec["op"] == "add" and not all(
            isinstance(it, dict) and isinstance(it.get("text"), str)
            and isinstance(it.get("labels"), dict) for it in rec["items"]):
        bad = ["items"]
    if not bad and rec.get("entry") and not isinstance(rec["entry"].get("text"), str):
        bad = ["entry"]
    if bad:
        raise StateUnreadable(path, f"not a complete change record: {', '.join(bad)} missing "
                                    "or damaged")
    return rec


def clear_journal(meta_path: str) -> None:
    path = journal_path(meta_path)
    try:
        os.unlink(path)
    except FileNotFoundError:
        return
    except OSError as e:                    # settling it again changes nothing
        logger.warning("could not remove %s: %s", path, e)
        return
    _fsync_dir(os.path.dirname(path) or ".")


def push_history(meta: dict, mid: str, entry: "dict | None", depth: int) -> None:
    """Append one archived version, newest last, at most `depth` kept."""
    if not entry or depth <= 0:
        return
    hist = list(meta["history"].get(mid) or [])
    if not hist or hist[-1] != entry:       # settling may run after the save did
        hist.append(entry)
    meta["history"][mid] = hist[-depth:]


def forget_memory(meta: dict, mid: str) -> None:
    """Drop every label of a deleted memory. Its history is intentionally KEPT
    (restore-after-delete)."""
    meta["pinned"] = [i for i in meta["pinned"] if i != mid]
    for key in ("access", "tags", "types", "provenance", "confidence", "layers", "validity", "inactive_spans"):
        meta[key].pop(mid, None)
    forget_supersede(meta, mid)


_RELATION_LABELS = ("supersedes", "relations")      # labels that are not a map of their own


def apply_labels(meta: dict, mid: str, labels: dict) -> list:
    """Write the sidecar entries of a freshly added memory: {map: value} plus
    "supersedes": {"ids": [...], "reason": ""} and "relations" (relink). Only keys with a
    value are set. Returns the ids it superseded."""
    for key, value in labels.items():
        if key not in _RELATION_LABELS and value:
            meta[key][mid] = value
    relink(meta, mid, labels.get("relations") or {})
    sup = labels.get("supersedes") or {}
    return record_supersede(meta, mid, sup.get("ids") or [], sup.get("reason") or "")


def content_hash(text: str) -> str:
    """The hash mem0 stores with a memory (payload["hash"])."""
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def settle_journal(meta: dict, rec: dict, depth: int, text_of, find_added) -> str:
    """Finish the interrupted change `rec` in `meta` according to what the vector store
    says. text_of(id) -> current text or None; find_added(user, text, since, taken) ->
    id of a memory stored since then, or None. Returns what was done, for the log; the ids
    of added memories are put in rec["added"]."""
    if rec["op"] == "add":
        taken = rec["added"] = []
        for it in rec["items"]:
            mid = find_added(rec["user"], it["text"], rec["since"], taken)
            if mid:
                taken.append(mid)
                # a label it has by now is newer (an older version ran in between)
                apply_labels(meta, mid, {k: v for k, v in it["labels"].items()
                                         if k in _RELATION_LABELS or mid not in meta[k]})
        return f"labelled {len(taken)} of {len(rec['items'])} added memory(ies)"
    mid, entry = rec["id"], rec.get("entry")
    text = text_of(mid)
    if rec["op"] == "delete":
        if text is not None:
            return f"{mid} was not deleted"
        push_history(meta, mid, entry, depth)
        forget_memory(meta, mid)
        return f"completed the deletion of {mid}"
    if entry and text == entry["text"]:
        return f"{mid} was not changed"
    push_history(meta, mid, entry, depth)
    return f"completed the update of {mid}"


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
        t = unicodedata.normalize("NFC", p).strip().lstrip("#").strip().lower()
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
        if isinstance(entry, dict) and mid in (entry.get("undone") or {}):
            del entry["undone"][mid]            # (see mem0_lifecycle.bring_back)
            if not entry["undone"]:
                del entry["undone"]
                if not entry.get("replaces"):
                    del supmap[owner]
                    continue
        drop_times(entry, mid)
        replaces = entry.get("replaces") if isinstance(entry, dict) else entry
        if not replaces or mid not in replaces:
            continue
        left = [x for x in replaces if x != mid]
        if left or (isinstance(entry, dict) and entry.get("undone")):
            if isinstance(entry, dict):
                entry["replaces"] = left
            else:
                supmap[owner] = left
        else:
            supmap.pop(owner, None)


def drop_times(entry, mid: str) -> None:
    """Forget when `mid` was replaced and retired (record_supersede, change_status)."""
    for key in ("at", "retired") if isinstance(entry, dict) else ():
        if mid in (entry.get(key) or {}):
            del entry[key][mid]
            if not entry[key]:
                del entry[key]


def relations_of(meta: dict, mid: str) -> dict:
    """The part of the supersedes map that is about `mid`, for relink(): "own" (what it
    replaced) and "by" (its share in the entries of what replaced it)."""
    own, by = {}, {}
    for new_id, entry in (meta.get("supersedes") or {}).items():
        if not isinstance(entry, dict):                       # hand-edited sidecar
            entry = {"replaces": list(entry)}
        if new_id == mid:
            own = copy.deepcopy(entry)
            continue
        part = {k: copy.deepcopy(entry[k][mid]) for k in ("undone", "at", "retired")
                if mid in (entry.get(k) or {})}
        if mid in (entry.get("replaces") or ()):
            part["replaces"] = True
        if part:
            by[new_id] = {**part, "ts": entry.get("ts") or "", "reason": entry.get("reason") or ""}
    return {k: v for k, v in (("own", own), ("by", by)) if v}


def relink(meta: dict, mid: str, rel: dict) -> None:
    """Give a restored memory back the relations it had (relations_of). What it replaced is
    left alone when it holds again or something else has replaced it since."""
    supmap = meta["supersedes"]
    own = rel.get("own") or {}
    if own and mid not in supmap:
        taken = {x for e in supmap.values() for x in
                 ((e.get("replaces") or ()) if isinstance(e, dict) else e)}
        olds = [x for x in own.get("replaces") or () if x not in taken
                and status_of(meta["status"], x) != "active"]
        entry = {**own, "replaces": olds}
        for key in ("at", "retired"):
            entry[key] = {k: v for k, v in (own.get(key) or {}).items() if k in olds}
        entry = {k: v for k, v in entry.items() if v or k in ("replaces", "reason")}
        if olds or entry.get("undone"):
            supmap[mid] = entry
    for new_id, part in (rel.get("by") or {}).items():
        entry = supmap.get(new_id) or {"replaces": [], "reason": part.get("reason") or "",
                                       "ts": part.get("ts") or _now_iso()}
        if not isinstance(entry, dict):
            entry = {"replaces": list(entry), "reason": ""}
        supmap[new_id] = entry
        if part.get("replaces") and mid not in entry["replaces"]:
            entry["replaces"] = sorted([*entry["replaces"], mid])
        for key in ("undone", "at", "retired"):
            if part.get(key):
                entry.setdefault(key, {}).setdefault(mid, part[key])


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
    changed, retired = [], {}
    for oid in old_ids:
        if not oid or oid == new_id:
            continue
        if statusmap.get(oid) == "superseded":
            continue
        if statusmap.get(oid) == "retired" and stamps.get(oid):
            retired[oid] = stamps[oid]          # it had stopped holding before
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
        if retired:
            entry["retired"] = {**retired, **(entry.get("retired") or {})}
        if reason:
            entry["reason"] = reason
    return changed


def change_status(meta: dict, mid: str, status: str) -> None:
    """Mark `mid` 'superseded' or 'retired' without naming a replacement. The time it stopped
    holding is not overwritten: when it was replaced stays with the relation ("at"), and a
    retired memory that is called superseded keeps the time it was retired."""
    was, stamp = status_of(meta["status"], mid), meta["status_ts"].get(mid)
    if was == status:
        return
    linked = False
    if was == "superseded" and stamp:
        for entry in meta["supersedes"].values():
            if isinstance(entry, dict) and mid in (entry.get("replaces") or ()):
                linked = True
                entry.setdefault("at", {}).setdefault(mid, stamp)
    meta["status"][mid] = status
    if was == "active" or linked or not stamp:
        meta["status_ts"][mid] = _now_iso()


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

def render_core_file(items: list, later: list = ()) -> str:
    """Render the always-on CORE_MEMORY.md mirror from resolved core items
    ([{id, memory, until?}]). Pure (no I/O) so it is easy to test. The file does not
    change when time passes, so an entry that ends says when, and a pinned memory that does
    not hold yet (`later`: [{id, since}]) is named without its text."""
    body = ("\n".join(f"- {it['memory']}  (id: {it['id']}{core_until(it)})" for it in items)
            if items else "(core memory is empty -- pin_memory adds entries)")
    if later:
        body += "\n\nPinned, not true yet (read with get_memories):\n" + "\n".join(
            f"- holds from {it['since']}  (id: {it['id']})" for it in later)
    ends = ("<!-- An entry with \"holds until\" is no longer true from that date/time on. -->\n"
            if any(it.get("until") for it in items) else "")
    return (
        "# Core memory (always-on) — only-my-mem0ry\n"
        "<!-- Auto-generated; do not edit. Manage with pin_memory / unpin_memory. -->\n"
        f"{ends}\n{body}\n"
    )


def core_until(item: dict) -> str:
    return f"; holds until {item['until']}" if item.get("until") else ""


def core_used(items: list) -> int:
    """Total characters consumed by the given core items (for budget checks)."""
    return sum(len(it["memory"]) for it in items)


# ---- backend liveness (used by proxy + migration guards) ---------------------

def is_backend_up(host: str, port: int, timeout: float = 0.3) -> bool:
    """True if something is listening on host:port (the shared HTTP backend)."""
    try:
        socket.create_connection((host, port), timeout).close()      # IPv4 or IPv6
        return True
    except OSError:
        return False


# ---- offline migration helpers (Chroma client passed in by the caller) -------

def migration_marker(chroma_path: str) -> str:
    return f"{chroma_path}.migrating"


def begin_migration(chroma_path: str, backup: str) -> None:
    """The collection is dropped and re-added in batches. Until end_migration(), the
    marker says the store may hold only a part of the memories."""
    atomic_write(migration_marker(chroma_path), backup + "\n")


def end_migration(chroma_path: str) -> None:
    os.unlink(migration_marker(chroma_path))


def interrupted_migration(chroma_path: str) -> str:
    """What to do when a migration was cut off half-way, or ''. Neither the backend nor
    another migration may take the partial store for the whole one."""
    marker = migration_marker(chroma_path)
    try:
        with open(marker, encoding="utf-8") as f:
            backup = f.read().strip()
    except FileNotFoundError:
        return ""
    except (OSError, ValueError) as e:
        return f"cannot read {marker}: {e}"
    q = shlex.quote
    return (f"a migration of {chroma_path} was interrupted, so the store may be incomplete. "
            f"The full copy is {backup}. Put it back, then start again:\n"
            f"  mv {q(chroma_path)} {q(chroma_path + '.partial')} && "
            f"cp -Rp {q(backup)} {q(chroma_path)} && rm {q(marker)}")


def backup_store(path: str) -> str:
    """Copy the Chroma store dir to <path>.bak.<timestamp> and return the backup
    path. Call before any in-place migration."""
    backup = f"{path}.bak.{int(time.time())}"
    shutil.copytree(path, backup)
    return backup


def prune_old_backups(path: str, keep: int, protect=()) -> list:
    """Delete old timestamp backups, never hand-named folders or `protect` (normally the
    backup just made). `keep` counts timestamp backups including the protected newest one.
    No-op when keep is falsy or <= 0."""
    if not keep or keep <= 0:
        return []
    backups = sorted(b for b in glob.glob(f"{path}.bak.*")
                     if re.fullmatch(re.escape(path) + r"\.bak\.\d{10}", b))
    protected = set(protect)
    kept = set(backups[-keep:]) | protected
    removed = []
    for b in backups:
        if b in kept:
            continue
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
