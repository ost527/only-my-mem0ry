"""What takes a memory out of current recall, what brings it back, and whether the answer
says so -- on the real server and a throwaway store (see conftest.py)."""
import datetime
import json
import os
import re

import pytest


def _id(out):
    m = re.search(r"\(id: ([0-9a-fA-F-]{36})\)", out)
    assert m, out
    return m.group(1)


def _add(srv, uid, text, **kw):
    return _id(srv.add_memory(text, user_id=uid, force=True, **kw))


def _found(srv, uid, query, **kw):
    got = srv.recall_context(query, user_id=uid, token_budget=4000, **kw).structured_content
    return {it["id"] for it in got["items"]}


def _day(n):
    return (datetime.date.today() + datetime.timedelta(days=n)).isoformat()


def _proposals(srv, uid, kinds=""):
    return srv.propose_consolidation(user_id=uid, kinds=kinds).structured_content["proposals"]


def _review(srv, uid, pid, decision, **kw):
    return srv.review_consolidation(pid, decision, user_id=uid, **kw).structured_content


def _labels(srv):
    meta = srv._load_meta()
    return json.loads(json.dumps({k: v for k, v in meta.items() if k not in ("history", "access")}))


def _core(srv):
    with open(srv.CORE_FILE, encoding="utf-8") as f:
        return f.read()


def _pair(srv, uid, **new):
    old = _add(srv, uid, "Gate code of the depot is 4821")
    return old, _add(srv, uid, "Gate code of the depot is 7390", supersedes=old, **new)


BOTH_HIDDEN = "none of them is in normal recall now"


# ---- projects ----------------------------------------------------------------------

def test_a_project_renamed_twice_keeps_its_memories_and_relations(srv):
    uid = "sc_rename"
    night = _add(srv, uid, "The night check runs on Monday at 23:00", tags="gull-shop")
    pays = _add(srv, uid, "gull-shop pays with quartz-pay", tags="gull-shop")
    srv.add_relation("gull-shop", "pays_with", "quartz-pay", pays, user_id=uid)
    before = srv._projects.data()

    def relation(name):
        got = srv.explore_relations(name, user_id=uid).structured_content["edges"]
        return {(e["from"], e["relation"], e["to"]) for e in got if e["kind"] == "explicit"}

    def in_scope(name):
        return night in _found(srv, uid, "When does the night check run?", project=name)
    try:
        states = []
        for old, new in (("gull-shop", "tern-shop"), ("tern-shop", "skua-shop")):
            _add(srv, uid, f"We renamed {old} to {new}", tags="infra")
            p, = _proposals(srv, uid, "project_alias")
            states.append(srv._projects.data())
            assert _review(srv, uid, p["id"], "approve")["ok"]
            assert in_scope(new) and in_scope("gull-shop")
            for name in (new, "gull-shop"):
                assert (new, "pays_with", "quartz-pay") in relation(name)
        carried = {alias for project in ("gull-shop", "tern-shop", "skua-shop")
                   for alias in (before.get("projects", {}).get(project) or {}).get("aliases", [])}
        expected = sorted(carried | {"gull-shop", "tern-shop"})
        assert srv._projects.projects()["skua-shop"]["aliases"] == expected
        assert "tern-shop" not in srv._projects.projects()
        assert _proposals(srv, uid, "project_alias") == []
        assert _review(srv, uid, p["id"], "revert")["ok"]
        assert srv._projects.data() == states[1]
    finally:
        srv._projects.save(before)
        srv._store_changed()


def test_an_alias_of_another_project_is_not_taken_from_it(srv):
    uid = "sc_alias_clash"
    before = srv._projects.data()
    a = _add(srv, uid, "We renamed loon-app to grebe-app", tags="infra")
    p, = _proposals(srv, uid, "project_alias")
    try:
        srv.project_aliases("coot-app", "loon-app")              # decided by hand meanwhile
        now = srv._projects.data()
        res = _review(srv, uid, p["id"], "approve")
        assert not res["ok"] and "coot-app" in res["message"]
        assert srv._projects.data() == now and srv._memory_text(a)
    finally:
        srv._projects.save(before)
        srv._store_changed()


