# Recall v2 — 한영 검색 · 토큰 예산 · 기억 계층/유효시간 · 통합 제안 · 관계 · 피드백

> 대상 브랜치: `ost527/memory-recall-v2` (기준: `main` = `b8463e2`)
> 원칙은 그대로입니다. 서버 안에 두 번째 LLM을 두지 않고, 100% 로컬·오프라인으로 동작하며,
> 유료 API를 쓰지 않습니다. 기존 MCP 호출은 그대로 동작하고 데이터는 비파괴적으로 다룹니다.

이 문서는 사용법, 설정 기본값, 측정 결과(전/후), 적용과 롤백 절차를 정리합니다.
측정은 **비식별 합성 데이터**로만 했고, 운영 기억은 실험이나 재임베딩에 쓰지 않았습니다.

---

## 1. 한눈에 보기

| 단계 | 무엇이 바뀌었나 | 쓰는 곳 |
|---|---|---|
| 1. 측정 | 재현 가능한 전/후 벤치마크를 추가했습니다(`bench/`). 같은 하니스가 `main` 코드와 이 브랜치를 같은 데이터·같은 기계에서 돌립니다. 기존 `server/eval_recall.py`는 그대로 두고 v2 행만 추가했습니다. | `bench/bench_recall.py`, `bench/bench_scale.py`, `bench/demo_recall.py` |
| 2. 검색 | 프로젝트 별칭(옛 이름·옛 태그)으로 원본 태그를 바꾸지 않고 함께 검색합니다. 한국어 조사 처리와 KO↔EN 용어집, 외래어 음역 매칭을 BM25와 dense 신호에 결합하고, 강건 z-점수로 관련성 게이트를 둡니다. 로컬 reranker(BGE-reranker-v2-m3)는 선택형입니다. | `search_memories`(기본 경로), `recall_context` |
| 3. 토큰 예산 | `recall_context(query, project, token_budget)`는 핵심 문장만 남기고 중복을 제거합니다. 출처, id, 한도, 생략 여부를 알려 주며, structuredContent와 outputSchema, 텍스트 응답을 함께 제공합니다. 원문은 `get_memories(ids)`로 받습니다. | `recall_context`, `get_memories` |
| 4. 계층·유효시간 | Core/Semantic/Episodic/Procedural/Working 계층을 둡니다. `valid_from`/`valid_to`는 저장일과 분리했고, `as_of`로 그 시점에 유효했던 사실을 조회합니다. supersede·retire와 연동됩니다. | `add_memory(layer, valid_from, valid_to)`, `set_validity`, `set_memory_layer`, `as_of=` |
| 5. 기억 통합 | 중복, 충돌, 반복 선호, 만료 작업기억, 실행 로그, 프로젝트 개명에서 **제안만** 자동 생성합니다. 적용은 명시적 승인이 있어야 하며, 중복 적용을 막고 변경 로그로 되돌릴 수 있습니다. | `propose_consolidation`, `review_consolidation` |
| 6. 관계 기억 | SQLite에 개체·관계·근거를 두고, 기억 본문의 공동 언급까지 따라 최대 2홉을 탐색해 검색에 반영합니다. 근거가 바뀌거나 삭제·대체되면 숨기고, 복원하면 다시 연결합니다. | `add_relation`, `explore_relations`, `remove_relation` |
| 7. 피드백 | useful/irrelevant/wrong/outdated/correction 피드백을 받아 순위에 ±0.4 한도로만 반영합니다. 단순 조회는 피드백이 아닙니다. 재시작 후에도 유지되고, 철회·사용자·프로젝트 격리를 지원합니다. | `memory_feedback` |

---

## 2. 바로 써 보기

### 2.1 프로젝트 별칭 한 번 등록 (원본 태그는 그대로)

```text
project_aliases(project="only-my-mem0ry", aliases="mem0-mcp, local-mem0-mcp")
```

`~/.only-my-mem0ry/projects.json`이 생깁니다(원자적 쓰기). 이후
`recall_context(project="only-my-mem0ry")`와 `search_memories(tags="only-my-mem0ry")`는 옛 태그
`mem0-mcp`, `local-mem0-mcp`가 달린 기억도 함께 찾습니다. 기억 자체를 다시 태깅하지는 않습니다.
설정 파일 형식:

```json
{
  "projects": {"only-my-mem0ry": {"aliases": ["mem0-mcp", "local-mem0-mcp"]}},
  "shared_tags": ["infra", "preferences"]
}
```

`shared_tags`는 여러 프로젝트에 걸친 도메인 태그입니다. 프로젝트 범위 회상에도 포함하되 약간
낮은 순위로 둡니다. 키가 없으면 내장 기본 목록(infra, preferences, tools 등)을 쓰고, `[]`로 두면
끕니다. 개명 문장("X를 Y로 이름을 바꿨다", "rebrand X -> Y")이 기억에 있으면
`propose_consolidation`이 별칭 추가를 **제안**하며, 승인해야 반영됩니다.

### 2.2 작업 시작 시 회상

```text
recall_context(query="only-my-mem0ry에서 임베딩 모델은 어떤 걸 비교했지?",
               project="only-my-mem0ry", token_budget=1200)
```

