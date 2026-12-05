from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from localmind.api.main import create_app
from localmind.config import Settings
from localmind.llm.ollama_client import LLMUnavailableError, ModelInfo

ENV_VARS = [
    "OLLAMA_BASE_URL",
    "LOCALMIND_APPROVED_DIRS",
    "LOCALMIND_ALLOW_REMOTE_OLLAMA",
    "LOCALMIND_CHAT_MODEL",
    "LOCALMIND_EMBED_MODEL",
    "LOCALMIND_OLLAMA_TIMEOUT_SECONDS",
]


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """Keep the developer's real environment and .env file out of tests."""
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))


class FakeLLMClient:
    def __init__(self, models: list[str] | None = None, available: bool = True) -> None:
        self.models = models or []
        self.available = available

    def list_models(self) -> list[ModelInfo]:
        if not self.available:
            raise LLMUnavailableError("Ollama is down (fake).")
        return [ModelInfo(name=name, size_bytes=1) for name in self.models]


def make_settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


def make_client(llm: FakeLLMClient, **settings_overrides: Any) -> TestClient:
    app = create_app(settings=make_settings(**settings_overrides), llm_client=llm)
    return TestClient(app, base_url="http://localhost")


@pytest.fixture
def client() -> Iterator[TestClient]:
    llm = FakeLLMClient(models=["qwen2.5:7b-instruct", "bge-m3:latest"])
    with make_client(llm) as test_client:
        yield test_client
