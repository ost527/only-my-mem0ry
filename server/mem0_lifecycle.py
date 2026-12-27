"""Memory layers and valid time (when a fact is TRUE, as opposed to when it was
STORED). No I/O; all state lives in the sidecar maps passed in.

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
  - valid_from defaults to created_at ("known since we stored it"). A fact that had
    ended before it was stored began at an unknown time (open start), so as_of finds it;
  - valid_to is the earliest of: the explicit value (for a working memory without one,
    its start + TTL); for a superseded memory, the start of the earliest memory that
    replaced it, directly or down the chain; for a retired one, the recorded status
    change time (old data without one: start of today, i.e. invalid now, valid in the
    past). Open-ended when there is none;
  - a decision that went back (A replaced by B, then B by A) leaves a gap: A did not
    hold while B did. It is kept with the relation that was undone.
  - date-only values mean local midnight (valid_to='2026-10-01' => not valid on
    Oct 1). An as_of DATE asks "valid at any moment of that day"; an as_of
    DATETIME asks about that instant.
"""
import os
import datetime

from mem0_store import drop_times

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

def _local(dt):
    """Aware version of a naive local datetime, with the UTC offset of THAT day (summer
    time makes it differ from today's)."""
    try:
        return dt.astimezone()
    except (OverflowError, OSError, ValueError):      # outside what the system can convert
        return dt.replace(tzinfo=datetime.datetime.now().astimezone().tzinfo)


def _day_start(day: datetime.date):
    """First representable local time of `day`. Some zones start daylight saving at
    midnight; older Python/macOS combinations map that nonexistent 00:00 to 23:00 on the
    previous day. Move forward through the gap without changing the requested date."""
    base = datetime.datetime.combine(day, datetime.time())
    for minutes in range(0, 6 * 60 + 1, 30):
        local = _local(base + datetime.timedelta(minutes=minutes))
        if local.date() == day:
            return local
    return _local(base)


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
        return _day_start(d), True
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (_local(dt) if dt.tzinfo is None else dt), False


def local_day(value) -> str:
    """The local calendar day of a stored date or timestamp, for display ('' for none)."""
    p = parse_when(value)
    if p is None:
        return str(value or "")[:10]
    dt, date_only = p
    try:
        return (dt if date_only else dt.astimezone()).date().isoformat()
    except (OverflowError, OSError, ValueError):
        return dt.date().isoformat()


def moment(dt) -> str:
    """The local day of an aware datetime, for display; with the time when that day is today
    and it is not the start of it (the day alone would read as over, or as not begun)."""
    dt = _local(dt)
    day = dt.date()
    if day == datetime.date.today() and dt != _day_start(day):
        return dt.strftime("%Y-%m-%d %H:%M")
    return day.isoformat()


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
    try:
        if date_only:                   # up to the next local midnight (a day can have 23 h)
            return dt, _day_start(dt.date() + datetime.timedelta(days=1))
        return dt, dt + datetime.timedelta(microseconds=1)
    except OverflowError:
        raise ValueError(f"as_of '{as_of}' is out of range") from None


def _ts(value):
    p = parse_when(value)
    return p[0] if p else None


def _today_start():
    return _day_start(datetime.date.today())


# ---- what replaced what -------------------------------------------------------------

def links_of(meta: dict) -> tuple:
    """The recorded replacements as (by, gaps), for reading many memories at once:
    by[old] = ids that replaced it; gaps[mid] = [(from, to)] while `mid` was replaced
    or independently inactive."""
    by, gaps = {}, {}

    def add_spans(entries):
        for mid, spans in entries.items():
            for a, b in spans:
                a, b = _ts(a), _ts(b)
                if a and b and a < b:
                    gaps.setdefault(mid, []).append((a, b))

    add_spans(meta.get("inactive_spans") or {})
    for new_id, entry in (meta.get("supersedes") or {}).items():
        dated = isinstance(entry, dict)
        for old in (entry.get("replaces") if dated else entry) or ():
            by.setdefault(old, []).append(new_id)
        if dated:
            add_spans(entry.get("undone") or {})
    for spans in gaps.values():
        spans.sort()
    return by, gaps


