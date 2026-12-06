/**
 * Reactive UI state store for LocalMind Chat Interface.
 * Keeps UI state transitions deterministic and unit-testable without DOM dependencies.
 */

import { formatActionableError } from "./api.js";
import { autoTitleFromMessage } from "./mockBackend.js";

export const MAX_MESSAGE_LENGTH = 8000;

export class ChatStore {
  /**
   * @param {import("./api.js").LocalMindApiClient} apiClient
   */
  constructor(apiClient) {
    this.api = apiClient;
    /** @type {Set<(state: ChatStore["state"]) => void>} */
    this.listeners = new Set();

    /**
     * Client-side transcript cache so switching between conversations in the current session
     * works seamlessly even before backend M1b (/conversations) endpoints are mounted.
     * @type {Map<string, Array<Record<string, unknown>>>}
     */
    this._localSessionTranscripts = new Map();

    this.state = {
      // System & connection status
      isInitializing: true,
      health: null,
      connectionMode: apiClient.connectionMode,
      usingMockFallback: apiClient.usingMockFallback,
      fallbackReason: apiClient.fallbackReason,

      // Models
      models: [],
      defaultChatModel: "qwen2.5:7b-instruct",
      selectedModel: "",

      // Conversation list
      conversations: [],
      totalConversations: 0,
      isLoadingConversations: false,
      pendingDeleteId: null,
      isDeletingConversation: false,

      // Active thread & composer
      activeConversationId: null,
      messages: [],
      isLoadingMessages: false,
      mode: "chat",
      draftMessage: "",
      isSending: false,
      pendingUserMessage: null,

      // Error & responsive UI state
      error: null,
      isSidebarOpen: false,
      isSettingsOpen: false,
    };

    /** @type {(() => Promise<void>) | null} */
    this._retryHandler = null;
  }

  subscribe(listener) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  _update(patch) {
    this.state = {
      ...this.state,
      ...patch,
      usingMockFallback: this.api.usingMockFallback,
      fallbackReason: this.api.fallbackReason,
    };
    for (const listener of this.listeners) {
      listener(this.state);
    }
  }

  _setError(err, retryFn = null) {
    const formatted = formatActionableError(err);
    this._retryHandler = retryFn;
    this._update({
      error: {
        ...formatted,
        canRetry: typeof retryFn === "function",
      },
    });
  }

  clearError() {
    this._retryHandler = null;
    this._update({ error: null });
  }

  async retryLastAction() {
    if (!this._retryHandler) return;
    const fn = this._retryHandler;
    this.clearError();
    await fn();
  }

  async initialize() {
    this._update({
      isInitializing: true,
      isLoadingConversations: true,
      error: null,
    });

    try {
      const healthRes = await this.api.health();

      // Fetch models & conversations; if Ollama is degraded (503 on /models), still finish UI init
      // and surface the degraded status banner cleanly.
      const [modelsRes, convsRes] = await Promise.all([
        this.api.listModels().catch((err) => {
          if (healthRes?.status === "degraded") {
            return {
              models: [],
              default_chat_model: "qwen2.5:7b-instruct",
              embed_model: "bge-m3",
            };
          }
          throw err;
        }),
        this.api.listConversations({ limit: 50, offset: 0 }),
      ]);

      const models = Array.isArray(modelsRes?.models) ? modelsRes.models : [];
      const defaultChatModel =
        modelsRes?.default_chat_model || models[0]?.name || "qwen2.5:7b-instruct";
      const currentSelected =
        this.state.selectedModel && models.some((m) => m.name === this.state.selectedModel)
          ? this.state.selectedModel
          : defaultChatModel;

      this._update({
        isInitializing: false,
        isLoadingConversations: false,
        health: healthRes,
        models,
        defaultChatModel,
        selectedModel: currentSelected,
        conversations: Array.isArray(convsRes?.items) ? convsRes.items : [],
        totalConversations: Number(convsRes?.total ?? 0),
      });
    } catch (err) {
      this._update({
        isInitializing: false,
        isLoadingConversations: false,
      });
      this._setError(err, () => this.initialize());
    }
  }

