"""Unit tests for entity mentions, multi-hop spreading and consolidation analyzers."""
import itertools

import pytest

from mem0_graph import mention_keys, mention_surfaces, spread, hubs_of
from mem0_projects import with_aliases
from mem0_consolidate import (
    analyze, difference, duplicates, conflicts, preferences, expired_working, runlogs,
    rename_pairs, aliases, proposal_id, same_statement, text_hash,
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
        # a merge never hides a differing value, nor that only one of them names it, even
        # when a third one links 30 and 60 into one group; true copies still merge
        texts = ["previews are deleted after 30 days", "previews are deleted after several days",
                 "previews are deleted after 60 days"]
        chain = [_doc(i, t) for i, t in enumerate(texts, 1)]
        assert duplicates(chain, [(0, 1, 0.98), (1, 2, 0.98)]) == []
        assert duplicates(chain, [(0, 1, 0.98)]) == []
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
                _doc(2, "사용자는 간결한 답변을 원한다"), _doc(3, "사용자는 짧은 답변을 선호한다")]
        links = [(0, 1, 0.88), (1, 2, 0.88)]
        for apart in ((), {(0, 2)}):
            out = analyze(docs, [], links, {}, kinds=["merge_preferences"], apart=apart)
            assert [sorted(p["member_ids"]) for p in out] == [["m2", "m3"]]
        assert analyze(docs, [], links, {}, kinds=["merge_preferences"], apart={(1, 2)}) == []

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
                                     (preferences, "the user prefers short answers", (0.86,))):
                docs = [_doc(1, text.format(2), **self._until(older)),
                        _doc(2, text.format(3), **self._until(newer))]
                out = find(docs, [(0, 1, 0.9)], *args)
                assert bool(out) == asked, (find.__name__, older, newer)
        # what counts is the memory that stays, not the newest one: here the pinned one
        for pinned, newer, asked in ((None, 2027, True), (2027, None, False)):
            docs = [_doc(1, "the user prefers short answers", pinned=True, **self._until(pinned)),
                    _doc(2, "The user prefers short answers.", **self._until(newer))]
            out = preferences(docs, [(0, 1, 0.9)], 0.86)
            assert [p["action"]["keep"] for p in out] == ["m1"] * asked, (pinned, newer)

    def test_a_preference_that_ends_first_leaves_the_others_their_proposal(self):
        def merged(ends, links=((0, 1), (0, 2), (1, 2)), pinned=None):
            docs = [_doc(i, "the user prefers short answers" + "." * i, pinned=i == pinned,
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

    A_B, B_C = "Renamed ferry-api to barge-api.", "Renamed barge-api to tug-api."

    def _aliases(self, docs, configured):
        out = aliases(docs, configured)
        data = {"projects": {p: {"aliases": sorted(a)} for p, a in configured.items()}}
        for p in out:
            act = p["action"]
            data = with_aliases(data, act["project"], act["aliases"], act.get("absorb", ()))
        now = {p: set(spec["aliases"]) for p, spec in data["projects"].items()}
        assert aliases(docs, now) == []                      # nothing left to ask
        return out, now

    def test_a_project_renamed_twice_goes_under_its_last_name(self):
        both = [_doc(1, self.A_B), _doc(2, self.B_C)]
        whole = {"tug-api": {"ferry-api", "barge-api"}}
        for docs, configured in ((both, {}), (both, {"barge-api": {"ferry-api"}}),
                                 (both[1:], {"barge-api": {"ferry-api"}}),
                                 (both, {"barge-api": {"ferry-api"}, "tug-api": set()})):
            out, now = self._aliases(docs, configured)
            assert len(out) == 1 and now == whole, (configured, now)
        assert out[0]["action"]["absorb"] == ["barge-api"] and "barge-api" in out[0]["summary"]

    def test_a_new_name_that_is_an_alias_leads_to_its_project(self):
        out, now = self._aliases([_doc(1, self.A_B)], {"harbor": {"barge-api"}, "other": set()})
        assert out[0]["action"]["project"] == "harbor"
        assert now == {"harbor": {"barge-api", "ferry-api"}, "other": set()}
        out, now = self._aliases([_doc(1, self.B_C)], {"harbor": {"barge-api"}})
        assert now == {"harbor": {"barge-api", "tug-api"}}   # an alias that was renamed itself
        # the spelling that is configured is the one that is used
        out, now = self._aliases([_doc(1, "Renamed ferry-api to barge_api.")], {"barge-api": set()})
        assert now == {"barge-api": {"ferry-api"}}

    def test_a_name_taken_back_ends_the_chain(self):
        back = [_doc(1, self.A_B), _doc(2, "Renamed barge-api to ferry-api.")]
        assert self._aliases(back, {})[1] == {"ferry-api": {"barge-api"}}
        assert self._aliases(back, {"barge-api": {"ferry-api"}})[0] == []        # one project already

    def test_a_name_of_another_project_is_left_there(self):
        assert self._aliases([_doc(1, self.A_B)], {"other": {"ferry-api"}, "barge-api": set()})[0] == []

    def test_copies_marked_differently_are_not_one(self):
        def merged(a, b, kind="merge_duplicates", pin=False):
            docs = [_doc(1, "배포는 금요일에 한다", **a), _doc(2, "배포는 금요일에 한다.", **b)]
            return [p["kind"] for p in analyze(docs, [(0, 1, 0.99)], [], {})] == [kind]
        for key, one, other in (("type", "decision", "fact"), ("origin", "explicit", "inferred"),
                                ("confidence", "high", "low"),
                                ("explicit_layer", "semantic", "procedural")):
            assert not merged({key: one}, {key: other}), key
            for a, b in (({key: one}, {key: one}), ({key: one}, {}), ({}, {key: one})):
                assert merged(a, b), (key, a, b)
        # a one-off record is kept out of ordinary recall, so it does not stand in for a fact
        assert not merged({}, {"explicit_layer": "episodic", "layer": "episodic"})
        assert not merged({"type": "event", "layer": "episodic"}, {})
        # a third copy must not bring two different marks together
        docs = [_doc(1, "배포는 금요일에 한다", type="fact"), _doc(2, "배포는 금요일에 한다!"),
                _doc(3, "배포는 금요일에 한다.", type="decision")]
        p, = analyze(docs, [(0, 1, 0.99), (0, 2, 0.99), (1, 2, 0.99)], [], {})
        assert p["member_ids"] == ["m2", "m3"]

    def test_proposal_id_is_stable_and_version_bound(self):
        a = proposal_id("k", [("m1", "h1"), ("m2", "h2")])
        assert a == proposal_id("k", [("m2", "h2"), ("m1", "h1")])
        assert a != proposal_id("k", [("m1", "h1x"), ("m2", "h2")])

    def test_analyze_kinds_filter(self):
        docs = [_doc(1, "Renamed old-a to new-a."), _doc(2, "x")]
        assert [p["kind"] for p in analyze(docs, [], [], {}, kinds=["project_alias"])] == [
            "project_alias"]


def _pairs(lines):
    """Both orders of the pairs in lines of "one | other"."""
    for line in lines.strip().splitlines():
        a, b = line.strip().split(" | ")
        yield from ((a, b), (b, a))


class TestWhatMayBeCalledAMerge:
    """Two statements are the same only when they are written alike, but for the forms on a short
    list; whatever is written differently is shown to the one who decides."""
    # Spaces, marks, letter case, articles, "now", 꼭 and the style of a Korean ending.
    SAME = """
        백업은 밤에 돈다 | 백업은 밤에 돕니다.
        원격 로그수집은 30분마다 한번씩 돈다 | 원격 로그 수집은 30 분마다 한 번씩 돈다
        The API uses Redis | the api uses redis
        A backup runs every night | The backup runs every night
        We keep a log of every call | We keep the log of every call
        Staging server is in Tokyo | The staging server is in Tokyo
        The office is currently in Seoul | The office is in Seoul
        배포 전에 꼭 백업한다 | 배포 전에 백업한다
        배포는 저녁에 한다 | 배포는 저녁에 합니다
        회의록은 노션에 정리한다 | 회의록은 노션에 정리 합니다
        캐시는 매시간 비운다 | 캐시는 매시간 비움
        하윤은 아침에 운동을 한다 | 하윤은 아침에 운동을 해요
        포트를 막는다. 로그도 남긴다. | 포트를 막습니다. 로그도 남깁니다.
        이 서버가 더 크다 | 이 서버가 더 큽니다
        세션 제한은 30분이다 | 세션 제한은 30분이에요
        포트는 8080이다 | 포트는 8080임
        저장소는 창고다 | 저장소는 창고입니다
        환경 변수 이름은 API_KEY다 | 환경 변수 이름은 `API_KEY`입니다
        설정은 ~/.config/tool에 있다 | 설정은 ~/.config/tool에 있습니다.
        수수료는 10%다 | 수수료는 10 %다
        관리자만 요금제를 바꾼다 | 관리자만 요금제를 바꿉니다
        Set the flag when status == 500 | Set the flag when status==500
        Ship it to the US office! | Ship it to the US office
        The office (Seoul) is open | The office, Seoul, is open
        회의 5분전에 알린다 | 회의 5분 전에 알립니다
        토요일, 일요일에 쉰다 | 토요일·일요일에 쉰다"""
    # One preference in other words; the closed list of them is in mem0_consolidate.
    REPHRASED = """
        사용자는 존댓말을 좋아한다 | 사용자는 존댓말을 선호합니다
        The user likes dark mode | I prefer dark mode
        the user prefers short answers | the user wants concise replies
        사용자는 답변을 짧게 받는 것을 선호한다 | 사용자는 짧고 간결한 답변을 선호한다
        사용자는 짧은 답변을 선호한다 | 짧게 답하는 걸 선호한다고 다시 말했다
        회의를 오전에 잡는 것을 선호한다 | 오전 회의를 선호한다
        사용자는 커밋 메시지를 한국어로 쓰는 것을 선호한다 | 사용자는 한국어 커밋 메시지를 원한다
        For the editor the user prefers a dark theme | The user now wants the dark theme in the editor"""
    OTHER = [("결제 서버는 서울 리전에 있다", "결제 서버는 도쿄 리전에 있다", "서울 → 도쿄"),
             ("코드 리뷰는 민수가 담당한다", "코드 리뷰는 지영이 담당한다", "민수가 → 지영이"),
             ("관리 포트를 연다", "관리 포트를 막는다", "연다 → 막는다"),
             ("장애 알림은 메일과 문자로 보낸다", "장애 알림은 메일로 보낸다", "메일과 문자로 → 메일로"),
             ("펌웨어 빌드는 C++ 컴파일러로 한다", "펌웨어 빌드는 C 컴파일러로 한다", "C++ → C"),
             ("백업은 매주 월요일에 돈다", "백업은 매주 화요일에 돈다", "월요일에 → 화요일에"),
             ("The user prefers tabs over spaces", "The user prefers spaces over tabs",
              "tabs over spaces → spaces over tabs"),
             ("세션은 Redis에서 Memcached로 옮겼다", "세션은 Memcached에서 Redis로 옮겼다",
              "Redis에서 Memcached로 → Memcached에서 Redis로")]
    # A word that carries no fact of its own has made room for another one.
    INSTEAD = """
        Plan A is active | Plan B is active
        A plan is active | B plan is active
        Team A owns billing | Team C owns billing
        node-a runs the scheduler | node-b runs the scheduler
        Merge branch a and tag it | Merge branch b and tag it
        창고 A의 열쇠는 관리실에 있다 | 창고 B의 열쇠는 관리실에 있다
        A안으로 진행한다 | B안으로 진행한다
        회식은 한 달에 한 번 한다 | 회식은 한 달에 두 번 한다
        약은 한 번에 한 알 먹는다 | 약은 한 번에 두 알 먹는다
        Two guards watch two doors | Two guards watch three doors
        The user likes jazz | The user hates jazz
        The user likes jazz | The user dislikes jazz
        The user wants long reports | The user ignores long reports
        The user prefers early meetings | The user avoids early meetings
        사용자는 아침 회의를 원한다 | 사용자는 아침 회의를 거부한다
        사용자는 전화를 선호한다 | 사용자는 전화를 꺼린다
        The user likes dark mode | 사용자는 다크 모드를 싫어한다
        The key was under the mat | The key is under the mat
        The office had a printer | The office has a printer
        The office is in Seoul | The office will be in Seoul
        Guests can use the pool | Guests could use the pool
        그 방은 비어 있다 | 그 방은 비어 있었다
        캐시는 매시간 비운다 | 캐시는 매시간 비웠다
        The car is for us | The car is for them
        Send the invoice to me | Send the invoice to him
        Our lease ends in spring | Their lease ends in spring
        This printer is broken | That printer is broken
        The parcel came from us | The parcel came for us
        The gateway has caching | The gateway lacks caching
        사용자에게 존댓말을 쓴다 | 사용자는 존댓말을 쓴다
        행사는 저녁에 한다 | 행사는 저녁에 취소한다
        이 옷은 크다 | 이 옷은 큰다"""
    # Every word is still there, but two of them have changed places or parts.
    SWAPPED = """
        재고는 창고 A에서 창고 B로 옮긴다 | 재고는 창고 B에서 창고 A로 옮긴다
        창고 A는 입고, 창고 B는 출고를 맡는다 | 창고 B는 입고, 창고 A는 출고를 맡는다
        민수는 백엔드를, 지영은 프론트를 맡는다 | 지영은 백엔드를, 민수는 프론트를 맡는다
        민수가 지영에게 보고한다 | 민수에게 지영이 보고한다
        민수는 지영에게 보고한다 | 지영은 민수에게 보고한다
        민수는 지영을 돕는다 | 지영은 민수를 돕는다
        자료를 본사에서 받는다 | 자료를 본사로 받는다
        s3 버킷을 r2 버킷에 복사한다 | r2 버킷을 s3 버킷에 복사한다
        주방은 3명이고 홀은 5명이다 | 주방은 5명이고 홀은 3명이다
        월요일은 9시, 화요일은 10시에 연다 | 월요일은 10시, 화요일은 9시에 연다
        오전에는 백업을, 오후에는 배포를 한다 | 오후에는 백업을, 오전에는 배포를 한다
        The pool has 3 to 5 workers | The pool has 5 to 3 workers
        Alice trains Bob | Bob trains Alice
        Acme acquired Globex | Acme was acquired by Globex
        The user likes milk chocolate | The user likes chocolate milk
        The user wants tabs in Go and spaces in C | The user wants spaces in Go and tabs in C"""
    # A sign, an identifier, an acronym or "only" is all that differs.
    SIGNS = """
        환경 변수 이름은 API_KEY다 | 환경 변수 이름은 API_KEYS다
        설정은 ~/.config/tool에 있다 | 설정은 /.config/tool에 있다
        설정 파일은 .env다 | 설정 파일은 env다
        키 접두사는 app:이다 | 키 접두사는 app/이다
        로그 이름은 {id}.log다 | 로그 이름은 id.log다
        상태가 == 500이면 재시도한다 | 상태가 != 500이면 재시도한다
        수수료는 10%다 | 수수료는 $10다
        브랜치 이름은 feat/login이다 | 브랜치 이름은 feat-login이다
        관리자만 요금제를 바꾼다 | 관리자도 요금제를 바꾼다
        관리자만이 요금제를 바꾼다 | 관리자가 요금제를 바꾼다
        평일에만 배포한다 | 평일에 배포한다
        Redis만 캐시로 쓴다 | Redis도 캐시로 쓴다
        Set the flag when status == 500 | Set the flag when status != 500
        The key prefix is app: | The key prefix is app/
        The glob is *.log | The glob is log
        The regex is ^foo | The regex is foo$
        Push with --force | Push with -force
        The host is api.example.com | The host is apiexample.com
        Ship the parcel to the US office | Ship the parcel to our office
        The IT team owns the laptops | Its team owns the laptops
        Only admins change the plan | Admins change the plan
        IT팀이 노트북을 관리한다 | HR팀이 노트북을 관리한다"""
    # What stands right behind a number, a day or a name limits it, also without a space; a lone
    # syllable that could be a particle is a name when nothing stands before it.
    LIMITS = """
        보고서는 금요일까지 보낸다 | 보고서는 금요일부터 보낸다
        보고서는 금요일에 보낸다 | 보고서는 금요일까지 보낸다
        창구는 10시까지 연다 | 창구는 10시부터 연다
        할인은 오전까지 한다 | 할인은 오전부터 한다
        서버는 월요일에만 재시작한다 | 서버는 월요일에 재시작한다
        회의는 격주월요일에 한다 | 회의는 매주월요일에 한다
        회의 5분전에 알린다 | 회의 5분후에 알린다
        3명이상 승인한다 | 3명이하 승인한다
        30분마다 쉰다 | 30분간 쉰다
        수수료를 10% 올린다 | 수수료를 10%로 올린다
        승인자는 팀장뿐이다 | 승인자는 팀장이다
        관리자밖에 못 바꾼다 | 관리자는 못 바꾼다
        이 부장이 휴가를 승인한다 | 김 부장이 휴가를 승인한다
        재고는 가 구역에 둔다 | 재고는 라 구역에 둔다"""
    # These often mean the same, but nothing in the words tells when they do not: a question.
    ASKED = """
        배포는 금요일에 한다 | 배포는 매주 금요일에 한다
        배포는 지금 서버에서 한다 | 배포는 서버에서 한다
        회의록은 노션에 둔다 | 회의록을 노션에 둔다
        고객은 지원한다 | 고객을 지원한다
        보고서는 PDF로 받는다 | 보고서는 PDF와 엑셀로 받는다
        재시도는 3번 한다 | 재시도는 3회 한다
        회의는 10:30이다 | 회의는 10시 30분이다
        토요일과 일요일에 쉰다 | 토요일, 일요일에 쉰다
        서버는 백업을 한다 | 서버는 백업을 진행한다
        Kim이 문서를 관리한다 | 문서는 Kim이 관리한다
        The staging server is in Tokyo | The staging servers are in Tokyo
        The job cleans the logs | The job cleaned the logs
        Default branch: main | The default branch is main
        The gateway doesn't retry | The gateway does not retry
        꼭 필요하지는 않다 | 필요하지는 않다
        서버는 1 0 번이다 | 서버는 10 번이다"""

    def _asked(self, *texts, sim=0.97, **kw):
        docs = [_doc(i, t, **(kw if i == 1 else {})) for i, t in enumerate(texts, 1)]
        pairs = [(i, j, sim) for i in range(len(docs)) for j in range(i + 1, len(docs))]
        near = sim >= 0.92
        return analyze(docs, pairs if near else [], [] if near else pairs, {})

    def test_the_forms_on_the_list_are_merged(self):
        for old, new in _pairs(self.SAME):
            assert same_statement(old, new), (old, new)
            p, = self._asked(old, new)
            assert p["kind"] == "merge_duplicates" and p["action"]["keep"] == "m2", (old, new)
            assert difference(old, new) in p["summary"], (old, new)

    def test_one_preference_in_other_words(self):
        for old, new in _pairs(self.REPHRASED):
            assert not same_statement(old, new) and same_statement(old, new, preference=True)
            for sim in (0.9, 0.97):
                p, = self._asked(old, new, sim=sim)
                assert p["kind"] == "merge_preferences" and p["action"]["keep"] == "m2", (old, new)
                assert difference(old, new) in p["summary"], (old, new)      # the words are shown
        # a value the newer one does not name, and one that changed
        assert self._asked("사용자는 답변을 3줄 이내로 짧게 받는 것을 선호한다", "사용자는 간결한 답변을 선호한다",
                           sim=0.9) == []
        p, = self._asked("편집기에서는 밝은 색 테마를 선호한다", "편집기에서는 어두운 색 테마를 원한다", sim=0.9)
        assert p["kind"] == "resolve_conflict" and "밝은 → 어두운" in p["summary"]

    def test_any_other_difference_is_asked_with_the_words(self):
        for lines in (self.INSTEAD, self.SWAPPED, self.SIGNS, self.LIMITS, self.ASKED):
            for old, new in _pairs(lines):
                words = difference(old, new)
                assert " → " in words and not same_statement(old, new, preference=True), (old, new)
                p, = self._asked(old, new)
                assert p["kind"] == "resolve_conflict" and p["action"]["keep"] == "m2", (old, new)
                assert words in p["summary"] and p["evidence"]["differs"] == words, (old, new)

    def test_the_words_that_are_shown(self):
        for old, new, words in (*self.OTHER, *(
                ("Plan A is active", "Plan B is active", "A → B"),
                ("The key was under the mat", "The key is under the mat", "was → is"),
                ("The car is for us", "The car is for them", "us → them"),
                ("회식은 한 달에 한 번 한다", "회식은 한 달에 두 번 한다", "한 → 두"),
                ("사용자는 전화를 원한다", "사용자는 전화를 거부한다", "원한다 → 거부한다"),
                ("민수가 지영에게 보고한다", "민수에게 지영이 보고한다", "민수가 지영에게 → 민수에게 지영이"),
                ("상태가 == 500이면 재시도한다", "상태가 != 500이면 재시도한다", "== → !="),
                ("첨부는 5 MB까지다", "첨부는 5 GB까지다", "MB까지다 → GB까지다"),
                ("The API is in Seoul, port 80", "The API is in Tokyo, port 90",
                 "Seoul → Tokyo; 80 → 90"),
                ("The API is up", "The API is up now", "(nothing) → now"))):
            assert difference(old, new) == words, (old, new)
            docs = [_doc(n, t, type="preference") for n, t in enumerate((old, new), 1)]
            for p in analyze(docs, [(0, 1, 0.97)], [], {}):
                assert words in p["summary"], (old, new)

    def test_a_pinned_memory_replaces_a_newer_one_only_when_both_say_the_same(self):
        for old, new, _ in (*self.OTHER, ("백업은 밤에 돈다", "백업은 밤마다 돈다", "")):
            assert not [p for p in self._asked(old, new, pinned=True)
                        if p["kind"] != "resolve_conflict"], (old, new)
        # a contradiction with it is asked about, and the question says that it is pinned
        for texts in (self.OTHER[0][:2], ("세션 만료 시간은 30분이다", "세션 만료 시간은 45분이다")):
            p, = self._asked(*texts, pinned=True)
            assert p["kind"] == "resolve_conflict" and p["action"]["keep"] == "m2"
            assert p["evidence"]["pinned"] == ["m1"] and "m1 is pinned" in p["summary"]
        p, = self._asked("배포 승인은 두 사람이 한다", "배포 승인은 두 사람이 한다.", pinned=True)
        assert p["kind"] == "merge_duplicates" and p["action"]["keep"] == "m1"

    def test_every_copy_is_shown_with_its_words(self):
        copies = ["The API uses Redis", "The API now uses Redis", "the API uses Redis",
                  "API uses redis", "The API uses Redis."]
        p, = self._asked(*copies)
        assert p["action"] == {"op": "supersede", "keep": "m5", "supersede": ["m1", "m2", "m3", "m4"]}
        assert p["summary"].endswith("; differing words, replaced → kept: m2: now → (nothing) | "
                                     "m3: the → The | m4: (nothing) → The; redis → Redis")

    def test_facts_side_by_side_are_neither_merged_nor_asked(self):
        assert self._asked(*[f"{n} 서비스는 사내망에서 8080 포트를 쓴다" for n in
                             ("결제", "주문", "배송", "정산")]) == []

    def test_different_preferences_are_not_one(self):
        texts = ["사용자는 탭을 선호한다", "사용자는 다크 모드를 선호한다", "사용자는 짧은 답변을 선호한다",
                 "사용자는 창가 자리를 좋아한다", "The user prefers tea over coffee"]
        for sim in (0.9, 0.93):
            docs = [_doc(i, t, type="preference") for i, t in enumerate(texts, 1)]
            pairs = [(i, j, sim) for i in range(5) for j in range(i + 1, 5)]
            assert analyze(docs, [], pairs, {}) == []


# Words that are easily taken for one another: a line holds words of which none says what another
# one says. In "a+b" the words begin alike; "-" stands for no word at all.
_NEIGHBOURS = """
employer employee employment
wire wired wireless
seven seventy seventeen seventh
eight eighty eighteen
market marketing marketer
train training trainer trainee
account accountant accounting
contract contractor contraction
commit committee commitment
custom customs customer customized
form format formal formula former
import important importer
port portal portable porter
store storage stored storefront
user username users
invest investor investigation
hospital hospitality
universe university universal
object objective objection
percent percentage percentile
operation operator operations
week weekly weekend weekday
work worker workshop workspace
test tests tested tester testing
deploy deployed deployment deployer
Java JavaScript
Click ClickHouse
Cloud Cloudflare CloudFront CloudWatch
Mongo MongoDB
Git GitHub GitLab Gitea
Open OpenAI OpenAPI OpenSSL
Postgres PostgreSQL Postman
Type TypeScript Typesense
UserStore UserStorage UserSettings
api api-v2 api_key api.key api/key
US EU UK UAE
MB GB TB KB
Chris Christine Christina Christian Christopher
Paul Paula Pauline
Eric Erica Erik Erika
Dan Daniel Daniela Danielle
Alex Alexa Alexander Alexandra Alexis
Rob Robert Roberta Roberto Roberts
Carl Carla Carlos Carlo
Jan Jane Janet Janice
Maria Marie Mario Marion Marina
John Johnny Johnson Johnston
Will William Williams Willis
Marco Marcus Marcos Marc
Niger Nigeria
India Indiana Indianapolis
Austria Australia
York Yorkshire
Port Portland Portugal Portsmouth
Mali Malta Malawi Malaysia
Iran Iraq Ireland Iceland
George Georgia Georgetown
is was are were has had does did will can could should must may
in on at under behind near over above below
to from for by with without into onto
my your our their his her its
this that these those
and or nor but
all some most every no any
always never often rarely usually
daily weekly monthly yearly hourly
before after during until since
fast slow quick rapid
dark light dim
docker containers kubernetes
only also even about nearly almost not -
김민 김민수 김민지 김민서 김민정 김민재
수아 수지 수민 수진 수정
윤서 윤아 윤지 윤호
현아 현지 현수 현서
서울 서울역 서울대 서울시 서울숲
강남 강남역 강남구 강남구청
부산 부산역 부산항
학생 학생증 학생회 학생부
보험 보험료 보험금 보험사
고객 고객사 고객님 고객센터
회사 회사원 회사채
사무실 사무국 사무관 사무소
개발 개발자 개발팀 개발팀장 개발비
관리 관리자 관리비 관리실
전화 전화기 전화번호 전화비
자바 자바스크립트
카카오 카카오톡 카카오페이 카카오뱅크
결제 결제일 결제액 결제사
월급 월급날
운영 운영자 운영비 운영체제
주문 주문자 주문서 주문량
배송 배송비 배송지 배송사 배송일
독서 독어 독학
이십 이십오 이십육
삼십 삼십오
백 백만 백오십
3월 3개월 3주 3일 3시 3시간 3분 3초
3번 3배 3개 3명 3대 3층 3원 3%
10m 10분 10h 10s 10MB 10GB
우리 저희 그 이 저 내 네
한 두 세 네 열
모든 일부 여러 어느
매일 매주 매월 매년 격주
빠른 느린 조용한
승인된 승인할 승인한 승인하는 승인될
오면 오고 와도 와서 오지만
있다 있었다 있겠다 없다
한다 했다 하겠다 하자 해라 못한다
팀장이다 팀장이었다 팀장뿐이다 팀장까지다
이메일로 이메일과 이메일만 이메일도 이메일보다 이메일까지 이메일부터 이메일처럼 이메일이나 이메일에서 이메일의
민수가 민수에게 민수를 민수의 민수와 민수보다
더 덜 잠시 다시 아직 이미 모두 거의 먼저 나중에 대신 항상 가끔 -"""
_FRAMES = ("{}", "The {} office keeps old records", "The report is about {}", "{} pays for the lunch",
           "창고에는 {} 자료를 둔다", "새 계약의 항목은 {}", "{} 이야기가 나왔다")
_LIKED = ("The user prefers {} for this", "사용자는 {} 쪽을 선호한다", "{} 자리를 좋아한다")


@pytest.mark.parametrize("frame", _FRAMES + _LIKED)
def test_another_word_in_one_place_is_never_the_same_and_always_shown(frame):
    # no examples of sentences: every word of a line in the place of every other one
    checked, wrong = 0, []
    for line in _NEIGHBOURS.strip().splitlines():
        words = ["" if w == "-" else w for w in line.split()]
        for a, b in itertools.permutations(words, 2):
            old, new = (" ".join(frame.format(w).split()) for w in (a, b))
            shown = difference(old, new)
            docs = [_doc(n, t, type="preference") for n, t in enumerate((old, new), 1)]
            found = analyze(docs, [(0, 1, 0.97)], [], {})
            checked += 1
            if (same_statement(old, new) or same_statement(old, new, preference=True)
                    or not all((w or "(nothing)") in shown for w in (a, b))
                    or [p["kind"] for p in found] != ["resolve_conflict"]
                    or shown not in found[0]["summary"]):
                wrong.append((old, new, shown))
    assert checked > 1000 and not wrong, (len(wrong), wrong[:20])


def test_a_changed_letter_or_sign_is_always_shown():
    # whatever the comparison thinks of it: '' means the same words, letter for letter
    texts = ("The API of node-a runs on port 8080 (Seoul), not in Tokyo", "캐시는 ~/.cache/app에 10%만 둔다",
             "김 팀장이 C++ 서버를 3대 늘렸다", "李さんは東京にいる", "Привет, склад №5 открыт")
    for text in texts:
        letters = [n for n, ch in enumerate(text) if ch not in " ,.()"]
        for n in letters:
            for other in (text[:n] + text[n + 1:], text[:n] + "ㄱ" + text[n + 1:]):
                assert difference(text, other) and difference(other, text), other
                assert not same_statement(text, other), other
        assert difference(text, f" {text.replace(' ', '  ')}. ") == ""
        assert same_statement(text, text.upper())
