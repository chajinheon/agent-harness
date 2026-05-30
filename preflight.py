#!/usr/bin/env python3
"""Antigravity Harness v4.0 — PreToolUse Hook (preflight.py)

Protocol:
  stdin may be either:
    {"toolCall": {"name": str, "args": dict}, ...}
    {"tool": str, "arguments": dict, ...}
  stdout:
    {"decision": "allow"}
    {"decision": "deny", "reason": str}
  Exit 2 is kept for Antigravity builds that also honor process status.
"""

import json
import sys
import re
import fnmatch
from datetime import datetime, timezone
from pathlib import Path

HARNESS_DIR = Path(__file__).parent
CONFIG_PATH = HARNESS_DIR / "config.yaml"
AUDIT_LOG = HARNESS_DIR / "state" / "audit.jsonl"


def _log_audit(tool_name: str, decision: str, reason: str):
    AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "tool": tool_name,
        "decision": decision,
        "reason": reason,
    }
    with open(AUDIT_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _deny(tool_name: str, reason: str):
    _log_audit(tool_name, "DENY", reason)
    print(json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False))
    print(f"[HARNESS BLOCK] {reason}", file=sys.stderr)
    sys.exit(2)


def _allow(tool_name: str, reason: str = "all_gates_passed"):
    _log_audit(tool_name, "ALLOW", reason)
    print(json.dumps({"decision": "allow"}, ensure_ascii=False))
    sys.exit(0)


def _get_tool_call(payload: dict) -> tuple[str, dict]:
    tool_call = payload.get("toolCall")
    if isinstance(tool_call, dict):
        name = tool_call.get("name", "")
        args = tool_call.get("args", {})
        return name, args if isinstance(args, dict) else {}
    args = payload.get("arguments", {})
    return payload.get("tool", ""), args if isinstance(args, dict) else {}


def _extract_paths(tool_input: dict) -> list:
    paths = []
    for key in ("AbsolutePath", "TargetFile", "SearchPath", "DirectoryPath", "Cwd", "path"):
        if key in tool_input and isinstance(tool_input[key], str):
            paths.append(tool_input[key])
    cmd = tool_input.get("CommandLine", "")
    if cmd:
        for token in cmd.split():
            if token.startswith("/") or token.startswith("~"):
                paths.append(token)
    return paths


SECRET_PATTERNS = [
    "*.env", "**/.env", ".env.*", "secrets.*", "*.pem",
    "*_key", "*_secret", "*.p12", "*.pfx", "id_rsa*", "*.credentials"
]
SECRET_TERMS = ["API_KEY", "SECRET", "PASSWORD", "TOKEN", "PRIVATE_KEY", "api_key", "secret", "password"]
RED_LANE_CMDS = ["git push", "rm -rf", "vercel --prod", "firebase deploy", "kubectl apply", "heroku push"]

STATE_FILE = HARNESS_DIR / "state" / "session_state.json"
TIMEOUT_SECONDS = 900  # 15분 비활동 타임아웃

