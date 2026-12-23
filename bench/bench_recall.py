#!/usr/bin/env python3
"""Before/after recall benchmark for only-my-mem0ry.

Seeds the synthetic, de-identified corpus in bench/recall_dataset.py into a
THROWAWAY store and runs the labeled queries through the server's own tool
functions. The same harness runs against ANY server directory, so the baseline
is measured on the untouched `main` code and the candidate on this branch, with
identical data, embedder, machine and query order:

    git -C <repo> archive main server | tar -x -C /tmp/omm-main
    .venv/bin/python bench/bench_recall.py run --server-dir /tmp/omm-main/server \
        --label baseline --out bench/results/baseline.json
    .venv/bin/python bench/bench_recall.py run --label v2 --out bench/results/v2.json
    .venv/bin/python bench/bench_recall.py compare bench/results/baseline.json \
        bench/results/v2.json

Isolation: every path the server touches (Chroma store, sidecar, core file, aux
DB, projects file, mem0's own history DB via MEM0_DIR) points into a temp dir that
is removed afterwards; MEM0_TELEMETRY=False and HF_HUB_OFFLINE=1 keep it off the
network. It never opens the real ~/.only-my-mem0ry store and takes no lock on it.

Metrics per mode: hit@1/3 and MRR over answerable queries, all-of-k for
multi-hop, invalid exposure (a stale / other-project / other-user memory shown),
no-answer rejection, output size (chars, heuristic token estimate, and a token
count measured with a real local tokenizer), and latency p50/p95.
"""
import os
import re
import sys
import json
import time
import shutil
import inspect
import argparse
import platform
import tempfile
import statistics
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import recall_dataset as ds  # noqa: E402
import recall_holdout as hold  # noqa: E402
import recall_holdout2 as hold2  # noqa: E402

HOLDOUT = ""         # "", "holdout" or "holdout2" (set by `run --dataset ...`)
_EXTRA = {"holdout": hold, "holdout2": hold2}


def corpus() -> list:
    # holdout sets are added on top of the main corpus (same size and distractors)
    extra = [r for name in ("holdout", "holdout2") if HOLDOUT == name
             for r in _EXTRA[name].LABELED]
    return ds.corpus() + extra


def queries() -> list:
    return _EXTRA[HOLDOUT].QUERIES if HOLDOUT else ds.QUERIES


def project_config() -> dict:
    return {**ds.PROJECTS, **(_EXTRA[HOLDOUT].PROJECTS if HOLDOUT else {})}

ID_RE = re.compile(r"\[id: ([0-9a-fA-F-]{36})\]")
# search_memories marks in its text what did not clear the relevance bar
WEAK_RE = re.compile(r"\[id: ([0-9a-fA-F-]{36})\] \(weak match")


def _isolate(tmp: str, projects: bool, reranker: str) -> None:
    """Point every server path into `tmp` BEFORE the server module is imported."""
    env = {
        "MEM0_CHROMA_PATH": os.path.join(tmp, "chroma"),
        "MEM0_META_FILE": os.path.join(tmp, "memory_meta.json"),
        "MEM0_CORE_FILE": os.path.join(tmp, "CORE_MEMORY.md"),
        "MEM0_AUX_DB": os.path.join(tmp, "memory_aux.sqlite3"),
        "MEM0_PROJECTS_FILE": os.path.join(tmp, "projects.json"),
        "MEM0_DIR": os.path.join(tmp, "mem0home"),
        "MEM0_TELEMETRY": "False",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "MEM0_IDLE_TIMEOUT": "0",
        "MEM0_DEFAULT_USER": ds.UID,
    }
    if reranker:
        env["MEM0_RERANKER"] = reranker
    os.environ.update(env)
    os.makedirs(env["MEM0_DIR"], exist_ok=True)
    if projects:
        with open(env["MEM0_PROJECTS_FILE"], "w", encoding="utf-8") as f:
            json.dump({"projects": {p: {"aliases": a} for p, a in project_config().items()}},
                      f, ensure_ascii=False, indent=1)


