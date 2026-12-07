from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from pydantic import UUID4

from localmind.api.deps import get_conversation_repository
from localmind.api.schemas import (
    ConversationListResponse,
    ConversationSummaryResponse,
    MessageResponse,
    MessagesResponse,
)
from localmind.storage.repositories import ConversationRepository

router = APIRouter(prefix="/conversations", tags=["conversations"])


@router.get("")
def list_conversations(
    repository: Annotated[ConversationRepository, Depends(get_conversation_repository)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ConversationListResponse:
    conversations, total = repository.list_page(limit, offset)
    return ConversationListResponse(
        items=[
            ConversationSummaryResponse.model_validate(item, from_attributes=True)
            for item in conversations
        ],
        total=total,
    )


@router.get("/{id}/messages")
def get_messages(
    id: UUID4,
    repository: Annotated[ConversationRepository, Depends(get_conversation_repository)],
) -> MessagesResponse:
    conversation_id = str(id)
    messages = repository.messages(conversation_id)
    return MessagesResponse(
        conversation_id=conversation_id,
        items=[MessageResponse.model_validate(item, from_attributes=True) for item in messages],
    )


@router.delete("/{id}", status_code=204)
def delete_conversation(
    id: UUID4,
    repository: Annotated[ConversationRepository, Depends(get_conversation_repository)],
) -> Response:
    repository.delete(str(id))
    return Response(status_code=204)
