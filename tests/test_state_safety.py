"""State safety on the real server and a throwaway store (see conftest.py): unreadable
files, failed saves, a process that dies halfway, and answers that match what happened.
The parts that need no dependencies are in test_state_files.py."""
import json
import os
import re
import sqlite3

import pytest

import mem0_store
from mem0_store import journal_path, load_meta, read_journal

needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file modes")


class Killed(BaseException):
    """Stands in for SIGKILL: no `except Exception` sees it."""


def _id(out):
    m = re.search(r"id: ([0-9a-fA-F-]{36})", out)
    assert m, out
    return m.group(1)


def _restart(srv):
    """Forget what the process knew about its files, as a new backend would."""
    srv._meta_state.update(meta=None, sig=None, pending={}, dirty=False, error=None,
                           good=False, saved=None)
    srv._meta_state["version"] += 1
    srv._store_changed()


@pytest.fixture
def state(srv):
    """The session's sidecar, put back (with a clean slate) afterwards."""
    srv._flush_access_now()
    srv.add_memory("state safety suite marker", user_id="safe_marker", tags="marker")
    with open(srv.META_PATH, "rb") as f:
        good = f.read()
    yield srv
    os.chmod(srv.META_PATH, 0o600) if os.path.exists(srv.META_PATH) else None
    with open(srv.META_PATH, "wb") as f:
        f.write(good)
    if os.path.exists(journal_path(srv.META_PATH)):
        os.unlink(journal_path(srv.META_PATH))
    _restart(srv)


def _damage(srv, how):
    if how == "chmod":
        if os.geteuid() == 0:
            pytest.skip("root ignores file modes")
        os.chmod(srv.META_PATH, 0)
        return None
    raw = {"cut": b'{"tags": {', "empty": b"", "list": b"[]", "types": b'{"tags": []}'}[how]
    with open(srv.META_PATH, "wb") as f:
        f.write(raw)
    return raw


def _disk(srv):
    return load_meta(srv.META_PATH)


# ---- a sidecar that cannot be read ---------------------------------------------------

@pytest.mark.parametrize("known", [True, False], ids=["read-before", "never-read"])
@pytest.mark.parametrize("how", ["chmod", "cut", "empty", "list", "types"])
def test_unreadable_sidecar_is_never_written_and_comes_back(state, how, known):
    srv, uid = state, f"safe_unread_{how}_{known}"
    old = _id(srv.add_memory("Pantry shelf A holds the rice", user_id=uid, tags="pantry"))
    new = _id(srv.add_memory("Pantry shelf B holds the rice", user_id=uid, tags="pantry"))
    srv.supersede_memory(new, old)
    srv.pin_memory(new)
    srv._flush_access_now()
    with open(srv.META_PATH, "rb") as f:
        good = f.read()
    with open(srv.CORE_FILE, encoding="utf-8") as f:
        core = f.read()
    raw = _damage(srv, how)
    if not known:
        _restart(srv)
    # reading works, and says so when nothing better than "no metadata" is known
    for out in (srv.search_memories("pantry rice shelf", user_id=uid),
                srv.recall_context("pantry rice shelf", user_id=uid).content[0].text):
        assert new in out
        assert (old in out, "cannot be read" in out.splitlines()[0]) == (
            (False, False) if known else (True, True)), out
    out = srv.list_memories(user_id=uid)                       # always lists both, marked
    assert old in out and new in out
    assert ("SUPERSEDED" in out, "cannot be read" in out) == (known, not known), out
    sc = srv.recall_context("pantry rice shelf", user_id=uid).structured_content
    assert ("warning" in sc) is not known
    # every change is refused, with the file, the reason and what to do
    before = srv.get_memories(f"{old} {new}", user_id=uid).structured_content["items"]
    for out in (srv.add_memory("Must not be stored", user_id=uid),
                srv.add_memory("Must not be stored", user_id=uid, tags="x"),
                srv.add_memories('[{"text": "Must not be stored"}]', user_id=uid),
                srv.update_memory(new, "Must not be written"), srv.delete_memory(new),
                srv.restore_memory(new), srv.tag_memory(new, "x"), srv.pin_memory(old),
                srv.unpin_memory(new), srv.set_status(new, "retired"),
                srv.set_memory_type(new, "fact"), srv.supersede_memory(old, new)):
        assert "✅" not in out and srv.META_PATH in out and "nothing was changed" in out, out
    srv._flush_access_now()                                    # as at shutdown
    after = srv.get_memories(f"{old} {new}", user_id=uid).structured_content["items"]
    assert [i["text"] for i in after] == [i["text"] for i in before]
    assert "Must not" not in srv.list_memories(user_id=uid)
    if raw is None:
        os.chmod(srv.META_PATH, 0o600)
    with open(srv.META_PATH, "rb") as f:
        assert f.read() == (good if raw is None else raw)
    with open(srv.CORE_FILE, encoding="utf-8") as f:
        assert f.read() == core
    # repaired: back without a restart, and the waiting usage stats are ADDED
    fixed = json.loads(good)
    fixed["access"][new] = {"count": 40, "last": "2020-01-01"}
    with open(srv.META_PATH, "w", encoding="utf-8") as f:
        json.dump(fixed, f)
    out = srv.search_memories("pantry rice shelf", user_id=uid)
    assert old not in out and "cannot be read" not in out
    assert srv.tag_memory(new, "kitchen").startswith("🏷") or "kitchen" in _disk(srv)["tags"][new]
    srv._flush_access_now()
    got = _disk(srv)
    assert got["access"][new]["count"] > 40 and got["pinned"] == fixed["pinned"]
    assert got["status"][old] == "superseded" and got["tags"][old] == ["pantry"]
    srv.unpin_memory(new)


