#!/usr/bin/env python3
"""Antigravity Harness v4.0 — PreInvocation Hook (preinvoke.py)

매 모델 호출 전 실행. 헌법 리마인더 + 스킬 강제 주입.

Antigravity 2.0 PreInvocation stdin:
  {"hookEventName": "PreInvocation", "conversationId": "...", "transcriptPath": "...", ...}

stdout:
  {"injectSteps": [{"ephemeralMessage": "..."}]}
"""

import json
import sys
import re
from datetime import datetime, timezone
from pathlib import Path
import sys
sys.path.append(str(Path(__file__).parent))
import harness_util_v4

HARNESS_DIR = Path(__file__).parent
AUDIT_LOG = HARNESS_DIR / "state" / "preinvoke_audit.jsonl"

ALWAYS_INJECT = (
    "📋 [ANTIGRAVITY HARNESS v4.0 — 헌법 리마인더]\n"
    "매 작업 시 준수 사항:\n"
    "• hedge 표현 금지: '아마', '것 같', '아닐까', 'probably', 'might be'\n"
    "• False Done 금지: 증거(view_file, test 결과, diff) 없이 '완료' 선언 금지\n"
    "• 세션 종료 시: ag-memory-commit + worklog-archivist 반드시 실행\n"
    "• 구현/빌드 전: brainstorming → writing-plans → 유저 승인 필수"
)

SKILL_TRIGGERS = [
    {
        "patterns": [r"implement|build|create|add feature|만들|구현|작업|개발|수정|fix|refactor"],
        "message": (
            "⚠️ [HARNESS — SKILL ENFORCEMENT]\n"
            "구현/빌드 작업 감지.\n"
            "MANDATORY: brainstorming 스킬 → writing-plans → 유저 승인 → executing-plans 순서 필수."
        ),
    },
    {
        "patterns": [r"lora|kohya|training|fine.?tun|학습|파인튜닝"],
        "message": (
            "⚠️ [HARNESS — SKILL ENFORCEMENT]\n"
            "LoRA/학습 작업 감지.\n"
            "MANDATORY: ag-character-lora-pipeline 스킬 먼저 읽기."
        ),
    },
    {
        "patterns": [r"image|photo|visual|그림|이미지|생성.*art|그려"],
        "message": (
            "⚠️ [HARNESS — SKILL ENFORCEMENT]\n"
            "이미지 생성 작업 감지.\n"
            "MANDATORY: ag-global-image-director 스킬 → 5-레이어 프롬프트. 일반 객체 → Unsplash CDN."
        ),
    },
    {
        "patterns": [r"kaoruko|waguri|saka.?mikami|와구리|카오루코|사카"],
        "message": (
            "⚠️ [HARNESS — SKILL ENFORCEMENT]\n"
            "카오루코/와구리 작업 감지.\n"
            "MANDATORY: ag-waguri-kaoruko-director → ag-saka-mikami-style-lock 순서."
        ),
    },
    {
        "patterns": [r"ui|layout|frontend|css|html|디자인|인터페이스"],
        "message": (
            "⚠️ [HARNESS — SKILL ENFORCEMENT]\n"
            "UI/프론트엔드 작업 감지.\n"
            "MANDATORY: ag-claude-editorial-design + modern-web-guidance 스킬 먼저."
        ),
    },
    {
        "patterns": [r"세특|탐구보고서|수행평가|소감문|논술"],
        "message": (
            "⚠️ [HARNESS — SKILL ENFORCEMENT]\n"
            "학술 글쓰기 작업 감지.\n"
            "MANDATORY: ag-academic-writing 스킬 읽기."
        ),
    },
    {
        "patterns": [r"deploy|ship|release|배포|프로덕션"],
        "message": (
            "⚠️ [HARNESS — SKILL ENFORCEMENT]\n"
            "배포 작업 감지.\n"
            "MANDATORY: writing-plans → 유저 승인 → executing-plans."
        ),
    },
    {
        "patterns": [r"research|compare|investigate|조사|비교|리서치|review|리뷰|검토|audit|감사"],
        "message": "⚠️ [HARNESS — FAN-OUT] 조사/비교/리뷰 감지 → ag-subagent-fanout 고려: read-only 서브에이전트 병렬 실행(start_subagent 기본 ON), 메인 컨텍스트 보존.",
    },
]


