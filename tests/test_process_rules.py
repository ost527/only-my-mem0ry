"""The backend's front door and the proxy's rules (stdlib only): who may connect, when a
running call is given up, and which tools the instructions may name. The same with real
processes is in test_shutdown_proxy.py."""
import os
import re

import pytest

SERVER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server")


# ---- instructions --------------------------------------------------------------------

def test_lean_instructions_name_no_hidden_tool():
    from mem0_instructions import INSTRUCTIONS, instructions_for
    src = open(os.path.join(SERVER, "mem0_mcp_server.py"), encoding="utf-8").read()
    hidden = re.findall(r'"(\w+)"', re.search(r"_LEAN_HIDDEN = \((.*?)\)", src, re.S).group(1))
    lean = instructions_for("lean")
    assert len(hidden) == 8 and not [t for t in hidden if t in lean]
    assert instructions_for("full") == INSTRUCTIONS and "propose_consolidation" in INSTRUCTIONS
    assert "recall_context" in lean and len(lean.splitlines()) == len(INSTRUCTIONS.splitlines()) - 1


# ---- the HTTP backend answers this machine only --------------------------------------

@pytest.mark.parametrize("host,origin,ok", [
    ("127.0.0.1:8765", None, True), ("localhost:8765", None, True), ("[::1]:8765", None, True),
    ("127.0.0.1:8765", "http://localhost:3000", True), ("evil.example:8765", None, False),
    ("127.0.0.1.evil.example", None, False), ("localhost.evil.example", None, False),
    ("127.0.0.1:8765", "http://evil.example", False), ("127.0.0.1:8765", "null", False),
    ("evil@127.0.0.1", "https://127.0.0.1@evil.example", False), ("", None, False),
    ("[::1", None, False), (None, None, False)])
def test_http_guard(host, origin, ok):
    import asyncio
    from mem0_http_guard import LoopbackOnly
    headers = [(k, v.encode()) for k, v in ((b"host", host), (b"Origin", origin)) if v is not None]
    reached, sent = [], []

    async def app(scope, receive, send):
        reached.append(1)

    async def send(message):
        sent.append(message)
    asyncio.run(LoopbackOnly(app)({"type": "http", "headers": headers}, None, send))
    assert bool(reached) is ok and (ok or sent[0]["status"] == 403)


# ---- the proxy ends a call only when its backend is certainly gone -------------------

A, B = {"boot": "a", "pid": 111}, {"boot": "b", "pid": 222}
CLOSED, SILENT = {"refused": True}, {}


@pytest.mark.parametrize("at,alive,answers,lost", [
    (A, True, [A, A, B], True),                                    # replaced
    (A, False, [A, CLOSED, CLOSED], True),                         # died
    (A, False, [CLOSED, A, CLOSED, SILENT, CLOSED, A], False),     # never closed twice running
    (A, True, [CLOSED] * 6, False),                                # port closed, still working
    (A, False, [SILENT] * 6, False),                               # paused or overloaded
    ({"boot": "a"}, False, [CLOSED] * 6, False),                   # older backend: no pid
    (None, False, [CLOSED] * 6, False), (None, True, [A, A, B], True)])
def test_when_the_proxy_gives_a_call_up(monkeypatch, at, alive, answers, lost):
    import asyncio
    import mem0_proxy
    left = list(answers)

    class Enough(Exception):
        pass

    async def identity():
        if not left:
            raise Enough
        return left.pop(0)

    def kill(pid, sig):
        assert (pid, sig) == (111, 0)
        if not alive:
            raise ProcessLookupError
    monkeypatch.setattr(mem0_proxy, "WATCH_EVERY", 0)
    monkeypatch.setattr(mem0_proxy, "LOOPBACK", True)
    monkeypatch.setattr(mem0_proxy.os, "kill", kill)
    up = object.__new__(mem0_proxy._Upstream)
    up.identity = identity
    if lost:
        asyncio.run(up.wait_until_lost({"at": at}))
        assert not left
    else:
        with pytest.raises(Enough):
            asyncio.run(up.wait_until_lost({"at": at}))


def test_proxy_uses_an_independent_upstream_session_by_default():
    import mem0_proxy
    assert not mem0_proxy._reuse_setting(None)
    assert not mem0_proxy._reuse_setting("off")
    assert mem0_proxy._reuse_setting("1")


def test_waiting_for_a_backend_retries_a_kickstart(monkeypatch):
    import asyncio
    import mem0_proxy
    answers, kicked, tick = iter((False, False, False, True)), [], [0.0]

    def clock():
        tick[0] += 1.1
        return tick[0]

    async def no_wait(_):
        return None

    monkeypatch.setattr(mem0_proxy, "_listening", lambda: next(answers))
    monkeypatch.setattr(mem0_proxy, "_kickstart", lambda: kicked.append(1))
    monkeypatch.setattr(mem0_proxy.time, "monotonic", clock)
    monkeypatch.setattr(mem0_proxy.asyncio, "sleep", no_wait)
    assert asyncio.run(mem0_proxy._wait_ready(20, restart=True))
    assert len(kicked) >= 2
