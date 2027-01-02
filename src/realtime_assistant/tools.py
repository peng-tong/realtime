"""LangChain 工具定义及其 Qwen Realtime schema 转换。

工具执行错误会作为 JSON 结果返回给模型，而不是向 WebSocket 主循环抛出异常，
这样模型仍有机会解释失败或选择其他方式继续回答。
"""

from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from langchain_core.tools import BaseTool, tool
from langchain_core.utils.function_calling import convert_to_openai_tool


@tool
def get_current_time(timezone: str = "Asia/Shanghai") -> str:
    """Return the current date and time in an IANA timezone, such as Asia/Shanghai."""
    # 接受任意 IANA 时区名；无效时区作为可读错误返回给模型。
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
    # 示例工具暂未接入真实天气服务，保留固定返回以演示工具调用链路。
    return "天气晴朗"


DEFAULT_TOOLS: tuple[BaseTool, ...] = (get_current_time, get_weather)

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
    """把 LangChain Tool 转为 OpenAI/Qwen function-calling schema。"""
    return [convert_to_openai_tool(item) for item in tools]


def tool_names(tools: tuple[BaseTool, ...] | list[BaseTool]) -> list[str]:
    """提取工具名，供公开配置和握手消息使用。"""
    return [item.name for item in tools]


def execute_tool(tools: tuple[BaseTool, ...] | list[BaseTool], name: str, arguments: str) -> str:
    """按名称执行模型请求的工具，并始终返回 JSON 字符串。"""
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
    # 工具失败必须回传为数据，避免单个工具异常打断整个会话。
    except Exception as exc:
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

