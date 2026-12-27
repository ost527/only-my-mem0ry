"""End-to-end: real MCP over HTTP (backend subprocess) and through the real
per-client stdio proxy, on a throwaway store and a free port.

Checks that the v2 tools publish an outputSchema, that structuredContent
validates against it in a real client session (the MCP SDK validates it), that
the proxy forwards both, that old tools keep their text, that feedback survives
a backend restart (and the proxy keeps working across it), and that a second
backend on the same store refuses to start (single writer).

Never touches the real store or the launchd agent: the proxy gets a launchd
label that does not exist, so its kickstart is a harmless no-op.
Skipped when the runtime deps are missing (CI installs only pytest + ruff).
"""
import os
import sys
import json
import time
import socket
import signal
import asyncio
import subprocess

import pytest

pytest.importorskip("mem0")
pytest.importorskip("chromadb")
pytest.importorskip("sentence_transformers")
fastmcp = pytest.importorskip("fastmcp")

from fastmcp import Client  # noqa: E402
from fastmcp.client.transports import StdioTransport  # noqa: E402

SERVER_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server")
LIVE = {}            # the backend process currently serving this module's store


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _listening(port: int) -> bool:
    s = socket.socket()
    s.settimeout(0.3)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    return _backend_env(tmp_path_factory.mktemp("e2e"))


def _backend_env(tmp):
    port = _free_port()
    e = dict(os.environ)
    e.update({
        "MEM0_MCP_TRANSPORT": "http", "MEM0_MCP_HOST": "127.0.0.1", "MEM0_MCP_PORT": str(port),
        "MEM0_CHROMA_PATH": str(tmp / "chroma"), "MEM0_DIR": str(tmp / "mem0home"),
        "MEM0_TELEMETRY": "False", "HF_HUB_OFFLINE": "1", "MEM0_IDLE_TIMEOUT": "0",
        "MEM0_DEFAULT_USER": "e2e_user", "MEM0_SERVER_LABEL": "com.only-my-mem0ry.e2e-absent",
        "MEM0_BACKEND_READY_TIMEOUT": "60",
    })
    os.makedirs(e["MEM0_DIR"], exist_ok=True)
    return {"env": e, "port": port, "tmp": tmp}


def _start(env, log_name="backend.log"):
    log = open(env["tmp"] / log_name, "ab")
    p = subprocess.Popen([sys.executable, os.path.join(SERVER_DIR, "mem0_mcp_server.py")],
                         env=env["env"], stdout=log, stderr=log)
    deadline = time.time() + 120
    while time.time() < deadline:
        if _listening(env["port"]):
            return p
        if p.poll() is not None:
            raise RuntimeError((env["tmp"] / log_name).read_text(errors="replace")[-2000:])
        time.sleep(0.5)
    p.kill()
    raise RuntimeError("backend did not start")


def _stop(p):
    if p.poll() is None:
        p.send_signal(signal.SIGTERM)
        try:
            p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


@pytest.fixture(scope="module")
def backend(env):
    LIVE["p"] = _start(env)
    yield LIVE
    _stop(LIVE["p"])


def run(coro):
    return asyncio.run(coro)


def _url(env):
    return f"http://127.0.0.1:{env['port']}/mcp"


SEED = [
    ("rho-mcp embedder benchmark: multilingual-e5-small beat MiniLM on bilingual recall",
     "rho-mcp", "event"),
    ("rho-mcp switched the default embedder to multilingual-e5-small", "rho-mcp", "decision"),
] + [(f"filler {i}: theta-ui uses the {c} color theme on page {i}", "theta-ui", "")
     for i, c in enumerate(["red", "blue", "green", "gray", "teal"] * 5)]


