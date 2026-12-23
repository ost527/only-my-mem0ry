"""Unit tests for project aliases and the aux SQLite store (stdlib only)."""
import json
import sqlite3

from mem0_projects import Projects, names_project, scope_class, DEFAULT_SHARED_TAGS
from mem0_aux import AuxStore, open_aux
from mem0_text import norm_key


class TestProjects:
    def _p(self, tmp_path, data=None):
        path = tmp_path / "projects.json"
        if data is not None:
            path.write_text(json.dumps(data), encoding="utf-8")
        return Projects(str(path))

    def test_missing_file_means_no_aliases(self, tmp_path):
        p = self._p(tmp_path)
        assert p.resolve("only-my-mem0ry") == ("only-my-mem0ry", [])
        assert p.shared_keys() == {norm_key(t) for t in DEFAULT_SHARED_TAGS}

    def test_alias_resolves_to_canonical_both_ways(self, tmp_path):
        p = self._p(tmp_path, {"projects": {"only-my-mem0ry": {"aliases": ["mem0-mcp",
                                                                          "Local_Mem0_MCP"]}}})
        assert p.resolve("mem0-mcp")[0] == "only-my-mem0ry"
        assert p.resolve("local-mem0-mcp")[0] == "only-my-mem0ry"   # separator-insensitive
        assert p.expand_tags(["mem0-mcp"]) == {"onlymymem0ry", "mem0mcp", "localmem0mcp"}

    def test_broken_file_is_ignored_not_fatal(self, tmp_path):
        path = tmp_path / "projects.json"
        path.write_text("{broken", encoding="utf-8")
        assert Projects(str(path)).projects() == {}

    def test_reload_on_change_and_atomic_save(self, tmp_path):
        p = self._p(tmp_path, {"projects": {}})
        assert p.projects() == {}
        p.save({"projects": {"a": {"aliases": ["b"]}}, "shared_tags": []})
        assert p.resolve("b")[0] == "a"
        assert p.shared_keys() == set()          # explicit [] disables the defaults

    def test_scope_class(self):
        scope, shared = {"novarecall", "recallmcp"}, {"infra"}
        assert scope_class(["recall-mcp"], scope, shared) == "in"
        assert scope_class([], scope, shared) == "shared"
        assert scope_class(["infra"], scope, shared) == "shared"
        assert scope_class(["recall-cloud"], scope, shared) == "out"
        assert scope_class(["infra", "recall-cloud"], scope, shared) == "out"

    def test_a_text_names_a_project_by_whole_words(self):
        nova = {"novarecall"}
        for text in ("Nova Recall의 포트는 8000이다", "nova_recall은 Redis를 쓴다", "NovaRecall build",
                     "nova-recall/server.py를 고쳤다"):
            assert names_project(text, nova), text
        assert not names_project("the nova recaller", nova)
        for text, there in (("Atlassian 티켓", False), ("atlas는 빠르다", True), ("go로 짠 서버", True),
                            ("google 계정", False), ("큐는 비운다", True), ("큐브는 비싸다", False)):
            assert names_project(text, {"atlas", "go", "큐"}) is there, text
        # where a longer configured name stands, that one is meant
        known = {"recall": "recall", "recallcloud": "recall-cloud"}
        assert not names_project("recall-cloud의 포트", {"recall"}, known)
        assert names_project("recall-cloud와 recall", {"recall"}, known)


class TestAuxFeedback:
    def test_idempotent_and_opposite_signal_withdraws(self, tmp_path):
        aux = AuxStore(str(tmp_path / "aux.db"))
        a = aux.add_feedback("u", "m1", "useful", "q", ["k1"], "", "", "h1")
        b = aux.add_feedback("u", "m1", "useful", "q", ["k1"], "", "", "h1")
        assert a["created"] and not b["created"] and a["id"] == b["id"]
        c = aux.add_feedback("u", "m1", "irrelevant", "q", ["k1"], "", "", "h1")
        assert c["replaced"] == [a["id"]]
        assert [r["signal"] for r in aux.active_feedback("u", ["m1"])] == ["irrelevant"]

    def test_withdraw_is_user_scoped(self, tmp_path):
        aux = AuxStore(str(tmp_path / "aux.db"))
        fid = aux.add_feedback("u", "m1", "wrong", "", [], "", "", "h")["id"]
        assert aux.withdraw_feedback("other", fid) == "not_found"
        assert aux.withdraw_feedback("u", fid) == "withdrawn"
        assert aux.withdraw_feedback("u", fid) == "already"
        assert aux.active_feedback("u", ["m1"]) == []

    def test_survives_reopen(self, tmp_path):
        path = str(tmp_path / "aux.db")
        aux = AuxStore(path)
        aux.add_feedback("u", "m1", "useful", "q", ["k"], "p", "", "h")
        aux.close()
        assert len(AuxStore(path).active_feedback("u", ["m1"])) == 1


