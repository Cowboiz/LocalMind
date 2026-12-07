/**
 * Reactive UI state store for LocalMind Chat Interface.
 * Keeps UI state transitions deterministic and unit-testable without DOM dependencies.
 *
 * Conversation history is server-owned (docs/API_CONTRACT.md "Conversations"): the store never
 * invents history. Race protection:
 * - every change of the visible conversation bumps `_viewSeq`; a messages response that arrives
 *   for an older view is dropped (stale async response);
 * - every list request bumps `_listSeq`; only the newest list response is applied;
 * - only one chat request is in flight (`isSending`); its result is applied to the view only if
 *   the user is still looking at the conversation it was sent to.
 *
 * The open conversation lives in the tab's URL (`#conversation=<id>`, see app.js), not in
 * shared browser storage: every tab keeps its own conversation, a reload restores it, and
 * back/forward move between conversations. The store only talks to a small navigation adapter.
 * On startup the URL's conversation is opened at once, in parallel with health/models/list, so a
 * slow or failing backend never shows the New Conversation screen in its place.
 *
 * Tabs tell each other about deletions through an optional broadcast adapter (BroadcastChannel in
 * app.js; message = { type, conversationId } only). A tab that missed a message catches up when
 * it becomes visible again (`revalidate`).
 */

import { formatActionableError, LocalMindApiError } from "./api.js";

export const MAX_MESSAGE_LENGTH = 8000;
export const CONVERSATION_PAGE_SIZE = 50;

function isNotFound(err) {
  return err instanceof LocalMindApiError
    ? err.code === "NOT_FOUND"
    : err?.code === "NOT_FOUND";
}

/** Navigation that does nothing (tests, or environments without a URL). */
export const NO_NAVIGATION = Object.freeze({
  read: () => null,
  write: () => {},
});

export const CONVERSATION_DELETED_EVENT = "conversation-deleted";
const TITLE_LIMIT = 60; // same rule as the backend's conversation title

/**
 * Header title. A conversation that is open but not in the loaded list page (older than the
 * first page, or the list failed) is still a saved conversation, never "New Conversation".
 */
export function conversationTitle(state) {
  const id = state.activeConversationId;
  if (!id) return "New Conversation";
  const listed = state.conversations.find((c) => c.id === id);
  if (listed) return listed.title;
  const firstUser = state.messages.find((m) => m.role === "user");
  if (firstUser) return firstUser.content.trim().slice(0, TITLE_LIMIT);
  return state.isLoadingMessages ? "Loading conversation…" : "Saved conversation";
}

