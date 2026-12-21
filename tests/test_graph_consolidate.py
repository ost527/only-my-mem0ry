"""Unit tests for entity mentions, multi-hop spreading and consolidation analyzers."""
from mem0_graph import mention_keys, mention_surfaces, spread, hubs_of
from mem0_consolidate import (
    analyze, duplicates, conflicts, preferences, expired_working, runlogs, rename_pairs,
    aliases, proposal_id, text_hash,
)

ALIASES = {"novarecall": "nova-recall", "recallmcp": "nova-recall"}


class TestMentions:
    def test_identifiers_projects_and_proper_nouns(self):
        keys = mention_keys("recall-mcp stores vectors in chroma-main; the job uses Alembic "
                            "and writes /var/log/vault-sync.log", ALIASES, {})
        assert "novarecall" in keys            # alias -> canonical project
        assert "chromamain" in keys and "alembic" in keys
        assert "varlogvaultsynclog" in keys

    def test_noise_is_skipped(self):
        keys = mention_keys("On 2026-09-03 at 03:30 hit@1 was 0.86 (v1.2)", {}, {})
        assert not keys & {"20260903", "0330", "086"}

    def test_known_entity_names_match_by_substring(self):
        assert "결제모듈" in mention_keys("새 결제 모듈을 붙였다", {}, {"결제모듈": "결제 모듈"})

    def test_display_names(self):
        s = mention_surfaces("recall-mcp uses TipTap", ALIASES, {})
        assert s["novarecall"] == "nova-recall" and s["tiptap"] == "TipTap"


class TestSpread:
    # 0: project mentions A        (bridge, relevant)
    # 1: A mentions B              (reached at hop 1)
    # 2: B mentions C              (reached at hop 2)
    # 3: project mentions X only   (irrelevant bridge)
    MENTIONS = [{"p", "a"}, {"a", "b"}, {"b", "c"}, {"p", "x"}]

    def _ent(self):
        ent = {}
        for i, es in enumerate(self.MENTIONS):
            for e in es:
                ent.setdefault(e, []).append(i)
        return ent

    def test_two_hops_scaled_by_bridge_relevance(self):
        base = {0: 1.0, 1: 0.5, 2: 0.2, 3: 0.0}
        got = spread({"p"}, self.MENTIONS, self._ent(), {0, 1, 2, 3}, base, {}, depth=2,
                     decay=0.6, gate=1.0)
        assert 1 in got and 2 in got
        assert got[1][0] > got[2][0]
        assert 3 not in got                    # its bridge had no query evidence

    def test_memory_is_not_reached_through_its_own_entities(self):
        got = spread({"p"}, self.MENTIONS, self._ent(), {0, 1, 2, 3},
                     {0: 1.0, 1: 0.0, 2: 0.0, 3: 0.0}, {}, depth=1)
        assert 0 not in got and 1 in got

    def test_invisible_memories_neither_bridge_nor_receive(self):
        got = spread({"p"}, self.MENTIONS, self._ent(), {0, 2, 3},
                     {0: 1.0, 1: 1.0, 2: 1.0, 3: 0.0}, {}, depth=2)
        assert 1 not in got and 2 not in got   # 1 hidden -> chain to 2 is broken

    def test_explicit_relation_reaches_evidence_beyond_scope(self):
        explicit = {"p": [("z", "depends_on", [5])]}
        got = spread({"p"}, self.MENTIONS + [set(), set()], self._ent(), {0}, {0: 1.0},
                     explicit, depth=1, visible_explicit={0, 5})
        assert 5 in got and "depends_on" in got[5][1]

    def test_walk_stays_bounded_on_entity_rich_notes(self):
        import random
        import time
        r = random.Random(3)
        ents = [f"e{k}" for k in range(20000)]
        weights = [1 / (k + 1) ** 0.85 for k in range(len(ents))]
        mentions = [set(r.choices(ents, weights=weights, k=r.randint(30, 90)))
                    for _ in range(1500)]
        ent = {}
        for i, es in enumerate(mentions):
            for e in es:
                ent.setdefault(e, []).append(i)
        base = {i: r.random() for i in range(len(mentions))}
        t = time.perf_counter()
        got = spread({"e30"}, mentions, ent, set(range(len(mentions))), base, {}, depth=2,
                     gate=0.6, hubs=hubs_of(ent, len(mentions)))
        assert len(got) < 400                   # unbounded: ~all 1,500
        assert time.perf_counter() - t < 0.2    # unbounded: ~0.3-0.8 s

    def test_hubs(self):
        ent = {"hub": list(range(30)), "rare": [1]}
        assert hubs_of(ent, 100) == {"hub"}


def _doc(i, text, **kw):
    d = {"id": f"m{i}", "text": text, "hash": text_hash(text), "tags": [], "type": "",
         "layer": "semantic", "explicit_layer": "", "status": "active", "pinned": False,
         "created": f"2026-0{i % 9 + 1}-01", "updated": "", "expired": False, "valid_to": None}
    d.update(kw)
    return d


