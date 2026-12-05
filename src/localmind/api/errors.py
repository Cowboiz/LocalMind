"""Map all errors to the JSON error format defined in docs/API_CONTRACT.md."""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from localmind.api.schemas import ErrorBody, ErrorResponse
from localmind.llm.ollama_client import LLMTimeoutError, LLMUnavailableError, ModelNotFoundError
from localmind.storage.repositories import ConversationNotFoundError

logger = logging.getLogger(__name__)

HTTP_STATUS_CODES: dict[int, str] = {
    400: "VALIDATION_ERROR",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    415: "UNSUPPORTED_MEDIA_TYPE",
    501: "NOT_IMPLEMENTED",
    503: "SERVICE_UNAVAILABLE",
}


def error_response(
    status_code: int, code: str, message: str, details: dict[str, Any] | None = None
) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message, details=details or {}))
    return JSONResponse(status_code=status_code, content=body.model_dump())


async def _http_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):
        raise exc
    code = HTTP_STATUS_CODES.get(exc.status_code, "HTTP_ERROR")
    return error_response(exc.status_code, code, str(exc.detail))


async def _validation_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):
        raise exc
    errors = []
    for err in exc.errors():
        location = list(err.get("loc", ()))
        if err.get("type") == "extra_forbidden":
            # Unknown field names are also user input and may contain private text.
            location = location[:-1]
        errors.append({"loc": location, "msg": str(err.get("msg", ""))})
    return error_response(400, "VALIDATION_ERROR", "Invalid request.", {"errors": errors})


async def _llm_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, LLMTimeoutError):
        return error_response(
            504, "LLM_TIMEOUT", "Ollama timed out. Retry or increase the configured Ollama timeout."
        )
    if isinstance(exc, ModelNotFoundError):
        return error_response(
            400, "MODEL_NOT_FOUND", "Install the requested Ollama model or select another model."
        )
    return error_response(
        503,
        "LLM_UNAVAILABLE",
        "Check that Ollama is running and the configured model is installed, then retry.",
    )


async def _conversation_not_found_handler(_: Request, _exc: Exception) -> JSONResponse:
    return error_response(404, "NOT_FOUND", "Conversation not found.")


async def _unhandled_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    logger.error("Unhandled error: %s", type(exc).__name__)
    return error_response(500, "INTERNAL_ERROR", "Internal server error.")


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_exception_handler)
    app.add_exception_handler(LLMUnavailableError, _llm_exception_handler)
    app.add_exception_handler(ConversationNotFoundError, _conversation_not_found_handler)
    app.add_exception_handler(Exception, _unhandled_exception_handler)
