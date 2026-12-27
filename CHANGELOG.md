# Changelog

All notable changes to **only-my-mem0ry** are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/); the project aims to follow
[Semantic Versioning](https://semver.org/).

## [0.11.1] — 2026-12-28

- Select a supported Python on PATH or honor an explicit `PYTHON`.
- Verify launchd removal, retain settings for reinstall and offer a confirmed
  `--purge` for recognized default-store data.
- Use stateless HTTP for the request/response backend to avoid a standalone
  SSE stream racing session shutdown. The stdio client configuration is unchanged.

## [0.11.0] — 2026-12-28

- Add opt-in scheduled consolidation proposals, with no automatic approval.
- Preserve inactive intervals in historical recall and update the bilingual demos.

## [0.10.0] — 2026-12-21

**Recall v2.** Recall that finds the answer across Korean/English and renamed
projects, fits a token budget, knows when a fact was true, and learns only from
explicit feedback — still with no second LLM, no paid API and no network at
runtime. Full Korean documentation, measurements and apply/rollback steps:
`docs/recall-v2.ko.md`.

Existing stores open in place; the new metadata is additive and old code ignores
the new files/keys, so a code rollback does not require a data migration. While the
old code is running, however, it can show expired, future, retired or superseded
memories as current facts because it does not understand those fields. The
reproducible comparison in `docs/benchmark.md` measures public `main` (`b8463e2`),
the first public v2 snapshot (`a057eab`) and this release on the same synthetic
2,314-memory store, machine and workload. Against public `main`, `search_memories`
ranks the right memory first for 11 of 11 held-out questions instead of 6. For the
broad Korean `search_memories` example the reported comparison is early v2 → this
release: text block 3,934 → 1,532 o200k tokens and total returned content
7,876 → 3,073. Token figures are measured MCP payload size, not billed LLM usage.
Tool definitions rise from 3,639 o200k tokens (16 tools) in `main` to 4,814
(27 tools); `MEM0_TOOLSET=lean` is 3,455 (19 tools). Times were measured once, with
the release candidate and its then-default upstream session reuse, before the review fixes; against public `main`:
`search_memories` warm p50 289–291 → 52–53 ms, start → first valid answer
12.5–13.6 → 8.2–8.3 s, and 4 clients + writer p50 1,219–1,260 → 306–312 ms. These
are synthetic same-machine measurements, not a guarantee.

### Added
- **`recall_context(query, project, token_budget, …)`** — relevance-gated,
  token-budgeted recall (key sentences of long memories, copies folded, ids,
  omissions and estimate/actual distinction reported). Returns MCP
  `structuredContent` with an `outputSchema` plus a compact text block. When
  nothing clears the bar, `no_answer` is true and the three closest memories are
  shown as labelled weak matches (`MEM0_WEAK_FILL`), in `search_memories` too:
  a stored fact in other words must not be reported as "not stored". When every
  match is in one language and none covers half of the question, the best note
  in the other language is added as a weak match. Matching
  memories that the scope, a filter or their validity leaves out are counted in
  `left_out`.
- **`get_memories(ids)`** — full text + metadata by id, user-scoped.
- **Project aliases** (`project_aliases`, `projects.json`): old names/tags are
  searched with the current project without retagging; unscoped queries naming
  a configured project are scoped to it; shared/domain tags stay in scope, and so
  do memories whose text names the project. Another tag may be an area (`auth`,
  `database`): when nothing in the scope matches well, such memories are shown as
  weak matches "outside the scope". Of another configured project only the number
  of matches and the tag are told.
- **Bilingual lexical layer** (`server/mem0_text.py`): Korean particle
  stripping, Hangul bigrams, a KO↔EN developer glossary (user-extensible),
  loanword transliteration (지오코딩 ↔ geocoding), value-shape tokens
  (host:port, IP, path, time).
- **Optional local reranker** (`MEM0_RERANKER=bge-m3`, BAAI/bge-reranker-v2-m3):
  offline-only, pinned revision, timeout + safe fallback; re-orders only.
- **Memory layers and valid time**: `layer` (core/semantic/episodic/procedural/
  working), `valid_from`/`valid_to` separate from the stored date, `as_of=` on
  `recall_context`/`search_memories`, `set_validity` (changes only the side it is
  given; `none` clears one), `set_memory_layer`. Supersede/retire now record
  timestamps; old data needs no migration.
- **Consolidation proposals** (`propose_consolidation`, `review_consolidation`):
  duplicates (cosine + wording), conflicts, repeated preferences, expired
  working memories, run logs, project renames. Proposal-only by default;
  explicit approve/reject/revert, idempotent, stale detection, change log;
  never deletes, never changes pins.
- **Local relation memory** (`add_relation`, `explore_relations`,
  `remove_relation`; SQLite `memory_aux.sqlite3`): evidence-backed explicit
  relations + co-mention edges, bounded 2-hop expansion in recall; evidence that
  is edited, deleted, superseded or out of scope is not used; restore re-links.
- **Explicit feedback** (`memory_feedback`): useful/irrelevant (question- and
  project-scoped), wrong/outdated (until the text changes), correction (via a
  proposal), withdraw; bounded (±0.4), persistent, rate-limited, user-isolated.
  Reads are never treated as feedback.
- Benchmarks: `bench/bench_recall.py` (before/after on synthetic, de-identified
  data incl. two holdout sets), `bench/bench_scale.py`, `bench/demo_recall.py`;
  `server/eval_recall.py` gained a `v2` row (legacy rows unchanged).
- `bench/bench_e2e.py` (production-scale end-to-end benchmark),
  `bench/synth_corpus.py` and `bench/recall_holdout3.py` (frozen before the
  performance changes; tune/test split).
- `docs/benchmark.md`: reproducible public three-way comparison of public
  `main`, pre-optimization v2 and this release (`bench/run_public_benchmark.sh`,
  `bench/public_report.py`, `bench/results/public/`).
- `MEM0_TOOLSET=lean` hides the management tools from the tool list.

### Changed
- **`search_memories` uses the v2 ranking by default** (same entry format, new
  optional `project`, `as_of`, `layer`); tags expand to aliases; clearly
  irrelevant hits are dropped. `MEM0_RECALL_PIPELINE=legacy` restores the exact
  previous path. `load_context`/`answer`/`memory://search` use v2 as well.
- **Proxy opens an independent upstream MCP session per call by default** and
  detects backend restarts via `GET /health` (boot id); calls are never retried.
  This prevents one oversized/failed concurrent request from poisoning the replies
  of other writes. `MEM0_PROXY_REUSE_SESSION=1` is a lower-latency opt-in for
  non-overlapping calls. Redundant per-call jsonschema re-validation in the relay
  is skipped (`MEM0_PROXY_VALIDATE`). Previous-version backends and proxies still
  interoperate.
- **Runtime failure isolation:** the idle watchdog waits for every in-flight MCP call;
  backend startup retries a launchd kickstart that raced a still-exiting process;
  malformed, non-finite, short or slow reranker output falls back to light ranking
  without breaking recall or prompts.
- **Offline tools follow the installed store:** ingest, viewer, export and supersede
  migration inherit absent `MEM0_*` settings from the launchd plist. They refuse
  missing or interrupted stores instead of creating/exporting a partial one. The
  viewer escapes every `<` in embedded JSON and highlights raw text before HTML
  escaping. Tags normalize macOS NFD Hangul to NFC.
- **Safer maintenance:** migration backup retention protects the backup just made and
  ignores hand-named backup folders; an already-cosine store makes no new backup.
  Re-running the installer with another supported Python moves the incompatible venv
  aside before recreating it.
- **Sidecar read once**: readers share one parsed copy, reloaded when the file
  changes; usage stats are flushed within `MEM0_ACCESS_FLUSH_SECONDS` (2), before
  any other sidecar write and on SIGTERM/shutdown instead of rewriting the file
  on every search.
- **New memories are appended to the cached recall index** (a rebuild cost
  ~0.4 s on the first read after every write); visibility, tag keys and
  normalized texts are computed once per sidecar version.
- **Cold start**: a fully cached embedder runs offline for this process
  (`MEM0_AUTO_OFFLINE`; a cached model that does not load stops the start with a
  re-download command and never switches to online, while a store or history DB
  that does not open keeps its own error); no
  FastMCP banner/PyPI check; derived tokens are kept in
  `<state>/cache/recall-index-v1.json` (0600, invalidated by text hash and
  tokenizer fingerprint; `MEM0_INDEX_CACHE=off`).
- **Answer size**: `search_memories` caps memory text at
  `MEM0_SEARCH_BUDGET` (1500) estimated tokens with
  `[+N chars: get_memories(id)]` markers and lists results past the budget by
  id (`full_text=True` or `MEM0_SEARCH_BUDGET=0` for the old output); tool
  descriptions are shorter. Text tools keep FastMCP's wrapped
  `structuredContent {"result": …}` answer and output schema by default so
  sessions open during an upgrade keep working; `MEM0_WRAP_TEXT_RESULTS=0` is
  an explicit text-only opt-in only when no client session spans the switch.
- `recall_context(budget_scope="both")` now also fits the JSON payload (omitted
  id list trimmed first; `omitted.ids_listed`).
- The word for the owner (user, 사용자) counts as evidence only together with
  another word of the question: most memories start with it. The glossary adds GPU
  product names, bank/transaction/reconcile and exchange rate.
- Server instructions point agents at `recall_context`, consolidation and
  feedback.
- **mem0 telemetry is off by default** (`MEM0_TELEMETRY=False` unless set).
- **mem0's own history DB lives next to the store** (`MEM0_HISTORY_DB`, default
  `<store parent>/mem0_history.db`) instead of the shared `~/.mem0/history.db`.
