"""Conversation engine abstractions and concrete model adapters."""

from .base import (
    ConversationEngine,
    ConversationEngineConfig,
    EngineEvent,
    ProviderError,
)

__all__ = [
    "ConversationEngine",
    "ConversationEngineConfig",
    "EngineEvent",
    "ProviderError",
]
