# only-my-mem0ry v2 — 공개용 편집본 대화록

이 문서는 `only-my-mem0ry-v2-two-ai-handoff-edit.mp4`의 접근성 대화록입니다. 영상은 원래 v2 실행을 공개용으로 편집한 것이며, AI나 외부 API를 다시 호출하지 않고 검증이 끝난 실행 기록만 사용해 만들었습니다. 모델 대기 시간은 제거했고, 실제 기록에서 발췌한 내용만 한 단계씩 크게 배치했습니다.

## 원본과 편집본 구분

- 원래 터미널 v2 버전: `only-my-mem0ry-v2-two-ai-handoff.mp4` (23.25초)
- 이 공개용 편집본: `only-my-mem0ry-v2-two-ai-handoff-edit.mp4` (45.00초), SHA-256 `82ccec3da756f420e848fdd3e7ab133446d3ba048ba466a44514c96d6a795c9c`
- 원본 클라이언트 기록에는 일회용 세션과 스레드 식별자가 들어 있을 수 있어 배포하지 않고, 배포용 자료는 식별자를 뺀 사본입니다.

## 이 실행에서 사용한 가상 결정

```text
Project Kitebird decided that the 2026-12-21 release candidate uses rollout token heron-harbor-4579 and ships the offline-first sync planner behind feature flag KITE-HERON-4579; rollback means disabling the flag, never deleting local data.
```

- 롤아웃 토큰: `heron-harbor-4579`
- 피처 플래그: `KITE-HERON-4579`
- 기록 ID: `159f926d-847e-468b-a092-e7b8dbdd4c86`

## 장면 타이밍

- `00:00:00.000–00:00:05.000` — 시작 화면과 버전 안내
- `00:00:05.000–00:00:13.000` — 빈 저장소 확인
- `00:00:13.000–00:00:23.000` — Codex가 배포 조건을 저장
- `00:00:23.000–00:00:32.000` — 새 Gemini가 결정을 찾아냄
- `00:00:32.000–00:00:40.000` — 한국어 체크리스트에 적용
- `00:00:40.000–00:00:45.000` — 근거와 편집 안내

## 실제 실행 기록 발췌

### 1. 빈 저장소 확인

클라이언트 `gemini`, 모델 `gemini-3-flash-preview`, 종료 코드 `0`, 소요 `7.515`초

#### MCP `recall_context`

입력

```json
{
  "query": "deployment decisions",
  "project": "Project Kitebird"
}
```

출력

```text
🧠 No relevant memory for 'deployment decisions' (0 checked, none cleared the relevance bar). Say it is not stored rather than guessing.
```

#### MCP `search_memories`

입력

```json
{
  "query": "deployment",
  "project": "Project Kitebird"
}
```

출력

```text
🔍 No results. [project: Project Kitebird]
```

최종 응답

```text
저장된 결정이 없습니다.
```

### 2. Codex가 배포 조건을 저장

클라이언트 `codex`, 모델 `gpt-6.3-astra`, 종료 코드 `0`, 소요 `13.663`초

#### MCP `search_memories`

입력

```json
{
  "query": "Project Kitebird KITE-HERON-4579"
}
```

출력

```text
🔍 No results.
```

#### MCP `add_memory`

입력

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

출력

```text
✅ Stored (id: 159f926d-847e-468b-a092-e7b8dbdd4c86) [decision] «explicit · live-demo» (conf: high) #project-kitebird: Project Kitebird decided that the 2026-12-21 release candidate uses rollout token heron-harbor-4579 and ships the offline-first sync planner behind feature flag KITE-HERON-4579; rollback means disabling the flag, never deleting local data.
```

최종 응답

```text
159f926d-847e-468b-a092-e7b8dbdd4c86

Stored verbatim as one memory with all requested metadata.
```

### 3. 새 Gemini 세션의 확인과 적용

클라이언트 `gemini`, 모델 `gemini-3-flash-preview`, 종료 코드 `0`, 소요 `7.844`초

#### MCP `recall_context`

입력

```json
{
  "query": "deployment decisions",
  "project": "Project Kitebird"
}
```

출력

```text
🧠 Recall 'deployment decisions' [project project kitebird] — 1 shown, ~141/1200 tokens (estimate)
1. [id: 159f926d-847e-468b-a092-e7b8dbdd4c86] [decision] (2026-12-21) Project Kitebird decided that the 2026-12-21 release candidate uses rollout token heron-harbor-4579 and ships the offline-first sync planner behind feature flag KITE-HERON-4579; rollback means disabling the flag, never deleting local data.  #project-kitebird
```

최종 응답

```text
릴리스 체크리스트: `KITE-HERON-4579` 피처 플래그를 활성화하여 offline-first sync planner를 배포하고, 배포 시 `heron-harbor-4579` 롤아웃 토큰을 사용한다. (근거 ID: 159f926d-847e-468b-a092-e7b8dbdd4c86)
```

## 원본 기록 파일 해시

- `control-gemini.jsonl` — SHA-256 `cd8bb32c5c4c71a1ba810cc0830a05f6425c07c95df85b4dc3a96c3ae1abba96`, 2232 bytes
- `prompt-control.txt` — SHA-256 `d84c03f96fbf31a1c1763b1e66aebae5ce673f70200b984080b544cb0bd10892`, 434 bytes
- `prompt-read.txt` — SHA-256 `e03f5e302a9ffddfd3a641f6adc81b0fbb105ac63a679f54a227a24fd137b850`, 494 bytes
- `prompt-write.txt` — SHA-256 `4fd20d742fa2651711999681ae0a589695b9f531944f15029d8d297de785eba4`, 624 bytes
- `read-gemini.jsonl` — SHA-256 `684aca0f49cef66757ba6307aca6774c0f3046027cc97f3ecfd41eaf029e6acc`, 2654 bytes
- `write-codex.jsonl` — SHA-256 `434f2bcfd82a2d705a9d1549900faad70afe07d6898875b6923efa9fffa4512a`, 3623 bytes

이 해시는 비공개 검토용 원본 기록을 식별합니다. 배포 파일에는 식별자를 뺀 검증 자료 사본을 사용했고, 클라이언트 세션과 스레드 식별자는 넣지 않았습니다.

생성 파일의 해시는 편집본 정보 파일과 SHA256SUMS 파일에 함께 기록했습니다.
