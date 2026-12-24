# Recall v2 — 한영 검색 · 토큰 예산 · 기억 계층/유효시간 · 통합 제안 · 관계 · 피드백

> 대상: v0.10.0(Recall v2). 성능 비교의 기준 커밋은 공개 스냅샷 `a057eab`와 공개 main `b8463e2`입니다.
> 원칙은 그대로입니다. 서버 안에 두 번째 LLM을 두지 않고, 100% 로컬·오프라인으로 동작하며,
> 유료 API를 쓰지 않습니다. 기존 MCP 호출은 그대로 동작하고 데이터는 비파괴적으로 다룹니다.

이 문서는 사용법, 설정 기본값, 측정 결과(전/후), 적용과 롤백 절차를 정리합니다.
측정은 **비식별 합성 데이터**로만 했고, 운영 기억은 실험이나 재임베딩에 쓰지 않았습니다.

---

## 1. 한눈에 보기

| 단계 | 무엇이 바뀌었나 | 쓰는 곳 |
|---|---|---|
| 1. 측정 | 재현 가능한 전/후 벤치마크를 추가했습니다(`bench/`). 같은 하니스가 `main` 코드와 이 브랜치를 같은 데이터·같은 기계에서 돌립니다. 기존 `server/eval_recall.py`는 그대로 두고 v2 행만 추가했습니다. | `bench/bench_recall.py`, `bench/bench_scale.py`, `bench/demo_recall.py` |
| 2. 검색 | 프로젝트 별칭(옛 이름·옛 태그)으로 원본 태그를 바꾸지 않고 함께 검색합니다. 한국어 조사 처리와 KO↔EN 용어집, 외래어 음역 매칭을 BM25와 dense 신호에 결합하고, 강건 z-점수로 관련성 게이트를 둡니다. 통과한 것이 없으면 가장 가까운 기억을 약한 일치로 보입니다. 로컬 reranker(BGE-reranker-v2-m3)는 선택형입니다. | `search_memories`(기본 경로), `recall_context` |
| 3. 토큰 예산 | `recall_context(query, project, token_budget)`는 핵심 문장만 남기고 똑같은 기억은 하나로 접습니다. 출처, id, 한도, 생략 여부를 알려 주며, structuredContent와 outputSchema, 텍스트 응답을 함께 제공합니다. 원문은 `get_memories(ids)`로 받습니다. | `recall_context`, `get_memories` |
| 4. 계층·유효시간 | Core/Semantic/Episodic/Procedural/Working 계층을 둡니다. `valid_from`/`valid_to`는 저장일과 분리했고, `as_of`로 그 시점에 유효했던 사실을 조회합니다. supersede·retire와 연동되고, 바꾼 결정을 되돌릴 수도 있습니다. | `add_memory(layer, valid_from, valid_to)`, `set_validity`, `set_memory_layer`, `as_of=` |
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
낮은 순위로 둡니다. 여기에 없는 태그(`auth`, `database` 등)는 프로젝트일 수도 영역일 수도 있어서,
범위 안에 강한 일치가 없을 때만 표시와 함께 보입니다(§3.1). 키가 없으면 내장 기본 목록(infra, preferences, tools 등)을 쓰고, `[]`로 두면
끕니다. 개명 문장("X를 Y로 이름을 바꿨다", "rebrand X -> Y")이 기억에 있으면
`propose_consolidation`이 별칭 추가를 **제안**하며, 승인해야 반영됩니다.

### 2.2 작업 시작 시 회상

```text
recall_context(query="only-my-mem0ry에서 임베딩 모델은 어떤 걸 비교했지?",
               project="only-my-mem0ry", token_budget=1200)
```

텍스트 응답 예(합성 데이터, `bench/results/demo.txt`에서 발췌):

```text
🧠 Recall 'nova-recall에서 임베딩 모델은 어떤 걸 비교했지?' [project nova-recall (+local-recall-mcp, recall-mcp)] — 3 shown, ~637/1200 tokens (estimate)
1. [id: 675f…] [event·episodic] (2026-05-10) local-recall-mcp embedder benchmark, … Results: multilingual-e5-small hit@1 0.86 …  #local-recall-mcp  ↳ relation
2. [id: dd44…] [decision] (2026-05-11) Decision for recall-mcp: switch the default embedder to intfloat/multilingual-e5-small …  #recall-mcp
3. [id: 5b70…] [event·episodic] (2026-11-20) 2026-11-20 nova-recall recall benchmark re-run …  #nova-recall  ↳ relation
```

같은 질문을 기존 방식(`search_memories(tags="nova-recall")`)으로 하면 상위 9건에 정답이
없습니다. 정답이 옛 태그로 저장돼 있어서입니다. structuredContent에는 다음이 들어갑니다.

- `items[]`: `id`, `text`(필요하면 핵심 문장만), `truncated`, `chars`(원문 길이), `score`,
  `match`(`strong`/`weak`), `outside_scope`(범위 밖에서 온 약한 일치), `type`, `layer`, `tags`,
  `created`, `valid_from`/`valid_to`, `status`, `validity`(`expired`/`not_started`, 지금 맞지 않을
  때만), 출처(`origin`/`source`), `pinned`
- `omitted`: `count`, `ids`(최대 10개 나열), `reasons`(예: `budget`, `max_items`)
- `budget`: `token_budget`, `used_estimate`(텍스트), `structured_estimate`(JSON),
  `estimator: "heuristic-v1"`, `applies_to`, `too_small`
- `no_answer`: 강한 근거가 하나도 없으면 `true`. 이때는 가장 가까운 기억을 최대 3개까지 약한
  일치(`match: "weak"`)로 짧게 보입니다. 거기에 답이 적혀 있으면 쓰고, 아니면 저장돼 있지 않다고
  답하면 됩니다. 보일 기억이 하나도 없을 때(빈 저장소 등)만 항목 없이 끝납니다.
