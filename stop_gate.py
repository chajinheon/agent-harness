#!/usr/bin/env python3
"""Antigravity Harness v4.0 — Stop Hook (stop_gate.py)

에이전트 실행 루프 종료(`finish`) 시 발화. "빨리 끝내고 검증 안 함"을 막는
Definition-of-Done(DoD) 지속 게이트.

핵심 3-상태 로직:
  1) 활성 플랜(task.md)이 있고 미완료 태스크가 남음   → DENY(계속 진행 지시)
  2) 모든 태스크 완료 표시됐으나 증거 이벤트 0       → DENY(검증 후 종료)
  3) 진짜 블로커(질문/막힘) 또는 무진전 N회          → ALLOW(블로커 보고)
  플랜이 없으면: '파일변경 + 완료선언 + 증거0' = false-done 만 DENY.

설계 메모:
- 활성 task.md는 events.jsonl 최근 write 경로에서 자동 발견(핸드셰이크 불필요,
  harness/ 자기보호와 충돌 없음).
- 검증은 자기보고가 아니라 postcheck가 기록한 is_evidence 이벤트로 판정.
- hedge 단어 하드 DENY는 제거 — 69줄 헌법은 "I'm not certain"을 허용하며,
  hedge 금지는 모델을 거짓 확신으로 밀어붙여 슬롭을 악화시킴.
- 모든 예외는 fail-open(ALLOW). 안전 게이트는 preflight가 담당.

stdin: { "transcriptPath": str } 또는 { "responseText": str }
"""

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
import sys
sys.path.append(str(Path(__file__).parent))
import harness_util_v4

HARNESS_DIR = Path(__file__).parent


def _state_dir() -> Path:
    # 테스트용 오버라이드 가능(프로덕션 기본값 불변).
    return Path(os.environ.get("AG_HARNESS_STATE", str(HARNESS_DIR / "state")))


EVENTS_LOG = _state_dir() / "events.jsonl"
AUDIT_LOG = _state_dir() / "audit.jsonl"
PROGRESS_FILE = _state_dir() / "progress.json"

COMPLETION_CLAIMS = [
    "완료됐", "완성됐", "완료되었", "완성되었", "다 됐", "다됐", "끝났", "완료했",
    "completed", "finished", "all done", "done.", "is done", "works now",
]
ASK_TOOLS = {"ask_question", "ask_user", "ask_followup_question"}
BLOCKER_MARKERS = [
    "블로커", "막혔", "막힘", "승인 필요", "승인이 필요", "권한이 필요",
    "blocked", "blocker", "need approval", "needs approval", "cannot proceed",
    "확인이 필요", "어떤 걸 원", "어느 쪽",
]
STUCK_LIMIT = 3            # 같은 미완료 수가 N회 연속이면 무진전 → 풀어줌
MEMORY_COMMIT_THRESHOLD = 2


# ----------------------------- 입력 파싱 -----------------------------
def _read_last_model_response(transcript_path: str) -> str:
    try:
        p = Path(transcript_path)
        if not p.exists():
            return ""
        lines = p.read_text(encoding="utf-8").strip().splitlines()
        for line in reversed(lines):
            try:
                entry = json.loads(line)
                if entry.get("source") == "MODEL" or entry.get("type") in ("PLANNER_RESPONSE", "MODEL_RESPONSE"):
                    content = entry.get("content", "")
                    if isinstance(content, str) and len(content) > 20:
                        return content[:3000]
            except Exception:
                continue
    except Exception:
        pass
    return ""


# ----------------------------- 이벤트 집계 -----------------------------
def _last_stop_ts() -> str:
    if not AUDIT_LOG.exists():
        return ""
    latest = ""
    try:
        with open(AUDIT_LOG, encoding="utf-8") as f:
            for line in f:
                try:
                    entry = json.loads(line.strip())
                    if entry.get("tool") == "stop_gate" and entry.get("ts"):
                        latest = entry["ts"]
                except Exception:
                    pass
    except Exception:
        pass
    return latest


