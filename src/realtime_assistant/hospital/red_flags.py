from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[3]
_RULE_FILE = _ROOT / "data" / "hospital" / "red_flags.json"


def _load_rules() -> list[dict[str, Any]]:
    return json.loads(_RULE_FILE.read_text(encoding="utf-8"))


RED_FLAG_RULES: tuple[dict[str, Any], ...] = tuple(_load_rules())
_CLAUSE_BOUNDARIES = "，。；！？,.!?;\n"
_NEGATION_MARKERS = ("没有", "并无", "未见", "未", "否认", "不是", "不", "无")


def _has_unnegated_match(text: str, term: str) -> bool:
    start = 0
    while True:
        index = text.find(term, start)
        if index < 0:
            return False
        prefix = text[max(0, index - 10) : index]
        boundary = max((prefix.rfind(char) for char in _CLAUSE_BOUNDARIES), default=-1)
        clause_prefix = prefix[boundary + 1 :]
        if not any(marker in clause_prefix for marker in _NEGATION_MARKERS):
            return True
        start = index + len(term)


def detect_red_flag(text: str) -> dict[str, Any] | None:
    normalized = "".join(text.lower().split())
    if not normalized:
        return None
    matches: list[tuple[int, dict[str, Any]]] = []
    for rule in RED_FLAG_RULES:
        any_terms = [str(item).lower() for item in rule.get("any", [])]
        all_terms = [str(item).lower() for item in rule.get("all", [])]
        matched_terms = [term for term in any_terms if _has_unnegated_match(normalized, term)]
        if any_terms and not matched_terms:
            continue
        if all_terms and not all(_has_unnegated_match(normalized, term) for term in all_terms):
            continue
        specificity = max((len(term) for term in matched_terms), default=0)
        matches.append((specificity, rule))
    if not matches:
        return None
    return max(matches, key=lambda item: item[0])[1]


def emergency_system_instruction(rule: dict[str, Any]) -> str:
    return (
        "安全规则已触发。请立即用简短中文告诉用户："
        f"{rule['message']} "
        "不要继续推荐普通门诊，不要等待用户确认，不要提供诊断或用药建议。"
    )