def _replaced_at(mid: str, meta: dict, created: dict, links: tuple, seen=frozenset()):
    """When a superseded memory stopped holding (this time, if it was taken up again): the
    earliest start of what replaced it, directly or further down the chain. None when no
    replacement is recorded."""
    by, gaps = links
    stamp = (meta.get("status_ts") or {}).get(mid)
    back = gaps[mid][-1][1] if gaps.get(mid) else None
    stored = _ts(created.get(mid))
    times = []
    for new_id in by.get(mid, ()):
        if new_id in seen:
            continue
        entry = meta["supersedes"][new_id]                    # when that was recorded
        marked = _ts(((entry.get("at") or {}) if isinstance(entry, dict) else {}).get(mid) or stamp)
        given = _ts(((meta.get("validity") or {}).get(new_id) or {}).get("from"))
        start = given or _ts(created.get(new_id))
        if start is None or (back is not None and start <= back) or (
                given is None and stored is not None and start <= stored) or (
                marked is not None and any(again <= marked for _, again in gaps.get(new_id, ()))):
            # it was there before this one was, or took over after a break of its own: only
            # the record tells since when
            start = marked or start
        times.append(start)
        if (meta.get("status") or {}).get(new_id) == "superseded":
            times.append(_replaced_at(new_id, meta, created, links, seen | {mid}))
    return min((t for t in times if t is not None), default=None)


def interval(mid: str, meta: dict, created: dict, links: "tuple | None" = None) -> tuple:
    """Effective valid-time interval (start, end, why) of a memory; start/end
    are aware datetimes or None (open). `created` maps id -> created_at ISO. Pass
    `links` (links_of) when reading many memories."""
    v = (meta.get("validity") or {}).get(mid) or {}
    status = (meta.get("status") or {}).get(mid) or "active"
    why, ends = [], []
    start = _ts(v.get("from"))
    given = start is not None
    if given:
        why.append("valid_from")
    else:
        start = _ts(created.get(mid))
    end = _ts(v.get("to"))
    if end is not None:
        ends.append((end, "valid_to"))
    elif effective_layer(mid, meta) == "working" and start is not None and WORKING_TTL_DAYS > 0:
        ends.append((start + datetime.timedelta(days=WORKING_TTL_DAYS), "working-ttl"))
    if status != "active":
        links = links or links_of(meta)
        replaced = _replaced_at(mid, meta, created, links)
        if replaced is not None:
            ends.append((replaced, "superseded"))
        for new_id in links[0].get(mid, ()):          # retired before it was replaced
            entry = meta["supersedes"][new_id]
            retired = _ts(((entry.get("retired") or {}) if isinstance(entry, dict) else {}).get(mid))
            if retired is not None:
                ends.append((retired, "retired"))
        if status == "retired" or replaced is None:
            ends.append((_ts((meta.get("status_ts") or {}).get(mid)) or _today_start(),
                         "retired" if status == "retired" else "superseded(untimed)"))
    if not ends:
        return start, None, why
    end, reason = min(ends, key=lambda e: e[0])
    why.append(reason)
    if not given and start is not None and end <= start:
        # It had ended when it was stored: when it began is not known. (A status change is
        # recorded in whole seconds, so one in the same second is no such case.)
        start = end if end >= start.replace(microsecond=0) else None
    return start, end, why


def not_current(mid: str, meta: dict, created: dict, now=None,
                links: "tuple | None" = None) -> str:
    """'' for a memory that holds now, else what it is instead: 'superseded', 'retired',
    'expired' or 'not_started'."""
    status = (meta.get("status") or {}).get(mid) or "active"
    if status != "active":
        return status
    now = now or datetime.datetime.now().astimezone()
    start, end, why = interval(mid, meta, created, links)
    if end is not None and end <= now:
        return "expired"
    return "not_started" if "valid_from" in why and start > now else ""


def state_mark(mid: str, meta: dict, created: dict, links: "tuple | None" = None) -> str:
    """The mark a memory carries wherever its text is shown although it does not hold now
    ('' when it does)."""
    state = not_current(mid, meta, created, links=links)
    if state == "superseded":
        by = (links or links_of(meta))[0].get(mid)
        return "⚠️SUPERSEDED" + (f" by {by[0]}" if by else "")
    if state == "retired":
        return "🛑RETIRED"
    if state:
        start, end, _ = interval(mid, meta, created, links)
        return (f"⌛EXPIRED {moment(end)}" if state == "expired" else
                f"⏳NOT VALID BEFORE {moment(start)}")
    return ""


