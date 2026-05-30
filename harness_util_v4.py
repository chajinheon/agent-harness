import json
import re
import os
from pathlib import Path
from datetime import datetime, timezone

def state_dir() -> Path:
    return Path(os.environ.get("AG_HARNESS_STATE", "./state"))

def get_state_path(goal_id: str) -> Path:
    if not goal_id:
        goal_id = "default_goal"
    safe_id = re.sub(r"[^a-zA-Z0-9_\-]", "_", goal_id)
    return state_dir() / f"{safe_id}.json"

def load_state(goal_id: str) -> dict:
    path = get_state_path(goal_id)
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "goal_id": goal_id,
        "plan_path": "",
        "subagent_spawn_count": 0,
        "subtasks": {},
        "updated_at": datetime.now(timezone.utc).isoformat()
    }

def save_state(goal_id: str, state: dict):
    path = get_state_path(goal_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    try:
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass

def parse_task_md(task_md_path: str) -> dict:
    """task.md 내의 HARNESS:PLAN 블록을 파싱하여 구조체(dict)로 반환"""
    try:
        p = Path(task_md_path)
        if not p.exists():
            return {}
        content = p.read_text(encoding="utf-8")
        match = re.search(r"<!--\s*HARNESS:PLAN\s+v4\s*-->(.*?)<!--\s*/HARNESS:PLAN\s*-->", content, re.DOTALL | re.IGNORECASE)
        if not match:
            return {}
        
        block = match.group(1).strip()
        data = {
            "goal_id": "",
            "goal": "",
            "complexity": "trivial",
            "force_finish": False,
            "subtasks": []
        }
        
        lines = block.splitlines()
        current_subtask = None
        
        for line in lines:
            if not line.strip() or line.strip().startswith("#"):
                continue
            
            # 1. 서브태스크의 새 항목 시작 (- id: T1 등)
            if line.strip().startswith("-"):
                current_subtask = {}
                data["subtasks"].append(current_subtask)
                
                # 인라인 속성 파싱 (- id: T1 등)
                sub_match = re.match(r"^-\s*([a-zA-Z0-9_]+)\s*:\s*(.*)$", line.strip())
                if sub_match:
                    sub_k, sub_v = sub_match.group(1), sub_match.group(2).strip()
                    sub_v = re.sub(r"^['\"]|['\"]$", "", sub_v)
                    current_subtask[sub_k] = sub_v
                continue
            
            # 2. 서브태스크 내부의 들여쓰기된 속성 파싱
            if current_subtask is not None and (line.startswith(" ") or line.startswith("\t")):
                prop_match = re.match(r"^\s*([a-zA-Z0-9_]+)\s*:\s*(.*)$", line)
                if prop_match:
                    pk, pv = prop_match.group(1), prop_match.group(2).strip()
                    pv = re.sub(r"^['\"]|['\"]$", "", pv)
                    if pk == "deps":
                        list_match = re.match(r"^\[(.*)\]$", pv)
                        if list_match:
                            current_subtask[pk] = [x.strip() for x in list_match.group(1).split(",") if x.strip()]
                        else:
                            current_subtask[pk] = []
                    elif pk == "needs_verification" or pk == "requires_artifact":
                        current_subtask[pk] = (pv.lower() == "true")
                    else:
                        current_subtask[pk] = pv
                continue
            
            # 3. 최상위 단일 필드 파싱 (들여쓰기 없음)
            field_match = re.match(r"^([a-zA-Z0-9_]+)\s*:\s*(.*)$", line.strip())
            if field_match:
                k, v = field_match.group(1), field_match.group(2).strip()
                v = re.sub(r"^['\"]|['\"]$", "", v)
                if k == "goal_id":
                    data["goal_id"] = v
                elif k == "goal":
                    data["goal"] = v
                elif k == "complexity":
                    data["complexity"] = v
                elif k == "force_finish":
                    data["force_finish"] = (v.lower() == "true")
                
        return data
    except Exception:
        return {}

def is_trivial_goal(goal_text: str) -> bool:
    """§7 Trivial/Non-Trivial 분류기 구현 (FIX-5: 과발동 방지 포함)"""
    if not goal_text:
        return True
    
    goal_lower = goal_text.lower()
    
    # 1. non-trivial 키워드 및 동사 매칭
    # FIX-5: "fix" 제거 — "fix the typo" 등 단순 수정에 분해 강제 방지
    keywords = ["build", "implement", "refactor", "migrate", "design", "설계", "구축", "재설계", "리팩터", "만들", "구현", "개발"]
    for kw in keywords:
        if kw in goal_lower:
            return False
    
    # FIX-5: "수정"/"fix"는 다중 대상일 때만 non-trivial
    multi_target_fix_patterns = [
        r"(?:수정|fix).*(?:파일|file|모듈|module|컴포넌트|component).*(?:와|과|and|,)",
        r"(?:수정|fix).*(?:전부|모두|all|전체|every)",
        r"(?:수정|fix).*\d+\s*(?:개|곳|군데|place|file)",
    ]
    for pat in multi_target_fix_patterns:
        if re.search(pat, goal_lower):
            return False
    
    # "작업" 은 단독 사용 시 과발동 위험 — 복합 조건에서만
    if "작업" in goal_lower and any(x in goal_lower for x in ["여러", "다수", "복잡", "전체"]):
        return False
            
    # 2. UI/디자인/비전 키워드 매칭
    ui_keywords = ["ui", "css", "layout", "디자인", "화면", "스크린샷", "비전"]
    for kw in ui_keywords:
        if kw in goal_lower:
            return False
    
    # FIX-5: ≥2 파일 또는 ≥2 단계 휴리스틱
    # 명시적으로 여러 파일/단계를 언급하면 non-trivial
    multi_indicators = [
        r"\d+\s*(?:개|파일|file|단계|step)",  # "3개 파일", "2 steps"
        r"(?:여러|다수|multiple|several)\s*(?:파일|file|모듈|단계)",
    ]
    for pat in multi_indicators:
        if re.search(pat, goal_lower):
            return False
            
    # 기본적으로 non-trivial 트리거가 없으면 Trivial(True)
    return True
