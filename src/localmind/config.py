"""Application settings loaded from environment variables and the local .env file."""

import ipaddress
import re
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DIRECTORY_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def is_loopback_host(host: str) -> bool:
    """Return True if the host name or IP address refers to this machine."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class Settings(BaseSettings):
    """Runtime configuration. Approved directories can only be set here, never via the API."""

    model_config = SettingsConfigDict(
        env_prefix="LOCALMIND_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        hide_input_in_errors=True,
    )

    approved_dirs: dict[str, Path] = Field(default_factory=dict)
    ollama_base_url: str = Field(
        default="http://127.0.0.1:11434",
        validation_alias=AliasChoices("OLLAMA_BASE_URL", "ollama_base_url"),
    )
    allow_remote_ollama: bool = False
    chat_model: str = Field(default="qwen2.5:7b-instruct", min_length=1)
    embed_model: str = Field(default="bge-m3", min_length=1)
    ollama_timeout_seconds: float = Field(default=2.0, gt=0, le=60)
    ollama_chat_timeout_seconds: float = Field(default=120.0, gt=0, allow_inf_nan=False)
    history_max_messages: int = Field(default=10, gt=0, le=2**63 - 1)
    history_max_chars: int = Field(default=12000, gt=0)
    data_dir: Path = Path("data")
    api_token: SecretStr = SecretStr("")
    max_request_bytes: int = Field(default=262144, gt=0)
    # Exact browser origins allowed to make state-changing calls *directly* to the API (JSON list).
    # Empty by default: the browser UI goes through frontend/server.mjs, which validates the
    # origin itself and does not forward it.
    trusted_origins: list[str] = Field(default_factory=list)
    # Swagger UI / ReDoc / OpenAPI schema. Off by default (audit F8): those routes are outside
    # /api/v1 (no token check) and Swagger UI/ReDoc load scripts from a public CDN.
    enable_api_docs: bool = False

    @field_validator("api_token")
    @classmethod
    def validate_api_token(cls, value: SecretStr) -> SecretStr:
        token = value.get_secret_value()
        if token and not token.strip():
            raise ValueError(
                "LOCALMIND_API_TOKEN must be empty or contain non-whitespace characters."
            )
        return value

    @field_validator("approved_dirs")
    @classmethod
    def validate_approved_dirs(cls, value: dict[str, Path]) -> dict[str, Path]:
        for dir_id, path in value.items():
            if not DIRECTORY_ID_PATTERN.match(dir_id):
                raise ValueError(
                    f"Invalid approved directory id {dir_id!r}: use lowercase letters, "
                    "digits, '-' or '_' (max 64 chars)."
                )
            raw = str(path)
            if raw.startswith(("\\\\", "//")):
                raise ValueError(
                    f"Approved directory {dir_id!r} must be a local path, "
                    f"not a network/device path: {raw}"
                )
            if not path.is_absolute():
                raise ValueError(
                    f"Approved directory {dir_id!r} must be an absolute path: {raw}"
                )
        return value

    @field_validator("trusted_origins")
    @classmethod
    def validate_trusted_origins(cls, value: list[str]) -> list[str]:
        origins = []
        for origin in value:
            parts = urlsplit(origin)
            exact = f"{parts.scheme}://{parts.netloc}"
            if (
                parts.scheme != "http"
                or not parts.hostname
                or not is_loopback_host(parts.hostname)
                or parts.port is None
                or parts.username is not None
                or parts.password is not None
                or origin != exact
            ):
                raise ValueError(
                    "LOCALMIND_TRUSTED_ORIGINS entries must be exact loopback origins such as "
                    "http://127.0.0.1:4173 (scheme, host and port only)."
                )
            origins.append(exact.lower())
        return origins

    @field_validator("ollama_base_url")
    @classmethod
    def validate_ollama_url_format(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("OLLAMA_BASE_URL must be an http(s) URL with a host.")
        return value.rstrip("/")

    @model_validator(mode="after")
    def validate_ollama_is_local(self) -> "Settings":
        host = urlsplit(self.ollama_base_url).hostname or ""
        if not self.allow_remote_ollama and not is_loopback_host(host):
            raise ValueError(
                f"OLLAMA_BASE_URL points to a non-local host ({host!r}). LocalMind keeps "
                "data on this machine by default. Use http://127.0.0.1:11434, or set "
                "LOCALMIND_ALLOW_REMOTE_OLLAMA=true if you accept sending data to that host."
            )
        return self

    @model_validator(mode="after")
    def require_token_for_document_access(self) -> "Settings":
        # Document access must never be anonymous: fail at startup, before any database or
        # document is opened. Chat-only development (no approved dirs) keeps the token optional.
        if self.approved_dirs and not self.api_token.get_secret_value():
            raise ValueError(
                "LOCALMIND_APPROVED_DIRS is set, so LOCALMIND_API_TOKEN is required. Set a long "
                "random token in .env (see README: API token) and enter the same token in the "
                "UI's Connection Settings."
            )
        return self

    def missing_approved_dirs(self) -> dict[str, Path]:
        """Approved directories that do not currently exist (e.g. unplugged drive)."""
        return {dir_id: p for dir_id, p in self.approved_dirs.items() if not p.is_dir()}
