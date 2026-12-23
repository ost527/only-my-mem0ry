#!/usr/bin/env python3
"""Production-scale end-to-end benchmark through the REAL HTTP backend and the
real per-client stdio proxy (fictional data only; never touches a real store).

    build  create a synthetic store once (bench/synth_corpus.py + holdout 3):
           ~2.3k long bilingual notes, ~3 MB sidecar, project aliases
    run    copy that store, start the backend of a given server dir on a free port,
           talk to it through that version's stdio proxy, and measure: start ->
           listening -> first valid result, repeated-call p50/p95, proxy overhead,
           tool-definition and answer tokens, holdout-3 quality, concurrent clients
           with a writer, restart persistence

    .venv/bin/python bench/bench_e2e.py build --server-dir server --out /tmp/omm-e2e-store
    .venv/bin/python bench/bench_e2e.py run --server-dir /tmp/omm-base/server \
        --store /tmp/omm-e2e-store --label base --out bench/results/e2e-base.json

Network: by default the backend environment is left as a launchd agent would
have it (no HF_HUB_OFFLINE), so start-up cost includes whatever the version does
at start; --offline forces the cached-model path. The launchd label given to the
proxy does not exist, so a kickstart is a no-op.
"""
import argparse
import asyncio
import json
import os
import random
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import synth_corpus as synth  # noqa: E402
from synth_corpus import WORDS  # noqa: E402
import recall_holdout3 as h3  # noqa: E402

UID = "e2e_user"
ID_RE = re.compile(r"\[(?:id|ID): ([0-9a-fA-F-]{36})\]")
WEAK_RE = re.compile(r"\[id: ([0-9a-fA-F-]{36})\] \(weak match")     # did not clear the bar
STORED_RE = re.compile(r"Stored \(id: ([0-9a-fA-F-]{36})\)")
PY = sys.executable


def _est_tokens(text: str) -> int:
    sys.path.insert(0, os.path.join(REPO, "server"))
    from mem0_budget import estimate_tokens
    return estimate_tokens(text)


# ---------------------------------------------------------------- build
def build(args) -> None:
    store = os.path.abspath(args.out)
    if os.path.exists(store):
        sys.exit(f"{store} exists; refusing to overwrite")
    os.makedirs(os.path.join(store, "mem0home"))
    os.environ.update({
        "MEM0_CHROMA_PATH": os.path.join(store, "chroma"), "MEM0_DIR": os.path.join(store, "mem0home"),
        "MEM0_TELEMETRY": "False", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
        "MEM0_IDLE_TIMEOUT": "0", "MEM0_DEFAULT_USER": UID,
    })
    with open(os.path.join(store, "projects.json"), "w", encoding="utf-8") as f:
        json.dump({"projects": {p: {"aliases": a} for p, a in h3.PROJECTS.items()}}, f, indent=1)
    sys.path.insert(0, os.path.abspath(args.server_dir))
    import mem0_mcp_server as srv
    notes = synth.corpus(args.n) + [dict(r, history=[], access=0, status="") for r in h3.LABELED]
    key2id, t0 = {}, time.time()
    for i in range(0, len(notes), 200):
        chunk = notes[i:i + 200]
        res = srv._add_many([{"text": n["text"], "tags": ",".join(n["tags"]),
                              "mem_type": n.get("type", "")} for n in chunk], UID)
        for n, r in zip(chunk, res):
            key2id[n["key"]] = r["id"]
        print(f"  added {i + len(chunk)}/{len(notes)} ({time.time() - t0:.0f}s)", flush=True)
    rnd = random.Random(7)
    with srv._store_lock:
        meta = srv._load_meta()
        ids_by_tag = {}
        for n in notes:
            ids_by_tag.setdefault(n["tags"][0], []).append(key2id[n["key"]])
        for n in notes:
            mid = key2id[n["key"]]
            if n["history"]:
                meta["history"][mid] = [{"text": t, "ts": "2026-06-01T09:00:00", "op": "update",
                                         "user_id": UID} for t in n["history"]]
            if n["access"]:
                meta["access"][mid] = {"count": n["access"], "last": "2026-12-01"}
            meta["provenance"][mid] = {"origin": rnd.choice(["explicit", "inferred", "imported"]),
                                       "source": rnd.choice(["chat", "doc", "ticket", "runbook"])}
            meta["confidence"][mid] = rnd.choice(["low", "medium", "high"])
            if n["status"]:
                meta["status"][mid] = n["status"]
                if n["status"] == "superseded":
                    succ = rnd.choice([x for x in ids_by_tag[n["tags"][0]] if x != mid])
                    ent = meta["supersedes"].setdefault(succ, {"replaces": [], "reason": ""})
                    ent["replaces"] = sorted(set(ent.get("replaces") or []) | {mid})
        srv._save_meta(meta)
    manifest = {"uid": UID, "key2id": key2id, "notes": len(notes),
                "meta_bytes": os.path.getsize(srv.META_PATH),
                "built_with": os.path.abspath(args.server_dir), "seconds": round(time.time() - t0)}
    with open(os.path.join(store, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=1)
    print(json.dumps({k: v for k, v in manifest.items() if k != "key2id"}))


# ---------------------------------------------------------------- run helpers
def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _listening(port: int) -> bool:
    s = socket.socket()
    s.settimeout(0.2)
    try:
        s.connect(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _stats(xs) -> dict:
    xs = sorted(xs)
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "p50": round(statistics.median(xs), 1),
            "p95": round(xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))], 1),
            "mean": round(statistics.fmean(xs), 1)}


