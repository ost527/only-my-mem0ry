#!/usr/bin/env python3
"""Tables for docs/benchmark.md from a bench/run_public_benchmark.sh output dir.

    public_report.py OUT                   markdown tables -> stdout, OUT/report.json
    public_report.py --gen-broad OUT       answers to two broad questions per version
                                           (for token counts; synthetic store only)
    public_report.py --count tiktoken OUT  measured tokens (o200k_base, cl100k_base)
    public_report.py --count xlmr OUT      measured tokens (the embedder's XLM-R tokenizer)

OUT/h3-<version>.json and h3-<version>-2.json, when there are any, have holdout 3 rows
measured apart from the times (--answers-only RUN DST makes one from a bench_e2e.py result);
else the timed runs have them.
"""
import json
import os
import statistics as st
import subprocess
import sys
import shutil
import tempfile

ORDER = ["main", "v2pre", "cand", "cand", "v2pre", "main"]
VERS = ["main", "v2pre", "cand"]
TOKEN_COLS = VERS + ["cand-textonly"]      # + the candidate with the text-only opt-in
NAME = {"main": "main `b8463e2`", "v2pre": "v2 pre-opt `a057eab`", "cand": "v2 candidate"}
ANS = ["alias_ko2en", "identifier", "lookalike", "general"]
BROAD = {"ko": "배포 장애 원인과 재시도 정책, 캐시 설정은 어떻게 돼 있어?",
         "en": "deployment incident root cause, retry policy and cache settings"}


def first_run(v):
    return ORDER.index(v) + 1


def load(out, prefix):
    runs = {v: [] for v in VERS}
    for i, v in enumerate(ORDER, 1):
        f = f"{out}/{prefix}-{v}-{i}.json"
        if os.path.exists(f):
            runs[v].append(json.load(open(f)))
    return runs


def rng(xs, fmt="{:.0f}"):
    xs = [x for x in xs if x is not None]
    if not xs:
        return "n/a"
    lo, hi = fmt.format(min(xs)), fmt.format(max(xs))
    return lo if lo == hi else f"{lo}–{hi}"


def answers_only(run, dst):
    """The holdout 3 rows of a bench_e2e.py result, without its times."""
    d = json.load(open(run))
    with open(dst, "w", encoding="utf-8") as f:
        json.dump({k: d[k] for k in ("label", "notes", "versions", "quality_rows")}, f,
                  ensure_ascii=False, indent=1)


def h3_rows(out, v, runs):
    """The holdout 3 rows of every run."""
    files = [f for f in (f"{out}/h3-{v}.json", f"{out}/h3-{v}-2.json") if os.path.exists(f)]
    return [json.load(open(f))["quality_rows"] for f in files] or [r["quality_rows"] for r in runs]


def h3(rows, mode, split):
    rs = [r for r in rows if r["split"] == split and r.get(mode) is not None]
    if not rs:
        return None
    a = [r for r in rs if r["cat"] in ANS]
    n = [r for r in rs if r["cat"] == "weak_noanswer"]
    first = [r[mode]["first"] for r in a]
    res = {"n": len(a), "hit@1": sum(f == 1 for f in first) / len(a),
           "hit@3": sum(bool(f) and f <= 3 for f in first) / len(a),
           "MRR": sum((1 / f) if f else 0 for f in first) / len(a),
           "n_weak": len(n), "shown": sum(len(r[mode]["keys"]) for r in n) / len(n),
           # nothing shown, or only results marked as weak matches
           "declined": sum(bool(r[mode].get("no_answer")) for r in n)}
    return res


def head(cols):
    print("| " + " | ".join(cols) + " | " + " | ".join(NAME[v] for v in VERS) + " |")
    print("|" + "---|" * (len(cols) + len(VERS)))


