from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from pydantic import UUID4

from localmind.api.deps import get_conversations
from localmind.api.schemas import (
    ConversationResponse,
    ConversationsResponse,
    MessageResponse,
    MessagesResponse,
)
from localmind.storage.repositories import ConversationRepository

router = APIRouter(prefix="/conversations", tags=["conversations"])
Repository = Annotated[ConversationRepository, Depends(get_conversations)]


@router.get("")
def list_conversations(
    repository: Repository,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ConversationsResponse:
    items, total = repository.list_conversations(limit, offset)
    return ConversationsResponse(
        items=[ConversationResponse.model_validate(item) for item in items], total=total
    )


@router.get("/{id}/messages")
def messages(id: UUID4, repository: Repository) -> MessagesResponse:
    conversation_id = str(id)
    items = repository.messages(conversation_id)
    return MessagesResponse(
        conversation_id=conversation_id,
        items=[MessageResponse.model_validate(item) for item in items],
    )


@router.delete("/{id}", status_code=204)
def delete_conversation(id: UUID4, repository: Repository) -> Response:
    repository.delete(str(id))
    return Response(status_code=204)