- `install.sh`/launchd template now set `NumberOfFiles` soft/hard limits
  (`MEM0_MAX_FILES`, default 8192) and back up an existing plist before
  rewriting it.
- **`install.sh` keeps your settings when run again**: an environment variable
  passed now, else the installed plist (variables added by hand included), else
  the default; it used to reset the port, idle time, embedder and store path to
  the defaults. It prints each value with its origin and the backup path, stops
  before any change when the installed plist cannot be read, and adds an `env`
  block to the printed client entry when the proxy needs one.
- The launchd agent runs as `ProcessType=Standard` instead of `Background`. In
  one measurement `Background` took 35-55 s instead of 8.5 s to start, more than
  the 40 s the proxy waits, and 160-420 ms instead of about 40 ms per search.
  While it starts or searches it now competes with other apps for the CPU.
- Tests run on one session-wide throwaway store (`tests/conftest.py`) with
  `MEM0_DIR` isolated too.

### Fixed
- **Going back to an earlier decision no longer hides both facts.** After B had
  replaced A, `supersede_memory(A, B)` left both superseded. Now A is current
  again, B is superseded, and `as_of` still finds B for the time between. A
  replacement that does not hold itself (retired, expired, not valid yet, or
  replaced by another current memory) is refused with the reason, and nothing
  changes.
