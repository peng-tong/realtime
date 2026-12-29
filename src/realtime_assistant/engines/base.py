"""模型引擎抽象层。

上层会话桥接只关心统一命令和事件，不依赖 Realtime WebSocket 或通用大模型
HTTP 协议。音频是可选能力：Realtime 引擎支持音频，通用大模型引擎默认且
当前只支持文本。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol


class ProviderError(RuntimeError):
    """可安全转换成客户端错误的模型引擎异常。"""

    def __init__(self, message: str, *, code: str = "provider_error") -> None:
        super().__init__(message)
        self.code = code


@dataclass(slots=True, frozen=True)
class EngineEvent:
    """引擎向上返回的统一事件，保留上游事件名和原始载荷。"""

    type: str
    data: dict[str, Any]


@dataclass(slots=True)
class ConversationEngineConfig:
    """启动一次模型会话所需的厂商无关参数。

    Realtime 引擎使用音频和 VAD 字段；通用大模型引擎使用 HTTP 生成字段。
    两条链路共享模型名、提示词和工具 schema。
    """

    model: str
    instructions: str
    voice: str = "longanqian"
    turn_detection: Literal["server_vad", "manual", "smart_turn_v2"] = "server_vad"
    silence_duration_ms: int = 600
    vad_threshold: float = 0.5
    max_history_turns: int = 20
    enable_search: bool = False
    enable_audio: bool = False
    tools: list[dict[str, Any]] = field(default_factory=list)
    temperature: float = 0.3
    max_tokens: int = 1024
    streaming: bool = True


class ConversationEngine(Protocol):
    """实时和通用大模型必须实现的统一会话契约。"""

    async def connect(self) -> None: ...

    def receive(self) -> AsyncIterator[EngineEvent]: ...

    async def send_audio(self, pcm: bytes) -> None: ...

    async def commit(self) -> None: ...

    async def cancel(self) -> None: ...

    async def create_response(self) -> None: ...

    async def send_text(self, text: str) -> None: ...

    async def send_user_message(self, text: str) -> None: ...

    async def send_system_message(self, text: str) -> None: ...

    async def send_tool_output(self, call_id: str, output: str) -> None: ...

    async def close(self) -> None: ...


# Backward-compatible names for callers that still use the original Provider API.
ProviderSessionConfig = ConversationEngineConfig
RealtimeProvider = ConversationEngine
ProviderEvent = EngineEvent
