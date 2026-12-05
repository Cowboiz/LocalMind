"""FastAPI app factory. Run with:

    uvicorn localmind.api.main:create_app --factory --host 127.0.0.1 --port 8000
"""

import logging

from fastapi import FastAPI
from fastapi.telemetry import TelemetryConfig
from starlette.middleware.trustedhost import TrustedHostMiddleware

from localmind import __version__
from localmind.api.errors import register_error_handlers
from localmind.api.routes import health
from localmind.config import Settings
from localmind.llm.ollama_client import LLMClient, OllamaClient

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
        base_url=settings.ollama_base_url, timeout_seconds=settings.ollama_timeout_seconds
    )

    for dir_id, path in settings.missing_approved_dirs().items():
        logger.warning("Approved directory %r does not exist: %s", dir_id, path)

    app = FastAPI(title="LocalMind API", version=__version__, telemetry=TELEMETRY_DISABLED)
    app.state.settings = settings
    app.state.llm_client = llm_client

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)
    register_error_handlers(app)
    app.include_router(health.router, prefix=API_PREFIX)
    return app
