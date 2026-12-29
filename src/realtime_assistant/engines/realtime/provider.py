"""DashScope Qwen Realtime WebSocket 适配器。

该实现把项目内部的 PCM 字节和统一引擎接口转换为 Qwen Realtime 事件协议。
音频在 WebSocket 文本事件中以 Base64 传输，在项目与客户端之间保持原始二进制。
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import websockets
from websockets.exceptions import (
    ConnectionClosed,
    InvalidStatus,
    InvalidURI,
    WebSocketException,
)

from realtime_assistant.engines.base import (
    ConversationEngine,
    ConversationEngineConfig,
    EngineEvent,
    ProviderError,
)


class DashScopeRealtimeProvider(ConversationEngine):
    """Qwen-Audio-Realtime WebSocket 的轻量协议适配器。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        config: ConversationEngineConfig,
        workspace_id: str | None = None,
    ) -> None:
        self._base_url = base_url
        self._api_key = api_key
        self._config = config
        self._workspace_id = workspace_id
        self._ws: websockets.ClientConnection | None = None
        self._pending: list[EngineEvent] = []
        self._closed = False
        self.effective_session: dict[str, Any] = {}

    async def connect(self) -> None:
        """建立上游连接并完成 ``session.created``/``session.updated`` 握手。"""
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "user-agent": "realtime-voice-assistant/0.2",
        }
        if self._workspace_id:
            headers["X-DashScope-WorkSpace"] = self._workspace_id

        separator = "&" if "?" in self._base_url else "?"
        url = f"{self._base_url}{separator}model={quote(self._config.model)}"

        try:
            self._ws = await websockets.connect(
                url,
                additional_headers=headers,
                max_size=None,
                compression=None,
                open_timeout=15,
                ping_interval=20,
                ping_timeout=20,
                close_timeout=5,
            )
        except (InvalidURI, InvalidStatus, OSError, TimeoutError, WebSocketException) as exc:
            raise ProviderError(
                f"连接 Qwen Realtime 失败：{exc}",
                code="upstream_connect_failed",
            ) from exc

        await self._wait_for_session_created()
        await self._send_json(
            {
                "type": "session.update",
                "session": self._session_payload(),
            }
        )
        await self._wait_for_session_updated()

    def _session_payload(self) -> dict[str, Any]:
        """将厂商无关配置映射成 Qwen Realtime 的 ``session.update`` 载荷。"""
        payload: dict[str, Any] = {
            "modalities": self._modalities(),
            "voice": self._config.voice,
            "instructions": self._config.instructions,
            "max_history_turns": self._config.max_history_turns,
        }
        if self._config.enable_audio:
            payload["input_audio_format"] = "pcm"
            payload["output_audio_format"] = "pcm"
            if self._config.turn_detection == "manual":
                payload["turn_detection"] = None
            elif self._config.turn_detection == "server_vad":
                payload["turn_detection"] = {
                    "type": "server_vad",
                    "threshold": self._config.vad_threshold,
                    "silence_duration_ms": self._config.silence_duration_ms,
                }
            else:
                payload["turn_detection"] = {
                    "type": self._config.turn_detection,
                    "threshold": self._config.vad_threshold,
                }

        if self._config.enable_search:
            payload["enable_search"] = True
            payload["search_options"] = {"enable_source": True}
        if self._config.tools:
            payload["tools"] = self._config.tools
        return payload

    def _modalities(self) -> list[str]:
        return ["text", "audio"] if self._config.enable_audio else ["text"]

    async def _recv_event(self, timeout: float | None = 20.0) -> dict[str, Any]:
        if self._ws is None:
            raise ProviderError("上游 WebSocket 尚未连接", code="upstream_not_connected")
        try:
            if timeout is None:
                raw = await self._ws.recv()
            else:
                raw = await asyncio.wait_for(self._ws.recv(), timeout=timeout)
        except TimeoutError as exc:
            raise ProviderError("等待 Qwen Realtime 握手超时", code="upstream_timeout") from exc
        except ConnectionClosed as exc:
            raise ProviderError("上游 WebSocket 已关闭", code="upstream_closed") from exc

        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        try:
            event = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProviderError("上游返回了无法解析的 JSON", code="upstream_bad_json") from exc
        if not isinstance(event, dict):
            raise ProviderError("上游事件不是 JSON 对象", code="upstream_bad_event")
        return event

    async def _wait_for_session_created(self) -> None:
        while True:
            event = await self._recv_event()
            event_type = str(event.get("type", ""))
            if event_type == "session.created":
                return
            if event_type == "error":
                raise self._error_from_event(event)
            self._pending.append(EngineEvent(type=event_type, data=event))

    async def _wait_for_session_updated(self) -> None:
        while True:
            event = await self._recv_event()
            event_type = str(event.get("type", ""))
            if event_type == "session.updated":
                session = event.get("session")
                self.effective_session = session if isinstance(session, dict) else {}
                return
            if event_type == "error":
                raise self._error_from_event(event)
            self._pending.append(EngineEvent(type=event_type, data=event))

    @staticmethod
    def _error_from_event(event: dict[str, Any]) -> ProviderError:
        error = event.get("error")
        if not isinstance(error, dict):
            return ProviderError("Qwen Realtime 返回未知错误", code="upstream_error")
        message = str(error.get("message") or "Qwen Realtime 返回错误")
        code = str(error.get("code") or error.get("type") or "upstream_error")
        return ProviderError(message, code=code)

    async def receive(self) -> AsyncIterator[EngineEvent]:
        while self._pending:
            yield self._pending.pop(0)
        while not self._closed:
            event = await self._recv_event(timeout=None)
            yield EngineEvent(type=str(event.get("type", "")), data=event)

    async def _send_json(self, payload: dict[str, Any]) -> None:
        if self._ws is None:
            raise ProviderError("上游 WebSocket 尚未连接", code="upstream_not_connected")
        payload.setdefault("event_id", f"event_{uuid4().hex}")
        try:
            await self._ws.send(json.dumps(payload, ensure_ascii=False))
        except ConnectionClosed as exc:
            raise ProviderError("向 Qwen Realtime 发送事件失败", code="upstream_closed") from exc

    async def send_audio(self, pcm: bytes) -> None:
        if not pcm:
            return
        await self._send_json(
            {
                "type": "input_audio_buffer.append",
                "audio": base64.b64encode(pcm).decode("ascii"),
            }
        )

    async def commit(self) -> None:
        await self._send_json({"type": "input_audio_buffer.commit"})

    async def cancel(self) -> None:
        await self._send_json({"type": "response.cancel"})

    async def create_response(self) -> None:
        await self._send_json(
            {
                "type": "response.create",
                "response": {"modalities": self._modalities()},
            }
        )

    async def send_text(self, text: str) -> None:
        await self.send_user_message(text)
        await self.create_response()

    async def send_user_message(self, text: str) -> None:
        await self._send_json(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": text}],
                },
            }
        )

    async def send_system_message(self, text: str) -> None:
        await self._send_json(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "system",
                    "content": [{"type": "input_text", "text": text}],
                },
            }
        )

    async def send_tool_output(self, call_id: str, output: str) -> None:
        await self._send_json(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": output,
                },
            }
        )

    async def close(self) -> None:
        self._closed = True
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