- `left_out`: 질문과 맞지만 이 호출의 조건 때문에 빠진 기억이 있을 때만 들어갑니다. 개수(`count`),
  이유별 개수(`reasons`: `scope`, `superseded`, `retired`, `expired`, `not_started`, `mem_type` 등),
  프로젝트 범위 밖의 태그(`tags`)입니다. 강한 일치가 없으면 텍스트에도 "Matching but left out: …"
  한 줄로 적습니다. 조건 때문에 빠진 것을 "저장돼 있지 않다"고 답하지 않게 하기 위해서입니다.
- `next`: 잘렸거나 생략된 항목이 있을 때 `get_memories(ids=...)` 안내

### 2.3 원문 가져오기

```text
get_memories(ids="675fdd7b-…,dd4413ab-…")
```

요청한 사용자 자신의 기억만 반환합니다. 다른 사용자의 id나 없는 id는 `missing`으로 돌려줍니다.

### 2.4 유효시간과 과거 시점 조회

```text
add_memory("ledger-bot 1회 주문 한도를 100만원으로 올렸다", supersedes="<옛 id>",
           valid_from="2026-10-01")
recall_context("ledger-bot 1회 주문 한도는?", project="ledger-bot", as_of="2026-08-15")
# -> 그 시점에 유효했던 '50만원' 기억 (지금은 superseded)

set_validity("<id>", valid_to="2026-12-31")     # 준 쪽만 바꾸고 valid_from은 그대로
set_validity("<id>", valid_to="none")           # 그쪽만 지움. 둘 다 비우면 모두 지움
supersede_memory("<A>", "<B>")                  # B가 A를 대체했다가 되돌린 경우: A가 다시 현재
```

대체하는 쪽이 은퇴했거나, 만료됐거나, 아직 시작되지 않았거나, 다른 현재 기억에 대체돼 있으면
`supersede_memory`와 `add_memory(supersedes=…)`는 이유를 말하고 아무것도 바꾸지 않습니다. 그대로
두면 옛 사실만 사라지고 대신할 것이 없기 때문입니다.

### 2.5 피드백

```text
memory_feedback(memory_id="…", signal="irrelevant", query="<그때 질문>", project="…")
memory_feedback(memory_id="…", signal="wrong", note="포트가 바뀜")      # 모든 질문에서 강등
memory_feedback(memory_id="…", signal="correction", correction="올바른 사실 …")
memory_feedback(memory_id="…", signal="withdraw", feedback_id=12)       # 철회
```

`correction`은 즉시 고치지 않습니다. "정정 사실을 추가하고 옛 기억을 supersede"하는
**제안**만 만들고, `review_consolidation(proposal_id, "approve")`로 승인해야 적용됩니다.
정정한 기억은 승인 시점의 명시적 계층과 유효기간을 이어받습니다.
기간을 지정하지 않은 `working` 기억의 수명도 원래 저장 시점부터 계산합니다.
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

중복(`merge_duplicates`)과 반복 선호(`merge_preferences`) 제안은 하나만 남기고 나머지를 대체합니다.
남길 기억이 나머지의 내용을 모두 담고 있을 때만 이렇게 부릅니다.

- 값이 서로 다르면 어느 쪽이 맞는지 상충으로 묻습니다. 숫자, 단위(`30m`, `5GB`), 부호, 요일,
  켜짐/꺼짐 같은 반대말, 부정 표현을 한국어와 영어에서 똑같이 봅니다.
- 낱말이 빠지거나 바뀌었어도(지역, 담당자 이름 등) 바뀐 사실일 수 있으므로 상충으로 묻고, 제안에
  다른 낱말을 `서울 → 도쿄`처럼 보여 줍니다. 시제, 대명사, 전치사처럼 가벼운 말도 그 자리에 뜻이 다른
  말이 들어오면(`is → was`, `us → them`, `한 달에 한 번 → 두 번`, `원한다 → 거부한다`) 똑같이 묻습니다.
- 낱말은 그대로인데 자리나 조사가 바뀌어 뜻이 달라져도(`A에서 B로` ↔ `B에서 A로`, `3명, 5명` ↔ `5명, 3명`)
  상충으로 묻습니다.
- 코드처럼 생긴 토막은 글자 그대로 비교합니다. `API_KEY`와 `API_KEYS`, `~/.config`와 `/.config`,
  `==`와 `!=`, `10%`와 `$10`, `app:`과 `app/`은 다릅니다. `US`처럼 뜻 없는 말(us)과 글자가 같은 약어와
  한정하는 `만`/`only`도 뜻이 있는 말로 봅니다(`관리자만` ↔ `관리자도`).
- 숫자나 요일 바로 뒤에 붙은 말도 비교합니다. `금요일까지`와 `금요일부터`, `5분전`과 `5분후`, `3명이상`과
  `3명이하`, `30분마다`와 `30분간`은 다릅니다. `5분전`과 `5분 전`, `30분이다`와 `30분입니다`는 같습니다.
- 관사, 뜻이 같은 조사와 어미(`한다`/`합니다`), 띄어쓰기, 같은 쪽 선호 표현(`좋아한다`/`선호한다`)만
  다르거나 새 기억에 말이 덧붙기만 했으면 중복입니다. 덧붙은 말은 제안에 보여 줍니다.
- 한쪽에만 숫자나 요일이 있으면 둘 다 둡니다. 낱말 하나만 다른 문장이 셋 이상 나란히 있으면(서버별
  포트 등) 서로 다른 사실로 보고 묻지 않습니다.
- 핀이 걸린 옛 기억을 새 기억 대신 남기는 것은 띄어쓰기, 부호, 대소문자만 다를 때뿐입니다.
- 전에 만들어 둔 제안도 승인할 때 같은 기준으로 다시 봅니다. 맞지 않으면 아무것도 바꾸지 않고
  `stale`로 거절합니다.

기억이 `MEM0_DUP_MAX_DOCS`(2,000)개를 넘으면 중복, 상충, 반복 선호는 분석하지 않고, 답에 그렇다고
적습니다.

