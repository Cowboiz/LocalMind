from typing import Annotated

from fastapi import APIRouter, Depends

from localmind import __version__
from localmind.api.deps import get_llm_client, get_settings
from localmind.api.schemas import HealthResponse
from localmind.config import Settings
from localmind.llm.ollama_client import LLMClient, LLMUnavailableError, model_is_available

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
def health(
    settings: Annotated[Settings, Depends(get_settings)],
    llm: Annotated[LLMClient, Depends(get_llm_client)],
) -> HealthResponse:
    """Always 200; 'degraded' tells the UI that Ollama is down."""
    try:
        installed = llm.list_models()
    except LLMUnavailableError:
        return HealthResponse(
            status="degraded",
            ollama="down",
            chat_model_available=False,
            embed_model_available=False,
            version=__version__,
        )
    return HealthResponse(
        status="ok",
        ollama="up",
        chat_model_available=model_is_available(settings.chat_model, installed),
        embed_model_available=model_is_available(settings.embed_model, installed),
        version=__version__,
    )
