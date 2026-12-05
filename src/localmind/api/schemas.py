"""Pydantic request/response models for the public API."""

from typing import Annotated, Any, Literal

from pydantic import UUID4, BaseModel, ConfigDict, Field, StringConstraints


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    ollama: Literal["up", "down"]
    chat_model_available: bool
    embed_model_available: bool
    version: str


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    mode: Literal["chat", "rag"] = "chat"
    conversation_id: UUID4 | None = None
    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None = None
    top_k: int = Field(default=5, strict=True, ge=1, le=20)
    document_ids: list[UUID4] | None = Field(default=None, max_length=50)


class CitationResponse(BaseModel):
    source_index: int
    document_id: str | None
    document_path: str
    page: int | None
    chunk_id: str
    score: float
    snippet: str


class ChatResponse(BaseModel):
    conversation_id: str
    message_id: str
    answer: str
    model: str
    grounded: Literal[False] = False
    citations: list[CitationResponse] = Field(default_factory=list)
    created_at: str


class ModelResponse(BaseModel):
    name: str
    size_bytes: int


class ModelsResponse(BaseModel):
    models: list[ModelResponse]
    default_chat_model: str
    embed_model: str


class ConversationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    message_count: int
    created_at: str
    updated_at: str


class ConversationsResponse(BaseModel):
    items: list[ConversationResponse]
    total: int


class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    role: Literal["user", "assistant"]
    mode: Literal["chat", "rag", "code_explain", "code_review"]
    content: str
    model: str | None
    citations: list[CitationResponse] = Field(default_factory=list)
    created_at: str


class MessagesResponse(BaseModel):
    conversation_id: str
    items: list[MessageResponse]


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = {}


class ErrorResponse(BaseModel):
    error: ErrorBody
