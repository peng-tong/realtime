from __future__ import annotations

import re
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

VOICE_OPTIONS: tuple[dict[str, str], ...] = (
    {"id": "longanqian", "label": "龙安乾（默认）"},
    {"id": "longanlingxin", "label": "龙安灵心"},
    {"id": "longanlufeng", "label": "龙安陆风"},
    {"id": "longanfengyue", "label": "龙安风悦"},
    {"id": "longanxiaoxin", "label": "龙安小欣"},
)

_VOICE_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    dashscope_api_key: str | None = Field(default=None, validation_alias="DASHSCOPE_API_KEY")
    dashscope_workspace_id: str | None = Field(
        default=None, validation_alias="DASHSCOPE_WORKSPACE_ID"
    )
    dashscope_region: Literal["beijing", "singapore"] = Field(
        default="beijing", validation_alias="DASHSCOPE_REGION"
    )
    realtime_base_url: str | None = Field(default=None, validation_alias="REALTIME_BASE_URL")
    realtime_model: str = Field(
        default="qwen-audio-3.0-realtime-plus", validation_alias="REALTIME_MODEL"
    )
    realtime_voice: str = Field(default="longanqian", validation_alias="REALTIME_VOICE")
    realtime_turn_detection: Literal["server_vad", "manual", "smart_turn_v2"] = Field(
        default="server_vad", validation_alias="REALTIME_TURN_DETECTION"
    )
    realtime_vad_threshold: float = Field(
        default=0.5, ge=-1.0, le=1.0, validation_alias="REALTIME_VAD_THRESHOLD"
    )
    realtime_silence_ms: int = Field(
        default=600, ge=200, le=6000, validation_alias="REALTIME_SILENCE_MS"
    )
    realtime_max_history_turns: int = Field(
        default=20, ge=1, le=50, validation_alias="REALTIME_MAX_HISTORY_TURNS"
    )
    realtime_enable_search: bool = Field(
        default=False, validation_alias="REALTIME_ENABLE_SEARCH"
    )
    realtime_enable_tools: bool = Field(default=True, validation_alias="REALTIME_ENABLE_TOOLS")

    hospital_ops_dsn: str | None = Field(default=None, validation_alias="HOSPITAL_OPS_DSN")
    hospital_kb_dsn: str | None = Field(default=None, validation_alias="HOSPITAL_KB_DSN")
    hospital_name: str = Field(default="和安医院（虚构）", validation_alias="HOSPITAL_NAME")
    hospital_embedding_base_url: str = Field(
        default="https://dashscope.aliyuncs.com/compatible-mode/v1",
        validation_alias="HOSPITAL_EMBEDDING_BASE_URL",
    )
    hospital_embedding_model: str = Field(
        default="text-embedding-v3",
        validation_alias="HOSPITAL_EMBEDDING_MODEL",
    )
    hospital_embedding_dim: int = Field(
        default=1024, ge=128, le=4096, validation_alias="HOSPITAL_EMBEDDING_DIM"
    )
    hospital_embedding_provider: Literal["auto", "dashscope", "hash"] = Field(
        default="auto",
        validation_alias="HOSPITAL_EMBEDDING_PROVIDER",
    )

    assistant_name: str = Field(default="小千", validation_alias="ASSISTANT_NAME")
    server_host: str = Field(default="127.0.0.1", validation_alias="SERVER_HOST")
    server_port: int = Field(default=8000, ge=1, le=65535, validation_alias="SERVER_PORT")
    cors_origins: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173",
        validation_alias="CORS_ORIGINS",
    )
    @field_validator(
        "dashscope_api_key",
        "dashscope_workspace_id",
        "realtime_base_url",
        "hospital_ops_dsn",
        "hospital_kb_dsn",
        mode="before",
    )
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value.strip() if isinstance(value, str) else value

    @field_validator("realtime_voice")
    @classmethod
    def _validate_voice(cls, value: str) -> str:
        if not _VOICE_PATTERN.fullmatch(value):
            raise ValueError("voice must match [A-Za-z0-9_.-]{1,128}")
        return value

    @property
    def api_key(self) -> str | None:
        return self.dashscope_api_key

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    @property
    def hospital_ready(self) -> bool:
        return bool(self.hospital_ops_dsn and self.hospital_kb_dsn)

    @property
    def resolved_base_url(self) -> str:
        if self.realtime_base_url:
            return self.realtime_base_url.rstrip("/")

        if self.dashscope_workspace_id:
            suffix = (
                "cn-beijing.maas.aliyuncs.com"
                if self.dashscope_region == "beijing"
                else "ap-southeast-1.maas.aliyuncs.com"
            )
            return f"wss://{self.dashscope_workspace_id}.{suffix}/api-ws/v1/realtime"

        host = (
            "dashscope.aliyuncs.com"
            if self.dashscope_region == "beijing"
            else "dashscope-intl.aliyuncs.com"
        )
        return f"wss://{host}/api-ws/v1/realtime"

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    def public_config(
        self,
        *,
        tools: list[str],
        hospital_tools: list[str] | None = None,
    ) -> dict[str, object]:
        configured = self.is_configured
        hospital_ready = self.hospital_ready
        return {
            "ready": configured,
            "message": (
                "服务端已就绪"
                if configured
                else "服务端缺少 DASHSCOPE_API_KEY，请在 .env 中配置后重启"
            ),
            "provider": "dashscope",
            "model": self.realtime_model,
            "assistant_name": self.assistant_name,
            "voice": self.realtime_voice,
            "voices": list(VOICE_OPTIONS),
            "region": self.dashscope_region,
            "audio": {
                "input": {
                    "encoding": "pcm_s16le",
                    "sample_rate": 16000,
                    "channels": 1,
                    "chunk_ms": 100,
                },
                "output": {
                    "encoding": "pcm_s16le",
                    "sample_rate": 24000,
                    "channels": 1,
                },
            },
            "websocket": "/ws/conversation",
            "modes": [
                {"id": "hospital", "label": "医院客服（演示）"},
                {"id": "general", "label": "通用助手"},
            ],
            "default_mode": "hospital" if hospital_ready else "general",
            "hospital": {
                "ready": hospital_ready,
                "name": self.hospital_name,
                "demo": True,
                "message": (
                    "医院模拟数据已就绪"
                    if hospital_ready
                    else "医院数据库未配置，请设置 HOSPITAL_OPS_DSN 和 HOSPITAL_KB_DSN"
                ),
                "tools": hospital_tools or [],
            },
            "capabilities": {
                "barge_in": True,
                "text_input": True,
                "tools": tools,
            },
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()

