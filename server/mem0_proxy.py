#!/usr/bin/env python3
"""
Per-client stdio proxy for the shared mem0 HTTP backend (Option 3 lifecycle).

Register THIS script (stdio) in your MCP client config instead of the HTTP URL.
The client then owns the proxy's lifetime: it spawns this proxy on launch and
kills it on close. The proxy:
  * auto-starts the shared HTTP backend via `launchctl kickstart` (if not up),
  * forwards all MCP calls to that single backend (one Chroma writer, safe for
    multiple concurrent clients),
  * keeps the backend warm with a periodic ping while this client is connected.
  * ends a call with an error when the backend that was running it is gone (a slow
    backend is waited for); the call is never sent again on its own.
When the last client closes, no proxy remains to ping, so the backend
idle-exits (MEM0_IDLE_TIMEOUT) and frees its RAM. The next client launch starts
it again. No manual menu-bar toggle required.

Env vars (all optional):
  MEM0_MCP_HOST            backend host (default: 127.0.0.1)
  MEM0_MCP_PORT            backend port (default: 8765)
  MEM0_SERVER_LABEL        launchd label to kickstart (default: com.only-my-mem0ry.server)
  MEM0_IDLE_TIMEOUT        backend idle timeout in s; sizes the keepalive (default: 600)
  MEM0_PROXY_KEEPALIVE     override keepalive interval in s (default: clamp(IDLE/3, 5, 120))
  MEM0_BACKEND_READY_TIMEOUT  seconds to wait for the backend to listen (default: 40)
  MEM0_PROXY_REUSE_SESSION    0 (default): open a fresh upstream MCP session per call so a
                           failed or oversized request cannot poison concurrent calls;
                           1: reuse one upstream session for lower latency when callers are
                           known not to overlap
  MEM0_PROXY_VALIDATE      0 (default): the proxy forwards tool results without
                           re-validating them (the backend produced them against
                           the schema and the client validates what it receives);
                           1: keep the MCP SDK's per-call validation in the proxy
"""
import os
import sys
import time
import socket
import asyncio
import subprocess
from contextvars import ContextVar

# FastMCP's start banner checks PyPI for updates on every proxy start; not wanted.
os.environ.setdefault("FASTMCP_CHECK_FOR_UPDATES", "off")

# Same dir as this script (sys.path[0]); the proxy must declare the instructions
# itself because a FastMCP proxy answers initialize without mirroring the backend's.
from mem0_instructions import instructions_for

HOST = os.environ.get("MEM0_MCP_HOST", "127.0.0.1")
PORT = int(os.environ.get("MEM0_MCP_PORT", "8765"))
BASE = f"http://{f'[{HOST}]' if ':' in HOST else HOST}:{PORT}"      # an IPv6 address
URL = f"{BASE}/mcp"
LABEL = os.environ.get("MEM0_SERVER_LABEL", "com.only-my-mem0ry.server")
IDLE_TIMEOUT = float(os.environ.get("MEM0_IDLE_TIMEOUT", "600"))
KEEPALIVE = float(os.environ.get("MEM0_PROXY_KEEPALIVE", str(max(5.0, min(IDLE_TIMEOUT / 3, 120.0)))))
READY_TIMEOUT = float(os.environ.get("MEM0_BACKEND_READY_TIMEOUT", "40"))
def _reuse_setting(value) -> bool:
    return str(value or "0").strip().lower() in ("1", "true", "yes", "on")


REUSE = _reuse_setting(os.environ.get("MEM0_PROXY_REUSE_SESSION"))
HEALTH_URL = f"{BASE}/health"
LOOPBACK = HOST in ("localhost", "::1") or HOST.startswith("127.")
WATCH_EVERY = 1.0        # seconds between looks at the backend while a call is running
LOST = ("The memory backend stopped or was restarted while this call was running, so its "
        "result is lost. If the call was a write, it may or may not have been saved: check "
        "with search_memories or get_memories before sending it again.")


