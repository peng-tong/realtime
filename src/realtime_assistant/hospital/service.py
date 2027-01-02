from __future__ import annotations

from typing import Any

from realtime_assistant.config import Settings
from realtime_assistant.hospital.crypto import FieldCipher
from realtime_assistant.hospital.embeddings import DashScopeEmbedder, HashEmbedder
from realtime_assistant.hospital.prompts import build_hospital_instructions
from realtime_assistant.hospital.repository import HospitalRepository
from realtime_assistant.hospital.tools import HospitalToolkit


class HospitalService:
    def __init__(self, settings: Settings, *, use_hash_embeddings: bool = False) -> None:
        if not settings.hospital_ops_dsn or not settings.hospital_kb_dsn:
            raise ValueError("Hospital database DSNs are not configured")
        provider = settings.hospital_embedding_provider
        should_hash = (
            use_hash_embeddings
            or provider == "hash"
            or (provider == "auto" and not settings.resolved_hospital_embedding_api_key)
        )
        if should_hash:
            embedder: Any = HashEmbedder(settings.hospital_embedding_dim)
        else:
            embedding_api_key = settings.resolved_hospital_embedding_api_key
            if not embedding_api_key:
                raise ValueError(
                    "HOSPITAL_EMBEDDING_API_KEY or DASHSCOPE_API_KEY is required "
                    "for hospital embeddings"
                )
            embedder = DashScopeEmbedder(
                api_key=embedding_api_key,
                base_url=settings.hospital_embedding_base_url,
                model=settings.hospital_embedding_model,
                dimensions=settings.hospital_embedding_dim,
            )
        self._settings = settings
        field_cipher = (
            FieldCipher(settings.hospital_field_key)
            if settings.hospital_field_key
            else None
        )
        self._repository = HospitalRepository(
            ops_dsn=settings.hospital_ops_dsn,
            kb_dsn=settings.hospital_kb_dsn,
            embedder=embedder,
            field_cipher=field_cipher,
        )

    @property
    def repository(self) -> HospitalRepository:
        return self._repository

    def instructions(self) -> str:
        return build_hospital_instructions(self._settings.hospital_name)

    def build_toolkit(self, conversation_id: str) -> HospitalToolkit:
        return HospitalToolkit(self._repository, conversation_id)

    def create_conversation(self, conversation_id: str) -> None:
        self._repository.create_conversation(conversation_id)

    def close_conversation(self, conversation_id: str) -> None:
        self._repository.close_conversation(conversation_id)

    def health(self) -> dict[str, Any]:
        return self._repository.health()

    def close(self) -> None:
        self._repository.close()

