"""HTTP client used by the Streamlit UI. The UI never touches DB, vectors or files directly."""

import os
from typing import Any

import httpx

DEFAULT_API_URL = "http://127.0.0.1:8000"


class ApiError(Exception):
    """Raised when the LocalMind API is unreachable or returns an error."""


class LocalMindApi:
    def __init__(self, base_url: str | None = None, timeout_seconds: float = 10.0) -> None:
        url = base_url or os.environ.get("LOCALMIND_API_URL", DEFAULT_API_URL)
        self._base_url = url.rstrip("/") + "/api/v1"
        self._timeout = timeout_seconds

    def health(self) -> dict[str, Any]:
        try:
            response = httpx.get(f"{self._base_url}/health", timeout=self._timeout)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise ApiError(f"Cannot reach LocalMind API at {self._base_url}: {exc}") from exc
        data: dict[str, Any] = response.json()
        return data
