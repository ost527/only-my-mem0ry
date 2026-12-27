"""Processes that stop: the stdio server on SIGTERM (real server, throwaway store), and the
per-client proxy when the backend dies, is replaced or is only slow during a call (a small
fake backend, so no model is loaded)."""
import asyncio
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import time

import pytest

fastmcp = pytest.importorskip("fastmcp")

from fastmcp import Client  # noqa: E402
from fastmcp.client.transports import StdioTransport  # noqa: E402

SERVER_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server")

FAKE = '''
import asyncio, os, sys
from fastmcp import FastMCP
from starlette.responses import JSONResponse
mcp = FastMCP("fake")
boot = os.urandom(4).hex()
@mcp.custom_route("/health", methods=["GET"])
async def health(request):
    return JSONResponse({"ok": True, "boot": boot, "pid": os.getpid(), "toolset": "lean"})
@mcp.tool()
async def work(seconds: float) -> str:
    open(sys.argv[2], "a").write("x")
    await asyncio.sleep(seconds)
    return "done by " + boot
mcp.run(transport="http", stateless_http=True, host=sys.argv[3], port=int(sys.argv[1]), show_banner=False)
'''


class Backend:
    def __init__(self, tmp, host="127.0.0.1"):
        self.host = host
        self.script, self.calls = tmp / "fake.py", tmp / "calls"
        self.script.write_text(FAKE)
        self.calls.write_text("")
        with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as s:
            s.bind((host, 0))
            self.port = s.getsockname()[1]
        self.p = None
        self.start()

    def start(self):
        self.p = subprocess.Popen([sys.executable, str(self.script), str(self.port),
                                   str(self.calls), self.host], stderr=subprocess.DEVNULL)
        t0 = time.monotonic()
        while time.monotonic() - t0 < 30:
            try:
                socket.create_connection((self.host, self.port), 0.3).close()
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("fake backend did not start")

    def kill(self):
        self.p.kill()
        self.p.wait()


@pytest.fixture
def backend(tmp_path):
    b = Backend(tmp_path)
    yield b
    b.kill()


def _proxy(backend, **env):
    e = {**os.environ, "MEM0_MCP_HOST": backend.host, "MEM0_MCP_PORT": str(backend.port),
         "MEM0_SERVER_LABEL": "com.only-my-mem0ry.test-absent", "MEM0_PROXY_KEEPALIVE": "600",
         "MEM0_BACKEND_READY_TIMEOUT": "10", **env}
    return Client(StdioTransport(sys.executable, [os.path.join(SERVER_DIR, "mem0_proxy.py")], env=e))


async def _during(backend, seconds, act, **env):
    """Start work(seconds) through the proxy, run act() once it is running."""
    async with _proxy(backend, **env) as c:
        call = asyncio.create_task(c.call_tool("work", {"seconds": seconds}, timeout=40))
        t0 = time.monotonic()
        while not backend.calls.read_text() and time.monotonic() - t0 < 20:
            await asyncio.sleep(0.05)
        await asyncio.to_thread(act)
        t0 = time.monotonic()
        try:
            got = (await call).data
        except Exception as e:
            got = e
        return got, time.monotonic() - t0, c.initialize_result.instructions


@pytest.mark.parametrize("reuse", ["1", "0"])
@pytest.mark.parametrize("restart", [False, True], ids=["gone", "replaced"])
def test_a_call_ends_when_its_backend_is_gone(backend, restart, reuse):
    def act():
        backend.kill()
        if restart:
            backend.start()
    got, took, _ = asyncio.run(_during(backend, 30, act, MEM0_PROXY_REUSE_SESSION=reuse))
    assert isinstance(got, Exception) and took < 12, (got, took)
    assert "may or may not have been saved" in str(got) and "before sending it again" in str(got)
    assert backend.calls.read_text() == "x"                    # never sent again by the proxy


def test_an_ipv6_backend_is_reached(tmp_path):
    try:
        b = Backend(tmp_path, "::1")
    except OSError:
        pytest.skip("no IPv6 loopback here")

    async def call():
        async with _proxy(b, MEM0_BACKEND_READY_TIMEOUT="3") as c:
            return (await c.call_tool("work", {"seconds": 0}, timeout=20)).data
    try:
        assert asyncio.run(call()).startswith("done by")
    finally:
        b.kill()