class Backend:
    def __init__(self, server_dir, env, log_path):
        self.server_dir, self.env, self.log_path, self.p = server_dir, env, log_path, None

    def start(self):
        log = open(self.log_path, "ab")
        self.t0 = time.perf_counter()
        self.p = subprocess.Popen([PY, os.path.join(self.server_dir, "mem0_mcp_server.py")],
                                  env=self.env, stdout=log, stderr=log)
        port = int(self.env["MEM0_MCP_PORT"])
        while not _listening(port):
            if self.p.poll() is not None:
                raise RuntimeError(open(self.log_path, errors="replace").read()[-3000:])
            if time.perf_counter() - self.t0 > 300:
                raise RuntimeError("backend did not listen within 300s")
            time.sleep(0.05)
        return time.perf_counter() - self.t0

    def stop(self):
        if self.p and self.p.poll() is None:
            self.p.send_signal(signal.SIGTERM)
            try:
                self.p.wait(timeout=60)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()


def _client(server_dir, env):
    from fastmcp import Client
    from fastmcp.client.transports import StdioTransport
    return Client(StdioTransport(command=PY, args=[os.path.join(server_dir, "mem0_proxy.py")],
                                 env=env))


async def _call(c, name, args):
    t = time.perf_counter()
    r = await c.call_tool(name, args)
    return r, (time.perf_counter() - t) * 1000


def _text(r) -> str:
    return "\n".join(getattr(b, "text", "") for b in (r.content or []))


def _payload_tokens(r) -> dict:
    """What a client may forward to the model: text blocks and, separately, the
    structuredContent JSON (some clients forward both)."""
    t = _text(r)
    sc = r.structured_content
    s = json.dumps(sc, ensure_ascii=False) if sc else ""
    return {"text_chars": len(t), "text_tokens_est": _est_tokens(t),
            "structured_chars": len(s), "structured_tokens_est": _est_tokens(s) if s else 0}