상충(`resolve_conflict`)과 반복 선호(`merge_preferences`) 제안은 남을 기억이 대체될 기억의 자리를
지금도 나중에도 채울 수 있을 때만 만듭니다. 6월까지 30분, 7월부터 60분처럼 기간이 이어지는 값은
시간에 따른 변경이므로 묻지 않습니다. 남을 기억이 먼저 끝나도(`working` 수명 포함) 묻지 않고, 그때까지
둘 다 유효한 기억으로 둡니다. 선호가 여럿이면 먼저 끝나는 것만 빼고 나머지로 제안합니다. 제안한 뒤에
남을 기억이 먼저 끝나게 바뀌거나, 시작일이 미래로 바뀌거나, 만료·비활성이 되면 승인해도 아무것도
바꾸지 않고 `stale`로 거절합니다. 문제가 풀리면 다음 분석에서 같은 제안을 다시 합니다. 승인한 뒤에
남은 기억의 종료일을 당기면, 대체된 기억은 저절로 돌아오지 않습니다.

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
   (별칭 확장) 또는 프로젝트 범위 순으로 좁힙니다. 프로젝트 범위에는 해당 프로젝트·별칭 태그가
   붙은 기억, 본문이 그 프로젝트의 이름이나 별칭을 말하는 기억(단어 단위로 맞춤), 무태그 기억,
   공유 태그 기억이 들어갑니다. 범위 없이 질의에 설정된 프로젝트 이름이 나오면 그 프로젝트로
   **암묵 범위**를 잡습니다(`MEM0_IMPLICIT_SCOPE=1`).
   그 밖의 태그는 영역(`auth`)일 수도 다른 프로젝트일 수도 있습니다. 범위 안에 강한 일치가 없으면
   기준을 넘은 것을 `(weak match, outside the scope)`로 최대 3개 보입니다. `projects.json`에 등록된
   다른 프로젝트의 태그가 붙은 기억은 본문을 보이지 않고 개수와 태그만 `left_out`에 적습니다.
2. **질의 분석**(`server/mem0_text.py`): 한국어 조사·어미를 떼고 2음절 bigram을 따로 표시합니다.
   영어는 보수적으로 어간화하고, 식별자(`PROXY_ROTATE_EVERY`, `host:port`, 경로)는 통째로 다룹니다.
   KO↔EN 용어집 약 200그룹과 외래어 자음 골격 음역(지오코딩↔geocoding, 프린터↔printer)을 쓰고,
   프로젝트명은 내용어에서 제외합니다. 질문 뼈대(서술어, "번호/설정/원인" 같은 일반 명사)는
   가중치를 낮춥니다. "사용자/유저/user"는 거의 모든 기억의 주어라서, 다른 내용어와 함께 맞았을 때만
   근거로 셉니다. 사용자 용어집은 `MEM0_GLOSSARY_FILE`(JSON)로 추가할 수 있습니다.
3. **신호**: dense는 원 질의와 번역 변형 질의의 코사인 최대값을 쓰고, 사용자 전체 기억 대비
   강건 z(중앙값/MAD)로 정규화합니다. lexical은 개념 단위 BM25와, 질의 개념의 idf 질량 중 몇
   %를 담았는지를 나타내는 coverage입니다. 저장소 어디에도 없는 개념은 가장 희귀한 단어 수준의
   질량을 가집니다.
4. **게이트(무관 결과 거절)**: 질의 근거만 봅니다. 사전점수(피드백, 관계, 계층)와 상대 lexical
   점수는 게이트에 쓰지 않습니다. 공통 개념이 하나도 없으면 dense가 아주 강할 때(z ≥ 3.5)만
   통과합니다. 이 규칙이 "생일?"에 답변 선호가 강한 일치로 올라오던 문제를 막습니다.
   `search_memories`는 관대한 게이트, `recall_context`는 엄격 게이트를 쓰며, 엄격 게이트를 통과한
   항목이 2개 미만이면 관대한 게이트 통과분을 `weak`로 최대 2개까지 붙입니다.
   **아무것도 통과하지 못하면** 저장된 사실을 "없다"고 답하지 않도록 가장 가까운 기억 3개를 약한
   일치로 보입니다(`MEM0_WEAK_FILL`). 말이 다른 기억은 점수가 낮게 나오므로 한국어 기억과 그 밖의
   기억에서 번갈아 고릅니다. 통과한 것이 하나뿐일 때도 눈에 띄게 가까운 것(z ≥ 2.0, `MEM0_Z_FILL`)이
   있으면 모두 3개까지 채웁니다. 보이는 기억이 모두 한 언어로 적혀 있고 어느 것도 질문의 절반을 담지
   못하면(coverage 0.5 미만) 다른 언어에서 가장 가까운 기억 하나를 약한 일치로 더합니다. 이름만 맞은
   기억이 여럿 통과하고 정답은 다른 언어로 적힌 경우입니다. 그 밖에는 아무것도 덧붙이지 않습니다.
5. **사전점수**: 프로젝트 소속 +0.25, 공유 태그 −0.15, 다른 프로젝트(힌트 시) −0.5, 일회성
   기록(episodic) −0.15 또는 사건 질문이면 +0.15, 피드백 ±0.4 한도, 관계 확산 최대 +0.35입니다.
6. **선택형 reranker**: 상위 16개를 다시 점수화해 **순서만** 바꿉니다. 관련성 판정은 하지 않습니다.
   측정상 KO→EN과 긴 메모에서 절대 점수의 보정이 나빴기 때문입니다.