def test_a_sidecar_that_vanishes_while_running_is_written_again(state):
    srv, uid = state, "safe_vanish"
    a = _id(srv.add_memory("The ladder is in the shed", user_id=uid, tags="tools"))
    os.unlink(srv.META_PATH)
    assert "#tools" in srv.search_memories("where is the ladder", user_id=uid)
    srv.set_memory_type(a, "fact")
    got = _disk(srv)
    assert got["types"][a] == "fact" and got["tags"][a] == ["tools"]
    assert ["marker"] in got["tags"].values()                  # the other memories' too


# ---- a save that fails ---------------------------------------------------------------

@needs_permissions
def test_a_failed_save_is_not_reported_as_done(state, monkeypatch):
    srv, uid = state, "safe_nosave"
    a = _id(srv.add_memory("The boiler is serviced in May", user_id=uid, tags="home"))
    b = _id(srv.add_memory("The boiler is serviced in June", user_id=uid))
    before = _disk(srv)
    folder = os.path.dirname(srv.META_PATH)
    os.chmod(folder, 0o500)
    try:
        for out in (srv.tag_memory(a, "x"), srv.set_status(a, "retired"), srv.pin_memory(a),
                    srv.set_memory_type(a, "fact"), srv.set_confidence(a, "low"),
                    srv.supersede_memory(b, a), srv.update_memory(a, "Changed"),
                    srv.delete_memory(a), srv.add_memory("New", user_id=uid, tags="x")):
            assert out.startswith("❌") and "✅" not in out, out
        for res in (srv.set_validity(a, valid_from="2026-01-01"), srv.set_memory_layer(a, "working")):
            text = res if isinstance(res, str) else res.content[0].text
            assert text.startswith("❌"), text
    finally:
        os.chmod(folder, 0o700)
    assert _disk(srv) == before
    assert srv._memory_text(a) == "The boiler is serviced in May"


@pytest.mark.parametrize("op", ["update", "delete", "add"])
def test_a_change_whose_labels_could_not_be_saved_is_completed_later(state, monkeypatch, op):
    srv, uid = state, f"safe_late_{op}"
    a = _id(srv.add_memory("The attic key is on the hook", user_id=uid, tags="home"))
    b = _id(srv.add_memory("The cellar key is in the drawer", user_id=uid))

    def full(*args):
        raise srv.StateWriteError(srv.META_PATH, "No space left on device")
    with monkeypatch.context() as mp:
        mp.setattr(srv, "save_meta", full)
        out = {"update": lambda: srv.update_memory(a, "The attic key is with Kim"),
               "delete": lambda: srv.delete_memory(a),
               "add": lambda: srv.add_memory("The shed key is under the mat", user_id=uid,
                                             tags="late")}[op]()
    # it did happen, so the answer says so and asks not to repeat it
    assert out.startswith("✅") and "Do not send this again" in out, out
    srv.tag_memory(b, "next")                                 # any later change completes it
    got = _disk(srv)
    if op == "add":
        assert got["tags"][_id(out)] == ["late"]
    else:
        assert [h["text"] for h in got["history"][a]] == ["The attic key is on the hook"]
        assert (a in got["tags"]) is (op == "update")
    assert read_journal(srv.META_PATH) is None and got["tags"][b] == ["next"]


