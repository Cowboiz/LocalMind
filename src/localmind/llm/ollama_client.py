"""Thin client for the local Ollama HTTP API."""

from dataclasses import dataclass
from typing import Protocol

import httpx


class LLMUnavailableError(Exception):
    """Raised when Ollama cannot be reached or returns an unexpected response."""


@dataclass(frozen=True)
class ModelInfo:
    name: str
    size_bytes: int


class LLMClient(Protocol):
    """What the rest of the app needs from an LLM provider. Tests use a fake."""

    def list_models(self) -> list[ModelInfo]: ...


def model_is_available(model: str, installed: list[ModelInfo]) -> bool:
    """Match Ollama naming: 'bge-m3' is installed as 'bge-m3:latest'."""
    wanted = model if ":" in model else f"{model}:latest"
    return any(m.name == wanted or m.name == model for m in installed)


class OllamaClient:
    def __init__(self, base_url: str, timeout_seconds: float) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds

    def list_models(self) -> list[ModelInfo]:
        try:
            response = httpx.get(f"{self._base_url}/api/tags", timeout=self._timeout)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise LLMUnavailableError(
                f"Cannot reach Ollama at {self._base_url}. Is Ollama running?"
            ) from exc

        models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            raise LLMUnavailableError("Unexpected response from Ollama /api/tags.")
        return [
            ModelInfo(name=str(m.get("name", "")), size_bytes=int(m.get("size", 0)))
            for m in models
            if isinstance(m, dict)
        ]