7. **사본 접기**: 상위 40개에서 **글자까지 같은 기억만** 하나로 접습니다. 맨 끝의 마침표는 있어도
   없어도 같다고 봅니다. 태그(프로젝트와 그 별칭은 하나로 봄), 상태, 유효 기간도 같아야 하고, 사건
   기록이면 날짜도 같아야 합니다. 가장 최근 사본을 보여 주고 나머지 id는 `duplicates`에 적습니다.
   비슷하기만 해도 접으면 "월요일"이 "화요일"로, `/srv/App`이 `/srv/app`으로 바뀐 새 기억이 옛 기억에
   가려질 수 있습니다. 표기만 다른 사본은 둘 다 나오며, `propose_consolidation`으로 합칠 수 있습니다.
   약한 일치에도 같은 규칙을 써서, 같은 문장의 사본이 자리를 다 차지하지 않습니다.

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
- 기본값과 옛 데이터 호환: `valid_from`이 없으면 `created_at`입니다. 다만 저장할 때 이미 끝난
  사실이면 언제 시작했는지 모르는 것으로 보고 시작을 열어 둡니다. 끝은 있는 것 가운데 **가장 이른
  것**입니다: 명시한 `valid_to`(working인데 없으면 TTL), superseded면 대체한 기억의 시작, retired면
  상태 변경 시각(그 기록이 없는 옛 데이터는 "오늘 0시"). 하나도 없으면 열려 있습니다.
  **마이그레이션은 필요 없습니다.**
- 되돌린 결정: A를 B로 바꿨다가 A로 되돌리면 A가 현재가 되고 B가 대체됩니다. 그 사이 A가 맞지
  않았던 기간은 관계 기록(`supersedes[…].undone`)에 남아, `as_of`가 그때의 B를 찾습니다.
- 현재 조회(기본)는 active 이면서 지금 유효한 기억만 봅니다. `as_of`는 상태 대신 유효구간으로
  판단하고, `include_superseded=True`는 전부 보여 줍니다. 목록, 원문 조회, 관계, 프롬프트,
  리소스, 뷰어, 내보내기처럼 지금 맞지 않는 기억도 나올 수 있는 곳에서는 대체됨, 은퇴, 만료, 시작
  전 표시를 붙입니다.
- 핵심 기억(`CORE_MEMORY.md`, `load_context`, `memory://core`)에는 지금 맞는 것만 넣습니다. 핀이
  걸린 기억이 대체되거나 은퇴하면 그렇게 바꾼 도구가 대신 고정할 id를 알려 줍니다. 끝나는 날이
  있는 항목에는 날짜를 함께 적습니다. 파일은 시간이 지났다고 스스로 바뀌지 않기 때문입니다.
- 화면에 보이는 날짜는 모두 현지 날짜입니다.

### 3.4 저장 구조와 호환성

| 파일 | 내용 | 비고 |
|---|---|---|
| `memory_meta.json`(기존) | `layers`, `validity`, `status_ts` 키 추가, supersede 항목에 `ts`와 되돌린 기간 `undone` 추가 | `setdefault`만 하므로 옛 파일 그대로 읽음. 옛 코드도 새 키를 무시. 있는데 읽지 못하면 빈 값으로 보지 않고 변경을 거부함 |
| `memory_meta.json.journal`(신규, 잠깐) | 본문을 바꾸기 직전에 쓰는 기록(이전 본문, 새 기억의 태그·유형) | 순서는 저널 → 벡터 저장소 → 사이드카 → 저널 삭제. 중간에 죽으면 다음 시작이나 다음 변경 때 실제 본문을 보고 마무리하거나 버림. 저널의 변경이 담긴 사이드카를 저장했을 때만 지움 |
| `memory_aux.sqlite3`(신규) | feedback, proposals, oplog(변경 전후 스냅샷), entities/relations/evidence, id_remap | WAL + `synchronous=FULL`, 열 때 `quick_check`. 손상 시 **파일을 건드리지 않고** 해당 기능만 꺼짐(검색은 계속 동작). 스키마 변경 전 `.bak.<ts>` 복사 |
| `projects.json`(신규, 선택) | 별칭과 공유 태그 | 없으면 "별칭 없음". 깨졌으면 마지막 정상본(없으면 별칭 없이)으로 동작하고 이유를 답에 보이며, 다시 읽힐 때까지 **쓰지 않음** |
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
| `MEM0_WEAK_FILL` / `MEM0_Z_FILL` | `3` / `2.0` | 강한 일치가 없거나 하나뿐일 때 가장 가까운 기억을 약한 일치로 더해 채우는 개수(`0`이면 끔) / 하나뿐일 때 더할 기억의 최소 z |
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
- 기계: Apple M1 Max, 64GB, macOS 27.2.1(arm64)입니다. 답과 토큰(§5.2의 세 표)은 배포 코드와 변경 전
  코드를 2026-12-24에 같은 환경(Python 3.13.3, fastmcp 3.4.16, sentence-transformers 5.7.0,
  torch 2.16.0)에서 쟀습니다. 지연과 규모 수치는 개발 중에 Python 3.14.4, fastmcp 3.4.2,
  sentence-transformers 5.5.1, torch 2.12.0에서 잰 값입니다. 두 때 모두 mem0ai 2.0.4와 chromadb
  1.5.9를 썼고, 운영 백엔드가 같은 기계에서 떠 있었으므로 지연에 잡음이 있습니다.
- 지표: hit@1/3과 MRR은 답이 있는 핵심 범주에서, 무효 노출은 superseded·타 프로젝트·타 사용자
  기억이 보인 질의 비율, 무응답 거절은 항목이 없거나 약한 일치뿐인(`no_answer`) 비율(괄호는 평균
  노출 수)입니다. `search_memories`는 전에는 항목이 없을 때만 거절로 셌습니다.
  출력량은 문자 수와 실측 토큰(o200k)으로 보고, 지연은 프로세스 내 도구 함수 기준(MCP 전송 제외)
  워밍 후 3회 반복입니다.

### 5.2 결과 (`bench/results/public/q-*.json`)

v2 행은 배포 코드, 변경 전 행은 `main`(`b8463e2`)입니다. 무응답 거절의 괄호는 답이 없는 질문에 보인
기억의 평균 수이며, v2에서는 약한 일치로 표시한 것을 포함합니다.

**main** (72 질의, 시스템과 함께 설계해 낙관적일 수 있음)

