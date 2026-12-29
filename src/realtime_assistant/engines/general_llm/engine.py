"""通用大模型会话引擎。

模型 HTTP 调用由 ``client.py`` 独立实现；本模块使用 LangChain Core 的消息
历史、Prompt 和工具调用消息类型组织上下文。工具本身仍是 LangChain
``BaseTool``，由公共会话桥接层执行并回传结果。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder

from realtime_assistant.engines.base import (
    ConversationEngine,
    ConversationEngineConfig,
    EngineEvent,
    ProviderError,
)
from realtime_assistant.engines.general_llm.client import (
    ChatCompletionError,
    ChatCompletionResult,
    OpenAICompatibleChatClient,
)


class GeneralLLMEngine(ConversationEngine):
    """文本专用通用大模型引擎，统一产出与 Realtime 相同的事件。"""

    def __init__(
        self,
        *,
        client: OpenAICompatibleChatClient,
        config: ConversationEngineConfig,
    ) -> None:
        self._client = client
        self._config = config
        self._events: asyncio.Queue[EngineEvent] = asyncio.Queue()
        self._history: list[BaseMessage] = []
        self._prompt = ChatPromptTemplate.from_messages(
            [
                ("system", "{instructions}"),
                MessagesPlaceholder("history"),
            ]
        )
        self._runtime_system_messages: list[str] = []
        self._tool_names: dict[str, str] = {}
        self._response_task: asyncio.Task[None] | None = None
        self._closed = False
        self._connected = False

    async def connect(self) -> None:
        """纯文本 HTTP 引擎无需预握手，发送首条消息时再建立上游请求。"""
        self._connected = True

    async def receive(self) -> AsyncIterator[EngineEvent]:
        while not self._closed:
            yield await self._events.get()

    async def send_audio(self, pcm: bytes) -> None:
        del pcm
        raise ProviderError(
            "通用大模型引擎只支持文字输入",
            code="audio_unsupported",
        )

    async def commit(self) -> None:
        raise ProviderError(
            "通用大模型引擎没有音频输入缓冲",
            code="audio_unsupported",
        )

    async def send_text(self, text: str) -> None:
        self._ensure_connected()
        self._history.append(HumanMessage(content=text))
        await self._start_response()

    async def send_user_message(self, text: str) -> None:
        self._ensure_connected()
        self._history.append(HumanMessage(content=text))

    async def send_system_message(self, text: str) -> None:
        cleaned = text.strip()
        if cleaned:
            self._runtime_system_messages.append(cleaned)

    async def send_tool_output(self, call_id: str, output: str) -> None:
        self._ensure_connected()
        self._history.append(
            ToolMessage(
                content=output,
                tool_call_id=call_id,
                name=self._tool_names.get(call_id),
            )
        )

    async def create_response(self) -> None:
        self._ensure_connected()
        await self._start_response()

    async def cancel(self) -> None:
        task = self._response_task
        if task is None:
            return
        self._response_task = None
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await self._emit(
            "response.done",
            {"response": {"status": "cancelled"}},
        )

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        task = self._response_task
        self._response_task = None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self._client.close()

    def _ensure_connected(self) -> None:
        if not self._connected or self._closed:
            raise ProviderError(
                "通用大模型会话尚未连接或已经关闭",
                code="engine_not_connected",
            )

    async def _start_response(self) -> None:
        task = self._response_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._response_task = asyncio.create_task(
            self._run_response(),
            name="general-llm-response",
        )

    async def _run_response(self) -> None:
        response_id = f"resp_{uuid4().hex[:12]}"
        await self._emit(
            "response.created",
            {"response": {"id": response_id}},
        )
        try:
            async def on_text_delta(delta: str) -> None:
                await self._emit(
                    "response.text.delta",
                    {"item_id": response_id, "delta": delta},
                )

            result = await self._client.complete(
                messages=self._build_model_messages(),
                tools=self._config.tools or None,
                streaming=self._config.streaming,
                on_text_delta=on_text_delta if self._config.streaming else None,
            )
            await self._record_completion(result, response_id)
        except asyncio.CancelledError:
            raise
        except ChatCompletionError as exc:
            await self._emit(
                "error",
                {
                    "error": {
                        "type": "provider_error",
                        "code": exc.code,
                        "message": str(exc),
                    }
                },
            )
            await self._emit(
                "response.done",
                {"response": {"status": "failed"}},
            )
        except ProviderError as exc:
            await self._emit(
                "error",
                {
                    "error": {
                        "type": "provider_error",
                        "code": exc.code,
                        "message": str(exc),
                    }
                },
            )
            await self._emit(
                "response.done",
                {"response": {"status": "failed"}},
            )

    async def _record_completion(
        self,
        result: ChatCompletionResult,
        response_id: str,
    ) -> None:
        tool_calls = result.tool_calls
        if tool_calls:
            langchain_calls = [
                {
                    "id": item.id,
                    "name": item.name,
                    "args": _parse_tool_arguments(item.arguments),
                    "type": "tool_call",
                }
                for item in tool_calls
            ]
            self._history.append(
                AIMessage(
                    content=result.content,
                    tool_calls=langchain_calls,
                )
            )
            if result.content:
                if not self._config.streaming:
                    await self._emit_text_delta(response_id, result.content)
                await self._emit_text_done(response_id, result.content)
            for item in tool_calls:
                self._tool_names[item.id] = item.name
                await self._emit(
                    "response.function_call_arguments.done",
                    {
                        "call_id": item.id,
                        "name": item.name,
                        "arguments": item.arguments,
                    },
                )
        else:
            content = result.content.strip()
            if not content:
                await self._emit(
                    "error",
                    {
                        "error": {
                            "type": "provider_error",
                            "code": "empty_model_response",
                            "message": "通用大模型没有返回文字内容",
                        }
                    },
                )
                await self._emit(
                    "response.done",
                    {"response": {"status": "failed"}},
                )
                return
            self._history.append(AIMessage(content=content))
            if not self._config.streaming:
                await self._emit_text_delta(response_id, content)
            await self._emit_text_done(response_id, content)

        await self._emit(
            "response.done",
            {"response": {"status": "completed"}},
        )

    async def _emit_text_delta(self, response_id: str, text: str) -> None:
        await self._emit(
            "response.text.delta",
            {"item_id": response_id, "delta": text},
        )

    async def _emit_text_done(self, response_id: str, text: str) -> None:
        await self._emit(
            "response.text.done",
            {"item_id": response_id, "text": text},
        )

    async def _emit(self, event_type: str, data: dict[str, Any]) -> None:
        await self._events.put(EngineEvent(type=event_type, data=data))

    def _build_model_messages(self) -> list[dict[str, Any]]:
        """用 LangChain Prompt 与消息历史组装上下文，再转成 HTTP JSON。"""
        history = self._recent_history()
        instructions = self._config.instructions
        if self._runtime_system_messages:
            additions = "\n\n".join(self._runtime_system_messages)
            instructions = f"{instructions}\n\n{additions}"
        prompt_value = self._prompt.invoke(
            {
                "instructions": instructions,
                "history": history,
            }
        )
        return [
            _to_openai_message(message)
            for message in prompt_value.to_messages()
        ]

    def _recent_history(self) -> list[BaseMessage]:
        max_messages = max(2, self._config.max_history_turns * 2)
        messages = list(self._history[-max_messages:])
        while messages and isinstance(messages[0], ToolMessage):
            messages.pop(0)
        return messages


def _parse_tool_arguments(arguments: str) -> dict[str, Any]:
    try:
        parsed = json.loads(arguments) if arguments.strip() else {}
    except json.JSONDecodeError:
        return {"raw_arguments": arguments}
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def _to_openai_message(message: BaseMessage) -> dict[str, Any]:
    """把 LangChain 消息类型转成 OpenAI 兼容 HTTP 载荷。"""
    if isinstance(message, SystemMessage):
        return {"role": "system", "content": str(message.content)}
    if isinstance(message, HumanMessage):
        return {"role": "user", "content": str(message.content)}
    if isinstance(message, ToolMessage):
        return {
            "role": "tool",
            "tool_call_id": message.tool_call_id,
            "content": str(message.content),
        }
    if isinstance(message, AIMessage):
        payload: dict[str, Any] = {
            "role": "assistant",
            "content": str(message.content or ""),
        }
        if message.tool_calls:
            payload["tool_calls"] = [
                {
                    "id": call["id"],
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": json.dumps(
                            call.get("args") or {},
                            ensure_ascii=False,
                        ),
                    },
                }
                for call in message.tool_calls
            ]
        return payload
    return {"role": "assistant", "content": str(message.content)}
