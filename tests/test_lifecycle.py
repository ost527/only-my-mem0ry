"""Unit tests for memory layers and valid-time intervals (as_of semantics)."""
import datetime
import time

import pytest

from mem0_lifecycle import (
    normalize_layer, effective_layer, parse_when, normalize_when, check_validity,
    query_window, interval, overlaps, valid_now, SETTABLE_LAYERS,
    bring_back, cannot_replace, in_gap, links_of, local_day, not_current, state_mark,
)
from mem0_store import forget_supersede, load_meta, record_supersede


def _meta():
    return load_meta("/nonexistent-on-purpose.json")


def _local(y, mo, d, h=0, mi=0):
    return datetime.datetime(y, mo, d, h, mi).astimezone()      # with the offset of that day


class TestLayers:
    def test_normalize(self):
        assert normalize_layer("") == ""
        assert normalize_layer(" Episodic ") == "episodic"
        assert normalize_layer("core") is None          # pin_memory is the only way in
        assert normalize_layer("banana") is None
        assert "working" in SETTABLE_LAYERS

    def test_effective_layer_precedence(self):
        meta = _meta()
        meta["types"] = {"a": "event", "b": "instruction", "c": "decision", "d": "event"}
        meta["layers"] = {"d": "semantic"}
        meta["pinned"] = ["c"]
        assert effective_layer("a", meta) == "episodic"      # from type
        assert effective_layer("b", meta) == "procedural"
        assert effective_layer("c", meta) == "core"          # pin wins
        assert effective_layer("d", meta) == "semantic"      # explicit overrides type
        assert effective_layer("zzz", meta) == "semantic"    # old data, untyped


class TestParsing:
    def test_parse_when_date_and_datetime(self):
        dt, date_only = parse_when("2026-10-01")
        assert date_only and dt == _local(2026, 10, 1)
        dt2, date_only2 = parse_when("2026-10-01T09:30:00+00:00")
        assert not date_only2 and dt2.utcoffset() == datetime.timedelta(0)
        assert parse_when("nope") is None and parse_when("") is None

    def test_normalize_when(self):
        assert normalize_when("") == ""
        assert normalize_when("2026-10-01") == "2026-10-01"
        assert normalize_when("2026-13-01") is None

    def test_check_validity_rejects_inverted_or_empty_interval(self):
        assert check_validity("2026-10-01", "2026-09-01")
        assert check_validity("2026-10-01", "2026-10-01")
        assert check_validity("2026-10-01", "2026-10-02") is None
        assert check_validity("", "2026-10-02") is None

    def test_query_window(self):
        qs, qe = query_window("2026-10-01")
        assert qs == _local(2026, 10, 1) and qe == _local(2026, 10, 2)
        with pytest.raises(ValueError):
            query_window("yesterday")


class TestInterval:
    CREATED = {"old": "2026-04-01T00:00:00+00:00", "new": "2026-10-01T00:00:00+00:00",
               "plain": "2026-02-01T00:00:00+00:00"}

    def test_old_data_valid_from_creation_open_ended(self):
        start, end, why = interval("plain", _meta(), self.CREATED)
        assert start == parse_when(self.CREATED["plain"])[0] and end is None and why == []

    def test_superseded_ends_where_replacement_starts(self):
        meta = _meta()
        record_supersede(meta, "new", ["old"])
        start, end, why = interval("old", meta, self.CREATED)
        assert end == parse_when(self.CREATED["new"])[0] and "superseded" in why

    def test_explicit_valid_from_of_replacement_wins(self):
        meta = _meta()
        record_supersede(meta, "new", ["old"])
        meta["validity"]["new"] = {"from": "2026-09-15"}
        _, end, _ = interval("old", meta, self.CREATED)
        assert end == _local(2026, 9, 15)

    def test_explicit_valid_to_wins_over_supersede(self):
        meta = _meta()
        record_supersede(meta, "new", ["old"])
        meta["validity"]["old"] = {"to": "2026-05-01"}
        assert interval("old", meta, self.CREATED)[1] == _local(2026, 5, 1)

    def test_retired_without_timestamp_is_invalid_now_valid_before(self):
        meta = _meta()
        meta["status"]["plain"] = "retired"
        meta["status_ts"].pop("plain", None)
        assert not valid_now("plain", meta, self.CREATED)
        start, end, _ = interval("plain", meta, self.CREATED)
        assert overlaps(start, end, query_window("2026-03-01"))

    def test_working_memory_expires_after_ttl(self, monkeypatch):
        import mem0_lifecycle as L
        monkeypatch.setattr(L, "WORKING_TTL_DAYS", 7.0)
        meta = _meta()
        meta["layers"]["plain"] = "working"
        start, end, why = interval("plain", meta, self.CREATED)
        assert end - start == datetime.timedelta(days=7) and "working-ttl" in why