def _has(srv, name: str) -> bool:
    return callable(getattr(srv, name, None))


def seed(srv, relations: bool) -> dict:
    """Seed the corpus identically for every server version. Text + created_at go
    straight through mem0 (so dates are controlled); sidecar metadata goes through
    the public tools that exist in both versions. v2-only facts (valid time, layer,
    explicit relations) are applied only when the server has those tools."""
    key2id = {}
    recs = corpus()
    for rec in recs:
        meta = {"created_at": f"{rec['created']}T09:00:00+00:00"}
        out = srv._results(srv.m.add(rec["text"], user_id=rec.get("user", ds.UID),
                                     infer=False, metadata=meta))
        key2id[rec["key"]] = out[0]["id"]
    for rec in recs:
        mid = key2id[rec["key"]]
        if rec.get("tags"):
            srv.tag_memory(mid, ",".join(rec["tags"]))
        if rec.get("type"):
            srv.set_memory_type(mid, rec["type"])
    for rec in recs:
        if rec.get("supersedes"):
            srv.supersede_memory(key2id[rec["key"]],
                                 ",".join(key2id[k] for k in rec["supersedes"]))
        if rec.get("status"):
            srv.set_status(key2id[rec["key"]], rec["status"])
    v2 = _has(srv, "set_validity")
    if v2:
        for rec in recs:
            if rec.get("valid_from") or rec.get("valid_to"):
                srv.set_validity(key2id[rec["key"]], rec.get("valid_from", ""),
                                 rec.get("valid_to", ""))
            if rec.get("layer"):
                srv.set_memory_layer(key2id[rec["key"]], rec["layer"])
        if relations and _has(srv, "add_relation"):
            for s, p, o, ev in ds.RELATIONS:
                srv.add_relation(s, p, o, ",".join(key2id[k] for k in ev), user_id=ds.UID)
    if _has(srv, "_store_changed"):
        srv._store_changed()
    return key2id


def _call(srv, mode: str, q: dict, budget: int):
    """Run one query; returns (text, ranked_ids, structured_or_None)."""
    if mode in ("search", "search_scoped"):
        kw = {"user_id": ds.UID}
        if mode == "search_scoped" and q.get("project"):
            kw["tags"] = q["project"]
        params = inspect.signature(srv.search_memories).parameters
        if mode == "search_scoped" and q.get("as_of") and "as_of" in params:
            kw["as_of"] = q["as_of"]
        text = srv.search_memories(q["q"], **kw)
        return text, ID_RE.findall(text), None
    rerank = "on" if mode == "recall_rerank" else "off"
    data = srv._recall_context_impl(q["q"], project=q.get("project") or "", user_id=ds.UID,
                                    as_of=q.get("as_of") or "", token_budget=budget,
                                    rerank=rerank)
    text = srv._render_recall_text(data)
    return text, [it["id"] for it in data["items"]], data


