"""Pydantic request/response models for the public API."""

from typing import Any, Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    ollama: Literal["up", "down"]
    chat_model_available: bool
    embed_model_available: bool
    version: str


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = {}


class ErrorResponse(BaseModel):
    error: ErrorBody
