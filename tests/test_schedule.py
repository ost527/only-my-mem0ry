"""Exercise the backend lifespan and real proposal path on the isolated srv fixture."""
import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace


def test_schedule_lifespan(srv, monkeypatch):
    called = threading.Event()
    monkeypatch.setattr(srv, "_analysis_tick", lambda period: called.set())

    async def run(enabled):
        async with srv._lifespan(None):
            if enabled:
                assert await asyncio.to_thread(called.wait, 3)
        assert called.is_set() == enabled

    monkeypatch.delenv("MEM0_CONSOLIDATE_MINUTES", raising=False)
    asyncio.run(run(False))
    for value in ("0", "-1", "invalid"):
        monkeypatch.setenv("MEM0_CONSOLIDATE_MINUTES", value)
        asyncio.run(run(False))
    monkeypatch.setenv("MEM0_CONSOLIDATE_MINUTES", "2")
    assert srv._analysis_interval() == 120
    asyncio.run(run(True))


def test_schedule_retry_race_and_restart(srv, monkeypatch):
    from mem0_aux import AuxStore
    uid = "scheduled-cleanup"
    monkeypatch.setattr(srv, "DEFAULT_USER", uid)
    text = "Temporary note for scheduled cleanup"
    srv.add_memory(text, user_id=uid, layer="working", valid_from="2020-01-01",
                   valid_to="2020-01-02")
    before = srv._load_meta()
    now = 1000
    monkeypatch.setattr(srv, "time", SimpleNamespace(time=lambda: now, monotonic=time.monotonic))
    analyze = srv._consolidation_analyze
    calls = []

    def flaky(*args):
        calls.append(now)
        if len(calls) == 1:
            raise RuntimeError("temporary error")
        return analyze(*args)

    monkeypatch.setattr(srv, "_consolidation_analyze", flaky)
    stop = threading.Event()
    monkeypatch.setattr(stop, "wait", lambda seconds: stop.set())
    srv._analysis_loop(stop, 120)
    assert srv._get_aux().last_analysis(uid) is None
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(srv._analysis_tick, [120, 120]))
    assert calls == [1000, 1000]
    reopened = AuxStore(srv.AUX_PATH)
    try:
        monkeypatch.setattr(srv, "_aux", reopened)
        now += 119
        srv._analysis_tick(120)
        assert len(calls) == 2
        now += 1
        srv._analysis_tick(120)
        assert calls[-1] == 1120
        result = srv.propose_consolidation(user_id=uid, analyze=False).structured_content
        assert result["pending"] == 1
        proposal = result["proposals"][0]
        assert proposal["kind"] == "retire_expired"
        assert srv._memory_text(proposal["member_ids"][0]) == text
        assert srv._load_meta() == before
    finally:
        reopened.close()


def test_schedule_reopens_aux_after_startup_failure(srv, tmp_path, monkeypatch):
    import pytest

    monkeypatch.setattr(srv, "_aux", None)
    monkeypatch.setattr(srv, "_aux_error", None)
    monkeypatch.setattr(srv, "DEFAULT_USER", "schedule-open-retry")
    path = tmp_path / "aux.sqlite3"
    monkeypatch.setattr(srv, "AUX_PATH", str(path))
    path.mkdir()  # SQLite cannot open a directory
    assert srv._get_aux() is None
    with pytest.raises(RuntimeError, match="aux store unavailable"):
        srv._analysis_tick(60)
    path.rmdir()
    try:
        srv._analysis_tick(60)
        assert srv._get_aux().last_analysis(srv.DEFAULT_USER) is not None
    finally:
        if srv._aux:
            srv._aux.close()


def test_as_of_only_counts_active_part_of_validity(srv):
    from mem0_lifecycle import query_window

    def at(hour):
        return query_window(f"2024-01-01T{hour:02d}:00:00")[0]

    def visible(start, end, spans, when="2024-01-01"):
        row = ("active", start, end, None, spans)
        return srv._visible_row(row, {"mode": "as_of", "window": query_window(when)})

    tomorrow = query_window("2024-01-02")[0]
    assert not visible(at(12), None, [(at(9), tomorrow)])
    assert visible(at(8), None, [(at(9), tomorrow)])
    assert not visible(None, at(9), [(at(0), at(9))])
    assert not visible(at(9), at(12), [(at(9), at(10)), (at(10), at(12))])
    assert visible(at(9), at(12), [(at(9), at(10)), (at(11), at(12))])
    assert not visible(None, None, [(at(9), at(12))], "2024-01-01T09:00:00")
    assert visible(None, None, [(at(9), at(12))], "2024-01-01T12:00:00")
    assert visible(None, None, None)
