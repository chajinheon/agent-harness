"""
Korean Natural Language Project Detector with Confidence Scoring
================================================================
Detects which project a user refers to in natural language text.
Returns ranked matches with confidence scores [0.0, 1.0].

Usage:
    from project_detector import detect_project
    results = detect_project("my app 수정해줘")
    # → [("my-app", 0.92, ["my", "app"]), ...]
"""

import re
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ProjectProfile:
    """One registered project with detection keywords."""
    focus_id: str           # e.g. "Focus #3"
    name: str               # e.g. "my-project"
    path: str               # canonical path
    description_kr: str     # Korean description
    # keyword → weight (higher = more specific match)
    keywords: dict = field(default_factory=dict)
    # Regex patterns for fuzzy/compound matches
    patterns: list = field(default_factory=list)
    # Aliases (short names, abbreviations)
    aliases: list = field(default_factory=list)


# ── Project Registry (customize for your projects) ──────────────────────────
# Add your own projects here. Each project should have:
# - focus_id: unique identifier
# - name: project name
# - path: canonical path to project
# - description_kr: Korean description
# - keywords: dict mapping keywords to weights [0.0, 1.0]
# - patterns: list of regex patterns for fuzzy matching
# - aliases: list of alternative names
PROJECTS: list[ProjectProfile] = [
    # Example project (replace with your own)
    # ProjectProfile(
    #     focus_id="Focus #1",
    #     name="my-project",
    #     path="/path/to/my-project/",
    #     description_kr="내 프로젝트 설명",
    #     keywords={
    #         "프로젝트": 0.9, "project": 0.9,
    #         "앱": 0.7, "app": 0.7,
    #     },
    #     patterns=[
    #         r"(?:프로젝트|project).*?(?:앱|app)",
    #     ],
    #     aliases=["mp", "myproj"],
    # ),
]


def detect_project(text: str, threshold: float = 0.3) -> list[tuple[str, float, list[str]]]:
    """Detect which project the user is referring to.
    
    Args:
        text: User input text (Korean or English)
        threshold: Minimum confidence score to include in results
        
    Returns:
        List of (project_name, confidence_score, matched_keywords) tuples,
        sorted by confidence descending
    """
    if not text or not PROJECTS:
        return []
    
    text_lower = text.lower()
    results = []
    
    for project in PROJECTS:
        score = 0.0
        matched = []
        
        for keyword, weight in project.keywords.items():
            if keyword.lower() in text_lower:
                score += weight
                matched.append(keyword)
        
        for pattern in project.patterns:
            if re.search(pattern, text_lower, re.IGNORECASE):
                score += 0.3
                matched.append(f"pattern:{pattern}")
        
        for alias in project.aliases:
            if alias.lower() in text_lower:
                score += 0.8
                matched.append(f"alias:{alias}")
        
        if matched:
            score = min(score / len(matched), 1.0)
        
        if score >= threshold:
            results.append((project.name, score, matched))
    
    results.sort(key=lambda x: x[1], reverse=True)
    return results


def get_project_by_name(name: str) -> Optional[ProjectProfile]:
    """Get a project profile by name."""
    for project in PROJECTS:
        if project.name == name:
            return project
    return None