  async setConnectionMode(mode) {
    this.api.setConnectionMode(mode);
    this._localSessionTranscripts.clear();
    this._update({
      connectionMode: this.api.connectionMode,
      activeConversationId: null,
      messages: [],
      pendingDeleteId: null,
      error: null,
    });
    await this.initialize();
  }

  setApiToken(token) {
    this.api.setToken(token);
  }

  setMode(mode) {
    if (mode !== "chat" && mode !== "rag") return;
    this._update({ mode });
  }

  setSelectedModel(modelName) {
    this._update({ selectedModel: modelName });
  }

  setDraftMessage(value) {
    this._update({ draftMessage: value });
  }

  toggleSidebar(forceValue) {
    const next = typeof forceValue === "boolean" ? forceValue : !this.state.isSidebarOpen;
    this._update({ isSidebarOpen: next });
  }

  toggleSettings(forceValue) {
    const next = typeof forceValue === "boolean" ? forceValue : !this.state.isSettingsOpen;
    this._update({ isSettingsOpen: next });
  }

  startNewConversation() {
    this.clearError();
    this._update({
      activeConversationId: null,
      messages: [],
      pendingDeleteId: null,
      isSidebarOpen: false,
    });
  }

  async selectConversation(conversationId) {
    if (!conversationId || this.state.isSending) return;
    this.clearError();

    // If /conversations is not yet mounted on live M1 backend, serve from current session cache
    if (this.api.usingConversationsFallback && !this.api.usingMockFallback) {
      const cached = this._localSessionTranscripts.get(conversationId) || [];
      this._update({
        activeConversationId: conversationId,
        messages: cached,
        isLoadingMessages: false,
        pendingDeleteId: null,
        isSidebarOpen: false,
      });
      return;
    }

    this._update({
      activeConversationId: conversationId,
      isLoadingMessages: true,
      pendingDeleteId: null,
      isSidebarOpen: false,
    });

    try {
      const res = await this.api.getConversationMessages(conversationId);
      const items = Array.isArray(res?.items) ? res.items : [];
      const lastMsg = items[items.length - 1];
      const nextMode =
        lastMsg?.mode === "rag" || lastMsg?.mode === "chat" ? lastMsg.mode : this.state.mode;

      this._localSessionTranscripts.set(conversationId, items);
      this._update({
        messages: items,
        isLoadingMessages: false,
        mode: nextMode,
      });
    } catch (err) {
      this._update({ isLoadingMessages: false });
      this._setError(err, () => this.selectConversation(conversationId));
    }
  }

  requestDeleteConversation(conversationId) {
    this._update({ pendingDeleteId: conversationId });
  }

  cancelDeleteConversation() {
    this._update({ pendingDeleteId: null });
  }

  async confirmDeleteConversation(conversationId = this.state.pendingDeleteId) {
    if (!conversationId || this.state.isDeletingConversation) return;
    this.clearError();
    this._update({ isDeletingConversation: true });

    try {
      if (!(this.api.usingConversationsFallback && !this.api.usingMockFallback)) {
        await this.api.deleteConversation(conversationId);
      }
      this._localSessionTranscripts.delete(conversationId);

      const remaining = this.state.conversations.filter((c) => c.id !== conversationId);
      const deletedActive = this.state.activeConversationId === conversationId;

      this._update({
        conversations: remaining,
        totalConversations: Math.max(0, this.state.totalConversations - 1),
        pendingDeleteId: null,
        isDeletingConversation: false,
        activeConversationId: deletedActive ? null : this.state.activeConversationId,
        messages: deletedActive ? [] : this.state.messages,
      });
    } catch (err) {
      this._update({
        isDeletingConversation: false,
        pendingDeleteId: null,
      });
      this._setError(err, () => this.confirmDeleteConversation(conversationId));
    }
  }

