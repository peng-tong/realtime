from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from langchain_core.tools import BaseTool
from starlette.websockets import WebSocket, WebSocketDisconnect

from realtime_assistant.config import Settings
from realtime_assistant.memory import SessionMemory, SessionStore
from realtime_assistant.prompts import build_instructions
from realtime_assistant.protocol import StartOptions, audio_format
from realtime_assistant.providers.base import (
    ProviderError,
    ProviderSessionConfig,
    RealtimeProvider,
)
from realtime_assistant.providers.dashscope import DashScopeRealtimeProvider
from realtime_assistant.server.mapping import map_provider_event
from realtime_assistant.tools import execute_tool, tool_names, tool_specs

logger = logging.getLogger(__name__)

ProviderFactory = Callable[[ProviderSessionConfig], RealtimeProvider]


class ClientSender:
    def __init__(self, websocket: WebSocket) -> None:
        self._ws = websocket
        self._queue: asyncio.Queue[tuple[str, Any] | None] = asyncio.Queue(maxsize=256)
        self._closed = False

    async def send_json(self, payload: dict[str, Any]) -> None:
        if not self._closed:
            await self._queue.put(("json", payload))

    async def send_bytes(self, payload: bytes) -> None:
        if not self._closed:
            await self._queue.put(("bytes", payload))

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                await asyncio.wait_for(self._queue.put(None), timeout=1.0)
            except TimeoutError:
                pass

    async def run(self) -> None:
        while True:
            item = await self._queue.get()
            if item is None:
                return
            kind, payload = item
            try:
                if kind == "json":
                    await self._ws.send_json(payload)
                else:
                    await self._ws.send_bytes(payload)
            except (WebSocketDisconnect, RuntimeError, OSError):
                self._closed = True
                return