# ---------------------------------------------------------------- run
async def _session(args, server_dir, env, man, out):
    id2key = {v: k for k, v in man["key2id"].items()}
    q_generic = ["배포 실패 원인", "cache TTL 설정", "백업 보관 기간", "webhook signing key rotation",
                 "queue backed up incident", "대시보드 지표 확인", "rate limit per client",
                 "retry with jittered backoff", "썸네일 렌더링", "데이터베이스 마이그레이션"]
    t_proxy = time.perf_counter()
    async with _client(server_dir, env) as c:
        out["cold"]["proxy_init_s"] = round(time.perf_counter() - t_proxy, 2)
        names = {t.name for t in await c.list_tools()}
        feat = out["features"] = {"recall_context": "recall_context" in names,
                                  "get_memories": "get_memories" in names,
                                  "project_aliases": "project_aliases" in names}
        q0 = "aurora-ledger 은행 거래 대사 작업은 몇 시에 돌아?"
        if feat["recall_context"]:
            r, ms = await _call(c, "recall_context", {"query": q0, "project": "aurora-ledger"})
            valid = bool(r.structured_content and (r.structured_content.get("items")
                                                   or r.structured_content.get("no_answer") is not None))
        else:                       # older version: the first useful answer is a search
            r, ms = await _call(c, "search_memories", {"query": q0, "tags": "aurora-ledger"})
            valid = _text(r).startswith("🔍")
        out["cold"]["first_call_tool"] = "recall_context" if feat["recall_context"] else "search_memories"
        out["cold"]["first_call_ms"] = round(ms)
        out["cold"]["first_result_s_from_spawn"] = round(time.perf_counter() - out["_t_spawn"], 2)
        out["cold"]["first_result_valid"] = valid
        tools = await c.list_tools()
        facing = [{"name": t.name, "description": t.description, "inputSchema": t.inputSchema}
                  for t in tools]
        full = [dict(f, outputSchema=t.outputSchema) for f, t in zip(facing, tools)]
        out["tools"] = {"count": len(tools),
                        "model_facing_tokens_est": _est_tokens(json.dumps(facing, ensure_ascii=False)),
                        "with_output_schema_tokens_est": _est_tokens(json.dumps(full, ensure_ascii=False)),
                        "wrapped_text_tools": sum(1 for t in tools if (t.outputSchema or {}).get(
                            "x-fastmcp-wrap-result"))}
        out["_texts"]["tools_facing"] = json.dumps(facing, ensure_ascii=False)
        # warm the per-query paths once
        for q in h3.QUERIES[:4]:
            await _call(c, "search_memories", {"query": q["q"]})
        lat = {k: [] for k in ("tools/list", "trivial(project_aliases)", "get_memories(1)",
                               "search_memories", "search_memories(tags)", "recall_context(project)")}
        some_id = next(iter(man["key2id"].values()))
        for rnd in range(args.rounds):
            for q in h3.QUERIES + [{"q": g, "project": None} for g in q_generic]:
                _, ms = await _call(c, "search_memories", {"query": q["q"]})
                lat["search_memories"].append(ms)
                if q.get("project"):
                    _, ms = await _call(c, "search_memories", {"query": q["q"], "tags": q["project"]})
                    lat["search_memories(tags)"].append(ms)
                if feat["recall_context"]:
                    _, ms = await _call(c, "recall_context",
                                        {"query": q["q"], "project": q.get("project") or ""})
                    lat["recall_context(project)"].append(ms)
            for _ in range(10):
                t = time.perf_counter()
                await c.list_tools()
                lat["tools/list"].append((time.perf_counter() - t) * 1000)
                if feat["project_aliases"]:
                    _, ms = await _call(c, "project_aliases", {})
                    lat["trivial(project_aliases)"].append(ms)
                if feat["get_memories"]:
                    _, ms = await _call(c, "get_memories", {"ids": some_id})
                    lat["get_memories(1)"].append(ms)
        out["latency_ms_via_proxy"] = {k: (_stats(v) if v else "n/a") for k, v in lat.items()}
        # quality + answer sizes (holdout 3)
        rows = []
        for q in h3.QUERIES:
            exp, inv = set(q["expect"]), set(q["invalid"])
            row = {"id": q["id"], "cat": q["cat"], "split": q["split"], "recall": None}
            if feat["recall_context"]:
                r, _ = await _call(c, "recall_context",
                                   {"query": q["q"], "project": q.get("project") or ""})
                items = (r.structured_content or {}).get("items") or []
                keys = [id2key.get(it["id"], "?") for it in items]
                row["recall"] = {"keys": keys, "no_answer": (r.structured_content or {}).get("no_answer"),
                                 "weak": sum(1 for it in items if it.get("match") == "weak"),
                                 **_payload_tokens(r)}
                out["_texts"][f"recall:{q['id']}"] = _text(r)
            args_s = {"query": q["q"]}
            if q.get("project"):
                args_s["tags"] = q["project"]
            r, _ = await _call(c, "search_memories", args_s)
            keys_s = [id2key.get(i, "?") for i in ID_RE.findall(_text(r))]
            weak_s = len(WEAK_RE.findall(_text(r)))
            row["search"] = {"keys": keys_s, "no_answer": weak_s == len(keys_s), "weak": weak_s,
                             **_payload_tokens(r)}
            out["_texts"][f"search:{q['id']}"] = _text(r)
            for mode in ("recall", "search"):
                if row[mode] is None:
                    continue
                ks = row[mode]["keys"]
                row[mode]["first"] = next((i + 1 for i, k in enumerate(ks) if k in exp), None)
                row[mode]["invalid"] = [k for k in ks if k in inv]
            rows.append(row)
            await asyncio.sleep(0)
        out["quality_rows"] = rows
        for budget in ((300, 600, 1200) if feat["recall_context"] else ()):
            q = h3.QUERIES[0]
            r, _ = await _call(c, "recall_context", {"query": q["q"], "project": q["project"],
                                                     "token_budget": budget})
            out["budgets"][str(budget)] = _payload_tokens(r)
            out["_texts"][f"budget:{budget}"] = _text(r)


