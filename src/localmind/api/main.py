"""FastAPI app factory. Run with:

    uvicorn localmind.api.main:create_app --factory --host 127.0.0.1 --port 8000
"""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from hmac import compare_digest

from fastapi import FastAPI, Request, Response
from fastapi.telemetry import TelemetryConfig
from starlette.middleware.trustedhost import TrustedHostMiddleware

from localmind import __version__
from localmind.api.errors import error_response, register_error_handlers
from localmind.api.routes import chat, health
from localmind.config import Settings
from localmind.llm.ollama_client import LLMClient, OllamaClient
from localmind.services.chat_service import ChatService
from localmind.storage.db import initialize
from localmind.storage.repositories import ConversationRepository

API_PREFIX = "/api/v1"

# Rejects requests whose Host header is not local (protects against DNS rebinding).
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]

# FastAPI's built-in OpenTelemetry is turned off explicitly so that environment variables
# (e.g. FASTAPI_OTEL_AUTO_CONFIGURE=true) can never enable OTLP export of request data.
TELEMETRY_DISABLED: TelemetryConfig = {
    "tracing": False,
    "metrics": False,
    "logs": False,
    "operation_spans": False,
    "auto_configure": False,
}

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, llm_client: LLMClient | None = None) -> FastAPI:
    settings = settings or Settings()
    llm_client = llm_client or OllamaClient(
        base_url=settings.ollama_base_url,
        timeout_seconds=settings.ollama_timeout_seconds,
        chat_timeout_seconds=settings.ollama_chat_timeout_seconds,
    )
    db_path = settings.data_dir / "localmind.db"
    repository = ConversationRepository(db_path)
    api_token = settings.api_token.get_secret_value().encode("utf-8")

    for dir_id, path in settings.missing_approved_dirs().items():
        logger.warning("Approved directory %r does not exist: %s", dir_id, path)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        initialize(db_path)
        yield

    app = FastAPI(
        title="LocalMind API", version=__version__, lifespan=lifespan, telemetry=TELEMETRY_DISABLED
    )
    app.state.settings = settings
    app.state.llm_client = llm_client
    app.state.chat_service = ChatService(
        repository,
        llm_client,
        settings.chat_model,
        history_max_messages=settings.history_max_messages,
        history_max_chars=settings.history_max_chars,
    )

    @app.middleware("http")
    async def check_api_request(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path.startswith(f"{API_PREFIX}/"):
            supplied = request.headers.get("X-LocalMind-Token", "").encode("utf-8")
            if api_token and not compare_digest(api_token, supplied):
                return error_response(401, "UNAUTHORIZED", "Missing or invalid LocalMind token.")
            has_body = request.headers.get("content-length", "0") != "0" or (
                "transfer-encoding" in request.headers
            )
            media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if has_body and media_type != "application/json":
                return error_response(
                    415, "UNSUPPORTED_MEDIA_TYPE", "Send Content-Type: application/json."
                )
        return await call_next(request)

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)
    register_error_handlers(app)
    app.include_router(health.router, prefix=API_PREFIX)
    app.include_router(chat.router, prefix=API_PREFIX)
    return app