def test_a_fresh_session_belongs_to_the_backend_it_connected_to(backend, monkeypatch):
    """MEM0_PROXY_REUSE_SESSION=0: replaced between the look at /health and the connection."""
    import mem0_proxy
    for name, value in (("BASE", f"http://127.0.0.1:{backend.port}"), ("REUSE", False),
                        ("URL", f"http://127.0.0.1:{backend.port}/mcp"),
                        ("HEALTH_URL", f"http://127.0.0.1:{backend.port}/health")):
        monkeypatch.setattr(mem0_proxy, name, value, raising=False)

    async def run():
        up, call = mem0_proxy._Upstream(), {"at": None}
        mem0_proxy._CALL.set(call)
        client = await up()
        first = call["at"]["boot"]
        await asyncio.to_thread(lambda: (backend.kill(), backend.start()))
        async with client:
            return first, call["at"]["boot"], (await up.identity())["boot"]
    first, connected, now = asyncio.run(run())
    assert first != now and connected == now


def test_a_slow_or_paused_backend_is_waited_for(backend):
    def act():
        backend.p.send_signal(signal.SIGSTOP)
        time.sleep(3.2)
        backend.p.send_signal(signal.SIGCONT)
    got, _, instructions = asyncio.run(_during(backend, 5, act))
    assert str(got).startswith("done by"), got
    # and the proxy describes the tools this backend has, not its own setting
    assert "recall_context" in instructions and "propose_consolidation" not in instructions


def test_a_call_cut_off_by_a_normal_shutdown_ends_too(backend):
    def act():
        backend.p.send_signal(signal.SIGTERM)
        backend.p.wait()
    got, took, _ = asyncio.run(_during(backend, 30, act))
    assert "may or may not have been saved" in str(got) and took < 12, (got, took)


# ---- the real server on stdio --------------------------------------------------------

@pytest.mark.parametrize("busy", [False, True], ids=["idle", "busy"])
def test_stdio_server_ends_on_sigterm(tmp_path, busy):
    for name in ("mem0", "chromadb", "sentence_transformers"):
        pytest.importorskip(name)
    env = {**os.environ, "MEM0_CHROMA_PATH": str(tmp_path / "chroma"), "MEM0_DIR": str(tmp_path),
           "MEM0_TELEMETRY": "False", "HF_HUB_OFFLINE": "1", "MEM0_MCP_TRANSPORT": "stdio",
           "MEM0_ACCESS_FLUSH_SECONDS": "3600"}
    p = subprocess.Popen([sys.executable, os.path.join(SERVER_DIR, "mem0_mcp_server.py")], env=env,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True)

    def send(method, params, rid=None):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method, "params": params,
                                  **({"id": rid} if rid else {})}) + "\n")
        p.stdin.flush()

    def answer(rid):
        while True:
            msg = json.loads(p.stdout.readline())
            if msg.get("id") == rid:
                return msg["result"]
    try:
        send("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                            "clientInfo": {"name": "t", "version": "1"}}, 1)
        answer(1)
        send("notifications/initialized", {})
        send("tools/call", {"name": "add_memory", "arguments": {"text": "The kiln is in room 4"}}, 2)
        answer(2)
        send("tools/call", {"name": "search_memories", "arguments": {"query": "kiln room"}}, 3)
        assert "room 4" in str(answer(3))
        if busy:                          # a long batch holds the store lock right now
            items = [{"text": f"Glaze {i} fires at {900 + i} degrees"} for i in range(400)]
            send("tools/call", {"name": "add_memories",
                                "arguments": {"items_json": json.dumps(items)}}, 4)
            time.sleep(1)
        t0 = time.monotonic()
        p.send_signal(signal.SIGTERM)                      # stdin stays open, as in a client
        assert p.wait(8) == -signal.SIGTERM
        assert time.monotonic() - t0 < 5
        if not busy:                      # the usage count that only lived in memory was saved
            meta = json.loads((tmp_path / "memory_meta.json").read_text())
            assert [v["count"] for v in meta["access"].values()] == [1]
    finally:
        p.kill()
        p.wait()


# ---- logs ----------------------------------------------------------------------------

def test_a_call_with_bad_arguments_does_not_log_their_values(srv, caplog):
    async def go():
        async with Client(srv.mcp) as c:
            for args in ({"tags": "SECRETTAG"}, {"text": "SECRETTEXT", "bogus": "SECRETARG"}):
                with pytest.raises(Exception, match="validation error|Missing|Unexpected"):
                    await c.call_tool("add_memory", args)
    with caplog.at_level("DEBUG"):
        for name in ("fastmcp", "FastMCP"):
            logging.getLogger(name).addHandler(caplog.handler)
        asyncio.run(go())
    assert "SECRET" not in caplog.text