def _events_since_last_stop() -> dict:
    """이번 세션(직전 stop 이후) 이벤트 요약: writes, evidence, paths, last_tool."""
    summary = {"writes": 0, "evidence": 0, "reviews": 0, "paths": [], "last_tool": ""}
    if not EVENTS_LOG.exists():
        return summary
    last_stop = _last_stop_ts()
    try:
        with open(EVENTS_LOG, encoding="utf-8") as f:
            rows = f.read().strip().splitlines()
        # 직전 stop 기록이 없으면(최초 1회) 폭주 방지를 위해 꼬리만 본다.
        if not last_stop:
            rows = rows[-80:]
        for line in rows:
            try:
                e = json.loads(line)
            except Exception:
                continue
            if last_stop and e.get("ts", "") <= last_stop:
                continue
            if e.get("is_write"):
                summary["writes"] += 1
            if e.get("is_evidence"):
                summary["evidence"] += 1
            if e.get("tool") == "invoke_subagent":
                summary["reviews"] += 1
            for p in (e.get("paths") or []):
                if isinstance(p, str):
                    summary["paths"].append(p)
            if e.get("tool"):
                summary["last_tool"] = e["tool"]
    except Exception:
        pass
    return summary


# ----------------------------- 플랜 발견/파싱 -----------------------------
def _discover_task_md(paths: list) -> str:
    """events 경로에서 활성 docs/plans/task.md 를 자동 발견(최근 우선)."""
    for p in reversed(paths):
        norm = p.replace("\\", "/")
        if norm.endswith("/docs/plans/task.md") or norm.endswith("docs/plans/task.md"):
            if Path(p).exists():
                return p
    # 차선: 최근 write 경로의 프로젝트 루트에서 task.md 추정
    for p in reversed(paths):
        try:
            parts = Path(p).resolve().parts
            for i in range(len(parts), 0, -1):
                cand = Path(*parts[:i]) / "docs" / "plans" / "task.md"
                if cand.exists():
                    return str(cand)
        except Exception:
            continue
    return ""


def _parse_task_status(task_md: str) -> tuple:
    """(open_count, total) — not_started/in_progress = open, completed = done."""
    try:
        text = Path(task_md).read_text(encoding="utf-8").lower()
    except Exception:
        return (0, 0)
    not_started = len(re.findall(r"not_started|not started|\[ \]|todo\b", text))
    in_progress = len(re.findall(r"in_progress|in progress|\[~\]|\[-\]", text))
    completed = len(re.findall(r"\[x\]|\bcompleted\b", text))  # \bdone\b 제외: "Definition of Done" 오카운트 방지
    open_count = not_started + in_progress
    total = open_count + completed
    return (open_count, total)


def _has_unresolved_failure(task_md: str) -> bool:
    """task.md에 미해결 실패 마커(❌ / FAILED)가 있으면 True — PASS/FAIL 컨벤션 (b)."""
    try:
        text = Path(task_md).read_text(encoding="utf-8")
    except Exception:
        return False
    return ("❌" in text) or bool(re.search(r"\bFAILED\b", text))


# ----------------------------- no-progress 가드 -----------------------------
def _progress_guard(task_md: str, open_count: int) -> bool:
    """미완료 수가 STUCK_LIMIT회 연속 안 줄면 True(무진전 → 풀어줌)."""
    data = {}
    if PROGRESS_FILE.exists():
        try:
            data = json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    prev = data.get(task_md, {})
    prev_open = prev.get("open", -1)
    stuck = prev.get("stuck", 0)
    if prev_open == -1 or open_count < prev_open:
        stuck = 0                      # 진전 있음
    elif open_count == prev_open:
        stuck += 1                     # 무진전
    data[task_md] = {"open": open_count, "stuck": stuck}
    try:
        PROGRESS_FILE.parent.mkdir(parents=True, exist_ok=True)
        PROGRESS_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return stuck >= STUCK_LIMIT


def _reset_progress(task_md: str):
    if not PROGRESS_FILE.exists():
        return
    try:
        data = json.loads(PROGRESS_FILE.read_text(encoding="utf-8"))
        if task_md in data:
            del data[task_md]
            PROGRESS_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


# ----------------------------- 판정 보조 -----------------------------
def _has_completion_claim(response: str) -> bool:
    low = response.lower()
    return any(c.lower() in low for c in COMPLETION_CLAIMS)


def _is_question_or_blocker(response: str, last_tool: str) -> bool:
    if last_tool in ASK_TOOLS:
        return True
    low = response.lower()
    if any(m.lower() in low for m in BLOCKER_MARKERS):
        return True
    # 사용자에게 묻는 물음표로 끝나는 짧은 마무리
    if response.strip().endswith("?") and len(response.strip()) < 600:
        return True
    return False


# ----------------------------- 로깅/출력 -----------------------------
def _log(decision: str, reason: str):
    try:
        AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
        entry = {"ts": datetime.now(timezone.utc).isoformat(), "tool": "stop_gate",
                 "decision": decision, "reason": reason}
        with open(AUDIT_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _deny(reason: str):
    _log("DENY", reason)
    print(json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False))
    print(f"[HARNESS STOP BLOCK] {reason}", file=sys.stderr)
    sys.exit(2)