| 모드 | hit@1 | hit@3 | MRR | 무효 노출 | 무응답 거절 (평균 노출) | 다중관계 all@5 | as_of hit@1 | 출력 chars | 토큰 o200k |
|---|---|---|---|---|---|---|---|---|---|
| 변경 전 · search_memories | 0.429 | 0.536 | 0.505 | 0.054 | 0.00 (10.0) | 0.40 | 0.00 | 1716 | 734 |
| 변경 전 · search_memories(tags=현재 프로젝트) | 0.393 | 0.554 | 0.483 | 0.000 | 0.00 (5.9) | 0.40 | 0.00 | 1181 | 494 |
| v2 · search_memories | 0.964 | 1.000 | 0.982 | 0.054 | 0.33 (3.8) | 1.00 | — | 1038 | 403 |
| v2 · search_memories(tags=…) | 0.946 | 0.982 | 0.964 | 0.000 | 0.08 (5.3) | 0.60 | 1.00 | 1374 | 531 |
| v2 · recall_context(project) | 0.946 | 1.000 | 0.973 | 0.018 | 0.75 (3.4) | 0.80 (명시 관계 시 1.00) | 1.00 | 852 | 335 |

범주별 hit@1(변경 전 search → v2 recall)은 한→영 0.10 → 0.90, 별칭 0.25 → 0.88, 정정 0.60 → 1.00,
일회성/사건 0.33 → 1.00, 식별자 0.67 → 1.00, 다중관계 0.20 → 1.00입니다.

**holdout1** (28 질의). 첫 실행은 블라인드였고, 그 실패를 보고 음역 매칭과 weak 단계를 추가해
아래 수치는 블라인드가 아닙니다.

| 모드 | hit@1 | hit@3 | MRR | 무효 노출 | 무응답 거절 (평균 노출) | 출력 chars | 토큰 o200k |
|---|---|---|---|---|---|---|---|
| 변경 전 · search_memories | 0.550 | 0.700 | 0.625 | 0.100 | 0.00 (10.0) | 1338 | 646 |
| 변경 전 · search_memories(tags=…) | 0.550 | 0.750 | 0.675 | 0.050 | 0.00 (5.8) | 854 | 386 |
| v2 · search_memories | 0.550 | 0.750 | 0.642 | 0.050 | 0.67 (4.2) | 590 | 264 |
| v2 · search_memories(tags=…) | 0.650 | 0.900 | 0.787 | 0.050 | 0.17 (4.5) | 782 | 349 |
| v2 · recall_context(project) | 0.600 | 0.700 | 0.650 | 0.050 | 0.83 (3.3) | 609 | 264 |

**holdout2** (23 질의). 음역 매칭 이후·weak 단계 이전에 작성했습니다. 첫 실행 뒤 weak 단계를
추가했으므로 아래 수치도 블라인드가 아닙니다.

| 모드 | hit@1 | hit@3 | MRR | 무효 노출 | 무응답 거절 (평균 노출) | 출력 chars | 토큰 o200k |
|---|---|---|---|---|---|---|---|
| 변경 전 · search_memories | 0.438 | 0.750 | 0.573 | 0.125 | 0.00 (10.0) | 1547 | 691 |
| 변경 전 · search_memories(tags=…) | 0.375 | 0.688 | 0.536 | 0.000 | 0.00 (6.2) | 856 | 375 |
| v2 · search_memories | 0.625 | 0.812 | 0.719 | 0.062 | 0.50 (3.2) | 572 | 240 |
| v2 · search_memories(tags=…) | 0.625 | 0.750 | 0.707 | 0.000 | 0.17 (4.3) | 670 | 299 |
| v2 · recall_context(project) | 0.625 | 0.812 | 0.719 | 0.000 | 0.67 (3.3) | 643 | 265 |

**첫 블라인드 실행**(개발 중 코드). 두 holdout의 답을 보기 전에 잰 유일한 값입니다.

| 세트 · 모드 | hit@1 | hit@3 | MRR | 무효 노출 | 무응답 거절 |
|---|---|---|---|---|---|
| holdout1 · recall_context, 엄격 게이트만 | 0.450 | 0.450 | 0.450 | 0.050 | 0.67 |
| holdout1 · search_memories(tags=…) | 0.500 | 0.800 | 0.685 | 0.050 | 0.00 |
| holdout2 · recall_context, 엄격 게이트만 | 0.375 | 0.438 | 0.406 | 0.000 | 0.50 |
| holdout2 · search_memories | 0.625 | 0.688 | 0.656 | 0.062 | 0.33 |
| holdout2 · search_memories(tags=…) | 0.625 | 0.750 | 0.707 | 0.000 | 0.00 |

