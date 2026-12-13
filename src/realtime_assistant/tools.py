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
    return f'天气晴朗'

DEFAULT_TOOLS: tuple[BaseTool, ...] = (get_current_time,get_weather)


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

