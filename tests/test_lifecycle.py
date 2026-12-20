"""Unit tests for memory layers and valid-time intervals (as_of semantics)."""
import datetime

import pytest

from mem0_lifecycle import (
    normalize_layer, effective_layer, parse_when, normalize_when, check_validity,
    query_window, interval, overlaps, valid_now, SETTABLE_LAYERS,
)
from mem0_store import load_meta, record_supersede

TZ = datetime.datetime.now().astimezone().tzinfo


def _meta():
    return load_meta("/nonexistent-on-purpose.json")


def _local(y, mo, d, h=0, mi=0):
    return datetime.datetime(y, mo, d, h, mi, tzinfo=TZ)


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
