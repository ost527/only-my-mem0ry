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

    def test_values_that_disagree_are_never_merged(self):
        # a merge never hides a differing value, even when a copy that names no
        # number links 30 and 60 into one group; true copies still merge
        texts = ["previews are deleted after 30 days", "previews are deleted after several days",
                 "previews are deleted after 60 days"]
        chain = [_doc(i, t) for i, t in enumerate(texts, 1)]
        assert duplicates(chain, [(0, 1, 0.98), (1, 2, 0.98)]) == []
        assert duplicates(chain, [(0, 1, 0.98)])
        copies = [_doc(1, texts[0]), _doc(2, texts[0] + "."), _doc(3, texts[0] + "!")]
        out = duplicates(copies, [(0, 1, 0.99), (1, 2, 0.99)])
        assert len(out) == 1 and len(out[0]["member_ids"]) == 3
        from mem0_consolidate import disagreeing
        assert disagreeing(texts) and not disagreeing(texts[:2]) and not disagreeing(texts[1:])

    def test_a_value_the_kept_one_leaves_out_would_be_lost(self):
        from mem0_consolidate import loses_value, named_values

        def lost(keep, other):
            return loses_value(named_values(keep), named_values(other))
        for named, left_out in (("세션은 30분 뒤에 만료된다", "세션은 얼마 뒤에 만료된다"),
                                ("백업은 월요일마다 돈다", "백업은 매주 돈다"),
                                ("백업은 월요일과 화요일에 돈다", "백업은 월요일에 돈다"),
                                ("backups run on Mondays", "backups run every week"),
                                ("the cache TTL is 30m", "the cache TTL is short")):
            assert lost(left_out, named) and not lost(named, left_out), named
        for a, b in (("세션은 30분 뒤에 만료된다", "세션은 30 분 뒤에 만료된다."),      # copies
                     ("backups run on MONDAY", "backups run on monday"),
                     ("세션은 금방 만료된다", "세션은 곧 만료된다"),                      # no value
                     ("세션은 30분 뒤에 만료된다", "세션은 60분 뒤에 만료된다"),         # another one
                     ("백업은 월요일마다 돈다", "백업은 화요일마다 돈다")):
            assert not lost(a, b) and not lost(b, a), a

    def test_a_third_preference_does_not_join_two_that_stay_apart(self):
        # m1 names a value that m3, the newest, leaves out; m2 is like both of them
        docs = [_doc(1, "사용자는 답변을 3줄 이내로 받는 것을 선호한다"),
                _doc(2, "사용자는 장황한 설명을 싫어한다"), _doc(3, "사용자는 짧은 답변을 선호한다")]
        links = [(0, 1, 0.88), (1, 2, 0.88)]
        for apart, groups in (((), [["m1", "m2", "m3"]]), ({(0, 2)}, [["m2", "m3"]])):
            out = analyze(docs, [], links, {}, kinds=["merge_preferences"], apart=apart)
            assert [sorted(p["member_ids"]) for p in out] == groups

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

    def test_only_memories_that_hold_together_supersede(self):
        # a supersede hides its older members from current recall at once, so nothing is
        # proposed when the survivor starts later, has expired, or simply comes next
        import datetime as dt
        now = dt.datetime(2026, 8, 1)
        texts = {conflicts: ("the db listens on port 5432", "the db listens on port 5433"),
                 preferences: ("the user prefers short answers", "the user wants short replies")}

        def held(start=None, end=None):
            day = [dt.datetime.fromisoformat(d) if d else None for d in (start, end)]
            return {"window": tuple(day), "shown_from":
                    max(day[0] or now, now) if not day[1] or day[1] > now else None}
        cases = [
            (held(), held(), True),
            (held("2026-01-01"), held("2026-06-01"), True),                 # both hold today
            (held("2027-01-01"), held("2027-01-01"), True),                 # and will together
            (held("2026-01-01", "2026-06-01"), held("2026-05-01", "2026-07-01"), True),
            (held("2026-01-01"), held("2027-01-01"), False),                # planned
            (held("2027-01-01"), held("2026-01-01"), False),
            (held("2026-01-01"), held("2026-05-01", "2026-07-01"), False),  # expired
            (held("2026-01-01", "2026-06-01"), held("2026-06-01"), False),  # then ... now
            (held("2027-01-01"), held("2027-06-01"), False),                # one after the other
            (held("2026-01-01", "2026-05-01"), held("2026-05-01", "2026-07-01"), False),
            (held("2027-01-01"), held("2026-01-01", "2026-07-01"), False),
        ]
        for a, b, together in cases:
            for find, args in ((conflicts, ()), (preferences, (0.86,))):
                docs = [_doc(1, texts[find][0], **a), _doc(2, texts[find][1], **b)]
                assert bool(find(docs, [(0, 1, 0.9)], *args)) == together, (find.__name__, a, b)
        # a third statement that does not hold yet leaves the two that do
        docs = [_doc(i, "the user prefers short answers" + "." * i, **w)
                for i, w in enumerate((held(), held(), held("2027-01-01")))]
        out = preferences(docs, [(0, 1, 0.9), (0, 2, 0.9), (1, 2, 0.9)], 0.86)
        assert [p["member_ids"] for p in out] == [["m0", "m1"]]

    @staticmethod
    def _until(end):
        """A memory that current recall shows today; end: the year it ends, None: never."""
        import datetime as dt
        return {"window": (dt.datetime(2026, 1, 1), end and dt.datetime(end, 1, 1)),
                "shown_from": dt.datetime(2026, 8, 1)}

    def test_a_survivor_that_ends_first_is_not_proposed(self):
        # both hold today, but once the survivor has ended the older one would be missing
        for older, newer, asked in ((None, 2027, False), (2028, 2027, False),
                                    (2027, 2027, True), (2027, 2028, True), (2027, None, True)):
            for find, text, args in ((conflicts, "the db listens on port 543{}", ()),
                                     (preferences, "the user prefers {} short answers", (0.86,))):
                docs = [_doc(1, text.format(2), **self._until(older)),
                        _doc(2, text.format(3), **self._until(newer))]
                out = find(docs, [(0, 1, 0.9)], *args)
                assert bool(out) == asked, (find.__name__, older, newer)
        # what counts is the memory that stays, not the newest one: here the pinned one
        for pinned, newer, asked in ((None, 2027, True), (2027, None, False)):
            docs = [_doc(1, "the user prefers short answers", pinned=True, **self._until(pinned)),
                    _doc(2, "the user wants short replies", **self._until(newer))]
            out = preferences(docs, [(0, 1, 0.9)], 0.86)
            assert [p["action"]["keep"] for p in out] == ["m1"] * asked, (pinned, newer)

    def test_a_preference_that_ends_first_leaves_the_others_their_proposal(self):
        def merged(ends, links=((0, 1), (0, 2), (1, 2)), pinned=None):
            docs = [_doc(i, f"the user prefers short answers {i}", pinned=i == pinned,
                         **self._until(end)) for i, end in enumerate(ends)]
            out = preferences(docs, [(i, j, 0.9) for i, j in links], 0.86)
            return {p["action"]["keep"]: p["action"]["supersede"] for p in out}
        assert merged((None, None, None)) == {"m2": ["m0", "m1"]}
        assert merged((None, 2027, None)) == {"m2": ["m0", "m1"]}
        assert merged((None, None, 2027)) == {"m1": ["m0"]}                # the newest one ends
        assert merged((None, None, 2027), pinned=2) == {"m1": ["m0"]}
        assert merged((2027, None, None), pinned=0) == {"m2": ["m1"]}      # ... or the pinned one
        # m2 takes both, though m1 alone could not have replaced m0
        assert merged((None, 2027, None), ((0, 1), (1, 2))) == {"m2": ["m0", "m1"]}
        # m3 can replace m0, but not m1, which is linked to it only through m0
        assert merged((2027, None, None, 2028), ((0, 1), (0, 3), (1, 2))) == {
            "m3": ["m0"], "m2": ["m1"]}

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