- **Core memory holds only what is true now.** A pinned memory that was
  superseded, retired, expired or not valid yet stayed in `CORE_MEMORY.md`,
  `load_context` and `memory://core` like a current fact, and used the budget.
  The tool that changes it names the id to pin instead; an entry with an end shows
  the date.
- **Memories that do not hold now are marked wherever their text is shown**:
  lists, `get_memories`, history, relations, the nearest memories of
  `add_memory`, prompts, resources, the viewer and exports. A memory that was made
  active again no longer says "superseded by".
- A fact that had ended before it was stored can be found with `as_of`; a memory
  ends at the earliest of its own end, its replacement and its retirement; dates
  are shown as local days, not UTC days.
- The `answer` prompt keeps the weak-match labels and says when there is no strong
  match.
- **A metadata file that cannot be read is no longer taken for an empty one.**
  With a damaged, empty or unreadable `memory_meta.json` or `projects.json`, the
  next write (even a usage-stat flush) replaced it and dropped every tag, pin,
  status, history entry or alias. Now only a missing file is a new store; an
  unreadable one is never written, by the server or the offline tools. Reads go
  on with the last good copy, or say that metadata is missing; changes are
  refused with the file, the reason and what to do; a repaired file is picked up
  without a restart and waiting usage stats are added to it.
- A failed save of tags, status, pins, history, layers or supersede relations is
  reported as a failure instead of success.
- **The prior text is on disk before a memory is changed or deleted**
  (`memory_meta.json.journal`). A process killed in between lost the only copy of
  the old text, or the labels of a new memory. The next start or change completes
  what happened and drops what did not. Also covers restore, consolidation
  approval and revert, and batches. The record is removed only once a saved
  sidecar holds its change, whatever else is saved in the meantime.
- A correction approval or a consolidation revert that was cut off is known as
  done afterwards: approving again says so, and the approval can be reverted.
- `null` for a key of `memory_meta.json` or `projects.json` reads as an absent
  key; a linked state file stays a link; saving works on file systems without
  file modes.
- `add_memory` and `update_memory` refuse an empty text; an update used to blank
  the memory.
- The proxy reaches a backend on an IPv6 address (`MEM0_MCP_HOST=::1`).
- When mem0's history DB fails after the store changed (for example "database is
  locked"), `add_memory`, `update_memory` and `delete_memory` check the store and
  answer with what really happened; they used to report a failure for a change
  that was made.
- `add_memories` no longer gives up halfway without saying what it stored: each
  item reports its id or its error, stored items have their labels, and the
  answer names the items to send again.
- An `add_memory` right after a delete or an edit marked the outdated recall
  index as current, so search kept returning the deleted or old text until the
  next restart or edit.
- `get_memories` names the ids past its limit of 50 (`omitted`); consolidation,
  relation and history answers say when their list is cut.
- Withdrawing feedback closes the pending proposal that only it had caused.
- State files, folders, exports and SQLite side files are created readable by
  the owner only (existing modes are kept).
- An interrupted `migrate_cosine.py`/`migrate_reembed.py` run is reported with the
  command that puts the backup back, instead of serving the partial store; the
  Markdown export and the viewer mark superseded and retired memories.
- The stdio server ends on SIGTERM (it waited for the client to close stdin), also
  while a tool is running, after saving the usage stats.
- A proxied call whose backend died or was replaced ends with an error that asks
  you to check whether it was saved, instead of waiting forever. It is never sent
  again automatically, and a slow or paused backend is still waited for.
- The HTTP backend checks `Host` and `Origin` itself when it listens on loopback:
  whether FastMCP does so by default differs between the 3.4 releases.
- A call with invalid arguments no longer writes their values to the log.
- With `MEM0_TOOLSET=lean`, the instructions, tool descriptions and answers no
  longer name tools that are hidden.
- Relation walk is bounded (bridges per entity, rarest entities per bridge,
  frontier size, specific entities only): on entity-rich notes the unbounded
  walk reached ~every memory and cost 0.2-0.8 s per recall at ~2k memories;
  now ~2-3 ms with unchanged benchmark results.