def _env_info(srv) -> dict:
    def sysctl(k):
        try:
            return subprocess.run(["sysctl", "-n", k], capture_output=True, text=True,
                                  timeout=5).stdout.strip()
        except Exception:
            return ""
    from importlib.metadata import version
    vers = {}
    for pkg in ("mem0ai", "chromadb", "sentence-transformers", "fastmcp", "torch",
                "transformers", "numpy"):
        try:
            vers[pkg] = version(pkg)
        except Exception:
            vers[pkg] = None
    try:
        device = str(srv.m.embedding_model.model.device)
    except Exception:
        device = "?"
    try:
        from mem0_store import is_backend_up
        prod_up = is_backend_up("127.0.0.1", 8765)
    except Exception:
        prod_up = None
    return {
        "platform": platform.platform(), "machine": platform.machine(),
        "cpu": sysctl("machdep.cpu.brand_string"),
        "ram_gb": round(int(sysctl("hw.memsize") or 0) / 2**30, 1),
        "python": platform.python_version(), "packages": vers,
        "embedder": os.environ.get("MEM0_EMBEDDER_MODEL", "intfloat/multilingual-e5-small"),
        "embedder_device": device,
        "other_backend_listening_on_8765": prod_up,
        "when": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def _tokenizer():
    try:
        from transformers import AutoTokenizer
        return AutoTokenizer.from_pretrained("intfloat/multilingual-e5-small")
    except Exception:
        return None


def _est_tokens(srv, text: str) -> int:
    fn = getattr(srv, "_estimate_tokens", None)
    if callable(fn):
        return fn(text)
    sys.path.insert(0, os.path.join(REPO, "server"))
    from mem0_budget import estimate_tokens
    return estimate_tokens(text)


def run(args) -> None:
    global HOLDOUT
    HOLDOUT = "" if args.dataset == "main" else args.dataset
    tmp = tempfile.mkdtemp(prefix="omm-bench-")
    try:
        _isolate(tmp, projects=not args.no_projects, reranker=args.reranker)
        server_dir = os.path.abspath(args.server_dir)
        sys.path.insert(0, server_dir)
        import mem0_mcp_server as srv
        t0 = time.perf_counter()
        key2id = seed(srv, relations=args.relations)
        seed_s = time.perf_counter() - t0
        id2key = {v: k for k, v in key2id.items()}
        v2 = _has(srv, "_recall_context_impl")
        modes = args.modes.split(",") if args.modes != "auto" else (
            ["search", "search_scoped", "recall"] + (["recall_rerank"] if args.reranker else [])
            if v2 else ["search", "search_scoped"])
        tok = _tokenizer() if args.measure_tokens else None
        qs = queries()
        rows = []
        lat = {m: [] for m in modes}
        for mode in modes:
            for q in qs:                 # warm-up pass doubles as the quality pass
                text, ids, data = _call(srv, mode, q, args.budget)
                ranked = [id2key.get(i, "?") for i in ids]
                rows.append(_score(srv, mode, q, text, ranked, data, tok, id2key))
            for _ in range(args.reps):
                for q in qs:
                    t = time.perf_counter()
                    _call(srv, mode, q, args.budget)
                    lat[mode].append((time.perf_counter() - t) * 1000.0)
        out = {
            "label": args.label,
            "server_dir": (os.path.relpath(server_dir, REPO) if server_dir.startswith(REPO)
                           else server_dir),
            "env": _env_info(srv),
            "config": {"budget": args.budget, "reps": args.reps, "modes": modes,
                       "projects_config": not args.no_projects, "relations": args.relations,
                       "reranker": args.reranker or None, "corpus": len(key2id),
                       "queries": len(qs), "dataset": args.dataset,
                       "seed_seconds": round(seed_s, 1)},
            "rows": rows,
            "latency_ms": {m: _pcts(v) for m, v in lat.items()},
        }
        out["summary"] = {m: summarize([r for r in rows if r["mode"] == m]) for m in modes}
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        print(f"wrote {args.out}")
        for m in modes:
            s = out["summary"][m]
            print(f"  {m:14} core hit@1 {s['core']['hit@1']:.3f} hit@3 {s['core']['hit@3']:.3f} "
                  f"MRR {s['core']['MRR']:.3f} | invalid {s['core']['invalid_rate']:.3f} | "
                  f"no-answer rejected {s['no_answer']['rejected_rate']:.3f} | "
                  f"chars p50 {s['size']['chars_p50']:.0f} | "
                  f"p50 {out['latency_ms'][m]['p50']:.0f}ms p95 {out['latency_ms'][m]['p95']:.0f}ms")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _score(srv, mode, q, text, ranked, data, tok, id2key=None) -> dict:
    expect = set(q["expect"])
    weak = ([it["id"] for it in data.get("items") or [] if it.get("match") == "weak"] if data
            else WEAK_RE.findall(text))
    weak = [(id2key or {}).get(i, "?") for i in weak]
    first = next((i for i, k in enumerate(ranked, 1) if k in expect), None)
    all_rank = None
    if q["need_all"]:
        pos = [ranked.index(k) + 1 for k in q["need_all"] if k in ranked]
        if len(pos) == len(q["need_all"]):
            all_rank = max(pos)
    return {
        "id": q["id"], "cat": q["cat"], "split": q["split"], "mode": mode, "q": q["q"],
        "ko": bool(re.search(r"[가-힣]", q["q"])), "ranked": ranked, "first": first,
        "all_rank": all_rank, "n": len(ranked),
        "invalid_shown": [k for k in ranked if k in set(q["invalid"])],
        # declined: nothing shown, or only results marked as weak matches
        "no_answer_flag": bool(data.get("no_answer")) if data else not set(ranked) - set(weak),
        "weak": weak,
        "chars": len(text), "tokens_est": _est_tokens(srv, text),
        "structured_chars": len(json.dumps(data, ensure_ascii=False)) if data else None,
        "tokens_measured": len(tok(text, add_special_tokens=False)["input_ids"]) if tok else None,
        "text": text,
    }


def _pcts(v: list) -> dict:
    if not v:
        return {"p50": 0.0, "p95": 0.0, "n": 0}
    s = sorted(v)
    p95 = s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))]
    return {"p50": statistics.median(s), "p95": p95, "mean": statistics.fmean(s), "n": len(s)}


