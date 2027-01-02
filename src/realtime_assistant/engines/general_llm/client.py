"""OpenAI-compatible 通用大模型 HTTP 客户端。

这里刻意不依赖 LangChain：只负责请求构造、流式 SSE 解析、普通 JSON 响应和
工具调用聚合。Prompt、消息历史和工具 schema 由上层 ``GeneralLLMEngine`` 通过
LangChain Core 管理。
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import httpx

TextDeltaCallback = Callable[[str], Awaitable[None]]


class ChatCompletionError(RuntimeError):
    """HTTP 上游错误，保留状态码和稳定错误码供引擎转换。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "upstream_error",
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass(slots=True, frozen=True)
class ChatToolCall:
    id: str
    name: str
    arguments: str


@dataclass(slots=True)
class ChatCompletionResult:
    content: str = ""
    tool_calls: list[ChatToolCall] = field(default_factory=list)
    finish_reason: str | None = None


@dataclass(slots=True)
class _ToolCallBuffer:
    id: str = ""
    name: str = ""
    arguments: str = ""


class OpenAICompatibleChatClient:
    """通过 ``/chat/completions`` 直接调用通用大模型。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        workspace_id: str | None = None,
        temperature: float = 0.3,
        max_tokens: int = 1024,
        timeout_seconds: float = 90.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._model = model
        self._workspace_id = workspace_id
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._owns_http_client = http_client is None
        self._http = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds, connect=15.0)
        )

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "user-agent": "realtime-voice-assistant/0.2",
        }
        if self._workspace_id:
            headers["X-DashScope-WorkSpace"] = self._workspace_id
        return headers

    def _payload(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        streaming: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": self._temperature,
            "max_tokens": self._max_tokens,
            "stream": streaming,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        return payload

    async def complete(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        streaming: bool = True,
        on_text_delta: TextDeltaCallback | None = None,
    ) -> ChatCompletionResult:
        """调用一次通用大模型，支持流式和非流式返回及函数调用聚合。"""
        url = f"{self._base_url}/chat/completions"
        payload = self._payload(messages=messages, tools=tools, streaming=streaming)
        try:
            if streaming:
                return await self._complete_streaming(
                    url=url,
                    payload=payload,
                    on_text_delta=on_text_delta,
                )
            response = await self._http.post(
                url,
                headers=self._headers(),
                json=payload,
            )
            await self._raise_for_status(response)
            return self._parse_non_streaming(response.json())
        except ChatCompletionError:
            raise
        except httpx.HTTPError as exc:
            raise ChatCompletionError(f"通用大模型连接失败：{exc}") from exc
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ChatCompletionError(
                f"通用大模型返回格式异常：{exc}",
                code="upstream_bad_response",
            ) from exc

    async def _complete_streaming(
        self,
        *,
        url: str,
        payload: dict[str, Any],
        on_text_delta: TextDeltaCallback | None,
    ) -> ChatCompletionResult:
        content_parts: list[str] = []
        tool_buffers: dict[int, _ToolCallBuffer] = {}
        finish_reason: str | None = None

        async with self._http.stream(
            "POST",
            url,
            headers=self._headers(),
            json=payload,
        ) as response:
            await self._raise_for_status(response)
            async for raw_line in response.aiter_lines():
                line = raw_line.strip()
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                choice = choices[0]
                finish_reason = choice.get("finish_reason") or finish_reason
                delta = choice.get("delta") or {}
                content = delta.get("content")
                if isinstance(content, str) and content:
                    content_parts.append(content)
                    if on_text_delta is not None:
                        await on_text_delta(content)
                self._merge_tool_call_deltas(
                    tool_buffers,
                    delta.get("tool_calls") or [],
                )

        tool_calls = [
            ChatToolCall(
                id=item.id or f"call_{uuid4().hex}",
                name=item.name,
                arguments=item.arguments or "{}",
            )
            for _, item in sorted(tool_buffers.items())
            if item.name
        ]
        return ChatCompletionResult(
            content="".join(content_parts),
            tool_calls=tool_calls,
            finish_reason=finish_reason,
        )

    @staticmethod
    def _merge_tool_call_deltas(
        buffers: dict[int, _ToolCallBuffer],
        deltas: list[dict[str, Any]],
    ) -> None:
        for position, delta in enumerate(deltas):
            if not isinstance(delta, dict):
                continue
            index = int(delta.get("index", position))
            buffer = buffers.setdefault(index, _ToolCallBuffer())
            call_id = delta.get("id")
            if isinstance(call_id, str) and call_id:
                buffer.id = call_id
            function = delta.get("function")
            if not isinstance(function, dict):
                continue
            name = function.get("name")
            if isinstance(name, str) and name:
                buffer.name += name
            arguments = function.get("arguments")
            if isinstance(arguments, str):
                buffer.arguments += arguments
            elif isinstance(arguments, dict):
                buffer.arguments = json.dumps(arguments, ensure_ascii=False)

    @staticmethod
    def _parse_non_streaming(payload: dict[str, Any]) -> ChatCompletionResult:
        choices = payload.get("choices") or []
        if not choices:
            raise ChatCompletionError(
                "通用大模型没有返回候选结果",
                code="upstream_empty_response",
            )
        choice = choices[0]
        message = choice.get("message") or {}
        tool_calls: list[ChatToolCall] = []
        for item in message.get("tool_calls") or []:
            if not isinstance(item, dict):
                continue
            function = item.get("function")
            if not isinstance(function, dict):
                continue
            raw_arguments = function.get("arguments") or "{}"
            if isinstance(raw_arguments, dict):
                arguments = json.dumps(raw_arguments, ensure_ascii=False)
            else:
                arguments = str(raw_arguments)
            tool_calls.append(
                ChatToolCall(
                    id=str(item.get("id") or f"call_{uuid4().hex}"),
                    name=str(function.get("name") or ""),
                    arguments=arguments,
                )
            )
        return ChatCompletionResult(
            content=str(message.get("content") or ""),
            tool_calls=[item for item in tool_calls if item.name],
            finish_reason=(
                str(choice.get("finish_reason"))
                if choice.get("finish_reason") is not None
                else None
            ),
        )

    @staticmethod
    async def _raise_for_status(response: httpx.Response) -> None:
        if response.status_code < 400:
            return
        code = "upstream_http_error"
        message = f"通用大模型返回 HTTP {response.status_code}"
        try:
            body = await response.aread()
            payload = json.loads(body.decode("utf-8", errors="replace"))
            error = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(error, dict):
                message = str(error.get("message") or message)
                code = str(error.get("code") or error.get("type") or code)
        except (json.JSONDecodeError, UnicodeDecodeError):
            pass
        raise ChatCompletionError(message, code=code, status_code=response.status_code)

    async def close(self) -> None:
        if self._owns_http_client:
            await self._http.aclose()