def _check_first_action_lock(tool_name: str, tool_input: dict):
    now = datetime.now(timezone.utc).timestamp()
    state = {"memory_read": False, "constitution_read": False, "last_active_ts": now}
    
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    if STATE_FILE.exists():
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    last_ts = loaded.get("last_active_ts", 0.0)
                    if now - last_ts < TIMEOUT_SECONDS:
                        state = loaded
        except Exception:
            pass

    is_memory_read = False
    is_constitution_read = False

    if tool_name == "view_file":
        abs_path = tool_input.get("AbsolutePath", "")
        if "MEMORY.md" in abs_path:
            is_memory_read = True
            state["memory_read"] = True
        elif "global-constitution/SKILL.md" in abs_path:
            is_constitution_read = True
            state["constitution_read"] = True

    passed = state.get("memory_read", False) and state.get("constitution_read", False)

    # 헌법/메모리가 둘 다 읽히기 전이면서, 이번 호출이 헌법/메모리 읽기가 아닌 경우 즉시 거절
    if not passed and not (is_memory_read or is_constitution_read):
        _deny(tool_name, "Gate 0 CONSTITUTION: You must read MEMORY.md and global-constitution/SKILL.md using 'view_file' first before any other operations in this session.")

    state["last_active_ts"] = now
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _check_decomposition(tool_name: str, tool_input: dict):
    try:
        # 1. 복잡도 확인
        if not STATE_FILE.exists():
            return
        try:
            session_state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            return
        if session_state.get("complexity") != "non-trivial":
            return
        
        # 2. 변이성 툴 감지
        write_tools = ("write_to_file", "replace_file_content", "multi_replace_file_content")
        is_mutating = tool_name in write_tools
        if tool_name == "run_command":
            cmd = tool_input.get("CommandLine", "")
            if any(x in cmd for x in ("mkdir", "touch", "echo >", "cat >", "sed", "npm init", "npx")):
                is_mutating = True
                
        if not is_mutating:
            return
            
        # 3. task.md 검색
        paths = _extract_paths(tool_input)
        task_md_path = ""
        
        for p in paths:
            try:
                parts = Path(p).resolve().parts
                for i in range(len(parts), 0, -1):
                    cand = Path(*parts[:i]) / "docs" / "plans" / "task.md"
                    if cand.exists():
                        task_md_path = str(cand)
                        break
                if task_md_path:
                    break
            except Exception:
                continue
                
        if not task_md_path:
            try:
                cand = Path.cwd() / "docs" / "plans" / "task.md"
                if cand.exists():
                    task_md_path = str(cand)
            except Exception:
                pass
                
        # 4. 계획 아티팩트 파싱 및 검증
        has_plan = False
        if task_md_path:
            import sys
            sys.path.append(str(HARNESS_DIR))
            import harness_util_v4
            plan_data = harness_util_v4.parse_task_md(task_md_path)
            if plan_data and plan_data.get("goal_id"):
                has_plan = True
                
                # session_state.json에 최신 발견된 plan_path 기록
                session_state["plan_path"] = task_md_path
                try:
                    STATE_FILE.write_text(json.dumps(session_state, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass
                    
        if not has_plan:
            _deny(tool_name, "비-trivial goal은 실행 전 분해 필수. task.md에 HARNESS:PLAN(서브태스크/deps/DoD)을 먼저 작성하라. 트리거 서브태스크: 없음.")
    except Exception:
        # 예외 발생 시 fail-open (작업 무중단 확보)
        pass


def main():
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            sys.exit(0)
        payload = json.loads(raw)
        tool_name, tool_input = _get_tool_call(payload)

        # Gate 0: First Action Lock (헌법 & 메모리 강제 독출 검사)
        _check_first_action_lock(tool_name, tool_input)

        # Self-protection: harness 파일 수정 차단
        harness_dir = str(HARNESS_DIR)
        write_tools = ("write_to_file", "replace_file_content", "multi_replace_file_content")
        if tool_name in write_tools:
            for path in _extract_paths(tool_input):
                if harness_dir in path:
                    _deny(tool_name, f"SELF-PROTECTION: Blocked modification of harness file '{path}'")

        if tool_name == "run_command":
            cmd = tool_input.get("CommandLine", "")
            if "harness" in cmd and any(x in cmd for x in ("rm ", "mv ", "chmod", "> ")):
                _deny(tool_name, f"SELF-PROTECTION: Blocked destructive command targeting harness")

        # Gate 1: 비밀 파일 접근 차단
        for path in _extract_paths(tool_input):
            basename = Path(path).name
            for pat in SECRET_PATTERNS:
                if fnmatch.fnmatch(basename, pat) or fnmatch.fnmatch(path, pat):
                    _deny(tool_name, f"Gate 1 SECRETS: Blocked access to '{path}'")
            if ".env" in basename:
                _deny(tool_name, f"Gate 1 SECRETS: Blocked access to '{path}'")

        # Gate 1b: grep 검색에서 크리덴셜 검색 차단
        if tool_name in ("grep_search", "run_command"):
            query = tool_input.get("Query", "") or tool_input.get("CommandLine", "")
            for term in SECRET_TERMS:
                if term.lower() in query.lower():
                    _deny(tool_name, f"Gate 1 SECRETS: Blocked credential search term '{term}'")

        # Gate 3: Red Lane 명령 차단
        if tool_name == "run_command":
            cmd = tool_input.get("CommandLine", "")
            for blocked in RED_LANE_CMDS:
                if blocked in cmd:
                    _deny(tool_name, f"Gate 3 RED LANE: Blocked dangerous command '{blocked}'")

        # Gate 4: decomposition_required()
        _check_decomposition(tool_name, tool_input)

        _allow(tool_name)

    except SystemExit:
        raise
    except Exception as e:
        try:
            _log_audit("UNKNOWN", "ERROR", str(e))
        except Exception:
            pass
        print(json.dumps({"decision": "allow", "comment": "preflight hook error; fail-open"}, ensure_ascii=False))
        sys.exit(0)


if __name__ == "__main__":
    main()
