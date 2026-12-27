"""Auxiliary local store (SQLite, stdlib): feedback, consolidation proposals and
their change log, and explicit entity relations.

Why a separate file instead of the JSON sidecar: these are append-mostly event
records (who said a memory was irrelevant for which question, which proposal was
approved and what it changed) that need transactions and cheap lookups, and they
must never be able to corrupt the sidecar that holds pins/tags/types. The
sidecar stays the home of per-memory metadata; this DB never stores memory text
except where an approved correction proposal carries the text to add.

Safety:
  - one writer: only the backend opens it (offline tools take the store's
    single-writer lock first); every call also holds an internal lock;
  - WAL journal + synchronous=FULL: a committed change survives a crash;
  - PRAGMA quick_check on open: a damaged file is reported and the server runs
    WITHOUT the aux features (degraded) instead of touching or replacing it;
  - schema migrations copy the file to <path>.bak.<unix ts> first.
"""
import os
import json
import time
import shutil
import sqlite3
import threading
import contextlib

from mem0_store import make_private_dir

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL, memory_id TEXT NOT NULL, signal TEXT NOT NULL,
  query TEXT NOT NULL DEFAULT '', query_keys TEXT NOT NULL DEFAULT '[]',
  project TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  text_hash TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
  withdrawn_at TEXT, withdrawn_reason TEXT);
CREATE INDEX IF NOT EXISTS fb_mem ON feedback(user_id, memory_id);

CREATE TABLE IF NOT EXISTS proposals(
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
  member_ids TEXT NOT NULL, fingerprint TEXT NOT NULL, evidence TEXT NOT NULL,
  action TEXT NOT NULL, summary TEXT NOT NULL, created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL, decided_at TEXT, decision_note TEXT, applied_at TEXT,
  reverted_at TEXT);
CREATE INDEX IF NOT EXISTS pr_user ON proposals(user_id, status);

