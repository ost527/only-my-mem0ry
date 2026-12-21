#!/usr/bin/env python3
"""Build English and Korean transcripts from a completed evidence manifest."""
import argparse
import json
from pathlib import Path

PHASE_TITLES = {
    "control": ("1. Empty-store control", "1. 빈 저장소 대조군"),
    "write": ("2. Client A writes the decision", "2. 클라이언트 A가 결정을 저장"),
    "read": ("3. Fresh Client B recalls and applies it", "3. 새 클라이언트 B가 회상하고 적용"),
}


def code_block(text: str, lang: str = "text") -> list[str]:
    return [f"```{lang}", text.rstrip(), "```", ""]


def event_section(ev: dict) -> list[str]:
    lines = [f"#### MCP `{ev['tool']}`", "", "Input", ""]
    lines += code_block(json.dumps(ev.get("input") or {}, ensure_ascii=False, indent=2), "json")
    lines += ["Output", ""]
    lines += code_block(str(ev.get("error") or ev.get("output") or ""), "text")
    return lines


def transcript(evidence: dict, lang: str) -> str:
    ko = lang == "ko"
    versions = evidence["versions"]
    writer = evidence["clients"]["writer"]
    reader = evidence["clients"]["reader"]
    if ko:
        lines = [
            "# only-my-mem0ry v2 — 두 AI 클라이언트 메모리 인수인계 대화록",
            "",
            "이 문서는 무음 터미널 영상의 접근성 대화록입니다. 화면은 두 클라이언트의 실제 JSON 이벤트 스트림을 정규화한 것이며, 이 문서는 같은 `evidence.json`에서 생성했습니다. 모델 대기 시간만 영상에서 압축했고 사건 순서와 내용은 바꾸지 않았습니다.",
            "",
            "## 사용된 실제 클라이언트",
            "",
            f"- Client A(쓰기): Codex CLI `{versions['codex_cli']}`, 모델 `{writer['model']}`",
            f"- Client B(대조군·회상): Gemini CLI `{versions['gemini_cli']}`, 모델 `{reader['model']}`",
            f"- 서버 스냅샷: `{evidence['server_snapshot']}`; 실제 `server/mem0_mcp_server.py`와 stdio `server/mem0_proxy.py`",
            "",
            "## 격리와 대조군",
            "",
            "- 메모리 서버는 비어 있는 일회용 저장소로만 시작했고 개인 라이브 저장소는 사용하지 않았습니다.",
            "- Client B는 control과 read에 서로 다른 새 홈/세션을 사용했고, 로컬 파일·셸·웹 도구는 정책으로 차단했으며 MCP 읽기 도구만 허용했습니다.",
            "- 첫 번째 빈 저장소 control에서는 정답이 없음을 확인했으므로, 뒤의 정답은 추측이 아니라 같은 MCP 저장소에서 온 것입니다.",
            "",
            "## 실행별 가상의 결정",
            "",
        ]
        lines += code_block(evidence["decision"], "text")
        lines += [
            f"- rollout token: `{evidence['token']}`",
            f"- feature flag: `{evidence['flag']}`",
            f"- memory id: `{evidence['memory_id']}`",
            "",
            "## 단계별 기록",
            "",
        ]
    else:
        lines = [
            "# only-my-mem0ry v2 — two-AI memory handoff transcript",
            "",
            "This is the accessibility transcript for a silent terminal video. The screen is normalized from the two clients' real JSON event streams, and this document is generated from the same `evidence.json`. Only model waiting time is compressed in playback; event order and content are not changed.",
            "",
            "## Real clients used",
            "",
            f"- Client A (writer): Codex CLI `{versions['codex_cli']}`, model `{writer['model']}`",
            f"- Client B (control and reader): Gemini CLI `{versions['gemini_cli']}`, model `{reader['model']}`",
            f"- Server snapshot: `{evidence['server_snapshot']}`; real `server/mem0_mcp_server.py` plus stdio `server/mem0_proxy.py`",
            "",
            "## Isolation and control",
            "",
            "- The memory server started against an empty disposable store; the live personal store was not used.",
            "- Client B used separate fresh homes/sessions for control and read. Local file, shell and web tools were policy-denied, with read-only MCP memory tools allowed.",
            "- The first empty-store control establishes that the later answer is not a guess: it came through the shared isolated MCP store.",
            "",
            "## Run-specific fictional decision",
            "",
        ]
        lines += code_block(evidence["decision"], "text")
        lines += [
            f"- rollout token: `{evidence['token']}`",
            f"- feature flag: `{evidence['flag']}`",
            f"- memory id: `{evidence['memory_id']}`",
            "",
            "## Phase-by-phase record",
            "",
        ]

    for phase in ("control", "write", "read"):
        item = evidence["phases"][phase]
        title = PHASE_TITLES[phase][1 if ko else 0]
        lines += [f"### {title}", ""]
        if ko:
            lines += [
                f"클라이언트 `{item['client']}`, 모델 `{item['model']}`, 종료 코드 `{item['returncode']}`, 소요 `{item['elapsed_seconds']}`초",
                "",
                "프롬프트",
                "",
            ]
        else:
            lines += [
                f"Client `{item['client']}`, model `{item['model']}`, exit code `{item['returncode']}`, elapsed `{item['elapsed_seconds']}` seconds",
                "",
                "Prompt",
                "",
            ]
        lines += code_block(evidence["prompts"][phase], "text")
        for ev in item["mcp_events"]:
            lines += event_section(ev)
        lines += ["최종 응답" if ko else "Final response", ""]
        lines += code_block(item["final_text"], "text")

    if ko:
        lines += [
            "## 검증 결과",
            "",
            "러너는 다음을 자동으로 검증했습니다. control은 MCP가 비어 있음을 확인하고 run token/flag를 말하지 않았습니다. writer는 `add_memory` 완료 결과에 token과 flag가 있는지 확인했습니다. reader의 MCP 출력과 최종 한국어 응답에는 정확한 token, flag, memory id가 모두 있었습니다.",
            "",
            "## 원본 스트림 해시",
            "",
        ]
    else:
        lines += [
            "## Validation result",
            "",
            "The runner automatically verified that the control observed an empty store and did not say the run token/flag; the writer completed `add_memory` with the token and flag in the stored output; and the reader's MCP output plus final Korean answer contained the exact token, flag and memory id.",
            "",
            "## Raw stream hashes",
            "",
        ]
    for name, meta in sorted(evidence.get("files", {}).items()):
        lines.append(f"- `{name}` — SHA-256 `{meta['sha256']}`, {meta['bytes']} bytes")
    lines += [
        "",
        "Raw event streams are evidence artifacts rather than publication assets; they may contain disposable client session identifiers. The published video and transcript omit account identifiers, personal paths and credentials." if not ko else
        "원본 이벤트 스트림은 공개용이 아니라 검증 아티팩트이며 일회용 클라이언트 세션 식별자를 포함할 수 있습니다. 공개 영상과 대화록에는 계정 식별자, 개인 경로, 자격 증명을 넣지 않았습니다.",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--out-en", type=Path, required=True)
    parser.add_argument("--out-ko", type=Path, required=True)
    args = parser.parse_args()
    evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
    args.out_en.parent.mkdir(parents=True, exist_ok=True)
    args.out_ko.parent.mkdir(parents=True, exist_ok=True)
    args.out_en.write_text(transcript(evidence, "en"), encoding="utf-8")
    args.out_ko.write_text(transcript(evidence, "ko"), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