def report(out):
    e2e, off = load(out, "e2e"), load(out, "off")
    for runs in (e2e, off):                 # tracebacks hold local paths: not for publishing
        for rs in runs.values():
            for r in rs:
                r.get("backend_log", {}).pop("error_samples", None)
    res = {"e2e": e2e, "offline": off}
    print("### Warm latency through the stdio proxy (ms, p50 / p95, min–max over 2 runs)\n")
    head(["call", "n per run"])
    for t in ("tools/list", "search_memories", "search_memories(tags)", "recall_context(project)",
              "get_memories(1)", "trivial(project_aliases)"):
        cells, n = [], ""
        for v in VERS:
            ls = [r["latency_ms_via_proxy"][t] for r in e2e[v]]
            if not ls or ls[0] == "n/a":
                cells.append("n/a")
                continue
            n = ls[0]["n"]
            cells.append(f"{rng([x['p50'] for x in ls])} / {rng([x['p95'] for x in ls])}")
        print(f"| `{t}` | {n} | " + " | ".join(cells) + " |")
    print("\n### Cold start (s)\n")
    head(["", ""])
    for label, f, src, fmt in (
            ("as shipped", "spawn → listening", e2e, "{:.1f}"),
            ("as shipped", "spawn → first valid answer (first start)", e2e, "{:.1f}"),
            ("as shipped", "restart → first valid answer", e2e, "{:.1f}"),
            ("as shipped", "first call after restart (ms)", e2e, "{:.0f}"),
            ("HF offline for all", "spawn → listening", off, "{:.1f}"),
            ("HF offline for all", "spawn → first valid answer (first start)", off, "{:.1f}"),
            ("HF offline for all", "restart → first valid answer", off, "{:.1f}")):
        key = {"spawn → listening": ("cold", "listen_s"),
               "spawn → first valid answer (first start)": ("cold", "first_result_s_from_spawn"),
               "restart → first valid answer": ("restart", "first_result_s_from_spawn"),
               "first call after restart (ms)": ("restart", "first_call_ms")}[f]
        print(f"| {label} | {f} | " + " | ".join(rng([r[key[0]][key[1]] for r in src[v]], fmt)
                                               for v in VERS) + " |")
    print("\n### Concurrency: 4 clients × 8 calls + 1 writer × 10 adds\n")
    head([""])
    def c(v, k):
        return [r["concurrency"]["latency_ms"][k] for r in e2e[v]]
    print("| latency p50 / p95 (ms) | " + " | ".join(f"{rng(c(v, 'p50'))} / {rng(c(v, 'p95'))}"
                                                  for v in VERS) + " |")
    print("| wall time (s) | " + " | ".join(rng([r["concurrency"]["wall_s"] for r in e2e[v]], "{:.1f}")
                                         for v in VERS) + " |")
    print("| writes readable · persisted after restart | " + " | ".join(
        f"{rng([r['concurrency'].get('written_readable_after') for r in e2e[v]])}/10 · "
        f"{rng([r['restart']['writes_persisted'] for r in e2e[v]])}/10" for v in VERS) + " |")
    print("| backend log exceptions per run | " + " | ".join(
        rng([r["backend_log"]["errors"] for r in e2e[v]]) for v in VERS) + " |")
    print("\n### Holdout 3 at scale (2,314 memories)\n")
    head(["tool · split", "metric"])
    res["holdout3"] = {}
    rows = {v: h3_rows(out, v, e2e[v]) for v in VERS}
    for mode, tool in (("search", "search_memories"), ("recall", "recall_context")):
        for split in ("tune", "test"):
            vals = {v: [x for x in (h3(r, mode, split) for r in rows[v]) if x] for v in VERS}
            res["holdout3"][f"{mode}:{split}"] = vals        # one entry per run
            ref = next((x[0] for x in vals.values() if x), None)
            if not ref:
                continue
            print(f"| `{tool}` · {split} (n={ref['n']}) | hit@1 / hit@3 / MRR | " + " | ".join(
                " / ".join(rng([x[k] for x in xs], "{:.2f}") for k in ("hit@1", "hit@3", "MRR"))
                if xs else "n/a" for xs in vals.values()) + " |")
            print(f"| `{tool}` · {split} weak-only (n={ref['n_weak']}) | declined · shown per question | "
                  + " | ".join(f"{rng([x['declined'] for x in xs])}/{ref['n_weak']} · "
                               f"{rng([x['shown'] for x in xs], '{:.1f}')}" if xs else "n/a"
                               for xs in vals.values()) + " |")
    print("\n### Small frozen sets (in-process)\n")
    head(["set · tool", "hit@1 / hit@3 / MRR · no-answer declined"])
    res["small"] = {}
    for ds, label in (("main", "main"), ("holdout", "holdout 1"), ("holdout2", "holdout 2")):
        for mode in ("search", "search_scoped", "recall"):
            cells, n, na = [], None, None
            for v in VERS:
                f = f"{out}/q-{ds}-{v}.json"
                s = json.load(open(f))["summary"].get(mode) if os.path.exists(f) else None
                if not s:
                    cells.append("n/a")
                    continue
                cc, na = s["core"], s["no_answer"]
                n = cc["n"]
                res["small"].setdefault(f"{ds}:{mode}", {})[v] = {"core": cc, "no_answer": na}
                cells.append(f"{cc['hit@1']:.2f} / {cc['hit@3']:.2f} / {cc['MRR']:.2f} · {na['rejected_rate']:.2f}")
            print(f"| {label} (n={n}, no-answer n={na['n'] if na else '?'}) · `{mode}` | | " + " | ".join(cells) + " |")
    tok = f"{out}/tok.json"
    if os.path.exists(tok):
        tokens(out, json.load(open(tok)), e2e, res)
    json.dump(res, open(f"{out}/report.json", "w"), ensure_ascii=False, indent=1)