  async sendMessage(overrideText) {
    if (this.state.isSending) return;

    const rawText = typeof overrideText === "string" ? overrideText : this.state.draftMessage;
    const trimmed = rawText.trim();

    if (!trimmed) {
      this._setError({
        name: "LocalMindApiError",
        status: 400,
        code: "VALIDATION_ERROR",
        message: "Please enter a message before sending.",
      });
      return;
    }

    if (trimmed.length > MAX_MESSAGE_LENGTH) {
      this._setError({
        name: "LocalMindApiError",
        status: 400,
        code: "VALIDATION_ERROR",
        message: `Message is too long (${trimmed.length.toLocaleString()} / ${MAX_MESSAGE_LENGTH.toLocaleString()} characters after trim).`,
      });
      return;
    }

    const requestMode = this.state.mode;
    const requestModel = this.state.selectedModel || null;
    const requestConvId = this.state.activeConversationId;

    const optimisticUserMsg = {
      id: `pending-${Date.now()}`,
      role: "user",
      mode: requestMode,
      content: trimmed,
      model: null,
      citations: [],
      created_at: new Date().toISOString(),
    };

    this.clearError();
    this._update({
      isSending: true,
      draftMessage: "",
      pendingUserMessage: optimisticUserMsg,
    });

    try {
      const response = await this.api.sendChat({
        message: trimmed,
        mode: requestMode,
        conversationId: requestConvId,
        model: requestModel,
      });

      const committedUserMsg = {
        ...optimisticUserMsg,
        id: `user-${response.message_id}`,
      };

      const assistantMsg = {
        id: response.message_id,
        role: "assistant",
        mode: response.mode || requestMode,
        content: response.answer,
        model: response.model,
        grounded: Boolean(response.grounded),
        citations: Array.isArray(response.citations) ? response.citations : [],
        created_at: response.created_at,
      };

      const updatedMessages = [...this.state.messages, committedUserMsg, assistantMsg];
      this._localSessionTranscripts.set(response.conversation_id, updatedMessages);

      let nextConversations = this.state.conversations;
      let nextTotal = this.state.totalConversations;

      if (this.api.usingConversationsFallback && !this.api.usingMockFallback) {
        const existingIdx = nextConversations.findIndex((c) => c.id === response.conversation_id);
        const now = response.created_at || new Date().toISOString();
        if (existingIdx >= 0) {
          const updatedItem = {
            ...nextConversations[existingIdx],
            message_count: updatedMessages.length,
            updated_at: now,
          };
          nextConversations = [
            updatedItem,
            ...nextConversations.filter((_, i) => i !== existingIdx),
          ];
        } else {
          nextConversations = [
            {
              id: response.conversation_id,
              title: autoTitleFromMessage(trimmed),
              message_count: updatedMessages.length,
              created_at: now,
              updated_at: now,
            },
            ...nextConversations,
          ];
          nextTotal += 1;
        }
      } else {
        const convsRes = await this.api
          .listConversations({ limit: 50, offset: 0 })
          .catch(() => null);
        if (Array.isArray(convsRes?.items)) {
          nextConversations = convsRes.items;
          nextTotal = Number(convsRes.total ?? nextConversations.length);
        }
      }

      this._update({
        isSending: false,
        pendingUserMessage: null,
        activeConversationId: response.conversation_id,
        messages: updatedMessages,
        conversations: nextConversations,
        totalConversations: nextTotal,
      });
    } catch (err) {
      // Atomicity (API_CONTRACT.md): failed turn is NOT shown as answered; user draft is kept for retry.
      this._update({
        isSending: false,
        pendingUserMessage: null,
        draftMessage: rawText,
      });
      this._setError(err, () => this.sendMessage(rawText));
    }
  }
}