def replacers_of(mid: str, meta: dict, links: "tuple | None" = None) -> list:
    """Ids that replaced `mid`, directly first, then further down the chain."""
    by = (links or links_of(meta))[0]
    out = list(by.get(mid, ()))
    for new_id in out:                        # grows while it is walked
        out += [x for x in by.get(new_id, ()) if x not in out and x != mid]
    return out


def cannot_replace(mid: str, olds, meta: dict, created: dict, dates: bool = True) -> str:
    """Why `mid` cannot take over from `olds`, '' when it can. A memory that does not hold
    itself would hide a fact and put nothing in its place. One that those very memories
    had replaced (directly or down the chain) can: the decision went back. `dates`: has
    the client a tool to change them (set_validity)?"""
    links = links_of(meta)
    state = not_current(mid, meta, created, links=links)
    if state == "superseded":
        chain = replacers_of(mid, meta, links)
        head = next((x for x in chain if x not in olds and not not_current(
            x, meta, created, links=links)), None)
        if head:
            return (f"'{mid}' was itself replaced by '{head}', which is current. To go back to "
                    f"'{mid}', pass '{head}' as the one it replaces")
        if not set(chain) & set(olds):
            return (f"'{mid}' is itself superseded" + (f" (by '{chain[0]}')" if chain else "")
                    + f". If it holds again, set_status('{mid}', 'active') first")
        meta = {**meta, "status": {k: v for k, v in meta["status"].items() if k != mid}}
        state = not_current(mid, meta, created, links=links)
    if state == "retired":
        return f"'{mid}' is retired. If it holds again, set_status('{mid}', 'active') first"
    start, end, _ = interval(mid, meta, created, links)
    if state == "expired":
        return (f"'{mid}' stopped being valid on {moment(end)}. If it holds again, "
                + ("correct that with set_validity first" if dates else "store it with add_memory"))
    if state:
        given = meta["validity"][mid]["from"]
        return (f"'{mid}' is not valid before {moment(start)}; until then the older fact holds. "
                + (f"Give that one an end instead: set_validity(old id, valid_to='{given}')" if dates
                   else "Call this again then"))
    return ""


def bring_back(mid: str, meta: dict, created: dict) -> list:
    """Make a memory that is superseded or retired active again and undo the relations
    that replaced it; the time it was replaced stays known as a gap (as_of). Returns the
    ids that had replaced it directly."""
    by = links_of(meta)[0].get(mid, [])
    was = (meta.get("status") or {}).get(mid)
    since, now = interval(mid, meta, created)[1], datetime.datetime.now().astimezone()
    if not by and was in ("retired", "superseded"):
        stopped = _ts((meta.get("status_ts") or {}).get(mid))
        if stopped and stopped < now:
            meta.setdefault("inactive_spans", {}).setdefault(mid, []).append([iso(stopped), iso(now)])
    for new_id in by:
        entry = meta["supersedes"][new_id]
        if not isinstance(entry, dict):                   # hand-edited sidecar
            entry = meta["supersedes"][new_id] = {"replaces": list(entry), "reason": ""}
        entry["replaces"] = [x for x in entry.get("replaces") or [] if x != mid]
        drop_times(entry, mid)
        if was in ("superseded", "retired") and since is not None and since < now:
            entry.setdefault("undone", {}).setdefault(mid, []).append([iso(since), iso(now)])
        if not entry["replaces"] and not entry.get("undone"):
            del meta["supersedes"][new_id]
    for key in ("status", "status_ts"):
        (meta.get(key) or {}).pop(mid, None)
    return by if was == "superseded" else []


def overlaps(start, end, window) -> bool:
    qs, qe = window
    return (start is None or start < qe) and (end is None or end > qs)


def in_gap(spans, window) -> bool:
    """Do the sorted inactive spans from links_of cover the entire window?"""
    cursor, end = window
    for a, b in spans or ():
        if a > cursor:
            break
        cursor = max(cursor, b)
        if cursor >= end:
            return True
    return False


def valid_now(mid: str, meta: dict, created: dict, now=None) -> bool:
    now = now or datetime.datetime.now().astimezone()
    start, end, _ = interval(mid, meta, created)
    return overlaps(start, end, (now, now + datetime.timedelta(microseconds=1)))


def iso(dt) -> "str | None":
    return dt.isoformat(timespec="seconds") if dt is not None else None


def local_iso(dt) -> "str | None":
    """iso() in local time, so that its first ten characters are the local day."""
    try:
        return iso(dt.astimezone() if dt is not None else None)
    except (OverflowError, OSError, ValueError):
        return iso(dt)