# ---- merging -----------------------------------------------------------------------

@pytest.mark.parametrize("cut", ["", "approve", "revert"])
def test_a_merge_hands_on_labels_and_relations_and_a_revert_takes_them_back(srv, monkeypatch, cut):
    uid = f"sc_merge_{cut}"
    old = _add(srv, uid, f"Billing{cut} is rewritten in Kotlin", mem_type="decision",
               confidence="high", origin="explicit", source="standup")
    new = _add(srv, uid, f"Billing{cut} is rewritten in Kotlin.")
    srv.add_relation(f"billing{cut}", "written_in", "kotlin", old, user_id=uid)
    aux = srv._get_aux()
    before, cited = _labels(srv), [aux.evidence_of(x) for x in (old, new)]
    p, = _proposals(srv, uid)
    assert p["kind"] == "merge_duplicates" and p["action"]["keep"] == new

    def interrupted(decision):
        """The process ends after the sidecar was saved, before the relations were moved."""
        def die(*args):
            raise KeyboardInterrupt
        with monkeypatch.context() as mp:
            mp.setattr(aux, "change_evidence", die)
            with pytest.raises(KeyboardInterrupt):
                _review(srv, uid, p["id"], decision)

    def explicit():
        got = srv.explore_relations(f"billing{cut}", user_id=uid).structured_content["edges"]
        return {(e["to"], *e["evidence"]) for e in got if e["kind"] == "explicit" and e["hop"] == 1}
    if cut == "approve":
        interrupted("approve")
    res = _review(srv, uid, p["id"], "approve")
    assert res["ok"]
    if not cut:
        for word in ("type decision", "confidence high", "origin explicit", "1 relation"):
            assert word in res["message"], res["message"]
    for asked in ({"mem_type": "decision"}, {"min_confidence": "high"}, {"origin": "explicit"}):
        out = srv.search_memories(f"Billing{cut} language", user_id=uid, **asked)
        assert new in out and old not in out, asked
    assert explicit() == {("kotlin", new)}
    if cut == "revert":
        interrupted("revert")
        assert "already reverted" in _review(srv, uid, p["id"], "revert")["message"]
    else:
        assert _review(srv, uid, p["id"], "revert")["ok"]
    assert _labels(srv) == before
    assert [aux.evidence_of(x) for x in (old, new)] == cited
    assert explicit() == {("kotlin", old)}


def test_a_merge_is_not_offered_or_approved_for_different_labels(srv):
    uid = "sc_merge_differ"
    a = _add(srv, uid, "The archive is checked by Mira", mem_type="fact")
    b = _add(srv, uid, "The archive is checked by Mira.")
    p, = _proposals(srv, uid)
    srv.set_memory_type(b, "decision")
    res = _review(srv, uid, p["id"], "approve")
    assert res["status"] == "stale" and "different types" in res["message"]
    assert not {a, b} & set(srv._load_meta()["status"])
    assert _proposals(srv, uid) == []
    srv.set_memory_type(b, "fact")                               # the reason has passed
    assert [q["id"] for q in _proposals(srv, uid)] == [p["id"]]


def test_a_label_changed_after_a_merge_survives_its_revert(srv):
    uid = "sc_merge_later"
    old = _add(srv, uid, "The loading dock closes at dusk", mem_type="fact")
    new = _add(srv, uid, "The loading dock closes at dusk.")
    p, = _proposals(srv, uid)
    assert _review(srv, uid, p["id"], "approve")["ok"]
    srv.set_memory_type(new, "decision")
    assert _review(srv, uid, p["id"], "revert")["ok"]
    types = srv._load_meta()["types"]
    assert types[old] == "fact" and types[new] == "decision"


# ---- deleted and restored ------------------------------------------------------------