# ---- dying at every step -------------------------------------------------------------

STEPS = ("before the journal", "after the journal", "after the store", "after the sidecar",
         "before the journal goes")


def _die(srv, mp, step, store_call):
    def after(fn):
        def run(*a, **k):
            fn(*a, **k)
            raise Killed
        return run

    def now(*a, **k):
        raise Killed
    if step == "before the journal":
        mp.setattr(srv, "write_journal", now)
    elif step == "after the journal":
        mp.setattr(srv, "write_journal", after(srv.write_journal))
    elif step == "after the store":
        mp.setattr(srv.m, store_call, after(getattr(srv.m, store_call)))
    elif step == "after the sidecar":
        mp.setattr(srv, "save_meta", after(srv.save_meta))
    else:
        mp.setattr(srv, "clear_journal", now)


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("op", ["update", "delete", "restore"])
def test_prior_text_survives_a_kill_at_any_step(state, monkeypatch, op, step):
    srv, uid = state, f"safe_kill_{op}_{STEPS.index(step)}"
    a = _id(srv.add_memory("The vet is Dr Han", user_id=uid, tags="pets"))
    want = ["The vet is Dr Han"]
    if op == "restore":
        srv.update_memory(a, "The vet is Dr Seo")
        want = ["The vet is Dr Han", "The vet is Dr Seo"]
    archived, current = len(want) - 1, srv._memory_text(a)
    with monkeypatch.context() as mp:
        _die(srv, mp, step, "delete" if op == "delete" else "update")
        with pytest.raises(Killed):
            {"update": lambda: srv.update_memory(a, "The vet is Dr Lim"),
             "delete": lambda: srv.delete_memory(a),
             "restore": lambda: srv.restore_memory(a)}[op]()
    _restart(srv)
    changed = srv._memory_text(a) != current
    assert changed is (STEPS.index(step) >= 2)
    out = srv.memory_history(a)                     # what the user sees
    hist = [h["text"] for h in _disk(srv)["history"].get(a, [])]
    assert hist == (want if changed else want[:archived]), out       # no loss, no false entry
    assert all(t in out for t in hist) and read_journal(srv.META_PATH) is None
    assert (a in _disk(srv)["tags"]) is not (changed and op == "delete")
    if changed:
        assert "♻️" in srv.restore_memory(a)


@pytest.mark.parametrize("step", STEPS)
def test_a_batch_cut_off_keeps_the_labels_of_what_it_stored(state, monkeypatch, step):
    srv, uid = state, f"safe_killbatch_{STEPS.index(step)}"
    items = [{"text": f"Drawer {i} holds the spare fuses", "tags": f"d{i}", "mem_type": "fact"}
             for i in range(3)]
    with monkeypatch.context() as mp:
        _die(srv, mp, step, "add")
        with pytest.raises(Killed):
            srv.add_memories(json.dumps(items), user_id=uid)
    _restart(srv)
    meta = srv._load_meta()
    rows = srv.m.vector_store.collection.get(where={"user_id": uid}, include=["metadatas"])
    assert len(rows["ids"]) == {0: 0, 1: 0, 2: 1}.get(STEPS.index(step), 3)
    for mid, md in zip(rows["ids"], rows["metadatas"]):
        assert meta["tags"][mid] == ["d" + md["data"].split()[1]] and meta["types"][mid] == "fact"


