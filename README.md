# only-my-mem0ry

**English** | [한국어](README.ko.md)

[![CI](https://github.com/ost527/only-my-mem0ry/actions/workflows/ci.yml/badge.svg)](https://github.com/ost527/only-my-mem0ry/actions/workflows/ci.yml)

**Carry project decisions from one AI client to the next.**

only-my-mem0ry is a local long-term memory server shared by MCP clients on one
macOS user account. Memory content and embeddings stay in `~/.only-my-mem0ry`
on your Mac, but a cloud-backed client may send any memory it puts into its
prompt to its model provider ([details](#local-storage-and-client-privacy)).

### What it looks like

Codex saves a scheduling UI decision in only-my-mem0ry. In a fresh Kiro
(Claude) session, the only prompt is “아까 정한 대로 적용해 줘” (“Apply what
we decided earlier”). Kiro recalls the decision and builds the weekly board.
Watch the user click **Done** twice on the finished board.

https://github.com/user-attachments/assets/9be10f77-df4d-41ea-a471-fc510f9bd2f1

*36 seconds · Silent screen recording · Korean conversation with English
subtitles · Some steps are sped up or omitted.*

<details>
<summary>Earlier demo · Codex → Gemini (v0.10.0)</summary>

*In a fictional project, Codex CLI stored a deployment condition in English; a
fresh Gemini CLI session found it through MCP and applied it to a Korean release
checklist — condensed from a verified run on one Mac.*

**[Download the v0.10.0 highlight MP4 (45 s)](https://github.com/ost527/only-my-mem0ry/releases/download/v0.10.0/only-my-mem0ry-v2-two-ai-handoff-edit.mp4)**.
Transcripts: [English](docs/demo/only-my-mem0ry-v2-two-ai-handoff-edit-transcript.en.md) · [한국어](docs/demo/only-my-mem0ry-v2-two-ai-handoff-edit-transcript.ko.md). Captions: [EN](docs/demo/only-my-mem0ry-v2-two-ai-handoff-edit.en.vtt) · [KO](docs/demo/only-my-mem0ry-v2-two-ai-handoff-edit.ko.vtt).
Reproduce/compare: [demo reproduction](docs/demo/REPRODUCING.md) · [benchmark evidence](docs/benchmark.md).

**1. Empty store — Gemini CLI:** `recall_context` finds no Project
Kitebird deployment decision; Gemini says none is stored.<br>
**2. Writer — Codex CLI:** `add_memory` stores one decision in English: use
rollout token `heron-harbor-4579` and ship the offline-first sync planner
behind `KITE-HERON-4579`.<br>
**3. Fresh session — Gemini CLI:** with no prior chat or answer, it finds that
memory through MCP and uses the exact flag and token in a Korean release
checklist.

Automated validation confirmed that the empty-store answer had neither value
and that the fresh reader used the exact flag, token, and memory ID. In
practice, a new client can start from a decision another client saved instead
of making you repeat it. The run used server snapshot `a057eab` and is
separate from the performance measurements below.

</details>

[Quick start](#quick-start) · [How it helps](#how-it-helps) ·
[Privacy details](#local-storage-and-client-privacy) ·
[Measured evidence](#measured-release-evidence) · [Tools](#tools) ·
[Configuration](#configuration) · [Troubleshooting](#troubleshooting)

> Unofficial community tool — not affiliated with mem0ai.

---

## How it helps

| Problem | What changes |
|---|---|
| A fresh client or session asks for the same project decision. | Configured clients share one local backend, so the next client can retrieve it. |
| Korean/English notes are mixed, or a project was renamed. | Recall v2 searches both languages and follows aliases without retagging old memories. |
| Memory results are too long or only loosely related. | `recall_context` applies relevance checks and a token budget, and reports ids, omissions, `no_answer`, and whether an item is labeled `(weak match)`. When nothing passes, the closest memories are shown with that label instead of calling a stored fact "not stored". |
| Corrections leave stale answers beside current ones. | Supersede/status, validity periods, feedback, and approval-only cleanup keep current facts visible without deleting history. |

---

## Local storage and client privacy

| Question | Answer |
|---|---|
| **What stays on this Mac?** | Memory text, embeddings, metadata, feedback/proposals/relations, aliases, history, and the core mirror under `~/.only-my-mem0ry` (vectors in `chroma/`), plus backend logs in `~/Library/Logs/only-my-mem0ry.log`. They are local files, not an encrypted vault; the backend listens on `127.0.0.1` by default. |
| **What does this server send out?** | Within this server's code, memory text is not sent to a remote service. There is no second LLM and no server-side LLM API key. mem0 telemetry is off unless explicitly enabled. Remaining network use is installation/model downloads and Hugging Face metadata/download checks when a model is not cached yet; a cached model that does not load stops the start with a repair command instead of going online; FastMCP update checks are off by default. Memory contents are not part of those checks. `MEM0_AUTO_OFFLINE=1` uses Hugging Face offline mode when the embedder is fully cached; use `HF_HUB_OFFLINE=1` and review startup behavior for strict offline use. |
| **What may the AI client send out?** | The client controls its prompt. A cloud-backed client may send any recalled memory it inserts into model context to its model provider — like the rest of your conversation. This server cannot audit or prevent that. |

`127.0.0.1` binding limits network exposure, but it is not authentication: this
backend has no separate per-request credential. Treat local processes and users that
can reach the port as trusted, and do not bind it to a shared interface.

---

## Who it is for

| Good fit | Poor fit |
|---|---|
| One person using several MCP-capable clients under one trusted macOS user account. | Teams needing multi-device memory, permissions, encryption/access control, or synchronized sharing; shared machines where other local users/processes are untrusted. |
| Durable project decisions, paths, incidents, preferences, and corrections — especially across Korean and English — with inspectable local data and reversible history. | A server that reasons for you, or a guarantee that a cloud model never sees recalled memory. The calling client does the reasoning and controls its model prompt. |
| Users comfortable installing a Python/launchd service and editing MCP client configuration. | Windows/Linux-only setups, high-throughput concurrent writers, or users who cannot accept a serialized single-writer design. |
| Users who can spend some client context on tool schemas in exchange for richer memory control (or reduce it with lean mode). | Extremely context-constrained clients for which even the reduced MCP schema is too large. |

---

## Measured release evidence

> Same-machine synthetic comparison of public `main` (`b8463e2`), the first
> public Recall v2 snapshot (`a057eab`, “early v2”), and v0.10.0. The store has
> 2,314 fictional memories. Answers and token counts were measured with the
> released code. Times were measured earlier, with the release candidate, and are
> marked “candidate”; their ranges are two interleaved runs. Token counts are
> measured MCP payload size in o200k, not billed LLM usage: a client decides
> whether to forward only the text block or text plus `structuredContent`. Full
> method, raw data and caveats: [docs/benchmark.md](docs/benchmark.md). See also the
> [v0.10.0 release notes](docs/releases/v0.10.0.md#english).

| Measurement | main `b8463e2` | early v2 `a057eab` | v0.10.0 |
|---|---|---|---|
| `search_memories` hit@1, holdout 3 test (11 answerable) | 6/11 (0.55) ‡ | 11/11 (1.00) | 11/11 (1.00) |
| `recall_context` hit@1, same questions | n/a | 9/11 (0.82) | 10/11 independent; 11/11 on the same test after a glossary fix prompted by the first run’s miss † |
| `recall_context` weak-only test (6 unanswerable) | n/a | 5/6 declined; 0.3 shown/question | 5/6 declined; 3.0 shown/question, marked as weak matches |
| `search_memories` warm p50 / p95, ms | 289–291 / 344–416 | 112–113 / 190–198 | candidate: 52–53 / 93–100 |
| `recall_context` warm p50 / p95, ms | n/a | 148–149 / 173–186 | candidate: 71–72 / 91–95 |
| Start → first valid answer, as shipped / HF offline control, s | 12.5–13.6 / 7.6 | 12.8–13.2 / 8.1 | candidate: 8.2–8.3 / 8.2–8.3 |
| 4 clients + 1 writer, p50 / p95, ms | 1,219–1,260 / 1,322–1,323 | 704–772 / 1,226–1,252 | candidate: 306–312 / 613 |
| Broad Korean `search_memories`, text block / everything sent, o200k | 3,288 / 6,584 | 3,934 / 7,876 | 1,532 / 3,073 |
| Tool definitions the model sees, o200k | 3,639 (16 tools) | 6,247 (27 tools) | 4,814 (27 tools); 3,455 with `MEM0_TOOLSET=lean` (19) |

† In development, `recall_context` scored 10/11 (0.91) on its first independent
test. We added `환율/fx` to the glossary after seeing the one missed question
in the test split. The 11/11 of v0.10.0 on those same questions is not an
independent result.

‡ `main` uses Chroma's approximate index: hit@1 was 6/11 in both runs here and
7/11 (0.64) in an earlier matrix on the same data.

Regressions and limits: the latency/concurrency rows above were measured before the
review fixes with upstream session reuse enabled; the release defaults to independent
per-call sessions for correctness, so those proxy numbers require
`MEM0_PROXY_REUSE_SESSION=1` and non-overlapping calls. The default still returns text-tool answers both as
text and wrapped `structuredContent` for open-session compatibility; with HF
offline for every version the candidate's first answer is about 0.6 s behind
`main`; tool definitions cost 1,175 o200k tokens more than `main` (though less
than early v2, and lean is below `main`); a question without an answer now shows
about three weak matches instead of fewer than one, which costs more tokens (374
instead of 81 for a `recall_context` text block, on average); tagged search
remains a browse mode for weak-only questions; and all corpora are
maintainer-written synthetic data. The Codex → Gemini demo used an earlier `a057eab` run,
separate from this performance measurement.

---

## Quick start

### 1. Requirements

- macOS 12+ with a per-user GUI session and `launchd` (the installer is macOS-specific)
- Python 3.10–3.13 (3.13 recommended).
- Disk/network for the first install and one-time embedding-model download

No server-side LLM or LLM API key is required. Xcode is not normally needed when prebuilt dependency wheels are available.

### 2. Install

```bash
git clone https://github.com/ost527/only-my-mem0ry.git
cd only-my-mem0ry
./install.sh
```

The installer checks `python3` on PATH first, then `python3.13` down to `python3.10`.
Python 3.15 may lack an onnxruntime wheel. If no supported interpreter is found,
the installer stops before changing the installation. Install Python 3.13 and retry
with `PYTHON=/actual/path/to/python3.13 ./install.sh`. An explicit `PYTHON` disables fallback.

`install.sh` creates a virtualenv, installs dependencies (mem0ai, fastmcp,
chromadb, sentence-transformers), and registers one **on-demand** `launchd`
backend agent. It prints the exact MCP configuration snippet to copy. Tune the
port or idle timeout at install time if needed:

```bash
MEM0_MCP_PORT=8800 MEM0_IDLE_TIMEOUT=900 ./install.sh
```

With a port or idle timeout other than the default, the printed snippet has an `env`
block: keep it, because the proxy needs the same values.

### 3. Connect your MCP client

Add the server to a client that supports command-based stdio MCP servers — for
example in `~/.kiro/settings/mcp.json` or the MCP configuration of another IDE,
CLI, or desktop client. These are configuration examples, not a certification of
every client. Use the absolute paths printed by `install.sh`:

```json
{
  "mcpServers": {
    "only-my-mem0ry": {
      "command": "/ABS/PATH/only-my-mem0ry/.venv/bin/python3",
      "args": ["/ABS/PATH/only-my-mem0ry/server/mem0_proxy.py"]
    }
  }
}
```

Restart the client. The first memory call can take several seconds or longer while
the backend starts, performs startup checks, and loads the embedder. The first-ever
run may also download the embedding model from Hugging Face if it is not cached.
On a store of roughly two thousand memories, the first memory lookup after a
backend restart can also wait for warm-up; subsequent calls avoid that particular
cost. Measured cold-start and warm-state numbers are in
[Measured release evidence](#measured-release-evidence).

### 4. Make memory lookup automatic

The server ships instructions and tool descriptions that say when to use
memory, but clients expose them differently. For dependable behavior, paste the
rules snippet from [Making memory use automatic](#making-memory-use-automatic)
into the agent's persistent rules. For a few facts that must be present in every
session, use [core memory](#core-memory-loaded-every-session).

---

## Upgrade and rollback

### Upgrade an existing source install

Recall v2 does not require a destructive store migration, but back up before a
major upgrade. Close MCP clients first so the backend does not restart during the
backup. The commands stop before copying if shutdown cannot be confirmed
within 30 seconds. Allow space for the previous environment in `.venv.bak.*`
on each install.

```bash
(
set -e
agent="gui/$(id -u)/com.only-my-mem0ry.server"
info=$(launchctl print "$agent")
pid=$(printf '%s\n' "$info" | awk '$1 == "pid" {print $3; exit}')
if [ -n "$pid" ]; then
  launchctl kill TERM "$agent"
  for i in {1..30}; do
    kill -0 "$pid" 2>/dev/null || break
    sleep 1
  done
  if kill -0 "$pid" 2>/dev/null; then echo "Still running"; exit 1; fi
fi
info=$(launchctl print "$agent")
printf '%s\n' "$info" | grep -Eq '^[[:space:]]*state = (not running|exited|waiting)$' || exit 1
BACKUP="$HOME/.only-my-mem0ry.bak.$(date +%Y%m%d-%H%M%S)"
mkdir "$BACKUP"
cp -R -p "$HOME/.only-my-mem0ry/." "$BACKUP/"
cd /ABS/PATH/only-my-mem0ry
git pull --ff-only
./install.sh
)
```

If `MEM0_CHROMA_PATH` points elsewhere, back up that store's parent directory instead;
`install.sh` prints the selected path and its source.

If installation stops with `Rollback paused`, leave the current files in place
until launchd status is available. Close clients and verify that the service's
plist path and program match this installation. Stop only that agent and confirm
both unregistration and process exit. Move the new files aside, restore the
reported plist and venv backups to their original paths, then rerun `./install.sh`.
Do not stop a different service with the same label.

`install.sh` refreshes dependencies and the launchd definition and keeps your settings:
each one comes from an environment variable you pass now, else from the installed plist
(variables you added by hand included), else from the default. It prints every value with
its origin and the path of the timestamped backup, and stops without changing anything
when the installed plist cannot be read. Starting the backend with
`launchctl kickstart gui/$(id -u)/com.only-my-mem0ry.server` is enough for
correctness; an already open compatible client session does not have to re-list
tools. Restart the client when convenient so it uses the new proxy code and its
performance improvements.
Stores created before the 0.2.0 embedder change need the migration choice in
[Search ranking and tuning](#search-ranking-and-tuning).

### Roll back

- **Search behavior only:** set `MEM0_RECALL_PIPELINE=legacy` in the backend
  environment and restart the backend. This switches memory search back to the
  pre-v2 path and does not use the v2 recall state for ranking; it does not remove
  the v2 management tools or erase their data.
- **Search answer shape:** `full_text=True` per call, or `MEM0_SEARCH_BUDGET=0`
  on the backend, restores the pre-v0.10 full-text output. Text tools already
  keep the compatible wrapped output schema by default; if you explicitly opted
  into `MEM0_WRAP_TEXT_RESULTS=0`, unset it — and only re-enable it while no
  client session is open across the switch.
- **Code:** stop the backend, check out the prior source version, and re-run
  `./install.sh`. The installer of a version before 0.10.0 writes the defaults, so pass your
  port, embedder etc. again or put the `.bak` plist back. Older code ignores the v2 sidecar keys/files, so the data remains for a later upgrade, but **while the old code is running it can show expired, future, retired or superseded memories as current facts** because it does not understand their validity/status metadata. Data restoration is normally unnecessary; use the backup only if something actually went wrong.

The detailed operational apply/rollback runbook is
[docs/recall-v2.ko.md §7–8](docs/recall-v2.ko.md#7-적용-절차-운영) (Korean).

---

## Architecture at a glance

```
  ┌────────────┐  stdio   ┌───────────────┐   HTTP 127.0.0.1:8765   ┌─────────────────────┐
  │ MCP client │─spawns──▶│  mem0_proxy   │────────────────────────▶│  mem0 backend (one) │
  │            │◀─tools───│ (per client)  │  forwards + keepalive   │  embed + Chroma     │
  └────────────┘          └───────────────┘                         └─────────────────────┘
        │ close ─▶ proxy dies ─▶ backend idle-exits (frees RAM)              ▲ single writer
   more clients ── each spawns its own lightweight proxy ────────────────────┘ (shared backend)
```

Your client launches a tiny **stdio proxy**. The proxy starts the **shared HTTP
backend** on demand and forwards every tool call to it, keeping it warm while you
work. When the last client closes, the backend exits after its idle timeout.

---

## Tools

Tool definitions themselves occupy model context, and Recall v2 adds management
tools. If that overhead does not fit your client, `MEM0_TOOLSET=lean` hides eight
management tools while recall, feedback, and get remain (see
[docs/recall-v2.ko.md §10](docs/recall-v2.ko.md#10-남은-제약), Korean).

The MCP schema exposed by the server is authoritative. These are the common
forms; `…` means additional optional filters or controls documented in the schema.

### Retrieve and write

| Tool | What it does |
|------|--------------|
| `recall_context(query, project?, token_budget?, as_of?, layer?, …)` | **Preferred retrieval path.** Returns the memories that pass the relevance checks, within an estimated token budget, with long memories cut to key sentences. When none passes, `no_answer` is true and up to three of the closest are shown as `(weak match)`. What the project scope, a filter or its validity leaves out is counted in `left_out`. Includes ids, omissions, structuredContent and text. |
| `get_memories(ids, user_id?, max_chars?)` | Fetch full text and metadata for ids returned by retrieval/search, within the selected user's memories. |
| `search_memories(query, tags?, project?, as_of?, layer?, …, full_text?)` | Semantic/lexical search with composable filters (`mem_type`, `origin`, `min_confidence`, date windows, status, and more). Returns memories **with IDs** (📌 pinned, `[type]`, «provenance», `(conf: …)`, `#tags` shown). The default answer is budgeted and points omitted or shortened text to `get_memories(ids)`; `full_text=True` restores the pre-budget full output. |
| `add_memory(text, user_id?, tags?, mem_type?, origin?, source?, confidence?, supersedes?, force?, layer?, valid_from?, valid_to?)` | Store one fact verbatim. Returns nearby existing memories so the calling agent can reconcile instead of duplicating. `supersedes` records a replacement in the same call. |
| `add_memories(items_json, user_id?)` | Store many memories in one locked pass; `items_json` is a JSON array of memory objects. |
| `update_memory(memory_id, text)` | Replace/merge an existing memory; the prior text is archived to [history](#version-history) first. |
| `delete_memory(memory_id)` | Explicitly remove a memory; prior text is archived to history. Prefer supersede/retire for corrections you may need to audit. |
| `memory_feedback(memory_id, signal, query?, project?, …)` | Record useful / irrelevant / wrong / outdated / correction / withdraw feedback. Feedback has a limited effect on ranking and is never triggered merely by reads. |

### Inspect, scope, and correct

| Tool | What it does |
|------|--------------|
| `list_memories(user_id?, since?, until?)` | List memories, optionally within a created-date window. |
| `pin_memory(memory_id)` / `unpin_memory(memory_id)` | Add/remove a memory in the pinned **core** set; the memory itself remains stored either way. |
| `memory_history(memory_id)` / `restore_memory(memory_id, n?)` | Inspect archived prior versions and restore one reversibly. |
| `tag_memory(memory_id, tags)` | Set/replace free-form project or area tags. |
| `set_memory_type(memory_id, mem_type)` | Set one semantic type (`fact`, `decision`, `instruction`, `event`, …). |
| `set_provenance(memory_id, origin?, source?)` | Record explicit/inferred/imported origin and a free-text source. |
| `set_confidence(memory_id, confidence?)` | Record low/medium/high confidence. |
| `set_validity(memory_id, valid_from?, valid_to?)` | Set when the fact is valid, independent of when it was stored. A side left empty keeps its value, `none` clears it, both empty clears both. |
| `set_memory_layer(memory_id, layer?)` | Set semantic / episodic / procedural / working layer (`core` is reached by pinning). |
| `supersede_memory(new_id, old_ids, reason?)` | Mark older memories as replaced without deleting them. Going back works too: `supersede_memory(A, B)` after B had replaced A makes A current again. |
| `set_status(memory_id, status)` | Mark active/superseded/retired lifecycle state. |

### Aliases, cleanup, and relations

| Tool | What it does |
|------|--------------|
| `project_aliases(project?, aliases?, shared_tags?, remove?)` | Manage old project names/tags as aliases without retagging memories. |
| `propose_consolidation(user_id?, kinds?, limit?, analyze?)` | Analyze duplicates, conflicts, repeated preferences, stale working memory, run logs, and renames; creates **proposals only**. |
| `review_consolidation(proposal_id, decision, …)` | Explicitly approve, reject, or revert a proposal. Nothing is deleted and pins are not changed. |
| `add_relation(subject, predicate, object, evidence_ids, …)` | Record an evidence-backed entity relation. |
| `explore_relations(entity, depth?, user_id?, project?, …)` | Walk explicit and co-mentioned relations with their supporting evidence shown. |
| `remove_relation(relation_id, user_id?)` | Retract an explicit relation without touching the cited memory. |

**Prompt & resources** (for clients that expose them) make memory lookup easier —
the agent does not have to *remember* to search:

| Kind | Name | What it does |
|------|------|--------------|
| Prompt | `load_context(query?)` | Pull relevant memories into the conversation — invoke at the start of a task so the agent can use what is stored instead of asking again. Without a query, it lists all memories. |
| Prompt | `curate_memories()` | Maintenance pass: full inventory + usage stats, with instructions for the agent to merge duplicates, drop stale facts, rewrite, and re-balance core. |
| Prompt | `answer(question)` | Answer a question grounded **only** in stored memory — the server retrieves and packages relevant memories; the agent answers from them with `[id]` citations. No server-side LLM is involved. |
| Resource | `memory://all` | All stored memories (with IDs). |
| Resource | `memory://core` | The pinned **core** set. |
| Resource | `memory://search/{query}` | Hybrid-ranked memories for `query`. |

---

## Making memory use automatic

Storage is only half the problem. The other half is getting agents to *look
before they ask* and *save durable facts without being told*, which reduces
repeated explanations and the tokens spent on them. Three layers support that
behavior:

1. **Server instructions** (built in). Sent to every client in the MCP
   initialize response; clients that expose MCP instructions may inject them into
   the agent's system prompt: look up memory at task start and before asking the
   user anything, save durable facts the moment they appear, reconcile instead of duplicating,
   never store secrets. Both the backend and the proxy declare them (a FastMCP
   proxy answers initialize itself), see `server/mem0_instructions.py`.
2. **Tool descriptions with usage triggers** (built in). `recall_context`,
   `search_memories`, and `add_memory` say when they should be used, so even an
   agent that reads only the tool schema knows *when* to call them.
3. **A rules-file snippet** (recommended). Clients differ in whether they
   expose server instructions, so for maximum reliability also paste this into
   the agent's persistent rules (`AGENTS.md`, `CLAUDE.md`, `.cursorrules`, Kiro
   steering, ...):

   ```markdown
   ## Long-term memory (only-my-mem0ry)
   You have persistent memory shared with the user's other LLM clients/agents.
   Use it without being asked:
   - Task start: call recall_context with the task's key terms and the current project
     (use search_memories for exact filters).
   - Before asking the user anything: recall first — the answer may already be stored;
     if recall returns no_answer, use a weak match only if it states the answer;
     otherwise say it is not stored.
   - On learning a durable fact (decision, preference, config, path, environment quirk):
     call add_memory immediately, one atomic fact per call.
   - Reconcile, don't duplicate: update_memory to refine/merge; use the
     supersedes parameter on add_memory or supersede_memory when a new fact
     replaces an old one; delete only junk.
   - Never store secrets (passwords, API keys, tokens).
   ```

---

## Core memory (loaded every session)

Search-based memory has one structural limitation: the agent must *decide* to
search. **Core memory** covers that gap. Pin the handful of must-not-forget facts —
project identity, key paths, environment, core preferences — and they are mirrored
to a plain file, `~/.only-my-mem0ry/CORE_MEMORY.md`, that your persistent rules load
**every session**. Those facts reach the agent without a tool call or dependence on
search ranking.

- **Pin / unpin.** `pin_memory(memory_id)` adds a memory to core; `unpin_memory(memory_id)`
  removes it. Either way the memory stays stored and searchable; pinned entries
  show 📌 in `search_memories` / `list_memories`.
- **Pin budget.** New pins must fit `MEM0_CORE_BUDGET` (default 4000 text
  characters). Every new pin is checked at full length, even if already retired,
  superseded or expired. After admission only current and future pins reserve
  space. Editing or restoring a pin can
  exceed the budget and gives a warning. Unpin or shorten entries to free space.
- **Activate it once.** Add a line to your persistent rules file so the agent
  reads the mirror at the start of every session:

  ```markdown
  ## Core memory (loaded every session)
  At the START of every session, read ~/.only-my-mem0ry/CORE_MEMORY.md — the user's
  pinned core memory. (Claude Code: import it with `@~/.only-my-mem0ry/CORE_MEMORY.md`.)
  ```

Core holds what is true now: a pinned memory that is superseded, retired, expired or
not valid yet has its text left out. Future pins show their id and start time
and reserve space. Retired, superseded and expired pins do not reserve space. An entry whose validity ends says so (`holds until …`), because
the file does not change by itself.

The mirror file is auto-generated (re-synced when core changes and at backend
startup) — never edit it by hand. Core is also exposed as the `memory://core`
resource and shown at the top of `load_context`.

---

## Tags

Memories can carry **tags** — short labels, typically a project name (`harbor-cms`) or
area (`infra`) — so you can narrow a search to one context:

- **Set tags** when storing: `add_memory(text, tags="harbor-cms, infra")`, or label an
  existing memory with `tag_memory(memory_id, "harbor-cms")` (an empty string clears them).
- **Scope a search**: `search_memories(query, tags="harbor-cms")` returns only memories
  carrying **any** of those tags. Without `tags`, search spans everything — so
  shared/common facts stay visible across every project.
- Tags render as `#tag` in `search_memories` / `list_memories`, and the HTML
  memory viewer gains a tag filter.

Tags live in the sidecar (`memory_meta.json`), **not** in the vector store, so they
survive `update_memory` and never affect embeddings or ranking. They filter hybrid search results after retrieval and complement
`user_id` (a full partition) and pinning a fact into **core**.

---

## Project aliases (renames without retagging)

When a project is renamed, record the old name instead of rewriting old memories:

```text
project_aliases(project="harbor-cms", aliases="dockside-cms")
```

Names are matched without regard to case or separators and resolve in both directions. A search
or retrieval scoped to `harbor-cms` then considers memories tagged `harbor-cms` or
`dockside-cms`, those whose text names the project, and untagged/shared-tag memories.
`shared_tags` configures that shared/domain-tag list; unless you configure it, a
built-in default list applies.

A tag can just as well be an area (`auth`, `database`). So when nothing in the scope
matches well, matching memories with other tags are shown too, marked `(weak match,
outside the scope)`. Memories tagged for another project in `projects.json` are not
shown: the answer only says how many match and under which tag. A project scope narrows
retrieval; it is not a security boundary, and explicit relations can still expand to
linked evidence. `user_id` is the hard data partition inside the store, but it is not
a credential or access-control boundary against a caller that can already reach the
trusted local backend.

---

## Memory types

Beyond free-form tags, each memory can carry **one semantic type** — a category
that says *what kind of thing* it is. Where a tag answers "which project?", a type
answers "is this a decision, a preference, a fact, an instruction…?" so you can
narrow retrieval by kind ("show me the user's *preferences*", "what *decisions* were
made?"). The vocabulary is a fixed set of **13 categories** (inspired by
[memanto](https://github.com/moorcheh-ai/memanto)'s typed memory):

> `fact` · `preference` · `decision` · `instruction` · `goal` · `commitment` ·
> `relationship` · `context` · `event` · `learning` · `observation` · `artifact` ·
> `error`

- **Type a memory** when storing: `add_memory(text, mem_type="decision")`, or set
  it later with `set_memory_type(memory_id, "decision")` (an empty string clears it). On
  `add_memory` an unrecognized type is **ignored with a warning** — the memory is
  still stored (never dropped), so you lose no data; you can type it afterwards.
  `set_memory_type` validates first and rejects an unknown type.
- **Scope a search**: `search_memories(query, mem_type="decision")` returns only
  memories of that type. It **combines with `tags`** (AND): e.g.
  `search_memories("auth", tags="harbor-cms", mem_type="decision")` finds *harbor-cms*
  decisions about auth. Without `mem_type`, search spans every type.
- Types render as a `[type]` label in `search_memories` / `list_memories` (and in
  the `curate_memories` inventory), and the HTML viewer gains a type filter and a
  clickable type chip per card.

A memory has **at most one** type (unlike tags, which are many and free-form); the
controlled vocabulary keeps the categorization consistent and filterable. Like
tags, the type lives in the sidecar (`memory_meta.json`), **not** the vector store,
so it survives `update_memory` and never affects embeddings or ranking — it is a
pure post-filter over hybrid search.

---

## Provenance and confidence

The sidecar can also record *where a memory came from* and *how confident the
agent was* (inspired by [memanto](https://github.com/moorcheh-ai/memanto)):

- **Provenance** — `origin` (a fixed vocabulary: `explicit` = the user stated it,
  `inferred` = the agent inferred it, `imported` = imported from a file or document) plus a
  free-text `source` (e.g. `"user chat"`, `"file:report.pdf#p3"`). Set it when
  storing — `add_memory(text, origin="explicit", source="kickoff call")` — or later
  with `set_provenance(memory_id, origin, source)` (both empty clears it). Renders as
  `«explicit · kickoff call»`.
- **Confidence** — a coarse `low` / `medium` / `high` (deliberately **not** a float,
  which avoids false precision; the calling agent judges it). Set with
  `add_memory(text, confidence="high")` or `set_confidence(memory_id, "high")` (empty
  clears). Renders as `(conf: high)`.

Both **narrow retrieval** and combine (AND) with `tags`/`mem_type`:
`search_memories("auth", origin="explicit", min_confidence="medium")` returns only
explicit, ≥medium-confidence memories about auth. `min_confidence` is a quality
filter — memories with **no** confidence set are excluded when it is used. On
`add_memory` an unknown `origin`/`confidence` is **ignored with a warning** (the
memory is still stored — no data loss); the `set_*` tools reject an unknown value. Like tags/types, provenance and confidence live in the sidecar
(`memory_meta.json`), so they survive `update_memory` and never affect
embeddings/ranking, and the HTML viewer gains filter dropdowns + chips for both.

---

## Date-based filtering

mem0 already stores each memory's `created_at` and `updated_at`. `search_memories`
and `list_memories` expose them as **date filters** (`YYYY-MM-DD`, inclusive, day
granularity) so you can ask time-bounded questions:

- `search_memories(query, since="2026-06-01")` — created on/after a date.
- `search_memories(query, until="2026-06-14")` — created on/before a date.
- `search_memories(query, changed_since="2026-06-10")` — **last changed**
  (updated, else created) on/after a date — memanto's `--changed-since`.
- `list_memories(since=…, until=…)` — list within a created-date window.

These filters use existing metadata after retrieval (no extra storage), so
ranking is unaffected; they combine (AND) with the tag/type/origin/confidence
scopes. A date that cannot be parsed is rejected with a clear message.

---

## Version history

`update_memory` and `delete_memory` no longer lose the old text: the prior version
is **archived to the sidecar first** (principle: never destroy without a backup),
capped at `MEM0_HISTORY_DEPTH` entries per memory (default 5; `0` disables). A
deleted memory's history is **kept**, so it can still be inspected and restored.

- `memory_history(memory_id)` lists archived versions (newest first), the current
  text and the operation (update/delete) that replaced each one.
- `restore_memory(memory_id, n)` restores version `n` (n=1 = most recent prior). If the
  memory still exists it is updated in place (the current text is archived first, so
  a restore is itself reversible); if it was **deleted**, the old text is re-added as
  a **new** memory id (the original vector is gone), and its tags/type/provenance/
  confidence are not carried over.

History lives in the sidecar like every other dimension, so it never touches the
vector store or ranking.

---

## Keeping memory tidy

Every search records lightweight usage statistics — retrieval count and last-used
date — for each memory. The `curate_memories` prompt turns those statistics into a
maintenance review: it lays out the full inventory (📌 pinned, created date, usage)
and asks the agent to merge duplicates, remove stale facts, tighten wording, and
rebalance what deserves a pinned core slot, one tool call at a time. It also flags
likely duplicate clusters — memories whose cosine similarity is at least
`MEM0_DUP_THRESHOLD`, computed locally over the stored embeddings with no LLM — as
merge candidates. Conflict suspects are pairs in the same-topic cosine band
(`[MEM0_CONFLICT_LOW, MEM0_DUP_THRESHOLD)`) that disagree on a number, weekday,
boolean/antonym, or negation (for example `port 5432` ↔ `port 5433`, or
`deploy on Friday` ↔ `deploy on Monday`). These are deterministic hints, never LLM
verdicts, so confirm and reconcile them explicitly. Run the review periodically or
whenever memory feels noisy. Low usage alone is never a reason to delete: durable
facts stay.

`curate_memories` is the older agent-driven prompt; any change still happens through
explicit memory tool calls (including delete/update where the agent confirms them).
The v2 `propose_consolidation` path is stricter: it creates proposals only, and
`review_consolidation` applies or reverts them only on explicit approval. It calls
memories a duplicate or one repeated preference only when the one it keeps says
everything the others say. If a value differs, or a word is missing, replaced or moved
("is" → "was", "from A to B" → "from B to A", `API_KEY` → `API_KEYS`), the two may be an
old and a new fact, so the proposal asks which one holds and shows the words that differ.

### Scheduled proposals

Set `MEM0_CONSOLIDATE_MINUTES=1440` in the backend environment for daily analysis
of `MEM0_DEFAULT_USER`. For a source install, run `MEM0_CONSOLIDATE_MINUTES=1440 ./install.sh`
to persist it. Use `0` to disable it explicitly because reinstalling keeps settings.
Changes take effect on backend restart. The default is off. Use whole minutes
from 1 to 525600. Invalid settings disable scheduling and log a warning.

The backend checks at startup and about every minute while running. The first
run is immediate. Subsequent runs use the last successful completion in the
auxiliary database. Idle shutdown still works. Missed runs collapse into one on
next start. Analysis shares the store lock with interactive requests. Failures
are logged and retried on the next check. If a crash interrupts the completion
record, another pass can run but identical proposals reuse their ids.

With the full toolset, call `propose_consolidation(analyze=False)` to list pending
proposals. The backend log reports counts and skipped checks (including the
`MEM0_DUP_MAX_DOCS` limit). Only explicit `review_consolidation` approval can
apply a proposal. Scheduling never merges, retires or deletes memories.

---

## File import, batch add, and export

- **Import a file as memories.** `server/ingest_file.py` extracts text and splits
  it into **deterministic** chunks (paragraph boundaries plus a size target and a
  slight overlap; no LLM and no summarization). Each chunk is stored with the
  filename as a tag, `origin=imported`, and `source=file:<name>#chunk<i>`. Plain
  text, Markdown, CSV/TSV, JSON, and logs need only the standard library. PDF,
  DOCX, and XLSX use optional parsers isolated in `requirements-ingest.txt`, so
  install them only if you import those formats. Writing needs exclusive store
  access, so stop the backend first (the same rule as the migrations), or pass
  `--dry-run` to preview chunks:
  ```bash
  .venv/bin/python server/ingest_file.py notes.md
  .venv/bin/python server/ingest_file.py report.pdf --target-chars 1000 --overlap 120
  .venv/bin/python server/ingest_file.py notes.md --dry-run   # preview, write nothing
  ```
- **Batch add.** The `add_memories(items_json)` tool stores many memories in one
  locked pass. `items_json` is a JSON array of `{text, tags?, mem_type?, origin?,
  source?, confidence?}` objects. It is the bulk counterpart of `add_memory`, and
  the import CLI uses it internally.
- **Inspect visually.** `server/build_memory_viewer.py` generates a read-only,
  self-contained `memory-viewer.html` (run `.venv/bin/python
  server/build_memory_viewer.py --open` to open it). Like the export, it reads the
  store and sidecar directly; no running backend is required.
- **Export everything.** `server/export_memory.py` writes all memories to one
  Markdown (`MEMORY.md`-style) or JSON file: id, text, type, tags, provenance,
  confidence, and created/updated dates. Like the viewer, it reads the store and
  sidecar **directly** (no model, no LLM, no running backend):
  ```bash
  .venv/bin/python server/export_memory.py                # -> ~/.only-my-mem0ry/MEMORY.md
  .venv/bin/python server/export_memory.py --format json  # -> ~/.only-my-mem0ry/memory-export.json
  ```
  These offline tools inherit absent `MEM0_*` settings from the installed launchd
  plist, so a custom store/model/user is the same one the backend uses. An environment
  variable passed to the command still wins. A present but unreadable plist stops the
  tool instead of silently opening the default store.

  Current limitation: the viewer and export do not expose feedback, proposals,
  explicit relation records, aliases, or version history. Export is an inspection/
  interchange file, not a full backup. Copy `~/.only-my-mem0ry` for backup.

---

## How memory works (the client does the reasoning)

Mem0's value is "smart memory": extract durable facts, then add, update, or
delete entries so memory stays deduplicated and consistent. That normally needs an
LLM. **Your MCP client is already an LLM**, so it does the reasoning and drives
these tools:

1. **Extract** the smallest facts worth keeping from the conversation.
2. Use **`search_memories`** to find related, duplicate, or contradictory entries.
3. **Reconcile**: `add_memory` (new) · `update_memory` (refine/merge) ·
   `supersede_memory`/`set_status` (replace/retire) · `delete_memory` (junk only).

To make step 3 easy, `add_memory` returns the nearest existing memories with their
cosine similarity and **warns when the new entry looks like a near-duplicate**
(similarity ≥ `MEM0_DUP_THRESHOLD`), so you reconcile (update/merge) instead of
piling up redundant copies. Under the hood the server uses mem0's `infer=False`
path — embed and store verbatim — so writes avoid a model call and stay
deterministic.

---

## Search ranking and tuning

Search is **hybrid by default**: dense vector similarity (semantic) is combined
with a local BM25 lexical signal, so both paraphrases *and* exact identifiers (file
paths, environment-variable names, IPs, function names) can be found. Fusion defaults
to **`rescue`**: it keeps the dense ranking and only *adds* exact matches the vector
model missed, so it is designed not to reorder good dense results (its benefit grows
as the store gets larger). A more aggressive Reciprocal Rank Fusion is available via
`MEM0_FUSION=rrf`; it can reorder dense results, so measure first. Turn hybrid off
with `MEM0_HYBRID_SEARCH=0`. It needs no extra dependency and is local and
deterministic.

**Measure before you tune.** `server/eval_recall.py` builds a *throwaway* store
with a labeled corpus and reports hit@k / MRR for dense vs hybrid (it never touches
your real store or the backend):

```bash
.venv/bin/python server/eval_recall.py
EVAL_VERBOSE=1 .venv/bin/python server/eval_recall.py   # per-query first-hit ranks
```

**The default embedder is `intfloat/multilingual-e5-small`** (384-dim, ~470 MB),
because the project is designed for bilingual Korean/English memory stores, and an
English-only model misses Korean and cross-lingual search. Swapping `MEM0_EMBEDDER_MODEL` on a *populated* store
breaks ranking because existing vectors were produced by the old model. Stop the
backend, then re-embed (the migration backs up first):

```bash
# e.g. re-embed an older store with the current default
MEM0_EMBEDDER_MODEL=intfloat/multilingual-e5-small MEM0_EMBEDDER_DIMS=384 \
    .venv/bin/python server/migrate_reembed.py
```

After migration, configure the backend with the **same** model/dims — normally by
re-running `install.sh` with those environment variables — before restarting it.

> **Upgrading from a version before 0.2.0?** The old default was
> `all-MiniLM-L6-v2`. After updating, either re-embed your store (command above,
> with the new default `intfloat/multilingual-e5-small`) **or** keep the old model
> by setting `MEM0_EMBEDDER_MODEL=sentence-transformers/all-MiniLM-L6-v2` for the
> backend. Otherwise new query vectors won't match your stored vectors and recall
> degrades sharply.

**Measured (reference only, not a v2 release result).** This table is
carried forward from snapshot `a057eab`; the evaluation corpus is 31 memories with
22 Korean/English and cross-lingual queries in `server/eval_recall.py`. The original table does
not record machine/package versions, so use it as an embedder-selection reference
rather than as a reproducible release benchmark:

| embedder (384-dim) | download | hit@1 | hit@3 | hit@5 | MRR |
|---|---|---|---|---|---|
| `intfloat/multilingual-e5-small` (**default**) | ~470 MB | **0.86** | **1.00** | **1.00** | **0.92** |
| `all-MiniLM-L6-v2` (English-only, lighter) | ~90 MB | 0.73 | 0.82 | 0.91 | 0.79 |
| `paraphrase-multilingual-MiniLM-L12-v2` | ~470 MB | 0.77 | 0.86 | 0.86 | 0.81 |

All three are 384-dim, so `MEM0_EMBEDDER_DIMS` stays `384`. If your store is
**English-only** and you want the smallest download, run the same migration with
`MEM0_EMBEDDER_MODEL=sentence-transformers/all-MiniLM-L6-v2` instead.

---

## Automatic start and stop

1. When your IDE or CLI opens, it starts `server/mem0_proxy.py` (stdio) as a
   child process.
2. The proxy runs `launchctl kickstart` if the shared backend is not already
   running, then forwards tool calls and sends a periodic keepalive.
   If the backend dies during a call, the call ends with an error that asks you to check
   whether it was saved; the proxy never repeats it on its own. A slow backend is waited for.
3. When you close the client, the proxy exits. Once no client is keeping the
   backend alive, the backend exits after `MEM0_IDLE_TIMEOUT` seconds and frees
   its RAM. It waits for in-flight memory operations first, so a write is not
   cut off mid-operation.
4. Open any configured client again, and the proxy starts the backend again.

Every proxy connects to the **same** backend, so exactly one process writes to
Chroma even when several clients are open at once.

The launchd agent runs as `ProcessType=Standard`. As `Background`, macOS keeps it on slow
cores: in one measurement it took 35–55 s instead of 8.5 s to start (the proxy waits 40 s) and
160–420 ms instead of about 40 ms per search. In exchange it competes with other apps for the
CPU while it starts or searches.

---

## Configuration

**Backend** (`server/mem0_mcp_server.py`). Pass any variable below to `install.sh`
(e.g. `MEM0_EMBEDDER_MODEL=… MEM0_EMBEDDER_DIMS=… ./install.sh`; `MEM0_MAX_FILES` sets the
launchd file limit): it is written to the launchd agent and kept by later runs. Or edit
`~/Library/LaunchAgents/com.only-my-mem0ry.server.plist` and reload it. An `export` of a
`MEM0_…` variable in your shell counts as passed, so look at the values it prints:

| Var | Default | Notes |
|-----|---------|-------|
| `MEM0_IDLE_TIMEOUT` | `600` | seconds of inactivity before the backend exits; `0` disables |
| `MEM0_EMBEDDER_MODEL` | `intfloat/multilingual-e5-small` | local embedder |
| `MEM0_EMBEDDER_DIMS` | `384` | must match the model |
| `MEM0_CHROMA_PATH` | `~/.only-my-mem0ry/chroma` | vector store location |
| `MEM0_MCP_HOST` | `127.0.0.1` | backend bind host; keep loopback unless every client/network is trusted |
| `MEM0_COLLECTION` | `mem0` | Chroma collection name |
| `MEM0_DEFAULT_USER` | `developer_workspace` | default `user_id` |
| `MEM0_RELATED_TOPK` | `3` | nearest memories `add_memory` shows |
| `MEM0_SEARCH_TOPK` | `10` | results `search_memories` returns |
| `MEM0_CORE_BUDGET` | `4000` | character budget for new pins, including space reserved for future pins |
| `MEM0_CORE_FILE` | `<store parent>/CORE_MEMORY.md` | core mirror file read by persistent rules |
| `MEM0_META_FILE` | `<store parent>/memory_meta.json` | sidecar: pins, per-memory metadata/usage, archived history |
| `MEM0_HYBRID_SEARCH` | `1` | hybrid vector+lexical retrieval; `0` = vector only |
| `MEM0_FUSION` | `rescue` | `rescue` (preserves vector order) or `rrf` (more aggressive) |
| `MEM0_RRF_K` | `60` | RRF constant (used only when `MEM0_FUSION=rrf`) |
| `MEM0_BM25_MAX_DOCS` | `5000` | cap on lexical scan size for very large stores |
| `MEM0_DUP_THRESHOLD` | `0.92` | cosine similarity at or above this flags a near-duplicate (`add_memory` warning + `curate_memories` clusters); tuned for the default embedder, measure again if you swap it |
| `MEM0_DUP_MAX_DOCS` | `2000` | skip the O(n²) duplicate scan in `curate_memories` above this many memories |
| `MEM0_HISTORY_DEPTH` | `5` | archived prior versions kept per memory (`update_memory`/`delete_memory`); `0` disables history |
| `MEM0_CONFLICT_LOW` | `0.80` | lower bound of the conflict-suspect cosine band (upper bound is `MEM0_DUP_THRESHOLD`) |
| `MEM0_RECENCY_BIAS` | `0` | opt-in recency weighting over the fused ranking; `0` = off (a value `<1` only breaks near-ties; measure before raising) |
| `MEM0_CONFIDENCE_BIAS` | `0` | opt-in confidence tie-break weight; `0` = off |
| `MEM0_RECALL_PIPELINE` | `v2` | `legacy` = exact pre-v2 search path (configuration rollback) |
| `MEM0_RECALL_BUDGET` | `1200` | default `recall_context` token budget (estimate) |
| `MEM0_WEAK_FILL` | `3` | when an answer has at most one strong match, the closest memories are added up to this many, marked `(weak match)`; `0` turns this off |
| `MEM0_RERANKER` | (off) | `bge-m3` = optional local multilingual reranker |
| `MEM0_TOOLSET` | `full` | `lean` hides eight management tools from the exposed schema |
| `MEM0_SEARCH_BUDGET` | `1500` | estimated token budget for memory text in a `search_memories` answer; `0` = full text (also `full_text=True`) |
| `MEM0_WRAP_TEXT_RESULTS` | `1` | `0` = text-only answers (no wrapped `structuredContent {"result": …}` copy); opt-in only when no client session spans the switch |
| `MEM0_ACCESS_FLUSH_SECONDS` | `2` | usage stats are written within this many seconds (and on shutdown); `0` = on every read |
| `MEM0_INDEX_CACHE` | `<state>/cache/recall-index-v1.json` | derived recall index kept for fast restarts; `off` disables |
| `MEM0_AUTO_OFFLINE` | `1` | run Hugging Face offline when the embedder is fully cached; `0` = leave HF settings alone |
| `MEM0_TELEMETRY` | `False` | mem0's anonymous telemetry, off unless explicitly enabled |
| `MEM0_MCP_PORT` | `8765` | backend HTTP port (must match the proxy) |
| more | | see [docs/recall-v2.ko.md §4](docs/recall-v2.ko.md#4-설정-기본값) |

**Proxy** (`server/mem0_proxy.py`; set via the `env` block of your MCP config):

| Var | Default | Notes |
|-----|---------|-------|
| `MEM0_MCP_PORT` | `8765` | backend port to reach / kickstart |
| `MEM0_SERVER_LABEL` | `com.only-my-mem0ry.server` | launchd label to start on demand |
| `MEM0_PROXY_KEEPALIVE` | `clamp(IDLE/3, 5, 120)` | seconds between keepalive pings |
| `MEM0_BACKEND_READY_TIMEOUT` | `40` | seconds to wait for the backend to come up |
| `MEM0_PROXY_REUSE_SESSION` | `0` | fresh upstream session per call (isolates concurrent failures); `1` reuses one session for lower latency when calls do not overlap |
| `MEM0_PROXY_VALIDATE` | `0` | `1` = re-validate each result in the proxy too (the client validates anyway) |

---

## Why this design

- **The client does the reasoning.** Running a *second* local LLM just to
  re-extract facts was the biggest source of friction (had to stay running, use an
  instruction-following model, and was slow). Since the calling agent is already an
  LLM, we drop that entirely and use mem0's verbatim-store path. (mem0 still
  constructs an LLM client internally; it is wired so it is **never contacted**.)
- **One shared HTTP backend.** Plain MCP stdio starts a *separate* server per
  client — multiple clients would open the same Chroma store with multiple
  writers (lock/corruption risk) and can orphan into zombie processes. A single
  shared backend gives one writer and no duplicates. Inside that backend a single
  global lock serializes **every** memory operation (reads *and* writes), so
  concurrent calls from multiple clients cannot interleave inside the store —
  they queue and run one at a time, reducing corruption risk. An OS-level file lock on the store
  directory enforces the single writer: a second backend pointed at the same
  store refuses to start rather than risk corruption. (Data-loss safety is
  prioritized over throughput here; memory operations are usually fast and infrequent, so the
  serialization is normally not noticeable.)
- **A per-client stdio proxy for lifecycle.** The proxy is lightweight (no
  embedder/Chroma) and its lifetime tracks the client, so the backend can start
  on launch and stop on close — the on-demand behavior a bare HTTP URL cannot
  provide.
- **Idle auto-exit frees RAM.** The backend keeps the embedder and index structures
  resident while running; after the last client disconnects, it exits when the
  configured idle timeout expires and restarts on the next launch.

---

## Development

The server is split into small, focused modules so the core logic is easy to test
in isolation:

- `server/mem0_text.py`, `mem0_recall.py`, `mem0_budget.py`, `mem0_lifecycle.py`,
  `mem0_projects.py`, `mem0_aux.py`, `mem0_graph.py`, and `mem0_consolidate.py` —
  stdlib-only recall-v2 logic for query analysis, ranking, budgets, validity periods,
  aliases, feedback/proposals, relations, and consolidation.
- `server/mem0_retrieval.py` — pure retrieval primitives (tokenizer, BM25, rank
  fusion). Stdlib-only; no embedder or Chroma, so it imports instantly.
- `server/mem0_store.py` — shared store/meta/migration helpers (paths, atomic
  writes, the pin/usage sidecar, the core-file mirror, backend liveness, Chroma
  backup/recreate). Imported by the server and reused by migration scripts and
  the viewer.
- `server/mem0_schemas.py` and `mem0_instructions.py` — structured tool output
  schemas and the built-in client instructions; `mem0_rerank.py` isolates the
  optional local reranker.
- `server/mem0_mcp_server.py` — the MCP tools/prompts/resources, lifecycle, and the
  dense + hybrid search that wires the modules together; `mem0_proxy.py` is the
  per-client stdio proxy.

Run the tests and linter (dev tools only — **not** runtime deps, so they stay out
of `requirements.txt`):

```bash
.venv/bin/python -m pip install pytest ruff
.venv/bin/python -m pytest           # unit + integration + real-MCP e2e tests
.venv/bin/ruff check server tests bench launchd  # full local lint; CI leaves out bench
```

The unit tests cover the pure modules and need no model; the integration tests
exercise the real server on a throwaway store, and `test_mcp_e2e.py` starts an HTTP
backend plus stdio proxy on a free port. `tests/conftest.py` redirects the store,
sidecar, aux DB, projects file, core mirror, and mem0 state into a temp directory,
and runtime-dependent tests **skip automatically** when the runtime deps are not
installed. GitHub Actions (`.github/workflows/ci.yml`) installs only pytest/ruff
and runs them on Python 3.10–3.13, so those runtime-dependent tests skip in CI.

**Dependencies.** `mem0ai` is pinned exactly (`==2.0.4`) because the server relies
on specific mem0 2.0.4 internals; the rest use compatible ranges capped below the
next major (`fastmcp`, `chromadb`, `sentence-transformers`). When you bump any
dependency, re-run the test suite and `server/eval_recall.py` first. The optional
file-ingest parsers (PDF/DOCX/XLSX) live separately in `requirements-ingest.txt` and
are **never** required at runtime — install them only to ingest those formats.

---

## FAQ

**What happened to the menu-bar toggle (and the old name)?**
Early versions shipped a menu-bar on/off switch and were named `mem0-mcp-toggle`.
The toggle was replaced by the automatic lifecycle above, and the project was
renamed to `only-my-mem0ry`.

**Does it need an LLM or API key?** The server needs neither: it uses a local
embedder and no server-side LLM. Your AI client still uses whatever model/account
you configured for that client.

**What's "core memory"?** Regular memories appear only when searched; pinned
*core* memories load into **every** session via `~/.only-my-mem0ry/CORE_MEMORY.md` (see
[Core memory](#core-memory-loaded-every-session)). Use `pin_memory` for the few facts you
always want in context.

**Where is my data?** `~/.only-my-mem0ry/chroma` (vectors), plus
`~/.only-my-mem0ry/CORE_MEMORY.md` (pinned-core mirror),
`~/.only-my-mem0ry/memory_meta.json` (pins, metadata, usage stats),
`memory_aux.sqlite3` (feedback/proposals/relations), `projects.json` (aliases), and
`mem0_history.db`. Uninstalling keeps them. Files the server creates are readable by your
account only. Modes of existing files and folders are left alone; to tighten an older
install once: `chmod -R go-rwx ~/.only-my-mem0ry`.

**Can I run several clients at once?** Yes — they all share the one backend
(single Chroma writer).

---

## Troubleshooting

- **Tools missing / client can't connect** → check the `command`/`args` paths in
  your MCP config point at this repo's `.venv/bin/python3` and
  `server/mem0_proxy.py`. The proxy logs to stderr (visible in your client's MCP
  logs).
- **Backend won't start** → confirm the agent is registered:
  `launchctl print gui/$(id -u)/com.only-my-mem0ry.server`. Check
  `~/Library/Logs/only-my-mem0ry.log`. Start it manually with
  `launchctl kickstart gui/$(id -u)/com.only-my-mem0ry.server`.
- **Log says "refusing to start a second Chroma writer"** → expected, not a bug:
  another backend already holds the store's single-writer lock
  (`~/.only-my-mem0ry/chroma/.writer.lock`). Only one backend may write at a time. Use
  the one that's already up, or stop it first
  (`launchctl kill TERM gui/$(id -u)/com.only-my-mem0ry.server`) before starting another.
  (During a normal restart the new backend briefly retries while the old one
  exits, so this only persists if a backend is genuinely still running.)
- **An answer says a file "cannot be read … nothing was changed"** → `memory_meta.json` or
  `projects.json` is damaged or not readable. The server never overwrites such a file:
  searching keeps working (with the last good copy, or with a warning line when there is
  none) and changes are refused. Fix the file or its permissions, or put a backup back; no
  restart is needed. A `memory_meta.json.journal` next to it is a change that was cut off;
  the server completes it, so leave it there.
- **First write is slow / needs internet** → the embedder downloads once. After
  it is cached, embedding runs locally; when the cache is complete the server uses
  Hugging Face offline mode by default, and FastMCP update checks are off. If the
  cached model does not load, the backend stops with the command that downloads it
  again (run it separately) instead of going online. Use `HF_HUB_OFFLINE=1` for
  strict offline use after checking startup.
- **Search feels off on an older store** → stores created before the cosine
  upgrade use Chroma's default L2 distance; with the backend stopped, run
  `.venv/bin/python server/migrate_cosine.py` to switch to cosine (reuses
  embeddings, backs up first). New installs already use cosine.
- **Free RAM right now** → close your clients (the backend exits), or
  `launchctl kill TERM gui/$(id -u)/com.only-my-mem0ry.server`.
- **Only runs while logged in** — it's a LaunchAgent (per-user GUI session), not
  a boot daemon.
- **Logs:** `~/Library/Logs/only-my-mem0ry.log`.

---

## Uninstall

```bash
./uninstall.sh
```

Close MCP clients first. The script verifies that the backend and legacy toggle agents
are unregistered. If verification fails it exits with an error and keeps the affected
plist. Repeating a normal uninstall is safe. Memories stay in place and the server
plist is retained alongside the original as `.plist.saved`. Reinstall uses explicit
environment values first, then the installed or saved plist, then defaults.
Update the client snippet if you change ports.

Before **permanent deletion**, make a backup. Run `./uninstall.sh --purge` and
type `DELETE`. This deletes recognized data in the default `~/.only-my-mem0ry`
store and the saved settings. Custom paths, a busy store, links or unknown files
(including exports) stop the purge. Agents may already have been removed.
Only a recognized Chroma schema with a single default collection and the app's
auxiliary database qualifies. The verified store is moved to a private temporary
directory before deletion. If cleanup fails, inspect the reported directory
and remove the remaining verified files there manually.
Both modes leave client settings, virtual environments, logs, the legacy app and
separate backups intact. Remove only the `only-my-mem0ry` entry in your client.

---

## License

MIT — see [LICENSE](LICENSE). Built on
[mem0ai/mem0](https://github.com/mem0ai/mem0),
[FastMCP](https://github.com/jlowin/fastmcp),
[Chroma](https://github.com/chroma-core/chroma), and
[sentence-transformers](https://github.com/UKPLab/sentence-transformers); each
retains its own license.
