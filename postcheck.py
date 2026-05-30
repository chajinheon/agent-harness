#!/usr/bin/env python3
"""Antigravity Harness v4.0 — PostToolUse Hook (postcheck.py)

도구 실행 후 감사 로그(events.jsonl) 기록.

추가(계측): run_command/subagent 도구의 RAW 페이로드를 state/schema_capture.jsonl
에 최대 CAPTURE_MAX건 기록 — toolCallResult(returncode/status/error 위치)와
define_subagent 인자(모델 파라미터 유무)의 실제 스키마를 확인하기 위함.
스키마 확정 후 '검증-통과 게이트'와 '모델 배치'를 정확히 구현한다.

stdin may be either:
  {"toolCall": {"name": str, "args": dict}, "toolCallResult": {...}}
  {"tool": str, "arguments": dict, ...}
"""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
import sys
import re
sys.path.append(str(Path(__file__).parent))
import harness_util_v4

HARNESS_DIR = Path(__file__).parent


def _state_dir() -> Path:
    return Path(os.environ.get("AG_HARNESS_STATE", str(HARNESS_DIR / "state")))


EVENTS_LOG = _state_dir() / "events.jsonl"
CAPTURE_LOG = _state_dir() / "schema_capture.jsonl"
CAPTURE_MAX = 40
CAPTURE_TOOLS = {"run_command", "define_subagent", "invoke_subagent", "manage_subagents"}

WRITE_TOOLS = {"write_to_file", "replace_file_content", "multi_replace_file_content"}
EVIDENCE_TOOLS = {"view_file", "run_command", "grep_search"}


