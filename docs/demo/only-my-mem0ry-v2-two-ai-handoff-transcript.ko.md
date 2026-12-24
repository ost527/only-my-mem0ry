# only-my-mem0ry v2 — 두 AI 클라이언트 메모리 인수인계 대화록

이 문서는 무음 터미널 영상의 접근성 대화록입니다. 화면은 두 클라이언트의 실제 JSON 이벤트 스트림을 정규화한 것이며, 이 문서는 같은 `evidence.json`에서 생성했습니다. 모델 대기 시간만 영상에서 압축했고 사건 순서와 내용은 바꾸지 않았습니다.

## 사용된 실제 클라이언트

- Client A(쓰기): Codex CLI `codex-cli 0.179.0`, 모델 `gpt-6.3-astra`
- Client B(대조군·회상): Gemini CLI `0.52.0`, 모델 `gemini-3-flash-preview`
- 서버 스냅샷: `a057eab427d7c08cd2fc2bf1fa6c46c18ecb6ccd`; 실제 `server/mem0_mcp_server.py`와 stdio `server/mem0_proxy.py`

## 격리와 대조군

- 메모리 서버는 비어 있는 일회용 저장소로만 시작했고 개인 라이브 저장소는 사용하지 않았습니다.
- Client B는 control과 read에 서로 다른 새 홈/세션을 사용했고, 로컬 파일·셸·웹 도구는 정책으로 차단했으며 MCP 읽기 도구만 허용했습니다.
- 첫 번째 빈 저장소 control에서는 정답이 없음을 확인했으므로, 뒤의 정답은 추측이 아니라 같은 MCP 저장소에서 온 것입니다.

## 실행별 가상의 결정

```text
Project Kitebird decided that the 2026-12-21 release candidate uses rollout token heron-harbor-4579 and ships the offline-first sync planner behind feature flag KITE-HERON-4579; rollback means disabling the flag, never deleting local data.
```

- rollout token: `heron-harbor-4579`
- feature flag: `KITE-HERON-4579`
- memory id: `159f926d-847e-468b-a092-e7b8dbdd4c86`

## 단계별 기록

### 1. 빈 저장소 대조군

클라이언트 `gemini`, 모델 `gemini-3-flash-preview`, 종료 코드 `0`, 소요 `7.515`초

프롬프트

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

최종 응답

```text
저장된 결정이 없습니다.
```

### 2. 클라이언트 A가 결정을 저장

클라이언트 `codex`, 모델 `gpt-6.3-astra`, 종료 코드 `0`, 소요 `13.663`초

프롬프트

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

최종 응답

```text
159f926d-847e-468b-a092-e7b8dbdd4c86

Stored verbatim as one memory with all requested metadata.
```

### 3. 새 클라이언트 B가 회상하고 적용

클라이언트 `gemini`, 모델 `gemini-3-flash-preview`, 종료 코드 `0`, 소요 `7.844`초

프롬프트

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

최종 응답

```text
릴리스 체크리스트: `KITE-HERON-4579` 피처 플래그를 활성화하여 offline-first sync planner를 배포하고, 배포 시 `heron-harbor-4579` 롤아웃 토큰을 사용한다. (근거 ID: 159f926d-847e-468b-a092-e7b8dbdd4c86)
```

## 검증 결과

러너는 다음을 자동으로 검증했습니다. control은 MCP가 비어 있음을 확인하고 run token/flag를 말하지 않았습니다. writer는 `add_memory` 완료 결과에 token과 flag가 있는지 확인했습니다. reader의 MCP 출력과 최종 한국어 응답에는 정확한 token, flag, memory id가 모두 있었습니다.

## 원본 스트림 해시

- `control-gemini.jsonl` — SHA-256 `cd8bb32c5c4c71a1ba810cc0830a05f6425c07c95df85b4dc3a96c3ae1abba96`, 2232 bytes
- `prompt-control.txt` — SHA-256 `d84c03f96fbf31a1c1763b1e66aebae5ce673f70200b984080b544cb0bd10892`, 434 bytes
- `prompt-read.txt` — SHA-256 `e03f5e302a9ffddfd3a641f6adc81b0fbb105ac63a679f54a227a24fd137b850`, 494 bytes
- `prompt-write.txt` — SHA-256 `4fd20d742fa2651711999681ae0a589695b9f531944f15029d8d297de785eba4`, 624 bytes
- `read-gemini.jsonl` — SHA-256 `684aca0f49cef66757ba6307aca6774c0f3046027cc97f3ecfd41eaf029e6acc`, 2654 bytes
- `write-codex.jsonl` — SHA-256 `434f2bcfd82a2d705a9d1549900faad70afe07d6898875b6923efa9fffa4512a`, 3623 bytes

원본 이벤트 스트림은 공개용이 아니라 검증 아티팩트이며 일회용 클라이언트 세션 식별자를 포함할 수 있습니다. 공개 영상과 대화록에는 계정 식별자, 개인 경로, 자격 증명을 넣지 않았습니다.