async def _seed_and_check_http(env):
    async with Client(_url(env)) as c:
        tools = {t.name: t for t in await c.list_tools()}
        assert {"recall_context", "get_memories", "memory_feedback", "propose_consolidation",
                "review_consolidation", "add_relation", "explore_relations"} <= set(tools)
        assert tools["recall_context"].outputSchema["required"] == [
            "query", "items", "omitted", "budget", "no_answer"]
        for text, tag, mtype in SEED:
            await c.call_tool("add_memory", {"text": text, "tags": tag, "mem_type": mtype})
        await c.call_tool("project_aliases", {"project": "rho-recall", "aliases": "rho-mcp"})
        res = await c.call_tool("recall_context", {"query": "rho-recall에서 임베딩 모델은 어떤 걸 "
                                                            "비교했지?", "project": "rho-recall"})
        assert res.structured_content["items"], res
        assert res.content[0].text.startswith("🧠 Recall")
        # an old tool keeps its exact text contract
        s = await c.call_tool("search_memories", {"query": "multilingual-e5-small"})
        assert s.content[0].text.startswith("🔍 Results for 'multilingual-e5-small'")
        return res.structured_content["items"][0]["id"]


async def _via_proxy(env, expect_top):
    proxy = StdioTransport(command=sys.executable,
                           args=[os.path.join(SERVER_DIR, "mem0_proxy.py")], env=env["env"])
    async with Client(proxy) as c:
        assert "recall_context" in (c.initialize_result.instructions or "")
        tools = {t.name: t for t in await c.list_tools()}
        assert tools["recall_context"].outputSchema is not None
        res = await c.call_tool("recall_context", {"query": "rho-recall 임베딩 비교",
                                                    "project": "rho-recall"})
        assert res.structured_content["items"][0]["id"] == expect_top
        g = await c.call_tool("get_memories", {"ids": expect_top})
        assert g.structured_content["items"][0]["id"] == expect_top
        return res


def test_http_and_proxy_round_trip(env, backend):
    top = run(_seed_and_check_http(env))
    res = run(_via_proxy(env, top))
    json.dumps(res.structured_content)        # plain JSON, no client-side objects
    assert "Error in standalone SSE writer" not in (env["tmp"] / "backend.log").read_text()


async def _order(env, q="rho-recall 임베딩 비교"):
    """[(id, score)] of a recall, in rank order."""
    async with Client(_url(env)) as c:
        res = await c.call_tool("recall_context", {"query": q, "project": "rho-recall"})
        return [(it["id"], it["score"]) for it in res.structured_content["items"]]


async def _feedback(env, mid, q):
    async with Client(_url(env)) as c:
        res = await c.call_tool("memory_feedback", {"memory_id": mid, "signal": "irrelevant",
                                                     "query": q, "project": "rho-recall"})
        assert res.structured_content["ok"], res.structured_content


def test_feedback_survives_backend_restart_and_proxy_heals(env, backend):
    q = "rho-recall 임베딩 비교"
    before = dict(run(_order(env, q)))
    target = next(iter(before))
    run(_feedback(env, target, q))
    after = dict(run(_order(env, q)))
    assert after[target] < before[target]                # demoted by explicit feedback
    _stop(backend["p"])
    assert not _listening(env["port"])
    # usage stats are written in the background; a clean stop must have flushed them
    meta = json.load(open(env["tmp"] / "memory_meta.json", encoding="utf-8"))
    assert sum(int(v.get("count", 0)) for v in meta["access"].values()) > 0
    log = (env["tmp"] / "backend.log").read_text(errors="replace")
    assert "Update available" not in log and "FastMCP 3" not in log     # no banner/PyPI check
    backend["p"] = _start(env, "backend2.log")
    assert dict(run(_order(env, q))) == after            # persisted in the aux DB
    top = run(_order(env, q))[0][0]
    run(_via_proxy(env, top))                             # a fresh proxy works after restart