텍스트 응답 예(합성 데이터, `bench/results/demo.txt`에서 발췌):

```text
🧠 Recall 'nova-recall에서 임베딩 모델은 어떤 걸 비교했지?' [project nova-recall (+local-recall-mcp, recall-mcp)] — 3 shown, ~636/1200 tokens (estimate)
1. [id: 51b6…] [event·episodic] (2026-05-10) local-recall-mcp embedder benchmark, … Results: multilingual-e5-small hit@1 0.86 …  #local-recall-mcp
2. [id: 63ef…] [decision] (2026-05-11) Decision for recall-mcp: switch the default embedder to intfloat/multilingual-e5-small …  #recall-mcp
3. [id: 0b23…] [event·episodic] (2026-11-20) 2026-11-20 nova-recall recall benchmark re-run …  #nova-recall  ↳ relation
```

같은 질문을 기존 방식(`search_memories(tags="nova-recall")`)으로 하면 상위 9건에 정답이
없습니다. 정답이 옛 태그로 저장돼 있어서입니다. structuredContent에는 다음이 들어갑니다.

- `items[]`: `id`, `text`(필요하면 핵심 문장만), `truncated`, `chars`(원문 길이), `score`,
  `match`(`strong`/`weak`), `type`, `layer`, `tags`, `created`, `valid_from`/`valid_to`,
  `status`, 출처(`origin`/`source`), `pinned`
- `omitted`: `count`, `ids`(최대 10개 나열), `reasons`(예: `budget`, `max_items`)
- `budget`: `token_budget`, `used_estimate`(텍스트), `structured_estimate`(JSON),
  `estimator: "heuristic-v1"`, `applies_to`, `too_small`
- `no_answer`: 강한 근거가 하나도 없으면 `true`. 이때도 약한 후보(`match: "weak"`)를 최대 2개,
  짧게 붙일 수 있습니다.
- `next`: 잘렸거나 생략된 항목이 있을 때 `get_memories(ids=...)` 안내

### 2.3 원문 가져오기

```text
get_memories(ids="51b69280-…,63ef22c1-…")
```

요청한 사용자 자신의 기억만 반환합니다. 다른 사용자의 id나 없는 id는 `missing`으로 돌려줍니다.

### 2.4 유효시간과 과거 시점 조회

```text
add_memory("ledger-bot 1회 주문 한도를 100만원으로 올렸다", supersedes="<옛 id>",
           valid_from="2026-10-01")
recall_context("ledger-bot 1회 주문 한도는?", project="ledger-bot", as_of="2026-08-15")
# -> 그 시점에 유효했던 '50만원' 기억 (지금은 superseded)
```

### 2.5 피드백

```text
memory_feedback(memory_id="…", signal="irrelevant", query="<그때 질문>", project="…")
memory_feedback(memory_id="…", signal="wrong", note="포트가 바뀜")      # 모든 질문에서 강등
memory_feedback(memory_id="…", signal="correction", correction="올바른 사실 …")
memory_feedback(memory_id="…", signal="withdraw", feedback_id=12)       # 철회
```

`correction`은 즉시 고치지 않습니다. "정정 사실을 추가하고 옛 기억을 supersede"하는
**제안**만 만들고, `review_consolidation(proposal_id, "approve")`로 승인해야 적용됩니다.
`wrong`/`outdated`도 retire 제안을 함께 만듭니다. 기억 본문을 고치면(`update_memory`) 그 버전에
붙었던 피드백은 더 이상 반영되지 않습니다.

### 2.6 정리(통합) 제안 → 검토 → 승인/거절/되돌리기

```text
propose_consolidation()                         # 아무것도 바꾸지 않고 pending 목록만
review_consolidation("p_3db0…", "approve")      # 적용(supersede/status/layer/alias 설정)
review_consolidation("p_3db0…", "approve")      # 두 번째는 "already applied"
review_consolidation("p_3db0…", "revert")       # 변경 로그로 원상복구
review_consolidation("p_9a1c…", "reject")       # 같은 버전이면 다시 제안하지 않음
```

### 2.7 관계

```text
add_relation("only-my-mem0ry", "stores_vectors_in", "chroma", evidence_ids="<근거 id>")
explore_relations("only-my-mem0ry", depth=2)
```

`recall_context`는 질문에 나온 개체(또는 범위 프로젝트)에서 출발해 명시 관계와 공동 언급을
따라갑니다. 예를 들어 "A 벡터 저장소는 언제 백업돼?"라는 질문이면 'A가 쓰는 볼륨' 기억을 거쳐
'그 볼륨의 백업 작업' 기억까지 올라옵니다.

---

## 3. 동작 원리와 안전장치

### 3.1 검색 파이프라인 (`_rank_v2`)

1. **범위**: 사용자 → 상태/유효시간 → 필터(type, origin, confidence, 날짜, layer) → 태그
   (별칭 확장) 또는 프로젝트 범위 순으로 좁힙니다. 프로젝트 범위에는 해당 프로젝트·별칭 태그,
   무태그 기억, 공유 태그 기억이 들어가고, 다른 프로젝트 태그만 달린 기억은 뺍니다. 범위 없이
   질의에 설정된 프로젝트 이름이 나오면 그 프로젝트로 **암묵 범위**를 잡습니다
   (`MEM0_IMPLICIT_SCOPE=1`).