def _quality(rows: list) -> dict:
    ans = [r for r in rows if _expects(r)]          # queries that have a stored answer
    n = len(ans) or 1
    out = {
        "n": len(ans),
        "hit@1": sum(1 for r in ans if r["first"] == 1) / n,
        "hit@3": sum(1 for r in ans if r["first"] and r["first"] <= 3) / n,
        "MRR": sum(1.0 / r["first"] for r in ans if r["first"]) / n,
        "invalid_rate": (sum(1 for r in rows if r["invalid_shown"]) / len(rows)) if rows else 0.0,
    }
    mh = [r for r in rows if r["cat"] == "multi_hop"]
    if mh:
        out["all@3"] = sum(1 for r in mh if r["all_rank"] and r["all_rank"] <= 3) / len(mh)
        out["all@5"] = sum(1 for r in mh if r["all_rank"] and r["all_rank"] <= 5) / len(mh)
    return out


_EXPECTS = {q["id"]: bool(q["expect"]) for q in ds.QUERIES + hold.QUERIES + hold2.QUERIES}


def _expects(r) -> bool:
    return _EXPECTS.get(r["id"], False)


def summarize(rows: list) -> dict:
    core = [r for r in rows if r["cat"] in ds.CORE_CATS]
    out = {"core": _quality(core)}
    # answers found only among the WEAK (low-confidence) matches
    out["core"]["hit_only_weak"] = sum(
        1 for r in core if r["first"] and r["ranked"][r["first"] - 1] in set(r.get("weak") or []))
    out["core_dev"] = _quality([r for r in core if r["split"] == "dev"])
    out["core_test"] = _quality([r for r in core if r["split"] == "test"])
    out["by_cat"] = {c: _quality([r for r in rows if r["cat"] == c])
                     for c in sorted({r["cat"] for r in rows}) if c != "no_answer"}
    na = [r for r in rows if r["cat"] == "no_answer"]
    out["no_answer"] = {
        "n": len(na),
        "shown_any": (sum(1 for r in na if r["n"] > 0) / len(na)) if na else 0.0,
        "rejected_rate": (sum(1 for r in na if r["n"] == 0 or r["no_answer_flag"]) / len(na))
        if na else 0.0,
        "mean_shown": statistics.fmean([r["n"] for r in na]) if na else 0.0,
        "invalid_rate": (sum(1 for r in na if r["invalid_shown"]) / len(na)) if na else 0.0,
    }
    cap = [r for r in rows if r["cat"] in ds.CAPABILITY_CATS]
    out["as_of"] = {
        "n": len(cap),
        "hit@1": (sum(1 for r in cap if r["first"] == 1) / max(1, sum(_expects(r) for r in cap))),
        "invalid_rate": (sum(1 for r in cap if r["invalid_shown"]) / len(cap)) if cap else 0.0,
    }
    chars = [r["chars"] for r in rows]
    toks = [r["tokens_est"] for r in rows]
    meas = [r["tokens_measured"] for r in rows if r["tokens_measured"] is not None]
    ko = [r["chars"] for r in rows if r["ko"]]
    out["size"] = {
        "chars_p50": statistics.median(chars) if chars else 0,
        "chars_mean": statistics.fmean(chars) if chars else 0,
        "chars_max": max(chars) if chars else 0,
        "ko_chars_mean": statistics.fmean(ko) if ko else 0,
        "tokens_est_mean": statistics.fmean(toks) if toks else 0,
        "tokens_measured_mean": statistics.fmean(meas) if meas else None,
        "tokens_measured_p95": (sorted(meas)[int(round(0.95 * (len(meas) - 1)))]
                                if meas else None),
    }
    return out


