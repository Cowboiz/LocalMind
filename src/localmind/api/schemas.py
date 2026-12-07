"""Pydantic request/response models for the public API."""

from typing import Annotated, Any, Literal

from pydantic import UUID4, BaseModel, ConfigDict, Field, StringConstraints

MODEL_NAME_PATTERN = r"^[\w.\-:/]+$"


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
    model: Annotated[str, StringConstraints(max_length=100, pattern=MODEL_NAME_PATTERN)] | None = (
        None
    )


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
    mode: Literal["chat"] = "chat"
    answer: str
    model: str
    grounded: Literal[False] = False
    citations: list[CitationResponse] = Field(default_factory=list)
    created_at: str


class ConversationSummaryResponse(BaseModel):
    id: str
    title: str
    message_count: int
    created_at: str
    updated_at: str


class ConversationListResponse(BaseModel):
    items: list[ConversationSummaryResponse]
    total: int


class MessageResponse(BaseModel):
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


class ModelResponse(BaseModel):
    name: str
    size_bytes: int


class ModelsResponse(BaseModel):
    models: list[ModelResponse]
    default_chat_model: str
    embed_model: str


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = {}


class ErrorResponse(BaseModel):
    error: ErrorBody