2. **질의 분석**(`server/mem0_text.py`): 한국어 조사·어미를 떼고 2음절 bigram을 따로 표시합니다.
   영어는 보수적으로 어간화하고, 식별자(`PROXY_ROTATE_EVERY`, `host:port`, 경로)는 통째로 다룹니다.
   KO↔EN 용어집 약 200그룹과 외래어 자음 골격 음역(지오코딩↔geocoding, 프린터↔printer)을 쓰고,
   프로젝트명은 내용어에서 제외합니다. 질문 뼈대(서술어, "번호/설정/원인" 같은 일반 명사)는
   가중치를 낮춥니다. 사용자 용어집은 `MEM0_GLOSSARY_FILE`(JSON)로 추가할 수 있습니다.
3. **신호**: dense는 원 질의와 번역 변형 질의의 코사인 최대값을 쓰고, 사용자 전체 기억 대비
   강건 z(중앙값/MAD)로 정규화합니다. lexical은 개념 단위 BM25와, 질의 개념의 idf 질량 중 몇
   %를 담았는지를 나타내는 coverage입니다. 저장소 어디에도 없는 개념은 가장 희귀한 단어 수준의
   질량을 가집니다.
4. **게이트(무관 결과 거절)**: 질의 근거만 봅니다. 사전점수(피드백, 관계, 계층)와 상대 lexical
   점수는 게이트에 쓰지 않습니다. 공통 개념이 하나도 없으면 dense가 아주 강할 때(z ≥ 3.5)만
   통과합니다. 이 규칙이 "생일?"에 답변 선호가 올라오던 문제를 막습니다. `search_memories`는
   관대한 게이트, `recall_context`는 엄격 게이트를 쓰며, 엄격 게이트를 통과한 항목이 2개 미만이면
   관대한 게이트 통과분을 `weak`로 최대 2개까지 붙입니다.
5. **사전점수**: 프로젝트 소속 +0.25, 공유 태그 −0.15, 다른 프로젝트(힌트 시) −0.5, 일회성
   기록(episodic) −0.15 또는 사건 질문이면 +0.15, 피드백 ±0.4 한도, 관계 확산 최대 +0.35입니다.
6. **선택형 reranker**: 상위 16개를 다시 점수화해 **순서만** 바꿉니다. 관련성 판정은 하지 않습니다.
   측정상 KO→EN과 긴 메모에서 절대 점수의 보정이 나빴기 때문입니다.
7. **중복 제거**: 상위 40개에서 토큰 Jaccard ≥ 0.9이거나 임베딩 코사인 ≥ 0.97이면 하나만 남기고,
   나머지는 `duplicates`에 기록합니다.

롤백 스위치 `MEM0_RECALL_PIPELINE=legacy`를 켜면 `search_memories`, 프롬프트, 리소스가
**변경 전 코드 경로(`_semantic_search`) 그대로** 돕니다.

> 측정 중 발견한 기존 동작: 기본 `rescue` 융합은 dense 후보가 항상 limit 이상이라
> BM25 결과가 상위 10개 안에 들어오는 경우가 사실상 없었습니다(eval에서 dense == hybrid였던
> 이유입니다). legacy 경로는 롤백용이라 그대로 두었고, v2는 신호를 실제로 결합합니다.

### 3.2 토큰 예산

- 토큰 수는 **추정치**입니다(`heuristic-v1`). 서버는 클라이언트 토크나이저를 알 수 없습니다.
  실측(tiktoken o200k/cl100k, XLM-R)과 비교하면 텍스트 추정/실측 중앙값은 0.97–1.07(범위
  0.71–1.44)이고 JSON은 약 1.2배 과대 추정입니다. 그래서 예산의 90%까지만 채웁니다.
- 기본적으로 예산은 **텍스트 응답**에 적용됩니다. `budget_scope="both"`로 주면 구조화 JSON에도
  같은 상한을 겁니다.
- 텍스트를 넣을 수 없을 만큼 작은 예산(대략 150 토큰 미만)이면 id만 돌려주고
  `budget.too_small=true`로 표시합니다.
- 긴 기억은 질의어가 들어간 문장을 원래 순서대로 남기고 생략 지점에 `…`을 붙입니다. 각 항목에
  `[+N chars]`와 `truncated`를 표시합니다.

### 3.3 계층과 유효시간 (`server/mem0_lifecycle.py`)

- 계층: 핀 → `core`(유일한 진입 경로), 명시 `layer`, `type`이 event면 `episodic`, instruction이면
  `procedural`, 나머지는 `semantic`입니다. `working`은 명시할 때만 쓰고
  `MEM0_WORKING_TTL_DAYS`(기본 7일) 뒤 만료됩니다.
- 유효구간은 **[valid_from, valid_to)** 입니다. 날짜만 쓰면 현지 자정을 뜻합니다.
  `valid_to=2026-10-01`이면 10월 1일에는 이미 무효입니다. `as_of`에 날짜를 주면 "그날 중 언제라도
  유효", datetime을 주면 그 순간을 뜻합니다.