async def _concurrency(args, server_dir, env, out):
    marker = f"e2e-writer-{random.Random(1).randrange(10**9)}"
    lat = []

    has_recall = out["features"]["recall_context"]

    async def reader(k):
        async with _client(server_dir, env) as c:
            for i in range(args.conc_calls):
                q = h3.QUERIES[(k * 7 + i) % len(h3.QUERIES)]
                name = "recall_context" if (i % 2 and has_recall) else "search_memories"
                a = {"query": q["q"]} if name == "search_memories" else {"query": q["q"], "project": q.get("project") or ""}
                _, ms = await _call(c, name, a)
                lat.append(ms)

    written = []

    async def writer():
        async with _client(server_dir, env) as c:
            for i in range(args.writes):
                r, ms = await _call(c, "add_memory", {"text": f"{marker} note {i}: synthetic concurrent "
                                                              f"write number {i} for {WORDS[i % len(WORDS)]}",
                                                      "force": True})
                written.extend(STORED_RE.findall(_text(r))[:1])
                lat.append(ms)

    t = time.perf_counter()
    await asyncio.gather(*[reader(k) for k in range(args.clients)], writer())
    out["concurrency"] = {"clients": args.clients, "calls_per_client": args.conc_calls,
                          "writes": args.writes, "wall_s": round(time.perf_counter() - t, 2),
                          "latency_ms": _stats(lat), "written_ids": len(set(written))}
    async with _client(server_dir, env) as c:
        out["concurrency"]["written_readable_after"] = await _count_written(c, out, written, marker)
    return marker, written


async def _count_written(c, out, written, marker) -> int:
    if out["features"]["get_memories"]:
        g, _ = await _call(c, "get_memories", {"ids": ",".join(written)})
        return len((g.structured_content or {}).get("items") or [])
    r, _ = await _call(c, "list_memories", {})                 # older version
    return sum(1 for i in written if i in _text(r))


async def _after_restart(server_dir, env, out, written, marker):
    q = "aurora-ledger 환율 캐시는 몇 분이야?"
    async with _client(server_dir, env) as c:
        if out["features"]["recall_context"]:
            r, ms = await _call(c, "recall_context", {"query": q, "project": "aurora-ledger"})
        else:
            r, ms = await _call(c, "search_memories", {"query": q, "tags": "aurora-ledger"})
        out["restart"]["first_call_ms"] = round(ms)
        out["restart"]["first_result_s_from_spawn"] = round(time.perf_counter() - out["_t_spawn"], 2)
        out["restart"]["writes_persisted"] = await _count_written(c, out, written, marker)


def _versions() -> dict:
    from importlib.metadata import version, PackageNotFoundError
    v = {"python": sys.version.split()[0]}
    for pkg in ("fastmcp", "mcp", "mem0ai", "chromadb", "sentence-transformers", "transformers",
                "torch", "numpy"):
        try:
            v[pkg] = version(pkg)
        except PackageNotFoundError:
            v[pkg] = None
    ref = os.path.join(os.path.expanduser("~/.cache/huggingface/hub"),
                       "models--intfloat--multilingual-e5-small", "refs", "main")
    try:
        v["embedder"] = "intfloat/multilingual-e5-small@" + open(ref).read().strip()[:12]
    except OSError:
        v["embedder"] = "intfloat/multilingual-e5-small"
    return v


