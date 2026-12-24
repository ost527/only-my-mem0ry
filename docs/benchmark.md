# Benchmark: public `main` vs recall v2

We compared public `main` (`b8463e2`) with recall v2 before the latency work
(`a057eab`) and with v0.10.0, all on the same machine, Python environment,
embedding model, synthetic store and workload. The numbers come from two
measurements:

| | measured on | code in the v0.10.0 column |
|---|---|---|
| **Answers and tokens:** which memory is found, what is shown, how many tokens it costs | 2026-12-24 | the released code (`git rev-parse HEAD:server` prints `15efd1a333c5…`) |
| **Times:** latency, cold start, concurrency | 2026-12-21 | the release candidate `2803a33`. Its `server/` tree is the one in the first v0.10.0 commit (`69c177b`); review fixes changed parts of it later |

The times were not measured again with the released code, so their columns say
"candidate". The raw data of the three-way comparison is in
[`bench/results/public/`](../bench/results/public/).
[Retrieval quality](#retrieval-quality) also links to the earlier development runs.
No real memory, personal data or anything derived from a private store was used.

## Summary

| | main `b8463e2` | v2 `a057eab` | v0.10.0 |
|---|---|---|---|
| Correct memory ranked first, 2,314-memory store, `search_memories` (holdout 3 test, n=11) | 0.55 | 1.00 | 1.00 |
| Same, `recall_context` (n=11) | n/a | 0.82 | First development run 0.91 (10/11) → 1.00 (11/11) on the same test after a glossary fix for the missed question † |
| Correct memory ranked first, `search_memories`, small sets (main n=56 / holdout 1 n=20 / holdout 2 n=16) | 0.43 / 0.55 / 0.44 | 0.96 / 0.55 / 0.62 | 0.96 / 0.55 / 0.62 |
| Unanswerable questions declined by `recall_context` · memories still shown per question (holdout 3 test, n=6) | n/a | 5 / 6 · 0.3 | 5 / 6 · 3.0, marked as weak matches |
| `search_memories` warm p50 / p95, ms | 289–291 / 344–416 | 112–113 / 190–198 | candidate: 52–53 / 93–100 |
| `recall_context` warm p50 / p95, ms | n/a | 148–149 / 173–186 | candidate: 71–72 / 91–95 |
| Start → first valid answer, as shipped, s | 12.5–13.6 | 12.8–13.2 | candidate: 8.2–8.3 |
| Start → first valid answer, Hugging Face offline for all, s | 7.6 | 8.1 | candidate: 8.2–8.3 |
| 4 clients + 1 writer, p50 / p95, ms | 1,219–1,260 / 1,322–1,323 | 704–772 / 1,226–1,252 | candidate: 306–312 / 613 |
| `search_memories`, broad Korean question: text block / everything sent, tokens (o200k) | 3,288 / 6,584 | 3,934 / 7,876 | 1,532 / 3,073 |
| Tool definitions the model sees, tokens (o200k) | 3,639 (16 tools) | 6,247 (27 tools) | 4,814 (27 tools); 3,455 with `MEM0_TOOLSET=lean` (19) |

Time ranges are min–max over two runs per version; "candidate" marks the times that
are not from the released code (see above). "n/a" means the version does not have
the feature.

† The independent 10/11 comes from an earlier development build. All later runs
used the updated glossary on the same questions.

## What was compared

| | |
|---|---|
| Versions | `main` at measurement time = `b8463e2c27d8`; `a057eab427d7` = recall v2 as pushed, before the latency work; v0.10.0 answer/token rows = reviewed candidate `server/` tree `15efd1a333c5`; the final release adds later state, consolidation, transport and maintenance safety fixes. For the times, candidate = frozen revision `2803a33efe45`, whose `server/` tree is the one in the first v0.10.0 commit `69c177b76ebc` |
| Machine | Apple M1 Max (8 performance + 2 efficiency cores), 64 GB, arm64; macOS 27.2.1 (times: 27.2) |
| Software, answers and tokens | Python 3.13.3, fastmcp 3.4.16, mcp 1.30.0, mem0ai 2.0.4, chromadb 1.5.9, sentence-transformers 5.7.0, transformers 5.27.1, torch 2.16.0, numpy 2.5.5 |
| Software, times | Python 3.14.4, fastmcp 3.4.2, mcp 1.27.2, mem0ai 2.0.4, chromadb 1.5.9, sentence-transformers 5.5.1, transformers 5.10.2, torch 2.12.0, numpy 2.4.6 |
| Embedder | `intfloat/multilingual-e5-small` @ `614241f622f5`, on MPS, identical for all versions |
| Path measured | a real HTTP backend (`mem0_mcp_server.py`, `MEM0_MCP_TRANSPORT=http`) on a free localhost port, reached through each version's own per-client stdio proxy (`mem0_proxy.py`) by a FastMCP client: the same path an MCP client uses |
| Configuration | Each version's defaults at measurement time, plus `MEM0_TELEMETRY=False` for all (main does not default it off). The timed candidate therefore used `MEM0_PROXY_REUSE_SESSION=1`; the reviewed release defaults this to `0` after concurrent oversized-request testing, so the proxy latency/concurrency figures are an opt-in session-reuse measurement, not the final safe default. Cold start is reported twice: as shipped with the network available, and with `HF_HUB_OFFLINE=1` for every version. Answers and tokens: `HF_HUB_OFFLINE=1` for every version, which does not change them |
| Run order of the times | One run at a time, interleaved `main, a057eab, candidate, candidate, a057eab, main`. Each run starts from a fresh copy of the same store |
| Host load during the times | Not an idle host: macOS background services kept 1-minute load averages at about 4–8 (recorded per run in the result files). Interleaving spreads that across versions, so read the times as comparative |

## Data, splits and metrics

All data is synthetic and fictional, written for this project. It is
de-identified (example.test hosts, documentation IP ranges, made-up project names).

- **Store at scale:** `bench/synth_corpus.py` (2,300 long Korean/English notes,
  mean 993 characters, with identifiers, paths, ports and error codes, plus
  archived versions and usage stats: a 3.7 MB sidecar) plus the 14 labeled
  memories of **holdout 3** (`bench/recall_holdout3.py`), 2,314 memories in total.
  Holdout 3 has 28 questions: 18 with an answer (Korean questions about English
  records under an old project name 5, exact identifiers 5, look-alike projects
  3, general 5) and 10 "weak-only" questions whose words match stored notes but
  whose fact is not stored. It is split into tune (11) and test (17), and was
  frozen before any of the latency work.
- **Small sets** (in-process, earlier and frozen): `main` (318 memories, 72
  questions), holdout 1 (28), holdout 2 (23); see `docs/recall-v2.ko.md` §5. The
  main set was written alongside v2 and flatters it; holdouts 1 and 2 are no
  longer fully blind after earlier fixes.
- **hit@1 / hit@3 / MRR:** over questions that have an answer. **Declined**, for
  questions without one: the answer showed nothing, or only memories marked as weak
  matches (`no_answer=true` in `recall_context`). Earlier versions of this page
  counted a `search_memories` answer as declined only when it was empty; `main` and
  `a057eab` do not mark anything in search, so for them nothing changed.
  **Shown per question:** how many memories a question without an answer still
  returned, weak matches included.
- **Latency:** wall time per MCP call seen by the client through the proxy,
  including the Python client's own validation of structured results. p50/p95
  over n calls per run.
- **Cold start:** backend process spawn → port listening, and spawn → first
  valid answer through a newly started proxy (`recall_context` where it exists,
  otherwise `search_memories`). "Restart" repeats this after SIGTERM; the
  candidate then has its on-disk index cache.
- **Tokens:** measured with tiktoken 0.12.0 (`o200k_base`, `cl100k_base`) and
  the embedder's XLM-R tokenizer. Three different things are counted:
  - the **text block** of a tool result;
  - **everything sent** in a result: the text block plus `structuredContent`
    serialized as JSON;
  - the **tool definitions**: name, description and inputSchema (what models
    are shown), and the full `tools/list` payload including outputSchema.
  What a model actually pays depends on the client: one that forwards only the
  text block pays the first, one that forwards both pays the second. Numbers
  from the server's own heuristic estimator are labelled *estimate*.

## Latency

All times on this page are from the 2026-12-21 measurement with the release candidate.

Warm calls through the stdio proxy (ms, p50 / p95, min–max over 2 runs):

| call | n per run | main `b8463e2` | v2 `a057eab` | v2 candidate |
|---|---|---|---|---|
| `tools/list` | 20 | 22 / 24 | 24–25 / 33–34 | 12–13 / 14–15 |
| `search_memories` | 76 | 289–291 / 344–416 | 112–113 / 190–198 | 52–53 / 93–100 |
| `search_memories(tags=project)` | 38 | 291–293 / 310–406 | 93–95 / 108–111 | 35–36 / 39 |
| `recall_context(project)` | 76 | n/a | 148–149 / 173–186 | 71–72 / 91–95 |
| `get_memories` (1 id) | 20 | n/a | 58–59 / 63–71 | 21–22 / 23–24 |
| `project_aliases` (no-op read) | 20 | n/a | 31 / 33–44 | 12 / 14 |

Cold start (s):

| | | main `b8463e2` | v2 `a057eab` | v2 candidate |
|---|---|---|---|---|
| as shipped | spawn → listening | 10.8–11.8 | 10.6–10.9 | 5.8–5.9 |
| as shipped | spawn → first valid answer (first start) | 12.5–13.6 | 12.8–13.2 | 8.2–8.3 |
| as shipped | restart → first valid answer | 11.9–12.1 | 13.1–13.2 | 6.8–6.9 |
| as shipped | first call after restart (ms) | 576–577 | 1,478–1,503 | 217–225 |
| HF offline for all | spawn → listening | 5.9 | 5.8–5.9 | 5.8–6.0 |
| HF offline for all | spawn → first valid answer (first start) | 7.6 | 8.1 | 8.2–8.3 |
| HF offline for all | restart → first valid answer | 7.0–7.1 | 8.1–8.2 | 6.7–6.8 |

Most of the as-shipped start-up gain comes from not querying the Hugging Face Hub
when the model is already cached. With the Hub offline for every version, a first
start is not faster: the candidate's first valid answer (8.2–8.3 s) is about
0.6 s behind `main` (7.6 s). On restart, the candidate reloads its index cache
instead of re-tokenizing every memory (6.7–6.8 s vs 8.1–8.2 s for `a057eab`).
`main` has no recall index to build, and its first answer is a `search_memories`
call.

Concurrency: 4 clients × 8 calls (search / recall) plus 1 writer × 10
`add_memory`, against one backend:

| | main `b8463e2` | v2 `a057eab` | v2 candidate |
|---|---|---|---|
| latency p50 / p95 (ms) | 1,219–1,260 / 1,322–1,323 | 704–772 / 1,226–1,252 | 306–312 / 613 |
| wall time (s) | 11.1–11.3 | 7.5–7.9 | 3.8–3.9 |
| writes readable · persisted after restart | 10/10 · 10/10 | 10/10 · 10/10 | 10/10 · 10/10 |
| backend log exceptions per run | 4–6 | 10–15 | 0 |

The exceptions in `main` and `a057eab` come from the MCP streamable-HTTP
transport while proxies open and close a session for every call. In those runs
they did not fail any call. The timed candidate reused one session. A later review
found that an oversized concurrent request could poison the other calls sharing
that session, so the release defaults to independent per-call sessions; set
`MEM0_PROXY_REUSE_SESSION=1` only for non-overlapping calls to reproduce these
proxy timings.

## Retrieval quality

Holdout 3 at scale (2,314 memories), two runs per version:

| tool · split | metric | main `b8463e2` | v2 `a057eab` | v0.10.0 |
|---|---|---|---|---|
| `search_memories` · tune (n=7) | hit@1 / hit@3 / MRR | 0.57 / 0.57 / 0.57 | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 |
| `search_memories` · test (n=11) | hit@1 / hit@3 / MRR | 0.55 / 0.55–0.64 / 0.55–0.59 ‡ | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 |
| `search_memories` · weak-only tune (n=4) | declined · shown per question | 2/4 · 2.8 | 0/4 · 3.8 | 0/4 · 3.8 |
| `search_memories` · weak-only test (n=6) | declined · shown per question | 2/6 · 2.7 | 0/6 · 4.0 | 0/6 · 4.3 |
| `recall_context` · tune (n=7) | hit@1 / hit@3 / MRR | n/a | 0.71 / 0.71 / 0.71 | 1.00 / 1.00 / 1.00 |
| `recall_context` · test (n=11) | hit@1 / hit@3 / MRR | n/a | 0.82 / 0.82 / 0.82 | 1.00 / 1.00 / 1.00 after the glossary fix † |
| `recall_context` · weak-only tune (n=4) | declined · shown per question | n/a | 4/4 · 0.5 | 4/4 · 3.0 |
| `recall_context` · weak-only test (n=6) | declined · shown per question | n/a | 5/6 · 0.3 | 5/6 · 3.0 |

† In the [first development run](../bench/results/e2e-new-run1.json),
`recall_context` scored 10/11 (0.91) on the answerable test questions.
The only miss was [`w2`](../bench/recall_holdout3.py), a Korean question about
exchange rates in the test split. After seeing it, we added `환율/fx` to the
glossary. The [second run](../bench/results/e2e-new-run2.json), the release
candidate and the released code scored 11/11 (1.00) on those same questions. Only
the first result was independent. `search_memories` scored 11/11 both
before and after the glossary change.

‡ `main` ranks by Chroma's approximate (HNSW) index alone, so its order can change
between server starts: one test question was not found in the first run and second in
the other, and an earlier matrix on the same data had 0.64 / 0.73 / 0.68. The other
two versions gave the same answers in both runs. The questions `main` misses are
mostly Korean questions about English records stored under an old project name; `main`
has no project aliases or cross-language matching.

**What v0.10.0 shows when nothing matches well.** Earlier v2 code answered "not
stored" as soon as no memory passed its relevance check, and that was wrong for some
stored facts. v0.10.0 shows the closest memories instead, up to three, marked as weak
matches, and says that they may be off-topic. `no_answer` stays true. The answers
above are declined as often as before, but a question without an answer now returns
about three memories instead of fewer than one.

Small frozen sets (in-process; hit@1 / hit@3 / MRR · share of no-answer
questions declined):

| set · tool | main `b8463e2` | v2 `a057eab` | v0.10.0 |
|---|---|---|---|
| main (n=56, no-answer n=12) · `search_memories` | 0.43 / 0.54 / 0.50 · 0.00 | 0.96 / 1.00 / 0.98 · 0.25 | 0.96 / 1.00 / 0.98 · 0.33 |
| main · `search_memories(tags=project)` | 0.39 / 0.55 / 0.48 · 0.00 | 0.95 / 0.98 / 0.96 · 0.00 | 0.95 / 0.98 / 0.96 · 0.08 |
| main · `recall_context` | n/a | 0.95 / 1.00 / 0.97 · 0.67 | 0.95 / 1.00 / 0.97 · 0.75 |
| holdout 1 (n=20, no-answer n=6) · `search_memories` | 0.55 / 0.70 / 0.62 · 0.00 | 0.55 / 0.75 / 0.64 · 0.50 | 0.55 / 0.75 / 0.64 · 0.67 |
| holdout 1 · `search_memories(tags=project)` | 0.55 / 0.75 / 0.68 · 0.00 | 0.65 / 0.90 / 0.79 · 0.00 | 0.65 / 0.90 / 0.79 · 0.17 |
| holdout 1 · `recall_context` | n/a | 0.60 / 0.70 / 0.65 · 0.67 | 0.60 / 0.70 / 0.65 · 0.83 |
| holdout 2 (n=16, no-answer n=6) · `search_memories` | 0.44 / 0.75 / 0.57 · 0.00 | 0.62 / 0.69 / 0.66 · 0.33 | 0.62 / 0.81 / 0.72 · 0.50 |
| holdout 2 · `search_memories(tags=project)` | 0.38 / 0.69 / 0.54 · 0.00 | 0.62 / 0.75 / 0.71 · 0.00 | 0.62 / 0.75 / 0.71 · 0.17 |
| holdout 2 · `recall_context` | n/a | 0.62 / 0.69 / 0.66 · 0.50 | 0.62 / 0.81 / 0.72 · 0.67 |

## Tokens

Measured tokens (o200k_base / cl100k_base / XLM-R). The last column is v0.10.0
with the explicit text-only opt-in (`MEM0_WRAP_TEXT_RESULTS=0`), which is **not** the
default. Memory ids are random, so counts of answers move by about 1% from run to run:

| what | counted | main `b8463e2` | v2 `a057eab` | v0.10.0 (default) | v0.10.0, text-only opt-in |
|---|---|---|---|---|---|
| tool definitions | name + description + inputSchema (what the model sees) | 3,639 / 3,650 / 5,163 | 6,247 / 6,251 / 8,956 | 4,814 / 4,805 / 7,161 | 4,814 / 4,805 / 7,161 |
| `tools/list` payload | the above + outputSchema | 4,248 / 4,259 / 6,235 | 8,911 / 8,914 / 13,345 | 7,509 / 7,499 / 11,598 | 6,915 / 6,905 / 10,572 |
| `search_memories`, holdout 3 (n=28), mean | text block | 1,074 / 1,230 / 1,192 | 937 / 1,066 / 1,033 | 640 / 690 / 698 | 640 / 690 / 698 |
| same, max | text block | 4,773 / 6,032 / 4,981 | 6,170 / 8,185 / 6,796 | 1,564 / 1,858 / 1,779 | 1,564 / 1,858 / 1,779 |
| same, mean | everything sent | 2,156 / 2,467 / 2,406 | 1,881 / 2,140 / 2,094 | 1,289 / 1,389 / 1,423 | 640 / 690 / 698 |
| `recall_context`, holdout 3 (n=28), mean | text block | n/a | 313 / 338 / 340 | 434 / 465 / 463 | 434 / 465 / 463 |
| same, mean | everything sent | n/a | 839 / 886 / 985 | 1,168 / 1,226 / 1,358 | 1,168 / 1,226 / 1,358 |
| `search_memories`, broad Korean question | text block | 3,288 / 4,295 / 3,346 | 3,934 / 5,097 / 4,063 | 1,532 / 1,931 / 1,601 | 1,532 / 1,931 / 1,601 |
| same | everything sent | 6,584 / 8,598 / 6,733 | 7,876 / 10,202 / 8,167 | 3,073 / 3,871 / 3,232 | 1,532 / 1,931 / 1,601 |
| `search_memories`, broad English question | text block | 2,243 / 2,324 / 2,643 | 2,927 / 3,054 / 3,499 | 1,524 / 1,556 / 1,763 | 1,524 / 1,556 / 1,763 |
| same | everything sent | 4,494 / 4,656 / 5,327 | 5,862 / 6,116 / 7,039 | 3,057 / 3,121 / 3,556 | 1,524 / 1,556 / 1,763 |

- **Smaller text answers** come from `search_memories` capping memory text at
  1,500 *estimated* tokens. Long memories are cut to key sentences with
  `[+N chars: get_memories("id")]`, and results past the budget are listed by id;
  `full_text=True` returns exactly the previous output.
- **The duplicate copy is still sent by default.** All three versions send each
  text-tool answer twice: once as text and once as
  `structuredContent {"result": …}` under a declared outputSchema. That is why
  "everything sent" is about twice the text block. v0.10.0 keeps this by default for
  compatibility. Only the opt-in drops the copy.
- **`recall_context` costs more than in `a057eab` when nothing matches well**, because
  it now shows the closest memories: 374 instead of 81 tokens (o200k, text block, mean)
  for the 10 questions without an answer, and 468 instead of 442 for the 18 with one.

`recall_context` budgets on the broad questions (v0.10.0; *estimate* →
measured o200k / cl100k / XLM-R):

| question · `token_budget` · `budget_scope` | text | structured JSON |
|---|---|---|
| Korean · 600 · text | 580 → 537 / 671 / 569 | 914 → 942 / 1,070 / 1,081 |
| Korean · 1200 · text | 1,183 → 1,089 / 1,386 / 1,149 | 1,423 → 1,470 / 1,761 / 1,670 |
| Korean · 600 · both | 389 → 365 / 433 / 379 | 592 → 583 / 647 / 706 |
| English · 1200 · text | 1,199 → 1,086 / 1,118 / 1,239 | 1,446 → 1,475 / 1,502 / 1,767 |
| English · 1200 · both | 1,019 → 930 / 954 / 1,054 | 1,197 → 1,208 / 1,228 / 1,478 |

The default scope bounds the text. `budget_scope="both"` bounds the JSON payload
as well; in `a057eab` it went over, for example 758 at a 600 budget. Estimates
hold the budget, but cl100k counts Korean about 15–20% higher and XLM-R counts
JSON higher.

## Compatibility

Checked with the released code on 2026-12-24
([raw output](../bench/results/public/upgrade-open-sessions.txt)).

**Upgrading while sessions are open.** Each client session stayed open, with
its proxy, while the backend was switched from the old version to v0.10.0 on the
same store and port. Before the client listed the tools again, every path passed
search, `add_memory`, `recall_context` and `get_memories` (where the old version had
them) and a backend restart; after that, listing the tools again and a fresh session.
Every add was stored exactly once:

| open session: proxy · old backend → v0.10.0 | before re-listing tools | each add stored |
|---|---|---|
| `main` proxy · `main` | search ✓ add ✓ | once (3/3) |
| `a057eab` proxy · `a057eab` | search ✓ add ✓ recall ✓ | once (3/3) |
| v0.10.0 proxy · `a057eab` | search ✓ add ✓ recall ✓ | once (3/3) |
| v0.10.0 proxy · `main` | search ✓ add ✓ | once (3/3) |

This works because the text tools keep the wrapped `outputSchema` that older
versions declared, and because the structured tools only gained optional fields. MCP
clients cache a tool's outputSchema from `tools/list`, and if a result lacks the
structured content they reject it: "outputSchema defined but no structured output
returned".

**The text-only opt-in breaks open sessions.** In the same test with
`MEM0_WRAP_TEXT_RESULTS=0`, the open session's search and add failed until it
re-listed the tools. The add had still been stored even though it was reported
as an error, so a client that retries would store it twice. Turn the opt-in on
only while no MCP client is running, then start the clients.

Mixed versions work in all four directions: the v0.10.0 proxy with an `a057eab` or
`main` backend (no `/health`, so a new session per call as before), and an `a057eab`
or `main` proxy with the v0.10.0 backend. The format of the stored memories did not
change, and the files that v0.10.0 adds next to them are ignored by older versions, so
rollback needs no data migration. Existing tool names and parameters are kept;
`search_memories` gained `full_text`.

## Regressions and limitations

- **Tool definitions** cost 1,175 o200k tokens more than `main`, because there
  are 11 more tools. `MEM0_TOOLSET=lean` (19 tools) is 3,455, below `main`.
- **Duplicated answers:** by default, text-tool answers are still sent twice
  (text + `structuredContent`), as in `main`. Halving that needs the opt-in and
  a fresh client start.
- **Questions without an answer** now show about three memories, marked as weak
  matches, where `a057eab` mostly showed none, and cost more tokens for it
  (`recall_context`: 374 instead of 81, o200k, text block, mean of 10 questions). The
  client has to judge whether one of them states the answer.
- **`search_memories(tags=…)`** browses the whole tagged bucket, so weak-only
  questions show 3.8–4.3 results versus 2.7–2.8 in `main`, and in holdout 3 none of
  them is declined (`main` 4 of 10). `recall_context` is the path that declines them.
- **Holdout 1** `search_memories` hit@1 is unchanged from `main` (0.55);
  holdout 2 recall is 0.62.
- **Cold start**, with the Hub offline for everyone, is not faster than `main`:
  the first answer comes about 0.6 s later; most of the time is ML library
  import and model load (about 5–6 s).
- **Token budgets** are estimates; real tokenizers differ (see above).
- One weak-only question about "user preferences" is still answered with an
  unrelated preference as a strong match, in both v2 versions.
- All quality sets are synthetic and written by the maintainers. Results on a
  real store will differ. The effect on a real store was not measured here.

## Reproduce

```bash
bench/run_public_benchmark.sh /tmp/omm-public-benchmark
```

Run it from a checkout of this release. The third version defaults to `HEAD`, the
released code; pass `69c177b` as the second argument to run the candidate the times
were measured on (`git fetch origin pull/1/head` if your clone does not have it).
The script exports the three server versions with `git archive`, builds the
synthetic store once (about 10 minutes), runs the matrix above one run at a time,
and collects the exact MCP results for the token tables
(`bench/public_report.py --gen-broad`, which includes the text-only opt-in). It
then prints the tables. For the measured token counts it prints three more
commands: tiktoken in a throwaway venv, then the XLM-R count. The pieces can also
be run by hand:

```bash
.venv/bin/python bench/bench_e2e.py build --server-dir server --out /tmp/store
.venv/bin/python bench/bench_e2e.py run --server-dir server --store /tmp/store --label cand --out /tmp/cand.json
.venv/bin/python bench/bench_recall.py run --dataset holdout2 --modes search,search_scoped,recall --out /tmp/h2.json
```

Result files in `bench/results/public/`:

- 2026-12-24: `h3-<version>.json` and `h3-<version>-2.json` (holdout 3 at scale, two
  runs), `q-<set>-<version>.json` (small sets, without their latencies), `tok.json`
  (measured token counts per answer), `upgrade-open-sessions.txt` (the compatibility
  run);
- 2026-12-21: `e2e-<version>-<run>.json` (warm, cold, concurrency; their holdout 3
  rows are not used here), `off-*.json` (Hugging Face offline cold start);
- `report.json`: all of it together.
