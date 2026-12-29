"""浏览器/桌面端与实时模型 Provider 之间的会话桥接。

一个 WebSocket 会话对应一个 ``SessionBridge``。桥接层负责首包协商、双向
消息循环、VAD 打断、文字输入、工具执行和会话历史，并把上游事件统一转换为
项目协议。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from langchain_core.tools import BaseTool
from starlette.websockets import WebSocket, WebSocketDisconnect

from realtime_assistant.config import Settings
from realtime_assistant.engines.base import (
    ConversationEngine,
    ConversationEngineConfig,
    ProviderError,
)
from realtime_assistant.engines.factory import create_engine
from realtime_assistant.hospital.prompts import build_hospital_instructions
from realtime_assistant.hospital.red_flags import (
    detect_red_flag,
    emergency_system_instruction,
)
from realtime_assistant.hospital.service import HospitalService
from realtime_assistant.memory import SessionMemory, SessionStore
from realtime_assistant.prompts import build_instructions
from realtime_assistant.protocol import StartOptions, audio_format
from realtime_assistant.server.mapping import map_provider_event
from realtime_assistant.tools import (
    execute_tool,
    redact_tool_result,
    tool_names,
    tool_specs,
)

logger = logging.getLogger(__name__)

ProviderFactory = Callable[[ConversationEngineConfig], ConversationEngine]


class ClientSender:
    """串行化向客户端写出的消息。

    Starlette WebSocket 不保证并发写入安全。桥接层把 JSON 和二进制消息放入
    单队列，由唯一发送任务按顺序写出；发送音频时也不会阻塞事件处理循环。
    """

    def __init__(self, websocket: WebSocket) -> None:
        self._ws = websocket
        self._queue: asyncio.Queue[tuple[str, Any] | None] = asyncio.Queue(maxsize=256)
        self._closed = False

    async def send_json(self, payload: dict[str, Any]) -> None:
        """排队发送 JSON 事件。"""
        if not self._closed:
            await self._queue.put(("json", payload))

    async def send_bytes(self, payload: bytes) -> None:
        """排队发送原始 PCM 音频。"""
        if not self._closed:
            await self._queue.put(("bytes", payload))

    async def close(self) -> None:
        """投递关闭哨兵，让 ``run`` 退出。"""
        if not self._closed:
            self._closed = True
            try:
                await asyncio.wait_for(self._queue.put(None), timeout=1.0)
            except TimeoutError:
                pass

    async def run(self) -> None:
        """按 FIFO 顺序发送队列消息，直到关闭哨兵或连接断开。"""
        while True:
            item = await self._queue.get()
            if item is None:  # None 是关闭哨兵，不进入 WebSocket。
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
    """管理一次实时对话的完整生命周期。"""

    def __init__(
        self,
        *,
        websocket: WebSocket,
        settings: Settings,
        sessions: SessionStore,
        tools: tuple[BaseTool, ...] | list[BaseTool],
        hospital_service: HospitalService | None = None,
        provider_factory: ProviderFactory | None = None,
    ) -> None:
        """保存会话依赖并初始化打断控制状态。"""
        self._ws = websocket
        self._settings = settings
        self._sessions = sessions
        self._tools = tuple(tools)
        self._hospital_service = hospital_service
        self._mode = "general"
        self._conversation_id: str | None = None
        self._active_tools: tuple[BaseTool, ...] = self._tools
        self._last_red_flag_text: str | None = None
        self._provider_factory = provider_factory or self._default_provider
        self._last_state = ""  # 去掉重复 state 事件，降低前端刷新频率。
        self._assistant_speaking = False  # 当前是否已经向客户端输出音频。
        self._response_active = False  # 上游是否正在生成一轮回复。
        self._audio_suppressed = False  # 用户打断/文字输入后丢弃旧回复音频。
        self._tool_response_pending = False

    def _default_provider(
        self,
        config: ConversationEngineConfig,
    ) -> ConversationEngine:
        """按环境变量选择 Realtime 或通用大模型引擎。"""
        return create_engine(self._settings, config)

    async def run(self) -> None:
        """接受连接、协商首包，并并行运行客户端和 Provider 循环。"""
        await self._ws.accept()
        sender = ClientSender(self._ws)
        sender_task = asyncio.create_task(sender.run(), name="client-sender")
        provider: ConversationEngine | None = None
        memory: SessionMemory | None = None

        try:
            # 首包有独立超时，避免空闲连接长期占用服务端资源。
            raw_start = await asyncio.wait_for(self._ws.receive_text(), timeout=10.0)
            options = StartOptions.model_validate_json(raw_start)
            if options.type != "start":
                raise ValueError("first message must be a start command")

            self._mode = options.mode
            session_id = f"s_{uuid4().hex[:12]}"
            if self._mode == "hospital":
                if self._hospital_service is None:
                    raise ProviderError(
                        "医院数据库未配置，请先完成 hospital-pgvector 和 seed",
                        code="hospital_not_configured",
                    )
                self._conversation_id = session_id
                try:
                    self._hospital_service.create_conversation(session_id)
                    self._active_tools = self._hospital_service.build_toolkit(
                        session_id
                    ).tools()
                except Exception as exc:
                    raise ProviderError(
                        f"医院数据库初始化失败：{exc}",
                        code="hospital_database_error",
                    ) from exc
            else:
                self._active_tools = self._tools

            config = self._provider_config(options)
            provider = self._provider_factory(config)
            await provider.connect()

            # 上游连接成功后才创建会话历史；医院模式也已完成数据库会话初始化。
            memory = self._sessions.create(session_id)
            await sender.send_json(
                {
                    "type": "ready",
                    "session_id": session_id,
                    "provider": "dashscope",
                    "engine": self._settings.conversation_engine,
                    "model": config.model,
                    "voice": (
                        config.voice
                        if self._settings.conversation_engine == "realtime"
                        else None
                    ),
                    "assistant_name": self._settings.assistant_name,
                    "audio": (
                        audio_format()
                        if self._settings.active_audio_enabled
                        else None
                    ),
                    "capabilities": {
                        "audio": self._settings.active_audio_enabled,
                        "text_input": True,
                        "streaming": (
                            self._settings.general_llm_streaming
                            if self._settings.conversation_engine == "general"
                            else True
                        ),
                        "engine": self._settings.conversation_engine,
                    },
                    "mode": self._mode,
                    "conversation_id": self._conversation_id,
                    "hospital_name": (
                        self._settings.hospital_name
                        if self._mode == "hospital"
                        else None
                    ),
                    "tools": tool_names(self._active_tools),
                }
            )
            await self._send_state(sender, "listening", "ready")

            client_task = asyncio.create_task(
                self._client_loop(provider, sender, memory), name="client-loop"
            )
            provider_task = asyncio.create_task(
                self._provider_loop(provider, sender, memory), name="provider-loop"
            )
            # 任一方向先结束（客户端断开或上游关闭）都结束整场会话。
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
            # 无论成功、异常还是取消，都按依赖顺序释放上游和发送任务。
            if provider is not None:
                await provider.close()
            await sender.close()
            await asyncio.gather(sender_task, return_exceptions=True)
            if memory is not None:
                if self._hospital_service is not None and self._conversation_id:
                    try:
                        await asyncio.to_thread(
                            self._hospital_service.close_conversation,
                            self._conversation_id,
                        )
                    except Exception:
                        logger.exception("Failed to close hospital conversation")
                logger.info("Session %s closed", memory.session_id)

    def _provider_config(
        self,
        options: StartOptions,
    ) -> ConversationEngineConfig:
        """合并医院或通用模式配置，并应用客户端首包覆盖值。"""
        if self._mode == "hospital":
            instructions = options.instructions or build_hospital_instructions(
                self._settings.hospital_name
            )
        else:
            instructions = options.instructions or build_instructions(
                self._settings.assistant_name
            )
        tools = (
            tool_specs(self._active_tools)
            if self._settings.active_tools_enabled and self._active_tools
            else []
        )
        if self._settings.conversation_engine == "general":
            return ConversationEngineConfig(
                model=self._settings.general_llm_model,
                instructions=instructions,
                voice="",
                max_history_turns=self._settings.general_llm_max_history_turns,
                enable_search=False,
                enable_audio=False,
                tools=tools,
                temperature=self._settings.general_llm_temperature,
                max_tokens=self._settings.general_llm_max_tokens,
                streaming=self._settings.general_llm_streaming,
            )

        return ConversationEngineConfig(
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
            enable_audio=self._settings.realtime_enable_audio,
            tools=tools,
        )

    async def _client_loop(
        self,
        provider: ConversationEngine,
        sender: ClientSender,
        memory: SessionMemory,
    ) -> None:
        """持续读取客户端消息，二进制视为 PCM，文本视为 JSON 控制命令。"""
        while True:
            message = await self._ws.receive()
            if message["type"] == "websocket.disconnect":
                return

            pcm = message.get("bytes")
            if pcm is not None:
                if not self._settings.active_audio_enabled:
                    await sender.send_json(
                        {
                            "type": "error",
                            "code": "audio_disabled",
                            "message": "当前为纯文字模式，未启用语音输入",
                            "fatal": False,
                        }
                    )
                    continue
                # 100 ms 的 16 kHz PCM 约 3.2 KB；128 KB 上限用于拒绝异常大包。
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
        provider: ConversationEngine,
        sender: ClientSender,
        memory: SessionMemory,
    ) -> None:
        """解析并执行 ``ping``、``cancel``、``commit``、``text`` 命令。"""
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
            # 上游取消是异步的，本地先进入抑制状态，丢弃取消前已在途的音频。
            self._assistant_speaking = False
            self._response_active = False
            self._audio_suppressed = True
            self._tool_response_pending = False
            await sender.send_json({"type": "playback_clear"})
            await self._send_state(sender, "listening", "cancelled")
            return

        if command_type == "commit":
            if not self._settings.active_audio_enabled:
                await sender.send_json(
                    {
                        "type": "error",
                        "code": "audio_disabled",
                        "message": "当前为纯文字模式，不能提交音频",
                        "fatal": False,
                    }
                )
                return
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
                # 文字输入天然构成打断；短暂等待让取消事件先于新输入到达上游。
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
            red_flag = detect_red_flag(text) if self._mode == "hospital" else None
            if red_flag:
                await self._handle_red_flag(
                    provider,
                    sender,
                    text,
                    red_flag,
                    add_user_message=True,
                )
                return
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
        provider: ConversationEngine,
        sender: ClientSender,
        memory: SessionMemory,
    ) -> None:
        """持续消费上游事件，维护本地状态与会话历史，再转交客户端。"""
        async for event in provider.receive():
            event_type = event.type

            # 纯文字模式在服务端兜底丢弃音频，避免上游忽略模态设置时向前端发送音频。
            if not self._settings.active_audio_enabled and event_type == "response.audio.delta":
                continue

            # VAD 或手动取消后，上游可能仍有一小段旧音频在途，直接丢弃。
            if event_type == "response.audio.delta" and self._audio_suppressed:
                continue

            if event_type == "response.function_call_arguments.done":
                await self._handle_tool_call(event.data, provider, sender)
                continue

            if event_type == "conversation.item.input_audio_transcription.completed":
                # 使用最终转写写历史，避免存储 ASR 增量快照。
                transcript = event.data.get("transcript")
                if isinstance(transcript, str):
                    memory.add_user(transcript)
                    if self._mode == "hospital":
                        red_flag = detect_red_flag(transcript)
                        if red_flag:
                            await self._handle_red_flag(
                                provider,
                                sender,
                                transcript,
                                red_flag,
                            )
                        else:
                            self._last_red_flag_text = None

            if event_type in {"response.audio_transcript.done", "response.text.done"}:
                transcript = event.data.get("transcript") or event.data.get("text")
                if isinstance(transcript, str):
                    memory.add_assistant(transcript)

            if event_type == "input_audio_buffer.speech_started":
                # 用户重新开口即构成打断；后续旧响应事件不再播放。
                self._assistant_speaking = False
                self._response_active = False
                self._audio_suppressed = True

            if event_type == "response.audio.delta":
                self._assistant_speaking = True

            if event_type == "response.created":
                # 新一轮回复开始，解除上一轮取消留下的音频抑制。
                self._response_active = True
                self._audio_suppressed = False

            if event_type == "response.done":
                self._assistant_speaking = False
                self._response_active = False
                if self._tool_response_pending:
                    self._tool_response_pending = False
                    await provider.create_response()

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
        provider: ConversationEngine,
        sender: ClientSender,
    ) -> None:
        """执行模型请求的工具，并把结果回传模型和客户端。"""
        call_id = str(data.get("call_id") or "")
        name = str(data.get("name") or "")
        arguments = str(data.get("arguments") or "{}")
        if not call_id or not name:
            return

        started = time.perf_counter()
        await sender.send_json(
            {
                "type": "tool",
                "name": name,
                "status": "running",
                "arguments": arguments,
            }
        )
        await self._send_state(sender, "thinking", f"tool:{name}")

        # 工具可能包含阻塞 I/O，放线程池执行以保持 WebSocket 事件循环可用。
        result = await asyncio.to_thread(execute_tool, self._active_tools, name, arguments)
        await provider.send_tool_output(call_id, result)
        self._tool_response_pending = True
        client_result = redact_tool_result(result)
        client_arguments = redact_tool_result(arguments)
        await sender.send_json(
            {
                "type": "tool",
                "name": name,
                "status": "done",
                "arguments": client_arguments,
                "result": client_result[:1000],
            }
        )
        if self._hospital_service is not None and self._conversation_id:
            try:
                await asyncio.to_thread(
                    self._hospital_service.repository.log_tool_call,
                    conversation_id=self._conversation_id,
                    tool_name=name,
                    arguments=arguments,
                    result=client_result,
                    status="done",
                    latency_ms=int((time.perf_counter() - started) * 1000),
                )
            except Exception:
                logger.exception("Failed to log hospital tool call")

    async def _handle_red_flag(
        self,
        provider: ConversationEngine,
        sender: ClientSender,
        text: str,
        rule: dict[str, Any],
        *,
        add_user_message: bool = False,
    ) -> None:
        if self._last_red_flag_text == text:
            return
        self._last_red_flag_text = text
        if self._response_active or self._assistant_speaking:
            await provider.cancel()
        self._assistant_speaking = False
        self._response_active = False
        self._audio_suppressed = True
        await sender.send_json({"type": "playback_clear"})
        if add_user_message:
            await provider.send_user_message(text)
        await provider.send_system_message(emergency_system_instruction(rule))
        await provider.create_response()
        await sender.send_json(
            {
                "type": "safety_alert",
                "level": "emergency",
                "code": rule.get("code"),
                "text": rule.get("message"),
            }
        )
        await self._send_state(sender, "thinking", "red_flag")
        if self._hospital_service is not None and self._conversation_id:
            try:
                await asyncio.to_thread(
                    self._hospital_service.repository.record_red_flag,
                    conversation_id=self._conversation_id,
                    text=text,
                    rule_code=str(rule.get("code") or "unknown"),
                )
            except Exception:
                logger.exception("Failed to record red flag")

    async def _send_state(self, sender: ClientSender, state: str, detail: str = "") -> None:
        """仅在状态值变化时发送 ``state``，避免高频音频事件造成状态风暴。"""
        if state == self._last_state:
            return
        self._last_state = state
        payload: dict[str, Any] = {"type": "state", "state": state}
        if detail:
            payload["detail"] = detail
        await sender.send_json(payload)

    @staticmethod
    async def _safe_error(sender: ClientSender, code: str, message: str) -> None:
        """尽力发送致命错误；发送失败由外层关闭流程兜底。"""
        await sender.send_json(
            {"type": "error", "code": code, "message": message, "fatal": True}
        )