async def _proxy_session_across_restart(env, backend):
    proxy = StdioTransport(command=sys.executable,
                           args=[os.path.join(SERVER_DIR, "mem0_proxy.py")], env=env["env"])
    async with Client(proxy) as c:
        first = await c.call_tool("recall_context", {"query": "rho-recall 임베딩 비교",
                                                      "project": "rho-recall"})
        _stop(backend["p"])                               # backend goes away mid-session
        backend["p"] = _start(env, "backend3.log")        # ...and comes back (deploy/restart)
        again = await c.call_tool("recall_context", {"query": "rho-recall 임베딩 비교",
                                                      "project": "rho-recall"})
        return first, again


def test_open_proxy_session_survives_backend_restart(env, backend):
    first, again = run(_proxy_session_across_restart(env, backend))
    assert [i["id"] for i in again.structured_content["items"]] == [
        i["id"] for i in first.structured_content["items"]]


def test_second_backend_on_same_store_refuses(env, backend):
    live = backend["p"]
    assert live.poll() is None
    e2 = dict(env["env"])
    e2["MEM0_MCP_PORT"] = str(_free_port())
    t0 = time.time()
    p = subprocess.run([sys.executable, os.path.join(SERVER_DIR, "mem0_mcp_server.py")],
                       env=e2, capture_output=True, text=True, timeout=180)
    assert p.returncode == 1, p.stderr[-1500:]
    assert "single" in (p.stderr + p.stdout).lower() or "writer lock" in (p.stderr + p.stdout)
    assert time.time() - t0 < 120


def test_proxy_reuses_one_upstream_session_and_reopens_on_new_boot(backend, env, monkeypatch):
    import importlib
    monkeypatch.syspath_prepend(SERVER_DIR)
    monkeypatch.setenv("MEM0_MCP_PORT", str(env["port"]))
    monkeypatch.setenv("MEM0_PROXY_REUSE_SESSION", "1")
    sys.modules.pop("mem0_proxy", None)
    proxy = importlib.import_module("mem0_proxy")

    async def go():
        up = proxy._Upstream()
        first = await up()
        async with first:                          # what ProxyTool.run does per call
            await first.call_tool("project_aliases", {})
        assert await up() is first and first.is_connected()          # reused
        real = up._boot_id

        async def other_boot():
            return "a-different-boot"
        up._boot_id = other_boot                   # the backend restarted
        second = await up()
        assert second is not first and not first.is_connected()
        async with second:
            await second.call_tool("project_aliases", {})
        up._boot_id = real
        assert await real() == backend_boot()

        async def no_health():
            return None
        up._boot_id = no_health                    # older backend without /health
        fresh = await up()
        assert fresh is not second and not fresh.is_connected()     # per-call session
        await up._drop()
        await up.http.aclose()

    def backend_boot():
        import httpx
        return httpx.get(f"http://127.0.0.1:{env['port']}/health").json()["boot"]
    run(go())


def test_schedule_idle_exit_and_restart(tmp_path):
    import sqlite3

    isolated = _backend_env(tmp_path)
    settings = isolated["env"]
    db = tmp_path / "scheduled.sqlite3"
    settings.update(MEM0_AUX_DB=str(db), MEM0_CONSOLIDATE_MINUTES="0")

    async def seed():
        async with Client(_url(isolated)) as client:
            result = await client.call_tool("add_memory", {
                "text": "Expired scheduled task note", "layer": "working",
                "valid_from": "2020-01-01", "valid_to": "2020-01-02"})
            assert "id:" in result.content[0].text

    p = _start(isolated)
    try:
        run(seed())
    finally:
        _stop(p)

    settings.update(MEM0_CONSOLIDATE_MINUTES="1440", MEM0_IDLE_TIMEOUT="2")

    def scheduled_boot():
        p = _start(isolated)
        try:
            assert p.wait(timeout=45) == 0
        finally:
            _stop(p)
        conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
        try:
            proposals = conn.execute("SELECT id, kind, status FROM proposals").fetchall()
            assert len(proposals) == 1 and proposals[0][1:] == ("retire_expired", "pending")
            finished, = conn.execute("SELECT finished FROM consolidation_schedule").fetchone()
            return proposals, finished
        finally:
            conn.close()

    assert scheduled_boot() == scheduled_boot()
