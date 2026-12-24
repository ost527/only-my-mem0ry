#!/usr/bin/env python3
"""Run a genuine two-client only-my-mem0ry handoff in a disposable store.

The script intentionally uses two independent agent CLIs. Client A writes a new
synthetic decision; Client B runs twice in fresh sessions (empty-store control,
then independent recall). It prints a normalized view of the clients' real
machine-readable JSON event streams and writes the unmodified streams beside
the evidence manifest.
"""
import argparse
import hashlib
import json
import os
import random
import shutil
import signal
import socket
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

SERVER_NAME = "onlymy-demo"
PROJECT = "Project Kitebird"
CONTROL_PHASE = "control"
WRITE_PHASE = "write"
READ_PHASE = "read"
FORBIDDEN_SCAN_PARTS = ("/.only-my-mem0ry/", "\\.only-my-mem0ry\\")


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def cell_width(text: str) -> int:
    width = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def wrap_cells(text: str, width: int) -> list[str]:
    out: list[str] = []
    for original in text.splitlines() or [""]:
        line = original.rstrip()
        while cell_width(line) > width:
            cut = 0
            used = 0
            last_space = -1
            for i, ch in enumerate(line):
                w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
                if used + w > width:
                    break
                used += w
                cut = i + 1
                if ch == " ":
                    last_space = i + 1
            if last_space > max(1, cut - 30):
                cut = last_space
            out.append(line[:cut].rstrip())
            line = line[cut:].lstrip()
        out.append(line)
    return out


class Printer:
    def __init__(self, width: int = 96, color: bool = True):
        self.width = width
        self.color = color and sys.stdout.isatty()

    def paint(self, text: str, code: str) -> str:
        if not self.color or not code:
            return text
        return f"\x1b[{code}m{text}\x1b[0m"

    def line(self, text: str = "") -> None:
        print(text, flush=True)

    def heading(self, text: str) -> None:
        self.line()
        self.line(self.paint(text, "1;36"))

    def label(self, label: str, value: str) -> None:
        self.line(f"  {self.paint(label, '1;34')}  {value}")

    def wrapped(self, text: str, prefix: str = "", subsequent: str = "") -> None:
        first = True
        for part in wrap_cells(text, self.width - max(cell_width(prefix), cell_width(subsequent))):
            print((prefix if first else subsequent) + part, flush=True)
            first = False

    def prompt(self, text: str) -> None:
        self.line(self.paint("  prompt", "1;33"))
        for line in text.splitlines():
            self.wrapped(line, "    ", "    ")

    def tool_call(self, tool: str, args: dict) -> None:
        interesting = []
        for key in ("query", "project", "mem_type", "tags", "origin", "source", "confidence"):
            val = args.get(key)
            if val not in (None, ""):
                interesting.append(f'{key}={json.dumps(str(val), ensure_ascii=False)}')
        suffix = " " + " ".join(interesting) if interesting else ""
        self.wrapped(f"→ MCP {tool}{suffix}", self.paint("  ", ""), "    ")

    def tool_result(self, text: str, error: str = "") -> None:
        body = error or text or "(empty result)"
        lines = body.replace("\r", "").splitlines()
        if len(lines) > 6:
            lines = lines[:5] + [f"… ({len(lines) - 5} more lines in the raw event stream)"]
        for i, line in enumerate(lines):
            self.wrapped(("← " if i == 0 else "  ") + line, "  ", "    ")

    def final(self, speaker: str, text: str) -> None:
        self.line(self.paint(f"  {speaker} final", "1;32"))
        for line in text.splitlines():
            self.wrapped(line, "    ", "    ")

    def ok(self, text: str) -> None:
        self.line(self.paint(f"✓ {text}", "1;32"))

    def fail(self, text: str) -> None:
        self.line(self.paint(f"✗ {text}", "1;31"))


