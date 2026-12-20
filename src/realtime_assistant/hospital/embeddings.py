from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence

import httpx


class EmbeddingError(RuntimeError):
    pass


def vector_literal(values: Sequence[float]) -> str:
    return "[" + ",".join(f"{value:.8f}" for value in values) + "]"


def _normalize(values: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in values))
    if norm == 0:
        return values
    return [value / norm for value in values]


class DashScopeEmbedder:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        dimensions: int,
        timeout: float = 60.0,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._dimensions = dimensions
        self._client = httpx.Client(timeout=timeout)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(texts), 10):
            batch = list(texts[start : start + 10])
            try:
                response = self._client.post(
                    f"{self._base_url}/embeddings",
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": self._model,
                        "input": batch,
                        "dimensions": self._dimensions,
                        "encoding_format": "float",
                    },
                )
                response.raise_for_status()
                payload = response.json()
            except Exception as exc:
                raise EmbeddingError(f"Embedding request failed: {exc}") from exc

            data = payload.get("data")
            if not isinstance(data, list):
                raise EmbeddingError("Embedding response has no data array")
            data = sorted(data, key=lambda item: int(item.get("index", 0)))
            for item in data:
                embedding = item.get("embedding")
                if not isinstance(embedding, list) or len(embedding) != self._dimensions:
                    raise EmbeddingError(
                        f"Expected {self._dimensions} dimensions, got "
                        f"{len(embedding) if isinstance(embedding, list) else 'invalid'}"
                    )
                vectors.append(_normalize([float(value) for value in embedding]))
        if len(vectors) != len(texts):
            raise EmbeddingError("Embedding response count does not match input count")
        return vectors

    def embed_one(self, text: str) -> list[float]:
        return self.embed([text])[0]

    def close(self) -> None:
        self._client.close()


class HashEmbedder:
    """Deterministic offline embedder used by tests and seed smoke runs."""

    def __init__(self, dimensions: int = 1024) -> None:
        self._dimensions = dimensions

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]

    def embed_one(self, text: str) -> list[float]:
        return self._embed_one(text)

    def _embed_one(self, text: str) -> list[float]:
        values = [0.0] * self._dimensions
        normalized = "".join(text.lower().split())
        if not normalized:
            return values
        tokens = [normalized[i : i + 2] for i in range(max(1, len(normalized) - 1))]
        for token in tokens:
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            index = int.from_bytes(digest[:4], "big") % self._dimensions
            sign = -1.0 if digest[4] & 1 else 1.0
            values[index] += sign
        return _normalize(values)

    def close(self) -> None:
        return None

