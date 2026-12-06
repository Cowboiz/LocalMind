"""Thin client for the local Ollama HTTP API."""

from dataclasses import dataclass
from typing import Literal, Protocol, TypedDict

import httpx

from localmind.llm.normalize import normalize_model_output


class LLMUnavailableError(Exception):
    """Raised when Ollama cannot be reached or returns an unexpected response."""


class LLMTimeoutError(LLMUnavailableError):
    """Raised when Ollama does not respond within the configured timeout."""


class ModelNotFoundError(LLMUnavailableError):
    """Raised when a requested model is unavailable locally."""


class ChatMessage(TypedDict):
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class ModelInfo:
    name: str
    size_bytes: int


class LLMClient(Protocol):
    """What the rest of the app needs from an LLM provider. Tests use a fake."""

    def list_models(self) -> list[ModelInfo]: ...

    def chat(self, model: str, messages: list[ChatMessage]) -> str: ...


def model_is_available(model: str, installed: list[ModelInfo]) -> bool:
    """Match Ollama naming: 'bge-m3' is installed as 'bge-m3:latest'."""
    wanted = model if ":" in model.rsplit("/", 1)[-1] else f"{model}:latest"
    return any(m.name == wanted or m.name == model for m in installed)


def _uses_cloud_tag(name: str) -> bool:
    tag = name.rsplit("/", 1)[-1].partition(":")[2].lower()
    return tag == "cloud" or tag.endswith("-cloud")


class OllamaClient:
    def __init__(
        self, base_url: str, timeout_seconds: float, *, chat_timeout_seconds: float | None = None
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._chat_timeout = (
            timeout_seconds if chat_timeout_seconds is None else chat_timeout_seconds
        )

    def list_models(self) -> list[ModelInfo]:
        try:
            response = httpx.get(
                f"{self._base_url}/api/tags", timeout=self._timeout, trust_env=False
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.ConnectTimeout, httpx.ConnectError):
            raise LLMUnavailableError("Cannot reach Ollama. Is Ollama running?") from None
        except httpx.TimeoutException:
            raise LLMTimeoutError("Ollama timed out listing models.") from None
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            raise LLMUnavailableError("Cannot reach Ollama. Is Ollama running?") from None

        models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            raise LLMUnavailableError("Unexpected response from Ollama /api/tags.")
        installed = []
        for entry in models:
            if not isinstance(entry, dict):
                raise LLMUnavailableError("Unexpected response from Ollama /api/tags.")
            if entry.get("remote_model") or entry.get("remote_host"):
                continue
            name, size = entry.get("name"), entry.get("size")
            if not isinstance(name, str) or not name or type(size) is not int or size < 0:
                raise LLMUnavailableError("Unexpected response from Ollama /api/tags.")
            if not _uses_cloud_tag(name):
                installed.append(ModelInfo(name=name, size_bytes=size))
        return installed

    def chat(self, model: str, messages: list[ChatMessage]) -> str:
        if _uses_cloud_tag(model):
            raise ModelNotFoundError("Cloud models are unavailable.")
        try:
            response = httpx.post(
                f"{self._base_url}/api/chat",
                json={"model": model, "messages": messages, "stream": False, "think": False},
                timeout=self._chat_timeout,
                trust_env=False,
            )
            if response.status_code == 404:
                problem = response.json()
                error = problem.get("error") if isinstance(problem, dict) else None
                if isinstance(error, str):
                    error = error.lower()
                    if "model" in error and "not found" in error:
                        raise ModelNotFoundError("Ollama could not find the model.")
            response.raise_for_status()
            payload = response.json()
            if isinstance(payload, dict) and payload.get("done") is False:
                raise LLMUnavailableError("The model returned an incomplete answer.")
            message = payload.get("message") if isinstance(payload, dict) else None
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, str):
                raise ValueError("Ollama did not return an answer.")
            answer = normalize_model_output(content, model)
            if not answer:
                raise LLMUnavailableError("The model returned no final answer.")
            answer.encode("utf-8")
        except (httpx.ConnectTimeout, httpx.ConnectError):
            raise LLMUnavailableError("Cannot reach Ollama. Is Ollama running?") from None
        except httpx.TimeoutException:
            raise LLMTimeoutError("Ollama timed out generating an answer.") from None
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            raise LLMUnavailableError("Ollama could not generate an answer.") from None

        return answer