- 기본값과 옛 데이터 호환: `valid_from`이 없으면 `created_at`입니다. `valid_to`는 명시값 →
  (superseded면) 대체한 기억의 시작 → (retired면) 상태 변경 시각, 그 기록이 없는 옛 데이터는
  "오늘 0시" → (working이면) TTL → 열림 순으로 정합니다. **마이그레이션은 필요 없습니다.**
- 현재 조회(기본)는 active 이면서 지금 유효한 기억만 봅니다. `as_of`는 상태 대신 유효구간으로
  판단하고, `include_superseded=True`는 전부 보여 줍니다.

### 3.4 저장 구조와 호환성

| 파일 | 내용 | 비고 |
|---|---|---|
| `memory_meta.json`(기존) | `layers`, `validity`, `status_ts` 키 추가, supersede 항목에 `ts` 추가 | `setdefault`만 하므로 옛 파일 그대로 읽음. 옛 코드도 새 키를 무시 |
| `memory_aux.sqlite3`(신규) | feedback, proposals, oplog(변경 전후 스냅샷), entities/relations/evidence, id_remap | WAL + `synchronous=FULL`, 열 때 `quick_check`. 손상 시 **파일을 건드리지 않고** 해당 기능만 꺼짐(검색은 계속 동작). 스키마 변경 전 `.bak.<ts>` 복사 |
| `projects.json`(신규, 선택) | 별칭과 공유 태그 | 없거나 깨져도 "별칭 없음"으로 동작 |
| `mem0_history.db`(신규 위치) | mem0 자체 히스토리 DB | 전에는 모든 프로세스가 `~/.mem0/history.db`를 공유했음. 이제 저장소별로 분리(테스트나 다른 저장소가 운영 파일에 쓰지 않음) |

- 단일 writer: 모든 도구 본문은 `_store_lock` 안에서 돕니다. reranker 추론만 락 밖에서 복사본으로
  하고, OS 파일락 `.writer.lock`은 유지됩니다(e2e로 두 번째 백엔드의 거부를 확인했습니다).
- mem0 telemetry(PostHog)는 이제 **기본 off**입니다. `MEM0_TELEMETRY=True`로 명시해야 켜집니다.
- 기억 본문을 외부로 보내는 경로는 없습니다. reranker는 `local_files_only=True`에 고정 revision을
  쓰므로 실행 중에 내려받지 않습니다.

---

## 4. 설정 기본값

| 변수 | 기본값 | 설명 |
|---|---|---|
| `MEM0_RECALL_PIPELINE` | `v2` | `legacy`면 검색/프롬프트/리소스가 변경 전 경로 그대로 |
| `MEM0_RECALL_BUDGET` | `1200` | `recall_context` 기본 토큰 예산(추정) |
| `MEM0_RECALL_MAX_ITEMS` | `8` | 회상 최대 항목 |
| `MEM0_LOAD_CONTEXT_BUDGET` | `1500` | `load_context`/`answer` 프롬프트 예산 |
| `MEM0_PROJECTS_FILE` | `<store>/projects.json` | 별칭·공유 태그 |
| `MEM0_IMPLICIT_SCOPE` | `1` | 질의에 등록 프로젝트명이 있으면 자동 범위 |
| `MEM0_GLOSSARY_FILE` | (없음) | 사용자 용어집 `{"groups": [["용어", "term"], …]}` |
| `MEM0_AUX_DB` | `<store>/memory_aux.sqlite3` | 피드백·제안·관계 |
| `MEM0_HISTORY_DB` | `<store>/mem0_history.db` | mem0 자체 히스토리 |
| `MEM0_TELEMETRY` | `False`(강제 기본) | mem0 익명 사용 통계 |
| `MEM0_RERANKER` | (끔) | `bge-m3`이면 BAAI/bge-reranker-v2-m3 (Apache-2.0, ~2.3GB) |
| `MEM0_RERANKER_DEVICE` | `auto` | mps → cuda → cpu |
| `MEM0_RERANK_TOPN` / `MEM0_W_RERANK` / `MEM0_RERANK_TIMEOUT` | `16` / `0.3` / `8`s | 재정렬 대상, 가중, 시간 초과 시 폴백 |
| `MEM0_RERANKER_PRELOAD` | `0` | 1이면 시작 시 백그라운드 로드 |
| `MEM0_GRAPH_DEPTH` | `2` | 관계 확산 홉(최대 3) |
| `MEM0_WORKING_TTL_DAYS` | `7` | working 기억 기본 수명 |
| `MEM0_FEEDBACK_MAX_PER_MEMORY` | `20` | 기억당 활성 피드백 상한(루프 방지) |
| `MEM0_CONSOLIDATE_JACCARD` | `0.6` | 중복 병합 제안에 필요한 표현 겹침(코사인과 함께) |
| `MEM0_PREF_SIM` | `0.86` | 반복 선호 판정 코사인 |
| `MEM0_TOOLSET` | `full` | `lean`이면 관리 도구 8개를 목록에서 숨김(도구 정의 토큰 절약) |
| 랭킹 미세조정 | `MEM0_Z_GATE=3.0`, `MEM0_COV_GATE=0.55`, `MEM0_F_GATE=0.6`, `MEM0_Z_DENSE_ONLY=3.5`, `MEM0_P_*` | 바꾸기 전에 `bench/bench_recall.py`로 측정 |