class TestBoundaries:
    def test_start_inclusive_end_exclusive_for_instants(self):
        start, end = _local(2026, 10, 1), _local(2026, 11, 1)
        assert overlaps(start, end, query_window(_local(2026, 10, 1).isoformat()))
        assert not overlaps(start, end, query_window(_local(2026, 11, 1).isoformat()))
        assert overlaps(start, end, query_window(
            (_local(2026, 11, 1) - datetime.timedelta(seconds=1)).isoformat()))

    def test_date_query_is_any_moment_of_that_day(self):
        start, end = _local(2026, 10, 1, 15, 0), None
        assert overlaps(start, end, query_window("2026-10-01"))     # starts mid-day
        assert not overlaps(start, end, query_window("2026-09-30"))
        # valid_to=2026-10-01 (midnight): not valid on Oct 1, valid on Sep 30
        s2, e2 = _local(2026, 9, 1), _local(2026, 10, 1)
        assert not overlaps(s2, e2, query_window("2026-10-01"))
        assert overlaps(s2, e2, query_window("2026-09-30"))

    def test_open_interval(self):
        assert overlaps(None, None, query_window("1999-01-01"))


def _days_ago(n):
    return datetime.datetime.now().astimezone() - datetime.timedelta(days=n)


class _Facts:
    """Memories stored on given days; replaced and taken up again at given times."""

    def __init__(self, **stored):
        self.meta = _meta()
        self.created = {mid: _days_ago(n).isoformat() for mid, n in stored.items()}

    def replace(self, new, old, days_ago):
        assert not cannot_replace(new, [old], self.meta, self.created)
        back = bring_back(new, self.meta, self.created)
        record_supersede(self.meta, new, [old])
        self.meta["status_ts"][old] = _days_ago(days_ago).isoformat(timespec="seconds")
        for entry in self.meta["supersedes"].values():
            for spans in (entry.get("undone") or {}).values():
                if back and new in entry["undone"] and spans[-1][1] > _days_ago(days_ago).isoformat():
                    spans[-1][1] = _days_ago(days_ago).isoformat(timespec="seconds")
        return back

    def held(self, days_ago):
        """Which ones as_of shows for that moment."""
        links, at = links_of(self.meta), _days_ago(days_ago)
        window = (at, at + datetime.timedelta(microseconds=1))
        return [mid for mid in self.created if overlaps(
            *interval(mid, self.meta, self.created, links)[:2], window)
            and not in_gap(links[1].get(mid), window)]


