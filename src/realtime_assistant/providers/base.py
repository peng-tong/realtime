from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from realtime_assistant.protocol import ProviderEvent


class ProviderError(RuntimeError):
    def __init__(self, message: str, *, code: str = "provider_error") -> None:
        super().__init__(message)
        self.code = code


@dataclass(slots=True)
class ProviderSessionConfig:
    model: str
    voice: str
    instructions: str
    turn_detection: Literal["server_vad", "manual", "smart_turn_v2"] = "server_vad"
    silence_duration_ms: int = 600
    vad_threshold: float = 0.5
    max_history_turns: int = 20
    enable_search: bool = False
    tools: list[dict[str, Any]] = field(default_factory=list)


class RealtimeProvider(Protocol):
    async def connect(self) -> None: ...

    def receive(self) -> AsyncIterator[ProviderEvent]: ...

    async def send_audio(self, pcm: bytes) -> None: ...

    async def commit(self) -> None: ...

    async def cancel(self) -> None: ...

    async def create_response(self) -> None: ...

    async def send_text(self, text: str) -> None: ...

    async def send_user_message(self, text: str) -> None: ...

    async def send_system_message(self, text: str) -> None: ...

    async def send_tool_output(self, call_id: str, output: str) -> None: ...

    async def close(self) -> None: ...

