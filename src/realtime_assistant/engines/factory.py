"""根据环境配置装配 Realtime 或通用大模型会话引擎。"""

from __future__ import annotations

from realtime_assistant.config import Settings
from realtime_assistant.engines.base import (
    ConversationEngine,
    ConversationEngineConfig,
    ProviderError,
)
from realtime_assistant.engines.general_llm import (
    GeneralLLMEngine,
    OpenAICompatibleChatClient,
)
from realtime_assistant.engines.realtime import DashScopeRealtimeProvider


def create_engine(
    settings: Settings,
    config: ConversationEngineConfig,
) -> ConversationEngine:
    """按 ``CONVERSATION_ENGINE`` 创建单个会话使用的模型引擎。"""
    if settings.conversation_engine == "general":
        api_key = settings.resolved_general_llm_api_key
        if not api_key:
            raise ProviderError(
                "服务端缺少通用大模型 API Key，请配置 GENERAL_LLM_API_KEY "
                "或 DASHSCOPE_API_KEY",
                code="missing_api_key",
            )
        client = OpenAICompatibleChatClient(
            base_url=settings.general_llm_base_url,
            api_key=api_key,
            model=config.model,
            workspace_id=settings.dashscope_workspace_id,
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            timeout_seconds=settings.general_llm_timeout_seconds,
        )
        return GeneralLLMEngine(client=client, config=config)

    api_key = settings.api_key
    if not api_key:
        raise ProviderError(
            "服务端缺少 DASHSCOPE_API_KEY，请在 .env 中配置后重启",
            code="missing_api_key",
        )
    return DashScopeRealtimeProvider(
        base_url=settings.resolved_base_url,
        api_key=api_key,
        workspace_id=settings.dashscope_workspace_id,
        config=config,
    )