class TestWhenAFactHeld:
    def test_a_fact_that_had_ended_before_it_was_stored_is_found(self):
        f = _Facts(a=0)
        f.meta["validity"]["a"] = {"to": _days_ago(30).date().isoformat()}
        assert interval("a", f.meta, f.created)[0] is None            # began at an unknown time
        assert f.held(31) == f.held(400) == ["a"] and f.held(29) == []
        f.meta["validity"]["a"]["from"] = _days_ago(60).date().isoformat()     # unless it is given
        assert f.held(50) == ["a"] and f.held(70) == []

    def test_a_replacement_that_began_before_the_old_one_was_stored(self):
        f = _Facts(old=10, new=1)
        f.meta["validity"]["new"] = {"from": _days_ago(20).date().isoformat()}
        record_supersede(f.meta, "new", ["old"])
        assert f.held(25) == ["old"] and f.held(15) == f.held(5) == ["new"]

    def test_the_earlier_of_a_set_end_and_the_replacement_counts(self):
        for days, shown in ((60, ["a"]), (20, ["b"])):
            f = _Facts(a=100, b=40)
            f.meta["validity"]["a"] = {"to": _days_ago(-300).date().isoformat()}
            record_supersede(f.meta, "b", ["a"])
            assert f.held(days) == shown
        f.meta["status"]["b"], f.meta["status_ts"]["b"] = "retired", _days_ago(10).isoformat()
        f.meta["validity"]["b"] = {"to": _days_ago(-300).date().isoformat()}
        assert f.held(15) == ["b"] and f.held(5) == []

    def test_an_older_memory_that_replaces_a_newer_one(self):
        f = _Facts(old=100, new=50)
        f.replace("old", "new", days_ago=20)                 # stored first, right after all
        assert f.held(30) == ["old", "new"] and f.held(10) == ["old"]

    def test_a_decision_that_goes_back(self):
        f = _Facts(a=90, b=60)
        f.replace("b", "a", days_ago=60)
        assert f.replace("a", "b", days_ago=20) == ["b"]                    # brought back
        assert [not_current(m, f.meta, f.created) for m in "ab"] == ["", "superseded"]
        assert not f.meta["supersedes"]["b"]["replaces"]                    # the old relation is gone
        assert (f.held(80), f.held(40), f.held(10)) == (["a"], ["b"], ["a"])
        f.replace("b", "a", days_ago=5)                                     # and forth
        assert (f.held(80), f.held(40), f.held(10), f.held(1)) == (["a"], ["b"], ["a"], ["b"])
        forget_supersede(f.meta, "a")
        assert "a" not in str(f.meta["supersedes"]) and "a" not in f.meta["status"]

    def test_going_back_down_a_chain(self):
        f = _Facts(a=90, b=60, c=30)
        f.replace("b", "a", days_ago=60)
        f.replace("c", "b", days_ago=30)
        why = cannot_replace("a", ["b"], f.meta, f.created)     # c holds: a would come next to it
        assert "'c'" in why and "current" in why
        f.replace("a", "c", days_ago=10)
        assert (f.held(80), f.held(45), f.held(20), f.held(1)) == (["a"], ["b"], ["c"], ["a"])

    def test_what_does_not_hold_itself_replaces_nothing(self):
        for change, word in (({"status": "retired"}, "retired"), ({"to": -5}, "stopped being valid"),
                             ({"from": 5}, "is not valid before"), ({"status": "superseded"}, "superseded")):
            f = _Facts(old=9, new=3)
            if "status" in change:
                f.meta["status"]["new"] = change["status"]
            else:
                (key, n), = change.items()
                f.meta["validity"]["new"] = {key: _days_ago(-n).date().isoformat()}
            before = str(f.meta)
            assert word in cannot_replace("new", ["old"], f.meta, f.created) and str(f.meta) == before

    def test_one_mark_for_everything_that_does_not_hold(self):
        f = _Facts(a=9, b=3)
        assert state_mark("a", f.meta, f.created) == ""
        record_supersede(f.meta, "b", ["a"])
        assert state_mark("a", f.meta, f.created) == "⚠️SUPERSEDED by b"
        f.meta["validity"]["b"] = {"to": "2026-06-01"}
        assert state_mark("b", f.meta, f.created) == "⌛EXPIRED 2026-06-01"
        f.meta["validity"]["b"] = {"from": "2999-01-01"}
        assert state_mark("b", f.meta, f.created) == "⏳NOT VALID BEFORE 2999-01-01"

    def test_dates_are_local_days(self):
        late = _local(2026, 12, 31, 23, 30)
        assert local_day(late.astimezone(datetime.timezone.utc).isoformat()) == "2026-12-31"
        assert local_day("2026-12-31") == "2026-12-31" and local_day(None) == ""

    @pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs tzset")
    def test_a_date_has_the_offset_of_its_own_day(self, monkeypatch):
        monkeypatch.setenv("TZ", "America/New_York")
        time.tzset()
        try:
            offsets = {parse_when(day)[0].utcoffset().total_seconds() / 3600
                       for day in ("2026-01-15", "2026-07-15")}
            assert offsets == {-5, -4}
            first, end = query_window("2026-03-08")                 # clocks go forward: 23 hours
            assert end - first == datetime.timedelta(hours=23)
        finally:
            monkeypatch.undo()
            time.tzset()