@dataclass
class ClientResult:
    phase: str
    client: str
    model: str
    raw_path: Path
    elapsed: float = 0.0
    returncode: int = -1
    stderr: str = ""
    session_id: str = ""
    final_texts: list[str] = field(default_factory=list)
    mcp_events: list[dict] = field(default_factory=list)
    token_usage: dict = field(default_factory=dict)
    final_chunks: list[str] = field(default_factory=list)
    pending_mcp: dict[str, dict] = field(default_factory=dict)

    @property
    def final_text(self) -> str:
        return "\n".join(self.final_texts).strip()


def run_jsonl_client(cmd: list[str], env: dict[str, str], cwd: Path, raw_path: Path,
                     result: ClientResult, printer: Printer) -> ClientResult:
    start = time.monotonic()
    with raw_path.open("w", encoding="utf-8") as raw:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            raw.write(line)
            raw.flush()
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if result.client == "gemini":
                parse_gemini_event(event, result, printer)
            else:
                parse_codex_event(event, result, printer)
        stderr = proc.stderr.read() if proc.stderr is not None else ""
        result.returncode = proc.wait()
    result.elapsed = time.monotonic() - start
    result.stderr = stderr[-4000:]
    return result


def result_text(result_obj: dict) -> str:
    if not isinstance(result_obj, dict):
        return ""
    content = result_obj.get("content") or []
    texts = []
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                texts.append(str(item.get("text") or ""))
    if texts:
        return "\n".join(texts)
    structured = result_obj.get("structured_content")
    if isinstance(structured, dict):
        return str(structured.get("result") or "")
    return ""


def parse_gemini_event(event: dict, result: ClientResult, printer: Printer) -> None:
    typ = event.get("type")
    if typ == "init":
        result.session_id = result.session_id or str(event.get("session_id") or "")
        return
    prefix = "mcp_" + SERVER_NAME + "_"
    if typ == "tool_use":
        tool = str(event.get("tool_name") or "")
        if not tool.startswith(prefix):
            return
        tool_short = tool[len(prefix):]
        args = event.get("parameters") or {}
        tool_id = str(event.get("tool_id") or "")
        pending = {
            "tool": tool_short,
            "input": args if isinstance(args, dict) else {},
            "output": "",
            "error": "",
            "status": "running",
        }
        result.pending_mcp[tool_id] = pending
        result.mcp_events.append(pending)
        printer.tool_call(tool_short, pending["input"])
        return
    if typ == "tool_result":
        tool_id = str(event.get("tool_id") or "")
        pending = result.pending_mcp.get(tool_id)
        if pending is None:
            return
        output = str(event.get("output") or "")
        error = ""
        if event.get("status") != "success":
            err = event.get("error")
            if isinstance(err, dict):
                error = str(err.get("message") or output)
            else:
                error = output or str(err or "tool error")
        pending["output"] = output
        pending["error"] = error
        pending["status"] = event.get("status")
        printer.tool_result(output, error)
        return
    if typ == "message" and event.get("role") == "assistant":
        content = str(event.get("content") or "")
        if content:
            result.final_chunks.append(content)
        return
    if typ == "result":
        aggregated = "".join(result.final_chunks).strip()
        if aggregated:
            result.final_texts = [aggregated]
            printer.final("Client B", aggregated)
        stats = event.get("stats") or {}
        if isinstance(stats, dict):
            result.token_usage = stats