reranker 모델을 한 번 내려받는 명령(온라인, 약 2.3GB, 유료 아님):

```bash
.venv/bin/python -c "from huggingface_hub import snapshot_download; snapshot_download('BAAI/bge-reranker-v2-m3', revision='953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e', allow_patterns=['*.json','model.safetensors','sentencepiece.bpe.model'])"
```

---

## 5. 측정 결과

### 5.1 방법과 환경

- 데이터: `bench/recall_dataset.py`에 라벨 기억 58개, 템플릿 필러 260개, 다른 사용자 1개를 두고
  질의 72개를 붙였습니다. 범주는 한→영, 영→한, 별칭, 유사 프로젝트, 정정, 일회성/사건, 식별자,
  다중관계, 무응답, as_of입니다. 블라인드 세트는 `recall_holdout.py`(20개 추가, 질의 28개)와
  `recall_holdout2.py`(15개 추가, 질의 23개)입니다. 모든 이름·호스트·IP는 가상입니다
  (example.test, RFC 5737/6598).
- 조건: 같은 하니스를 `git archive main`으로 꺼낸 **변경 전 코드**와 이 브랜치에 똑같이 돌렸습니다.
  임시 저장소, `HF_HUB_OFFLINE=1`, telemetry off, 같은 임베더(multilingual-e5-small, mps)입니다.
- 기계: Apple M1 Max, 64GB, macOS 27.2.1(arm64), Python 3.14.4, mem0ai 2.0.4, chromadb 1.5.9,
  sentence-transformers 5.5.1, fastmcp 3.4.2, torch 2.12.0입니다. 측정 중 운영 백엔드가 같은
  기계에서 떠 있었으므로 지연에 잡음이 있습니다.
- 지표: hit@1/3과 MRR은 답이 있는 핵심 범주에서, 무효 노출은 superseded·타 프로젝트·타 사용자
  기억이 보인 질의 비율, 무응답 거절은 항목이 없거나 `no_answer`인 비율(괄호는 평균 노출 수)입니다.
  출력량은 문자 수와 실측 토큰(o200k)으로 보고, 지연은 프로세스 내 도구 함수 기준(MCP 전송 제외)
  워밍 후 3회 반복입니다.

### 5.2 결과 (`bench/results/*.json`, 토큰 실측 `tokens-measured.json`)

**main** (72 질의, 시스템과 함께 설계해 낙관적일 수 있음)

| 실행 · 모드 | hit@1 | hit@3 | MRR | 무효 노출 | 무응답 거절 (평균 노출) | 다중관계 all@5 | as_of hit@1 | 출력 chars | 토큰 o200k |
|---|---|---|---|---|---|---|---|---|---|
| 변경 전 · search_memories | 0.429 | 0.536 | 0.505 | 0.054 | 0.00 (10.0) | 0.40 | 0.00 | 1716 | 735 |
| 변경 전 · search_memories(tags=현재 프로젝트) | 0.393 | 0.554 | 0.483 | 0.000 | 0.00 (5.9) | 0.40 | 0.00 | 1181 | 497 |
| v2 · search_memories | 0.964 | 1.000 | 0.982 | 0.054 | 0.25 (2.2) | 1.00 | — | 953 | 359 |
| v2 · search_memories(tags=…) | 0.946 | 0.982 | 0.964 | 0.000 | 0.00 (5.1) | 0.60 | 1.00 | 1345 | 519 |
| v2 · recall_context(project) | 0.946 | 1.000 | 0.973 | 0.018 | 0.67 (1.2) | 0.80 (명시 관계 시 1.00) | 1.00 | 749 | 283 |
| v2 · recall_context + reranker | 0.964 | 1.000 | 0.979 | 0.018 | 0.67 (1.2) | 0.80 | 1.00 | 750 | 283 |

범주별 hit@1(변경 전 search → v2 recall)은 한→영 0.10 → 0.90, 별칭 0.25 → 0.88, 정정 0.60 → 1.00,
일회성/사건 0.33 → 1.00, 식별자 0.67 → 1.00, 다중관계 0.20 → 1.00입니다.

**holdout1** (28 질의). 첫 실행은 블라인드였고, 그 실패를 보고 음역 매칭과 weak 단계를 추가해
아래 최종 수치는 블라인드가 아닙니다.