def _capture(tool_name: str, payload: dict):
    """run_command/subagent 도구의 raw 페이로드를 스키마 확인용으로 보존(상한 있음)."""
    try:
        if tool_name not in CAPTURE_TOOLS:
            return
        n = 0
        if CAPTURE_LOG.exists():
            with open(CAPTURE_LOG, encoding="utf-8") as f:
                n = sum(1 for _ in f)
        if n >= CAPTURE_MAX:
            return
        CAPTURE_LOG.parent.mkdir(parents=True, exist_ok=True)
        rec = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "tool": tool_name,
            "top_keys": sorted(payload.keys()) if isinstance(payload, dict) else [],
            "raw": json.dumps(payload, ensure_ascii=False)[:3500],
        }
        with open(CAPTURE_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def main():
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            sys.exit(0)
        payload = json.loads(raw)
        tool_call = payload.get("toolCall")
        if isinstance(tool_call, dict):
            tool_name = tool_call.get("name", "")
            tool_input = tool_call.get("args", {})
        else:
            tool_name = payload.get("tool", "")
            tool_input = payload.get("arguments", {})
        if not isinstance(tool_input, dict):
            tool_input = {}

        # 계측: 스키마 확인용 raw 보존
        _capture(tool_name, payload)

        is_write = tool_name in WRITE_TOOLS
        is_evidence = tool_name in EVIDENCE_TOOLS

        paths = []
        for key in ("AbsolutePath", "TargetFile", "SearchPath"):
            if key in tool_input and isinstance(tool_input[key], str):
                paths.append(tool_input[key])

        # ---- 하네스 v4.0 오케스트레이션 상태 관리 & events 확장 적재 시작 ----
        STATE_FILE = HARNESS_DIR / "state" / "session_state.json"
        goal_id = "default_goal"
        if STATE_FILE.exists():
            try:
                session_state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                goal_id = session_state.get("conversationId", "default_goal")
            except Exception:
                pass
                
        state = harness_util_v4.load_state(goal_id)
        
        subtask_id = None
        role_tag = "worker"
        # FIX-4: PostToolUse 페이로드에서 stepIdx 추출 (자기검증 차단용)
        current_step_idx = payload.get("stepIdx", None)
        
        # 1. 서브에이전트 스폰 감지
        if tool_name == "invoke_subagent":
            state["subagent_spawn_count"] = state.get("subagent_spawn_count", 0) + 1
            
            subagents_list = tool_input.get("Subagents", [])
            if isinstance(subagents_list, list) and subagents_list:
                first_sub = subagents_list[0]
                role_str = first_sub.get("Role", "").lower()
                prompt_str = first_sub.get("Prompt", "")
                
                # verifier / worker 구분
                if "verifier" in role_str or "검증" in role_str or "critic" in role_str:
                    role_tag = "verifier"
                else:
                    role_tag = "worker"
                    
                # FIX-4(1): subtask_id 추출 — 구조화 필드 우선, 정규식 fallback
                # 구조화: Role에 "subtask_id:T1" 패턴이 있으면 우선 사용
                struct_match = re.search(r"subtask_id[:\s]*(T\d+)", role_str + " " + prompt_str, re.IGNORECASE)
                if struct_match:
                    subtask_id = struct_match.group(1).upper()
                else:
                    # fallback: T1, T2 등 정규식 추출
                    id_match = re.search(r"\b(T\d+)\b", prompt_str + " " + role_str)
                    if id_match:
                        subtask_id = id_match.group(1)
                    
            if subtask_id:
                if subtask_id not in state["subtasks"]:
                    state["subtasks"][subtask_id] = {"status": "doing", "evidence": [], "verifier": None}
                
                # FIX-4(2): worker/verifier stepIdx 기록
                if role_tag == "worker":
                    state["subtasks"][subtask_id]["status"] = "doing"
                    state["subtasks"][subtask_id]["worker_step"] = current_step_idx
                elif role_tag == "verifier":
                    worker_step = state["subtasks"][subtask_id].get("worker_step")
                    # 자기검증 차단: 동일 stepIdx면 pass 불인정
                    if worker_step is not None and current_step_idx is not None and worker_step == current_step_idx:
                        # 같은 호출에서 worker+verifier → 자기검증으로 판정, pass 거부
                        state["subtasks"][subtask_id]["verifier"] = "rejected_self_verify"
                    else:
                        state["subtasks"][subtask_id]["verifier"] = "pass"
                        state["subtasks"][subtask_id]["verifier_step"] = current_step_idx
                        state["subtasks"][subtask_id]["status"] = "done"
                else:
                    state["subtasks"][subtask_id]["status"] = "doing"
                    
        # 2. 증거 아티팩트 파일 검출
        artifact_path = ""
        for p in paths:
            if p.endswith((".png", ".jpg", ".jpeg", ".txt", ".log", ".md", ".json")):
                artifact_path = p
                break
                
        if tool_name == "screenshot" or "screenshot" in tool_name:
            artifact_path = tool_input.get("ImageName", "") or "screenshot.png"
            is_evidence = True
            
        # 3. task.md 매칭을 통한 상태(evidence / verifier) 동기화
        # FIX-8: plan_path가 session_state에 없을 때 state 객체에서 직접 로드
        plan_path = ""
        if isinstance(session_state, dict):
            plan_path = session_state.get("plan_path", "")
        if not plan_path:
            plan_path = state.get("plan_path", "")
        
        if plan_path:
            plan_data = harness_util_v4.parse_task_md(plan_path)
            if plan_data and plan_data.get("subtasks"):
                for subtask in plan_data["subtasks"]:
                    s_id = subtask.get("id")
                    ev_art = subtask.get("evidence_artifact", "")
                    
                    # 증거 매칭
                    if ev_art and artifact_path and (ev_art in artifact_path or artifact_path in ev_art):
                        subtask_id = s_id
                        if subtask_id not in state["subtasks"]:
                            state["subtasks"][subtask_id] = {"status": "done", "evidence": [], "verifier": None}
                        if artifact_path not in state["subtasks"][subtask_id]["evidence"]:
                            state["subtasks"][subtask_id]["evidence"].append(artifact_path)
                        state["subtasks"][subtask_id]["status"] = "done"
                        
                    # 독립 검증자 매칭 — FIX-4: verifier 귀속은 위 스폰 감지에서 처리됨
                    # plan_data 기반 fallback은 제거 (스폰 시점에서만 판정)
                        
        try:
            harness_util_v4.save_state(goal_id, state)
        except Exception:
            pass
        # ---- 하네스 v4.0 오케스트레이션 상태 관리 & events 확장 적재 끝 ----

        EVENTS_LOG.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "tool": tool_name,
            "is_write": is_write,
            "is_evidence": is_evidence,
            "paths": paths[:3],
            # v4.0 확장 필드
            "role": role_tag,
            "subtask_id": subtask_id,
            "artifact_path": artifact_path,
            "tool_kind": tool_name,
        }
        with open(EVENTS_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

        print(json.dumps({"decision": "allow"}, ensure_ascii=False))
        sys.exit(0)
    except Exception:
        print(json.dumps({"decision": "allow", "comment": "postcheck hook error; fail-open"}, ensure_ascii=False))
        sys.exit(0)


if __name__ == "__main__":
    main()