# ---- compare -----------------------------------------------------------------------

def compare(args) -> None:
    runs = []
    for p in args.files:
        with open(p, encoding="utf-8") as f:
            runs.append(json.load(f))
    print("| run · mode | core hit@1 | core hit@3 | core MRR | test-split MRR | invalid shown "
          "| no-answer rejected | as_of hit@1 | multi-hop all@5 | chars p50 | tokens (measured) "
          "mean | p50 ms | p95 ms |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in runs:
        for m, s in r["summary"].items():
            lat = r["latency_ms"][m]
            c = s["core"]
            tm = s["size"]["tokens_measured_mean"]
            print(f"| {r['label']} · {m} | {c['hit@1']:.3f} | {c['hit@3']:.3f} | {c['MRR']:.3f} "
                  f"| {s['core_test']['MRR']:.3f} | {c['invalid_rate']:.3f} "
                  f"| {s['no_answer']['rejected_rate']:.3f} | {s['as_of']['hit@1']:.3f} "
                  f"| {c.get('all@5', 0):.3f} | {s['size']['chars_p50']:.0f} "
                  f"| {tm if tm is None else round(tm)} | {lat['p50']:.0f} | {lat['p95']:.0f} |")
    if args.by_cat:
        print()
        for r in runs:
            for m, s in r["summary"].items():
                cats = ", ".join(f"{c} {v['hit@1']:.2f}/{v['MRR']:.2f}"
                                 for c, v in s["by_cat"].items())
                print(f"- {r['label']} · {m}: {cats}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--server-dir", default=os.path.join(REPO, "server"))
    r.add_argument("--label", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--modes", default="auto")
    r.add_argument("--budget", type=int, default=1200, help="recall_context token budget")
    r.add_argument("--reps", type=int, default=3, help="timed repetitions per query")
    r.add_argument("--relations", action="store_true", help="seed explicit relations (v2)")
    r.add_argument("--no-projects", action="store_true", help="do not write projects.json")
    r.add_argument("--reranker", default="", help="MEM0_RERANKER for the recall_rerank mode")
    r.add_argument("--dataset", choices=["main", "holdout", "holdout2"], default="main")
    r.add_argument("--measure-tokens", action="store_true",
                   help="count tokens with the local XLM-R tokenizer (multilingual-e5-small)")
    c = sub.add_parser("compare")
    c.add_argument("files", nargs="+")
    c.add_argument("--by-cat", action="store_true")
    a = ap.parse_args()
    (run if a.cmd == "run" else compare)(a)


if __name__ == "__main__":
    main()