| 실행 · 모드 | hit@1 | hit@3 | MRR | 무효 노출 | 무응답 거절 (평균 노출) | 출력 chars | 토큰 o200k |
|---|---|---|---|---|---|---|---|
| 변경 전 · search_memories | 0.550 | 0.700 | 0.625 | 0.100 | 0.00 (10.0) | 1338 | 644 |
| 변경 전 · search_memories(tags=…) | 0.550 | 0.750 | 0.675 | 0.050 | 0.00 (5.8) | 854 | 386 |
| v2 · search_memories(tags=…) | 0.650 | 0.900 | 0.787 | 0.050 | 0.00 (4.5) | 750 | 334 |
| v2 · recall_context(project) | 0.600 | 0.700 | 0.650 | 0.050 | 0.67 (1.5) | 432 | 188 |
| (첫 블라인드 실행) v2 · recall_context, 엄격 게이트만 | 0.450 | 0.450 | 0.450 | 0.050 | 0.67 | — | — |
| (첫 블라인드 실행) v2 · search_memories(tags=…) | 0.500 | 0.800 | 0.685 | 0.050 | 0.00 | — | — |

**holdout2** (23 질의). 음역 매칭 이후·weak 단계 이전에 작성했습니다. 첫 실행 뒤 weak 단계를
추가했으므로 최종 recall 수치도 블라인드가 아닙니다.

| 실행 · 모드 | hit@1 | hit@3 | MRR | 무효 노출 | 무응답 거절 (평균 노출) | 출력 chars | 토큰 o200k |
|---|---|---|---|---|---|---|---|
| 변경 전 · search_memories | 0.438 | 0.750 | 0.573 | 0.125 | 0.00 (10.0) | 1547 | 687 |
| 변경 전 · search_memories(tags=…) | 0.375 | 0.688 | 0.536 | 0.000 | 0.00 (6.2) | 856 | 371 |
| v2 · search_memories (첫 실행과 동일) | 0.625 | 0.688 | 0.656 | 0.062 | 0.33 (1.0) | 308 | 129 |
| v2 · search_memories(tags=…) (첫 실행과 동일) | 0.625 | 0.750 | 0.707 | 0.000 | 0.00 (4.0) | 610 | 270 |
| v2 · recall_context(project) | 0.625 | 0.688 | 0.656 | 0.000 | 0.50 (1.0) | 355 | 140 |
| (첫 블라인드 실행) v2 · recall_context, 엄격 게이트만 | 0.375 | 0.438 | 0.406 | 0.000 | 0.50 | — | — |

**기존 eval 보존**(`server/eval_recall.py`, 31개/22질의, 비퇴행 확인): dense와 hybrid는 hit@1
0.864, MRR 0.917로 변경 전과 동일하고, **v2는 1.000/1.000**이며 질의별 퇴행은 0건입니다.

**지연**(main 세트, 변경 전과 v2를 번갈아 3회씩 돌린 p50의 중앙값):

| | p50 | p95 |
|---|---|---|
| 변경 전 search_memories | 31.1 ms | 37.2 ms |
| v2 search_memories | 18.5 ms | 24.9 ms |
| v2 recall_context | 17.3 ms | 22.8 ms |
| v2 recall_context + reranker(mps) | 59 ms | 135 ms |

**규모·긴 메모**(`bench/results/scale.json`, 기억 1,317개 중 1,000개가 약 1,220자):

- 출력: 변경 전 search 약 11.3k자(추정 4.7k 토큰), v2 search 8.7k자, **recall_context 1.7k자
  (추정 714 토큰)**. 관찰된 "한국어 10건 약 1.2만 자" 문제와 같은 양상입니다.
- 지연: 쓰기 직후 첫 recall p50 190 ms(최대 388, 변경분만 재색인), 워밍 recall p50 30 ms,
  재시작 후 첫 빌드 약 1.0 s(백그라운드 워밍업 스레드가 시작 시 미리 수행).
- 실사용 규모 모사(`bench/results/scale-prodlike.json`, 2,417개·평균 882자·사이드카 3.1MB,
  프로세스 내): 변경 전 경로 search p50 203 ms / p95 295 ms → v2 search 61 / 63 ms,
  recall 49 / 273 ms, 쓰기 직후 첫 recall p50 333 ms, 첫 빌드 1.6 s.
- 식별자가 많은 긴 메모에서는 관계 확산이 무제한이면 recall 한 번에 0.2–0.8 s가 들고 거의 모든
  기억에 닿았습니다. 지금은 확산 범위를 제한해 약 2–3 ms이며 벤치 결과는 같습니다(§9 참고).

### 5.3 해석과 한계 (정직하게)

- main 세트는 시스템과 함께 만들었으므로 낙관적입니다. **블라인드에 가장 가까운 수치**는 각
  holdout의 첫 실행입니다. holdout1 첫 실행에서 `recall_context` 엄격 게이트는 기준보다 나빴습니다
  (hit@1 0.45 대 0.55). 그 원인(용어집 밖 외래어, e5의 약한 교차언어 유사도)을 고친 결과가 위
  최종 수치입니다. 따라서 일반화 성능은 **main보다 holdout 쪽 숫자로 판단**하는 것이 맞습니다.
- 기본 경로인 `search_memories`는 블라인드 첫 실행에서도 기준보다 좋았습니다(holdout2 scoped
  hit@1 0.375 → 0.625, holdout1 scoped hit@3 0.75 → 0.80).
- 무응답 거절은 아직 50–67%이고, 일부 질문에는 관련은 있지만 답은 아닌 기억이 약한 후보로
  보입니다. 최종 판단은 클라이언트 LLM 몫입니다(본문에 "weak match" 표시).
