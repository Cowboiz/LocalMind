from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from localmind.api.main import create_app
from localmind.config import Settings
from localmind.llm.ollama_client import ChatMessage, LLMClient, LLMUnavailableError, ModelInfo

ENV_VARS = [
    "OLLAMA_BASE_URL",
    "LOCALMIND_APPROVED_DIRS",
    "LOCALMIND_ALLOW_REMOTE_OLLAMA",
    "LOCALMIND_CHAT_MODEL",
    "LOCALMIND_EMBED_MODEL",
    "LOCALMIND_OLLAMA_TIMEOUT_SECONDS",
    "LOCALMIND_OLLAMA_CHAT_TIMEOUT_SECONDS",
    "LOCALMIND_DATA_DIR",
    "LOCALMIND_HISTORY_MAX_MESSAGES",
    "LOCALMIND_HISTORY_MAX_CHARS",
    "LOCALMIND_API_TOKEN",
    "LOCALMIND_MAX_REQUEST_BYTES",
    "LOCALMIND_TRUSTED_ORIGINS",
    "LOCALMIND_ENABLE_API_DOCS",
    "LOCALMIND_CHUNK_SIZE",
    "LOCALMIND_CHUNK_OVERLAP",
    "LOCALMIND_MAX_FILE_MB",
    "LOCALMIND_MAX_PDF_PAGES",
    "LOCALMIND_MAX_DISCOVERY_FILES",
]


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Keep the developer's real environment and .env file out of tests."""
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))


# Synthetic credential for tests only (never a real token).
TEST_TOKEN = "synthetic-test-token-0123456789"  # noqa: S105


class FakeLLMClient:
    def __init__(self, models: list[str] | None = None, available: bool = True) -> None:
        self.models = models or []
        self.available = available
        self.chat_calls: list[tuple[str, list[ChatMessage]]] = []

    def list_models(self) -> list[ModelInfo]:
        if not self.available:
            raise LLMUnavailableError("Ollama is down (fake).")
        return [ModelInfo(name=name, size_bytes=1) for name in self.models]

    def chat(self, model: str, messages: list[ChatMessage]) -> str:
        self.chat_calls.append((model, messages))
        return f"Answer {len(self.chat_calls)}"


def make_settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


def make_client(llm: LLMClient, **settings_overrides: Any) -> TestClient:
    app = create_app(settings=make_settings(**settings_overrides), llm_client=llm)
    return TestClient(app, base_url="http://localhost")


@pytest.fixture
def client() -> Iterator[TestClient]:
    llm = FakeLLMClient(models=["qwen2.5:7b-instruct", "bge-m3:latest"])
    with make_client(llm) as test_client:
        yield test_client
