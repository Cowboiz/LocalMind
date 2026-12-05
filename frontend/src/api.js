/**
 * LocalMind REST API v1 Client (docs/API.md).
 *
 * Strictly enforces:
 * - Content-Type: application/json on requests with a body
 * - Optional X-LocalMind-Token header
 * - Exact request schemas (extra="forbid" compatibility)
 * - Structured error parsing ({ error: { code, message, details } })
 * - Automatic fallback to MockBackend when in "auto" mode and backend/M1 routes are unavailable
 */

import { MockBackend } from "./mockBackend.js";

export class LocalMindApiError extends Error {
  /**
   * @param {{ status: number, code: string, message: string, details?: Record<string, unknown>, isNetworkError?: boolean }} params
   */
  constructor({ status, code, message, details = {}, isNetworkError = false }) {
    super(message);
    this.name = "LocalMindApiError";
    this.status = status;
    this.code = code;
    this.details = details;
    this.isNetworkError = isNetworkError;
  }
}

export function formatActionableError(error) {
  if (!(error instanceof LocalMindApiError)) {
    return {
      code: "UNEXPECTED_ERROR",
      title: "Unexpected error",
      message: error?.message || "Something went wrong. Please try again.",
    };
  }

  switch (error.code) {
    case "LLM_UNAVAILABLE":
    case "SERVICE_UNAVAILABLE":
      return {
        code: error.code,
        title: "Local LLM unavailable",
        message: `${error.message} Make sure Ollama is running locally (127.0.0.1:11434) and the selected model is pulled via \`ollama pull <model>\`.`,
      };
    case "UNAUTHORIZED":
      return {
        code: error.code,
        title: "API token required",
        message:
          "The backend rejected the request (401). Set the matching X-LocalMind-Token in Connection Settings.",
      };
    case "VALIDATION_ERROR":
      return {
        code: error.code,
        title: "Invalid request",
        message: error.message || "Please check your message length (1–8,000 characters) and parameters.",
      };
    case "PAYLOAD_TOO_LARGE":
      return {
        code: error.code,
        title: "Input exceeds size limit",
        message: error.message || "The submitted content exceeds the maximum allowed size.",
      };
    case "NETWORK_ERROR":
      return {
        code: error.code,
        title: "Cannot reach LocalMind API",
        message:
          "Could not connect to the FastAPI backend at 127.0.0.1:8000. Start `scripts\\run_api.ps1` or switch Connection Mode to Auto / Mock.",
      };
    default:
      return {
        code: error.code || `HTTP_${error.status}`,
        title: `Request failed (${error.code || error.status})`,
        message: error.message || "The server returned an unexpected error.",
      };
  }
}

export class LocalMindApiClient {
  /**
   * @param {{
   *   baseUrl?: string,
   *   connectionMode?: "auto" | "mock" | "live",
   *   token?: string,
   *   fetchImpl?: typeof fetch,
   *   mockBackend?: MockBackend
   * }} options
   */
  constructor(options = {}) {
    this.baseUrl = (options.baseUrl || "/api/v1").replace(/\/+$/, "");
    this.connectionMode = options.connectionMode || "auto";
    this.token = options.token || "";
    this.fetchImpl = options.fetchImpl || globalThis.fetch?.bind(globalThis);
    this.mockBackend = options.mockBackend || new MockBackend();
    this.usingMockFallback = this.connectionMode === "mock";
    this.fallbackReason = this.connectionMode === "mock" ? "Mock mode selected" : null;
  }

  setConnectionMode(mode) {
    this.connectionMode = mode;
    if (mode === "mock") {
      this.usingMockFallback = true;
      this.fallbackReason = "Mock mode selected";
    } else if (mode === "live") {
      this.usingMockFallback = false;
      this.fallbackReason = null;
    } else {
      // Reset fallback probe when switching back to auto
      this.usingMockFallback = false;
      this.fallbackReason = null;
    }
  }

  setToken(token) {
    this.token = (token || "").trim();
  }

  _headers(hasBody) {
    /** @type {Record<string, string>} */
    const headers = {
      Accept: "application/json",
    };
    if (hasBody) {
      headers["Content-Type"] = "application/json";
    }
    if (this.token) {
      headers["X-LocalMind-Token"] = this.token;
    }
    return headers;
  }

