# Benchmark: public `main` vs recall v2

We compared `main` at measurement time (`b8463e2`) with recall v2 before the
latency work (`a057eab`) and the v2 release candidate (`2803a33`). All three
were measured on the same machine, Python environment, embedding model,
synthetic store and workload. The three-way comparison is recorded in
[`bench/results/public/`](../bench/results/public/). The candidate already has
the glossary fix in place; [Retrieval quality](#retrieval-quality) also
links to the earlier development runs. No real memory, personal data or
anything derived from a private store was used.

Measured on 2026-12-21, before release. **The candidate is not the released code,
byte for byte:** its `server/` tree is the one in the first v0.10.0 commit
(`69c177b`), and review fixes changed parts of it after that. The tables keep the
numbers measured then; [Released code](#released-code) says what was measured
again and what differs. Text tools keep their previous answer format by default
(see [Tokens](#tokens) and [Compatibility](#compatibility)).

## Summary

| | main `b8463e2` | v2 `a057eab` | v2 candidate |
|---|---|---|---|
| Correct memory ranked first, 2,314-memory store, `search_memories` (holdout 3 test, n=11) | 0.55 ‡ | 1.00 | 1.00 |
| Same, `recall_context` (n=11) | n/a | 0.82 | First development run 0.91 (10/11) → 1.00 (11/11) on the same test after a glossary fix for the missed question † |
| Correct memory ranked first, `search_memories`, small sets (main n=56 / holdout 1 n=20 / holdout 2 n=16) | 0.43 / 0.55 / 0.44 | 0.96 / 0.55 / 0.62 | 0.96 / 0.55 / 0.62 |
| Unanswerable questions declined by `recall_context` (holdout 3 test, n=6) | n/a | 5 / 6 | 5 / 6 |
| `search_memories` warm p50 / p95, ms | 289–291 / 344–416 | 112–113 / 190–198 | 52–53 / 93–100 |
| `recall_context` warm p50 / p95, ms | n/a | 148–149 / 173–186 | 71–72 / 91–95 |
| Start → first valid answer, as shipped, s | 12.5–13.6 | 12.8–13.2 | 8.2–8.3 |
| Start → first valid answer, Hugging Face offline for all, s | 7.6 | 8.1 | 8.2–8.3 |
| 4 clients + 1 writer, p50 / p95, ms | 1,219–1,260 / 1,322–1,323 | 704–772 / 1,226–1,252 | 306–312 / 613 |
| `search_memories`, broad Korean question: text block / everything sent, tokens (o200k) | 3,287 / 6,582 | 3,937 / 7,882 | 1,544 / 3,097 |
| Tool definitions the model sees, tokens (o200k) | 3,639 (16 tools) | 6,247 (27 tools) | 4,798 (27 tools); 3,466 with `MEM0_TOOLSET=lean` (19) |

Ranges are min–max over two runs per version. "n/a" means the version does not
have the feature.

† The independent 10/11 comes from an earlier development build. Both
candidate runs used the updated glossary on the same questions.

‡ `main` uses Chroma's approximate (HNSW) index and its ranking varied between
server starts: 0.55 in both runs here, 0.64 in an earlier matrix on the same data.

## What was compared

| | |
|---|---|
| Versions | `main` at measurement time = `b8463e2c27d8`; `a057eab427d7` = recall v2 as pushed, before the latency work; candidate = the frozen revision `2803a33efe45`, whose `server/` tree is the one in the first v0.10.0 commit `69c177b76ebc` |
| Machine | Apple M1 Max (8 performance + 2 efficiency cores), 64 GB, macOS 27.2, arm64 |
| Software | Python 3.14.4, fastmcp 3.4.2, mcp 1.27.2, mem0ai 2.0.4, chromadb 1.5.9, sentence-transformers 5.5.1, transformers 5.10.2, torch 2.12.0, numpy 2.4.6 |
| Embedder | `intfloat/multilingual-e5-small` @ `614241f622f5`, on MPS, identical for all versions |
| Path measured | a real HTTP backend (`mem0_mcp_server.py`, `MEM0_MCP_TRANSPORT=http`) on a free localhost port, reached through each version's own per-client stdio proxy (`mem0_proxy.py`) by a FastMCP client: the same path an MCP client uses |
| Configuration | Each version's defaults ("as shipped"), plus `MEM0_TELEMETRY=False` for all (main does not default it off). Cold start is reported twice: as shipped with the network available, and with `HF_HUB_OFFLINE=1` for every version |
| Run order | One run at a time, interleaved `main, a057eab, candidate, candidate, a057eab, main`. Each run starts from a fresh copy of the same store |
| Host load | Not an idle host: macOS background services kept 1-minute load averages at about 4–8 during these runs (recorded per run in the result files). Interleaving spreads that across versions, so read the times as comparative |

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
- **hit@1 / hit@3 / MRR:** over questions that have an answer. **Declined:**
  `recall_context` returned `no_answer=true` for a weak-only question.
  **Shown per question:** how many memories a weak-only question still
  returned.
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
they did not fail any call. The candidate's proxy keeps one session.

## Retrieval quality

Holdout 3 at scale (2,314 memories):

| tool · split | metric | main `b8463e2` | v2 `a057eab` | v2 candidate |
|---|---|---|---|---|
| `search_memories` · tune (n=7) | hit@1 / hit@3 / MRR | 0.57 / 0.57 / 0.57 | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 |
| `search_memories` · test (n=11) | hit@1 / hit@3 / MRR | 0.55 / 0.64 / 0.59 ‡ | 1.00 / 1.00 / 1.00 | 1.00 / 1.00 / 1.00 |
| `search_memories` · weak-only tune / test (n=4 / 6) | results shown per question | 2.8 / 2.7 | 3.8 / 4.0 | 3.8 / 4.0 |
| `recall_context` · tune (n=7) | hit@1 / hit@3 / MRR | n/a | 0.71 / 0.71 / 0.71 | 1.00 / 1.00 / 1.00 |
| `recall_context` · test (n=11) | hit@1 / hit@3 / MRR | n/a | 0.82 / 0.82 / 0.82 | 1.00 / 1.00 / 1.00 after the glossary fix † |
| `recall_context` · weak-only tune (n=4) | declined · shown per question | n/a | 4/4 · 0.5 | 4/4 · 0.5 |
| `recall_context` · weak-only test (n=6) | declined · shown per question | n/a | 5/6 · 0.3 | 5/6 · 0.2 |

† In the [first development run](../bench/results/e2e-new-run1.json),
`recall_context` scored 10/11 (0.91) on the answerable test questions.
The only miss was [`w2`](../bench/recall_holdout3.py), a Korean question about
exchange rates in the test split. After seeing it, we added `환율/fx` to the
glossary. The [second run](../bench/results/e2e-new-run2.json) and both
release-candidate runs scored 11/11 (1.00) on those same questions. Only
the first result was independent. `search_memories` scored 11/11 both
before and after the glossary change.

‡ 0.64 / 0.73 / 0.68 in an earlier matrix (approximate index; see the summary).
The questions `main` misses are mostly Korean questions about English records
stored under an old project name; `main` has no project aliases or
cross-language matching.

Small frozen sets (in-process; hit@1 / hit@3 / MRR · share of no-answer
questions declined):

| set · tool | main `b8463e2` | v2 `a057eab` | v2 candidate |
|---|---|---|---|
| main (n=56, no-answer n=12) · `search_memories` | 0.43 / 0.54 / 0.50 · 0.00 | 0.96 / 1.00 / 0.98 · 0.25 | 0.96 / 1.00 / 0.98 · 0.25 |
| main · `search_memories(tags=project)` | 0.39 / 0.55 / 0.48 · 0.00 | 0.95 / 0.98 / 0.96 · 0.00 | 0.95 / 0.98 / 0.96 · 0.00 |
| main · `recall_context` | n/a | 0.95 / 1.00 / 0.97 · 0.67 | 0.95 / 1.00 / 0.97 · 0.67 |
| holdout 1 (n=20, no-answer n=6) · `search_memories` | 0.55 / 0.70 / 0.62 · 0.00 | 0.55 / 0.75 / 0.64 · 0.50 | 0.55 / 0.75 / 0.64 · 0.50 |
| holdout 1 · `search_memories(tags=project)` | 0.55 / 0.75 / 0.68 · 0.00 | 0.65 / 0.90 / 0.79 · 0.00 | 0.65 / 0.90 / 0.79 · 0.00 |
| holdout 1 · `recall_context` | n/a | 0.60 / 0.70 / 0.65 · 0.67 | 0.60 / 0.70 / 0.65 · 0.67 |
| holdout 2 (n=16, no-answer n=6) · `search_memories` | 0.44 / 0.75 / 0.57 · 0.00 | 0.62 / 0.69 / 0.66 · 0.33 | 0.62 / 0.69 / 0.66 · 0.33 |
| holdout 2 · `search_memories(tags=project)` | 0.38 / 0.69 / 0.54 · 0.00 | 0.62 / 0.75 / 0.71 · 0.00 | 0.62 / 0.75 / 0.71 · 0.00 |
| holdout 2 · `recall_context` | n/a | 0.62 / 0.69 / 0.66 · 0.50 | 0.62 / 0.69 / 0.66 · 0.50 |

## Tokens

Measured tokens (o200k_base / cl100k_base / XLM-R). The last column is the
candidate with the explicit text-only opt-in (`MEM0_WRAP_TEXT_RESULTS=0`), which
is **not** the default:

| what | counted | main `b8463e2` | v2 `a057eab` | v2 candidate (default) | candidate, text-only opt-in |
|---|---|---|---|---|---|
| tool definitions | name + description + inputSchema (what the model sees) | 3,639 / 3,650 / 5,163 | 6,247 / 6,251 / 8,956 | 4,798 / 4,790 / 7,139 | 4,798 / 4,790 / 7,139 |
| `tools/list` payload | the above + outputSchema | 4,248 / 4,259 / 6,235 | 8,911 / 8,914 / 13,345 | 7,473 / 7,464 / 11,546 | 6,879 / 6,870 / 10,520 |
| `search_memories`, holdout 3 (n=28), mean | text block | 1,067 / 1,221 / 1,182 | 939 / 1,067 / 1,037 | 640 / 694 / 700 | 640 / 694 / 700 |
| same, max | text block | 4,771 / 6,029 / 4,980 | 6,180 / 8,197 / 6,806 | 1,586 / 1,866 / 1,792 | 1,586 / 1,866 / 1,792 |
| same, mean | everything sent | 2,142 / 2,449 / 2,388 | 1,886 / 2,143 / 2,102 | 1,288 / 1,397 / 1,426 | 640 / 694 / 700 |
| `recall_context`, holdout 3 (n=28), mean | text block | n/a | 313 / 338 / 340 | 318 / 342 / 344 | 318 / 342 / 344 |
| same, mean | everything sent | n/a | 836 / 881 / 981 | 850 / 895 / 996 | 850 / 895 / 996 |
| `search_memories`, broad Korean question | text block | 3,287 / 4,294 / 3,346 | 3,937 / 5,099 / 4,059 | 1,544 / 1,947 / 1,607 | 1,544 / 1,947 / 1,607 |
| same | everything sent | 6,582 / 8,596 / 6,733 | 7,882 / 10,206 / 8,159 | 3,097 / 3,903 / 3,244 | 1,544 / 1,947 / 1,607 |
| `search_memories`, broad English question | text block | 2,240 / 2,321 / 2,647 | 2,928 / 3,056 / 3,509 | 1,523 / 1,556 / 1,776 | 1,523 / 1,556 / 1,776 |
| same | everything sent | 4,488 / 4,650 / 5,335 | 5,864 / 6,120 / 7,059 | 3,055 / 3,121 / 3,582 | 1,523 / 1,556 / 1,776 |

- **Smaller text answers** come from `search_memories` capping memory text at
  1,500 *estimated* tokens. Long memories are cut to key sentences with
  `[+N chars: get_memories("id")]`, and results past the budget are listed by id;
  `full_text=True` returns exactly the previous output.
- **The duplicate copy is still sent by default.** All three versions send each
  text-tool answer twice: once as text and once as
  `structuredContent {"result": …}` under a declared outputSchema. That is why
  "everything sent" is about twice the text block. The candidate keeps this by
  default for compatibility. Only the opt-in drops the copy.
- **`recall_context` structured results are unchanged.**

`recall_context` budgets on the broad questions (the candidate; *estimate* →
measured o200k / cl100k / XLM-R):

| question · `token_budget` · `budget_scope` | text | structured JSON |
|---|---|---|
| Korean · 600 · text | 591 → 553 / 687 / 584 | 922 → 959 / 1,088 / 1,088 |
| Korean · 1200 · text | 1,198 → 1,114 / 1,410 / 1,165 | 1,419 → 1,472 / 1,763 / 1,659 |
| Korean · 600 · both | 400 → 378 / 465 / 390 | 597 → 593 / 675 / 709 |
| English · 1200 · text | 1,178 → 1,059 / 1,090 / 1,222 | 1,454 → 1,476 / 1,503 / 1,779 |
| English · 1200 · both | 998 → 902 / 925 / 1,037 | 1,177 → 1,179 / 1,198 / 1,458 |

The default scope bounds the text. `budget_scope="both"` bounds the JSON payload
as well; in `a057eab` it went over, for example 762 at a 600 budget. Estimates
hold the budget, but cl100k counts Korean about 15–20% higher and XLM-R counts
JSON higher.

## Compatibility

**Upgrading while sessions are open.** Each client session stayed open, with
its proxy, while the backend was switched from the old version to the candidate
on the same store and port. Before the client listed the tools again, every
path passed search, `add_memory`, `recall_context` (where the old version had
it), a backend restart, re-listing and a fresh session. Every add was stored
exactly once:

| open session: proxy · old backend → candidate | before re-listing tools | each add stored |
|---|---|---|
| `main` proxy · `main` | search ✓ add ✓ | once (3/3) |
| `a057eab` proxy · `a057eab` | search ✓ add ✓ recall ✓ | once (3/3) |
| candidate proxy · `a057eab` | search ✓ add ✓ recall ✓ | once (3/3) |
| candidate proxy · `main` | search ✓ add ✓ | once (3/3) |

This works because the text tools keep the wrapped `outputSchema` that older
versions declared. MCP clients cache a tool's outputSchema from `tools/list`, and
if a result lacks the structured content they reject it: "outputSchema defined
but no structured output returned".

**The text-only opt-in breaks open sessions.** In the same test with
`MEM0_WRAP_TEXT_RESULTS=0`, the open session's search and add failed until it
re-listed the tools. The add had still been stored even though it was reported
as an error, so a client that retries would store it twice. Turn the opt-in on
only while no MCP client is running, then start the clients.

Mixed versions with fresh sessions work in all four directions: candidate proxy
to `a057eab` or `main` (no `/health`, so a new session per call as before),
and `a057eab` or `main` proxy to the candidate. The data format did not change.
The candidate adds one derived file, `<state>/cache/recall-index-v1.json` (mode
0600, ignored by older versions), so rollback needs no data migration. Existing
tool names and parameters are kept; `search_memories` gained `full_text`.

## Released code

Between the runs above and the release, review fixes changed how `server/` proposes
and approves merges, applies corrections, starts up offline and folds copies in
results. On 2026-12-23 we ran the candidate (`2803a33`) and the released code
against each other: the same machine and questions, and a 2,314-memory store from
the same generator. Python (3.13) and the libraries were not the versions in the
table above, so these runs only compare the two with each other.

- **Quality:** every number in both quality tables is the same, and the correct
  memory has the same rank in every question. In 22 of the 369 small-set answers
  other results differ: only exact copies are folded now, and the newest one is
  shown, so memories that are merely similar take a line each and can push out the
  last of ten.
- **Tokens:** tool definitions and all `search_memories` answers behind the token
  table are byte-identical. One row is lower: "everything sent" for
  `recall_context` on holdout 3 is about one token less on average, because one of
  the 28 answers no longer carries the id of a folded memory.
- **Time:** no difference beyond run-to-run noise. In four alternating runs of each
  version, the averages for start-up, search, recall and 4 clients + writer are
  within 3 % of each other.
- **Not run again:** `main`, `a057eab` and the upgrade with open sessions.

## Regressions and limitations

- **Tool definitions** cost 1,159 o200k tokens more than `main`, because there
  are 11 more tools. `MEM0_TOOLSET=lean` (19 tools) is 3,466, below `main`.
- **Duplicated answers:** by default, text-tool answers are still sent twice
  (text + `structuredContent`), as in `main`. Halving that needs the opt-in and
  a fresh client start.
- **`search_memories(tags=…)`** browses the whole tagged bucket, so weak-only
  questions show 3.8–4.0 results versus 2.7–2.8 in `main`. `recall_context` is
  the path that declines them.
- **Holdout 1** `search_memories` hit@1 is unchanged from `main` (0.55);
  holdout 2 recall is 0.62.
- **Cold start**, with the Hub offline for everyone, is not faster than `main`:
  the first answer comes about 0.6 s later; most of the time is ML library
  import and model load (about 5–6 s).
- **Token budgets** are estimates; real tokenizers differ (see above).
- One weak-only question about "user preferences" is still answered with an
  unrelated preference as a strong match, in both v2 versions.
- All quality sets are synthetic and written by the maintainers. Results on a
  real store will differ. The candidate's effect on a real store was not
  measured here.

## Reproduce

```bash
bench/run_public_benchmark.sh /tmp/omm-public-benchmark
```

Run it from a checkout of this release. The candidate defaults to `HEAD`, the
released code; pass `69c177b` as the second argument to run the code the tables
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

Result files: `bench/results/public/e2e-<version>-<run>.json` (warm, cold,
concurrency, holdout 3 rows), `off-*.json` (Hugging Face offline cold start),
`q-<set>-<version>.json` (small sets), `tok.json` (measured token counts per
answer), `report.json`, `upgrade-open-sessions.txt` (the compatibility run).