class SessionBridge:
    def __init__(
        self,
        *,
        websocket: WebSocket,
        settings: Settings,
        sessions: SessionStore,
        tools: tuple[BaseTool, ...] | list[BaseTool],
        provider_factory: ProviderFactory | None = None,
    ) -> None:
        self._ws = websocket
        self._settings = settings
        self._sessions = sessions
        self._tools = tuple(tools)
        self._provider_factory = provider_factory or self._default_provider
        self._last_state = ""
        self._assistant_speaking = False
        self._response_active = False
        self._audio_suppressed = False

    def _default_provider(self, config: ProviderSessionConfig) -> RealtimeProvider:
        api_key = self._settings.api_key
        if not api_key:
            raise ProviderError(
                "服务端缺少 DASHSCOPE_API_KEY，请在 .env 中配置后重启",
                code="missing_api_key",
            )
        return DashScopeRealtimeProvider(
            base_url=self._settings.resolved_base_url,
            api_key=api_key,
            workspace_id=self._settings.dashscope_workspace_id,
            config=config,
        )

    async def run(self) -> None:
        await self._ws.accept()
        sender = ClientSender(self._ws)
        sender_task = asyncio.create_task(sender.run(), name="client-sender")
        provider: RealtimeProvider | None = None
        memory: SessionMemory | None = None

        try:
            raw_start = await asyncio.wait_for(self._ws.receive_text(), timeout=10.0)
            options = StartOptions.model_validate_json(raw_start)
            if options.type != "start":
                raise ValueError("first message must be a start command")

            config = self._provider_config(options)
            if not self._settings.api_key:
                raise ProviderError(
                    "服务端缺少 DASHSCOPE_API_KEY，请在 .env 中配置后重启",
                    code="missing_api_key",
                )

            provider = self._provider_factory(config)
            await provider.connect()

            session_id = f"s_{uuid4().hex[:12]}"
            memory = self._sessions.create(session_id)
            await sender.send_json(
                {
                    "type": "ready",
                    "session_id": session_id,
                    "provider": "dashscope",
                    "model": config.model,
                    "voice": config.voice,
                    "assistant_name": self._settings.assistant_name,
                    "audio": audio_format(),
                    "tools": tool_names(self._tools),
                }
            )
            await self._send_state(sender, "listening", "ready")

            client_task = asyncio.create_task(
                self._client_loop(provider, sender, memory), name="client-loop"
            )
            provider_task = asyncio.create_task(
                self._provider_loop(provider, sender, memory), name="provider-loop"
            )
            done, pending = await asyncio.wait(
                {client_task, provider_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, (WebSocketDisconnect, asyncio.CancelledError)):
                    raise exc
        except WebSocketDisconnect:
            pass
        except (ProviderError, ValueError) as exc:
            code = exc.code if isinstance(exc, ProviderError) else "bad_start"
            await self._safe_error(sender, code, str(exc))
        except TimeoutError:
            await self._safe_error(sender, "start_timeout", "等待 start 命令超时")
        except Exception as exc:
            logger.exception("Realtime session failed")
            await self._safe_error(sender, "server_error", f"会话异常：{exc}")
        finally:
            if provider is not None:
                await provider.close()
            await sender.close()
            await asyncio.gather(sender_task, return_exceptions=True)
            if memory is not None:
                logger.info("Session %s closed", memory.session_id)

    def _provider_config(self, options: StartOptions) -> ProviderSessionConfig:
        instructions = options.instructions or build_instructions(self._settings.assistant_name)
        tools = (
            tool_specs(self._tools)
            if self._settings.realtime_enable_tools and self._tools
            else []
        )
        return ProviderSessionConfig(
            model=self._settings.realtime_model,
            voice=options.voice or self._settings.realtime_voice,
            instructions=instructions,
            turn_detection=options.turn_detection or self._settings.realtime_turn_detection,
            silence_duration_ms=options.silence_duration_ms
            or self._settings.realtime_silence_ms,
            vad_threshold=(
                options.vad_threshold
                if options.vad_threshold is not None
                else self._settings.realtime_vad_threshold
            ),
            max_history_turns=self._settings.realtime_max_history_turns,
            enable_search=self._settings.realtime_enable_search,
            tools=tools,
        )

    async def _client_loop(
        self,
        provider: RealtimeProvider,
        sender: ClientSender,
        memory: SessionMemory,
    ) -> None:
        while True:
            message = await self._ws.receive()
            if message["type"] == "websocket.disconnect":
                return

            pcm = message.get("bytes")
            if pcm is not None:
                if len(pcm) > 128_000:
                    await sender.send_json(
                        {
                            "type": "error",
                            "code": "audio_chunk_too_large",
                            "message": "音频分片过大",
                            "fatal": False,
                        }
                    )
                    continue
                await provider.send_audio(pcm)
                continue

            text = message.get("text")
            if text is None:
                continue
            await self._handle_client_command(text, provider, sender, memory)

    async def _handle_client_command(
        self,
        raw: str,
        provider: RealtimeProvider,
        sender: ClientSender,
        memory: SessionMemory,
    ) -> None:
        import json

        try:
            command = json.loads(raw)
        except json.JSONDecodeError:
            await sender.send_json(
                {
                    "type": "error",
                    "code": "bad_command",
                    "message": "客户端命令不是合法 JSON",
                    "fatal": False,
                }
            )
            return

        if not isinstance(command, dict):
            return
        command_type = command.get("type")

        if command_type == "ping":
            await sender.send_json({"type": "pong"})
            return

        if command_type == "cancel":
            await provider.cancel()
            self._assistant_speaking = False
            self._response_active = False
            self._audio_suppressed = True
            await sender.send_json({"type": "playback_clear"})
            await self._send_state(sender, "listening", "cancelled")
            return

        if command_type == "commit":
            await provider.commit()
            await provider.create_response()
            await self._send_state(sender, "thinking", "manual_commit")
            return

        if command_type == "text":
            text = str(command.get("text") or "").strip()
            if not text:
                return
            if len(text) > 4000:
                await sender.send_json(
                    {
                        "type": "error",
                        "code": "text_too_long",
                        "message": "文字输入不能超过 4000 字符",
                        "fatal": False,
                    }
                )
                return
            if self._assistant_speaking or self._response_active:
                await provider.cancel()
                self._response_active = False
                self._assistant_speaking = False
                await sender.send_json({"type": "playback_clear"})
                await asyncio.sleep(0.05)
            memory.add_user(text)
            await sender.send_json(
                {
                    "type": "transcript",
                    "role": "user",
                    "text": text,
                    "final": True,
                    "mode": "replace",
                }
            )
            await sender.send_json({"type": "playback_clear"})
            await provider.send_text(text)
            await self._send_state(sender, "thinking", "text_input")
            return

        await sender.send_json(
            {
                "type": "error",
                "code": "unknown_command",
                "message": f"未知客户端命令：{command_type}",
                "fatal": False,
            }
        )

    async def _provider_loop(
        self,
        provider: RealtimeProvider,
        sender: ClientSender,
        memory: SessionMemory,
    ) -> None:
        async for event in provider.receive():
            event_type = event.type

            if event_type == "response.audio.delta" and self._audio_suppressed:
                continue

            if event_type == "response.function_call_arguments.done":
                await self._handle_tool_call(event.data, provider, sender)
                continue

            if event_type == "conversation.item.input_audio_transcription.completed":
                transcript = event.data.get("transcript")
                if isinstance(transcript, str):
                    memory.add_user(transcript)

            if event_type in {"response.audio_transcript.done", "response.text.done"}:
                transcript = event.data.get("transcript") or event.data.get("text")
                if isinstance(transcript, str):
                    memory.add_assistant(transcript)

            if event_type == "input_audio_buffer.speech_started":
                self._assistant_speaking = False
                self._response_active = False
                self._audio_suppressed = True

            if event_type == "response.audio.delta":
                self._assistant_speaking = True

            if event_type == "response.created":
                self._response_active = True
                self._audio_suppressed = False

            if event_type == "response.done":
                self._assistant_speaking = False
                self._response_active = False

            for outbound in map_provider_event(event):
                if outbound.kind == "audio":
                    await sender.send_bytes(outbound.payload)  # type: ignore[arg-type]
                    continue

                payload = outbound.payload
                if not isinstance(payload, dict):
                    continue
                if payload.get("type") == "state":
                    state = str(payload.get("state") or "")
                    detail = str(payload.get("detail") or "")
                    await self._send_state(sender, state, detail)
                else:
                    await sender.send_json(payload)

    async def _handle_tool_call(
        self,
        data: dict[str, Any],
        provider: RealtimeProvider,
        sender: ClientSender,
    ) -> None:
        call_id = str(data.get("call_id") or "")
        name = str(data.get("name") or "")
        arguments = str(data.get("arguments") or "{}")
        if not call_id or not name:
            return

        await sender.send_json(
            {
                "type": "tool",
                "name": name,
                "status": "running",
                "arguments": arguments,
            }
        )
        await self._send_state(sender, "thinking", f"tool:{name}")

        result = await asyncio.to_thread(execute_tool, self._tools, name, arguments)
        await provider.send_tool_output(call_id, result)
        await sender.send_json(
            {
                "type": "tool",
                "name": name,
                "status": "done",
                "arguments": arguments,
                "result": result[:1000],
            }
        )

    async def _send_state(self, sender: ClientSender, state: str, detail: str = "") -> None:
        if state == self._last_state:
            return
        self._last_state = state
        payload: dict[str, Any] = {"type": "state", "state": state}
        if detail:
            payload["detail"] = detail
        await sender.send_json(payload)

    @staticmethod
    async def _safe_error(sender: ClientSender, code: str, message: str) -> None:
        await sender.send_json(
            {"type": "error", "code": code, "message": message, "fatal": True}
        )

