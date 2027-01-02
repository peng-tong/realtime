"""客户端、服务桥接和 Provider 之间共享的协议数据结构。

音频编解码参数集中放在这里，确保服务端、桌面端和测试使用同一组约定：
上行 16 kHz/16 bit/单声道 PCM，下行 24 kHz/16 bit/单声道 PCM。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from realtime_assistant.engines.base import EngineEvent

INPUT_SAMPLE_RATE = 16000
OUTPUT_SAMPLE_RATE = 24000
SAMPLE_WIDTH_BYTES = 2
CHANNELS = 1
INPUT_CHUNK_MS = 100
INPUT_CHUNK_BYTES = INPUT_SAMPLE_RATE * SAMPLE_WIDTH_BYTES * CHANNELS * INPUT_CHUNK_MS // 1000


class StartOptions(BaseModel):
    """WebSocket 连接后的首条 ``start`` 命令。

    所有字段都可省略；省略时由服务端 ``Settings`` 中的默认值补齐。
    """

    type: Literal["start"] = "start"
    mode: Literal["general", "hospital"] = "general"
    voice: str | None = Field(default=None, max_length=128)
    instructions: str | None = Field(default=None, max_length=8000)
    turn_detection: Literal["server_vad", "manual", "smart_turn_v2"] | None = None
    silence_duration_ms: int | None = Field(default=None, ge=200, le=6000)
    vad_threshold: float | None = Field(default=None, ge=-1.0, le=1.0)

    @field_validator("voice")
    @classmethod
    def _validate_voice(cls, value: str | None) -> str | None:
        """校验客户端可自定义的音色标识，空字符串按未指定处理。"""
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not all(ch.isalnum() or ch in "_.-" for ch in cleaned):
            raise ValueError("voice contains unsupported characters")
        return cleaned

    @field_validator("instructions")
    @classmethod
    def _clean_instructions(cls, value: str | None) -> str | None:
        """移除提示词首尾空白，避免仅含空白的覆盖值进入 Provider。"""
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


# Compatibility name used by existing mapping and tests.
ProviderEvent = EngineEvent


@dataclass(slots=True, frozen=True)
class OutboundMessage:
    """mapping 层输出的统一消息，文本 JSON 与二进制音频走不同发送路径。"""

    kind: Literal["json", "audio"]
    payload: dict[str, Any] | bytes


def audio_format() -> dict[str, object]:
    """返回客户端握手时需要知道的音频格式描述。"""
    return {
        "input": {
            "encoding": "pcm_s16le",
            "sample_rate": INPUT_SAMPLE_RATE,
            "channels": CHANNELS,
            "chunk_ms": INPUT_CHUNK_MS,
        },
        "output": {
            "encoding": "pcm_s16le",
            "sample_rate": OUTPUT_SAMPLE_RATE,
            "channels": CHANNELS,
        },
    }

