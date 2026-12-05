from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from localmind.api.deps import get_chat_service, get_llm_client, get_settings
from localmind.api.schemas import ChatRequest, ChatResponse, ModelResponse, ModelsResponse
from localmind.config import Settings
from localmind.llm.ollama_client import LLMClient
from localmind.services.chat_service import ChatService

router = APIRouter(tags=["chat"])


@router.post("/chat")
def chat(
    request: ChatRequest, service: Annotated[ChatService, Depends(get_chat_service)]
) -> ChatResponse:
    if request.mode == "rag":
        raise HTTPException(status_code=501, detail="RAG mode is unavailable.")
    conversation_id = str(request.conversation_id) if request.conversation_id is not None else None
    result = service.send(request.message, conversation_id, request.model)
    return ChatResponse(
        conversation_id=result.exchange.conversation_id,
        message_id=result.exchange.message_id,
        answer=result.answer,
        model=result.model,
        created_at=result.exchange.created_at,
    )


@router.get("/models")
def models(
    settings: Annotated[Settings, Depends(get_settings)],
    llm: Annotated[LLMClient, Depends(get_llm_client)],
) -> ModelsResponse:
    return ModelsResponse(
        models=[ModelResponse(name=m.name, size_bytes=m.size_bytes) for m in llm.list_models()],
        default_chat_model=settings.chat_model,
        embed_model=settings.embed_model,
    )
