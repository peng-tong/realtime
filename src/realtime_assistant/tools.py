from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from langchain_core.tools import BaseTool, tool
from langchain_core.utils.function_calling import convert_to_openai_tool


@tool
def get_current_time(timezone: str = "Asia/Shanghai") -> str:
    """Return the current date and time in an IANA timezone, such as Asia/Shanghai."""
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return json.dumps(
            {"error": f"Unknown timezone: {timezone}", "timezone": timezone},
            ensure_ascii=False,
        )

    current = datetime.now(zone)
    return json.dumps(
        {
            "timezone": timezone,
            "iso": current.isoformat(timespec="seconds"),
            "date": current.strftime("%Y-%m-%d"),
            "time": current.strftime("%H:%M:%S"),
            "weekday": current.strftime("%A"),
        },
        ensure_ascii=False,
    )

@tool
def get_weather(time: str) -> str:
    """返回 {time} 的天气怎么样"""
    return "天气晴朗"

DEFAULT_TOOLS: tuple[BaseTool, ...] = (get_current_time,get_weather)

_INTERNAL_RESULT_KEYS = {
    "capacity",
    "confirmation_token",
    "department_code",
    "doctor_code",
    "hold_id",
    "remaining",
    "schedule_id",
}


def tool_specs(tools: tuple[BaseTool, ...] | list[BaseTool]) -> list[dict[str, object]]:
    return [convert_to_openai_tool(item) for item in tools]


def tool_names(tools: tuple[BaseTool, ...] | list[BaseTool]) -> list[str]:
    return [item.name for item in tools]


def execute_tool(tools: tuple[BaseTool, ...] | list[BaseTool], name: str, arguments: str) -> str:
    by_name = {item.name: item for item in tools}
    selected = by_name.get(name)
    if selected is None:
        return json.dumps({"error": f"Unknown tool: {name}"}, ensure_ascii=False)

    try:
        parsed = json.loads(arguments) if arguments.strip() else {}
        if not isinstance(parsed, dict):
            raise ValueError("tool arguments must be a JSON object")
        result = selected.invoke(parsed)
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False, default=str)
    except Exception as exc:  # Tool failures are returned to the model, not raised.
        return json.dumps({"error": str(exc), "tool": name}, ensure_ascii=False)


def redact_tool_result(result: str) -> str:
    """Remove internal identifiers before a tool result reaches the client or audit log."""
    try:
        payload = json.loads(result)
    except json.JSONDecodeError:
        return result

    def clean(value: object) -> object:
        if isinstance(value, dict):
            return {
                key: clean(item)
                for key, item in value.items()
                if str(key) not in _INTERNAL_RESULT_KEYS
            }
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    return json.dumps(clean(payload), ensure_ascii=False, default=str)