def run(args) -> None:
    server_dir = os.path.abspath(args.server_dir)
    man = json.load(open(os.path.join(args.store, "manifest.json"), encoding="utf-8"))
    tmp = tempfile.mkdtemp(prefix="omm-e2e-run-")
    store = os.path.join(tmp, "store")
    shutil.copytree(args.store, store)
    port = _free_port()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MEM0_", "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "FASTMCP_"))}
    env.update({"MEM0_MCP_TRANSPORT": "http", "MEM0_MCP_HOST": "127.0.0.1", "MEM0_MCP_PORT": str(port),
                "MEM0_CHROMA_PATH": os.path.join(store, "chroma"),
                "MEM0_DIR": os.path.join(store, "mem0home"), "MEM0_DEFAULT_USER": UID,
                "MEM0_IDLE_TIMEOUT": "0", "MEM0_SERVER_LABEL": "com.only-my-mem0ry.bench-absent",
                "MEM0_BACKEND_READY_TIMEOUT": "180",
                # older versions do not default mem0's telemetry off; keep every run local
                "MEM0_TELEMETRY": "False"})
    if args.offline:
        env.update({"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
    for kv in args.env or []:
        k, v = kv.split("=", 1)
        env[k] = v
    out = {"label": args.label, "notes": man["notes"], "meta_bytes": man["meta_bytes"],
           "offline_env": args.offline, "env_extra": args.env or [], "versions": _versions(),
           "cold": {}, "budgets": {}, "restart": {}, "_texts": {}}
    be = Backend(server_dir, env, os.path.join(tmp, "backend.log"))
    out["loadavg_start"] = [round(x, 1) for x in os.getloadavg()]
    try:
        out["_t_spawn"] = time.perf_counter()
        out["cold"]["listen_s"] = round(be.start(), 2)
        asyncio.run(_session(args, server_dir, env, man, out))
        marker, written = asyncio.run(_concurrency(args, server_dir, env, out))
        be.stop()
        out["_t_spawn"] = time.perf_counter()
        out["restart"]["listen_s"] = round(be.start(), 2)
        asyncio.run(_after_restart(server_dir, env, out, written, marker))
    finally:
        be.stop()
        log = open(be.log_path, errors="replace").read()
        lines = log.splitlines()
        errs = [i for i, ln in enumerate(lines) if re.search(r"Traceback|ERROR|Error:", ln)]
        out["backend_log"] = {"errors": len(errs), "hf_hub_warnings": log.count("HF Hub"),
                              "update_banner": "Update available" in log,
                              "error_samples": ["\n".join(lines[i:i + 4])[:600] for i in errs[:6]]}
        out.pop("_t_spawn", None)
        shutil.rmtree(tmp, ignore_errors=True)
    out["loadavg_end"] = [round(x, 1) for x in os.getloadavg()]
    texts = out.pop("_texts")
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    if args.texts_out:
        with open(args.texts_out, "w", encoding="utf-8") as f:
            json.dump(texts, f, ensure_ascii=False)
    print(json.dumps({k: out.get(k) for k in ("label", "features", "cold", "latency_ms_via_proxy",
                                               "tools", "budgets", "concurrency", "restart",
                                               "backend_log")}, ensure_ascii=False, indent=1))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--server-dir", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--n", type=int, default=2300)
    r = sub.add_parser("run")
    r.add_argument("--server-dir", required=True)
    r.add_argument("--store", required=True)
    r.add_argument("--label", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--texts-out", default="")
    r.add_argument("--rounds", type=int, default=2)
    r.add_argument("--clients", type=int, default=4)
    r.add_argument("--conc-calls", type=int, default=8)
    r.add_argument("--writes", type=int, default=10)
    r.add_argument("--offline", action="store_true")
    r.add_argument("--env", action="append", help="extra KEY=VALUE for backend and proxy")
    args = ap.parse_args()
    build(args) if args.cmd == "build" else run(args)


if __name__ == "__main__":
    main()
