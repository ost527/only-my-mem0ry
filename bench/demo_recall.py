#!/usr/bin/env python3
"""Before/after demo on the synthetic corpus (isolated temp store, offline).

Prints what the SAME question returns from search_memories with the legacy
pipeline (pre-v2 ranking, project tag only) and from recall_context. Writes
nothing outside a temp dir.

    .venv/bin/python bench/demo_recall.py > bench/results/demo.txt
"""
import os
import sys
import shutil
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bench_recall as br  # noqa: E402
import recall_dataset as ds  # noqa: E402

QUESTIONS = [
    ("nova-recall에서 임베딩 모델은 어떤 걸 비교했지?", "nova-recall", ""),
    ("harbor-cms 페이지 캐시는 뭘 써?", "harbor-cms", ""),
    ("ledger-bot 1회 주문 한도는?", "ledger-bot", "2026-08-15"),
    ("harbor-cms CDN은 어디 걸 쓰지?", "harbor-cms", ""),
]


def main():
    tmp = tempfile.mkdtemp(prefix="omm-demo-")
    try:
        br._isolate(tmp, projects=True, reranker="")
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "server"))
        import mem0_mcp_server as srv
        br.seed(srv, relations=False)
        for q, project, as_of in QUESTIONS:
            print("=" * 100)
            print(f"Q: {q}   (project={project}{', as_of=' + as_of if as_of else ''})")
            srv._PIPELINE = "legacy"
            old = srv.search_memories(q, user_id=ds.UID, tags=project)
            print(f"\n--- before: search_memories(tags='{project}')  [pre-v2 pipeline]  "
                  f"{len(old)} chars")
            print(old)
            srv._PIPELINE = "v2"
            data = srv._recall_context_impl(q, project=project, user_id=ds.UID, as_of=as_of,
                                            record_access=False)
            new = srv._render_recall_text(data)
            print(f"--- after: recall_context(project='{project}'{', as_of=' + repr(as_of) if as_of else ''})"
                  f"  {len(new)} chars, no_answer={data['no_answer']}")
            print(new)
            print()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