@pytest.mark.parametrize("step", STEPS)
def test_approval_and_revert_survive_a_kill_at_any_step(state, monkeypatch, step):
    srv, uid, n = state, f"safe_killappr_{STEPS.index(step)}", STEPS.index(step)
    text = f"Lantern {n} gateway sends metrics through the central collector"
    ids = [_id(srv.add_memory(text, user_id=uid, tags="lantern")) for _ in range(2)]
    p, = srv.propose_consolidation(user_id=uid, kinds="merge_duplicates").structured_content[
        "proposals"]
    keep, other = p["action"]["keep"], p["action"]["supersede"][0]
    merged = text + " every minute"

    def approve():
        return srv.review_consolidation(p["id"], "approve", user_id=uid, merged_text=merged)
    with monkeypatch.context() as mp:
        _die(srv, mp, step, "update")
        with pytest.raises(Killed):
            approve()
    _restart(srv)
    now = srv._memory_text(keep)
    hist = [h["text"] for h in srv._load_meta()["history"].get(keep, [])]
    assert hist == ([text] if now == merged else [])
    if now == text:                                          # nothing happened: approve again
        assert approve().structured_content["ok"]
    elif step in STEPS[3:]:                                  # it was done: says so
        assert "already applied" in approve().structured_content["message"]
    else:
        return                                               # text archived, proposal is stale
    with monkeypatch.context() as mp:
        _die(srv, mp, step, "update")
        with pytest.raises(Killed):
            srv.review_consolidation(p["id"], "revert", user_id=uid)
    _restart(srv)
    res = srv.review_consolidation(p["id"], "revert", user_id=uid).structured_content
    assert res["ok"], res
    meta = srv._load_meta()
    assert srv._memory_text(keep) == text and set(ids) == {keep, other}
    assert srv.status_of(meta["status"], other) == "active"
    assert [h["text"] for h in meta["history"][keep]] == [text, merged]


def test_a_correction_that_cannot_be_saved_leaves_no_second_version(state, monkeypatch):
    srv, uid = state, "safe_correction"
    a = _id(srv.add_memory("The studio opens at 9", user_id=uid, tags="studio"))
    pid = srv.memory_feedback(a, "correction", correction="The studio opens at 10",
                              user_id=uid).structured_content["proposal_id"]
    with monkeypatch.context() as mp:
        mp.setattr(srv, "save_meta", lambda *x: (_ for _ in ()).throw(
            srv.StateWriteError(srv.META_PATH, "No space left on device")))
        res = srv.review_consolidation(pid, "approve", user_id=uid).structured_content
        assert not res["ok"] and "not applied" in res["message"]
    assert "opens at 10" not in srv.list_memories(user_id=uid)
    assert srv.review_consolidation(pid, "approve", user_id=uid).structured_content["ok"]
    assert srv.list_memories(user_id=uid).count("opens at 10") == 1


# ---- a change that cannot be finished yet ----------------------------------------------

def _full_disk(srv, mp, times=10**9):
    save, left = srv.save_meta, [times]

    def run(path, meta):
        if left[0] > 0:
            left[0] -= 1
            raise srv.StateWriteError(path, "No space left on device")
        return save(path, meta)
    mp.setattr(srv, "save_meta", run)


@pytest.mark.parametrize("why", ["unreadable", "disk full"])
@pytest.mark.parametrize("reader", ["curate_memories", "memory_core", "load_context"])
def test_reading_never_drops_an_unfinished_change(state, monkeypatch, reader, why):
    if why == "unreadable" and os.geteuid() == 0:
        pytest.skip("root ignores file modes")
    srv, uid = state, f"safe_reader_{reader}_{why[:4]}"
    a = _id(srv.add_memory("The spare key is under the pot", user_id=uid, tags="keys"))
    srv._flush_access_now()
    meta = _disk(srv)                       # leftovers that make a reader tidy up and save
    meta["access"]["gone"], meta["pinned"] = {"count": 1, "last": "2026-01-01"}, ["gone"]
    srv.save_meta(srv.META_PATH, meta)
    _restart(srv)
    journal = journal_path(srv.META_PATH)
    with monkeypatch.context() as mp:
        if why == "disk full":
            _full_disk(srv, mp, 2)          # the update, and the reader's try to finish it
            out = srv.update_memory(a, "The spare key is at the office")
            assert "✅" in out and journal in out
        else:
            _die(srv, mp, "after the store", "update")
            with pytest.raises(Killed):
                srv.update_memory(a, "The spare key is at the office")
            _restart(srv)
            os.chmod(journal, 0)
        getattr(srv, reader)()
        assert "gone" not in (_disk(srv)["access"] if reader == "curate_memories"
                              else _disk(srv)["pinned"])         # the reader did save
        assert os.path.exists(journal)
    os.chmod(journal, 0o600)
    assert "under the pot" in srv.memory_history(a) and not os.path.exists(journal)
    assert [h["text"] for h in _disk(srv)["history"][a]] == ["The spare key is under the pot"]


