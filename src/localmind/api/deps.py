"""Access to shared app dependencies stored on app.state by the app factory."""

from fastapi import Request

from localmind.config import Settings
from localmind.llm.ollama_client import LLMClient
from localmind.services.chat_service import ChatService
from localmind.storage.repositories import ConversationRepository


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_llm_client(request: Request) -> LLMClient:
    client: LLMClient = request.app.state.llm_client
    return client


def get_chat_service(request: Request) -> ChatService:
    service: ChatService = request.app.state.chat_service
    return service


def get_conversation_repository(request: Request) -> ConversationRepository:
    repository: ConversationRepository = request.app.state.conversation_repository
    return repository