def tokens(out, c, e2e, res):
    cols = [v for v in TOKEN_COLS if f"bud-{v}.json" in c]
    names = dict(NAME, **{"cand-textonly": "v2 candidate, `MEM0_WRAP_TEXT_RESULTS=0` (opt-in)"})
    fmt = "{o200k:,} / {cl100k:,} / {xlmr:,}"

    def tot(cc, key):
        t = cc.get(key + "|text")
        sc = cc.get(key + "|structured")
        return t, ({k: t[k] + sc[k] for k in t} if sc else t)

    print("\n### Tokens (measured: o200k_base / cl100k_base / XLM-R)\n")
    print("| what | scope | " + " | ".join(names[v] for v in cols) + " |")
    print("|" + "---|" * (2 + len(cols)))
    print("| tool definitions | name + description + inputSchema (what the model sees) | " + " | ".join(
        fmt.format(**c[f"bud-{v}.json"]["tools_facing"]) for v in cols) + " |")
    print("| `tools/list` payload | the above + outputSchema | " + " | ".join(
        fmt.format(**c[f"bud-{v}.json"]["tools_list_full"]) for v in cols) + " |")
    for kind, label in (("h3search", "`search_memories`, holdout 3 (28 q)"),
                        ("h3recall", "`recall_context`, holdout 3 (28 q)")):
        for scope in ("text", "sent"):
            cells = []
            for v in cols:
                cc = c[f"bud-{v}.json"]
                keys = sorted({k.split("|")[0] for k in cc if k.startswith(kind + ":")})
                if not keys:
                    cells.append("n/a")
                    continue
                vals = [tot(cc, k)[0 if scope == "text" else 1] for k in keys]
                cells.append("mean " + " / ".join(f"{st.fmean(x[t] for x in vals):,.0f}"
                                                   for t in ("o200k", "cl100k", "xlmr"))
                             + "<br>max " + " / ".join(f"{max(x[t] for x in vals):,}"
                                                     for t in ("o200k", "cl100k", "xlmr")))
            what = "text block" if scope == "text" else "sent: text block + structuredContent"
            print(f"| {label} | {what} | " + " | ".join(cells) + " |")
    for lang in ("ko", "en"):
        for scope in ("text", "sent"):
            what = "text block" if scope == "text" else "sent: text block + structuredContent"
            print(f"| `search_memories`, broad {'Korean' if lang == 'ko' else 'English'} question | {what} | "
                  + " | ".join(fmt.format(**tot(c[f"bud-{v}.json"], f"search:{lang}:default")[0 if scope == "text" else 1])
                               for v in cols) + " |")
    res["tokens"] = c


def gen_broad(out):
    me = os.path.abspath(__file__)
    for v in TOKEN_COLS:
        env = dict(os.environ)
        if v == "cand-textonly":
            env["MEM0_WRAP_TEXT_RESULTS"] = "0"       # the explicit opt-in
        src = "cand" if v == "cand-textonly" else v
        subprocess.run([sys.executable, me, "--gen-broad-one", f"{out}/src-{src}/server",
                        f"{out}/store", f"{out}/bud-{v}.json"], check=True, stderr=subprocess.DEVNULL,
                       env=env)