@pytest.mark.parametrize("how", ["superseded", "retired", "expired", "working", "not_started"])
def test_a_memory_that_did_not_hold_is_restored_as_such(srv, how):
    uid = f"sc_restore_{how}"
    kw = {"expired": {"valid_from": "2025-01-01", "valid_to": "2025-12-31"},
          "working": {"layer": "working", "valid_from": _day(-30)},
          "not_started": {"valid_from": _day(30)}}.get(how, {})
    a = _add(srv, uid, "The parking permit is number 3141", **kw)
    if how == "superseded":
        b = _add(srv, uid, "The parking permit is number 2718", supersedes=a)
    elif how == "retired":
        srv.set_status(a, "retired")
    query, meta = "parking permit number", srv._load_meta()
    assert a not in _found(srv, uid, query)
    mark, start = srv._mark(meta, a, srv._created_of([a])[a]), srv.interval(
        a, meta, srv._created_of([a, *srv.replacers_of(a, meta)]))
    srv.delete_memory(a)
    out = srv.restore_memory(a)
    new = _id(out)
    assert mark.strip() in out and "not in normal recall" in out, out
    assert ("set_status" in out) == (how in ("superseded", "retired"))
    assert new not in _found(srv, uid, query)
    meta = srv._load_meta()
    now = srv.interval(new, meta, srv._created_of([new, *srv.replacers_of(new, meta)]))
    for was, is_now in zip(start[:2], now[:2]):                  # (kept in whole seconds)
        assert was == is_now or abs((was - is_now).total_seconds()) < 1
    if how == "superseded":
        assert meta["supersedes"][b]["replaces"] == [new]
    follow = re.search(r"If it holds now: (set_\w+)\('([^']+)', (?:(\w+)=)?'(\w+)'\)", out).groups()
    tool, mid, side, value = follow
    getattr(srv, tool)(mid, **{side or {"set_status": "status"}.get(tool, "layer"): value})
    assert new in _found(srv, uid, query)                        # as the answer says


def test_a_replacement_deleted_and_restored_replaces_again(srv):
    uid = "sc_restore_new"
    old, new = _pair(srv, uid)
    out = srv.delete_memory(new)
    assert BOTH_HIDDEN in out and f"set_status('{old}', 'active')" in out
    back = _id(srv.restore_memory(new))
    assert _found(srv, uid, "depot gate code") == {back}
    assert srv._load_meta()["supersedes"][back]["replaces"] == [old]
    # both gone and both back, in either order: they find each other under their new ids
    srv.delete_memory(back)
    srv.delete_memory(old)
    old2, back2 = _id(srv.restore_memory(old)), _id(srv.restore_memory(back))
    assert _found(srv, uid, "depot gate code") == {back2}
    assert srv._load_meta()["supersedes"][back2]["replaces"] == [old2]
    # the older fact holds again meanwhile: it is left alone, and the answer names it
    srv.delete_memory(back2)
    srv.set_status(old2, "active")
    out = srv.restore_memory(back2)
    assert f"{old2}, which it had replaced, is current too" in out
    assert _found(srv, uid, "depot gate code") == {old2, _id(out)}


def test_restoring_from_an_old_history_says_what_is_not_known(srv):
    uid = "sc_restore_old"
    a = _add(srv, uid, "The spare key hangs in the pantry")
    srv.set_status(a, "retired")
    srv.delete_memory(a)
    meta = srv._load_meta()
    assert meta["history"][a][-1].pop("state")["status"] == "retired"
    srv._save_meta(meta)                                         # as version 0.10 wrote it
    out = srv.restore_memory(a)
    assert "does not say whether it still held" in out and "set_status" in out
    plain = _add(srv, uid, "The ladder stands behind the shed")
    srv.delete_memory(plain)
    out = srv.restore_memory(plain)
    assert "does not say" not in out and "deleted in" not in out
    assert _id(out) not in srv._load_meta()["validity"]


def test_a_restore_cut_off_keeps_the_state(srv, monkeypatch):
    uid = "sc_restore_cut"
    a = _add(srv, uid, "The boiler is serviced by Ardent")
    srv.set_status(a, "retired")
    srv.delete_memory(a)

    def die(*args):
        raise KeyboardInterrupt
    with monkeypatch.context() as mp:
        mp.setattr(srv, "apply_labels", die)
        with pytest.raises(KeyboardInterrupt):
            srv.restore_memory(a)
    new, = (r["id"] for r in srv._get_all(uid))
    assert srv._load_meta()["status"][new] == "retired"