def _read_last_user_msg(transcript_path: str) -> str:
    try:
        p = Path(transcript_path)
        if not p.exists():
            return ""
        lines = p.read_text(encoding="utf-8").strip().splitlines()
        for line in reversed(lines):
            try:
                entry = json.loads(line)
                if entry.get("type") == "USER_INPUT" or entry.get("source") == "USER_EXPLICIT":
                    content = entry.get("content", "")
                    if isinstance(content, str) and content.strip():
                        return content[:800]
            except Exception:
                continue
    except Exception:
        pass
    return ""


def _find_triggers(user_msg: str) -> list:
    matched = []
    for trigger in SKILL_TRIGGERS:
        for pat in trigger["patterns"]:
            if re.search(pat, user_msg, re.IGNORECASE):
                matched.append(trigger)
                break
    return matched


def main():
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        transcript_path = payload.get("transcriptPath", "")
        user_msg = _read_last_user_msg(transcript_path)

        # 복잡도 판정 수행
        is_trivial = harness_util_v4.is_trivial_goal(user_msg) if user_msg else True

        matched = _find_triggers(user_msg) if user_msg else []

        parts = [ALWAYS_INJECT]
        for t in matched:
            parts.append(t["message"])

        # non-trivial 복잡한 작업 시 리마인더 및 라우팅 가이드 추가 주입
        if not is_trivial:
            orchestration_msg = (
                "⚠️ [HARNESS v4.0 — ORCHESTRATION ENFORCEMENT]\n"
                "이 작업은 복잡한 작업(non-trivial)으로 판정되었습니다.\n"
                "• task.md에 <!-- HARNESS:PLAN v4 --> 계획 블록을 가장 먼저 작성하십시오.\n"
                "• 2개 이상의 독립 서브태스크는 반드시 서브에이전트(role=worker)로 병렬 위임하십시오.\n"
                "• needs_verification 서브태스크는 반드시 독립 검증자(role=verifier)를 스폰하여 통과(verifier=pass)시켜야 합니다.\n"
                "\n"
                "🎯 [추론 레벨 & 모델 라우팅 권장 가이드]\n"
                "• Planner/Orchestrator: Gemini 3.1 Pro (thinking_level: high)\n"
                "• Worker (기계적 코딩/구현): Gemini 3.5 Flash (thinking_level: low/medium)\n"
                "• Verifier (독립 검증): Claude Sonnet 4.6 교차모델 권장 (thinking_level: high)\n"
                "  ⚠️ define_subagent에 model 파라미터 없음 — system_prompt에 역할 명시 필수\n"
                "  ⚠️ 동일인스턴스 자기검증 금지: worker와 다른 invoke_subagent 호출에서 verifier 스폰할 것"
            )
            parts.append(orchestration_msg)

        inject_msg = "\n\n---\n\n".join(parts)

        # STATE_FILE 경로 및 상태 업데이트
        STATE_FILE = HARNESS_DIR / "state" / "session_state.json"
        goal_id = payload.get("conversationId", "default_goal")
        
        session_state = {}
        if STATE_FILE.exists():
            try:
                session_state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        session_state["conversationId"] = goal_id
        session_state["complexity"] = "trivial" if is_trivial else "non-trivial"
        
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        try:
            STATE_FILE.write_text(json.dumps(session_state, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
            
        # state/<goal_id>.json 상태 갱신
        try:
            state = harness_util_v4.load_state(goal_id)
            state["complexity"] = "trivial" if is_trivial else "non-trivial"
            harness_util_v4.save_state(goal_id, state)
        except Exception:
            pass

        # Audit
        AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "matched": len(matched),
        }
        with open(AUDIT_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

        print(json.dumps({"injectSteps": [{"ephemeralMessage": inject_msg}]}, ensure_ascii=False))
        sys.exit(0)

    except Exception as e:
        # 실패해도 항상 기본 리마인더는 주입
        try:
            print(json.dumps({"injectSteps": [{"ephemeralMessage": ALWAYS_INJECT}]}, ensure_ascii=False))
        except Exception:
            pass
        sys.exit(0)


if __name__ == "__main__":
    main()