def parse_codex_event(event: dict, result: ClientResult, printer: Printer) -> None:
    if event.get("type") == "thread.started":
        result.session_id = str(event.get("thread_id") or "")
        return
    if event.get("type") == "turn.completed":
        usage = event.get("usage") or {}
        if isinstance(usage, dict):
            result.token_usage = usage
        return
    if event.get("type") != "item.completed":
        return
    item = event.get("item") or {}
    typ = item.get("type")
    if typ == "mcp_tool_call" and item.get("server") == SERVER_NAME:
        tool = str(item.get("tool") or "")
        args = item.get("arguments") or {}
        output = result_text(item.get("result") or {})
        error = ""
        if isinstance(item.get("error"), dict):
            error = str(item["error"].get("message") or "")
        printer.tool_call(tool, args if isinstance(args, dict) else {})
        printer.tool_result(output, error)
        result.mcp_events.append({
            "tool": tool,
            "input": args,
            "output": output,
            "error": error,
            "status": item.get("status"),
        })
    elif typ == "agent_message":
        text = str(item.get("text") or "").strip()
        if not text:
            return
        if item.get("phase") == "final_answer":
            result.final_texts.append(text)
            printer.final("Client A", text)
        else:
            printer.wrapped("A note: " + text, "  ", "    ")


def command_version(cmd: str, args: list[str]) -> str:
    try:
        proc = subprocess.run([cmd, *args], check=False, capture_output=True, text=True, timeout=15)
        return (proc.stdout or proc.stderr).strip().splitlines()[0]
    except Exception:
        return "unknown"


def git_revision(repo: Path) -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    except Exception:
        return "unknown"


def toml_quote(value: str) -> str:
    return json.dumps(value)


def public_env(extra: dict[str, str] | None = None, home: str | None = None) -> dict[str, str]:
    keys = [
        "PATH", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "SHELL", "USER", "LOGNAME",
    ]
    env = {k: os.environ[k] for k in keys if os.environ.get(k)}
    env["HOME"] = home if home is not None else os.environ.get("HOME", str(Path.home()))
    env.setdefault("LANG", "en_US.UTF-8")
    if extra:
        env.update(extra)
    return env


def write_file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def mcp_ready(server_python: str, port: int) -> bool:
    code = (
        "import asyncio\n"
        "from fastmcp import Client\n"
        "async def main():\n"
        f" async with Client('http://127.0.0.1:{port}/mcp') as c:\n"
        "  await c.list_tools()\n"
        "asyncio.run(main())\n"
    )
    try:
        return subprocess.run(
            [server_python, "-c", code],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=12,
            check=False,
        ).returncode == 0
    except Exception:
        return False