export class ChatStore {
  /**
   * @param {import("./api.js").LocalMindApiClient} apiClient
   * @param {{ navigation?: {
   *   read: () => string | null,
   *   write: (conversationId: string | null, mode: "push" | "replace") => void,
   * }, broadcast?: {
   *   post: (message: { type: string, conversationId: string }) => void,
   *   subscribe: (handler: (message: unknown) => void) => () => void,
   * } }} [options]
   *   navigation keeps the open conversation id in this tab's URL (id only, never content);
   *   broadcast tells the other tabs of this origin about deletions (type + id only).
   */
  constructor(apiClient, options = {}) {
    this.api = apiClient;
    this.navigation = options.navigation ?? NO_NAVIGATION;
    this.broadcast = options.broadcast ?? null;
    /** @type {Set<(state: ChatStore["state"]) => void>} */
    this.listeners = new Set();

    this._viewSeq = 0;
    this._listSeq = 0;
    // View sequence whose messages were loaded successfully (navigateTo/revalidate use it).
    this._loadedViewSeq = -1;
    // Ids known to be deleted (this tab or another): duplicate events and late 404s stay quiet.
    this._knownDeleted = new Set();
    this.broadcast?.subscribe((message) => this._onBroadcast(message));
    /** @type {null | { viewSeq: number, conversationId: string | null, message: Record<string, unknown> }} */
    this._pendingSend = null;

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
      conversationsError: null,
      pendingDeleteId: null,
      isDeletingConversation: false,

      // Active thread & composer
      activeConversationId: null,
      messages: [],
      isLoadingMessages: false,
      mode: "chat",
      draftMessage: "",
      isSending: false,
      // The optimistic user message; set only while the view shows the conversation being sent to.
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

  // -------------------------------------------------------------- URL (per tab)

  /**
   * Reflect the open conversation in this tab's URL.
   * "push": a user navigation (new history entry); "replace": correct the current entry
   * (new id assigned, deleted/invalid id dropped); "none": the URL already says so
   * (reload restore, back/forward).
   */
  _navigate(conversationId, history) {
    if (history === "none") return;
    try {
      this.navigation.write(conversationId, history);
    } catch {
      // A URL update must never break the chat.
    }
  }

  // ------------------------------------------------------------------- view changes

  /** Switch the visible conversation; returns the new view sequence number. */
  _enterView(conversationId, patch = {}, history = "push") {
    this._viewSeq += 1;
    const pending = this._pendingSend;
    const showsPending = pending !== null && pending.conversationId !== null
      && pending.conversationId === conversationId;
    this._navigate(conversationId, history);
    this._update({
      activeConversationId: conversationId,
      pendingDeleteId: null,
      isSidebarOpen: false,
      pendingUserMessage: showsPending ? pending.message : null,
      ...patch,
    });
    return this._viewSeq;
  }

  /** True when the in-flight send belongs to what the user is looking at right now. */
  _viewShowsSend(send) {
    if (send.viewSeq === this._viewSeq) return true;
    return send.conversationId !== null && send.conversationId === this.state.activeConversationId;
  }

  // ---------------------------------------------------------------------- lifecycle

  async initialize() {
    this._update({
      isInitializing: true,
      error: null,
    });

    // Open the conversation named in this tab's URL (reload / bookmarked link) right away, in
    // parallel with the checks below: a slow /models or a failing /health must not show the New
    // Conversation screen instead. On a Retry after a failure, a conversation whose messages
    // were not loaded yet is loaded again. Skipped while a send is pending (that send owns the view).
    const urlId = this.navigation.read();
    const restoring = this.state.isSending || !urlId
      ? Promise.resolve()
      : this.navigateTo(urlId);

    let healthRes;
    let modelsRes;
    try {
      healthRes = await this.api.health();
      // If Ollama is degraded (503 on /models), still finish init and show the degraded banner.
      modelsRes = await this.api.listModels().catch((err) => {
        if (healthRes?.status === "degraded") {
          return { models: [], default_chat_model: "qwen2.5:7b-instruct", embed_model: "bge-m3" };
        }
        throw err;
      });
    } catch (err) {
      this._update({ isInitializing: false });
      await restoring; // the URL id is kept; its own error (if any) is superseded by this one
      this._setError(err, () => this.initialize());
      return;
    }

    const models = Array.isArray(modelsRes?.models) ? modelsRes.models : [];
    const defaultChatModel =
      modelsRes?.default_chat_model || models[0]?.name || "qwen2.5:7b-instruct";
    const currentSelected =
      this.state.selectedModel && models.some((m) => m.name === this.state.selectedModel)
        ? this.state.selectedModel
        : defaultChatModel;

    this._update({
      isInitializing: false,
      health: healthRes,
      models,
      defaultChatModel,
      selectedModel: currentSelected,
    });

    // History is independent of chat: a failed list shows its own error and retry.
    // A list refresh never changes which conversation is open, and an open conversation that is
    // not on the first list page stays open.
    await Promise.all([this.loadConversations(), restoring]);
  }

  /**
   * Show what the URL says without adding a history entry (reload restore, back/forward).
   * A missing, invalid or deleted id falls back to a new chat quietly and cleans the URL.
   * Idempotent: popstate and hashchange may both fire for one traversal.
   */
  async navigateTo(conversationId) {
    if (!conversationId) {
      if (this.state.activeConversationId !== null) {
        this.clearError();
        this._enterView(null, { messages: [], isLoadingMessages: false }, "none");
      }
      return;
    }
    if (
      conversationId === this.state.activeConversationId
      && (this.state.isLoadingMessages || this._loadedViewSeq === this._viewSeq)
    ) {
      return; // already open (or opening)
    }
    await this.selectConversation(conversationId, { quiet: true, history: "none" });
  }

  /**
   * Reload the first page of the conversation list (newest first, server order).
   * @returns {Promise<boolean>} true when the list was loaded and applied.
   */
  async loadConversations() {
    const seq = ++this._listSeq;
    this._update({ isLoadingConversations: true, conversationsError: null });
    try {
      const res = await this.api.listConversations({ limit: CONVERSATION_PAGE_SIZE, offset: 0 });
      if (seq !== this._listSeq) return false;
      const items = Array.isArray(res?.items) ? res.items : [];
      this._update({
        conversations: items,
        totalConversations: Number(res?.total ?? items.length),
        isLoadingConversations: false,
      });
      return true;
    } catch (err) {
      if (seq !== this._listSeq) return false;
      this._update({
        isLoadingConversations: false,
        conversationsError: formatActionableError(err),
      });
      return false;
    }
  }

  /** Append the next page (offset = number already shown). */
  async loadMoreConversations() {
    if (this.state.isLoadingConversations) return;
    if (this.state.conversations.length >= this.state.totalConversations) return;
    const seq = ++this._listSeq;
    const offset = this.state.conversations.length;
    this._update({ isLoadingConversations: true, conversationsError: null });
    try {
      const res = await this.api.listConversations({ limit: CONVERSATION_PAGE_SIZE, offset });
      if (seq !== this._listSeq) return;
      const items = Array.isArray(res?.items) ? res.items : [];
      const known = new Set(this.state.conversations.map((c) => c.id));
      this._update({
        conversations: [...this.state.conversations, ...items.filter((c) => !known.has(c.id))],
        totalConversations: Number(res?.total ?? this.state.totalConversations),
        isLoadingConversations: false,
      });
    } catch (err) {
      if (seq !== this._listSeq) return;
      this._update({
        isLoadingConversations: false,
        conversationsError: formatActionableError(err),
      });
    }
  }

  async setConnectionMode(mode) {
    this.api.setConnectionMode(mode);
    this._pendingSend = null;
    this._viewSeq += 1;
    this._listSeq += 1;
    this._knownDeleted.clear();
    this._navigate(null, "replace"); // ids of the other backend mean nothing here
    this._update({
      connectionMode: this.api.connectionMode,
      activeConversationId: null,
      messages: [],
      conversations: [],
      totalConversations: 0,
      pendingDeleteId: null,
      pendingUserMessage: null,
      isSending: false,
      isLoadingMessages: false,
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
    this._enterView(null, { messages: [], isLoadingMessages: false });
  }

  /**
   * Open a saved conversation. Allowed while a chat request is pending: the pending answer is
   * applied only to the conversation it belongs to.
   * quiet: opened from the URL, so an unknown/invalid id falls back without an error banner.
   */
  async selectConversation(conversationId, { quiet = false, history = "push" } = {}) {
    if (!conversationId) return;
    this.clearError();
    const seq = this._enterView(
      conversationId, { messages: [], isLoadingMessages: true }, history,
    );

    try {
      const res = await this.api.getConversationMessages(conversationId);
      if (seq !== this._viewSeq) return; // the user moved on; drop the stale response
      const items = Array.isArray(res?.items) ? res.items : [];
      const lastMsg = items[items.length - 1];
      const nextMode =
        lastMsg?.mode === "rag" || lastMsg?.mode === "chat" ? lastMsg.mode : this.state.mode;
      this._loadedViewSeq = seq;
      this._update({ messages: items, isLoadingMessages: false, mode: nextMode });
    } catch (err) {
      if (seq !== this._viewSeq) return;
      const gone = isNotFound(err) || (quiet && err?.code === "VALIDATION_ERROR");
      if (gone) {
        // Deleted elsewhere, or a stale/invalid id in the URL: fall back to a new chat and
        // drop the id from the current history entry.
        this._enterView(null, { messages: [], isLoadingMessages: false }, "replace");
        await this.loadConversations();
        if (!quiet) this._setError(err);
        return;
      }
      // Temporary failure (backend down, timeout, 5xx): keep the conversation and its URL so
      // Retry loads the same one. The URL already names it, so Retry adds no history entry.
      this._update({ isLoadingMessages: false });
      this._setError(err, () => this.selectConversation(conversationId, { history: "none" }));
    }
  }

  // ------------------------------------------------------------- deletions across tabs

  /**
   * A deletion confirmed by this tab, another tab, or the server (404). Idempotent: a second
   * notice for the same id changes nothing. Other conversations are never touched.
   * notify: tell the user why the open conversation disappeared.
   */
  _forgetConversation(conversationId, { notify }) {
    this._knownDeleted.add(conversationId);
    const wasListed = this.state.conversations.some((c) => c.id === conversationId);
    if (wasListed || this.state.pendingDeleteId === conversationId) {
      this._update({
        conversations: this.state.conversations.filter((c) => c.id !== conversationId),
        totalConversations: Math.max(0, this.state.totalConversations - (wasListed ? 1 : 0)),
        pendingDeleteId:
          this.state.pendingDeleteId === conversationId ? null : this.state.pendingDeleteId,
      });
    }
    if (this.state.activeConversationId !== conversationId) return;
    // Also cancels a messages request for it still in flight (_viewSeq guard).
    this._enterView(null, { messages: [], isLoadingMessages: false }, "replace");
    if (notify) {
      this._retryHandler = null;
      this._update({
        error: {
          title: "Conversation deleted",
          code: "CONVERSATION_DELETED",
          message:
            "This conversation was deleted in another tab or window. You are now in a new chat.",
          canRetry: false,
        },
      });
    }
  }

  _onBroadcast(message) {
    if (
      message?.type !== CONVERSATION_DELETED_EVENT
      || typeof message.conversationId !== "string"
    ) {
      return;
    }
    this._forgetConversation(message.conversationId, { notify: true });
  }

  _announceDeleted(conversationId) {
    try {
      this.broadcast?.post({ type: CONVERSATION_DELETED_EVENT, conversationId });
    } catch {
      // Cross-tab sync is best effort; the other tabs revalidate when they become visible.
    }
  }

  /**
   * Catch up after this tab was in the background (missed broadcast, changes made elsewhere):
   * refresh the list and check that the open conversation still exists. Quiet on failures:
   * a revalidation never shows an error banner for a temporary problem.
   */
  async revalidate() {
    if (this.state.isInitializing) return;
    const listing = this.loadConversations();
    const id = this.state.activeConversationId;
    const seq = this._viewSeq;
    const loaded = this._loadedViewSeq === seq;
    if (id && loaded && !this.state.isSending && !this.state.isLoadingMessages) {
      try {
        const res = await this.api.getConversationMessages(id);
        const items = Array.isArray(res?.items) ? res.items : [];
        const current = this.state.messages;
        if (
          seq === this._viewSeq && !this.state.isSending
          && (items.length !== current.length || items.at(-1)?.id !== current.at(-1)?.id)
        ) {
          this._update({ messages: items }); // e.g. a turn added from another tab
        }
      } catch (err) {
        if (seq === this._viewSeq && isNotFound(err)) {
          this._forgetConversation(id, { notify: true });
        }
      }
    }
    await listing;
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
      await this.api.deleteConversation(conversationId);
    } catch (err) {
      if (!isNotFound(err)) {
        this._update({ isDeletingConversation: false, pendingDeleteId: null });
        this._setError(err, () => this.confirmDeleteConversation(conversationId));
        return;
      }
      // 404: already gone — the desired end state; just resync below.
    }

    this._update({ pendingDeleteId: null, isDeletingConversation: false });
    // Same tab: remove it at once and, if it was open, return to a new chat (URL cleared).
    this._forgetConversation(conversationId, { notify: false });
    this._announceDeleted(conversationId);
    await this.loadConversations();
  }

  // --------------------------------------------------------------------------- send

  async sendMessage(overrideText) {
    if (this.state.isSending) return; // one chat request at a time (no duplicate sends)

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

    await this._send({
      rawText,
      trimmed,
      conversationId: this.state.activeConversationId,
      mode: this.state.mode,
      model: this.state.selectedModel || null,
    });
  }

  async _send({ rawText, trimmed, conversationId, mode, model }) {
    if (this.state.isSending) return;

    const optimisticUserMsg = {
      id: `pending-${Date.now()}`,
      role: "user",
      mode,
      content: trimmed,
      model: null,
      citations: [],
      created_at: new Date().toISOString(),
    };
    const send = { viewSeq: this._viewSeq, conversationId, message: optimisticUserMsg };
    this._pendingSend = send;

    this.clearError();
    this._update({
      isSending: true,
      draftMessage: "",
      pendingUserMessage: optimisticUserMsg,
    });

    let response;
    try {
      response = await this.api.sendChat({ message: trimmed, mode, conversationId, model });
    } catch (err) {
      if (this._pendingSend !== send) return; // connection mode changed meanwhile
      this._pendingSend = null;
      const visible = this._viewShowsSend(send);
      // Atomicity (API_CONTRACT.md): a failed turn is not shown as answered.
      this._update({
        isSending: false,
        pendingUserMessage: null,
        ...(visible ? { draftMessage: rawText } : {}),
      });
      if (isNotFound(err)) {
        // The conversation was deleted while the answer was generated; nothing was stored.
        if (visible && conversationId !== null) {
          this._enterView(
            null, { messages: [], isLoadingMessages: false, draftMessage: rawText }, "replace",
          );
        }
        await this.loadConversations();
        // Already reported (deleted here or announced by another tab): no second banner, but
        // the unsent text comes back to the composer of the new chat the tab moved to.
        if (!this._knownDeleted.has(conversationId)) {
          this._setError(err);
        } else if (this.state.activeConversationId === null && !this.state.draftMessage) {
          this._update({ draftMessage: rawText });
        }
        return;
      }
      this._setError(err, () => this._send({ rawText, trimmed, conversationId, mode, model }));
      return;
    }

    if (this._pendingSend !== send) return;
    this._pendingSend = null;

    const viewUnchanged = send.viewSeq === this._viewSeq;
    const visible = this._viewShowsSend(send);
    this._update({ isSending: false, pendingUserMessage: null });

    if (viewUnchanged) {
      const committedUserMsg = { ...optimisticUserMsg, id: `user-${response.message_id}` };
      const assistantMsg = {
        id: response.message_id,
        role: "assistant",
        mode: response.mode || mode,
        content: response.answer,
        model: response.model,
        grounded: Boolean(response.grounded),
        citations: Array.isArray(response.citations) ? response.citations : [],
        created_at: response.created_at,
      };
      // A new chat just got its id: name it in the current history entry.
      this._navigate(response.conversation_id, "replace");
      this._loadedViewSeq = this._viewSeq;
      this._update({
        activeConversationId: response.conversation_id,
        messages: [...this.state.messages, committedUserMsg, assistantMsg],
      });
    } else if (visible) {
      // The user left and came back while the answer was generated: the loaded transcript may or
      // may not contain the new turn, so reload it from the server instead of appending.
      void this.selectConversation(response.conversation_id, { history: "none" });
    }

    await this.loadConversations();
  }
}