class TestConsolidate:
    def test_duplicates_keep_pinned_or_newest(self):
        docs = [_doc(1, "a"), _doc(2, "a!"), _doc(3, "b", pinned=True), _doc(4, "b.")]
        out = duplicates(docs, [(0, 1, 0.99), (2, 3, 0.98)])
        keeps = {p["action"]["keep"] for p in out}
        assert keeps == {"m2", "m3"}           # newest of 1/2, pinned of 3/4

    def test_two_pinned_twins_are_left_to_a_human(self):
        docs = [_doc(1, "a", pinned=True), _doc(2, "a!", pinned=True)]
        assert duplicates(docs, [(0, 1, 0.99)]) == []

    def test_inactive_members_are_ignored(self):
        docs = [_doc(1, "a"), _doc(2, "a!", status="superseded")]
        assert duplicates(docs, [(0, 1, 0.99)]) == []

    def test_supersede_proposals_stay_within_one_scope(self):
        # the survivor keeps only its own tags: memories whose tags put them in
        # different scopes are never merged, resolved or folded into one
        def pair(texts, tags_b, **kw):
            return [_doc(1, texts[0], tags=["alpha"], **kw), _doc(2, texts[1], tags=tags_b, **kw)]
        dup = ("a", "a!")
        conf = ("the db listens on port 5432", "the db listens on port 5433")
        pref = ("사용자는 짧은 답변을 선호한다", "짧게 답하는 걸 선호한다고 다시 말했다")
        for tags_b, together in ((["Alpha"], True), (["beta"], False), (["alpha", "infra"], False)):
            assert bool(duplicates(pair(dup, tags_b), [(0, 1, 0.99)])) == together, tags_b
            assert bool(conflicts(pair(conf, tags_b), [(0, 1, 0.9)])) == together, tags_b
            assert bool(preferences(pair(pref, tags_b, type="preference"), [(0, 1, 0.9)],
                                    0.86)) == together, tags_b
        aliased = [_doc(1, "a", tags=["old-name"], scope=["new-name"]),     # the server resolves
                   _doc(2, "a!", tags=["new-name"], scope=["new-name"])]    # aliases into scope
        assert duplicates(aliased, [(0, 1, 0.99)])

    def test_conflict_newer_supersedes_older(self):
        docs = [_doc(1, "the db listens on port 5432"), _doc(5, "the db listens on port 5433")]
        out = conflicts(docs, [(0, 1, 0.9)])
        assert out and out[0]["action"] == {"op": "supersede", "keep": "m5", "supersede": ["m1"]}

    def test_repeated_preferences(self):
        docs = [_doc(1, "사용자는 짧은 답변을 선호한다", type="preference"),
                _doc(2, "짧게 답하는 걸 선호한다고 다시 말했다", type="preference"),
                _doc(3, "the build uses make")]
        out = preferences(docs, [(0, 1, 0.9), (0, 2, 0.9)], 0.86)
        assert len(out) == 1 and set(out[0]["member_ids"]) == {"m1", "m2"}

    def test_expired_working_and_runlogs(self):
        docs = [_doc(1, "temp task note", layer="working", expired=True, valid_to="x"),
                _doc(2, "2026-11-20 benchmark run results: hit@1 0.81"),
                _doc(3, "2026-11-20 we decided to use Redis", type="decision")]
        assert [p["kind"] for p in expired_working(docs)] == ["retire_expired"]
        assert [p["member_ids"] for p in runlogs(docs)] == [["m2"]]

    def test_rename_patterns(self):
        assert rename_pairs("Renamed local-recall-mcp to recall-mcp.") == [
            ("local-recall-mcp", "recall-mcp")]
        assert rename_pairs("chore: rebrand local-mem0-mcp -> only-my-mem0ry") == [
            ("local-mem0-mcp", "only-my-mem0ry")]
        assert ("recall-mcp", "nova-recall") in rename_pairs(
            "프로젝트 이름을 recall-mcp에서 nova-recall로 변경했다.")
        assert ("dockside-cms", "harbor-cms") in rename_pairs(
            "dockside-cms는 2026년 6월에 harbor-cms로 이름을 바꿨다.")
        assert ("imgtool", "pixel-forge") in rename_pairs("pixel-forge is the new name of imgtool")

    def test_alias_chain_resolves_to_final_name_and_skips_known(self):
        docs = [_doc(1, "Renamed local-recall-mcp to recall-mcp."),
                _doc(2, "프로젝트 이름을 recall-mcp에서 nova-recall로 변경했다.")]
        out = aliases(docs, {})
        assert out[0]["action"] == {"op": "add_aliases", "project": "nova-recall",
                                    "aliases": ["local-recall-mcp", "recall-mcp"]}
        assert aliases(docs, {"nova-recall": {"local-recall-mcp", "recall-mcp"}}) == []

    def test_proposal_id_is_stable_and_version_bound(self):
        a = proposal_id("k", [("m1", "h1"), ("m2", "h2")])
        assert a == proposal_id("k", [("m2", "h2"), ("m1", "h1")])
        assert a != proposal_id("k", [("m1", "h1x"), ("m2", "h2")])

    def test_analyze_kinds_filter(self):
        docs = [_doc(1, "Renamed old-a to new-a."), _doc(2, "x")]
        assert [p["kind"] for p in analyze(docs, [], [], {}, kinds=["project_alias"])] == [
            "project_alias"]
