"""Memory layers and valid time (when a fact is TRUE, as opposed to when it was
STORED). Pure stdlib; all state lives in the sidecar maps passed in.

Layers (CoALA-style) are derived from what the store already knows, so an
existing store gets them with no migration:
  core        pinned (pin_memory) -- the always-on set; pinning is the only way in
  procedural  type=instruction, or set explicitly (how to do things, standing rules)
  episodic    type=event, or set explicitly (one-off runs, incidents, logs)
  working     only when set explicitly: short-lived task state; expires after
              MEM0_WORKING_TTL_DAYS unless it has its own valid_to
  semantic    everything else (facts, decisions, preferences, ...)
An explicit layer (sidecar `layers`) overrides the type-derived one; core always
wins because it mirrors the pin list.

Valid time is the half-open interval [valid_from, valid_to):
  - valid_from defaults to created_at ("known since we stored it");
  - valid_to defaults to, in order: the explicit value; for a superseded memory,
    the start of the earliest memory that replaced it; for a retired one, the
    recorded status change time (old data without one: start of today, i.e.
    invalid now, valid in the past); for a working memory, created_at + TTL;
    otherwise open-ended.
  - date-only values mean local midnight (valid_to='2026-10-01' => not valid on
    Oct 1). An as_of DATE asks "valid at any moment of that day"; an as_of
    DATETIME asks about that instant.
"""
import os
import datetime

MEMORY_LAYERS = ("core", "semantic", "episodic", "procedural", "working")
SETTABLE_LAYERS = ("semantic", "episodic", "procedural", "working")
TYPE_LAYER = {"event": "episodic", "instruction": "procedural"}

try:
    WORKING_TTL_DAYS = float(os.environ.get("MEM0_WORKING_TTL_DAYS", "7"))
except ValueError:
    WORKING_TTL_DAYS = 7.0


def normalize_layer(value) -> "str | None":
    """'' for empty, a SETTABLE layer when recognized, None otherwise ('core' is
    not settable: pin_memory is the single source of truth for it)."""
    if not value:
        return ""
    s = str(value).strip().lstrip("#").strip().lower()
    if not s:
        return ""
    return s if s in SETTABLE_LAYERS else None


def effective_layer(mid: str, meta: dict) -> str:
    if mid in set(meta.get("pinned") or []):
        return "core"
    explicit = (meta.get("layers") or {}).get(mid)
    if explicit in SETTABLE_LAYERS:
        return explicit
    return TYPE_LAYER.get((meta.get("types") or {}).get(mid) or "", "semantic")


# ---- time parsing -----------------------------------------------------------------

def _local_tz():
    return datetime.datetime.now().astimezone().tzinfo


def parse_when(value) -> "tuple | None":
    """Parse 'YYYY-MM-DD' or an ISO-8601 datetime into (aware datetime, date_only).
    Naive datetimes and dates are local time. Returns None for empty/invalid."""
    if not value:
        return None
    s = str(value).strip()
    if not s:
        return None
    if len(s) == 10:
        try:
            d = datetime.date.fromisoformat(s)
        except ValueError:
            return None
        return datetime.datetime(d.year, d.month, d.day, tzinfo=_local_tz()), True
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_local_tz())
    return dt, False


def normalize_when(value) -> "str | None":
    """Canonical string for storage: '' (empty), 'YYYY-MM-DD', or an ISO datetime
    with offset. None when non-empty but unparseable."""
    if not value or not str(value).strip():
        return ""
    p = parse_when(value)
    if p is None:
        return None
    dt, date_only = p
    return dt.date().isoformat() if date_only else dt.isoformat(timespec="seconds")


def check_validity(valid_from: str, valid_to: str) -> "str | None":
    """Error message when the interval is empty/inverted, else None."""
    a, b = parse_when(valid_from), parse_when(valid_to)
    if a and b and b[0] <= a[0]:
        return f"valid_to ({valid_to}) must be after valid_from ({valid_from})"
    return None


def query_window(as_of) -> "tuple | None":
    """as_of -> (start, end_exclusive). A date covers that whole local day; a
    datetime is an instant. None for empty, raises ValueError when invalid."""
    if not as_of:
        return None
    p = parse_when(as_of)
    if p is None:
        raise ValueError(f"invalid as_of '{as_of}' (use YYYY-MM-DD or ISO datetime)")
    dt, date_only = p
    if date_only:
        return dt, dt + datetime.timedelta(days=1)
    return dt, dt + datetime.timedelta(microseconds=1)


def _ts(value):
    p = parse_when(value)
    return p[0] if p else None


def _today_start():
    now = datetime.datetime.now().astimezone()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def superseders_of(meta: dict, mid: str) -> list:
    out = []
    for new_id, entry in (meta.get("supersedes") or {}).items():
        replaces = entry.get("replaces") if isinstance(entry, dict) else entry
        if replaces and mid in replaces:
            out.append(new_id)
    return out


def interval(mid: str, meta: dict, created: dict) -> tuple:
    """Effective valid-time interval (start, end, why) of a memory; start/end
    are aware datetimes or None (open). `created` maps id -> created_at ISO."""
    v = (meta.get("validity") or {}).get(mid) or {}
    why = []
    start = _ts(v.get("from"))
    if start is not None:
        why.append("valid_from")
    else:
        start = _ts(created.get(mid))
    end = _ts(v.get("to"))
    if end is not None:
        why.append("valid_to")
        return start, end, why
    status = (meta.get("status") or {}).get(mid) or "active"
    if status == "superseded":
        starts = []
        for new_id in superseders_of(meta, mid):
            nv = (meta.get("validity") or {}).get(new_id) or {}
            s = _ts(nv.get("from")) or _ts(created.get(new_id))
            if s is not None:
                starts.append(s)
        if starts:
            why.append("superseded")
            return start, min(starts), why
        why.append("superseded(untimed)")
        return start, _ts((meta.get("status_ts") or {}).get(mid)) or _today_start(), why
    if status == "retired":
        why.append("retired")
        return start, _ts((meta.get("status_ts") or {}).get(mid)) or _today_start(), why
    if effective_layer(mid, meta) == "working" and start is not None and WORKING_TTL_DAYS > 0:
        why.append("working-ttl")
        return start, start + datetime.timedelta(days=WORKING_TTL_DAYS), why
    return start, None, why


def overlaps(start, end, window) -> bool:
    qs, qe = window
    return (start is None or start < qe) and (end is None or end > qs)


def valid_now(mid: str, meta: dict, created: dict, now=None) -> bool:
    now = now or datetime.datetime.now().astimezone()
    start, end, _ = interval(mid, meta, created)
    return overlaps(start, end, (now, now + datetime.timedelta(microseconds=1)))


def iso(dt) -> "str | None":
    return dt.isoformat(timespec="seconds") if dt is not None else None
