"""服务端配置模型与对外公开的运行时能力描述。

本模块集中解析环境变量，并只通过 ``public_config`` 暴露不含密钥的信息；
浏览器和桌面端都不应直接读取上游服务的凭据。
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 音色列表只用于前端展示；真正的上游音色名仍会经过格式校验。
VOICE_OPTIONS: tuple[dict[str, str], ...] = (
    {"id": "longanqian", "label": "龙安乾（默认）"},
    {"id": "longanlingxin", "label": "龙安灵心"},
    {"id": "longanlufeng", "label": "龙安陆风"},
    {"id": "longanfengyue", "label": "龙安风悦"},
    {"id": "longanxiaoxin", "label": "龙安小欣"},
)

_VOICE_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


class Settings(BaseSettings):
    """项目全部环境变量的类型化入口。

    Pydantic Settings 会优先读取进程环境变量，其次读取当前目录的 ``.env``。
    测试或嵌入式调用可以传入显式配置关闭 ``.env`` 读取。
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # 上游连接配置。API Key 只允许存在于服务端。
    dashscope_api_key: str | None = Field(default=None, validation_alias="DASHSCOPE_API_KEY")
    dashscope_workspace_id: str | None = Field(
        default=None, validation_alias="DASHSCOPE_WORKSPACE_ID"
    )
    dashscope_region: Literal["beijing", "singapore"] = Field(
        default="beijing", validation_alias="DASHSCOPE_REGION"
    )
    # REALTIME_BASE_URL 非空时拥有最高优先级，便于切换到自定义工作空间域名。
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
    # true 同时启用语音和文字；false 只启用文字输入和文字回复。
    realtime_enable_audio: bool = Field(
        default=True, validation_alias="REALTIME_ENABLE_AUDIO"
    )
    realtime_enable_tools: bool = Field(default=True, validation_alias="REALTIME_ENABLE_TOOLS")

    # 会话引擎选择：realtime 走 WebSocket，general 走通用大模型 HTTP。
    conversation_engine: Literal["realtime", "general"] = Field(
        default="realtime",
        validation_alias="CONVERSATION_ENGINE",
    )
    general_llm_api_key: str | None = Field(
        default=None,
        validation_alias="GENERAL_LLM_API_KEY",
    )
    general_llm_base_url: str = Field(
        default="https://dashscope.aliyuncs.com/compatible-mode/v1",
        validation_alias="GENERAL_LLM_BASE_URL",
    )
    general_llm_model: str = Field(
        default="qwen-plus",
        validation_alias="GENERAL_LLM_MODEL",
    )
    general_llm_temperature: float = Field(
        default=0.3,
        ge=0.0,
        le=2.0,
        validation_alias="GENERAL_LLM_TEMPERATURE",
    )
    general_llm_max_tokens: int = Field(
        default=1024,
        ge=64,
        le=32768,
        validation_alias="GENERAL_LLM_MAX_TOKENS",
    )
    general_llm_max_history_turns: int = Field(
        default=20,
        ge=1,
        le=100,
        validation_alias="GENERAL_LLM_MAX_HISTORY_TURNS",
    )
    general_llm_timeout_seconds: float = Field(
        default=90.0,
        ge=5.0,
        le=600.0,
        validation_alias="GENERAL_LLM_TIMEOUT_SECONDS",
    )
    general_llm_streaming: bool = Field(
        default=True,
        validation_alias="GENERAL_LLM_STREAMING",
    )
    general_llm_enable_tools: bool = Field(
        default=True,
        validation_alias="GENERAL_LLM_ENABLE_TOOLS",
    )

    hospital_ops_dsn: str | None = Field(default=None, validation_alias="HOSPITAL_OPS_DSN")
    hospital_kb_dsn: str | None = Field(default=None, validation_alias="HOSPITAL_KB_DSN")
    hospital_name: str = Field(default="和安医院（虚构）", validation_alias="HOSPITAL_NAME")
    hospital_embedding_base_url: str = Field(
        default="https://dashscope.aliyuncs.com/compatible-mode/v1",
        validation_alias="HOSPITAL_EMBEDDING_BASE_URL",
    )
    hospital_embedding_api_key: str | None = Field(
        default=None,
        validation_alias="HOSPITAL_EMBEDDING_API_KEY",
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
    hospital_field_key: str | None = Field(
        default=None,
        validation_alias="HOSPITAL_FIELD_KEY",
    )

    # 本地 HTTP 服务和浏览器 CORS 配置。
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
        "general_llm_api_key",
        "hospital_field_key",
        "hospital_embedding_api_key",
        "hospital_ops_dsn",
        "hospital_kb_dsn",
        mode="before",
    )
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        """把 .env 中常见的空字符串视为“未配置”，而不是有效 URL 或密钥。"""
        if isinstance(value, str) and not value.strip():
            return None
        return value.strip() if isinstance(value, str) else value

    @field_validator("realtime_voice")
    @classmethod
    def _validate_voice(cls, value: str) -> str:
        """限制音色名长度和字符集，避免把任意字符串拼接进上游请求。"""
        if not _VOICE_PATTERN.fullmatch(value):
            raise ValueError("voice must match [A-Za-z0-9_.-]{1,128}")
        return value

    @field_validator("general_llm_base_url", mode="before")
    @classmethod
    def _default_general_base_url(cls, value: object) -> object:
        if isinstance(value, str):
            cleaned = value.strip()
            if cleaned:
                return cleaned
            return "https://dashscope.aliyuncs.com/compatible-mode/v1"
        return value

    @field_validator("general_llm_model", mode="before")
    @classmethod
    def _default_general_model(cls, value: object) -> object:
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or "qwen-plus"
        return value

    @property
    def api_key(self) -> str | None:
        """返回内部使用的密钥别名，避免调用方依赖具体环境变量名。"""
        return self.dashscope_api_key

    @property
    def resolved_hospital_embedding_api_key(self) -> str | None:
        """向量模型密钥；未单独配置时回落到 DashScope 主密钥。"""
        return self.hospital_embedding_api_key or self.dashscope_api_key

    @property
    def resolved_general_llm_api_key(self) -> str | None:
        """通用模型可单独配置密钥，未配置时复用 DashScope API Key。"""
        return self.general_llm_api_key or self.dashscope_api_key

    @property
    def active_audio_enabled(self) -> bool:
        """通用大模型当前固定纯文字，不受 Realtime 音频开关影响。"""
        return self.conversation_engine == "realtime" and self.realtime_enable_audio

    @property
    def active_tools_enabled(self) -> bool:
        if self.conversation_engine == "general":
            return self.general_llm_enable_tools
        return self.realtime_enable_tools

    @property
    def active_model(self) -> str:
        if self.conversation_engine == "general":
            return self.general_llm_model
        return self.realtime_model

    @property
    def is_configured(self) -> bool:
        """按当前引擎判断上游凭据是否完整。"""
        if self.conversation_engine == "general":
            return bool(self.resolved_general_llm_api_key)
        return bool(self.api_key)

    @property
    def hospital_ready(self) -> bool:
        return bool(self.hospital_ops_dsn and self.hospital_kb_dsn)

    @property
    def resolved_base_url(self) -> str:
        """按“完整覆盖 > 工作空间域名 > 公共地域域名”的顺序生成上游地址。"""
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
        """将逗号分隔的 CORS 配置转换为 FastAPI 中间件需要的列表。"""
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    def public_config(
        self,
        *,
        tools: list[str],
        hospital_tools: list[str] | None = None,
    ) -> dict[str, object]:
        """生成可以安全返回给前端的能力描述，不包含 API Key 或内部地址。"""
        configured = self.is_configured
        hospital_ready = self.hospital_ready
        general_ready = bool(self.resolved_general_llm_api_key)
        active_audio = self.active_audio_enabled
        missing_key_message = (
            "服务端缺少通用大模型 API Key，请配置 GENERAL_LLM_API_KEY "
            "或 DASHSCOPE_API_KEY"
            if self.conversation_engine == "general"
            else "服务端缺少 DASHSCOPE_API_KEY，请在 .env 中配置后重启"
        )
        return {
            "ready": configured,
            "message": (
                "服务端已就绪"
                if configured
                else missing_key_message
            ),
            "provider": "dashscope",
            "engine": self.conversation_engine,
            "model": self.active_model,
            "assistant_name": self.assistant_name,
            "voice": self.realtime_voice if self.conversation_engine == "realtime" else None,
            "voices": (
                list(VOICE_OPTIONS)
                if self.conversation_engine == "realtime"
                else []
            ),
            "region": self.dashscope_region,
            "audio": (
                {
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
                }
                if active_audio
                else None
            ),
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
            "general_llm": {
                "ready": general_ready,
                "model": self.general_llm_model,
                "streaming": self.general_llm_streaming,
                "text_only": True,
            },
            "capabilities": {
                "audio": active_audio,
                "text_input": True,
                "barge_in": active_audio,
                "tools": tools,
                "streaming": (
                    self.general_llm_streaming
                    if self.conversation_engine == "general"
                    else True
                ),
                "engine": self.conversation_engine,
            },
        }


@lru_cache
def get_settings() -> Settings:
    """返回进程级配置单例，避免每个请求重复解析 .env。"""
    return Settings()

