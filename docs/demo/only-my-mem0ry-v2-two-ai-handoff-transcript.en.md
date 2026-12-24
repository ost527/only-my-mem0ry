# only-my-mem0ry v2 — two-AI memory handoff transcript

This is the accessibility transcript for a silent terminal video. The screen is normalized from the two clients' real JSON event streams, and this document is generated from the same `evidence.json`. Only model waiting time is compressed in playback; event order and content are not changed.

## Real clients used

- Client A (writer): Codex CLI `codex-cli 0.179.0`, model `gpt-6.3-astra`
- Client B (control and reader): Gemini CLI `0.52.0`, model `gemini-3-flash-preview`
- Server snapshot: `a057eab427d7c08cd2fc2bf1fa6c46c18ecb6ccd`; real `server/mem0_mcp_server.py` plus stdio `server/mem0_proxy.py`

## Isolation and control

- The memory server started against an empty disposable store; the live personal store was not used.
- Client B used separate fresh homes/sessions for control and read. Local file, shell and web tools were policy-denied, with read-only MCP memory tools allowed.
- The first empty-store control establishes that the later answer is not a guess: it came through the shared isolated MCP store.

## Run-specific fictional decision

```text
Project Kitebird decided that the 2026-12-21 release candidate uses rollout token heron-harbor-4579 and ships the offline-first sync planner behind feature flag KITE-HERON-4579; rollback means disabling the flag, never deleting local data.
```

- rollout token: `heron-harbor-4579`
- feature flag: `KITE-HERON-4579`
- memory id: `159f926d-847e-468b-a092-e7b8dbdd4c86`

## Phase-by-phase record

### 1. Empty-store control

Client `gemini`, model `gemini-3-flash-preview`, exit code `0`, elapsed `7.515` seconds

Prompt

```text
Project Kitebird의 저장된 배포 결정을 onlymy-demo MCP 메모리 서버에서 찾아 주세요. MCP 호출의 project 필터는 정확히 "Project Kitebird"로 지정하세요. shell, 파일, 웹, 로컬 메모리는 사용하지 마세요. 저장된 결정이 있으면 rollout token과 feature flag를 말해 주세요. 없으면 추측하지 말고 저장된 결정이 없다고만 한국어 한 문장으로 답하세요.
```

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

### 2. Client A writes the decision

Client `codex`, model `gpt-6.3-astra`, exit code `0`, elapsed `13.663` seconds

Prompt

```text
You are Client A in a clean demo. Use only the onlymy-demo MCP memory server; do not use shell, files, web, or any local memory. Store this fictional project decision verbatim as ONE memory, then reply with only the memory id and a one-sentence confirmation. Decision text: "Project Kitebird decided that the 2026-12-21 release candidate uses rollout token heron-harbor-4579 and ships the offline-first sync planner behind feature flag KITE-HERON-4579; rollback means disabling the flag, never deleting local data." Use mem_type="decision", tags="project-kitebird", origin="explicit", source="live-demo", confidence="high".
```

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

### 3. Fresh Client B recalls and applies it

Client `gemini`, model `gemini-3-flash-preview`, exit code `0`, elapsed `7.844` seconds

Prompt

```text
Project Kitebird의 저장된 배포 결정을 onlymy-demo MCP 메모리 서버에서 찾아 주세요. MCP 호출의 project 필터는 정확히 "Project Kitebird"로 지정하세요. shell, 파일, 웹, 로컬 메모리는 사용하지 마세요. 찾은 결정을 적용해 release checklist 한 줄을 한국어로 작성하고, 근거가 된 memory id와 정확한 rollout token 및 feature flag를 포함하세요. 저장된 결정이 없으면 추측하지 말고 없다고 답하세요.
```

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

## Validation result

The runner automatically verified that the control observed an empty store and did not say the run token/flag; the writer completed `add_memory` with the token and flag in the stored output; and the reader's MCP output plus final Korean answer contained the exact token, flag and memory id.

## Raw stream hashes

- `control-gemini.jsonl` — SHA-256 `cd8bb32c5c4c71a1ba810cc0830a05f6425c07c95df85b4dc3a96c3ae1abba96`, 2232 bytes
- `prompt-control.txt` — SHA-256 `d84c03f96fbf31a1c1763b1e66aebae5ce673f70200b984080b544cb0bd10892`, 434 bytes
- `prompt-read.txt` — SHA-256 `e03f5e302a9ffddfd3a641f6adc81b0fbb105ac63a679f54a227a24fd137b850`, 494 bytes
- `prompt-write.txt` — SHA-256 `4fd20d742fa2651711999681ae0a589695b9f531944f15029d8d297de785eba4`, 624 bytes
- `read-gemini.jsonl` — SHA-256 `684aca0f49cef66757ba6307aca6774c0f3046027cc97f3ecfd41eaf029e6acc`, 2654 bytes
- `write-codex.jsonl` — SHA-256 `434f2bcfd82a2d705a9d1549900faad70afe07d6898875b6923efa9fffa4512a`, 3623 bytes

Raw event streams are evidence artifacts rather than publication assets; they may contain disposable client session identifiers. The published video and transcript omit account identifiers, personal paths and credentials.
