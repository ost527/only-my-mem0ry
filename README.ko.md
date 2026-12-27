# only-my-mem0ry

[English](README.md) | **한국어**

[![CI](https://github.com/ost527/only-my-mem0ry/actions/workflows/ci.yml/badge.svg)](https://github.com/ost527/only-my-mem0ry/actions/workflows/ci.yml)

**한 클라이언트에서 정한 프로젝트 결정을 다음 클라이언트에서도 이어서 쓰세요.**

only-my-mem0ry는 하나의 macOS 사용자 계정에서 여러 MCP 클라이언트가 함께 쓰는
로컬 장기 메모리 서버입니다. 메모리 원문과 임베딩은 Mac의 `~/.only-my-mem0ry`에
저장되지만, 클라우드 기반 클라이언트가 프롬프트에 넣은 메모리는 모델 제공자에게
전송될 수 있습니다([자세히](#mac에-남는-것과-밖으로-나갈-수-있는-것)).

### 이렇게 이어집니다

Codex가 일정 화면에 관한 결정을 only-my-mem0ry에 저장합니다. 새 Kiro(Claude)
세션에 “아까 정한 대로 적용해 줘” 한 줄만 입력하면, Kiro가 그 결정을 불러와
주간 보드를 만듭니다. 마지막에는 완성된 보드에서 **완료**를 두 번 클릭합니다.

https://github.com/user-attachments/assets/8efba73b-5ef7-4266-a31f-3f0a205a0982

*약 36초 · 무음 화면 녹화 · 한국어 대화와 자막 · 일부 구간은 빠르게 재생하거나 생략했습니다.*

<details>
<summary>이전 데모 · Codex → Gemini (v0.10.0)</summary>

*가상 프로젝트에서 Codex CLI가 영어로 저장한 배포 조건을 새 Gemini CLI 세션이
MCP로 찾아 한국어 릴리스 체크리스트에 반영했습니다. 한 Mac에서 검증한 실행을
줄인 요약입니다.*

**[v0.10.0 하이라이트 MP4 다운로드(45초)](https://github.com/ost527/only-my-mem0ry/releases/download/v0.10.0/only-my-mem0ry-v2-two-ai-handoff-edit.mp4)**.
대화록: [한국어](docs/demo/only-my-mem0ry-v2-two-ai-handoff-edit-transcript.ko.md) · [English](docs/demo/only-my-mem0ry-v2-two-ai-handoff-edit-transcript.en.md). 캡션: [KO](docs/demo/only-my-mem0ry-v2-two-ai-handoff-edit.ko.vtt) · [EN](docs/demo/only-my-mem0ry-v2-two-ai-handoff-edit.en.vtt).
재현/비교: [데모 재현](docs/demo/REPRODUCING.md) · [벤치마크 근거](docs/benchmark.md).

**1. 빈 저장소 — Gemini CLI:** `recall_context`가 Project Kitebird의
배포 결정을 찾지 못했고, Gemini는 저장된 결정이 없다고 답했습니다.<br>
**2. 저장 — Codex CLI:** `add_memory`가 그 결정 하나를 영어로 저장했습니다.
롤아웃 토큰 `heron-harbor-4579`를 쓰고 오프라인 우선 동기화 플래너를
`KITE-HERON-4579` 플래그로 제어해 배포한다는 내용입니다.<br>
**3. 새 세션 — Gemini CLI:** 이전 대화나 정답 없이 MCP로 그 메모리를 찾아
정확한 플래그와 토큰을 한국어 릴리스 체크리스트에 적용했습니다.

자동 검증에서는 쓰기 전 답변에 두 값이 없었고, 쓰기 후 새 세션이 정확한
플래그·토큰·메모리 ID를 사용했음을 확인했습니다. 즉, 새 클라이언트는
사용자에게 다시 묻지 않고 다른 클라이언트가 저장한 결정에서 시작할 수
있습니다. 이 실행은 서버 스냅샷 `a057eab` 기준이며 아래 성능 측정과
별개입니다.

</details>

[빠른 시작](#빠른-시작) · [어떤 문제를 풀어 주나](#어떤-문제를-풀어-주나) ·
[데이터 경계](#mac에-남는-것과-밖으로-나갈-수-있는-것) ·
[측정 근거](#측정-근거) · [도구](#도구) · [설정](#설정) ·
[문제 해결](#문제-해결)

> 비공식 커뮤니티 도구 — mem0ai와는 무관합니다.

---

## 어떤 문제를 풀어 주나

| 문제 | 무엇이 달라지나 |
|---|---|
| 새 클라이언트나 새 세션이 같은 프로젝트 결정을 다시 묻습니다. | 설정한 클라이언트들이 하나의 로컬 백엔드를 공유하므로 다음 클라이언트가 저장된 결정을 찾을 수 있습니다. |
| 한국어와 영어 메모가 섞여 있거나 프로젝트 이름이 바뀌었습니다. | Recall v2는 두 언어를 함께 검색하고 옛 메모리를 다시 태깅하지 않고 별칭을 따라갑니다. |
| 검색 결과가 너무 길거나 질문과 느슨하게만 연결되어 있습니다. | `recall_context`는 관련성 기준과 토큰 예산을 적용하고 id, 생략된 항목, `no_answer`, 그리고 항목이 `(weak match)`로 표시됐는지를 함께 알려 줍니다. 통과한 것이 없으면 저장된 사실을 "없다"고 하는 대신 가장 가까운 메모리를 이 표시와 함께 보여 줍니다. |
| 정정 후에도 오래된 답과 최신 답이 나란히 보입니다. | supersede/status, 유효 기간, 피드백, 승인 기반 정리가 히스토리를 지우지 않으면서 지금 유효한 정보를 구분해 보여 줍니다. |

---

## Mac에 남는 것과 밖으로 나갈 수 있는 것

| 질문 | 답 |
|---|---|
| **이 Mac에 남는 것은?** | 메모리 원문, 임베딩, 메타데이터, 피드백/제안/관계, 별칭, 히스토리, 코어 미러는 `~/.only-my-mem0ry` 아래에 있고(벡터는 `chroma/`), 백엔드 로그는 `~/Library/Logs/only-my-mem0ry.log`에 있습니다. 암호화된 금고가 아니라 로컬 파일이며, 백엔드는 기본적으로 `127.0.0.1`에서만 연결을 받습니다. |
| **이 서버가 밖으로 보내는 것은?** | 이 서버 코드는 메모리 본문을 원격 서비스로 보내지 않습니다. 두 번째 LLM도, 서버 측 LLM API 키도 없습니다. mem0 텔레메트리는 명시적으로 켜지 않으면 꺼져 있습니다. 남은 네트워크 사용은 설치/모델 다운로드와 모델이 아직 캐시되지 않았을 때의 Hugging Face 메타데이터/다운로드 확인입니다. 캐시된 모델이 적재되지 않으면 온라인으로 바꾸지 않고 복구 명령을 안내하며 시작을 멈춥니다. FastMCP 업데이트 확인은 기본적으로 꺼져 있습니다. 메모리 내용은 그 확인에 포함되지 않습니다. `MEM0_AUTO_OFFLINE=1`은 임베더가 온전히 캐시된 경우 Hugging Face 오프라인 모드를 쓰고, 엄격한 오프라인 환경이 필요하면 `HF_HUB_OFFLINE=1`과 시작 동작을 별도로 확인하세요. |
| **AI 클라이언트가 밖으로 보낼 수 있는 것은?** | 클라이언트는 자기 프롬프트를 통제합니다. 클라우드 기반 클라이언트는 모델 컨텍스트에 넣은 메모리를 대화의 다른 내용처럼 모델 제공자에게 보낼 수 있습니다. 이 서버는 그 전송을 감사하거나 막을 수 없습니다. |

`127.0.0.1` 바인딩은 네트워크 범위를 제한할 뿐 인증은 아닙니다. 이 백엔드에는
요청별 자격증명이 따로 없으므로, 그 포트에 접속할 수 있는 로컬 프로세스와
사용자를 신뢰할 수 있는 경우에만 사용하고 공유 인터페이스에 바인딩하지 마세요.

---

## 맞는 경우와 맞지 않는 경우

| 이런 경우에 맞습니다 | 이런 경우에는 맞지 않습니다 |
|---|---|
| 한 명의 사용자가 자신이 통제하는 하나의 macOS 사용자 계정에서 MCP를 지원하는 클라이언트 여러 개를 쓰는 경우. | 여러 기기에서 메모리를 동기화하거나 권한, 암호화, 접근 통제가 필요한 팀. 다른 로컬 사용자나 프로세스를 신뢰할 수 없는 공유 기계. |
| 한국어와 영어가 섞인 프로젝트 결정, 경로, 장애 기록, 선호, 정정을 오래 보관하고 싶은 경우. 로컬 파일을 직접 확인하고 히스토리를 되돌릴 수 있어야 하는 경우. | 서버가 대신 추론해 주기를 바라는 경우. 클라우드 모델이 불러온 메모리를 절대 보지 않는다는 보장이 필요한 경우. 추론과 모델 프롬프트 통제는 호출한 클라이언트가 합니다. |
| Python/launchd 서비스 설치와 MCP 클라이언트 설정 편집을 직접 할 수 있는 경우. | Windows/Linux만 쓰는 환경. 동시 쓰기 처리량이 높은 환경. 한 번에 하나씩 처리하는 단일 쓰기 구조를 받아들이기 어려운 경우. |
| 더 세밀한 메모리 제어를 위해 클라이언트 컨텍스트 일부를 도구 스키마에 쓸 수 있는 경우(lean 모드로 줄일 수 있음). | 줄인 MCP 스키마조차 부담될 만큼 컨텍스트가 매우 제한된 클라이언트. |

---

## 측정 근거

> 공개 `main`(`b8463e2`), 첫 공개 Recall v2 스냅샷(`a057eab`, “초기 v2”),
> v0.10.0을 같은 기계·같은 합성 저장소에서 비교했습니다.
> 저장소에는 가상 메모리 2,314개가 있습니다. 답과 토큰 수는 배포 코드로 쟀습니다.
> 시간은 그 전의 릴리스 후보로 쟀으므로 “후보”라고 적었고, 버전별로 두 번씩 교차 실행한 범위입니다.
> 토큰 수는 청구되는 LLM 사용량이 아니라 o200k로 잰 MCP 페이로드 크기입니다.
> 클라이언트가 텍스트 블록만 전달할지, 텍스트와 `structuredContent`를 함께
> 전달할지에 따라 모델이 보는 양이 달라집니다. 전체 방법·원자료·주의점은
> [docs/benchmark.md](docs/benchmark.md)에 있습니다.
> [v0.10.0 릴리스 노트](docs/releases/v0.10.0.md#한국어)도 참고하세요.

| 측정 | main `b8463e2` | 초기 v2 `a057eab` | v0.10.0 |
|---|---|---|---|
| `search_memories` hit@1, holdout 3 test(답 있는 11개) | 6/11 (0.55) ‡ | 11/11 (1.00) | 11/11 (1.00) |
| `recall_context` hit@1, 같은 질문 | n/a | 9/11 (0.82) | 개발 중 첫 평가 10/11 → 틀린 문항을 보고 용어집을 보완한 뒤 같은 시험에서 11/11 † |
| `recall_context` 약한 일치만 있는 시험 문항(답 없는 6개) | n/a | 5/6 거절; 질문당 0.3개 표시 | 5/6 거절; 질문당 3.0개를 약한 일치로 표시 |
| `search_memories` 예열 후 p50 / p95, ms | 289–291 / 344–416 | 112–113 / 190–198 | 후보: 52–53 / 93–100 |
| `recall_context` 예열 후 p50 / p95, ms | n/a | 148–149 / 173–186 | 후보: 71–72 / 91–95 |
| 시작 → 첫 유효 응답, 출시 기본 / HF 오프라인 통제, 초 | 12.5–13.6 / 7.6 | 12.8–13.2 / 8.1 | 후보: 8.2–8.3 / 8.2–8.3 |
| 읽기 클라이언트 4개 + 쓰기 클라이언트 1개, p50 / p95, ms | 1,219–1,260 / 1,322–1,323 | 704–772 / 1,226–1,252 | 후보: 306–312 / 613 |
| 넓은 한국어 `search_memories`, 텍스트 블록 / 반환 페이로드 합계, o200k | 3,288 / 6,584 | 3,934 / 7,876 | 1,532 / 3,073 |
| 모델에 보이는 도구 정의, o200k | 3,639(도구 16개) | 6,247(도구 27개) | 4,814(도구 27개); `MEM0_TOOLSET=lean`이면 3,455(도구 19개) |

† `recall_context`의 첫 독립 평가 결과는 10/11(0.91)이었습니다. 시험용 문항(test) 중
유일하게 놓친 환율 질문을 보고 용어집에 `환율/fx`를 추가했습니다. v0.10.0의
11/11은 같은 문항으로 다시 평가한 결과라 독립 평가로 볼 수 없습니다.

‡ `main`은 Chroma 근사 색인을 쓰므로 순위가 서버 시작마다 달라질 수 있습니다.
이번 두 실행에서는 모두 6/11이었고 같은 데이터로 진행한 이전 비교 실험에서는 7/11(0.64)였습니다.

회귀와 한계: 위 지연·동시 실행 수치는 리뷰 수정 전, 상위 세션 재사용을 켠 후보에서
쟀습니다. 릴리스 기본값은 정확성을 위해 호출마다 독립 세션을 쓰므로, 해당 프록시 수치를
재현하려면 호출이 겹치지 않는 조건에서 `MEM0_PROXY_REUSE_SESSION=1`을 켜야 합니다.
열린 세션 호환성을 위해 기본값은 텍스트 도구 답을 텍스트와 감싼
`structuredContent`로 둘 다 반환합니다. HF를 모두 오프라인으로 통제하면
후보의 첫 응답은 `main`보다 약 0.6초 늦습니다. 도구 정의는
`main`보다 1,175 o200k 토큰 크지만 초기 v2보다는 작고 lean은 `main`보다 작습니다.
답이 없는 질문에 보이는 기억은 평균 1개 미만에서 약한 일치 3개쯤으로 늘었고, 그만큼
토큰도 더 듭니다(`recall_context` 텍스트 블록 평균 81 → 374). 태그 지정 검색은
답 없는 질문에서도 탐색 모드로 남아 있습니다. 평가 자료는 모두 프로젝트 관리자가
작성한 합성 데이터입니다. 이전 Codex → Gemini 데모는 이 성능 측정과 별개인 실제 `a057eab` 실행입니다.

---

## 빠른 시작

### 1. 요구사항

- 사용자별 GUI 세션과 `launchd`가 있는 macOS 12+(설치 스크립트는 macOS 전용)
- Python 3.10–3.13 (3.13 권장)
- 첫 설치와 임베딩 모델 최초 다운로드를 위한 디스크/네트워크

서버 측 LLM과 LLM API 키는 필요 없습니다. 미리 빌드된 의존성 wheel을 쓸 수 있는 환경이라면 보통 Xcode도 필요 없습니다.

### 2. 설치

```bash
git clone https://github.com/ost527/only-my-mem0ry.git
cd only-my-mem0ry
./install.sh
```

설치기는 PATH에서 지원되는 `python3`를 먼저 사용하고, 없으면 `python3.13`부터
`python3.10`까지 차례로 찾습니다. Python 3.15에는 필요한 onnxruntime 패키지가
없을 수 있습니다. 지원 버전이 없으면 기존 설치를 건드리지 않고 중단합니다.
Python 3.13 설치 후 `PYTHON=/실제/경로/python3.13 ./install.sh`로 다시 실행하세요.
`PYTHON`을 지정하면 해당 실행 파일만 검사합니다.

`install.sh`는 가상환경을 만들고 의존성(mem0ai, fastmcp, chromadb,
sentence-transformers)을 설치하며, 필요할 때만 시작되는 백엔드용 `launchd`
에이전트 하나를 등록합니다. 복사해 붙여넣을 MCP 설정 스니펫도 그대로 출력합니다.
포트나 유휴 종료 시간을 바꾸려면 설치할 때 함께 지정하세요.

```bash
MEM0_MCP_PORT=8800 MEM0_IDLE_TIMEOUT=900 ./install.sh
```

포트나 유휴 시간이 기본값이 아니면 출력되는 스니펫에 `env` 블록이 들어갑니다. 프록시도
같은 값을 써야 하므로 그대로 두세요.

### 3. MCP 클라이언트 연결

command 기반 stdio MCP 서버를 지원하는 클라이언트의 설정에 추가하세요. 예를 들어
`~/.kiro/settings/mcp.json`이나 다른 IDE, CLI, 데스크톱 클라이언트의 MCP 설정을
사용할 수 있습니다. 이 예시는 설정 형태를 보여줄 뿐 모든 클라이언트와의 호환성을
보증하지는 않습니다. `install.sh`가 출력한 절대경로를 사용하세요.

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

클라이언트를 재시작하세요. 백엔드가 시작되고 점검과 임베더 로드를 마치는 동안
첫 메모리 호출은 몇 초 이상 걸릴 수 있습니다. 최초 실행에는 임베딩 모델이 캐시되어
있지 않으면 Hugging Face에서 모델을 내려받을 수도 있습니다. 메모리가 약 2천 개인
저장소에서는 백엔드를 다시 시작한 뒤 첫 검색도 준비 시간이 더 걸릴 수 있습니다.
이후 호출에는 이 비용이 없습니다. 측정된 cold/warm 수치는
[측정 근거](#측정-근거)에 있습니다.

### 4. 메모리를 먼저 찾게 만들기

서버는 지시문과 호출 시점을 설명하는 도구 설명을 함께 보내지만, 클라이언트마다
이를 보여 주는 방식이 다릅니다. 확실하게 하려면
[에이전트가 먼저 기억을 찾게 만들기](#에이전트가-먼저-기억을-찾게-만들기)의
규칙 스니펫을 에이전트의 기본 규칙에 붙여넣으세요. 매 세션 항상 들어 있어야 하는
핵심 정보 몇 개는 [코어 메모리](#코어-메모리매-세션-함께-로드)를 사용하세요.

---

## 업그레이드와 롤백

### 기존 소스 설치 업그레이드

Recall v2는 파괴적 저장소 마이그레이션이 필요 없지만, 주요 업그레이드 전에는 백업하세요.
백업 중 백엔드가 다시 시작되지 않도록 먼저 MCP 클라이언트를 닫으세요. 백엔드 종료를 30초 안에 확인하지 못하면 복사 전에 중단합니다.
설치할 때마다 기존 가상환경을 `.venv.bak.*`에 보관하므로 여유 공간을 확보하세요.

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

`MEM0_CHROMA_PATH`를 다른 곳으로 정했다면 위 기본 경로 대신 그 저장소의 부모 폴더를
백업하세요. `install.sh`가 선택한 경로와 출처를 출력합니다.

설치가 `Rollback paused`로 중단되면 launchd 상태를 확인할 수 있을 때까지 현재 파일을
유지하세요. 클라이언트를 닫고 서비스의 plist 경로와 실행 파일이 이 설치와 일치하는지
확인하세요. 일치하는 에이전트만 중지하고 등록 해제와 프로세스 종료를 모두 확인한 뒤
새 파일을 옮겨 두세요. 표시된 plist와 가상환경 백업을 원래 경로에 복원하고
`./install.sh`를 다시 실행하세요. 이름만 같은 다른 서비스는 중지하지 마세요.

`install.sh`는 의존성과 launchd 정의를 새로 고치면서 기존 설정을 이어받습니다. 값마다
이번에 준 환경변수, 설치된 plist(직접 넣은 변수 포함), 기본값 순으로 고릅니다. 고른 값과
출처, 타임스탬프가 붙은 백업의 위치를 화면에 보여 주고, 설치된 plist를 읽지 못하면 아무것도
바꾸지 않고 멈춥니다. 정확성만 보면
`launchctl kickstart gui/$(id -u)/com.only-my-mem0ry.server`로 백엔드를 시작하면
충분하며, 이미 열린 호환 클라이언트 세션이 도구 목록을 다시 받을 필요는 없습니다.
새 프록시 코드와 성능 개선을 쓰려면 편한 때에 클라이언트를 재시작하세요.
0.2.0의 임베더 변경 이전에 만들어진 저장소는 [검색 방식과 튜닝](#검색-방식과-튜닝)의
마이그레이션 방법을 따라야 합니다.

### 롤백

- **검색 동작만:** 백엔드 환경에 `MEM0_RECALL_PIPELINE=legacy`를 설정하고 백엔드를
  재시작합니다. 검색은 v2 이전 경로로 돌아가고 v2 검색 상태는 순위 계산에 쓰지 않지만,
  v2 관리 도구가 목록에서 사라지거나 그 데이터가 지워지는 것은 아닙니다.
- **검색 응답 형태:** 호출마다 `full_text=True`를 주거나 백엔드에 `MEM0_SEARCH_BUDGET=0`을
  설정하면 v0.10 이전의 전문 출력입니다. 텍스트 도구는 기본으로 이미 호환되는 감싼 출력
  스키마를 유지합니다. `MEM0_WRAP_TEXT_RESULTS=0`을 명시적으로 켰다면 해제하세요. 다시
  켤 때는 교체 중 열린 클라이언트 세션이 없을 때만 하세요.
- **코드:** 백엔드를 멈추고 이전 소스 버전을 체크아웃한 뒤 `./install.sh`를 다시
  실행합니다. 0.10.0보다 앞선 버전의 설치 스크립트는 기본값을 쓰므로 포트나 임베더 등을 다시
  넘기거나 `.bak` plist를 되돌려 놓으세요. 옛 코드는 v2 사이드카 키/파일을 무시합니다. 데이터 자체는 남아 나중에 다시 올리면 복구되지만, **옛 코드로 실행하는 동안에는 유효기간이 끝났거나 아직 시작하지 않은 기억, 은퇴·대체된 기억도 현재 사실처럼 검색될 수 있습니다.** 보통 데이터 복원은 필요 없고 실제 문제가 생겼을 때만 백업을 사용하세요.

자세한 운영 적용/롤백 런북은
[docs/recall-v2.ko.md §7–8](docs/recall-v2.ko.md#7-적용-절차-운영)에 있습니다.

---

## 구조 한눈에 보기

```
  ┌────────────┐  stdio   ┌───────────────┐   HTTP 127.0.0.1:8765   ┌─────────────────────┐
  │ MCP client │─spawns──▶│  mem0_proxy   │────────────────────────▶│  mem0 backend (one) │
  │            │◀─tools───│ (per client)  │  forwards + keepalive   │  embed + Chroma     │
  └────────────┘          └───────────────┘                         └─────────────────────┘
        │ close ─▶ proxy dies ─▶ backend idle-exits (frees RAM)              ▲ single writer
   more clients ── each spawns its own lightweight proxy ────────────────────┘ (shared backend)
```

클라이언트는 작은 **stdio 프록시**를 실행합니다. 프록시는 필요할 때 **공유 HTTP
백엔드**를 시작해 모든 도구 호출을 전달하고, 작업 중에는 백엔드가 꺼지지 않게
유지합니다. 마지막 클라이언트가 닫히면 백엔드는 유휴 시간이 지난 뒤 스스로 종료합니다.

---

## 도구

도구 정의 자체도 모델 컨텍스트를 차지하며, Recall v2는 관리 도구를 추가합니다.
이 부담이 크면 `MEM0_TOOLSET=lean`이 관리 도구 8개를 숨기고 불러오기, 피드백,
조회 도구만 남깁니다([docs/recall-v2.ko.md §10](docs/recall-v2.ko.md#10-남은-제약)).

서버가 노출하는 MCP 스키마가 최종 기준입니다. 아래는 흔히 쓰는 형태이며, `…`는
스키마에 문서화된 추가 선택 필터나 제어 인자를 뜻합니다.

### 불러오기와 저장

| 툴 | 하는 일 |
|------|--------------|
| `recall_context(query, project?, token_budget?, as_of?, layer?, …)` | **권장하는 불러오기 방법.** 관련성 기준을 통과한 메모리를 추정 토큰 예산 안에서 반환하고, 긴 메모리는 핵심 문장으로 줄입니다. 통과한 것이 없으면 `no_answer`가 true이고 가장 가까운 것을 3개까지 `(weak match)`로 보여 줍니다. 프로젝트 범위, 필터, 유효 기간 때문에 빠진 것은 `left_out`에 개수를 적습니다. id, 생략된 항목, structuredContent와 텍스트를 함께 제공합니다. |
| `get_memories(ids, user_id?, max_chars?)` | 불러오기/검색이 반환한 id의 원문과 메타데이터를 선택한 사용자 범위에서 조회. |
| `search_memories(query, tags?, project?, as_of?, layer?, …, full_text?)` | 의미/어휘 검색과 결합 가능한 필터(`mem_type`, `origin`, `min_confidence`, 날짜 범위, status 등). 메모리를 **ID와 함께** 반환(📌 고정, `[type]`, «provenance», `(conf: …)`, `#tags` 표시). 기본 답변은 토큰 예산 안에서 생략되거나 줄어든 본문을 `get_memories(ids)`로 안내하고, `full_text=True`는 예산 이전의 전문 출력입니다. |
| `add_memory(text, user_id?, tags?, mem_type?, origin?, source?, confidence?, supersedes?, force?, layer?, valid_from?, valid_to?)` | 사실 하나를 그대로 저장. 호출한 에이전트가 중복 대신 조정할 수 있도록 가까운 기존 메모리를 함께 반환. `supersedes`로 대체 관계를 같은 호출에서 기록. |
| `add_memories(items_json, user_id?)` | 여러 메모리를 한 번의 잠금 안에서 일괄 저장. `items_json`은 메모리 객체의 JSON 배열. |
| `update_memory(memory_id, text)` | 기존 메모리를 교체/병합; 직전 본문은 먼저 [버전 기록](#버전-기록과-복원)에 보관. |
| `delete_memory(memory_id)` | 메모리를 명시적으로 제거; 직전 본문은 히스토리에 보관. 나중에 감사할 정정은 supersede/retire를 우선 사용. |
| `memory_feedback(memory_id, signal, query?, project?, …)` | useful / irrelevant / wrong / outdated / correction / withdraw 피드백 기록; 순위 반영은 제한적이며 단순 조회는 피드백이 아님. |

### 조회, 범위, 정정

| 툴 | 하는 일 |
|------|--------------|
| `list_memories(user_id?, since?, until?)` | 저장된 메모리 목록 조회(선택적으로 생성일 범위). |
| `pin_memory(memory_id)` / `unpin_memory(memory_id)` | 코어에 추가/제거. 메모리 자체는 어느 쪽이든 저장된 채로 남음. |
| `memory_history(memory_id)` / `restore_memory(memory_id, n?)` | 보관된 이전 버전을 보고 되돌릴 수 있게 복원. |
| `tag_memory(memory_id, tags)` | 자유 형식 프로젝트/영역 태그 설정·교체. |
| `set_memory_type(memory_id, mem_type)` | 의미 유형 하나 설정(`fact`, `decision`, `instruction`, `event`, …). |
| `set_provenance(memory_id, origin?, source?)` | explicit/inferred/imported 출처와 자유 텍스트 source 기록. |
| `set_confidence(memory_id, confidence?)` | low/medium/high 신뢰도 기록. |
| `set_validity(memory_id, valid_from?, valid_to?)` | 저장 시점과 분리해 그 사실이 언제 유효한지 설정. 비워 둔 쪽은 그대로 두고, `none`은 그쪽만 지우며, 둘 다 비우면 모두 지움. |
| `set_memory_layer(memory_id, layer?)` | semantic / episodic / procedural / working 계층 설정(`core`는 고정해야 들어감). |
| `supersede_memory(new_id, old_ids, reason?)` | 옛 메모리를 삭제하지 않고 대체됨으로 표시. 되돌리기도 됨: B가 A를 대체한 뒤 `supersede_memory(A, B)`를 부르면 A가 다시 현재가 됨. |
| `set_status(memory_id, status)` | active/superseded/retired 상태 설정. |

### 별칭, 정리, 관계

| 툴 | 하는 일 |
|------|--------------|
| `project_aliases(project?, aliases?, shared_tags?, remove?)` | 옛 프로젝트 이름/태그를 원본 재태깅 없이 별칭으로 관리. |
| `propose_consolidation(user_id?, kinds?, limit?, analyze?)` | 중복, 충돌, 반복 선호, 만료된 `working` 메모리, 실행 로그, 개명을 분석해 **제안만** 생성. |
| `review_consolidation(proposal_id, decision, …)` | 제안을 명시적으로 승인/거절/되돌림. 삭제는 없고 고정 상태도 바꾸지 않음. |
| `add_relation(subject, predicate, object, evidence_ids, …)` | 근거가 있는 개체 관계 기록. |
| `explore_relations(entity, depth?, user_id?, project?, …)` | 명시 관계와 함께 언급된 관계를 근거와 함께 탐색. |
| `remove_relation(relation_id, user_id?)` | 인용된 메모리는 건드리지 않고 명시 관계만 철회. |

**프롬프트와 리소스**(지원하는 클라이언트에 표시되는 경우)는 에이전트가 검색 호출을
*기억해 내지* 않아도 저장된 메모리를 쉽게 쓰게 해 줍니다:

| 종류 | 이름 | 하는 일 |
|------|------|--------------|
| 프롬프트 | `load_context(query?)` | 관련 메모리를 대화 컨텍스트로 가져옴 — 작업 시작 시 호출하면 에이전트가 같은 질문을 다시 하기 전에 저장된 내용을 확인. query가 없으면 전체 나열. |
| 프롬프트 | `curate_memories()` | 정기 점검: 전체 목록과 사용 통계를 보여 주고, 중복 병합·오래된 사실 정리·문구 다듬기·코어 재조정을 에이전트가 수행하게 함. |
| 프롬프트 | `answer(question)` | **저장된 메모리만** 근거로 질문에 답함 — 서버가 관련 메모리를 찾아 정리하면 에이전트가 `[id]`를 인용해 답함. 서버 측 LLM은 사용하지 않음. |
| 리소스 | `memory://all` | 저장된 모든 메모리(ID 포함). |
| 리소스 | `memory://core` | 코어로 고정된 메모리 집합. |
| 리소스 | `memory://search/{query}` | `query`를 하이브리드 검색으로 순위 매긴 메모리. |

---

## 에이전트가 먼저 기억을 찾게 만들기

저장만으로는 부족합니다. 에이전트가 사용자에게 묻기 전에 저장된 메모리를 확인하고,
오래 남길 사실은 따로 시키지 않아도 저장해야 같은 설명을 반복하는 일과 그에 드는
토큰을 줄일 수 있습니다. 세 가지 장치가 이 동작을 돕습니다:

1. **서버 지시문**(내장). MCP initialize 응답으로 모든 클라이언트에 전달됩니다.
   MCP 지시문을 에이전트 컨텍스트에 반영하는 클라이언트는 작업 시작 시와 사용자에게
   묻기 전에 메모리를 먼저 찾고, 오래 남길 사실은 알게 된 즉시 저장하며, 중복 대신
   기존 메모리를 고치고, 비밀값은 저장하지 않도록 지시할 수 있습니다. 백엔드와
   프록시가 모두 이 지시문을 선언합니다(FastMCP 프록시는 initialize에 스스로 응답).
   `server/mem0_instructions.py`를 참고하세요.
2. **호출 시점이 적힌 도구 설명**(내장). `recall_context`, `search_memories`,
   `add_memory`에는 언제 호출해야 하는지가 들어 있어, 도구 스키마만 읽는 에이전트도
   적절한 시점을 알 수 있습니다.
3. **규칙 파일 스니펫**(권장). 서버 지시문을 반영하는 방식은 클라이언트마다 다르므로,
   더 확실하게 하려면 아래 내용을 에이전트의 기본 규칙(`AGENTS.md`, `CLAUDE.md`,
   `.cursorrules`, Kiro steering 등)에도 붙여넣으세요:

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

## 코어 메모리(매 세션 함께 로드)

검색 기반 메모리는 에이전트가 먼저 검색해야 한다는 구조적 한계가 있습니다.
**코어 메모리**는 그 간극을 메웁니다. 절대 잊으면 안 되는 소수의 사실(프로젝트
정체성, 핵심 경로, 환경, 중요한 선호)을 고정하면 일반 텍스트 파일
`~/.only-my-mem0ry/CORE_MEMORY.md`로 복사되고, 에이전트의 기본 규칙이 **매 세션**
이 파일을 읽게 할 수 있습니다. 도구 호출이나 검색 순위에 의존하지 않고 그 사실이
에이전트에 전달됩니다.

- **고정과 해제.** `pin_memory(memory_id)`로 코어에 추가하고
  `unpin_memory(memory_id)`로 뺍니다. 어느 쪽이든 원래 메모리는 저장소에 남아 검색할
  수 있으며, 고정된 항목은 `search_memories` / `list_memories`에서 📌로 표시됩니다.
- **고정 예산.** 현재와 미래 고정 항목에 새로 고정할 본문의 전체 길이를 더해
  `MEM0_CORE_BUDGET`(기본 4000자)을 넘으면 거부합니다. 새 항목이 이미 은퇴·대체·만료된
  경우에도 최초 심사에는 길이를 더하고, 고정한 뒤에는 공간을 예약하지 않습니다. 기존 항목의 편집·복원으로 한도를 넘으면
  경고합니다. 항목을 줄이거나 고정을 해제하면 공간이 생깁니다.
- **한 번만 설정.** 에이전트의 기본 규칙 파일에 아래 줄을 추가해 세션 시작 때마다
  미러 파일을 읽게 하세요:

  ```markdown
  ## Core memory (always-on)
  At the START of every session, read ~/.only-my-mem0ry/CORE_MEMORY.md — the user's
  pinned, always-on core memory. (Claude Code: import it with `@~/.only-my-mem0ry/CORE_MEMORY.md`.)
  ```

코어에는 지금 맞는 사실만 들어갑니다. 고정된 메모리가 대체되거나, 은퇴하거나, 만료됐거나,
아직 시작되지 않았으면 본문이 빠집니다. 미래 항목은 id와 시작 시각을 표시하고
공간을 예약합니다. 대체·은퇴·만료된 항목은 공간을 예약하지 않습니다. 끝나는 날이 있는 항목에는 날짜(`holds until …`)를 함께 적습니다.
파일은 시간이 지났다고 스스로 바뀌지 않기 때문입니다.

미러 파일은 자동 생성됩니다(코어가 바뀔 때와 백엔드가 시작할 때 다시 동기화). 손으로
편집하지 마세요. 코어는 `memory://core` 리소스로도 노출되고 `load_context` 상단에도
표시됩니다.

---

## 태그로 범위 좁히기

메모리에는 짧은 **태그**를 달 수 있습니다. 보통 프로젝트 이름(`harbor-cms`)이나
영역(`infra`)을 적어 검색을 원하는 맥락으로 좁힙니다.

- **저장할 때 태그 지정**: `add_memory(text, tags="harbor-cms, infra")`처럼 쓰거나,
  기존 메모리는 `tag_memory(memory_id, "harbor-cms")`로 태그를 바꿉니다(빈 문자열이면
  태그 제거).
- **검색 범위 좁히기**: `search_memories(query, tags="harbor-cms")`는 그 태그 중
  **하나라도** 가진 메모리만 반환합니다. `tags` 없이 검색하면 전체를 찾으므로 여러
  프로젝트에 공통으로 필요한 사실은 계속 보입니다.
- 태그는 `search_memories` / `list_memories`에서 `#tag`로 표시되고 HTML 메모리
  뷰어에서도 태그로 필터링할 수 있습니다.

태그는 벡터 저장소가 아니라 사이드카(`memory_meta.json`)에 저장됩니다. 따라서
`update_memory` 뒤에도 유지되고 임베딩이나 순위에는 영향을 주지 않습니다. 하이브리드
검색 결과를 마지막에 확실히 걸러내는 필터이며, 저장소를 완전히 나누는 `user_id`나
코어 고정과 함께 쓸 수 있습니다.

---

## 프로젝트 별칭: 이름이 바뀌어도 그대로 찾기

프로젝트 이름이 바뀌었다고 옛 메모리를 모두 다시 태깅할 필요는 없습니다. 옛 이름을
별칭으로 등록하세요:

```text
project_aliases(project="harbor-cms", aliases="dockside-cms")
```

이름은 대소문자와 구분자를 따지지 않으며 두 방향 모두에서 찾을 수 있습니다. `harbor-cms` 범위로
검색하면 `harbor-cms` 또는 `dockside-cms` 태그가 있는 메모리, 본문이 그 프로젝트를 말하는
메모리, 태그가 없거나 공유 태그가 있는 메모리를 고려합니다. 공유 태그와 도메인 태그 목록은
`shared_tags`로 설정하며, 직접 설정한 값이 없으면 내장 기본 목록을 사용합니다.

태그는 `auth`, `database` 같은 영역일 수도 있습니다. 그래서 범위 안에 잘 맞는 것이 없으면
다른 태그가 붙은 메모리도 맞는 것이 있을 때 `(weak match, outside the scope)`로 표시해
보여 줍니다. `projects.json`에 등록된 다른 프로젝트의 태그가 붙은 메모리는 본문을 보이지
않고, 몇 개가 어느 태그로 맞았는지만 알려 줍니다.

프로젝트 범위는 검색을 좁히는 방법일 뿐 보안 경계는 아니며,
명시적으로 연결된 관계는 연결된 근거까지 확장될 수 있습니다. `user_id`는 저장소 안에서
데이터를 나누는 확실한 기준이지만, 신뢰하는 로컬 백엔드에 이미 접근할 수 있는 호출자를
막는 자격증명이나 접근 통제 경계는 아닙니다.

---

## 메모리 유형으로 분류하기

자유 형식 태그와 달리 각 메모리에는 **의미 유형**을 하나 붙일 수 있습니다. 태그가
“어느 프로젝트의 메모리인가”를 가리킨다면, 유형은 “결정인가, 선호인가, 사실인가,
지시인가”를 가리킵니다. 그래서 “사용자의 *선호*를 보여줘”나 “어떤 *결정*이 있었지?”처럼
종류별로 검색을 좁힐 수 있습니다. 유형은 고정된 **13개 범주**입니다
([memanto](https://github.com/moorcheh-ai/memanto)의 유형 분류에서 착안):

> `fact` · `preference` · `decision` · `instruction` · `goal` · `commitment` ·
> `relationship` · `context` · `event` · `learning` · `observation` · `artifact` ·
> `error`

- **저장할 때 유형 지정**: `add_memory(text, mem_type="decision")`처럼 쓰거나 나중에
  `set_memory_type(memory_id, "decision")`로 설정합니다(빈 문자열이면 제거).
  `add_memory`에서 알 수 없는 유형은 **경고 후 무시**되지만 메모리 자체는 저장됩니다.
  데이터가 사라지지 않으므로 나중에 유형을 붙이면 됩니다. `set_memory_type`은 저장하기
  전에 검증하고 알 수 없는 유형을 거부합니다.
- **검색 범위 좁히기**: `search_memories(query, mem_type="decision")`는 그 유형의
  메모리만 반환합니다. **`tags`와 AND로 결합**됩니다. 예를 들어
  `search_memories("auth", tags="harbor-cms", mem_type="decision")`는 *harbor-cms*의
  auth 관련 *결정*을 찾습니다. `mem_type` 없이 검색하면 모든 유형을 찾습니다.
- 유형은 `search_memories` / `list_memories`와 `curate_memories` 목록에서 `[type]`
  라벨로 표시됩니다. HTML 뷰어에는 유형 필터와 카드별 유형 칩이 있습니다.

한 메모리는 유형을 **최대 하나만** 가집니다. 자유롭게 여러 개 달 수 있는 태그와는
다릅니다. 통제된 어휘를 쓰기 때문에 분류가 일관되고 필터링하기 쉽습니다. 태그처럼
유형도 벡터 저장소가 아니라 사이드카(`memory_meta.json`)에 저장되므로 `update_memory`
뒤에도 유지되고 임베딩이나 순위에는 영향을 주지 않습니다. 검색 후 결과를 걸러내는
필터일 뿐입니다.

---

## 출처와 신뢰도

메모리가 *어디에서 왔는지*와 *얼마나 확실한지*도 사이드카에 기록할 수 있습니다
([memanto](https://github.com/moorcheh-ai/memanto)에서 착안):

- **출처(provenance)** — `origin`은 고정된 세 값입니다. `explicit`은 사용자가 직접
  말한 것, `inferred`는 에이전트가 추론한 것, `imported`는 파일이나 문서에서 가져온
  것입니다. 여기에 자유 텍스트 `source`(예: `"user chat"`, `"file:report.pdf#p3"`)를
  함께 둘 수 있습니다. 저장할 때 `add_memory(text, origin="explicit",
  source="kickoff call")`처럼 지정하거나 나중에 `set_provenance(memory_id, origin,
  source)`로 바꿉니다(둘 다 비우면 제거). `«explicit · kickoff call»`처럼 표시됩니다.
- **신뢰도(confidence)** — `low` / `medium` / `high` 세 단계입니다. 일부러 소수점
  값을 쓰지 않습니다. 정밀해 보이는 점수 대신 *에이전트가* 판단한 등급만 남기기
  위해서입니다. `add_memory(text, confidence="high")` 또는
  `set_confidence(memory_id, "high")`로 설정합니다(빈 문자열이면 제거).
  `(conf: high)`로 표시됩니다.

둘 다 **검색 범위를 좁히는 데** 쓸 수 있고 `tags`/`mem_type`과 AND로 결합됩니다.
`search_memories("auth", origin="explicit", min_confidence="medium")`은 `explicit`이고
신뢰도가 `medium` 이상인 auth 메모리만 반환합니다. `min_confidence`를 쓰면 신뢰도가
**설정되지 않은** 메모리는 제외됩니다. `add_memory`에서 알 수 없는 `origin`이나
`confidence`는 **경고 후 무시**되고 메모리는 그대로 저장됩니다(데이터 손실 없음).
`set_*` 도구는 알 수 없는 값을 거부합니다. 태그와 유형처럼 출처·신뢰도도 사이드카
(`memory_meta.json`)에 저장되어 `update_memory` 뒤에도 유지되며 임베딩/순위에는 영향을
주지 않습니다. HTML 뷰어에는 두 항목의 필터 드롭다운과 칩이 있습니다.

---

## 날짜 범위로 찾기

mem0는 각 메모리의 `created_at`과 `updated_at`을 이미 저장합니다. `search_memories`와
`list_memories`는 이 값을 **날짜 필터**(`YYYY-MM-DD`, 해당 날짜 포함, 일 단위)로
제공하므로 기간을 정해 질문할 수 있습니다.

- `search_memories(query, since="2026-06-01")` — 그 날짜 이후에 생성(포함)
- `search_memories(query, until="2026-06-14")` — 그 날짜까지 생성(포함)
- `search_memories(query, changed_since="2026-06-10")` — **마지막 변경일**(수정일,
  없으면 생성일)이 그 날짜 이후(포함). memanto의 `--changed-since`에 해당합니다.
- `list_memories(since=…, until=…)` — 생성일 범위 안의 메모리 나열

저장된 메타데이터를 검색 후에 걸러내는 방식이라 추가 저장소가 필요 없고 순위에도 영향을
주지 않습니다. 태그/유형/출처/신뢰도 필터와 AND로 결합됩니다. 해석할 수 없는 날짜는
명확한 오류 메시지로 거부됩니다.

---

## 버전 기록과 복원

`update_memory`와 `delete_memory`를 실행해도 옛 본문이 바로 사라지지 않습니다. 먼저 직전
버전을 **사이드카에 보관**한 뒤 동작합니다(원칙: 백업 없이 지우지 않음). 메모리당
`MEM0_HISTORY_DEPTH`개까지 보관하며 기본값은 5, `0`이면 끕니다. 삭제된 메모리의
기록도 **유지**되므로 나중에 보고 복원할 수 있습니다.

- `memory_history(memory_id)`는 보관된 버전(최신순), 현재 본문, 각 버전을 대체한
  작업(update/delete)을 보여 줍니다.
- `restore_memory(memory_id, n)`는 버전 `n`을 복원합니다(n=1은 가장 최근 이전 버전).
  메모리가 아직 있으면 제자리에서 업데이트합니다. 이때도 현재 본문을 먼저 보관하므로
  복원 자체를 되돌릴 수 있습니다. **삭제된** 메모리라면 옛 본문을 **새** 메모리 id로
  다시 추가합니다(원래 벡터는 이미 없음). 이 경우 태그/유형/출처/신뢰도는 이어지지
  않습니다.

버전 기록도 다른 메타데이터처럼 사이드카에 저장되며 벡터 저장소나 검색 순위를 바꾸지
않습니다.

---

## 메모리 정리

검색할 때마다 각 메모리의 간단한 사용 통계(검색된 횟수와 마지막 사용일)가 자동으로
기록됩니다. `curate_memories` 프롬프트는 이 통계를 바탕으로 정기 점검을 진행합니다.
전체 목록(📌 고정 여부, 생성일, 사용량)을 보여 주고, 에이전트가 중복을 병합하고 오래된
사실을 정리하며 문구를 다듬고 코어에 둘 항목을 다시 고르도록 합니다. 실제 변경은 한 번에
하나의 도구 호출로 이뤄집니다.

또한 저장된 임베딩을 바탕으로 로컬에서 코사인 유사도를 계산해 `MEM0_DUP_THRESHOLD` 이상인
**중복 의심 묶음**을 병합 후보로 표시합니다(LLM 사용 없음). 같은 주제로 보이는 코사인
구간(`[MEM0_CONFLICT_LOW, MEM0_DUP_THRESHOLD)`) 안에서 숫자, 요일, 참/거짓이나 반의어,
부정 표현이 서로 다른 **충돌 의심 쌍**도 함께 보여 줍니다. 예를 들어 `port 5432`와
`port 5433`, `deploy on Friday`와 `deploy on Monday` 같은 쌍입니다. 이 표시는 결정적
휴리스틱일 뿐 LLM의 판단이 아니므로 사용자나 에이전트가 확인해 정리해야 합니다.
주기적으로 또는 메모리가 어수선하다고 느낄 때 실행하세요. 사용량이 적다는 이유만으로
지우면 안 됩니다. 오래됐지만 여전히 유효한 사실은 남겨 두세요.

`curate_memories`는 예전부터 있던 에이전트 주도 프롬프트이며, 실제 변경은 에이전트가
확인한 명시적 메모리 도구 호출(필요한 delete/update 포함)로 일어납니다. v2의
`propose_consolidation` 경로는 더 엄격합니다. 제안만 만들고, `review_consolidation`도
명시적 승인이 있을 때만 적용하거나 되돌립니다. "중복"이나 "같은 선호"라고 부르는 것은 남길
메모리가 다른 메모리의 내용을 모두 담고 있을 때뿐입니다. 값이 다르거나 낱말이 빠지거나
바뀌었으면(`is → was`, `A에서 B로 → B에서 A로`, `API_KEY → API_KEYS`도 포함) 예전 사실과 새
사실일 수 있으므로, 어느 쪽이 맞는지 묻고 다른 낱말을 보여 줍니다.

### 정리 제안 예약

백엔드 환경에 `MEM0_CONSOLIDATE_MINUTES=1440`을 지정하면 기본 사용자
(`MEM0_DEFAULT_USER`)의 기억을 하루 간격으로 분석합니다. 소스 설치에서는
`MEM0_CONSOLIDATE_MINUTES=1440 ./install.sh`로 설정을 저장할 수 있습니다.
재설치 시 기존 값이 유지되므로 해제하려면 같은 명령에서 값을 `0`으로 지정합니다.
백엔드 재시작 후 적용됩니다. 기본은 꺼짐이며 1~525600분 사이 정수를 받습니다.
잘못된 값은 경고를 기록하고 예약을 끕니다.

처음에는 즉시 실행하고 이후 보조 DB의 마지막 성공 시각을 기준으로 서버 시작 시와
실행 중 약 1분마다 확인합니다. 유휴 종료는 유지되며 꺼진 동안 놓친 실행은 다음
시작 시 한 번만 처리합니다. 분석 중에는 다른 저장소 요청이 기다릴 수 있습니다.
실패하면 로그에 남기고 다음 확인 때 재시도합니다. 완료 시각 기록 전에 중단되면
재분석할 수 있지만 동일 제안은 기존 id를 재사용합니다.

전체 도구 모드에서 `propose_consolidation(analyze=False)`로 대기 중인 제안을 조회합니다.
실행 건수와 `MEM0_DUP_MAX_DOCS` 한도 등으로 생략한 분석은 백엔드 로그에서 확인합니다.
`review_consolidation`으로 명시적으로 승인해야 변경됩니다. 예약 작업은 기억을 자동으로
병합하거나 은퇴·삭제하지 않습니다.

---

## 파일 가져오기, 일괄 추가, 내보내기

- **파일에서 메모리 가져오기.** `server/ingest_file.py`는 텍스트를 추출해 LLM이나
  요약 없이 **항상 같은 규칙**으로 청크를 나눕니다(단락 경계, 목표 크기, 약간의 겹침).
  각 청크에는 파일명 태그와 `origin=imported`, `source=file:<name>#chunk<i>`를 붙여
  저장합니다. 일반 텍스트, Markdown, CSV·TSV, JSON, 로그는 표준 라이브러리만으로
  처리하고 PDF·DOCX·XLSX는 `requirements-ingest.txt`에 분리해 둔 선택 파서를 사용합니다.
  해당 형식을 가져올 때만 설치하면 됩니다. 쓰기에는 저장소 독점 접근이 필요하므로
  백엔드를 먼저 멈추거나(마이그레이션과 같은 규칙), `--dry-run`으로 청크만 미리
  확인하세요:
  ```bash
  .venv/bin/python server/ingest_file.py notes.md
  .venv/bin/python server/ingest_file.py report.pdf --target-chars 1000 --overlap 120
  .venv/bin/python server/ingest_file.py notes.md --dry-run   # 미리보기만 하고 쓰지 않음
  ```
- **일괄 추가.** `add_memories(items_json)` 도구는 여러 메모리를 한 번의 잠금 안에서
  저장합니다. `items_json`은 `{text, tags?, mem_type?, origin?, source?, confidence?}`
  객체의 JSON 배열입니다. `add_memory`의 대량 버전이며 가져오기 CLI도 내부적으로 이
  도구를 사용합니다.
- **눈으로 검사.** `server/build_memory_viewer.py`는 읽기 전용 독립형
  `memory-viewer.html`을 만듭니다(`.venv/bin/python server/build_memory_viewer.py --open`으로 바로 열기).
  내보내기처럼 저장소와 사이드카를 직접 읽으므로 실행 중인 백엔드가 필요 없습니다.
- **전체 내보내기.** `server/export_memory.py`는 모든 메모리를 하나의 Markdown
  (`MEMORY.md` 형식) 또는 JSON 파일로 저장합니다. id, 본문, 유형, 태그, 출처, 신뢰도,
  생성/수정일이 포함됩니다. 뷰어처럼 저장소와 사이드카를 **직접** 읽습니다(모델, LLM,
  실행 중인 백엔드 불필요):
  ```bash
  .venv/bin/python server/export_memory.py                # -> ~/.only-my-mem0ry/MEMORY.md
  .venv/bin/python server/export_memory.py --format json  # -> ~/.only-my-mem0ry/memory-export.json
  ```
  이 오프라인 도구들은 명령에 없는 `MEM0_*` 설정을 설치된 launchd plist에서 읽으므로,
  백엔드가 쓰는 사용자 지정 저장소·모델·사용자와 같은 곳을 사용합니다. 명령에 직접 준
  환경변수가 우선합니다. 설치된 plist가 있는데 읽을 수 없으면 기본 저장소를 조용히 여는
  대신 멈춥니다.

  현재 한계로 뷰어와 내보내기는 피드백, 제안, 명시 관계 기록, 별칭, 버전 기록까지
  보여 주지 않습니다. 내보내기는 검사·교환용 파일이지 완전한 백업이 아닙니다.
  백업은 `~/.only-my-mem0ry` 전체를 복사하세요.

---

## 메모리 동작 방식: 판단은 클라이언트가 합니다

Mem0의 가치는 “스마트 메모리”입니다. 오래 보관할 사실을 골라내고 추가·수정·삭제를
통해 중복 없이 일관된 상태를 유지하는 것입니다. 보통은 이 과정에 LLM이 필요하지만,
**MCP 클라이언트가 이미 LLM**입니다. 따라서 클라이언트가 판단하고 다음 도구를
호출합니다.

1. 대화에서 오래 보관할 가치가 있는 사실을 더 이상 쪼갤 수 없는 단위로 추출합니다.
2. 관련되거나 중복되거나 모순되는 항목을 `search_memories`로 찾습니다.
3. `add_memory`(새 사실), `update_memory`(다듬기/병합),
   `supersede_memory`/`set_status`(대체/사용 종료), `delete_memory`(명백히 잘못
   저장된 것만)로 정리합니다.

3단계를 쉽게 하기 위해 `add_memory`는 가장 가까운 기존 메모리를 코사인 유사도와 함께 보여
주고, 새 항목이 **거의 중복으로 보이면 경고**합니다(유사도 ≥ `MEM0_DUP_THRESHOLD`).
중복 사본을 쌓기보다 기존 메모리를 고치거나 병합하도록 유도하는 것입니다. 서버는 내부적으로
mem0의 `infer=False` 경로를 사용해 임베딩한 뒤 입력을 그대로 저장합니다. 따라서 쓰기에는
모델 호출이 없고 결과는 결정적입니다.

---

## 검색 방식과 튜닝

검색은 기본적으로 **하이브리드**입니다. 의미 기반 dense 벡터 유사도와 로컬 BM25 단어
기반 신호를 결합해, 표현을 바꾼 질문과 정확한 식별자(파일 경로, 환경 변수명, IP,
함수명)를 모두 찾습니다. 결합 방식의 기본값은 **`rescue`**입니다. 벡터 검색 순서를
유지하면서 벡터 모델이 놓친 정확 일치만 *추가*하므로, 이미 좋은 벡터 검색 결과의 순서는
바꾸지 않습니다(저장소가 클수록 이점이 커질 수 있습니다). 더 적극적인 Reciprocal Rank
Fusion은 `MEM0_FUSION=rrf`로 켤 수 있지만 벡터 결과 순서를 바꿀 수 있으므로 먼저
측정하세요. 하이브리드를 끄려면 `MEM0_HYBRID_SEARCH=0`을 사용합니다. 추가 의존성 없이
모두 로컬에서 결정적으로 동작합니다.

**튜닝하기 전에 측정하세요.** `server/eval_recall.py`는 *일회용* 저장소에 라벨이 있는
코퍼스를 만들고 dense-only와 하이브리드의 hit@k / MRR을 보고합니다. 실제 저장소나
백엔드는 절대 건드리지 않습니다.

```bash
.venv/bin/python server/eval_recall.py
EVAL_VERBOSE=1 .venv/bin/python server/eval_recall.py   # 쿼리별 첫 적중 순위
```

**기본 임베더는 `intfloat/multilingual-e5-small`**(384차원, 약 470MB)입니다. 한국어와
영어가 섞인 메모리를 다뤄야 하므로 영어 전용 모델은 한국어 질의와 언어 간 검색을 놓칠
수 있습니다. *데이터가 이미 있는* 저장소에서 `MEM0_EMBEDDER_MODEL`만 바꾸면 기존 벡터는
옛 모델로 만들어져 있어 검색 순위가 깨집니다. 모델을 바꾸려면 백엔드를 멈추고 다시 임베딩하세요.
마이그레이션은 먼저 백업합니다:

```bash
# 예: 오래된 저장소를 현재 기본 모델로 재임베딩
MEM0_EMBEDDER_MODEL=intfloat/multilingual-e5-small MEM0_EMBEDDER_DIMS=384 \
    .venv/bin/python server/migrate_reembed.py
```

재임베딩 후에는 백엔드가 **같은** 모델과 차원을 쓰게 설정한 다음 다시 시작하세요.
보통 같은 환경변수로 `install.sh`를 다시 실행하면 됩니다.

> **0.2.0 이전 버전에서 업그레이드하는 경우** 옛 기본값은 `all-MiniLM-L6-v2`였습니다.
> 업데이트 후에는 위 명령으로 새 기본값 `intfloat/multilingual-e5-small`에 맞춰 다시
> 임베딩하거나, 백엔드에 `MEM0_EMBEDDER_MODEL=sentence-transformers/all-MiniLM-L6-v2`를
> 설정해 옛 모델을 계속 쓰세요. 그렇지 않으면 새 쿼리 벡터와 저장된 벡터가 맞지 않아
> 검색 품질이 크게 떨어집니다.

**측정 결과(참고값이며 v2 릴리스 결과는 아님).** 이 표는 스냅샷 `a057eab`에
실려 있던 값을 다시 옮긴 것입니다. 평가 코퍼스는 `server/eval_recall.py`의 메모리 31개와
한국어/영어·언어 간 쿼리 22개입니다. 원래 표에는 기계와 패키지 버전이 기록되어 있지
않으므로 재현 가능한 릴리스 벤치마크가 아니라 임베더 선택 참고값으로 보세요.

| 임베더 (384차원) | 다운로드 | hit@1 | hit@3 | hit@5 | MRR |
|---|---|---|---|---|---|
| `intfloat/multilingual-e5-small` (**기본**) | ~470MB | **0.86** | **1.00** | **1.00** | **0.92** |
| `all-MiniLM-L6-v2` (영어 전용, 더 가벼움) | ~90MB | 0.73 | 0.82 | 0.91 | 0.79 |
| `paraphrase-multilingual-MiniLM-L12-v2` | ~470MB | 0.77 | 0.86 | 0.86 | 0.81 |

셋 모두 384차원이라 `MEM0_EMBEDDER_DIMS`는 `384` 그대로입니다. 저장소가 **영어 전용**이고
다운로드 크기를 줄이고 싶다면 같은 마이그레이션 명령에서
`MEM0_EMBEDDER_MODEL=sentence-transformers/all-MiniLM-L6-v2`만 지정하세요.

---

## 자동 시작과 종료

1. IDE나 CLI를 열면 클라이언트가 `server/mem0_proxy.py`(stdio)를 자식 프로세스로 실행합니다.
2. 프록시는 공유 백엔드가 떠 있지 않으면 `launchctl kickstart`로 시작하고, 이후 도구
   호출을 전달하면서 주기적으로 연결 유지 신호(keepalive)를 보냅니다.
   호출 중에 백엔드가 죽으면 저장됐는지 확인하라는 오류로 그 호출을 끝내며, 프록시가 스스로
   다시 보내지는 않습니다. 느리기만 한 백엔드는 기다립니다.
3. 클라이언트를 닫으면 프록시도 종료됩니다. 백엔드를 사용 중인 클라이언트가 없으면
   백엔드는 `MEM0_IDLE_TIMEOUT` 초가 지난 뒤 종료하고 RAM을 반환합니다. 진행 중인 메모리
   작업이 끝날 때까지 기다리므로 쓰기를 중간에 끊지 않도록 설계했습니다.
4. 설정한 클라이언트를 다시 열면 프록시가 백엔드를 다시 시작합니다.

모든 프록시는 **같은** 백엔드에 연결하므로, 여러 클라이언트를 동시에 열어도 Chroma에
쓰는 프로세스는 하나입니다.

launchd 에이전트는 `ProcessType=Standard`로 돕니다. `Background`면 macOS가 느린 코어에
묶어 둡니다. 한 측정에서 시작이 8.5초 대신 35~55초(프록시는 40초만 기다림), 검색 한 번이 약
40ms 대신 160~420ms 걸렸습니다. 대신 시작과 검색 순간에는 다른 앱과 CPU를 나눠 씁니다.

---

## 설정

**백엔드** (`server/mem0_mcp_server.py`). 아래 변수는 무엇이든 `install.sh`에 넘기면 됩니다
(예: `MEM0_EMBEDDER_MODEL=… MEM0_EMBEDDER_DIMS=… ./install.sh`, launchd 파일 수 제한은
`MEM0_MAX_FILES`). launchd 에이전트에 기록되고 다음 실행에도 이어집니다.
`~/Library/LaunchAgents/com.only-my-mem0ry.server.plist`를 직접 고치고 다시 로드해도 됩니다.
셸에 `export`해 둔 `MEM0_…` 변수도 넘긴 것으로 치므로 출력되는 값을 확인하세요:

| 변수 | 기본값 | 설명 |
|-----|---------|-------|
| `MEM0_IDLE_TIMEOUT` | `600` | 백엔드가 종료하기까지의 유휴 시간(초); `0`이면 자동 종료 끔 |
| `MEM0_EMBEDDER_MODEL` | `intfloat/multilingual-e5-small` | 로컬 임베더 |
| `MEM0_EMBEDDER_DIMS` | `384` | 모델과 일치해야 함 |
| `MEM0_CHROMA_PATH` | `~/.only-my-mem0ry/chroma` | 벡터 저장소 위치 |
| `MEM0_MCP_HOST` | `127.0.0.1` | 백엔드가 연결을 받을 주소; 모든 클라이언트와 네트워크를 신뢰할 수 없으면 loopback 유지 |
| `MEM0_COLLECTION` | `mem0` | Chroma 컬렉션 이름 |
| `MEM0_DEFAULT_USER` | `developer_workspace` | 기본 `user_id` |
| `MEM0_RELATED_TOPK` | `3` | `add_memory`가 함께 보여 주는 가장 가까운 메모리 개수 |
| `MEM0_SEARCH_TOPK` | `10` | `search_memories`가 반환하는 결과 개수 |
| `MEM0_CORE_BUDGET` | `4000` | 미래 항목의 예약분을 포함해 새 고정을 허용하는 글자 수 한도 |
| `MEM0_CORE_FILE` | `<store parent>/CORE_MEMORY.md` | 기본 규칙이 읽는 코어 미러 파일 |
| `MEM0_META_FILE` | `<store parent>/memory_meta.json` | 사이드카: 고정 상태, 메모리별 메타데이터/사용량, 버전 기록 |
| `MEM0_HYBRID_SEARCH` | `1` | 벡터+단어 기반 하이브리드 검색; `0`이면 벡터 검색 전용 |
| `MEM0_FUSION` | `rescue` | `rescue`(벡터 결과 순서 유지) 또는 `rrf`(더 적극적) |
| `MEM0_RRF_K` | `60` | RRF 상수(`MEM0_FUSION=rrf`일 때만 사용) |
| `MEM0_BM25_MAX_DOCS` | `5000` | 매우 큰 저장소에서 단어 기반 검색이 살펴볼 문서 수 상한 |
| `MEM0_DUP_THRESHOLD` | `0.92` | 코사인 유사도가 이 값 이상이면 거의 중복으로 표시(`add_memory` 경고와 `curate_memories` 묶음). 기본 임베더 기준 값이며 모델을 바꾸면 다시 측정 |
| `MEM0_DUP_MAX_DOCS` | `2000` | `curate_memories`의 O(n²) 중복 스캔을 이 개수 초과 시 건너뜀 |
| `MEM0_HISTORY_DEPTH` | `5` | 메모리당 보관하는 이전 버전 수(`update_memory`/`delete_memory`); `0`이면 히스토리 비활성화 |
| `MEM0_CONFLICT_LOW` | `0.80` | 충돌 의심 코사인 대역의 하한(상한은 `MEM0_DUP_THRESHOLD`) |
| `MEM0_RECENCY_BIAS` | `0` | 결합된 검색 순위에 적용하는 선택적 최근성 가중치. `0`이면 끔. `<1` 값은 거의 같은 점수만 정리하므로 올리기 전에 측정 |
| `MEM0_CONFIDENCE_BIAS` | `0` | 선택적 신뢰도 가중치. `0`이면 끔 |
| `MEM0_RECALL_PIPELINE` | `v2` | `legacy`면 검색이 v2 이전 경로 그대로(설정 롤백) |
| `MEM0_RECALL_BUDGET` | `1200` | `recall_context` 기본 토큰 예산(추정) |
| `MEM0_WEAK_FILL` | `3` | 강한 일치가 많아야 하나일 때, 가장 가까운 메모리를 이 개수까지 `(weak match)` 표시로 더해 보임. `0`이면 끔 |
| `MEM0_RERANKER` | (끔) | `bge-m3` = 선택형 로컬 다국어 재순위 모델 |
| `MEM0_TOOLSET` | `full` | `lean`이면 노출 스키마에서 관리 도구 8개를 숨김 |
| `MEM0_SEARCH_BUDGET` | `1500` | `search_memories` 답의 기억 본문 토큰 예산(추정); `0`=전문(`full_text=True`와 같음) |
| `MEM0_WRAP_TEXT_RESULTS` | `1` | `0`이면 텍스트만 반환(감싼 `structuredContent {"result": …}` 사본 없음). 교체 중 열린 세션이 없을 때만 켜는 선택 사항 |
| `MEM0_ACCESS_FLUSH_SECONDS` | `2` | 사용 통계를 이 초 안에(그리고 종료 시) 기록; `0`=읽을 때마다 |
| `MEM0_INDEX_CACHE` | `<저장소 폴더>/cache/recall-index-v1.json` | 빠른 재시작용 파생 색인; `off`=끔 |
| `MEM0_AUTO_OFFLINE` | `1` | 임베더가 온전히 캐시돼 있으면 Hugging Face를 오프라인으로; `0`=HF 설정을 건드리지 않음 |
| `MEM0_TELEMETRY` | `False` | mem0 익명 텔레메트리. 명시적으로 켜지 않으면 꺼져 있음 |
| `MEM0_MCP_PORT` | `8765` | 백엔드 HTTP 포트(프록시와 일치해야 함) |
| 그 외 | | [docs/recall-v2.ko.md §4](docs/recall-v2.ko.md#4-설정-기본값) |

**프록시** (`server/mem0_proxy.py`; MCP 설정의 `env` 블록으로 설정):

| 변수 | 기본값 | 설명 |
|-----|---------|-------|
| `MEM0_MCP_PORT` | `8765` | 접속하거나 시작할 백엔드 포트 |
| `MEM0_SERVER_LABEL` | `com.only-my-mem0ry.server` | 필요할 때 시작할 launchd 라벨 |
| `MEM0_PROXY_KEEPALIVE` | `clamp(IDLE/3, 5, 120)` | 백엔드 유지 신호를 보내는 간격(초) |
| `MEM0_BACKEND_READY_TIMEOUT` | `40` | 백엔드가 시작되기까지 기다리는 시간(초) |
| `MEM0_PROXY_REUSE_SESSION` | `0` | 호출마다 새 상위 세션(동시 호출 오류 격리); 호출이 겹치지 않을 때 `1`로 세션 재사용 가능 |
| `MEM0_PROXY_VALIDATE` | `0` | `1`이면 프록시에서도 결과를 다시 검증(클라이언트는 어차피 검증) |

---

## 설계 이유

- **판단은 클라이언트가 합니다.** 사실을 다시 추출하기 위해 별도 로컬 LLM을 상시
  실행하는 방식은 불편이 컸습니다. 항상 떠 있어야 하고, 지시 수행용 모델이어야 하며,
  느렸습니다. 호출한 에이전트가 이미 LLM이므로 이 서버는 두 번째 LLM을 두지 않고 mem0의
  입력을 그대로 저장하는 경로를 사용합니다. mem0는 내부적으로 LLM 클라이언트 객체를 만들지만,
  실제로 호출되지 않도록 연결되어 있습니다.
- **하나의 공유 HTTP 백엔드.** 기본 MCP stdio 방식은 클라이언트마다 별도 서버를
  실행합니다. 그대로라면 여러 클라이언트가 같은 Chroma 저장소를 동시에 열어 쓰기 충돌이나
  손상 위험이 생기고, 남은 좀비 프로세스가 생길 수도 있습니다. 단일 공유 백엔드는 쓰기
  주체를 하나로 유지하고 중복 서버를 막습니다. 백엔드 안에서는 전역 잠금 하나가 모든
  메모리 작업(읽기와 쓰기)을 직렬화하므로, 여러 클라이언트의 호출이 저장소 안에서 서로
  끼어들지 않고 한 번에 하나씩 실행됩니다. 저장소 디렉터리의 OS 수준 파일 잠금도 단일
  쓰기 주체를 강제합니다. 같은 저장소를 가리키는 두 번째 백엔드는 손상 위험을 감수하기보다
  시작을 거부합니다. 이 설계는 처리량보다 데이터 손실 방지를 우선합니다. 메모리 작업은
  보통 빠르고 드물기 때문에 직렬화는 대개 체감되지 않습니다.
- **클라이언트별 stdio 프록시.** 프록시는 가볍고(임베더와 Chroma를 포함하지
  않음) 클라이언트와 함께 시작하고 종료됩니다. 덕분에 클라이언트가 열릴 때
  백엔드를 시작하고 닫힐 때 멈출 수 있습니다. HTTP URL만 노출하는 방식으로는 이런 온디맨드 동작을 만들 수 없습니다.
- **유휴 상태에서 자동 종료.** 백엔드는 켜져 있는 동안 임베더와 색인 구조를 메모리에
  유지합니다. 마지막 클라이언트 연결이 끊기고 설정한 유휴 시간이 지나면 종료했다가 다음
  실행 때 다시 시작합니다.

---

## 개발: 테스트, 린트, CI

서버는 핵심 로직을 따로 테스트하기 쉽도록 작은 모듈로 나뉘어 있습니다.

- `server/mem0_text.py`, `mem0_recall.py`, `mem0_budget.py`, `mem0_lifecycle.py`,
  `mem0_projects.py`, `mem0_aux.py`, `mem0_graph.py`, `mem0_consolidate.py` —
  질의 분석, 순위 계산, 예산, 유효 기간, 별칭, 피드백/제안, 관계, 정리 제안을 담당하는
  recall v2 로직. 표준 라이브러리만 사용합니다.
- `server/mem0_retrieval.py` — 토크나이저, BM25, 순위 결합 같은 검색 기본 기능.
  표준 라이브러리만 사용하고 임베더나 Chroma가 없어 바로 불러올 수 있습니다.
- `server/mem0_store.py` — 경로, 원자적 쓰기, 고정/사용 사이드카, 코어 파일 미러,
  백엔드 생존 확인, Chroma 백업/재생성을 다루는 공용 저장소/메타데이터/마이그레이션
  도우미. 서버가 사용하고 마이그레이션 스크립트와 뷰어도 재사용합니다.
- `server/mem0_schemas.py`와 `mem0_instructions.py` — 구조화된 도구 출력 스키마와
  내장 클라이언트 지시문. `mem0_rerank.py`는 선택형 로컬 재순위 모델을 분리합니다.
- `server/mem0_mcp_server.py` — MCP 도구/프롬프트/리소스, 시작과 종료, 그리고 각 모듈을
  연결하는 dense + 하이브리드 검색. `mem0_proxy.py`는 클라이언트별 stdio 프록시입니다.

테스트와 린터는 개발 도구일 뿐 실행 시 필요한 의존성이 아니므로 `requirements.txt`에는
넣지 않습니다.

```bash
.venv/bin/python -m pip install pytest ruff
.venv/bin/python -m pytest           # 단위 + 통합 + 실제 MCP e2e 테스트
.venv/bin/ruff check server tests bench launchd  # 전체 로컬 린트; CI는 bench만 뺌
```

단위 테스트는 순수 모듈을 검증하며 모델이 필요 없습니다. 통합 테스트는 일회용
저장소에서 실제 서버를 실행하고, `test_mcp_e2e.py`는 여유 포트에서 HTTP 백엔드와
stdio 프록시를 함께 시작합니다. `tests/conftest.py`가 저장소, 사이드카, aux DB,
프로젝트 파일, 코어 미러, mem0 상태를 모두 임시 디렉터리로 돌립니다. 런타임 의존성이
없으면 해당 테스트는 **자동으로 건너뜁니다**. GitHub Actions(`.github/workflows/ci.yml`)는
pytest/ruff만 설치해 Python 3.10–3.13에서 실행하므로 런타임 의존 테스트는 CI에서
건너뜁니다.

**의존성.** 서버는 mem0 2.0.4의 내부 동작에 의존하므로 `mem0ai`를 정확히 `==2.0.4`로
고정합니다. 나머지(`fastmcp`, `chromadb`, `sentence-transformers`)는 다음 메이저 버전
미만으로 상한을 둔 호환 범위를 사용합니다. 의존성을 올릴 때는 먼저 테스트 모음과
`server/eval_recall.py`를 다시 실행하세요. 선택적 파일 가져오기 파서(PDF/DOCX/XLSX)는
`requirements-ingest.txt`에 따로 두며 실행 시에는 필요하지 않습니다. 해당 형식을 가져올
때만 설치하세요.

---

## FAQ

**메뉴바 토글과 옛 이름은 어떻게 됐나요?**
초기 버전에는 메뉴바 on/off 스위치가 있었고 이름은 `mem0-mcp-toggle`이었습니다.
토글은 위의 자동 시작/종료 방식으로 바뀌었고, 프로젝트 이름은 `only-my-mem0ry`가
되었습니다.

**LLM이나 API 키가 필요한가요?** 서버에는 필요 없습니다. 로컬 임베더만 쓰고 서버 측
LLM은 없습니다. 다만 AI 클라이언트 자체는 그 클라이언트에 설정한 모델/계정을 그대로
사용합니다.

**"코어 메모리"가 뭔가요?** 일반 메모리는 검색해야 나타나지만, 고정한 *코어*
메모리는 `~/.only-my-mem0ry/CORE_MEMORY.md`를 통해 **매** 세션 읽힙니다
([코어 메모리](#코어-메모리매-세션-함께-로드) 참고). 항상 컨텍스트에 두고 싶은
핵심 정보 몇 개에 `pin_memory`를 사용하세요.

**제 데이터는 어디에 있나요?** `~/.only-my-mem0ry/chroma`(벡터)와 더불어
`~/.only-my-mem0ry/CORE_MEMORY.md`(코어 미러), `~/.only-my-mem0ry/memory_meta.json`(고정 상태,
메타데이터, 사용 통계), `memory_aux.sqlite3`(피드백/제안/관계), `projects.json`(별칭),
`mem0_history.db`가 있습니다. 제거해도 이 파일들은 유지됩니다. 서버가 새로 만드는 파일은 내
계정만 읽을 수 있습니다. 이미 있는 파일과 폴더의 권한은 바꾸지 않으므로, 예전 설치는
`chmod -R go-rwx ~/.only-my-mem0ry`로 한 번 조이세요.

**여러 클라이언트를 동시에 실행할 수 있나요?** 네 — 모두 하나의 백엔드를 공유합니다
(Chroma에 쓰는 프로세스는 하나).

---

## 문제 해결

- **도구가 보이지 않거나 클라이언트가 연결되지 않음** → MCP 설정의 `command`/`args`
  경로가 이 저장소의 `.venv/bin/python3`와 `server/mem0_proxy.py`를 가리키는지
  확인하세요. 프록시는 stderr로 로그를 남기며 클라이언트의 MCP 로그에서 볼 수 있습니다.
- **백엔드가 시작 안 됨** → 에이전트 등록 확인:
  `launchctl print gui/$(id -u)/com.only-my-mem0ry.server`. `~/Library/Logs/only-my-mem0ry.log`를
  확인하세요. 수동 시작: `launchctl kickstart gui/$(id -u)/com.only-my-mem0ry.server`.
- **로그에 "refusing to start a second Chroma writer"가 보임** → 버그가 아니라 정상입니다.
  다른 백엔드가 이미 저장소의 단일 쓰기 잠금(`~/.only-my-mem0ry/chroma/.writer.lock`)을
  가지고 있습니다. 한 번에 하나의 백엔드만 쓸 수 있습니다. 이미 떠 있는 백엔드를 쓰거나,
  다른 백엔드를 시작하기 전에 먼저 멈추세요
  (`launchctl kill TERM gui/$(id -u)/com.only-my-mem0ry.server`). (정상 재시작 중에는 새
  백엔드가 기존 백엔드가 종료되는 동안 잠깐 재시도하므로, 백엔드가 실제로 아직 떠 있을 때만
  이 메시지가 지속됩니다.)
- **답에 파일을 "cannot be read … nothing was changed"라고 나옴** → `memory_meta.json`이나
  `projects.json`이 깨졌거나 읽을 권한이 없습니다. 서버는 이런 파일을 덮어쓰지 않습니다.
  검색은 마지막 정상본으로 계속되고(정상본이 없으면 경고 한 줄이 붙음), 변경은 거부합니다.
  파일이나 권한을 고치거나 백업을 되돌려 놓으면 재시작 없이 돌아옵니다. 옆에
  `memory_meta.json.journal`이 있으면 중간에 끊긴 변경이며 서버가 마무리하므로 그대로 두세요.
- **첫 쓰기가 느림 / 인터넷 필요** → 임베더는 한 번 다운로드합니다. 캐시된 뒤에는
  임베딩이 로컬에서 실행됩니다. 캐시가 온전하면 서버는 기본적으로 Hugging Face
  오프라인 모드를 쓰고 FastMCP 업데이트 확인도 꺼져 있습니다. 캐시된 모델이 적재되지
  않으면 온라인으로 바꾸지 않고, 모델을 다시 받는 명령을 안내하며 시작을 멈춥니다(그
  명령은 따로 실행). 엄격한 오프라인이 필요하면 시작 동작을 확인하고
  `HF_HUB_OFFLINE=1`을 사용하세요.
- **오래된 저장소에서 검색 결과가 어색함** → 코사인 거리 사용으로 바뀌기 이전에
  만들어진 저장소는 Chroma 기본 L2 거리를 씁니다. 백엔드를 멈춘 상태에서
  `.venv/bin/python server/migrate_cosine.py`를 실행해 코사인으로 전환하세요(임베딩을
  재사용하고, 먼저 백업합니다). 새 설치는 이미 코사인을 사용합니다.
- **지금 당장 RAM 확보** → 클라이언트를 닫으면 유휴 시간 뒤 종료됩니다. 바로 종료하려면
  `launchctl kill TERM gui/$(id -u)/com.only-my-mem0ry.server`를 실행하세요.
- **로그인한 동안에만 동작** — 부팅 데몬이 아니라 LaunchAgent(사용자별 GUI 세션)입니다.
- **로그:** `~/Library/Logs/only-my-mem0ry.log`.

---

## 제거

```bash
./uninstall.sh
```

먼저 MCP 클라이언트를 닫으세요. 스크립트는 launchd에서 백엔드와 예전 토글
에이전트의 등록 해제를 확인합니다. 확인 실패 시 오류로 종료하며 해당 plist를
보존합니다. 이미 제거한 경우 다시 실행해도 됩니다. 기억은 유지하고 서버 plist는
같은 폴더에 `.plist.saved`로 보관합니다. 재설치 시 현재 지정한 환경변수, 설치된
plist 또는 제거 때 보관한 설정, 기본값 순으로 적용합니다. 포트 변경 시 클라이언트
설정도 갱신하세요.

**영구 삭제**가 필요하면 먼저 백업한 뒤 `./uninstall.sh --purge`를 실행하고
`DELETE`를 입력하세요. 기본 저장소 `~/.only-my-mem0ry`의 인식된 데이터와 보관한
설정만 삭제합니다. 별도 경로, 사용 중인 저장소, 링크, 모르는 파일(내보내기 등)이
있으면 중단합니다. 중단 시 에이전트가 이미 제거됐을 수 있습니다.
지원하는 Chroma 스키마, 기본 컬렉션 하나, 앱 보조 DB가 모두 확인된 경우만 삭제합니다.
검증된 저장소를 전용 임시 폴더로 옮긴 뒤 삭제하므로 정리가 실패하면 출력된 폴더에서
남은 파일을 확인한 뒤 직접 정리하세요.
두 방식 모두 클라이언트 설정, 가상환경, 로그, 예전 앱, 별도 백업은 남깁니다.
클라이언트에서 `only-my-mem0ry` 항목만 직접 지우세요.

---

## 라이선스

MIT — [LICENSE](LICENSE) 참고. 다음을 기반으로 만들어졌습니다:
[mem0ai/mem0](https://github.com/mem0ai/mem0),
[FastMCP](https://github.com/jlowin/fastmcp),
[Chroma](https://github.com/chroma-core/chroma),
[sentence-transformers](https://github.com/UKPLab/sentence-transformers); 각
프로젝트는 자체 라이선스를 따릅니다.