class TestAuxProposals:
    def test_pending_refreshes_decided_is_left_alone(self, tmp_path):
        aux = AuxStore(str(tmp_path / "aux.db"))
        r1 = aux.upsert_proposal("p1", "u", "merge_duplicates", ["a", "b"], "ha,hb",
                                 {"x": 1}, {"op": "supersede"}, "s")
        r2 = aux.upsert_proposal("p1", "u", "merge_duplicates", ["a", "b"], "ha,hb",
                                 {"x": 2}, {"op": "supersede"}, "s")
        assert r1["new"] and not r2["new"]
        assert aux.get_proposal("p1")["evidence"] == {"x": 2}
        aux.set_proposal("p1", status="rejected")
        aux.upsert_proposal("p1", "u", "merge_duplicates", ["a", "b"], "ha,hb", {"x": 3},
                            {"op": "supersede"}, "s")
        assert aux.get_proposal("p1")["status"] == "rejected"
        assert aux.get_proposal("p1")["evidence"] == {"x": 2}

    def test_a_proposal_blocked_by_validity_alone_reopens(self, tmp_path):
        from mem0_aux import APART_IN_TIME, DUPLICATE_VALIDITY_MISMATCH
        aux = AuxStore(str(tmp_path / "aux.db"))

        def found_again(kind, status, note=None):
            pid = f"{kind}-{status}-{bool(note)}"
            args = (pid, "u", kind, ["a", "b"], "ha,hb", {}, {"op": "supersede"}, "s")
            aux.upsert_proposal(*args)
            aux.set_proposal(pid, status=status, decision_note=note)
            aux.upsert_proposal(*args)
            return aux.get_proposal(pid)["status"]
        for kind, note in (("merge_duplicates", DUPLICATE_VALIDITY_MISMATCH),
                           ("resolve_conflict", APART_IN_TIME),
                           ("merge_preferences", APART_IN_TIME)):
            assert found_again(kind, "stale", note) == "pending", kind
            assert found_again(kind, "stale") == "stale", kind             # something else changed
            assert found_again(kind, "rejected", note) == "rejected", kind      # a human decided

    def test_oplog_roundtrip(self, tmp_path):
        aux = AuxStore(str(tmp_path / "aux.db"))
        aux.add_oplog("p1", "apply", {"a": {"status": None}}, {"a": {"status": "superseded"}})
        log = aux.oplog("p1")
        assert log[0]["before"] == {"a": {"status": None}}


class TestAuxRelations:
    def test_relation_dedup_and_evidence_remap(self, tmp_path):
        aux = AuxStore(str(tmp_path / "aux.db"))
        s, o = aux.entity("u", "A", "a"), aux.entity("u", "B", "b")
        r1 = aux.add_relation("u", s, "uses", o, "", "", [("m1", "h1")])
        r2 = aux.add_relation("u", s, "uses", o, "", "", [("m2", "h2")])
        assert r1["created"] and not r2["created"] and r1["id"] == r2["id"]
        ev = aux.relations("u")[0]["evidence"]
        assert sorted(ev) == [("m1", "h1"), ("m2", "h2")]
        assert aux.remap_memory("m1", "m1b", "h1") == 1
        assert aux.remap_memory("m2", "m2b", "other-hash") == 0      # different text: no
        assert sorted(m for m, _ in aux.relations("u")[0]["evidence"]) == ["m1b", "m2"]
        assert aux.remove_relation("x", r1["id"]) == "not_found"
        assert aux.remove_relation("u", r1["id"]) == "removed"
        assert aux.relations("u") == []


class TestAuxSafety:
    def test_corrupt_file_degrades_without_touching_it(self, tmp_path):
        path = tmp_path / "aux.db"
        path.write_bytes(b"this is not a sqlite database" * 100)
        before = path.read_bytes()
        aux, err = open_aux(str(path))
        assert aux is None and err
        assert path.read_bytes() == before

    def test_newer_schema_is_refused(self, tmp_path):
        path = str(tmp_path / "aux.db")
        db = sqlite3.connect(path)
        db.execute("PRAGMA user_version=99")
        db.commit()
        db.close()
        aux, err = open_aux(path)
        assert aux is None and "newer" in err

    def test_wal_and_full_sync(self, tmp_path):
        aux = AuxStore(str(tmp_path / "aux.db"))
        assert aux.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert aux.db.execute("PRAGMA synchronous").fetchone()[0] == 2     # FULL