def gen_broad_one(server_dir, store_src, dst):
    tmp = tempfile.mkdtemp(prefix="omm-broad-")
    store = os.path.join(tmp, "store")
    shutil.copytree(store_src, store)
    os.environ.update({"MEM0_CHROMA_PATH": os.path.join(store, "chroma"),
                       "MEM0_DIR": os.path.join(store, "mem0home"), "MEM0_TELEMETRY": "False",
                       "HF_HUB_OFFLINE": "1", "MEM0_IDLE_TIMEOUT": "0", "MEM0_DEFAULT_USER": "e2e_user",
                       "MEM0_INDEX_CACHE": "off"})
    sys.path.insert(0, server_dir)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import asyncio
    import mem0_mcp_server as srv
    import recall_holdout3 as h3
    from fastmcp import Client

    async def mcp_calls():
        """Exactly what the tools return over MCP: text block + structuredContent,
        and the full tools/list payload (with outputSchema)."""
        out = {}
        async with Client(srv.mcp) as c:
            tl = await c.list_tools()
            out["tools_facing"] = json.dumps(
                [{"name": t.name, "description": t.description, "inputSchema": t.inputSchema}
                 for t in tl], ensure_ascii=False)
            out["tools_list_full"] = json.dumps(
                [{"name": t.name, "description": t.description, "inputSchema": t.inputSchema,
                  "outputSchema": t.outputSchema} for t in tl], ensure_ascii=False)
            names = {t.name for t in tl}
            calls = [(f"search:{lang}:default", "search_memories", {"query": q}) for lang, q in BROAD.items()]
            for q in h3.QUERIES:
                a = {"query": q["q"]}
                if q.get("project"):
                    a["tags"] = q["project"]
                calls.append((f"h3search:{q['id']}", "search_memories", a))
                if "recall_context" in names:
                    calls.append((f"h3recall:{q['id']}", "recall_context",
                                  {"query": q["q"], "project": q.get("project") or ""}))
            for key, name, args in calls:
                r = await c.call_tool(name, args)
                text = "\n".join(getattr(b, "text", "") for b in r.content or [])
                sc = json.dumps(r.structured_content, ensure_ascii=False) if r.structured_content else ""
                out[key] = {"text": text, "structured": sc}
        return out
    res = asyncio.run(mcp_calls())
    for lang, q in BROAD.items():
        if hasattr(srv, "_recall_context_impl"):
            for b in (300, 600, 1200):
                for scope in ("text", "both"):
                    d = srv._recall_context_impl(q, token_budget=b, budget_scope=scope, record_access=False)
                    res[f"recall:{lang}:{b}:{scope}"] = {
                        "text": srv._render_recall_text(d, d.get("_text_ids")),
                        "structured": json.dumps({k: v for k, v in d.items() if k != "_text_ids"},
                                                 ensure_ascii=False),
                        "items": len(d["items"]), "est_text": d["budget"]["used_estimate"],
                        "est_struct": d["budget"].get("structured_estimate")}
    json.dump(res, open(dst, "w"), ensure_ascii=False)
    shutil.rmtree(tmp, ignore_errors=True)


def count(kind, out):
    if kind == "tiktoken":
        import tiktoken
        encs = {"o200k": tiktoken.get_encoding("o200k_base"), "cl100k": tiktoken.get_encoding("cl100k_base")}

        def n(s):
            return {k: len(e.encode(s, disallowed_special=())) for k, e in encs.items()}
    else:
        os.environ["HF_HUB_OFFLINE"] = "1"
        from transformers import AutoTokenizer
        tk = AutoTokenizer.from_pretrained("intfloat/multilingual-e5-small")

        def n(s):
            return {"xlmr": len(tk(s, add_special_tokens=False)["input_ids"])}
    path = f"{out}/tok.json"
    c = json.load(open(path)) if os.path.exists(path) else {}
    files = [f"bud-{v}.json" for v in TOKEN_COLS]
    for f in files:
        data = json.load(open(f"{out}/{f}"))
        r = c.setdefault(f, {})
        for k, val in data.items():
            if isinstance(val, str):
                r.setdefault(k, {}).update(n(val))
            else:
                for sub in ("text", "structured"):
                    if isinstance(val.get(sub), str):
                        r.setdefault(f"{k}|{sub}", {}).update(n(val[sub]))
    json.dump(c, open(path, "w"), ensure_ascii=False)


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[0] == "--gen-broad":
        gen_broad(a[1])
    elif a[0] == "--gen-broad-one":
        gen_broad_one(*a[1:4])
    elif a[0] == "--count":
        count(a[1], a[2])
    elif a[0] == "--answers-only":
        answers_only(a[1], a[2])
    else:
        report(a[0])
