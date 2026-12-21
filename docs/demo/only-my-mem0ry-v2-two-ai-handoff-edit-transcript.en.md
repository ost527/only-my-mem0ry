# only-my-mem0ry v2 — public edit transcript

This is the accessibility transcript for `only-my-mem0ry-v2-two-ai-handoff-edit.mp4`. The video is a public highlight edit of the original v2 run, produced offline from the validated evidence manifest without calling an AI or external API again. Model waiting time is removed; excerpts are only rearranged one step per screen.

## Original versus edit

- Original terminal v2 cut: `only-my-mem0ry-v2-two-ai-handoff.mp4` (23.25 seconds)
- This public edit: `only-my-mem0ry-v2-two-ai-handoff-edit.mp4` (45.00 seconds), SHA-256 `82ccec3da756f420e848fdd3e7ab133446d3ba048ba466a44514c96d6a795c9c`
- Raw client streams can contain disposable session/thread ids, so they are not distribution assets; the distributable evidence copy is redacted.

## Run-specific fictional decision

```text
Project Kitebird decided that the 2026-12-21 release candidate uses rollout token heron-harbor-4579 and ships the offline-first sync planner behind feature flag KITE-HERON-4579; rollback means disabling the flag, never deleting local data.
```

- rollout token: `heron-harbor-4579`
- feature flag: `KITE-HERON-4579`
- memory id: `159f926d-847e-468b-a092-e7b8dbdd4c86`

## Scene timing

- `00:00:00.000–00:00:05.000` — Opening and version disclosure
- `00:00:05.000–00:00:13.000` — Empty-store control
- `00:00:13.000–00:00:23.000` — Codex writes
- `00:00:23.000–00:00:32.000` — Fresh Gemini recalls
- `00:00:32.000–00:00:40.000` — Korean application
- `00:00:40.000–00:00:45.000` — Provenance

## Exact event excerpts

### 1. Empty-store control

Client `gemini`, model `gemini-3-flash-preview`, exit code `0`, elapsed `7.515` seconds

#### MCP `recall_context`

Input

```json
{
  "query": "deployment decisions",
  "project": "Project Kitebird"
}
```

Output

```text
🧠 No relevant memory for 'deployment decisions' (0 checked, none cleared the relevance bar). Say it is not stored rather than guessing.
```

#### MCP `search_memories`

Input

```json
{
  "query": "deployment",
  "project": "Project Kitebird"
}
```

Output

```text
🔍 No results. [project: Project Kitebird]
```

Final response

```text
저장된 결정이 없습니다.
```

### 2. Codex writes the decision

Client `codex`, model `gpt-6.3-astra`, exit code `0`, elapsed `13.663` seconds

#### MCP `search_memories`

Input

```json
{
  "query": "Project Kitebird KITE-HERON-4579"
}
```

Output

```text
🔍 No results.
```

#### MCP `add_memory`

Input

```json
{
  "text": "Project Kitebird decided that the 2026-12-21 release candidate uses rollout token heron-harbor-4579 and ships the offline-first sync planner behind feature flag KITE-HERON-4579; rollback means disabling the flag, never deleting local data.",
  "mem_type": "decision",
  "tags": "project-kitebird",
  "origin": "explicit",
  "source": "live-demo",
  "confidence": "high"
}
```

Output

```text
✅ Stored (id: 159f926d-847e-468b-a092-e7b8dbdd4c86) [decision] «explicit · live-demo» (conf: high) #project-kitebird: Project Kitebird decided that the 2026-12-21 release candidate uses rollout token heron-harbor-4579 and ships the offline-first sync planner behind feature flag KITE-HERON-4579; rollback means disabling the flag, never deleting local data.
```

Final response

```text
159f926d-847e-468b-a092-e7b8dbdd4c86

Stored verbatim as one memory with all requested metadata.
```

### 3. Fresh Gemini recalls and applies it

Client `gemini`, model `gemini-3-flash-preview`, exit code `0`, elapsed `7.844` seconds

#### MCP `recall_context`

Input

```json
{
  "query": "deployment decisions",
  "project": "Project Kitebird"
}
```

Output

```text
🧠 Recall 'deployment decisions' [project project kitebird] — 1 shown, ~141/1200 tokens (estimate)
1. [id: 159f926d-847e-468b-a092-e7b8dbdd4c86] [decision] (2026-12-21) Project Kitebird decided that the 2026-12-21 release candidate uses rollout token heron-harbor-4579 and ships the offline-first sync planner behind feature flag KITE-HERON-4579; rollback means disabling the flag, never deleting local data.  #project-kitebird
```

Final response

```text
릴리스 체크리스트: `KITE-HERON-4579` 피처 플래그를 활성화하여 offline-first sync planner를 배포하고, 배포 시 `heron-harbor-4579` 롤아웃 토큰을 사용한다. (근거 ID: 159f926d-847e-468b-a092-e7b8dbdd4c86)
```

## Raw stream hashes

- `control-gemini.jsonl` — SHA-256 `cd8bb32c5c4c71a1ba810cc0830a05f6425c07c95df85b4dc3a96c3ae1abba96`, 2232 bytes
- `prompt-control.txt` — SHA-256 `d84c03f96fbf31a1c1763b1e66aebae5ce673f70200b984080b544cb0bd10892`, 434 bytes
- `prompt-read.txt` — SHA-256 `e03f5e302a9ffddfd3a641f6adc81b0fbb105ac63a679f54a227a24fd137b850`, 494 bytes
- `prompt-write.txt` — SHA-256 `4fd20d742fa2651711999681ae0a589695b9f531944f15029d8d297de785eba4`, 624 bytes
- `read-gemini.jsonl` — SHA-256 `684aca0f49cef66757ba6307aca6774c0f3046027cc97f3ecfd41eaf029e6acc`, 2654 bytes
- `write-codex.jsonl` — SHA-256 `434f2bcfd82a2d705a9d1549900faad70afe07d6898875b6923efa9fffa4512a`, 3623 bytes

These hashes identify the unredacted private review streams. Distribution files use the redacted evidence manifest and omit client session/thread identifiers.

Generated file hashes are synchronized in the edit manifest and SHA256SUMS file.