# ---- both facts hidden ----------------------------------------------------------------

def test_hiding_what_replaced_a_fact_says_that_both_are_hidden(srv):
    ways = {"delete": lambda x: srv.delete_memory(x),
            "retire": lambda x: srv.set_status(x, "retired"),
            "expire": lambda x: srv.set_validity(x, valid_to=_day(-1)),
            "layer": lambda x: srv.set_memory_layer(x, "working")}
    for way, hide in ways.items():
        uid = f"sc_hidden_{way}"
        old, new = _pair(srv, uid, valid_from=_day(-30))
        out = hide(new)
        assert BOTH_HIDDEN in out and old in out, (way, out)
        assert _found(srv, uid, "depot gate code") == set()
    # not when something else that holds has replaced it as well
    uid = "sc_hidden_not"
    old, mid = _pair(srv, uid)
    last = _add(srv, uid, "Gate code of the depot is 1600", supersedes=mid)
    assert BOTH_HIDDEN not in srv.delete_memory(mid)
    assert _found(srv, uid, "depot gate code") == {last}


def test_a_replacement_with_an_end_says_so_whenever_it_gets_one(srv):
    uid = "sc_ends"
    old, new = _pair(srv, uid)
    out = srv.set_validity(new, valid_to=_day(9))
    assert f"itself holds only until {_day(9)}" in out and old in out


def test_a_working_memory_that_is_over_replaces_nothing(srv):
    uid = "sc_working"
    old = _add(srv, uid, "Hana is on call this week")
    out = srv.add_memory("Dohyun is on call this week", user_id=uid, layer="working",
                         valid_from=_day(-30), supersedes=old, force=True)
    assert out.startswith("❌ Nothing stored") and "working" in out
    assert [r["id"] for r in srv._get_all(uid)] == [old] and not srv._load_meta()["status"].get(old)
    # stored on its own it is taken, and the answer says that recall does not show it
    out = srv.add_memory("Dohyun is on call this week", user_id=uid, layer="working",
                         valid_from=_day(-30), force=True)
    assert _id(out) and "Not in normal recall now" in out
    out = srv.add_memories(json.dumps([{"text": "The stand closes in 2024", "valid_to": "2024-12-01"},
                                       {"text": "The stand reopens in spring"}]), user_id=uid)
    assert out.count("Not in normal recall now") == 1


# ---- core memory -----------------------------------------------------------------------