- `recall_context` text stays within `token_budget` when many relevant
  memories are omitted (the omitted-id list could add ~3-10 %), and packing
  no longer re-estimates every remaining long memory once the budget is spent
  (recall with hundreds of relevant memories: ~150-230 ms -> ~30 ms).
- Alias changes no longer force re-tokenizing every memory (only entity
  mentions are redone); the start-up warm-up also runs one query embedding.
- The default `rescue` fusion never surfaced a lexical hit within the top
  results (dense always filled the limit), so "hybrid" behaved as dense-only.
  Left as-is on the legacy path for an exact rollback; v2 fuses the signals.
- Tests and the eval used to write into the live `~/.mem0/history.db`.
- Approving an expired-working-memory proposal re-checks that the memory is
  still an expired, active, unpinned working memory; if its validity was
  extended, its layer changed or it was pinned or retired meanwhile, the
  proposal goes stale and nothing changes (it used to be retired anyway).
- Reverting an approved project-alias proposal is refused, like a memory
  revert, when `projects.json` changed after the approval (other projects,
  aliases or `shared_tags`); it used to restore the old file and drop those
  changes. Edit the aliases with `project_aliases` instead.
- Duplicate, conflict and repeated-preference proposals are made only between
  memories with the same tags (project aliases count as the same project). A
  merge keeps only the survivor's tags, so merging copies tagged for
  different projects hid the fact from the other project's recall.
- Sending a revised correction for the same memory now creates a new
  correction proposal and marks the earlier pending one stale; it used to be
  dropped because the feedback was already recorded. A correction proposal
  for a memory that was already superseded (for example by an earlier
  correction) goes stale on approval instead of adding a second corrected
  version next to the first.
- Approving a project-alias proposal re-checks its rename statements, like
  other proposals: if one was edited, deleted or is no longer active, the
  proposal goes stale and `projects.json` is not changed.
- **A proposal is called a duplicate or a repeated preference only when the memory
  it keeps says everything the others say.** The merge used to hide the other
  value. Memories that disagree on a number, unit, sign, weekday, on/off or a
  negation (in Korean as in English) get a `resolve_conflict` proposal that asks
  which one is right; so do those in which a word was replaced, dropped or moved
  (a region, a person, "is" -> "was", "from A to B" -> "from B to A"), with the
  words that differ. Pieces that look like code are compared letter by letter
  (`API_KEY`/`API_KEYS`, `==`/`!=`, `~/.config`/`/.config`), and what stands right
  behind a number or a day counts too (`금요일까지`/`금요일부터`, `5분전`/`5분후`). When
  only one of two names a number or a weekday ("expires after 60 minutes" /
  "expires after a while"), both stay. A pinned older memory is kept instead of a
  newer one only when they differ in spacing, punctuation or case. A merge proposal
  made earlier is checked in the same way on approval and refused as stale.
- `propose_consolidation` says so when a store is too large for the analysis of
  duplicates, conflicts and preferences (`MEM0_DUP_MAX_DOCS`).
- Search and recall fold two memories into one only when nothing is lost: same
  text, letter for letter (only a final period may differ), same tags (a
  project and its aliases count as one), status and validity period, and for
  events the same day. The newest copy is shown. Similar wording used to be
  enough, so a fact that had changed (Monday to Tuesday, on to off, `/srv/App`
  to `/srv/app`) could be hidden behind the outdated one, and a fact about one
  project behind the same sentence about another.
- Conflict and repeated-preference proposals are made only when the memory that
  would stay can take the place of the ones it replaces, now and later. Values
  whose validity follows one another are a change over time, and a survivor
  that starts later, ends first (a `working` memory ends with its TTL), has
  expired or is no longer active would leave nothing shown in place of the
  older fact. If that happens after the proposal was made, approving it
  changes nothing and marks it stale; it is made again once that no longer
  applies. A repeated preference that ends first is left out, and the others
  are still proposed.

### Notes
- **Client compatibility:** text tools keep the wrapped output schema older
  clients already cached, so an open session can keep calling search/add across
  the backend upgrade without a client restart or `tools/list` refresh. The
  text-only opt-in must be enabled only while clients are closed: in a stale
  session it makes text tools fail output-schema validation, and an `add_memory`
  can be stored even though the client sees an error, so writes must never be
  retried blindly. Structured v2 tools keep their explicit output schemas.
- **Search output:** use `full_text=True` on a call, or `MEM0_SEARCH_BUDGET=0`
  on the backend, for the pre-v0.10 full-text answer shape.
- **Viewer/export:** the standalone HTML viewer and the exports show text, tags,
  type, provenance, confidence, pins, usage, status and valid time, the Markdown
  and JSON exports also the layer. They do not yet display the feedback/relation
  aux data; that remains in the store files.

## [0.9.0] — 2026-08-18

Recall now answers with **current truth**. A store this old accumulates
corrections written as brand-new memories — the superseded one keeps its vector
and keeps ranking, so a search returns last month's answer next to this month's.
Measured on the real 776-memory store: **139 memories say in prose that an earlier
one is wrong**, and every one of those earlier memories was still being returned.

