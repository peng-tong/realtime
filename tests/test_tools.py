import json

from realtime_assistant.tools import (
    DEFAULT_TOOLS,
    execute_tool,
    get_current_time,
    tool_names,
    tool_specs,
)


def test_tool_schema_matches_qwen_function_shape() -> None:
    specs = tool_specs(DEFAULT_TOOLS)
    assert specs[0]["type"] == "function"
    assert specs[0]["function"]["name"] == "get_current_time"
    assert "timezone" in specs[0]["function"]["parameters"]["properties"]
    assert tool_names(DEFAULT_TOOLS) == ["get_current_time", "get_weather"]


def test_execute_tool_returns_json() -> None:
    result = execute_tool(DEFAULT_TOOLS, "get_current_time", '{"timezone":"Asia/Shanghai"}')
    payload = json.loads(result)
    assert payload["timezone"] == "Asia/Shanghai"
    assert "date" in payload


def test_execute_unknown_tool() -> None:
    payload = json.loads(execute_tool(DEFAULT_TOOLS, "missing", "{}"))
    assert "error" in payload


def test_time_tool_rejects_unknown_timezone() -> None:
    payload = json.loads(get_current_time.invoke({"timezone": "Not/AZone"}))
    assert "error" in payload

