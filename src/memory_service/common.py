from __future__ import annotations

from typing import Protocol


class EmbeddingGateway(Protocol):

    def embed(self, texts: list[str], model: str | None = None) -> list[list[float]]: ...


def normalize_name(name: str) -> str:
    return " ".join(name.strip().lower().split())