Nothing is deleted and no vector is touched; this is a sidecar-only lifecycle
layer, so it is fully reversible.

### Added
- **`status` + `supersedes` in the sidecar.** `status[id]` is one of `active`,
  `superseded`, `retired`; `supersedes[new_id] = {"replaces": [...], "reason": …}`
  records what replaced what. Like tags/types/provenance, they survive mem0's
  `update()` and never affect embeddings or ranking. **No migration is needed** —
  a missing entry reads as `active`, so an existing store is unchanged on upgrade.
- **`supersede_memory(new_id, old_ids, reason)`** — mark older memories as
  replaced. Prefer it over `delete_memory` when a fact *changed* rather than
  turned out to be junk: the trail of how you got here stays inspectable.
- **`set_status(memory_id, status)`** — for `retired` (dead project, removed tool)
  as opposed to superseded (something newer took its place).
- **`add_memory(..., supersedes=…)`** — store the correction and retire what it
  replaces in ONE call. Reconciling used to cost three calls while just adding cost
  one, which is precisely why the store filled with stale pairs.
- **`server/migrate_supersede.py`** — retro-apply relations from a *reviewed* pair
  list (`--pairs`), dry-run by default. Deliberately not automatic: see Notes.

### Changed
- **`search_memories` hides superseded/retired by default.** Opt back in with
  `include_superseded=True`, or inspect one bucket with `status=…`. When stale
  results are shown they carry a `⚠️SUPERSEDED by <id>` / `🛑RETIRED` badge.
  The status pass is skipped entirely while nothing is marked, so a store that
  never uses the feature pays nothing.
- **`list_memories` badges stale entries.** It is an inventory, not recall, so it
  still lists everything — but an unmarked stale row there reads as current truth.
- **`add_memory` gained an optional duplicate gate** (`MEM0_DUP_GATE=1`, threshold
  `MEM0_DUP_GATE_THRESHOLD`, default 0.96). **Off by default** — see Notes.

### Fixed
- **`delete_memory` now clears `status`/`supersedes`** via
  `mem0_store.forget_supersede()`. Without it a deleted id stayed marked forever
  and live memories kept claiming to replace something gone, rendering as
  `SUPERSEDED by <dead id>`; the sidecar grew a stale entry on every delete.

### Notes
- **Why the duplicate gate is off by default.** Refusing near-duplicate adds was
  the obvious fix for the leak, and the measurement killed it. With the default e5
  embedder, similarity across a real store is high and tight (median 0.845, p99
  0.913, max 0.971), and eight hand-verified supersede pairs land at 0.896–0.952 —
  inside the noise. Every threshold is a bad trade: 0.92 catches 62% of real
  replacements while blocking **53% of all adds**; 0.95 blocks a tolerable 4.9% and
  catches 12%. There is no separating value, so cosine alone cannot carry this
  decision. The leak is addressed instead by making the right action cheap
  (`supersedes=`). The gate is kept, off, for embedders that separate better —
  retune with the same measurement before trusting it.
- **Retro-application is not automatic, on purpose.** Of the 26 memories that both
  cite another id and use correction wording, most turned out to be plain
  cross-references (`참조`, `follows`, "see also"), and **two pointed the wrong
  way** — the cited memory was the *newer* one, its own text already saying
  `SUPERSEDED`. Applying those mechanically would have hidden the current memory
  and surfaced the obsolete one. 6 pairs / 8 memories survived review.
- Partial corrections ("supersedes *parts of* …") are deliberately left alone:
  hiding the whole memory would take valid content with it. Those want
  `update_memory` on the wrong sentence, not a status flip.

## [0.8.1] — 2026-06-19

Hardening + a config fix from a full code review. No runtime correctness bugs were
found; these are robustness, durability, and install/doc-consistency fixes
(behavior-preserving for the running backend — ranking and tools are unchanged).

### Fixed
- **`install.sh` now actually configures the embedder.** It forwards
  `MEM0_EMBEDDER_MODEL` and `MEM0_EMBEDDER_DIMS` into the launchd plist (new
  template placeholders + `sed` rules), so the documented re-embed workflow
  (`MEM0_EMBEDDER_MODEL=… ./install.sh`, printed by `migrate_reembed.py`) really
  reconfigures the backend. Previously those vars were silently ignored, so after
  re-embedding a store to a different model the backend kept querying with the
  **default** embedder — query and stored vectors then lived in different spaces
  and recall collapsed with no error. The README / README.ko config intro now
  states exactly which vars `install.sh` forwards (`MEM0_MCP_PORT`,
  `MEM0_IDLE_TIMEOUT`, `MEM0_EMBEDDER_MODEL`, `MEM0_EMBEDDER_DIMS`); set any other
  via the plist template.
- **Single-writer lock now covers the offline writers too.** The acquire/retry
  logic moved to `mem0_store.acquire_single_writer_lock()` and is now taken by
  `migrate_cosine.py`, `migrate_reembed.py`, and `ingest_file.py` as well — closing
  the TOCTOU window where a client could kickstart the backend between their
  `is_backend_up()` check and their writes, producing a second Chroma writer. The
  lockfile is opened in append mode and truncated only **after** the lock is held,
  so a loser can no longer wipe the winner's pid out of the file.
