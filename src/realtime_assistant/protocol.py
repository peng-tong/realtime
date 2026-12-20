from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

INPUT_SAMPLE_RATE = 16000
OUTPUT_SAMPLE_RATE = 24000
SAMPLE_WIDTH_BYTES = 2
CHANNELS = 1
INPUT_CHUNK_MS = 100
INPUT_CHUNK_BYTES = INPUT_SAMPLE_RATE * SAMPLE_WIDTH_BYTES * CHANNELS * INPUT_CHUNK_MS // 1000


class StartOptions(BaseModel):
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
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


@dataclass(slots=True, frozen=True)
class ProviderEvent:
    type: str
    data: dict[str, Any]


@dataclass(slots=True, frozen=True)
class OutboundMessage:
    kind: Literal["json", "audio"]
    payload: dict[str, Any] | bytes


def audio_format() -> dict[str, object]:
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