CREATE TABLE IF NOT EXISTS oplog(
  id INTEGER PRIMARY KEY AUTOINCREMENT, proposal_id TEXT NOT NULL, op TEXT NOT NULL,
  before TEXT NOT NULL, after TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS op_prop ON oplog(proposal_id);

CREATE TABLE IF NOT EXISTS entities(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, name TEXT NOT NULL,
  norm TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(user_id, norm));

CREATE TABLE IF NOT EXISTS relations(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL,
  src INTEGER NOT NULL REFERENCES entities(id), predicate TEXT NOT NULL,
  dst INTEGER NOT NULL REFERENCES entities(id), valid_from TEXT NOT NULL DEFAULT '',
  valid_to TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, removed_at TEXT);
CREATE INDEX IF NOT EXISTS rel_src ON relations(user_id, src);
CREATE INDEX IF NOT EXISTS rel_dst ON relations(user_id, dst);

CREATE TABLE IF NOT EXISTS relation_evidence(
  relation_id INTEGER NOT NULL REFERENCES relations(id), memory_id TEXT NOT NULL,
  text_hash TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(relation_id, memory_id));
CREATE INDEX IF NOT EXISTS ev_mem ON relation_evidence(memory_id);

CREATE TABLE IF NOT EXISTS id_remap(
  old_id TEXT PRIMARY KEY, new_id TEXT NOT NULL, created_at TEXT NOT NULL);
"""

FEEDBACK_SIGNALS = ("useful", "irrelevant", "wrong", "outdated", "correction")
PROPOSAL_STATUSES = ("pending", "approved", "applied", "rejected", "reverted", "stale")
DUPLICATE_VALIDITY_MISMATCH = "duplicate memories have different validity windows"
APART_IN_TIME = ("these memories do not hold together (one starts later, or the one that would "
                 "stay ends first, has expired or is no longer active)")
WITHDRAWN = "the analysis no longer proposes this"
FEEDBACK_WITHDRAWN = "the feedback behind this proposal was withdrawn"
MEMBER_CHANGED = "its memory was edited, deleted or left normal recall after the feedback"
# Notes on a stale proposal that nobody decided and whose reason can pass (validity is not
# part of the id): it is asked again when the analysis finds it again.
REOPENABLE = (DUPLICATE_VALIDITY_MISMATCH, APART_IN_TIME, WITHDRAWN, FEEDBACK_WITHDRAWN,
              MEMBER_CHANGED)


class AuxUnavailable(RuntimeError):
    """The aux DB could not be opened safely; callers degrade gracefully."""


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class AuxStore:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        make_private_dir(os.path.dirname(path) or ".")
        # created here with mode 0600; SQLite gives -wal and -shm the mode of the DB file
        with contextlib.suppress(FileExistsError):
            os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600))
        existed = os.path.getsize(path) > 0
        try:
            self.db = sqlite3.connect(path, timeout=10, isolation_level=None,
                                      check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            ok = self.db.execute("PRAGMA quick_check").fetchone()[0]
            if ok != "ok":
                raise AuxUnavailable(f"integrity check failed for {path}: {ok}")
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=10000")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise AuxUnavailable(
                    f"{path} has schema v{version}, newer than this server (v{SCHEMA_VERSION})")
            if version < SCHEMA_VERSION:
                if existed and version > 0:
                    shutil.copy2(path, f"{path}.bak.{int(time.time())}")
                self.db.executescript(_SCHEMA)
                self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        except sqlite3.DatabaseError as e:
            raise AuxUnavailable(f"cannot open {path}: {e}") from e

    def close(self) -> None:
        with self._lock:
            self.db.close()

    @contextlib.contextmanager
    def tx(self):
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            else:
                self.db.execute("COMMIT")

    def _q(self, sql: str, args=()) -> list:
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    # ---- feedback -------------------------------------------------------------------
    def add_feedback(self, user_id, memory_id, signal, query, query_keys, project, note,
                     text_hash) -> dict:
        """Record one explicit feedback. Idempotent: an identical ACTIVE record
        (same user, memory, signal, question keys, project, memory version) is
        returned instead of duplicated. A useful/irrelevant record withdraws the
        opposite one for the same question (the newer judgement wins)."""
        keys = json.dumps(sorted(query_keys), ensure_ascii=False)
        with self.tx() as db:
            same = db.execute(
                "SELECT id FROM feedback WHERE user_id=? AND memory_id=? AND signal=? AND "
                "query_keys=? AND project=? AND text_hash=? AND withdrawn_at IS NULL",
                (user_id, memory_id, signal, keys, project, text_hash)).fetchone()
            if same:
                return {"id": same["id"], "created": False, "replaced": []}
            replaced = []
            opposite = {"useful": "irrelevant", "irrelevant": "useful"}.get(signal)
            if opposite:
                rows = db.execute(
                    "SELECT id FROM feedback WHERE user_id=? AND memory_id=? AND signal=? AND "
                    "query_keys=? AND project=? AND withdrawn_at IS NULL",
                    (user_id, memory_id, opposite, keys, project)).fetchall()
                for r in rows:
                    db.execute("UPDATE feedback SET withdrawn_at=?, withdrawn_reason=? WHERE id=?",
                               (_now(), f"superseded by newer '{signal}' feedback", r["id"]))
                    replaced.append(r["id"])
            cur = db.execute(
                "INSERT INTO feedback(user_id, memory_id, signal, query, query_keys, project, "
                "note, text_hash, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (user_id, memory_id, signal, query, keys, project, note, text_hash, _now()))
            return {"id": cur.lastrowid, "created": True, "replaced": replaced}

    def withdraw_feedback(self, user_id, feedback_id, reason="withdrawn by client") -> str:
        """'withdrawn' | 'already' | 'not_found' (also for another user's record)."""
        return self.withdraw(user_id, feedback_id, reason)[0]

    def withdraw(self, user_id, feedback_id, reason="withdrawn by client") -> tuple:
        """Withdraw one feedback and, in the same transaction, close the PENDING proposals
        that exist only because of it. Returns (result, [closed proposal ids]). A retire
        proposal is shared by every wrong/outdated feedback on the same text: it stays
        while another one is active. Decided proposals are never touched."""
        with self.tx() as db:
            row = db.execute("SELECT * FROM feedback WHERE id=? AND user_id=?",
                             (feedback_id, user_id)).fetchone()
            if not row:
                return "not_found", []
            result = "already" if row["withdrawn_at"] else "withdrawn"
            if result == "withdrawn":
                db.execute("UPDATE feedback SET withdrawn_at=?, withdrawn_reason=? WHERE id=?",
                           (_now(), reason, feedback_id))
            closed = []
            if row["signal"] not in ("wrong", "outdated", "correction"):
                return result, closed
            other = None
            if row["signal"] != "correction":
                other = db.execute(
                    "SELECT id, signal, note FROM feedback WHERE user_id=? AND memory_id=? AND "
                    "text_hash=? AND signal IN ('wrong','outdated') AND withdrawn_at IS NULL "
                    "ORDER BY id DESC", (user_id, row["memory_id"], row["text_hash"])).fetchone()
            kind = "correction" if row["signal"] == "correction" else "retire_flagged"
            for p in db.execute("SELECT id, evidence FROM proposals WHERE user_id=? AND kind=? AND "
                                "status='pending'", (user_id, kind)).fetchall():
                evidence = json.loads(p["evidence"])
                if evidence.get("feedback_id") != feedback_id:
                    continue
                if other:
                    evidence.update(reason=f"explicit '{other['signal']}' feedback",
                                    feedback_id=other["id"], note=other["note"][:200])
                    db.execute("UPDATE proposals SET evidence=?, updated_at=? WHERE id=?",
                               (json.dumps(evidence, ensure_ascii=False), _now(), p["id"]))
                    continue
                db.execute("UPDATE proposals SET status='stale', decision_note=?, updated_at=? "
                           "WHERE id=?", (FEEDBACK_WITHDRAWN, _now(), p["id"]))
                closed.append(p["id"])
            return result, closed

    def active_feedback(self, user_id, memory_ids) -> list:
        ids = list(memory_ids)
        if not ids:
            return []
        out = []
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            out += self._q(
                f"SELECT * FROM feedback WHERE user_id=? AND withdrawn_at IS NULL AND memory_id IN "
                f"({','.join('?' * len(chunk))})", [user_id, *chunk])
        return out

    def count_active_feedback(self, user_id, memory_id) -> int:
        return self._q("SELECT COUNT(*) AS n FROM feedback WHERE user_id=? AND memory_id=? AND "
                       "withdrawn_at IS NULL", (user_id, memory_id))[0]["n"]

    def list_feedback(self, user_id, memory_id="", include_withdrawn=False, limit=50) -> list:
        sql = "SELECT * FROM feedback WHERE user_id=?"
        args = [user_id]
        if memory_id:
            sql += " AND memory_id=?"
            args.append(memory_id)
        if not include_withdrawn:
            sql += " AND withdrawn_at IS NULL"
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        return self._q(sql, args)

    # ---- proposals ------------------------------------------------------------------
    def last_analysis(self, user_id):
        # Additive, created only on opt-in, including on existing v1 databases.
        with self.tx() as db:
            db.execute("CREATE TABLE IF NOT EXISTS consolidation_schedule("
                       "user_id TEXT PRIMARY KEY, finished REAL NOT NULL)")
            row = db.execute("SELECT finished FROM consolidation_schedule WHERE user_id=?",
                             (user_id,)).fetchone()
            return row[0] if row else None

    def finish_analysis(self, user_id, finished):
        with self.tx() as db:
            db.execute("INSERT OR REPLACE INTO consolidation_schedule VALUES (?, ?)",
                       (user_id, finished))

    def upsert_proposal(self, pid, user_id, kind, member_ids, fingerprint, evidence, action,
                        summary, reopen=False) -> dict:
        """Insert a proposal, or refresh the evidence of an identical PENDING one.
        A decided proposal (approved/applied/rejected/reverted) with the same id
        is left alone, so a rejected suggestion is not re-proposed until its
        members change (which changes the id). A stale one is asked again when its
        reason can pass (REOPENABLE) or the caller says so (`reopen`)."""
        now = _now()
        with self.tx() as db:
            row = db.execute("SELECT status, decision_note FROM proposals WHERE id=?",
                             (pid,)).fetchone()
            if row:
                if row["status"] == "pending" or (
                        row["status"] == "stale"
                        and (reopen or row["decision_note"] in REOPENABLE)):
                    db.execute("UPDATE proposals SET status='pending', decision_note=NULL, "
                               "evidence=?, action=?, summary=?, updated_at=? WHERE id=?",
                               (json.dumps(evidence, ensure_ascii=False),
                                json.dumps(action, ensure_ascii=False), summary, now, pid))
                    return {"id": pid, "status": "pending", "new": False}
                return {"id": pid, "status": row["status"], "new": False}
            db.execute(
                "INSERT INTO proposals(id, user_id, kind, status, member_ids, fingerprint, "
                "evidence, action, summary, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (pid, user_id, kind, "pending", json.dumps(list(member_ids)), fingerprint,
                 json.dumps(evidence, ensure_ascii=False), json.dumps(action, ensure_ascii=False),
                 summary, now, now))
            return {"id": pid, "status": "pending", "new": True}

    @staticmethod
    def _decode(row: dict) -> dict:
        for k in ("member_ids", "evidence", "action"):
            row[k] = json.loads(row[k])
        return row

    def get_proposal(self, pid) -> "dict | None":
        rows = self._q("SELECT * FROM proposals WHERE id=?", (pid,))
        return self._decode(rows[0]) if rows else None

    def count_proposals(self, user_id, status="pending") -> int:
        return self._q("SELECT COUNT(*) AS n FROM proposals WHERE user_id=? AND status=?",
                       (user_id, status))[0]["n"]

    def list_proposals(self, user_id, statuses=("pending",), limit=50) -> list:
        """Oldest first; limit=-1 lists all of them."""
        sql = "SELECT * FROM proposals WHERE user_id=?"
        args = [user_id]
        if statuses:
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            args += list(statuses)
        sql += " ORDER BY created_at, id LIMIT ?"
        args.append(int(limit))
        return [self._decode(r) for r in self._q(sql, args)]

    def set_proposal(self, pid, **fields) -> None:
        if not fields:
            return
        fields["updated_at"] = _now()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.tx() as db:
            db.execute(f"UPDATE proposals SET {cols} WHERE id=?", [*fields.values(), pid])

    def add_oplog(self, pid, op, before, after) -> None:
        with self.tx() as db:
            db.execute("INSERT INTO oplog(proposal_id, op, before, after, created_at) "
                       "VALUES (?,?,?,?,?)", (pid, op, json.dumps(before, ensure_ascii=False),
                                             json.dumps(after, ensure_ascii=False), _now()))

    def oplog(self, pid) -> list:
        rows = self._q("SELECT * FROM oplog WHERE proposal_id=? ORDER BY id", (pid,))
        for r in rows:
            r["before"], r["after"] = json.loads(r["before"]), json.loads(r["after"])
        return rows

    # ---- relations ------------------------------------------------------------------
    def entity(self, user_id, name, norm, create=True) -> "int | None":
        with self._lock:
            row = self.db.execute("SELECT id FROM entities WHERE user_id=? AND norm=?",
                                  (user_id, norm)).fetchone()
            if row or not create:
                return row["id"] if row else None
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO entities(user_id, name, norm, created_at) "
                       "VALUES (?,?,?,?)", (user_id, name, norm, _now()))
            return db.execute("SELECT id FROM entities WHERE user_id=? AND norm=?",
                              (user_id, norm)).fetchone()["id"]

    def entities(self, user_id) -> list:
        return self._q("SELECT id, name, norm FROM entities WHERE user_id=?", (user_id,))

    def add_relation(self, user_id, src, predicate, dst, valid_from, valid_to, evidence) -> dict:
        """evidence: [(memory_id, text_hash)]. An identical live relation gains
        the new evidence instead of being duplicated."""
        now = _now()
        with self.tx() as db:
            row = db.execute(
                "SELECT id FROM relations WHERE user_id=? AND src=? AND predicate=? AND dst=? AND "
                "valid_from=? AND valid_to=? AND removed_at IS NULL",
                (user_id, src, predicate, dst, valid_from, valid_to)).fetchone()
            if row:
                rid, created = row["id"], False
            else:
                rid = db.execute(
                    "INSERT INTO relations(user_id, src, predicate, dst, valid_from, valid_to, "
                    "created_at) VALUES (?,?,?,?,?,?,?)",
                    (user_id, src, predicate, dst, valid_from, valid_to, now)).lastrowid
                created = True
            for mid, h in evidence:
                db.execute("INSERT OR REPLACE INTO relation_evidence(relation_id, memory_id, "
                           "text_hash, created_at) VALUES (?,?,?,?)", (rid, mid, h, now))
            return {"id": rid, "created": created}

    def remove_relation(self, user_id, rid) -> str:
        with self.tx() as db:
            row = db.execute("SELECT removed_at FROM relations WHERE id=? AND user_id=?",
                             (rid, user_id)).fetchone()
            if not row:
                return "not_found"
            if row["removed_at"]:
                return "already"
            db.execute("UPDATE relations SET removed_at=? WHERE id=?", (_now(), rid))
            return "removed"

    def relations(self, user_id) -> list:
        """All live relations of a user with names and evidence lists."""
        rels = self._q(
            "SELECT r.id, r.predicate, r.valid_from, r.valid_to, r.created_at, r.src, r.dst, "
            "s.name AS src_name, s.norm AS src_norm, d.name AS dst_name, d.norm AS dst_norm "
            "FROM relations r JOIN entities s ON s.id=r.src JOIN entities d ON d.id=r.dst "
            "WHERE r.user_id=? AND r.removed_at IS NULL ORDER BY r.id", (user_id,))
        if not rels:
            return []
        ev = self._q(
            f"SELECT relation_id, memory_id, text_hash FROM relation_evidence WHERE relation_id IN "
            f"({','.join('?' * len(rels))})", [r["id"] for r in rels])
        by = {}
        for e in ev:
            by.setdefault(e["relation_id"], []).append((e["memory_id"], e["text_hash"]))
        for r in rels:
            r["evidence"] = by.get(r["id"], [])
        return rels

    def remap_memory(self, old_id, new_id, text_hash) -> int:
        """A deleted memory was re-added under a new id (restore_memory): move the
        relation evidence that pointed at the SAME text to the new id, and remember
        the mapping. Evidence recorded for a different text stays orphaned."""
        with self.tx() as db:
            db.execute("INSERT OR REPLACE INTO id_remap(old_id, new_id, created_at) VALUES (?,?,?)",
                       (old_id, new_id, _now()))
            cur = db.execute("UPDATE OR IGNORE relation_evidence SET memory_id=? WHERE memory_id=? "
                             "AND text_hash=?", (new_id, old_id, text_hash))
            moved = cur.rowcount
            db.execute("UPDATE feedback SET memory_id=? WHERE memory_id=? AND text_hash=?",
                       (new_id, old_id, text_hash))
            return moved

    def current_id(self, mid) -> str:
        """The id a memory has now, after any number of deletions and restores."""
        seen = set()
        while mid not in seen:
            seen.add(mid)
            rows = self._q("SELECT new_id FROM id_remap WHERE old_id=?", (mid,))
            mid = rows[0]["new_id"] if rows else mid
        return mid

    def evidence_of(self, mid) -> list:
        """[[relation id, text hash]] of the live relations that cite a memory."""
        return [[r["relation_id"], r["text_hash"]] for r in self._q(
            "SELECT e.relation_id, e.text_hash FROM relation_evidence e JOIN relations r "
            "ON r.id=e.relation_id WHERE e.memory_id=? AND r.removed_at IS NULL "
            "ORDER BY e.relation_id", (mid,))]

    def change_evidence(self, mid, old, new) -> None:
        """Turn the relations `mid` is cited for from `old` into `new` (evidence_of);
        what is in neither stays. Doing it twice changes nothing more."""
        old, new = {tuple(x) for x in old}, {tuple(x) for x in new}
        with self.tx() as db:
            for rid, h in old - new:
                db.execute("DELETE FROM relation_evidence WHERE relation_id=? AND memory_id=? AND "
                           "text_hash=?", (rid, mid, h))
            for rid, h in new - old:
                db.execute("INSERT OR IGNORE INTO relation_evidence(relation_id, memory_id, "
                           "text_hash, created_at) VALUES (?,?,?,?)", (rid, mid, h, _now()))

    def stats(self) -> dict:
        out = {}
        for t in ("feedback", "proposals", "oplog", "entities", "relations", "relation_evidence"):
            out[t] = self._q(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"]
        return out


def open_aux(path: str):
    """(AuxStore, None) or (None, error message) -- never raises."""
    try:
        return AuxStore(path), None
    except (AuxUnavailable, OSError, sqlite3.Error) as e:
        return None, str(e)
