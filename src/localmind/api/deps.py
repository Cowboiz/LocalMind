"""Access to shared app dependencies stored on app.state by the app factory."""

from fastapi import Request

from localmind.config import Settings
from localmind.llm.ollama_client import LLMClient


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_llm_client(request: Request) -> LLMClient:
    client: LLMClient = request.app.state.llm_client
    return client