def _log(msg: str) -> None:
    # stderr only -- stdout is the MCP stdio channel.
    print(f"[mem0-proxy] {msg}", file=sys.stderr, flush=True)


def _listening() -> bool:
    try:
        socket.create_connection((HOST, PORT), 0.3).close()          # IPv4 or IPv6
        return True
    except OSError:
        return False


def _kickstart() -> None:
    try:
        subprocess.run(
            ["launchctl", "kickstart", f"gui/{os.getuid()}/{LABEL}"],
            capture_output=True, timeout=10,
        )
    except Exception as e:
        _log(f"kickstart failed: {e}")


async def _wait_ready(timeout: float, restart: bool = False) -> bool:
    t0, next_restart = time.monotonic(), 0.0
    while time.monotonic() - t0 < timeout:
        if _listening():
            return True
        if restart and time.monotonic() >= next_restart:
            _kickstart()          # the previous try may have raced a still-exiting process
            next_restart = time.monotonic() + 2.0
        await asyncio.sleep(0.5)
    return _listening()


async def _keepalive() -> None:
    from fastmcp import Client

    async def touch():
        async with Client(URL) as c:
            # tools/list goes through server middleware -> refreshes the
            # backend's idle timer (a bare MCP ping may bypass middleware).
            await c.list_tools()

    while True:
        await asyncio.sleep(KEEPALIVE)
        try:
            # bounded: a ping cut off by a dying backend must not end the keepalive
            await asyncio.wait_for(touch(), timeout=30)
        except Exception as e:
            _log(f"keepalive failed ({e or type(e).__name__}); re-kickstarting backend")
            _kickstart()


# {"at": the /health identity of the backend that runs the current call}
_CALL: ContextVar = ContextVar("mem0_proxy_call", default=None)


class _Upstream:
    """Client factory for the proxy. Opening an MCP session (initialize + the call +
    teardown) cost ~30 ms per call on top of the tool itself, so the proxy keeps one
    session open and reuses it. Before each call it reads the backend's boot id
    (GET /health, ~1 ms): a different id means the backend restarted, so the old
    session is dropped and a new one opened BEFORE the call is sent -- a call is
    never retried, so a write can never be applied twice. A backend without
    /health (older version) gets a fresh session per call, as before."""

    def __init__(self):
        from fastmcp import Client
        self._client_cls = Client

        class Fresh(Client):
            """One session per call. Identified again once connected, like the kept one:
            the backend may have been replaced since the first look."""
            async def __aenter__(this):
                out = await super().__aenter__()
                await self._boot_id()
                return out
        self._fresh_cls = Fresh
        self.client, self.boot, self.http = None, None, None
        self.lock = asyncio.Lock()

    async def identity(self) -> dict:
        """The backend's /health answer; {} when it has none (older version, timeout),
        {"refused": True} when nothing listens on the port."""
        import httpx
        if self.http is None:
            self.http = httpx.AsyncClient(timeout=2.0)
        try:
            r = await self.http.get(HEALTH_URL)
            h = r.json() if r.status_code == 200 else None
            return h if isinstance(h, dict) and h.get("boot") else {}
        except httpx.ConnectError:
            return {"refused": True}
        except Exception:
            return {}

    async def _boot_id(self) -> "str | None":
        h = await self.identity()
        call = _CALL.get()
        if call is not None and h.get("boot"):
            call["at"] = h
        return h.get("boot")

    async def wait_until_lost(self, call: dict) -> None:
        """Returns once the backend running `call` is certainly gone: another boot id
        answers, or the port is closed AND its process no longer exists. Slow, stopped
        or still draining backends are none of these, so their calls keep waiting."""
        refused = 0
        while True:
            await asyncio.sleep(WATCH_EVERY)
            now, at = await self.identity(), call["at"]
            if now.get("boot"):
                refused = 0
                if at is None:
                    call["at"] = now
                elif now["boot"] != at["boot"]:
                    return
                continue
            refused = refused + 1 if now.get("refused") else 0
            if refused < 2 or not LOOPBACK or not isinstance((at or {}).get("pid"), int):
                continue
            try:
                os.kill(at["pid"], 0)
            except ProcessLookupError:
                return
            except OSError:
                pass

    async def _drop(self):
        c, self.client, self.boot = self.client, None, None
        if c is not None:
            try:
                await asyncio.wait_for(c.__aexit__(None, None, None), timeout=3)
            except Exception:
                pass

    async def __call__(self):
        boot = await self._boot_id()
        if not REUSE:
            return self._fresh_cls(URL)
        async with self.lock:
            if boot is None:
                await self._drop()
                return self._client_cls(URL)          # fresh session per call
            if self.client is not None and (boot != self.boot or not self.client.is_connected()):
                await self._drop()
            if self.client is None:
                c = self._client_cls(URL)
                await c.__aenter__()                   # held open; calls nest on it
                # identified again: the backend may have been replaced meanwhile
                self.client, self.boot = c, await self._boot_id() or boot
            return self.client


