/**
 * LocalMind REST API v1 Client (docs/API_CONTRACT.md).
 *
 * Strictly enforces:
 * - Content-Type: application/json on requests with a body
 * - Optional X-LocalMind-Token header
 * - Per-call timeouts: 130s for POST /chat, 10s for all other endpoints (ARCHITECTURE.md §4.1a)
 * - Exact CHAT request schema { message, mode, conversation_id, model } (extra="forbid" safe)
 * - Structured error parsing into LocalMindApiError(status, code, message, details)
 * - Clients branch strictly on `error.code` (never `error.message`)
 * - Smart capability-aware fallback to MockBackend when backend or specific M1b/M4 routes are not ready
 */

import { MockBackend } from "./mockBackend.js";

export const CHAT_TIMEOUT_MS = 130_000;
export const DEFAULT_TIMEOUT_MS = 10_000;
const MODEL_NAME_REGEX = /^[\w.\-:/]+$/;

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
      return {
        code: error.code,
        title: "Local LLM unavailable",
        message: `${error.message} Ensure Ollama is running on 127.0.0.1:11434 and the configured default model is pulled (\`ollama pull <model>\`).`,
      };
    case "LLM_TIMEOUT":
      return {
        code: error.code,
        title: "Model generation timed out",
        message: `${error.message} Try a shorter prompt or a smaller local model, then click Retry.`,
      };
    case "MODEL_NOT_FOUND":
      return {
        code: error.code,
        title: "Selected model is not installed",
        message: `${error.message} Pull it locally with \`ollama pull <model>\` or pick an installed model.`,
      };
    case "NOT_IMPLEMENTED":
      return {
        code: error.code,
        title: "Feature not available on backend yet",
        message: `${error.message} Switch to Plain Chat mode, or switch Backend Source to Mock Responses to preview Document Q&A.`,
      };
    case "NOT_FOUND":
      return {
        code: error.code,
        title: "Conversation not found",
        message:
          "This conversation no longer exists on the server. Start a new conversation to continue.",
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
        message:
          error.message ||
          "Please check your message length (1–8,000 characters after trim) and model selection.",
      };
    case "API_UNREACHABLE":
      return {
        code: error.code,
        title: "Cannot reach LocalMind API",
        message:
          "Could not connect to the FastAPI backend at 127.0.0.1:8000. Start `scripts\\run_api.ps1` or switch Backend Source to Auto / Mock.",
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
   *   mockBackend?: MockBackend,
   *   chatTimeoutMs?: number,
   *   defaultTimeoutMs?: number
   * }} options
   */
  constructor(options = {}) {
    this.baseUrl = (options.baseUrl || "/api/v1").replace(/\/+$/, "");
    this.connectionMode = options.connectionMode || "auto";
    this.token = options.token || "";
    this.fetchImpl = options.fetchImpl || globalThis.fetch?.bind(globalThis);
    this.mockBackend = options.mockBackend || new MockBackend();
    this.chatTimeoutMs = options.chatTimeoutMs ?? CHAT_TIMEOUT_MS;
    this.defaultTimeoutMs = options.defaultTimeoutMs ?? DEFAULT_TIMEOUT_MS;

    this.usingMockFallback = this.connectionMode === "mock";
    this.usingConversationsFallback = this.connectionMode === "mock";
    this.fallbackReason = this.connectionMode === "mock" ? "Mock mode selected" : null;
  }

  setConnectionMode(mode) {
    this.connectionMode = mode;
    if (mode === "mock") {
      this.usingMockFallback = true;
      this.usingConversationsFallback = true;
      this.fallbackReason = "Mock mode selected";
    } else {
      this.usingMockFallback = false;
      this.usingConversationsFallback = false;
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

  async _request(path, { method = "GET", body = undefined, timeoutMs = this.defaultTimeoutMs } = {}) {
    if (!this.fetchImpl) {
      throw new LocalMindApiError({
        status: 0,
        code: "API_UNREACHABLE",
        message: "Fetch API is unavailable in this environment.",
        isNetworkError: true,
      });
    }

    const hasBody = body !== undefined;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);

    let response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}${path}`, {
        method,
        headers: this._headers(hasBody),
        body: hasBody ? JSON.stringify(body) : undefined,
        signal: controller.signal,
      });
    } catch (err) {
      if (err?.name === "AbortError") {
        throw new LocalMindApiError({
          status: 504,
          code: "LLM_TIMEOUT",
          message: `Request timed out after ${Math.round(timeoutMs / 1000)}s.`,
        });
      }
      throw new LocalMindApiError({
        status: 0,
        code: "API_UNREACHABLE",
        message: err?.message || "Network connection failed.",
        isNetworkError: true,
      });
    } finally {
      clearTimeout(timer);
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
          code: "API_UNREACHABLE",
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

  _shouldFallbackChatOrModels(err) {
    if (this.connectionMode !== "auto") {
      return false;
    }
    if (!(err instanceof LocalMindApiError)) {
      return false;
    }
    // Fallback if backend is unreachable OR core chat/models route is not mounted yet (404 on M0)
    return err.isNetworkError || err.status === 404;
  }

  _activateMockFallback(reason) {
    this.usingMockFallback = true;
    this.usingConversationsFallback = true;
    this.fallbackReason = reason;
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
      return await this._request("/health", { timeoutMs: this.defaultTimeoutMs });
    } catch (err) {
      if (this.connectionMode === "auto" && err instanceof LocalMindApiError && err.isNetworkError) {
        this._activateMockFallback("Backend API unreachable — using local mock responses");
        return this.mockBackend.health();
      }
      throw err;
    }
  }

  async listModels() {
    if (this.connectionMode === "mock" || (this.connectionMode === "auto" && this.usingMockFallback)) {
      return this.mockBackend.listModels();
    }
    try {
      return await this._request("/models", { timeoutMs: this.defaultTimeoutMs });
    } catch (err) {
      if (this._shouldFallbackChatOrModels(err)) {
        const reason = err.isNetworkError
          ? "Backend API unreachable — using local mock responses"
          : "Backend GET /models not mounted yet (M0) — using local mock responses";
        this._activateMockFallback(reason);
        return this.mockBackend.listModels();
      }
      throw err;
    }
  }

  async listConversations({ limit = 20, offset = 0 } = {}) {
    if (
      this.connectionMode === "mock" ||
      (this.connectionMode === "auto" && (this.usingMockFallback || this.usingConversationsFallback))
    ) {
      return this.usingMockFallback
        ? this.mockBackend.listConversations({ limit, offset })
        : { items: [], total: 0 };
    }

    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
    });

    try {
      return await this._request(`/conversations?${params.toString()}`, {
        timeoutMs: this.defaultTimeoutMs,
      });
    } catch (err) {
      if (this.connectionMode === "auto" && err instanceof LocalMindApiError) {
        if (err.isNetworkError) {
          this._activateMockFallback("Backend API unreachable — using local mock responses");
          return this.mockBackend.listConversations({ limit, offset });
        }
        if (err.status === 404) {
          // M1 live backend is running, while M1b /conversations endpoint is not mounted yet.
          // Keep live /chat and /models active!
          this.usingConversationsFallback = true;
          return { items: [], total: 0 };
        }
      }
      throw err;
    }
  }

  async getConversationMessages(conversationId) {
    if (this.connectionMode === "mock" || (this.connectionMode === "auto" && this.usingMockFallback)) {
      try {
        return await this.mockBackend.getConversationMessages(conversationId);
      } catch (err) {
        throw this._normalizeMockError(err);
      }
    }
    return this._request(`/conversations/${encodeURIComponent(conversationId)}/messages`, {
      timeoutMs: this.defaultTimeoutMs,
    });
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
      timeoutMs: this.defaultTimeoutMs,
    });
  }

  /**
   * Sends a chat or RAG request strictly conforming to POST /api/v1/chat (docs/API_CONTRACT.md).
   * Only { message, mode, conversation_id, model } are sent so Pydantic `extra="forbid"` never fails.
   *
   * @param {{
   *   message: string,
   *   mode?: "chat" | "rag",
   *   conversationId?: string | null,
   *   model?: string | null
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

    const model = input.model ? String(input.model).trim() : null;
    if (model && (model.length > 100 || !MODEL_NAME_REGEX.test(model))) {
      throw new LocalMindApiError({
        status: 400,
        code: "VALIDATION_ERROR",
        message: "Invalid model identifier.",
      });
    }

    const body = {
      message: trimmed,
      mode,
      conversation_id: input.conversationId ?? null,
      model,
    };

    if (this.connectionMode === "mock" || (this.connectionMode === "auto" && this.usingMockFallback)) {
      try {
        return await this.mockBackend.sendChat(body);
      } catch (mockErr) {
        throw this._normalizeMockError(mockErr);
      }
    }

    try {
      return await this._request("/chat", {
        method: "POST",
        body,
        timeoutMs: this.chatTimeoutMs,
      });
    } catch (err) {
      // Fall back to mock on unreachable backend or unmounted POST /chat (404 when conversationId is null)
      if (
        this.connectionMode === "auto" &&
        err instanceof LocalMindApiError &&
        (err.isNetworkError || (err.status === 404 && !body.conversation_id))
      ) {
        const reason = err.isNetworkError
          ? "Backend API unreachable — using local mock responses"
          : "Backend POST /chat not mounted yet (M0) — using local mock responses";
        this._activateMockFallback(reason);
        try {
          return await this.mockBackend.sendChat(body);
        } catch (mockErr) {
          throw this._normalizeMockError(mockErr);
        }
      }
      throw err;
    }
  }
}
