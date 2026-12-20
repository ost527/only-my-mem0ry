# AGENTS.md — only-my-mem0ry

## Verify before finishing
- `.venv/bin/ruff check server tests bench`
- `.venv/bin/python -m pytest` — unit + integration + real-MCP e2e (`tests/test_mcp_e2e.py`
  starts an HTTP backend and the stdio proxy on a free port with a temp store); ~2 min.
  CI installs only pytest + ruff, so runtime-dependent tests skip themselves there.
- Ranking changes: `.venv/bin/python server/eval_recall.py` (legacy eval, must not regress) and
  `bench/bench_recall.py run ...` before/after (see `docs/recall-v2.ko.md` §5.4). Compare against
  `git archive main server` output, same machine, and look at the holdout sets, not only `main`.

## Isolation rules (never touch the live store)
- Any process that imports `server/mem0_mcp_server.py` opens a store: point `MEM0_CHROMA_PATH`,
  `MEM0_DIR` (mem0's own state) and, if needed, `MEM0_META_FILE`/`MEM0_AUX_DB`/`MEM0_PROJECTS_FILE`
  into a temp dir, and set `MEM0_TELEMETRY=False`, `HF_HUB_OFFLINE=1`. `tests/conftest.py`
  and `bench/bench_recall.py::_isolate` do this.
- The live backend is the launchd agent `com.only-my-mem0ry.server` on 127.0.0.1:8765 using
  `~/.only-my-mem0ry`; do not restart it or write to that store without explicit approval.
  Offline tools must hold the single-writer lock (`mem0_store.acquire_single_writer_lock`).

## Design rules
- No second LLM, no network at runtime (models load with local files only), deterministic.
- Per-memory metadata goes in the sidecar (`memory_meta.json`, `load_meta` setdefaults, no
  migrations); event-like data (feedback, proposals, relations) in `memory_aux.sqlite3`.
- Existing tools keep their exact text output; new tools return `ToolResult` with
  `structured_content` + an explicit `output_schema` (`server/mem0_schemas.py`).
- Pure logic lives in stdlib-only modules (`mem0_text`, `mem0_recall`, `mem0_budget`,
  `mem0_lifecycle`, `mem0_projects`, `mem0_aux`, `mem0_graph`, `mem0_consolidate`) with unit tests;
  `mem0_mcp_server.py` is the glue. `MEM0_RECALL_PIPELINE=legacy` must keep the pre-v2 path intact.
- Consolidation is proposal-only: apply only on explicit approval, never delete, never change pins.