def _skip_upstream_validation() -> None:
    """The MCP SDK client validates every structured result against the tool's
    output schema with jsonschema.validate(), which re-checks the schema itself
    each time (~35 ms per recall_context call here), and on a fresh session first
    calls list_tools just to fetch that schema. In this relay that work is
    redundant: the backend built the result against the schema and the real
    client validates what it gets (the schema is forwarded unchanged)."""
    if os.environ.get("MEM0_PROXY_VALIDATE", "0").strip().lower() in ("1", "true", "yes"):
        return
    try:
        from mcp.client.session import ClientSession
    except Exception:
        return
    if hasattr(ClientSession, "_validate_tool_result"):
        async def _no_validation(self, name, result):
            return None
        ClientSession._validate_tool_result = _no_validation


async def main() -> None:
    import anyio
    from fastmcp.exceptions import ToolError
    from fastmcp.server.middleware import Middleware
    from fastmcp.server.providers.proxy import FastMCPProxy
    _skip_upstream_validation()

    class _EnsureBackend(Middleware):
        """Before forwarding any request, make sure the backend is up; if it died
        (idle-exit / crash / manual kill), kickstart it and wait. This makes the
        proxy self-healing -- a client call never fails just because the backend
        happened to be asleep."""
        async def __call__(self, context, call_next):
            if not _listening():
                _log("backend down; kickstarting before forwarding")
                await _wait_ready(READY_TIMEOUT, restart=True)
            call = {"at": None}
            token = _CALL.set(call)

            async def watch(scope):
                await upstream.wait_until_lost(call)
                await asyncio.sleep(WATCH_EVERY)      # an answer already on its way
                call["lost"] = True
                _log("backend gone during a call; ending the call with an error")
                scope.cancel()

            with anyio.CancelScope() as scope:
                watcher = asyncio.create_task(watch(scope))
                try:
                    return await call_next(context)
                except Exception as e:
                    if call.get("lost"):
                        raise ToolError(LOST) from e
                    raise
                finally:
                    watcher.cancel()
                    _CALL.reset(token)
            raise ToolError(LOST)

    if not _listening():
        _log(f"backend not up; kickstarting {LABEL}")
    if not await _wait_ready(READY_TIMEOUT, restart=True):
        _log(f"WARNING: backend {URL} not ready after {READY_TIMEOUT}s; serving anyway")

    # what the backend serves decides what the instructions may mention
    upstream = _Upstream()
    toolset = (await upstream.identity()).get("toolset") or \
        os.environ.get("MEM0_TOOLSET", "full").strip().lower()
    proxy = FastMCPProxy(client_factory=upstream, name="only-my-mem0ry",
                         instructions=instructions_for(toolset))
    proxy.add_middleware(_EnsureBackend())
    ka = asyncio.create_task(_keepalive())
    try:
        await proxy.run_async(transport="stdio", show_banner=False)
    finally:
        ka.cancel()
        await upstream._drop()
        if upstream.http is not None:
            await upstream.http.aclose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, EOFError):
        pass