@pytest.mark.parametrize("step", STEPS)
def test_a_correction_cut_off_is_known_as_applied_and_can_be_reverted(state, monkeypatch, step):
    srv, uid, n = state, f"safe_killcorr_{STEPS.index(step)}", STEPS.index(step)
    a = _id(srv.add_memory(f"Canteen {n} is by the north gate", user_id=uid, tags="site"))
    pid = srv.memory_feedback(a, "correction", correction=f"Canteen {n} is by the south gate",
                              user_id=uid).structured_content["proposal_id"]

    def review(decision):
        return srv.review_consolidation(pid, decision, user_id=uid).structured_content
    with monkeypatch.context() as mp:
        _die(srv, mp, step, "add")
        with pytest.raises(Killed):
            review("approve")
    _restart(srv)
    with monkeypatch.context() as mp:                   # restarted later, not in the same second
        mp.setattr(mem0_store, "_now_iso", lambda: "2030-01-01T00:00:00+09:00")
        srv._load_meta()
    res = review("approve")
    assert res["ok"] and res["status"] == "applied", res
    assert ("already applied" in res["message"]) is (n >= 2), res
    assert srv.list_memories(user_id=uid).count("south gate") == 1
    res = review("revert")
    assert res["ok"] and res["status"] == "reverted", res
    meta, new = srv._load_meta(), [r["id"] for r in srv._get_all(uid) if "south" in r["memory"]]
    assert srv.status_of(meta["status"], a) == "active"
    assert [srv.status_of(meta["status"], i) for i in new] == ["retired"]


@pytest.mark.parametrize("ask", ["revert", "approve"])
@pytest.mark.parametrize("kind", ["merge", "correction", "aliases"])
def test_a_revert_cut_off_before_it_was_marked_is_finished(state, monkeypatch, kind, ask):
    srv, uid = state, f"safe_cutrevert_{kind}_{ask}"
    aux = srv._get_aux()
    if kind == "aliases":
        a = _id(srv.add_memory("Quarry was renamed to Basalt", user_id=uid))
        pid = f"cut-{ask}"
        aux.upsert_proposal(pid, uid, "project_alias", [a], srv._thash(srv._memory_text(a)), {},
                            {"op": "add_aliases", "project": f"basalt-{ask}",
                             "aliases": ["quarry"]}, "s")
    elif kind == "correction":
        a = _id(srv.add_memory(f"The {ask} lamp is checked on Monday", user_id=uid, tags="w"))
        pid = srv.memory_feedback(a, "correction", correction=f"The {ask} lamp is checked on "
                                  "Friday", user_id=uid).structured_content["proposal_id"]
    else:
        text = f"Emergency lamps ({ask}) are checked in the first week of the month"
        for _ in range(2):
            srv.add_memory(text, user_id=uid, tags="w")
        p, = srv.propose_consolidation(user_id=uid, kinds="merge_duplicates").structured_content[
            "proposals"]
        pid = p["id"]

    def review(decision):
        return srv.review_consolidation(pid, decision, user_id=uid).structured_content
    before = {r["id"]: srv.status_of(srv._load_meta()["status"], r["id"])
              for r in srv._get_all(uid)}
    assert review("approve")["ok"] and review("approve")["status"] == "applied"
    with monkeypatch.context() as mp:
        mp.setattr(aux, "add_oplog", lambda *a: (_ for _ in ()).throw(Killed()))
        with pytest.raises(Killed):
            review("revert")
    _restart(srv)
    res = review(ask)
    assert res["status"] == "reverted" and res["ok"] is (ask == "revert"), res
    assert "already reverted" in res["message"]
    assert aux.get_proposal(pid)["status"] == "reverted"
    assert [e["op"] for e in aux.oplog(pid)] == ["apply", "revert"]
    status = srv._load_meta()["status"]
    assert {i: srv.status_of(status, i) for i in before} == before


