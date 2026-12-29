import json
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from fastapi.testclient import TestClient

from realtime_assistant.config import Settings
from realtime_assistant.engines.base import ConversationEngineConfig
from realtime_assistant.engines.factory import create_engine
from realtime_assistant.engines.general_llm import (
    ChatCompletionResult,
    ChatToolCall,
    GeneralLLMEngine,
    OpenAICompatibleChatClient,
)
from realtime_assistant.engines.realtime import DashScopeRealtimeProvider
from realtime_assistant.memory import SessionStore
from realtime_assistant.protocol import ProviderEvent
from realtime_assistant.server.app import create_app
from realtime_assistant.tools import get_current_time


def test_general_engine_public_config_is_text_only_by_default() -> None:
    settings = Settings(
        _env_file=None,
        **{
            "DASHSCOPE_API_KEY": "test-key",
            "CONVERSATION_ENGINE": "general",
            "GENERAL_LLM_MODEL": "qwen-test",
        },
    )
    payload = settings.public_config(
        tools=["get_current_time"],
        hospital_tools=[],
    )

    assert payload["engine"] == "general"
    assert payload["model"] == "qwen-test"
    assert payload["audio"] is None
    assert payload["voices"] == []
    assert payload["capabilities"]["audio"] is False
    assert payload["capabilities"]["text_input"] is True
    assert payload["general_llm"]["text_only"] is True
    assert payload["general_llm"]["ready"] is True
    assert "test-key" not in str(payload)


def test_engine_factory_switches_by_environment() -> None:
    config = ConversationEngineConfig(
        model="test-model",
        instructions="test",
        enable_audio=True,
    )
    realtime_settings = Settings(
        _env_file=None,
        **{
            "DASHSCOPE_API_KEY": "test-key",
            "CONVERSATION_ENGINE": "realtime",
        },
    )
    general_settings = Settings(
        _env_file=None,
        **{
            "DASHSCOPE_API_KEY": "test-key",
            "CONVERSATION_ENGINE": "general",
        },
    )

    assert isinstance(
        create_engine(realtime_settings, config),
        DashScopeRealtimeProvider,
    )
    assert isinstance(
        create_engine(general_settings, config),
        GeneralLLMEngine,
    )


async def test_raw_general_client_streams_text_and_aggregates_tool_calls() -> None:
    request_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request_payloads.append(json.loads(request.content))
        lines = [
            {"choices": [{"delta": {"content": "你"}}]},
            {"choices": [{"delta": {"content": "好"}}]},
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_1",
                                    "function": {
                                        "name": "get_current_time",
                                        "arguments": '{"time',
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "function": {
                                        "arguments": 'zone":"Asia/Shanghai"}',
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
        ]
        body = "".join(
            f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
            for item in lines
        )
        body += "data: [DONE]\n\n"
        return httpx.Response(200, content=body.encode("utf-8"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = OpenAICompatibleChatClient(
            base_url="https://example.test/v1",
            api_key="test-key",
            model="qwen-test",
            http_client=http,
        )
        deltas: list[str] = []

        async def on_delta(text: str) -> None:
            deltas.append(text)

        result = await client.complete(
            messages=[{"role": "user", "content": "你好"}],
            tools=[{"type": "function", "function": {"name": "get_current_time"}}],
            streaming=True,
            on_text_delta=on_delta,
        )

    assert deltas == ["你", "好"]
    assert result.content == "你好"
    assert result.tool_calls == [
        ChatToolCall(
            id="call_1",
            name="get_current_time",
            arguments='{"timezone":"Asia/Shanghai"}',
        )
    ]
    assert request_payloads[0]["stream"] is True
    assert request_payloads[0]["tool_choice"] == "auto"


class FakeChatClient:
    def __init__(self) -> None:
        self.calls: list[list[dict[str, Any]]] = []
        self.responses: deque[ChatCompletionResult] = deque(
            [
                ChatCompletionResult(
                    tool_calls=[
                        ChatToolCall(
                            id="call_1",
                            name="get_current_time",
                            arguments='{"timezone":"Asia/Shanghai"}',
                        )
                    ]
                ),
                ChatCompletionResult(content="现在可以为您查询号源。"),
            ]
        )
        self.closed = False

    async def complete(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        streaming: bool = True,
        on_text_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> ChatCompletionResult:
        del tools
        self.calls.append(messages)
        result = self.responses.popleft()
        if streaming and on_text_delta is not None and result.content:
            await on_text_delta(result.content)
        return result

    async def close(self) -> None:
        self.closed = True


def test_general_engine_reuses_langchain_tool_loop_and_session_history() -> None:
    chat_client = FakeChatClient()
    sessions = SessionStore()
    settings = Settings(
        _env_file=None,
        **{
            "DASHSCOPE_API_KEY": "test-key",
            "CONVERSATION_ENGINE": "general",
        },
    )

    def factory(config):
        return GeneralLLMEngine(client=chat_client, config=config)

    app = create_app(
        settings=settings,
        sessions=sessions,
        tools=[get_current_time],
        provider_factory=factory,
    )
    client = TestClient(app)

    with client.websocket_connect("/ws/conversation") as websocket:
        websocket.send_json({"type": "start"})
        ready = websocket.receive_json()
        assert ready["engine"] == "general"
        assert ready["audio"] is None
        assert ready["capabilities"]["audio"] is False

        websocket.send_json({"type": "text", "text": "现在几点？"})
        seen: list[dict[str, object]] = []
        for _ in range(30):
            event = websocket.receive_json()
            seen.append(event)
            if (
                event.get("type") == "transcript"
                and event.get("role") == "assistant"
                and event.get("final")
            ):
                break

    assert any(
        item.get("type") == "tool" and item.get("status") == "done"
        for item in seen
    )
    assert any(
        item.get("type") == "transcript"
        and item.get("role") == "assistant"
        and item.get("text") == "现在可以为您查询号源。"
        for item in seen
    )
    assert len(chat_client.calls) == 2
    second_messages = chat_client.calls[1]
    assert second_messages[0]["role"] == "system"
    assert any(
        item.get("role") == "tool" and item.get("tool_call_id") == "call_1"
        for item in second_messages
    )
    history = sessions.get(ready["session_id"]).snapshot()
    assert history == [
        {"role": "user", "content": "现在几点？"},
        {"role": "assistant", "content": "现在可以为您查询号源。"},
    ]


async def test_general_engine_injects_system_safety_message_into_langchain_prompt() -> None:
    chat_client = FakeChatClient()
    chat_client.responses = deque([ChatCompletionResult(content="请立即前往急诊。")])
    engine = GeneralLLMEngine(
        client=chat_client,
        config=ConversationEngineConfig(
            model="qwen-test",
            instructions="医院客服规则",
            enable_audio=False,
        ),
    )
    await engine.connect()
    await engine.send_user_message("胸口痛")
    await engine.send_system_message("安全规则已触发，请立即拨打 120。")
    await engine.create_response()

    events: list[ProviderEvent] = []
    async for event in engine.receive():
        events.append(event)
        if event.type == "response.done":
            break
    await engine.close()

    assert chat_client.calls
    system_prompt = chat_client.calls[0][0]["content"]
    assert "医院客服规则" in system_prompt
    assert "请立即拨打 120" in system_prompt
    assert any(event.type == "response.text.done" for event in events)