  async _request(path, { method = "GET", body = undefined } = {}) {
    if (!this.fetchImpl) {
      throw new LocalMindApiError({
        status: 0,
        code: "NETWORK_ERROR",
        message: "Fetch API is unavailable in this environment.",
        isNetworkError: true,
      });
    }

    const hasBody = body !== undefined;
    let response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}${path}`, {
        method,
        headers: this._headers(hasBody),
        body: hasBody ? JSON.stringify(body) : undefined,
      });
    } catch (err) {
      throw new LocalMindApiError({
        status: 0,
        code: "NETWORK_ERROR",
        message: err?.message || "Network connection failed.",
        isNetworkError: true,
      });
    }

    if (response.status === 204) {
      return null;
    }

    let parsed = null;
    const text = await response.text();
    if (text) {
      try {
        parsed = JSON.parse(text);
      } catch {
        parsed = null;
      }
    }

    if (!response.ok) {
      // Proxy gateway error when FastAPI backend process is not running
      if (response.status === 502 && parsed?.error?.code === "BACKEND_UNREACHABLE") {
        throw new LocalMindApiError({
          status: 502,
          code: "NETWORK_ERROR",
          message: parsed.error.message || "LocalMind API backend is not running.",
          details: parsed.error.details || {},
          isNetworkError: true,
        });
      }

      const apiErr = parsed?.error;
      throw new LocalMindApiError({
        status: response.status,
        code: apiErr?.code || `HTTP_${response.status}`,
        message: apiErr?.message || `HTTP ${response.status}`,
        details: apiErr?.details || {},
      });
    }

    return parsed;
  }

  _shouldFallbackOnEndpointError(err) {
    if (this.connectionMode !== "auto") {
      return false;
    }
    if (!(err instanceof LocalMindApiError)) {
      return false;
    }
    // Fallback if backend is unreachable OR endpoint is not yet implemented in M0 (404 NOT_FOUND)
    return err.isNetworkError || err.status === 404;
  }

  _activateMockFallback(reason) {
    this.usingMockFallback = true;
    this.fallbackReason = reason;
  }

  async _withFallback(liveFn, mockFn, endpointLabel) {
    if (this.connectionMode === "mock" || (this.connectionMode === "auto" && this.usingMockFallback)) {
      try {
        return await mockFn();
      } catch (mockErr) {
        throw this._normalizeMockError(mockErr);
      }
    }

    try {
      return await liveFn();
    } catch (err) {
      if (this._shouldFallbackOnEndpointError(err)) {
        const reason = err.isNetworkError
          ? "Backend API unreachable — using local mock responses"
          : `Backend ${endpointLabel} not implemented yet (M0) — using local mock responses`;
        this._activateMockFallback(reason);
        try {
          return await mockFn();
        } catch (mockErr) {
          throw this._normalizeMockError(mockErr);
        }
      }
      throw err;
    }
  }

  _normalizeMockError(err) {
    if (err instanceof LocalMindApiError) {
      return err;
    }
    return new LocalMindApiError({
      status: err?.status || 500,
      code: err?.code || "INTERNAL_ERROR",
      message: err?.message || "Mock backend error",
      details: err?.details || {},
    });
  }

  async health() {
    if (this.connectionMode === "mock") {
      return this.mockBackend.health();
    }
    try {
      return await this._request("/health");
    } catch (err) {
      if (this.connectionMode === "auto" && err instanceof LocalMindApiError && err.isNetworkError) {
        this._activateMockFallback("Backend API unreachable — using local mock responses");
        return this.mockBackend.health();
      }
      throw err;
    }
  }

  async listModels() {
    return this._withFallback(
      () => this._request("/models"),
      () => this.mockBackend.listModels(),
      "GET /models"
    );
  }

  async listDocuments({ status = "indexed", limit = 50, offset = 0 } = {}) {
    const params = new URLSearchParams();
    if (status) params.set("status", status);
    params.set("limit", String(limit));
    params.set("offset", String(offset));

    return this._withFallback(
      () => this._request(`/documents?${params.toString()}`),
      () => this.mockBackend.listDocuments({ status, limit, offset }),
      "GET /documents"
    );
  }

  async listConversations({ limit = 20, offset = 0 } = {}) {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
    });
    return this._withFallback(
      () => this._request(`/conversations?${params.toString()}`),
      () => this.mockBackend.listConversations({ limit, offset }),
      "GET /conversations"
    );
  }

  async getConversationMessages(conversationId) {
    if (this.connectionMode === "mock" || (this.connectionMode === "auto" && this.usingMockFallback)) {
      try {
        return await this.mockBackend.getConversationMessages(conversationId);
      } catch (err) {
        throw this._normalizeMockError(err);
      }
    }
    // Note: on a live backend, 404 for a specific conversation ID is a real NOT_FOUND unless the route itself isn't mounted.
    return this._request(`/conversations/${encodeURIComponent(conversationId)}/messages`);
  }

  async deleteConversation(conversationId) {
    if (this.connectionMode === "mock" || (this.connectionMode === "auto" && this.usingMockFallback)) {
      try {
        await this.mockBackend.deleteConversation(conversationId);
        return;
      } catch (err) {
        throw this._normalizeMockError(err);
      }
    }
    await this._request(`/conversations/${encodeURIComponent(conversationId)}`, {
      method: "DELETE",
    });
  }

  /**
   * Sends a chat or RAG request strictly conforming to POST /api/v1/chat (docs/API.md).
   * Only approved fields are included so Pydantic `extra="forbid"` never rejects valid calls.
   *
   * @param {{
   *   message: string,
   *   mode?: "chat" | "rag",
   *   conversationId?: string | null,
   *   model?: string | null,
   *   topK?: number,
   *   documentIds?: string[] | null
   * }} input
   */
  async sendChat(input) {
    const mode = input.mode || "chat";
    const trimmed = typeof input.message === "string" ? input.message.trim() : "";

    if (!trimmed) {
      throw new LocalMindApiError({
        status: 400,
        code: "VALIDATION_ERROR",
        message: "Message must not be empty.",
      });
    }
    if (trimmed.length > 8000) {
      throw new LocalMindApiError({
        status: 400,
        code: "VALIDATION_ERROR",
        message: `Message exceeds the 8,000-character limit (${trimmed.length.toLocaleString()} characters).`,
      });
    }

    /** @type {Record<string, unknown>} */
    const body = {
      message: trimmed,
      mode,
      conversation_id: input.conversationId ?? null,
      model: input.model ?? null,
    };

    if (mode === "rag") {
      const topK = Number(input.topK ?? 5);
      body.top_k = Math.min(20, Math.max(1, Number.isFinite(topK) ? Math.trunc(topK) : 5));
      if (Array.isArray(input.documentIds) && input.documentIds.length > 0) {
        body.document_ids = input.documentIds.slice(0, 50);
      } else {
        body.document_ids = null;
      }
    }

    return this._withFallback(
      () => this._request("/chat", { method: "POST", body }),
      () => this.mockBackend.sendChat(body),
      "POST /chat"
    );
  }
}