@pytest.mark.parametrize("cut", [False, True])
def test_a_revert_keeps_the_record_of_an_earlier_way_back(state, monkeypatch, cut):
    """The two memories had already replaced each other, so their relations hold the times
    that were undone. A revert puts those back as they were, and a later look at the
    proposal is not mistaken about who undid it."""
    srv, uid = state, f"safe_wayback_{cut}"
    old = _id(srv.add_memory("Kiln room door code is 4821", user_id=uid, tags="site"))
    new = _id(srv.add_memory("Kiln room door code is 4822", user_id=uid, tags="site"))
    srv.supersede_memory(new, old)
    srv.supersede_memory(old, new)                              # back to the old one ...
    srv.set_status(new, "active")                               # ... and both are current
    before = json.loads(json.dumps(srv._load_meta()))
    assert before["supersedes"][new]["undone"] and before["supersedes"][old]["undone"]
    p, = srv.propose_consolidation(user_id=uid, kinds="resolve_conflict").structured_content[
        "proposals"]

    def review(decision):
        return srv.review_consolidation(p["id"], decision, user_id=uid).structured_content

    def relations():
        meta = srv._load_meta()
        return {k: {i: v for i, v in meta[k].items() if i in (old, new)}
                for k in ("status", "status_ts", "supersedes")}
    was = relations()
    assert review("approve")["ok"] and relations() != was
    gone = p["action"]["supersede"][0]
    if cut:
        with monkeypatch.context() as mp:
            mp.setattr(srv._get_aux(), "add_oplog", lambda *a: (_ for _ in ()).throw(Killed()))
            with pytest.raises(Killed):
                review("revert")
        _restart(srv)
        assert "already reverted" in review("approve")["message"]
    else:
        assert review("revert")["ok"]
    assert relations() == was
    res = review("approve")                                     # decided: not applied again
    assert not res["ok"] and res["status"] == "reverted" and relations() == was
    assert not srv.propose_consolidation(user_id=uid, kinds="resolve_conflict").structured_content[
        "proposals"]
    # undone by hand is not the same as reverted: the proposal says so
    aux = srv._get_aux()
    aux.set_proposal(p["id"], status="pending")
    aux.add_oplog(p["id"], "revert", {}, {})
    assert review("approve")["status"] == "applied"
    srv.set_status(gone, "active")
    assert "nothing done twice" in review("approve")["message"]
    assert "changed after the proposal was applied" in review("revert")["message"]


def test_approving_while_a_state_file_is_broken_is_refused_like_the_rest(state):
    srv, uid = state, "safe_brokenapprove"
    a = _id(srv.add_memory("The old printer is upstairs", user_id=uid))
    pid = srv.memory_feedback(a, "wrong", user_id=uid).structured_content["proposal_id"]
    with open(srv.META_PATH, "rb") as f:
        good = f.read()
    _damage(srv, "cut")
    res = srv.review_consolidation(pid, "approve", user_id=uid).structured_content
    assert not res["ok"] and res["proposal_id"] == pid and srv.META_PATH in res["message"], res
    with open(srv.META_PATH, "wb") as f:
        f.write(good)
    assert srv.review_consolidation(pid, "approve", user_id=uid).structured_content["ok"]


@pytest.mark.parametrize("empty", ["", "  \n\t"])
def test_an_empty_text_is_not_stored(srv, empty):
    uid = "safe_empty"
    a = _id(srv.add_memory("The bin is emptied on Tuesday", user_id=uid))
    n = len(srv._get_all(uid))
    for out in (srv.add_memory(empty, user_id=uid), srv.add_memory(empty, user_id=uid, tags="x"),
                srv.update_memory(a, empty)):
        assert out.startswith("❌") and "empty" in out, out
    assert len(srv._get_all(uid)) == n
    assert srv._memory_text(a) == "The bin is emptied on Tuesday"


