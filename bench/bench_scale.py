#!/usr/bin/env python3
"""Output size with long memories + cold/warm latency at a larger store size.

Synthetic and isolated like bench_recall.py (temp store, offline, no telemetry).
Real memories are often ~1,000+ characters, while the labeled corpus is short, so
this measures what one search costs when every hit is long, and what the first
recall after a write costs (the in-process corpus cache is rebuilt then).

    .venv/bin/python bench/bench_scale.py --out bench/results/scale.json
"""
import os
import sys
import json
import time
import random
import argparse
import tempfile
import statistics

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bench_recall as br  # noqa: E402
import recall_dataset as ds  # noqa: E402

KO = ["배포 전에 마이그레이션을 점검하고 롤백 절차를 문서로 남긴다.",
      "캐시 TTL은 30분이며 장애 시 수동으로 비운다.",
      "야간 작업은 03:30에 시작하고 로그는 /var/log/app.log에 남긴다.",
      "임베딩 모델을 바꿀 때는 반드시 전체 재임베딩과 백업을 먼저 한다.",
      "프록시는 50회 요청마다 교체하고 429가 나오면 지연을 늘린다."]
EN = ["The deploy checklist includes a dry-run migration and a written rollback plan.",
      "Cache entries live for 30 minutes and are flushed by hand after an incident.",
      "The nightly job starts at 03:30 and logs to /var/log/app.log.",
      "Switching the embedding model always requires a full re-embed and a backup first.",
      "Proxies rotate every 50 requests and back off when the target answers 429."]


def long_note(r: random.Random, project: str, chars: int = 1150) -> str:
    parts = [f"{project} 운영 노트 / operations note {r.randrange(10**6)}."]
    target = max(80, int(r.gauss(chars, chars * 0.35)))
    while len(" ".join(parts)) < target:
        parts.append(r.choice(KO + EN))
    return " ".join(parts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--n", type=int, default=1000, help="extra synthetic memories")
    ap.add_argument("--note-chars", type=int, default=1150, help="mean note length")
    ap.add_argument("--meta-mb", type=float, default=0.0,
                    help="pad the sidecar's history map to about this size (the real one "
                         "is ~3 MB and is loaded/saved on every search)")
    args = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix="omm-scale-")
    br._isolate(tmp, projects=True, reranker="")
    sys.path.insert(0, os.path.join(os.path.dirname(HERE), "server"))
    import mem0_mcp_server as srv
    from mem0_budget import estimate_tokens
    br.seed(srv, relations=False)
    r = random.Random(7)
    projects = [f"scale-{i:02d}" for i in range(20)]
    t0 = time.perf_counter()
    items = [{"text": long_note(r, r.choice(projects), args.note_chars), "tags": "scale-notes"}
             for _ in range(args.n)]
    srv._add_many(items, ds.UID)
    add_s = time.perf_counter() - t0
    if args.meta_mb > 0:
        with srv._store_lock:
            meta = srv._load_meta()
            ids = [x["id"] for x in srv._get_all(ds.UID)]
            filler = "previous version of a long note " * 30
            i = 0
            while len(json.dumps(meta, ensure_ascii=False)) < args.meta_mb * 1_000_000:
                meta["history"].setdefault(ids[i % len(ids)], []).append(
                    {"text": filler, "ts": "2026-01-01T00:00:00+09:00", "op": "update"})
                i += 1
            srv._save_meta(meta)
    n_total = len(srv._get_all(ds.UID))
    queries = ["임베딩 모델을 바꿀 때 주의할 점", "nightly job log path", "프록시 교체 주기와 429 대응",
               "캐시 TTL 장애 대응", "deploy rollback plan"]
    out = {"memories": n_total, "note_chars_mean": round(statistics.fmean(
        len(x["text"]) for x in items)), "add_seconds": round(add_s, 1),
        "meta_bytes": os.path.getsize(srv.META_PATH)}
    # first recall ever: the whole corpus cache is built
    srv._doc_cache.clear()
    srv._store_changed()
    t = time.perf_counter()
    srv._recall_context_impl(queries[0], user_id=ds.UID, record_access=False)
    first_build = (time.perf_counter() - t) * 1000
    # after a write: only the new memory is re-tokenized
    cold = []
    for i, q in enumerate(queries):
        srv.add_memory(f"scale note {i}: one more deploy rollback remark", user_id=ds.UID)
        t = time.perf_counter()
        srv._recall_context_impl(q, user_id=ds.UID, record_access=False)
        cold.append((time.perf_counter() - t) * 1000)
    out["first_build_recall_ms"] = round(first_build, 1)
    warm_recall, warm_search, sizes = [], [], {"search": [], "recall": [], "legacy": []}
    toks = {"search": [], "recall": [], "legacy": []}
    for _ in range(3):
        for q in queries:
            t = time.perf_counter()
            d = srv._recall_context_impl(q, user_id=ds.UID, record_access=False)
            warm_recall.append((time.perf_counter() - t) * 1000)
            rt = srv._render_recall_text(d)
            sizes["recall"].append(len(rt))
            toks["recall"].append(estimate_tokens(rt))
            t = time.perf_counter()
            s = srv.search_memories(q, user_id=ds.UID)
            warm_search.append((time.perf_counter() - t) * 1000)
            sizes["search"].append(len(s))
            toks["search"].append(estimate_tokens(s))
    srv._PIPELINE = "legacy"
    warm_legacy = []
    for _ in range(3):
        for q in queries:
            t = time.perf_counter()
            s = srv.search_memories(q, user_id=ds.UID)
            warm_legacy.append((time.perf_counter() - t) * 1000)
            if len(sizes["legacy"]) < len(queries):
                sizes["legacy"].append(len(s))
                toks["legacy"].append(estimate_tokens(s))
    srv._PIPELINE = "v2"
    out["warm_legacy_search_ms"] = {
        "p50": round(statistics.median(warm_legacy), 1),
        "p95": round(sorted(warm_legacy)[int(0.95 * (len(warm_legacy) - 1))], 1)}
    out.update({
        "recall_after_write_ms": {"p50": round(statistics.median(cold), 1),
                                  "max": round(max(cold), 1)},
        "warm_recall_ms": {"p50": round(statistics.median(warm_recall), 1),
                           "p95": round(sorted(warm_recall)[int(0.95 * (len(warm_recall) - 1))], 1)},
        "warm_search_ms": {"p50": round(statistics.median(warm_search), 1),
                           "p95": round(sorted(warm_search)[int(0.95 * (len(warm_search) - 1))], 1)},
        "output_chars_mean": {k: round(statistics.fmean(v)) for k, v in sizes.items()},
        "output_tokens_est_mean": {k: round(statistics.fmean(v)) for k, v in toks.items()},
    })
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