- **Durable sidecar/core-file writes.** `atomic_write` now `flush()` + `os.fsync()`
  before the rename, so content survives a crash/power-loss after the call returns
  (it was atomic against torn reads, but not durable).
- **Large-store migrations.** `recreate_collection_cosine` re-adds rows in batches
  (≤ the client's max add-batch size) so `migrate_cosine` / `migrate_reembed` can't
  exceed Chroma's per-`add` limit on a big store.
- **HTML viewer hardening.** `esc()` now also escapes quotes (defense-in-depth for
  the copy-id attribute), and the `--user` filter is an exact match like the
  server's `get_all` (it no longer also includes rows with `user_id == None`).

### Notes
- Gates: `ruff` clean; **160** tests pass (+8 new — single-writer lock, batched
  recreate, durable write, viewer `esc` guard); `server/eval_recall.py` is
  non-regressing (dense == hybrid: hit@1 0.864 / hit@3,5 1.000 / MRR 0.917).

## [0.8.0] — 2026-06-18

memanto gap-analysis **Phase 4** (file ingest + batch add). See
`docs/memanto-gap-analysis.md`.

### Added
- **File ingest CLI** (`server/ingest_file.py`) — turn a file into memories
  (memanto's `upload`, the local way). Extracts text, splits it into
  **deterministic** chunks (paragraph boundaries, size target + slight overlap;
  no LLM, no summarization), and stores each chunk tagged with the filename and
  marked `origin=imported`, `source=file:<name>#chunk<i>`. `.txt/.md/.csv/.tsv/
  .json/.log` need only the stdlib; **PDF/DOCX/XLSX use optional parsers isolated
  in `requirements-ingest.txt`** (pypdf / python-docx / openpyxl) so they are
  installed only by people who ingest those formats. `--dry-run` previews chunks
  without writing; writing refuses while the backend is up (same exclusive-access
  rule as the migration scripts). Pure helpers `extract_text` / `chunk_text` are
  unit-tested.
- **Batch add** — new tool `add_memories(items_json)` stores MANY memories in ONE
  locked pass (the bulk counterpart of `add_memory`). `items_json` is a JSON array
  of `{text, tags?, mem_type?, origin?, source?, confidence?}`; lenient (an item
  with an unknown type/origin/confidence is still stored with the bad field
  dropped + flagged; an item with no text is skipped). Returns the new ids plus a
  summary of warnings and near-duplicate flags. Shared core `_add_many` is reused
  by the ingest CLI.

## [0.7.0] — 2026-06-18

memanto gap-analysis **Phase 3** (conflict candidates + recency tie-break).

### Added
- **Conflict candidates** (pure, deterministic, **no LLM**) surfaced in
  `curate_memories`: memory pairs whose cosine similarity is in the "same topic"
  band `[MEM0_CONFLICT_LOW, MEM0_DUP_THRESHOLD)` **and** that disagree on a
  discriminator (a number, a weekday, a boolean/antonym, or a negation) are flagged
  as **suspected contradictions** for the agent to confirm and reconcile — the same
  "client is the brain" philosophy as the duplicate clusters. New pure helper
  `is_conflict_pair` in `server/mem0_retrieval.py` (unit-tested); the cosine band is
  computed in the server from the stored embeddings (`_conflict_candidates`). New
  config `MEM0_CONFLICT_LOW` (default `0.80`).
- **Opt-in recency / confidence tie-break** — `MEM0_RECENCY_BIAS` and
  `MEM0_CONFIDENCE_BIAS` (**both default `0` = OFF**). When `> 0` they add a small
  recency / confidence nudge over the fused ranking via the pure, unit-tested
  `rerank_with_bias`; a weight `< 1` can only break **near-ties** (it never reorders
  a clear ranking, so it is provably non-regressing), while `>= 1` can reorder
  (measure with `server/eval_recall.py` first). Default-off means the ranking — and
  the recall eval — are **byte-identical** to before.

## [0.6.0] — 2026-06-18

memanto gap-analysis **Phase 2** (versioning / no silent overwrite).

### Added
- **Version history** — `update_memory` and `delete_memory` now **archive the prior
  text** to a `history` map in the sidecar before mutating (principle: never destroy
  without a backup), capped at `MEM0_HISTORY_DEPTH` entries per memory (default `5`;
  `0` disables). A deleted memory's history is **kept** so it can still be inspected
  and restored.
  - New tool `memory_history(id)` lists the archived versions (newest first) plus the
    current text.
  - New tool `restore_memory(id, n)` restores version `n` (n=1 = most recent prior).
    If the memory still exists it is updated in place (the current text is archived
    first, so a restore is itself reversible); if it was deleted, the old text is
    re-added as a **new** memory id (its tags/type/provenance/confidence are not
    carried over).
  - `load_meta` now defaults a `"history"` map (backward-compatible; no migration).

## [0.5.0] — 2026-06-18

memanto gap-analysis **Phase 1** (provenance · confidence · temporal · `answer` ·
export). All of it is sidecar metadata, post-filtering, or a prompt/CLI, so the
dense+BM25 ranking path is untouched (`server/eval_recall.py` non-regressing).

### Added
- **`answer(query)` prompt** — a grounded-QA prompt that retrieves the most
  relevant memories and frames them so the calling agent answers **only** from
  them, citing each `[id]` (and says so when memory is insufficient rather than
  guessing). The local, **no-LLM** equivalent of memanto's RAG `answer` primitive:
  the server retrieves, the client LLM generates. Retrieval logic lives in the
  unit-tested helper `_answer_context`.
- **Provenance** — each memory can record WHERE it came from: an `origin` from a
  fixed vocabulary (`explicit`, `inferred`, `imported`) plus a free-text `source`
  (e.g. `"user chat"`, `"file:report.pdf"`). `add_memory(…, origin=, source=)`
  (lenient: an unknown origin is ignored with a warning, the memory is still
  stored), new tool `set_provenance(id, origin, source)` (strict; both empty
  clears), and `search_memories(…, origin=)` post-filter. Rendered as
  `«origin · source»`; new helpers `PROVENANCE_ORIGINS` / `normalize_origin`.
- **Confidence** — each memory can carry a coarse, deterministic confidence
  (`low`, `medium`, `high` — no fake numeric precision; the agent judges it).
  `add_memory(…, confidence=)` (lenient), new tool `set_confidence(id, value)`
  (strict; empty clears), and `search_memories(…, min_confidence=)` keeps only
  memories rated at least that confident (memories with **no** confidence are
  excluded when the gate is set). Rendered as `(conf: …)`; `curate_memories` uses it
  as a re-review hint. New helpers `CONFIDENCE_LEVELS` / `CONFIDENCE_RANK` /
  `normalize_confidence`.
- **Temporal filters** — `search_memories(…, since=, until=, changed_since=)` and
  `list_memories(…, since=, until=)` scope by date (`YYYY-MM-DD`, inclusive, day
  granularity): `since`/`until` filter by CREATED date, `changed_since` by
  last-CHANGED date (updated, else created). Pure post-filter over the existing
  `created_at`/`updated_at` payload (no extra storage). New helpers
  `parse_date` / `date_of`.
- **Full export CLI** (`server/export_memory.py`) — dump ALL memories to a single
  Markdown (`MEMORY.md`-style) or JSON file with id, text, type, tags, provenance,
  confidence, and created/updated dates. Reads the Chroma store + sidecar directly
  (no model, no LLM, no running backend), like the HTML viewer. The local
  counterpart of memanto's `memory export` / `MEMORY.md` sync. Pure render
  functions (`render_markdown` / `render_json`) are unit-tested.

### Notes
- The HTML viewer (`server/build_memory_viewer.py`) gains **provenance** and
  **confidence** filter dropdowns + clickable chips (alongside the existing type/tag
  filters).
- Sidecar (`memory_meta.json`) schema grew `provenance`, `confidence`, and `history`
  maps; `load_meta` defaults them, so existing stores upgrade with **no migration**.
  `delete_memory` cleans every per-memory map (history excepted — see 0.6.0).

## [0.4.0] — 2026-06-18

### Added
- **Memory types** — typed semantic memory (inspired by
  [memanto](https://github.com/moorcheh-ai/memanto)): each memory can carry **one**
  semantic category from a fixed vocabulary of 13 — `fact`, `preference`,
  `decision`, `instruction`, `goal`, `commitment`, `relationship`, `context`,
  `event`, `learning`, `observation`, `artifact`, `error` — so recall can be scoped
  by *kind* (e.g. "show me the decisions"). Like tags, the type lives in the sidecar
  (`memory_meta.json`), **not** the vector store, so it survives `update_memory` and
  never affects embeddings or ranking (a pure post-filter over hybrid search).
  - `add_memory(text, …, mem_type=…)` sets the type at write time; an unrecognized
    type is **ignored with a warning** (the memory is still stored — no data loss).
  - New tool `set_memory_type(id, mem_type)` sets/replaces a memory's type (empty
    string clears it); it **rejects** an unknown type outright.
  - `search_memories(query, …, mem_type=…)` post-filters results to one type and
    **combines with `tags`** (AND across the two dimensions).
  - The `[type]` label is shown in `search_memories` / `list_memories` /
    `curate_memories`, and `curate_memories` gained a step to type untyped memories.
  - The HTML viewer (`build_memory_viewer.py`) gains a type-filter dropdown and a
    clickable type chip per card.
  - New helpers in `server/mem0_store.py`: `MEMORY_TYPES` (the vocabulary) and
    `normalize_type` (unit-tested); `load_meta` now defaults a `"types"` map.

## [0.3.0] — 2026-06-14

### Added
- **Near-duplicate nudges** (pure local cosine over the stored embeddings; no LLM)
  to drive reconciliation instead of letting duplicates pile up:
  - `add_memory` now shows each nearby memory's cosine similarity and prints a
    prominent **LIKELY DUPLICATE** warning (urging update/merge over keeping both)
    when the nearest existing memory is ≥ `MEM0_DUP_THRESHOLD`.
  - `curate_memories` lists **likely-duplicate clusters** (connected components of
    memories with pairwise cosine ≥ the threshold) as prime merge candidates.
  - New config: `MEM0_DUP_THRESHOLD` (default `0.92`, empirically tuned for the
    default e5 embedder, whose similarities run high) and `MEM0_DUP_MAX_DOCS`
    (default `2000`, caps the O(n²) duplicate scan in `curate_memories`).
  - New pure helper `cluster_by_pairs` in `server/mem0_retrieval.py` (unit-tested).

## [0.2.0] — 2026-06-14

### Changed
- **Default embedder is now `intfloat/multilingual-e5-small`** (384-dim) instead of
  `all-MiniLM-L6-v2`. Memories here are bilingual (KO/EN); measured recall on a
  bilingual corpus is markedly better (MRR 0.92 vs 0.79, hit@3 1.00 vs 0.82).
  `MEM0_EMBEDDER_DIMS` stays 384; the first-run download grows from ~90 MB to
  ~470 MB.

### Migration
- **Existing stores must re-embed.** A store created with `all-MiniLM-L6-v2` will
  not match the new default's query vectors, so recall collapses until you either
  re-embed with `server/migrate_reembed.py` or pin the old model via
  `MEM0_EMBEDDER_MODEL=sentence-transformers/all-MiniLM-L6-v2`. See README →
  *Retrieval & tuning*.

## [0.1.0] — 2026-06-14

First tagged release. A fully local, zero-config [Mem0](https://github.com/mem0ai/mem0)
memory server for MCP clients on macOS: no LLM, no API key, on-demand `launchd`
lifecycle, and one shared Chroma writer across all clients.

### Added
- **Tags** — lightweight per-memory labels (e.g. a project name) stored in the
  sidecar so they survive `update_memory`: `add_memory(tags=...)`,
  `tag_memory(id, tags)`, and `search_memories(tags=...)` ANY-match scoping. Shown
  as `#tag` in tool output and filterable in the HTML viewer.
- Always-on **core memory**: `pin_memory` / `unpin_memory`, bounded by
  `MEM0_CORE_BUDGET`, mirrored to `~/.only-my-mem0ry/CORE_MEMORY.md`; plus the
  `load_context` / `curate_memories` prompts and `memory://{all,core,search}`
  resources.
- **Hybrid retrieval** (dense + local BM25) with non-regressing `rescue` fusion
  (default) or aggressive `rrf`; recall-eval harness at `server/eval_recall.py`.
- Read-only, self-contained **HTML memory viewer** (`server/build_memory_viewer.py`).
- **Test suite** (`tests/`, pytest) and **GitHub Actions CI** (ruff + pytest on
  Python 3.10–3.13).

### Changed
- Split the server into focused, independently testable modules:
  `server/mem0_retrieval.py` (pure tokenizer / BM25 / fusion, stdlib-only) and
  `server/mem0_store.py` (store / meta / migration helpers), reused by the
  migration scripts and the viewer.
- Dependency policy: pin `mem0ai==2.0.4` (the server relies on mem0 2.0.4
  internals); use compatible, next-major-capped ranges for `fastmcp`, `chromadb`,
  and `sentence-transformers`.
- `search_memories` loads the pin/usage sidecar once per call.

### Notes
- Measured embedder recall on a bilingual corpus (see README → *Retrieval &
  tuning*): the default `all-MiniLM-L6-v2` is English-only;
  `intfloat/multilingual-e5-small` (also 384-dim) is the recommended upgrade for
  Korean-heavy / bilingual stores — switch with `server/migrate_reembed.py`.
- Migration scripts support opt-in backup pruning via `MEM0_BACKUP_KEEP`.

[0.10.0]: https://github.com/ost527/only-my-mem0ry/releases/tag/v0.10.0
[0.9.0]: https://github.com/ost527/only-my-mem0ry/releases/tag/v0.9.0
[0.8.1]: https://github.com/ost527/only-my-mem0ry/releases/tag/v0.8.1
[0.8.0]: https://github.com/ost527/only-my-mem0ry/releases/tag/v0.8.0
[0.7.0]: https://github.com/ost527/only-my-mem0ry/releases/tag/v0.7.0
[0.6.0]: https://github.com/ost527/only-my-mem0ry/releases/tag/v0.6.0
[0.5.0]: https://github.com/ost527/only-my-mem0ry/releases/tag/v0.5.0
[0.4.0]: https://github.com/ost527/only-my-mem0ry/releases/tag/v0.4.0
[0.3.0]: https://github.com/ost527/only-my-mem0ry/releases/tag/v0.3.0
[0.2.0]: https://github.com/ost527/only-my-mem0ry/releases/tag/v0.2.0
[0.1.0]: https://github.com/ost527/only-my-mem0ry/releases/tag/v0.1.0