**reranker**(개발 중 코드, main 세트, `bench/results/v2.json`): recall_context의 hit@1은 0.946에서
0.964로, MRR은 0.973에서 0.979로 바뀌었고 나머지는 같았습니다.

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
- `recall_context`의 무응답 거절은 아직 67–83%입니다. 답이 없는 질문에도 가까운 기억이 약한 일치로
  평균 3개쯤 보입니다(전에는 1개쯤). 저장된 사실을 "없다"고 답하는 일을 줄이려고 고른 방식이며, 최종
  판단은 클라이언트 LLM 몫입니다(본문에 "weak match" 표시).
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
.venv/bin/ruff check server tests bench launchd   # All checks passed
.venv/bin/python -m pytest                        # 715 passed (통합·e2e 포함, 약 5분)
```

- 순수 단위 테스트: `test_text`, `test_recall_core`, `test_budget`, `test_lifecycle`,
  `test_projects_aux`, `test_graph_consolidate` (CI 의존성 없이 실행)
- 서버 통합: `test_integration.py`(기존 그대로 통과), `test_integration_v2.py`(단계 2–7 동작,
  경계값, 격리, 재시작, 복원, 저하 모드), `test_integration_answers.py`(약한 일치, 빠진 기억 알림,
  지금 맞는 사실과 끝난 사실, 정리 제안의 이름), `test_state_safety.py`(읽지 못하는 파일, 중간에 끊긴 변경)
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
   plist의 `ProcessType`이 `Background`면 시작과 검색이 몇 배 느립니다. `install.sh`를 다시
   돌리면 `Standard`로 바뀌고, 포트, 임베더, 직접 넣은 환경변수, NumberOfFiles 등 나머지 설정은
   그대로 이어집니다(기존 plist는 `.bak.<ts>`로 남음).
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
  `projects.json`, `mem0_history.db`)을 무시합니다. 데이터는 남아 다시 올리면 복구되지만,
  **옛 코드로 실행하는 동안에는 만료·미래·은퇴·대체 기억도 현재 사실처럼 검색될 수 있습니다.**
  그래서 데이터 복원은 보통 필요 없지만, 롤백 중 검색 결과에는 이 제한이 있습니다.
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
- 시작 네트워크: §11 이전에는 백엔드가 시작할 때 Hugging Face Hub 메타데이터 조회와 FastMCP
  업데이트 확인으로 네트워크에 접속했습니다(기억 내용은 전송하지 않음). 이제 임베더가 로컬
  캐시에 온전히 있으면 그 프로세스만 자동 오프라인으로 시작하고, FastMCP 시작 배너/PyPI 확인은
  항상 끕니다. 첫 설치나 모델 미캐시 때는 예전처럼 한 번 내려받습니다. plist에 `HF_HUB_OFFLINE`을
  강제로 넣지는 않습니다.

## 10. 남은 제약

- 재시작 직후 첫 회상과 호출당 고정 비용은 §11에서 줄였습니다. 그래도 남은 기동 시간은 대부분
  ML 라이브러리 import(약 5초)와 모델 적재입니다.

- 무응답 판정은 휴리스틱입니다. 답이 없는 질문에도 가장 가까운 기억이 3개쯤 약한 일치로
  보입니다. 저장된 사실을 "없다"고 답하는 것보다 낫다고 보고 정한 동작이며, 그만큼 토큰이 늡니다.
- "사용자"와 흔한 명사만으로 묻는 질문("사용자 위치")에는 사용자에 관한 다른 기억도 강한 일치로
  나올 수 있습니다.
- 은퇴했던 기억을 되살렸다가, 되살리기 전부터 있던 기억으로 대체하면 되살아나 있던 기간의 `as_of`
  조회에는 나오지 않습니다. 대체한 기억의 시작을 그 기억이 끝난 때로 보기 때문입니다.
- 외래어 음역은 자음 골격 규칙이라 예외가 있습니다(펌웨어↔firmware, 마이그레이션↔migration은
  불일치). 용어집은 개발 어휘 위주입니다.
- 관계 확산의 자동 개체 추출은 식별자, 프로젝트명, 고유명사 위주입니다. 한국어 일반명사 개체는
  `add_relation`으로 직접 기록해야 합니다.
- 새 도구 11개가 모델에 보이는 도구 정의를 늘립니다. 설명 압축 뒤 전체 도구 정의는
  o200k 기준 약 4.8k 토큰입니다. `MEM0_TOOLSET=lean`으로 더 줄일 수 있습니다.
- 뷰어/내보내기(`build_memory_viewer.py`, `export_memory.py`)는 피드백과 관계를 아직 표시하지
  않습니다.
- reranker 이득은 이 데이터에서 미미했습니다. 다른 다국어 reranker는 비교하지 않았습니다.

## 11. 지연·첫 호출·기본 응답 토큰 개선

기준본 `a057eab`와 같은 기계, 같은 합성 저장소에서 비교했습니다. 실제 HTTP 백엔드와 클라이언트별
stdio 프록시를 거친 경로입니다. 원인을 먼저 나눠 재고(`bench/bench_e2e.py`, 프로파일), 큰 것부터
줄였습니다.

### 11.1 원인과 조치

| 원인 (2,314개, 사이드카 3.7MB 기준) | 조치 |
|---|---|
| 프록시가 호출마다 MCP 세션을 새로 열고(initialize + list_tools + 호출 + 종료), MCP SDK가 결과를 매번 jsonschema로 재검증(recall 약 35ms) | 중계 구간의 중복 검증을 생략합니다(최종 클라이언트는 그대로 검증). 세션 재사용은 동시 호출 하나의 413이 다른 쓰기의 답까지 오염시킬 수 있어 기본값을 호출별 새 세션으로 되돌렸습니다. 호출이 겹치지 않는 환경만 `MEM0_PROXY_REUSE_SESSION=1`로 명시적으로 켤 수 있으며, 매 호출 전 `/health` 부트 id로 재시작을 확인합니다. |
| 매 호출 3.7MB 사이드카 파싱, 검색마다 사용 통계 때문에 전체 재기록 | 백엔드(단일 writer)가 읽기용 사본 하나를 유지하고 파일이 바뀌면 다시 읽음. 사용 통계는 사본에 즉시 반영, 2초 안에(`MEM0_ACCESS_FLUSH_SECONDS`), 다른 사이드카 쓰기 직전에, 종료 시(SIGTERM 포함) 디스크에 기록 — 버리지 않음 |
| 쓰기 직후 첫 읽기마다 색인 전체 재구축(약 0.4초) | 새 기억은 캐시된 색인에 덧붙임(재구축과 같은 결과를 테스트로 확인). 수정·삭제·복원·순서가 어긋나는 추가는 예전처럼 재구축 |
| 질의마다 전 기억의 유효기간·태그 정규화·본문 정규화 재계산 | 사이드카 버전별·코퍼스별로 1회 계산 후 재사용 |
| 시작 시 Hugging Face 온라인 조회(약 4.6초)와 FastMCP 배너의 PyPI 업데이트 확인 | 임베더가 로컬 캐시에 온전히 있으면 이 프로세스만 오프라인 모드. 배너·업데이트 확인 끔 |
| 재시작마다 2천여 개 본문 토큰화(약 2.4초) | 파생 토큰/개체를 저장소 옆 `cache/recall-index-v1.json`(권한 0600, 텍스트 해시·토크나이저 코드 지문으로 무효화)에 보관 |
| 텍스트 도구 18개가 같은 답을 `structuredContent {"result": ...}`로 한 번 더 보냄 | **기본은 그대로 유지**(열린 세션이 캐시한 `outputSchema`와 맞아야 하므로). `MEM0_WRAP_TEXT_RESULTS=0`은 도구 목록을 새로 받는 클라이언트를 위한 명시적 선택(텍스트만) |
| `search_memories` 기본 출력이 긴 기억 10개 전문(한국어 넓은 질문 o200k 약 3,900 토큰) | 기본 1,500 추정 토큰 안에서 긴 기억은 핵심 문장 + `[+N chars: get_memories("id")]`, 넘치는 결과는 id 목록. `full_text=True`가 예전 전문 출력 |
| 도구 설명이 길어 세션마다 비용 | 설명 압축(동작·인자 의미는 유지): 모델에 보이는 정의 o200k 6,247 → 4,814 토큰 |

품질: 관대한 게이트를 통과하는 약한 일치(weak)는 질문과 내용어를 하나 이상 공유해야
합니다(밀집 유사도만 높은 엇비슷한 후보 제거). 통과한 것이 없거나 하나뿐일 때 가장 가까운 기억을
더 보이는 규칙은 §3.1의 4번에 있습니다. 용어집에 GPU 제품군(rtx 등), 은행·거래·대사(reconcile), 환율(fx)을 더했습니다.

### 11.2 설정 기본값과 되돌리기

| 설정 | 기본 | 예전 동작으로 |
|---|---|---|
| `MEM0_SEARCH_BUDGET` / `search_memories(full_text=)` | 1500 / False | `MEM0_SEARCH_BUDGET=0` 또는 `full_text=True` |
| `MEM0_WRAP_TEXT_RESULTS` | 1 (감싼 구조화 응답 유지) | 0 = 텍스트만(선택; 열린 세션이 없을 때만) |
| `MEM0_PROXY_REUSE_SESSION` (프록시) | 0 (호출마다 새 세션) | 1 (호출이 겹치지 않을 때 세션 재사용) |
| `MEM0_PROXY_VALIDATE` (프록시) | 0 | 1 (중계 구간 SDK 검증 유지) |
| `MEM0_ACCESS_FLUSH_SECONDS` | 2 | 0 (사용 통계를 매번 즉시 기록) |
| `MEM0_INDEX_CACHE` | `<저장소 폴더>/cache/recall-index-v1.json` | `off` |
| `MEM0_AUTO_OFFLINE` | 1 (캐시가 온전할 때만) | 0, 또는 `HF_HUB_OFFLINE`을 직접 지정 |
| `FASTMCP_CHECK_FOR_UPDATES` | off | stable |

예산 적용 범위: `recall_context`의 `token_budget`은 기본적으로 **텍스트**에 적용하고,
`budget_scope="both"`면 구조화(JSON) 응답도 같은 한도 안에 맞춥니다(생략 id 목록을 줄이고 그래도
넘치면 뒤 항목을 생략 수에 넣음, 고정 봉투 약 250토큰이 하한). `search_memories` 예산은 기억
본문에 적용하며 생략 결과의 id는 항상 나열합니다. 모든 토큰 수는 추정치입니다.

처음 설치(모델 미캐시)는 예전처럼 온라인으로 받습니다. 캐시가 온전해 보이는데 적재에 실패하면
온라인으로 바꾸지 않고 기동이 분명히 실패하며, 따로 실행할 재다운로드 명령을 알려 줍니다(테스트로 확인).
저장소나 기록 DB가 열리지 않는 것은 모델 문제가 아니므로, 이때는 원래 오류를 그대로 보여 줍니다.

### 11.3 측정 (`bench/results/e2e-*.json`, `tokens-e2e.json`)

이 절의 표는 텍스트 도구가 텍스트만 보내던 개발 중간본에서 잰 개발 중 측정입니다. 공개용 3자
비교(`main` `b8463e2` · `a057eab` · v0.10.0)는 [`docs/benchmark.md`](benchmark.md)에 있습니다. 답과
토큰은 배포 코드로, 시간은 리뷰 수정 전의 릴리스 후보로 쟀습니다.

환경: Apple M1 Max 64GB, macOS 27.2, Python 3.14.4. 합성 저장소 2,314개(평균 993자, 사이드카
3.7MB). 네트워크는 launchd 환경처럼 열어 둔 상태. 같은 조건으로 기준본과 개선본을 2회씩 실행했고
범위로 적습니다. 반복 지연은 프록시를 거친 클라이언트 기준이며 파이썬 클라이언트 자체의 결과 검증
시간도 포함합니다.

| | a057eab | 개선본 |
|---|---|---|
| 시작 → 포트 열림 | 10.7–11.6초 | 5.6–6.1초 |
| 시작 → 첫 유효 결과 (색인 캐시 없음) | 13.0–13.7초 | 7.9–8.5초 |
| 재시작 → 첫 유효 결과 (캐시 있음) / 첫 호출 | 12.6–13.3초 / 1.36–1.54초 | 6.8–7.1초 / 0.21–0.22초 |
| 가벼운 도구 p50/p95 (n=20) | 31–32 / 35–36ms | 11–12 / 14ms |
| `get_memories` 1건 (n=20) | 59 / 61–66ms | 21 / 23ms |
| `search_memories` (n=76) | 109–113 / 196–198ms | 50–53 / 90–98ms |
| `search_memories(tags)` (n=38) | 93–95 / 110–139ms | 34–35 / 36–38ms |
| `recall_context(project)` (n=76) | 147–150 / 180ms | 69–70 / 88–89ms |
| 클라이언트 4개 + 쓰기 10건 동시 (n=42) | p50 715–774 / p95 1,214–1,273ms | p50 305–332 / p95 625–629ms |
| 동시 쓰기 반영 / 재시작 후 보존 | 10/10, 10/10 | 10/10, 10/10 |
| 백엔드 로그 예외 | 10–13 | 0 |

토큰(실측 o200k / cl100k / XLM-R):

| | a057eab | 개선본 |
|---|---|---|
| 도구 정의(이름+설명+입력 스키마) | 6,247 / 6,251 / 8,956 | 4,798 / 4,790 / 7,139 |
| `search_memories` 넓은 한국어 질문 | 3,937 / 5,099 / 4,059 | 1,544 / 1,947 / 1,607 (`full_text`는 예전과 동일) |
| `search_memories` 넓은 영어 질문 | 2,928 / 3,056 / 3,509 | 1,523 / 1,556 / 1,776 |
| holdout 3 검색 답 28개 o200k 평균/최대 | 939 / 6,180 | 641 / 1,586 |
| 같은 답의 중복 structuredContent | 텍스트와 같은 양 | 기본은 같음(선택 모드에서 0) |

`recall_context` 예산(넓은 질문, 텍스트 범위, 추정 → 실측 o200k/cl100k/XLM-R): 한국어 600 →
591 → 553/687/584, 1200 → 1198 → 1114/1410/1165, 영어 1200 → 1178 → 1059/1090/1222.
`budget_scope="both"`의 구조화 응답: 한국어 600 → 597 → 593/675/709, 영어 1200 → 1177 →
1179/1198/1458. 추정치는 한도를 지키지만 cl100k는 한국어를 약 15–20%, XLM-R은 JSON을 더 많이
셉니다.

품질(holdout 3, 지연 작업 전에 동결). `recall_context` 기준:

| | a057eab | 개선본 첫 독립 평가 | 재조정 뒤 |
|---|---|---|---|
| tune 답 있음 hit@1 (n=7) | 0.71 | 1.00 | 1.00 |
| test 답 있음 hit@1 (n=11) | 0.82 | **0.91** | 1.00 |
| tune 약한 일치만 — 거절 / 질문당 표시 (n=4) | 4/4 / 0.5 | 4/4 / 0.5 | 4/4 / 0.5 |
| test 약한 일치만 — 거절 / 질문당 표시 (n=6) | 5/6 / 0.3 | 5/6 / 0.2 | 5/6 / 0.2 |

첫 평가 전에는 조정용 문항(tune)으로 GPU·은행·거래·대사 용어와 약한 일치 조건을 조정했습니다.
시험용 문항(test)의 첫 독립 평가에서 10/11(0.91)을 기록했습니다. 유일하게 놓친 환율 질문을 보고
용어집에 `환율/fx`를 추가한 뒤 같은 문항에서 11/11(1.00)을 기록했습니다. 이 재평가는 독립 평가로
볼 수 없습니다. `search_memories`는 보완 전후 모두 답이 있는 시험 문항에서 11/11(1.00)이었고,
`tags`를 주면 탐색 모드라 약한 질문에도 프로젝트 기억을 보여 줍니다(의도된 동작). 기존 평가셋(main, holdout 1·2,
`eval_recall.py`)의 수치는 변경 전과 같습니다.

선택형 reranker를 애매한 후보에만 쓰는 방식도 실험했습니다. holdout 3의 상위 4후보 점수에서
한국어 → 영문 정답 쌍이 0.0055–0.79, 답이 없는 질문의 최상위 후보가 0.0018–0.93으로 겹쳐 문턱으로
가를 수 없었고, 4후보에 74–768ms가 들었습니다. 그래서 기본값은 계속 꺼 둡니다.

재현:

```bash
.venv/bin/python bench/bench_e2e.py build --server-dir server --out /tmp/omm-e2e-store
git archive a057eab server | tar -x -C /tmp/omm-base
.venv/bin/python bench/bench_e2e.py run --server-dir /tmp/omm-base/server --store /tmp/omm-e2e-store --label base --out /tmp/e2e-base.json
.venv/bin/python bench/bench_e2e.py run --server-dir server --store /tmp/omm-e2e-store --label new --out /tmp/e2e-new.json
```

### 11.4 적용과 롤백

운영 교체는 §7과 같은 절차입니다(정상 종료 → writer lock 아래 백업·검증 → 체크아웃 전환 → 재시작 →
실제 프록시 확인). 이 절의 개선이 더한 파일은 `<저장소 폴더>/cache/recall-index-v1.json` 하나입니다.
옛 코드는 이 파일과 v2가 더한 다른 파일(§3.4)을 읽지 않습니다. 데이터 형식은 바뀌지 않아 롤백은
이전 커밋으로 체크아웃 후 재시작이면 됩니다.

열린 세션 호환성(격리 검증): 클라이언트와 프록시를 띄워 둔 채 백엔드만 `main`·`a057eab`에서 새
버전으로 바꾸면, 도구 목록을 다시 받기 전에도 검색·추가·recall이 오류 없이 동작하고 추가는 정확히
한 번씩 저장됩니다(main·a057eab·새 프록시 네 경로, 재시작 뒤와 새 세션 포함). 텍스트 도구가 예전과
같은 감싼 `outputSchema`를 기본으로 유지하기 때문입니다. 이미 떠 있는 프록시는 다음 실행 때 새
프록시 코드를 쓰고, 그 전에는 예전 방식(호출마다 새 세션)으로 동작합니다.

`MEM0_WRAP_TEXT_RESULTS=0`(텍스트만)은 선택입니다. 열린 세션이 있는 상태에서 켜면 그 세션의 텍스트
도구가 "outputSchema defined but no structured output returned"로 실패하고, 이때 `add_memory`는
**저장은 되었는데 오류로 보고**되므로 클라이언트가 다시 시도하면 중복 저장될 수 있습니다(재현).
클라이언트를 모두 종료한 뒤 켜고 다시 시작하세요.

### 11.5 남은 제약

- 기동 시간의 대부분은 ML 라이브러리 import와 모델 적재입니다(약 5–6초).
- 무응답 판정은 휴리스틱입니다. "사용자 선호" 같은 일반 표현이 겹치면 다른 선호가 강한 일치로
  나올 수 있습니다(holdout 3 n8).
- 실측 토큰은 토크나이저마다 다릅니다. cl100k 기준으로 한국어 답이 추정 한도를 15–20% 넘을 수
  있습니다.
- 선택 사항인 프록시 세션 재사용은 백엔드의 `/health`가 필요합니다. 옛 백엔드와는
  호출마다 새 세션을 쓰며, 새 백엔드도 기본값은 같은 안전한 방식입니다.
- 운영 저장소에서의 효과는 아직 재지 않았습니다(운영 교체 전).
