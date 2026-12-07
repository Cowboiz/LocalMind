"""Validate API request headers and bound body reads before routing.

Order: browser-origin policy (403) -> token (401) -> body size/type (413/415). The Host header
is checked earlier by TrustedHostMiddleware (400).
"""

from hmac import compare_digest

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from localmind.api.errors import error_response

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
ALLOWED_FETCH_SITES = frozenset({"same-origin", "none"})


class APIRequestMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        path_prefix: str,
        api_token: bytes,
        max_bytes: int,
        trusted_origins: frozenset[str] = frozenset(),
    ) -> None:
        self.app = app
        self.path_prefix = path_prefix
        self.api_token = api_token
        self.max_bytes = max_bytes
        self.trusted_origins = trusted_origins

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(self.path_prefix):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        rejection = self._check_browser(scope["method"], headers) or self._check_headers(headers)
        if rejection is not None:
            await rejection(scope, receive, send)
            return

        media_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        # Buffer only valid bytes so routes that ignore bodies are covered too.
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                break
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > self.max_bytes:
                await self._payload_too_large()(scope, receive, send)
                return
            if chunk and media_type != "application/json":
                rejection = error_response(
                    415, "UNSUPPORTED_MEDIA_TYPE", "Send Content-Type: application/json."
                )
                await rejection(scope, receive, send)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                message = {"type": "http.request", "body": bytes(body)}
                break

        first_message: Message | None = message

        async def receive_body() -> Message:
            nonlocal first_message
            if first_message is None:
                return await receive()
            replay, first_message = first_message, None
            return replay

        await self.app(scope, receive_body, send)

    def _check_browser(self, method: str, headers: Headers) -> JSONResponse | None:
        """Reject state-changing requests a browser sends on behalf of another site.

        Origin (if present) must be an exact trusted origin; "null" never is. Sec-Fetch-Site (if
        present) must be same-origin or none. A request with neither header is a non-browser
        client: it is not trusted for that reason, the token check below still applies.
        """
        if method.upper() in SAFE_METHODS:
            return None
        origins = headers.getlist("origin")
        sites = headers.getlist("sec-fetch-site")
        if (
            len(origins) > 1
            or len(sites) > 1
            or (origins and origins[0].strip().lower() not in self.trusted_origins)
            or (sites and sites[0].strip().lower() not in ALLOWED_FETCH_SITES)
        ):
            return error_response(
                403,
                "FORBIDDEN_ORIGIN",
                "Cross-origin request rejected. Use the LocalMind page on this machine.",
            )
        return None

    def _check_headers(self, headers: Headers) -> JSONResponse | None:
        supplied = headers.get("X-LocalMind-Token", "").encode("utf-8")
        if self.api_token and not compare_digest(self.api_token, supplied):
            return error_response(401, "UNAUTHORIZED", "Missing or invalid LocalMind token.")

        content_length = headers.get("content-length", "0")
        if not content_length.isascii() or not content_length.isdigit():
            return error_response(400, "VALIDATION_ERROR", "Invalid Content-Length header.")
        # Compare decimal digits directly so very long lengths avoid int conversion limits.
        length = content_length.lstrip("0")
        limit = str(self.max_bytes)
        if (len(length), length) > (len(limit), limit):
            return self._payload_too_large()

        return None

    def _payload_too_large(self) -> JSONResponse:
        return error_response(
            413, "PAYLOAD_TOO_LARGE", "Request body is too large.", {"max_bytes": self.max_bytes}
        )