- reranker는 측정상 이득이 작거나 없었습니다(main hit@1 +0.018, holdout 동일). 지연이 늘어
  (+40 ms p50, +110 ms p95) **기본은 끔**입니다.
- 샘플 수가 작고(답 있는 질의 56/20/16개) 합성 데이터라, 실제 저장소에서의 효과는 적용 후
  확인해야 합니다. 한 사례(임베딩 비교 질문)를 하드코딩하지 않았고, 이 숫자를 전체 성능으로
  일반화하지 마세요.

### 5.4 재현 명령

```bash
git archive main server | tar -x -C /tmp/omm-main        # 변경 전 코드
.venv/bin/python bench/bench_recall.py run --server-dir /tmp/omm-main/server --label baseline --out bench/results/baseline.json --measure-tokens
.venv/bin/python bench/bench_recall.py run --label v2 --out bench/results/v2.json --measure-tokens --reranker bge-m3
.venv/bin/python bench/bench_recall.py run --dataset holdout2 --label v2-holdout2 --out bench/results/v2-holdout2.json
.venv/bin/python bench/bench_recall.py compare bench/results/baseline.json bench/results/v2.json --by-cat
.venv/bin/python bench/bench_scale.py --out bench/results/scale.json
.venv/bin/python bench/demo_recall.py
EVAL_VERBOSE=1 .venv/bin/python server/eval_recall.py
```

---

## 6. 검증

```bash
.venv/bin/ruff check server tests bench     # All checks passed
.venv/bin/python -m pytest                  # 308 passed (통합·e2e 포함, 약 2분)
```

- 순수 단위 테스트: `test_text`, `test_recall_core`, `test_budget`, `test_lifecycle`,
  `test_projects_aux`, `test_graph_consolidate` (CI 의존성 없이 실행)
- 서버 통합: `test_integration.py`(기존 그대로 통과), `test_integration_v2.py`(단계 2–7 동작,
  경계값, 격리, 재시작, 복원, 저하 모드)
- **실제 MCP**: `test_mcp_e2e.py`. 임시 저장소와 빈 포트에서 HTTP 백엔드를 subprocess로 띄우고,
  실제 클라이언트와 stdio 프록시로 호출합니다. outputSchema 공개, MCP SDK의 structuredContent
  검증 통과, 기존 도구 텍스트 유지, 백엔드 재시작 후 피드백 유지, 열린 프록시 세션이 재시작을
  넘어 동작함, 같은 저장소에 두 번째 백엔드가 뜨면 거부됨을 확인합니다. launchd 라벨은 존재하지
  않는 값을 써서 운영 에이전트를 건드리지 않습니다.
- 테스트와 벤치는 `MEM0_DIR`과 `MEM0_HISTORY_DB`까지 임시 디렉터리로 돌립니다. 변경 전에는
  테스트도 운영 `~/.mem0/history.db`에 기록하던 문제를 이렇게 고쳤습니다.

---

## 7. 적용 절차 (운영)

> 실제 적용은 공유 백엔드를 잠깐 재시작해야 하므로 **승인 후** 진행합니다. 열린 클라이언트의
> 프록시는 재시작을 넘어 계속 동작합니다(e2e 확인). 재시작 중 들어온 호출은 몇 초 대기합니다.

1. **백업**: 백엔드를 멈춘 뒤, 시작하려는 백엔드가 못 뜨도록 `.writer.lock`을 쥔 채로 상태
   디렉터리를 복사합니다.
   ```bash
   launchctl kill TERM gui/$(id -u)/com.only-my-mem0ry.server
   export TS=$(date +%Y%m%d-%H%M%S)
   .venv/bin/python - <<'EOF'
   import os, shutil, time, sys
   sys.path.insert(0, "server")
   from mem0_store import acquire_single_writer_lock
   src = os.path.expanduser("~/.only-my-mem0ry")
   fh = acquire_single_writer_lock(os.path.join(src, "chroma"), retry_seconds=60)
   shutil.copytree(src, src + ".bak." + os.environ.get("TS", str(int(time.time()))), symlinks=True)
   fh.close()
   EOF
   cp -p ~/Library/LaunchAgents/com.only-my-mem0ry.server.plist ~/Library/LaunchAgents/com.only-my-mem0ry.server.plist.bak.$TS
   ```
2. **코드 전환**: 원본 체크아웃을 이 브랜치 커밋으로 옮깁니다. 같은 브랜치가 작업공간에 체크아웃돼
   있으므로 detached로 둡니다. 추적되지 않은 `assets/` 등은 그대로 남습니다.
   ```bash
   git -C ~/only-my-mem0ry checkout --detach <이 브랜치 커밋 sha>
   ```
   launchd plist는 바꿀 필요가 없습니다. 기존 NumberOfFiles 8192 설정도 유지됩니다. 앞으로
   `install.sh`를 다시 돌려도 템플릿이 8192(`MEM0_MAX_FILES`)를 넣고, 기존 plist는
   `.bak.<ts>`로 남깁니다.
3. **별칭 등록**(선택, 비파괴 새 파일):
   `project_aliases(project="only-my-mem0ry", aliases="mem0-mcp, local-mem0-mcp")`