def _allow(reason: str, inject: str = ""):
    _log("ALLOW", reason)
    out = {"decision": "allow"}
    if inject:
        out["injectSteps"] = [{"ephemeralMessage": inject}]
    print(json.dumps(out, ensure_ascii=False))
    sys.exit(0)


# ----------------------------- 메인 -----------------------------
def main():
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        transcript_path = payload.get("transcriptPath", "")
        response = payload.get("responseText", "")
        if not isinstance(response, str) or not response.strip():
            response = _read_last_model_response(transcript_path)

        ev = _events_since_last_stop()
        writes, evidence, reviews = ev["writes"], ev["evidence"], ev["reviews"]
        task_md = _discover_task_md(ev["paths"])

        # STATE_FILE 및 goal_id 로드
        STATE_FILE = HARNESS_DIR / "state" / "session_state.json"
        goal_id = "default_goal"
        if STATE_FILE.exists():
            try:
                session_state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                goal_id = session_state.get("conversationId", "default_goal")
            except Exception:
                pass

        state = harness_util_v4.load_state(goal_id)

        # ── 활성 플랜이 있을 때: DoD 지속 게이트 ──────────────────────
        if task_md:
            # plans 데이터 파싱
            plan_data = harness_util_v4.parse_task_md(task_md)
            force_finish = plan_data.get("force_finish", False) if plan_data else False

            # (b) PASS/FAIL 컨벤션: 미해결 실패 마커(❌/FAILED)가 있으면 완료 불가
            if _has_unresolved_failure(task_md):
                _deny(
                    f"DoD FAILURE: {task_md} 에 미해결 실패 마커(❌/FAILED)가 있다. "
                    "원인을 고치고 검증을 다시 통과(✅)시킨 뒤 종료하라."
                )

            # 신규 오케스트레이션 게이트 (B, C) 검증 - force_finish: true 면 우회
            if not force_finish:
                # ── Gate B (강제 팬아웃) ──────────────────
                # 완료된 태스크 ID 모음
                done_tasks = set()
                for subtask_id, info in state.get("subtasks", {}).items():
                    if info.get("status") == "done":
                        done_tasks.add(subtask_id)
                        
                # 미완료 상태에서 의존성이 해소된 즉시 병렬 가능 태스크 수집
                ready_tasks = []
                for subtask in plan_data.get("subtasks", []):
                    s_id = subtask.get("id")
                    s_deps = subtask.get("deps", [])
                    
                    if s_id not in done_tasks:
                        if all(dep in done_tasks for dep in s_deps):
                            ready_tasks.append(s_id)
                            
                # 즉시 병렬 가능 집합 크기 >= 2인데 subagent_spawn_count == 0 이면 차단
                if len(ready_tasks) >= 2 and state.get("subagent_spawn_count", 0) == 0:
                    if not _is_question_or_blocker(response, ev["last_tool"]):
                        _deny(f"Gate B 팬아웃 강제: goal에 즉시 병렬 실행 가능한 독립 서브태스크 {len(ready_tasks)}개({', '.join(ready_tasks)})가 있으나 인라인으로 처리함. 지금 이들을 각각 서브에이전트(role=worker)로 스폰하십시오.")

                # ── Gate C (독립 검증 + 아티팩트 강제) ──────────────────
                for subtask in plan_data.get("subtasks", []):
                    s_id = subtask.get("id")
                    needs_verify = subtask.get("needs_verification", False)
                    req_art = subtask.get("requires_artifact", False)
                    ev_art = subtask.get("evidence_artifact", "")
                    
                    sub_state = state.get("subtasks", {}).get(s_id, {})
                    
                    if needs_verify:
                        if sub_state.get("verifier") != "pass":
                            if not _is_question_or_blocker(response, ev["last_tool"]):
                                _deny(f"Gate C 검증 누락: 서브태스크 {s_id}는 독립 검증(needs_verification=true)이 필수이나 검증 통과(verifier=pass) 기록이 없습니다. 다른 에이전트(role=verifier)를 스폰하여 검증을 요청하십시오.")
                                
                    if req_art and ev_art:
                        resolved_art_path = Path(ev_art)
                        if not resolved_art_path.is_absolute():
                            resolved_art_path = Path(task_md).parent.parent.parent / ev_art
                        
                        exists = resolved_art_path.exists()
                        in_state = ev_art in sub_state.get("evidence", []) or any(ev_art in x for x in sub_state.get("evidence", []))
                        
                        if not (exists and in_state):
                            if not _is_question_or_blocker(response, ev["last_tool"]):
                                _deny(f"Gate C 아티팩트 강제: 서브태스크 {s_id}는 실제 증거 아티팩트 생성({ev_art})이 필수이나 디스크에 존재하지 않거나 기록이 없습니다. 실제 아티팩트를 생성하십시오.")

            # ── Gate D (DoD 강제 & 조기종료 차단) ──────────────────
            # task.md 및 런타임 상태를 통합하여 미완료 태스크 검출
            not_done_subtasks = []
            for subtask in plan_data.get("subtasks", []):
                s_id = subtask.get("id")
                s_state = state.get("subtasks", {}).get(s_id, {})
                if s_state.get("status") != "done":
                    not_done_subtasks.append(subtask)

            open_count = len(not_done_subtasks)
            total = len(plan_data.get("subtasks", []))

            if not force_finish and open_count > 0:
                first_unfinished = not_done_subtasks[0]
                f_id = first_unfinished.get("id")
                f_desc = first_unfinished.get("desc")

                # 진짜 블로커/질문이면 허용
                if _is_question_or_blocker(response, ev["last_tool"]):
                    _allow(f"DoD incomplete({open_count}/{total}) but legit blocker/question → release")
                # 무진전 N회면 허용
                if _progress_guard(task_md, open_count):
                    _allow(
                        f"DoD incomplete({open_count}/{total}) but no progress x{STUCK_LIMIT} → release",
                        inject=(f"⛔ [HARNESS] {open_count}개 태스크가 {STUCK_LIMIT}회 연속 진전 없음. "
                                "무한 반복 대신 무엇이 막혔는지 정확히 보고하고 진헌에게 결정 요청."),
                    )
                # 종료 불가 → 미완료 태스크 지목하며 차단
                _deny(
                    f"DoD INCOMPLETE: 미완료 태스크 {f_id}({f_desc})가 존재합니다. "
                    f"종료 불가 — 지금 {f_id}를 완료하고 증거(테스트 로그/스크린샷)를 남겨주십시오. "
                    f"전체 {total}개 중 {total - open_count}개 완료."
                )
            elif force_finish and open_count > 0:
                # force_finish 면 미완료가 있어도 통과
                pass
            else:
                # 모든 태스크 완료 표시 → 증거 요구
                if writes > 0 and evidence == 0:
                    _deny(
                        "DoD: 모든 태스크가 완료로 표시됐으나 이번 세션 증거 이벤트(view_file/run_command/test) 0건. "
                        "실제 검증을 실행하고 결과를 확인한 뒤 종료하라."
                    )
                # (a) 리뷰-패스: 빌드를 한 번도 비판받지 않고 끝낼 수 없음
                if writes > 0 and reviews == 0:
                    _deny(
                        "DoD REVIEW: 완료 선언 전, 비판 리뷰 서브에이전트(invoke_subagent)를 최소 1회 실행해 "
                        "스펙 누락·버그·슬롭을 잡아라(ag-subagent-fanout). 지적된 문제는 고친 뒤 종료."
                    )
                _reset_progress(task_md)

        # ── 플랜이 없을 때: false-done 기본 방어 ─────────────────────
        else:
            if writes > 0 and evidence == 0 and _has_completion_claim(response):
                _deny(
                    "FALSE-DONE: 파일을 변경하고 '완료'를 선언했으나 증거 이벤트 0건. "
                    "view_file/test/diff 로 실제 동작을 확인한 뒤 다시 보고하라."
                )

        # ── memory-commit 권고(기존 동작 유지) ──────────────────────
        if writes >= MEMORY_COMMIT_THRESHOLD:
            _allow(
                f"stop_gate passed (writes={writes}, evidence={evidence})",
                inject=(f"📝 [HARNESS REMINDER] {writes}개 파일 변경 감지.\n"
                        "MANDATORY:\n1. ag-memory-commit 스킬 실행\n2. worklog-archivist 스킬 실행"),
            )
        _allow(f"stop_gate passed (writes={writes}, evidence={evidence})")

    except SystemExit:
        raise
    except Exception as e:
        try:
            _log("ERROR", str(e))
        except Exception:
            pass
        print(json.dumps({"decision": "deny", "reason": "stop_gate internal error; fail-closed(§0.5). 의도적 종료는 task.md force_finish:true."}, ensure_ascii=False))
        sys.exit(2)


if __name__ == "__main__":
    main()