def test_withdrawing_closes_a_correction_that_was_sent_again(srv):
    uid = "safe_again"
    a = _id(srv.add_memory("The gym closes at 9", user_id=uid))

    def correct(text):
        return srv.memory_feedback(a, "correction", correction=text, user_id=uid).structured_content
    first = correct("The gym closes at 10")
    second = correct("The gym closes at 11")
    srv.memory_feedback(a, "withdraw", feedback_id=second["feedback_id"], user_id=uid)
    again = correct("The gym closes at 10")
    assert again["proposal_id"] == first["proposal_id"]
    srv.memory_feedback(a, "withdraw", feedback_id=again["feedback_id"], user_id=uid)
    assert not srv.propose_consolidation(user_id=uid, analyze=False).structured_content["pending"]


# ---- mem0's own history DB fails after the store changed -----------------------------

def test_answers_match_the_store_when_the_history_db_is_locked(state, monkeypatch):
    srv, uid = state, "safe_locked"
    a = _id(srv.add_memory("The spare key is under the flowerpot", user_id=uid, tags="home"))
    b = _id(srv.add_memory("The gate code hint is walnut", user_id=uid))
    srv.search_memories("spare key", user_id=uid)

    def locked(*args, **kw):
        raise sqlite3.OperationalError("database is locked")
    with monkeypatch.context() as mp:
        mp.setattr(srv.m.db, "add_history", locked)
        mp.setattr(srv.m.db, "batch_add_history", locked, raising=False)
        deleted = srv.delete_memory(a)
        updated = srv.update_memory(b, "The gate code hint is maple")
        added = srv.add_memory("The heater turns on at 5 degrees", user_id=uid, tags="home")
        batch = srv.add_memories('[{"text": "The fan turns on at 30 degrees", "tags": "home"}]',
                                 user_id=uid)
    assert srv._memory_text(a) is None and deleted.startswith("✅")
    assert srv._memory_text(b).endswith("maple") and updated.startswith("✅")
    for out, words in ((added, "at 5 degrees"), (batch, "at 30 degrees")):
        assert "✅" in out and srv._memory_text(_id(out)).endswith(words)
        assert _disk(srv)["tags"][_id(out)] == ["home"]
    found = srv.search_memories("spare key flowerpot, gate code hint, heater degrees",
                                user_id=uid, full_text=True)
    assert a not in found and "walnut" not in found and _id(added) in found
    assert "♻️" in srv.restore_memory(a)


def test_a_change_that_did_not_happen_is_an_error_without_history(state, monkeypatch):
    srv, uid = state, "safe_nochange"
    a = _id(srv.add_memory("The bike pump is in the hall", user_id=uid))

    def broken(*args, **kw):
        raise RuntimeError("disk I/O error")
    for call in ("add", "update", "delete"):
        monkeypatch.setattr(srv.m, call, broken)
    for out in (srv.delete_memory(a), srv.update_memory(a, "x"),
                srv.add_memory("Never stored", user_id=uid, tags="x"),
                srv.add_memories('[{"text": "Never stored"}]', user_id=uid)):
        assert "✅" not in out and "disk I/O error" in out, out
    assert srv._memory_text(a) and a not in _disk(srv)["history"]
    assert "Never" not in srv.list_memories(user_id=uid) and read_journal(srv.META_PATH) is None


# ---- a batch that fails halfway ------------------------------------------------------

@pytest.mark.parametrize("where", ["store", "duplicate check"])
def test_batch_names_what_was_stored_and_what_to_send_again(state, monkeypatch, where):
    srv, uid = state, f"safe_batch_{where[0]}"
    items = [{"text": f"Rack {n} holds the winter tyres", "tags": f"rack{n}", "mem_type": "fact"}
             for n in "ABCD"]
    owner, name = (srv.m, "add") if where == "store" else (srv, "_dense_search")
    real = getattr(owner, name)

    def flaky(text, *args, **kw):
        if "Rack C" in str(text):
            raise RuntimeError("disk I/O error")
        return real(text, *args, **kw)
    with monkeypatch.context() as mp:
        mp.setattr(owner, name, flaky)
        out = srv.add_memories(json.dumps(items), user_id=uid)
    assert "Stored 3/4" in out and "Send ONLY item(s) 3 again" in out and "✅" not in out
    ids = re.findall(r"\[id: ([0-9a-f-]{36})\] \[fact\]", out)
    assert len(ids) == 3 and all(_disk(srv)["types"][i] == "fact" for i in ids)
    assert "Stored 1/1" in srv.add_memories(json.dumps(items[2:3]), user_id=uid)
    texts = srv.m.vector_store.collection.get(where={"user_id": uid}, include=["metadatas"])
    assert sorted(md["data"][5] for md in texts["metadatas"]) == list("ABCD")