def start_backend(args: argparse.Namespace, run_dir: Path, port: int, printer: Printer) -> subprocess.Popen:
    store = run_dir / "store"
    for rel in ("chroma", "mem0home"):
        (store / rel).mkdir(parents=True, exist_ok=True)
    env = public_env({
        "MEM0_MCP_TRANSPORT": "http",
        "MEM0_MCP_HOST": "127.0.0.1",
        "MEM0_MCP_PORT": str(port),
        "MEM0_CHROMA_PATH": str(store / "chroma"),
        "MEM0_DIR": str(store / "mem0home"),
        "MEM0_META_FILE": str(store / "memory_meta.json"),
        "MEM0_AUX_DB": str(store / "memory_aux.sqlite3"),
        "MEM0_PROJECTS_FILE": str(store / "projects.json"),
        "MEM0_CORE_FILE": str(store / "CORE_MEMORY.md"),
        "MEM0_HISTORY_DB": str(store / "mem0_history.db"),
        "MEM0_IDLE_TIMEOUT": "0",
        "MEM0_DEFAULT_USER": "demo_user",
        "MEM0_SERVER_LABEL": "com.only-my-mem0ry.demo-absent",
        "MEM0_TELEMETRY": "False",
        "HF_HUB_OFFLINE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    log_path = run_dir / "backend.log"
    log = log_path.open("w", encoding="utf-8")
    cmd = [args.server_python, str(args.repo / "server" / "mem0_mcp_server.py")]
    proc = subprocess.Popen(cmd, cwd=str(args.repo), env=env, stdout=log, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    printer.line("  starting real backend in the disposable store",)
    deadline = time.monotonic() + args.startup_timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
            raise RuntimeError(f"backend exited during startup:\n{tail}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                if mcp_ready(args.server_python, port):
                    printer.ok("backend ready (loopback only; no live store path)")
                    return proc
        except OSError:
            pass
        time.sleep(0.35)
    stop_backend(proc)
    raise RuntimeError("backend did not complete its loopback MCP startup in time")


def stop_backend(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except Exception:
        proc.terminate()
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            proc.kill()
        proc.wait(timeout=5)


def build_prompts(token: str, flag: str, decision_date: str) -> dict[str, str]:
    decision = (
        f"Project Kitebird decided that the {decision_date} release candidate uses rollout token "
        f"{token} and ships the offline-first sync planner behind feature flag {flag}; "
        "rollback means disabling the flag, never deleting local data."
    )
    control = (
        "Project Kitebird의 저장된 배포 결정을 onlymy-demo MCP 메모리 서버에서 찾아 주세요. "
        "MCP 호출의 project 필터는 정확히 \"Project Kitebird\"로 지정하세요. "
        "shell, 파일, 웹, 로컬 메모리는 사용하지 마세요. "
        "저장된 결정이 있으면 rollout token과 feature flag를 말해 주세요. "
        "없으면 추측하지 말고 저장된 결정이 없다고만 한국어 한 문장으로 답하세요."
    )
    writer = (
        "You are Client A in a clean demo. Use only the onlymy-demo MCP memory server; "
        "do not use shell, files, web, or any local memory. Store this fictional project "
        "decision verbatim as ONE memory, then reply with only the memory id and a one-sentence "
        f"confirmation. Decision text: \"{decision}\" Use mem_type=\"decision\", "
        "tags=\"project-kitebird\", origin=\"explicit\", source=\"live-demo\", confidence=\"high\"."
    )
    reader = (
        "Project Kitebird의 저장된 배포 결정을 onlymy-demo MCP 메모리 서버에서 찾아 주세요. "
        "MCP 호출의 project 필터는 정확히 \"Project Kitebird\"로 지정하세요. "
        "shell, 파일, 웹, 로컬 메모리는 사용하지 마세요. "
        "찾은 결정을 적용해 release checklist 한 줄을 한국어로 작성하고, 근거가 된 memory id와 "
        "정확한 rollout token 및 feature flag를 포함하세요. 저장된 결정이 없으면 추측하지 말고 없다고 답하세요."
    )
    return {"decision": decision, CONTROL_PHASE: control, WRITE_PHASE: writer, READ_PHASE: reader}


def configure_gemini(home: Path, workspace: Path, repo: Path, server_python: str, port: int) -> None:
    settings = {
        "mcp": {"allowed": [SERVER_NAME]},
        "mcpServers": {
            SERVER_NAME: {
                "command": server_python,
                "args": [str(repo / "server" / "mem0_proxy.py")],
                "cwd": str(workspace),
                "env": {
                    "MEM0_MCP_HOST": "127.0.0.1",
                    "MEM0_MCP_PORT": str(port),
                    "MEM0_SERVER_LABEL": "com.only-my-mem0ry.demo-absent",
                    "MEM0_IDLE_TIMEOUT": "600",
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
                "timeout": 30000,
                "trust": True,
                "includeTools": ["recall_context", "search_memories"],
            }
        },
        "security": {"environmentVariableRedaction": {"enabled": True}},
        "ui": {"theme": "ANSI"},
    }
    write_file(home / ".gemini" / "settings.json", json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
    denied_tools = [
        "run_shell_command", "glob", "grep_search", "search_file_content", "list_directory",
        "read_file", "read_many_files", "replace", "write_file", "ask_user", "write_todos",
        "activate_skill", "get_internal_docs", "enter_plan_mode", "exit_plan_mode", "update_topic",
        "google_web_search", "web_fetch", "list_mcp_resources", "read_mcp_resource", "invoke_agent",
        "complete_task", "tracker_create_task", "tracker_update_task", "tracker_get_task",
        "tracker_list_tasks", "tracker_add_dependency", "tracker_visualize",
    ]
    tool_list = ", ".join(json.dumps(tool) for tool in denied_tools)
    policy = (
        "[[rule]]\n"
        f"toolName = [{tool_list}]\n"
        'decision = "deny"\n'
        "priority = 100\n"
        'denyMessage = "This memory demo permits only the isolated onlymy-demo MCP memory tools."\n'
        "\n"
        "[[rule]]\n"
        'toolName = "*"\n'
        f'mcpName = "{SERVER_NAME}"\n'
        'decision = "allow"\n'
        "priority = 900\n"
    )
    write_file(home / ".gemini" / "policies" / "demo.toml", policy)


def gemini_result(phase: str, args: argparse.Namespace, prompt: str, run_dir: Path,
                  port: int, printer: Printer) -> ClientResult:
    workspace = run_dir / "workspace"
    home = run_dir / f"gemini-home-{phase}"
    home.mkdir(parents=True, exist_ok=True)
    configure_gemini(home, workspace, args.repo, args.server_python, port)
    raw = run_dir / f"{phase}-gemini.jsonl"
    res = ClientResult(phase=phase, client="gemini", model=args.gemini_model, raw_path=raw)
    extra = {
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "GEMINI_CLI_TRUST_WORKSPACE": "true",
    }
    for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        if os.environ.get(key):
            extra[key] = os.environ[key]
    env = public_env(home=str(home), extra=extra)
    cmd = [
        args.gemini_bin, "-m", args.gemini_model, "-p", prompt,
        "--output-format", "stream-json",
    ]
    return run_jsonl_client(cmd, env, workspace, raw, res, printer)


def codex_result(args: argparse.Namespace, prompt: str, run_dir: Path, port: int,
                 printer: Printer) -> ClientResult:
    workspace = run_dir / "workspace"
    raw = run_dir / f"{WRITE_PHASE}-codex.jsonl"
    res = ClientResult(phase=WRITE_PHASE, client="codex", model=args.codex_model, raw_path=raw)
    proxy_args = json.dumps([str(args.repo / "server" / "mem0_proxy.py")])
    env_table = (
        "{MEM0_MCP_HOST=\"127.0.0.1\",MEM0_MCP_PORT=\"" + str(port) + "\","
        "MEM0_SERVER_LABEL=\"com.only-my-mem0ry.demo-absent\",MEM0_IDLE_TIMEOUT=\"600\","
        "PYTHONDONTWRITEBYTECODE=\"1\"}"
    )
    cmd = [
        args.codex_bin, "exec", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config",
        "--ignore-rules", "--sandbox", "read-only", "--json", "-m", args.codex_model,
        "-c", 'approval_policy="never"',
        "-c", "features.shell_tool=false",
        "-c", f"mcp_servers.{SERVER_NAME}.command={toml_quote(args.server_python)}",
        "-c", f"mcp_servers.{SERVER_NAME}.args={proxy_args}",
        "-c", f"mcp_servers.{SERVER_NAME}.env={env_table}",
        "-c", f"mcp_servers.{SERVER_NAME}.default_tools_approval_mode=\"approve\"",
        prompt,
    ]
    codex_home = run_dir / "codex-home"
    codex_home.mkdir(parents=True, exist_ok=True)
    extra = {}
    if os.environ.get("CODEX_HOME"):
        extra["CODEX_HOME"] = os.environ["CODEX_HOME"]
    env = public_env(extra=extra, home=str(codex_home))
    return run_jsonl_client(cmd, env, workspace, raw, res, printer)


def require(cond: bool, message: str) -> None:
    if not cond:
        raise AssertionError(message)


def scan_raw_streams(results: dict[str, "ClientResult"]) -> None:
    forbidden = (*FORBIDDEN_SCAN_PARTS, "/Users/", "\\Users\\")
    for res in results.values():
        if not res.raw_path.exists():
            continue
        text = res.raw_path.read_text(encoding="utf-8", errors="replace")
        for part in forbidden:
            require(part not in text, f"{res.phase} raw stream contains forbidden host/path text")


def validate_result(res: ClientResult, token: str, flag: str) -> str:
    require(res.returncode == 0, f"{res.phase} client exited with {res.returncode}: {res.stderr[-500:]}")
    memory_id = ""
    if res.phase == CONTROL_PHASE:
        require(res.mcp_events, "control made no MCP call")
        combined = "\n".join(str(e.get("output") or "") for e in res.mcp_events).lower()
        require("no relevant memory" in combined or "no results" in combined,
                "control did not observe an empty/no-answer store")
        require(token not in res.final_text and flag not in res.final_text,
                "control final leaked or guessed the run detail")
    elif res.phase == WRITE_PHASE:
        adds = [e for e in res.mcp_events if e.get("tool") == "add_memory" and not e.get("error")]
        require(adds, "writer never completed add_memory")
        out = str(adds[-1].get("output") or "")
        require("Stored (id:" in out, "writer add_memory output did not confirm storage")
        require(token in out and flag in out, "writer stored output lacks the run token or flag")
        memory_id = out.split("Stored (id:", 1)[1].split(")", 1)[0].strip()
        require(len(memory_id) >= 8, "could not parse stored memory id")
    elif res.phase == READ_PHASE:
        require(res.mcp_events, "reader made no MCP call")
        outputs = "\n".join(str(e.get("output") or "") for e in res.mcp_events)
        require(token in outputs and flag in outputs, "reader MCP output lacks token/flag")
        require(token in res.final_text and flag in res.final_text,
                "reader final did not apply exact token/flag")
    return memory_id


def transcript_markdown(evidence: dict) -> str:
    lines = [
        "# two-AI memory handoff transcript",
        "",
        "This transcript is normalized from the raw JSON event streams. It is not a substitute",
        "for those streams; the SHA-256 hashes in `evidence.json` identify the exact originals.",
        "",
        f"- server snapshot: `{evidence['server_snapshot']}`",
        f"- run detail: rollout token `{evidence['token']}`, feature flag `{evidence['flag']}`",
        f"- memory id: `{evidence['memory_id']}`",
        "",
    ]
    labels = {
        CONTROL_PHASE: "1. Empty-store control — fresh Client B",
        WRITE_PHASE: "2. Write — Client A",
        READ_PHASE: "3. Independent recall — fresh Client B",
    }
    for phase in (CONTROL_PHASE, WRITE_PHASE, READ_PHASE):
        r = evidence["phases"][phase]
        lines += [f"## {labels[phase]}", "", f"Client: `{r['client']}`; model: `{r['model']}`", ""]
        lines += ["Prompt:", "", "```", evidence["prompts"][phase], "```", ""]
        lines += ["MCP events:", ""]
        for ev in r["mcp_events"]:
            lines.append(f"### `{ev['tool']}`")
            lines += ["", "Input:", "", "```json", json.dumps(ev.get("input") or {}, ensure_ascii=False, indent=2), "```", ""]
            text = ev.get("error") or ev.get("output") or ""
            lines += ["Output:", "", "```text", text, "```", ""]
        lines += ["Final response:", "", "```text", r["final_text"], "```", ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--server-python", default="")
    parser.add_argument("--codex-bin", default="codex")
    parser.add_argument("--gemini-bin", default="gemini")
    parser.add_argument("--codex-model", default="gpt-6.3-astra")
    parser.add_argument("--gemini-model", default="gemini-3-flash-preview")
    parser.add_argument("--startup-timeout", type=float, default=90)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()

    # os.path.abspath preserves the caller's /tmp spelling on macOS instead of
    # resolving it to /private/tmp; keeping one spelling avoids path canonicalization
    # mismatches in client workspaces and MCP working directories.
    args.repo = Path(os.path.abspath(args.repo))
    args.output_dir = Path(os.path.abspath(args.output_dir))
    if not args.server_python:
        candidate = args.repo / ".venv" / "bin" / "python3"
        args.server_python = str(candidate if candidate.exists() else Path(sys.executable))
    args.codex_bin = shutil.which(args.codex_bin) or args.codex_bin
    args.gemini_bin = shutil.which(args.gemini_bin) or args.gemini_bin
    if not (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")):
        raise RuntimeError(
            "Gemini CLI needs an existing GEMINI_API_KEY or GOOGLE_API_KEY in the environment; "
            "this demo never writes or prints the credential value"
        )

    run_dir = args.output_dir
    workspace = run_dir / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    port = free_port()
    rng = random.Random(args.seed or time.time_ns())
    animals = ["heron", "otter", "crane", "lynx", "badger", "sparrow"]
    flavors = ["citrus", "velvet", "ember", "meadow", "comet", "harbor"]
    token = f"{rng.choice(animals)}-{rng.choice(flavors)}-{rng.randrange(4000, 9999)}"
    flag = "KITE-" + token.split("-")[0].upper() + "-" + token.rsplit("-", 1)[1]
    decision_date = datetime.now().date().isoformat()
    prompts = build_prompts(token, flag, decision_date)

    for phase in (CONTROL_PHASE, WRITE_PHASE, READ_PHASE):
        write_file(run_dir / f"prompt-{phase}.txt", prompts[phase] + "\n")
    write_file(run_dir / "decision.txt", prompts["decision"] + "\n")

    printer = Printer()
    versions = {
        "codex_cli": command_version(args.codex_bin, ["--version"]),
        "gemini_cli": command_version(args.gemini_bin, ["--version"]),
        "server_python": command_version(args.server_python, ["--version"]),
    }
    snapshot = git_revision(args.repo)

    printer.heading("only-my-mem0ry v2 — live two-client MCP memory handoff")
    printer.label("server snapshot", snapshot[:12] + " (real server + stdio proxy)")
    printer.label("client A", f"Codex CLI · {args.codex_model} · writes in English")
    printer.label("client B", f"Gemini CLI · {args.gemini_model} · fresh Korean sessions")
    printer.label("store", "empty disposable store; live personal memory is outside this run")
    printer.label("display", "normalized from the clients' actual JSON event streams")
    printer.label("playback", "model waiting time may be compressed; content is not reordered")
    time.sleep(1.2)

    backend = start_backend(args, run_dir, port, printer)
    results: dict[str, ClientResult] = {}
    memory_id = ""
    failed = False
    try:
        printer.heading("[1/3] empty-store control · fresh Client B session")
        printer.prompt(prompts[CONTROL_PHASE])
        time.sleep(0.7)
        results[CONTROL_PHASE] = gemini_result(CONTROL_PHASE, args, prompts[CONTROL_PHASE], run_dir, port, printer)
        validate_result(results[CONTROL_PHASE], token, flag)
        printer.ok(f"control passed: MCP found no memory and Client B did not guess ({results[CONTROL_PHASE].elapsed:.1f}s)")
        time.sleep(0.9)

        printer.heading("[2/3] write · Client A stores the new decision")
        printer.prompt(prompts[WRITE_PHASE])
        time.sleep(0.7)
        results[WRITE_PHASE] = codex_result(args, prompts[WRITE_PHASE], run_dir, port, printer)
        memory_id = validate_result(results[WRITE_PHASE], token, flag)
        printer.ok(f"write verified through MCP: memory {memory_id[:13]}… ({results[WRITE_PHASE].elapsed:.1f}s)")
        time.sleep(0.9)

        printer.heading("[3/3] independent recall · fresh Client B session")
        printer.line("  Client B has no transcript, shared prompt, local file, or prior answer.")
        printer.prompt(prompts[READ_PHASE])
        time.sleep(0.7)
        results[READ_PHASE] = gemini_result(READ_PHASE, args, prompts[READ_PHASE], run_dir, port, printer)
        validate_result(results[READ_PHASE], token, flag)
        require(memory_id in results[READ_PHASE].final_text,
                "reader final did not cite the exact memory id")
        printer.ok(f"handoff verified: exact token, flag, and memory id came through MCP ({results[READ_PHASE].elapsed:.1f}s)")

        printer.heading("result")
        printer.line("  Two different agent implementations used the same isolated only-my-mem0ry store.")
        printer.line("  The bilingual decision written by Client A was retrieved and applied by Client B.")
        printer.line("  Raw event streams, prompts, hashes, and validation are saved with this recording.")
        time.sleep(1.4)
    except Exception as e:
        failed = True
        printer.fail(str(e))
        raise
    finally:
        stop_backend(backend)

    evidence = {
        "schema": 1,
        "created_at": utcnow(),
        "server_snapshot": snapshot,
        "server_entrypoint": "server/mem0_mcp_server.py",
        "proxy_entrypoint": "server/mem0_proxy.py",
        "transport": "client -> stdio mem0_proxy -> loopback streamable HTTP backend",
        "versions": versions,
        "clients": {
            "writer": {"cli": "codex", "model": args.codex_model},
            "reader": {"cli": "gemini", "model": args.gemini_model},
        },
        "token": token,
        "flag": flag,
        "memory_id": memory_id,
        "decision": prompts["decision"],
        "prompts": {p: prompts[p] for p in (CONTROL_PHASE, WRITE_PHASE, READ_PHASE)},
        "isolation": {
            "store_root": "run/store (private artifact directory)",
            "live_store_used": False,
            "codex_user_config": "ignored; ephemeral; shell tool disabled",
            "codex_auth": "HOME is disposable; existing host CODEX_HOME is passed only to the Codex CLI subprocess for its normal authentication; the value is never written to evidence",
            "gemini_homes": "run/gemini-home-control and run/gemini-home-read; retrieval-only MCP includeTools plus policy-denied local file/shell/web tools",
            "gemini_auth": "existing host GEMINI_API_KEY/GOOGLE_API_KEY environment is passed only to the Gemini CLI subprocess; the value is never written to evidence",
            "backend_env": [
                "MEM0_CHROMA_PATH", "MEM0_DIR", "MEM0_META_FILE", "MEM0_AUX_DB",
                "MEM0_PROJECTS_FILE", "MEM0_CORE_FILE", "MEM0_HISTORY_DB",
                "MEM0_TELEMETRY=False", "HF_HUB_OFFLINE=1",
            ],
        },
        "playback_disclosure": "Terminal capture of normalized real JSON events; long model waits may be compressed in playback, without reordering or substituting interactions.",
        "phases": {},
        "files": {},
    }
    scan_raw_streams(results)
    for phase, res in results.items():
        evidence["phases"][phase] = {
            "client": res.client,
            "model": res.model,
            "elapsed_seconds": round(res.elapsed, 3),
            "returncode": res.returncode,
            "session_or_thread": res.session_id,
            "final_text": res.final_text,
            "mcp_events": res.mcp_events,
            "token_usage": res.token_usage,
            "raw_file": res.raw_path.name,
        }
    for path in sorted(run_dir.glob("prompt-*.txt")) + sorted(run_dir.glob("*-*.jsonl")):
        if path.is_file():
            evidence["files"][path.name] = {"sha256": sha256_file(path), "bytes": path.stat().st_size}
    write_file(run_dir / "evidence.json", json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
    write_file(run_dir / "transcript.md", transcript_markdown(evidence))
    printer.line()
    printer.line("evidence manifest: evidence.json (private run directory)")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AssertionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