def test_a_pinned_memory_enters_the_core_file_when_its_time_comes(srv, monkeypatch):
    uid = srv.DEFAULT_USER
    text = "From next term my role is platform lead"
    a = _add(srv, uid, text)
    srv.pin_memory(a)
    try:
        now = datetime.datetime.now().astimezone()
        srv.set_validity(a, valid_from=(now + datetime.timedelta(hours=2)).isoformat())
        assert text not in _core(srv) and f"(id: {a})" in _core(srv) and "not true yet" in _core(srv)

        class Later(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return super().now(tz) + datetime.timedelta(hours=3)
        for name in ("mem0_mcp_server", "mem0_lifecycle"):
            monkeypatch.setattr(__import__(name), "datetime", type("dt", (), {
                **{k: getattr(datetime, k) for k in ("date", "time", "timedelta", "timezone")},
                "datetime": Later}))
        assert text not in _core(srv)                            # nothing was saved since
        srv.add_memory("The corridor lamp is replaced in autumn", user_id="sc_core_other")
        assert text in _core(srv) and "not true yet" not in _core(srv)
        due = srv._meta_state["core_due"]
        os.unlink(srv.CORE_FILE)                                 # and written only once
        srv.add_memory("The corridor rug is washed in autumn", user_id="sc_core_other")
        assert due is None and not os.path.exists(srv.CORE_FILE)
    finally:
        monkeypatch.undo()
        srv.unpin_memory(a)


def test_editing_a_pinned_memory_over_the_budget_says_so(srv):
    uid = srv.DEFAULT_USER
    a = _add(srv, uid, "My title is principal engineer")
    srv.pin_memory(a)
    long = "My title is principal engineer. " + "x" * srv.CORE_BUDGET
    try:
        assert "over its budget" in srv.update_memory(a, long)
        assert "over its budget" not in srv.update_memory(a, "My title is staff engineer")
        assert "over its budget" in srv.restore_memory(a, 1)
    finally:
        srv.unpin_memory(a)


def test_a_pinned_fact_that_changed_is_asked_about(srv):
    uid = "sc_pinned"
    old = _add(srv, uid, "The session timeout is 30 minutes")
    srv.pin_memory(old)
    new = _add(srv, uid, "The session timeout is 45 minutes")
    before = _labels(srv)
    try:
        p, = _proposals(srv, uid)
        assert p["kind"] == "resolve_conflict" and p["evidence"]["pinned"] == [old]
        assert "is pinned" in p["summary"]
        res = _review(srv, uid, p["id"], "approve")
        assert res["ok"] and f"pin_memory('{new}')" in res["message"]
        assert "30 minutes" not in _core(srv)
        assert _review(srv, uid, p["id"], "revert")["ok"]
        assert _labels(srv) == before and "30 minutes" in _core(srv)
    finally:
        srv.unpin_memory(old)
    # one that was pinned only after it was asked about is not replaced on that answer
    uid = "sc_pinned_later"
    old = _add(srv, uid, "The upload limit is 20 megabytes")
    _add(srv, uid, "The upload limit is 50 megabytes")
    p, = _proposals(srv, uid)
    srv.pin_memory(old)
    try:
        res = _review(srv, uid, p["id"], "approve")
        assert not res["ok"] and "pinned" in res["message"]
    finally:
        srv.unpin_memory(old)


# ---- feedback proposals --------------------------------------------------------------

@pytest.mark.parametrize("signal", ["wrong", "correction"])
def test_a_feedback_proposal_goes_stale_with_its_memory(srv, signal):
    uid = f"sc_flag_{signal}"
    kw = {"correction": "The printer address is 10.0.0.9"} if signal == "correction" else {}

    def flagged(text):
        mid = _add(srv, uid, text)
        res = srv.memory_feedback(mid, signal, user_id=uid, **kw).structured_content
        return mid, res["proposal_id"]
    a, pid = flagged("The printer address is 10.0.0.7")
    b, gone = flagged("The scanner address is 10.0.0.8")
    c, replaced = flagged("The plotter address is 10.0.0.6")
    _add(srv, uid, "The plotter address is 10.0.0.5", supersedes=c)
    assert {p["id"] for p in _proposals(srv, uid, "merge_duplicates")} >= {pid, gone, replaced}
    srv.update_memory(a, "The printer has a new address")
    srv.delete_memory(b)
    assert not {pid, gone, replaced} & {p["id"] for p in _proposals(srv, uid)}
    assert srv._get_aux().get_proposal(pid)["status"] == "stale"
    srv.restore_memory(a)                                        # it says again what was flagged
    assert pid in {p["id"] for p in _proposals(srv, uid)}
    srv.update_memory(a, "The printer has a new address")
    _proposals(srv, uid)
    fid = next(f["id"] for f in srv._get_aux().list_feedback(uid, a))
    srv.memory_feedback(a, "withdraw", feedback_id=fid, user_id=uid)
    srv.restore_memory(a)                                        # but nobody says so any more
    assert pid not in {p["id"] for p in _proposals(srv, uid)}


def test_a_null_relation_in_the_sidecar_does_not_stop_a_replacement(srv):
    uid = "sc_null"
    old = _add(srv, uid, "The hall seats 200 people")
    new = _add(srv, uid, "The hall seats 240 people")
    srv._flush_access_now()
    with open(srv.META_PATH, encoding="utf-8") as f:
        raw = json.load(f)
    raw["supersedes"][new] = None
    with open(srv.META_PATH, "w", encoding="utf-8") as f:
        json.dump(raw, f)
    assert "Marked 1 memory" in srv.supersede_memory(new, old)
    assert _found(srv, uid, "hall seats") == {new}