# ---- the search index follows the store ----------------------------------------------

def test_an_add_right_after_a_delete_or_edit_does_not_bring_the_old_text_back(srv):
    uid = "safe_index"
    a = _id(srv.add_memory("The spare key is under the blue flowerpot", user_id=uid))
    b = _id(srv.add_memory("The alarm panel hint is walnut", user_id=uid))
    srv.search_memories("spare key", user_id=uid)                # the index is built
    srv.delete_memory(a)
    srv.add_memory("The heater turns on at 5 degrees", user_id=uid)
    assert a not in srv.search_memories("where is the spare key", user_id=uid)
    srv.update_memory(b, "The alarm panel hint is maple")
    srv.add_memory("The cellar light needs two bulbs", user_id=uid)
    out = srv.search_memories("alarm panel hint", user_id=uid)
    assert "maple" in out and "walnut" not in out


# ---- nothing is left out silently ----------------------------------------------------

def test_get_memories_names_the_ids_it_did_not_fetch(srv):
    uid = "safe_many"
    out = srv.add_memories(json.dumps([{"text": f"Locker {i} belongs to team {i}"}
                                       for i in range(53)]), user_id=uid)
    ids = re.findall(r"^ +\d+\. \[id: ([0-9a-f-]{36})\]", out, re.M)
    assert len(ids) == 53
    res = srv.get_memories(" ".join(ids + ids[:5]), user_id=uid)
    sc = res.structured_content
    assert [i["id"] for i in sc["items"]] == ids[:50] and sc["omitted"] == ids[50:]
    assert not sc["missing"] and all(i in res.content[0].text for i in ids[50:])
    res = srv.get_memories(" ".join(ids[:50]), user_id=uid)
    assert "omitted" not in res.structured_content and "NOT fetched" not in res.content[0].text


# ---- withdrawing feedback ------------------------------------------------------------

def test_withdrawing_feedback_closes_only_the_proposal_it_made(srv):
    uid = "safe_withdraw"
    a = _id(srv.add_memory("The export runs at 08:00", user_id=uid))
    b = _id(srv.add_memory("The import runs at 07:00", user_id=uid))
    fa = srv.memory_feedback(a, "wrong", user_id=uid).structured_content
    fb = srv.memory_feedback(b, "wrong", user_id=uid).structured_content
    out = srv.memory_feedback(a, "withdraw", feedback_id=fa["feedback_id"],
                              user_id=uid).structured_content
    assert out["ok"] and fa["proposal_id"] in out["message"]
    pending = {p["id"] for p in srv._get_aux().list_proposals(uid, ("pending",))}
    assert pending == {fb["proposal_id"]}
    res = srv.review_consolidation(fa["proposal_id"], "approve", user_id=uid).structured_content
    assert not res["ok"] and srv.status_of(srv._load_meta()["status"], a) == "active"


# ---- projects.json -------------------------------------------------------------------

def test_a_broken_projects_file_is_reported_and_never_written(srv):
    path = srv.PROJECTS_PATH
    before = open(path, "rb").read() if os.path.exists(path) else None
    typo = '{"projects": {"shop": {"aliases": ["shop-api",, "store"]}}}'
    try:
        with open(path, "w") as f:
            f.write(typo)
        out = srv.project_aliases("shop", "new-name").content[0].text
        assert out.startswith("❌") and path in out and "nothing was changed" in out
        assert open(path).read() == typo
        assert "aliases may be missing" in srv.search_memories("anything", user_id="safe_proj")
    finally:
        os.unlink(path) if before is None else open(path, "wb").write(before)