4. **시작과 확인**: `launchctl kickstart gui/$(id -u)/com.only-my-mem0ry.server` 후 아무 클라이언트에서
   도구 목록에 `recall_context`가 있는지, `recall_context("only-my-mem0ry 임베딩 모델 비교",
   project="only-my-mem0ry")`가 응답하는지 봅니다. 로그는 `~/Library/Logs/only-my-mem0ry.log`입니다.
5. **reranker**(선택): 모델을 받은 뒤 plist에 `MEM0_RERANKER=bge-m3`를 넣고 재시작합니다(RAM
   약 2.3GB 추가).

## 8. 롤백 절차

- **즉시(코드 그대로)**: plist `EnvironmentVariables`에 `MEM0_RECALL_PIPELINE=legacy`를 넣고
  재시작하면 검색이 변경 전 경로로 돕니다. 새 도구는 계속 쓸 수 있습니다.
- **코드 되돌리기**: `launchctl kill TERM …` → `git -C ~/only-my-mem0ry checkout main` →
  `launchctl kickstart …`. 옛 코드는 사이드카의 새 키와 새 파일(`memory_aux.sqlite3`,
  `projects.json`, `mem0_history.db`)을 무시하므로 **데이터 복원은 필요 없습니다.**
- **데이터 복원**(문제가 생겼을 때만): 백엔드를 멈추고
  `~/.only-my-mem0ry.bak.<ts>`를 `~/.only-my-mem0ry`로 되돌립니다. 되돌리기 전 현재 디렉터리는
  다른 이름으로 옮겨 두세요.
- 승인으로 적용한 개별 정리 제안은 `review_consolidation(id, "revert")`로 되돌립니다.

## 9. 운영 적용 뒤 실제 규모에서 확인하고 고친 것

- 관계 확산 비용: 실제 메모에는 식별자(경로, 호스트, 환경변수, 고유명사)가 많아 무제한 2홉
  확산이 거의 모든 기억에 닿고, 호출당 수백 ms가 들었습니다. 이제 엔티티당 다리 10개, 다리당
  드문 엔티티 12개, 홉당 프런티어 24개, 문서 30개 이하에 나오는 구체 엔티티만 근거를 가리키도록
  제한합니다(`server/mem0_graph.py`).
- 예산 초과: 생략된 항목이 많으면 텍스트에 나열한 생략 id 때문에 예산을 3–10% 넘었습니다.
  이제 렌더링한 텍스트가 예산 안에 들 때까지 나열 id 수를 줄이고, 그래도 넘으면 마지막 항목을
  생략으로 돌립니다.
- 별칭 변경 시 전체 재토큰화: 이제 엔티티 언급만 다시 계산합니다. 시작 워밍업은 질의 임베딩도
  한 번 미리 수행합니다.
- 기존부터 있던 것: 백엔드가 시작할 때 Hugging Face Hub 메타데이터 조회와 FastMCP 업데이트
  확인으로 네트워크에 접속합니다(기억 내용은 전송하지 않음). 완전 오프라인 시작을 원하면 plist에
  `HF_HUB_OFFLINE=1`을 넣으면 됩니다. 이 브랜치는 plist를 바꾸지 않았습니다.

## 10. 남은 제약

- 재시작 직후 첫 회상: 기억 약 2천 개 규모에서 백그라운드 워밍업(색인 구축과 첫 임베딩)이 끝날
  때까지 첫 호출이 수 초(실측 약 9초) 기다릴 수 있습니다. 백엔드 자체 기동도 수십 초가
  걸리는데, 시작 시 네트워크 조회가 한 원인입니다(§9). 파생 색인을 디스크에 보관해 다시 쓰는
  방식은 아직 구현하지 않았습니다.
- 프록시를 거친 도구 호출에는 호출마다 세션을 새로 열고 수 MB 사이드카를 읽는 고정 비용이
  있습니다. 이 비용은 변경 전 코드에도 같이 있고, 실사용 저장소에서는 순위 계산보다 이 부분이
  지연의 큰 몫을 차지했습니다.

- 무응답 판정은 휴리스틱입니다. 답이 없는 질문의 절반 안팎에서 관련 있는 약한 후보가 보입니다.
- 외래어 음역은 자음 골격 규칙이라 예외가 있습니다(펌웨어↔firmware, 마이그레이션↔migration은
  불일치). 용어집은 개발 어휘 위주입니다.
- 관계 확산의 자동 개체 추출은 식별자, 프로젝트명, 고유명사 위주입니다. 한국어 일반명사 개체는
  `add_relation`으로 직접 기록해야 합니다.
- 새 도구 11개가 모델에 보이는 도구 정의를 약 3.3k 토큰 늘립니다(전체 약 8.9k).
  `MEM0_TOOLSET=lean`으로 줄일 수 있습니다.
- 뷰어/내보내기(`build_memory_viewer.py`, `export_memory.py`)는 새 메타(계층·유효시간)를 아직
  표시하지 않습니다.
- reranker 이득은 이 데이터에서 미미했습니다. 다른 다국어 reranker는 비교하지 않았습니다.
