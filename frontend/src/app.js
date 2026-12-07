/**
 * Browser entrypoint binding ChatStore to the DOM.
 */

import { LocalMindApiClient, normalizeConnectionMode } from "./api.js";
import { MockBackend } from "./mockBackend.js";
import { ChatStore, conversationTitle, MAX_MESSAGE_LENGTH } from "./store.js";
import { createUrlNavigation } from "./navigation.js";
import {
  basenameFromPath,
  escapeHtml,
  formatBytes,
  formatTimestamp,
  renderMessageHtml,
} from "./format.js";

const SESSION_MODE_KEY = "localmind_connection_mode";
const SESSION_TOKEN_KEY = "localmind_api_token";

const STARTER_PROMPTS = [
  {
    mode: "rag",
    tag: "Document Q&A · VI",
    prompt: "Hợp đồng có điều khoản phạt chậm thanh toán không?",
  },
  {
    mode: "rag",
    tag: "Document Q&A · Security",
    prompt: "How does LocalMind keep document indexing private on 127.0.0.1?",
  },
  {
    mode: "chat",
    tag: "Coding Chat · Python",
    prompt: "Show me a safe parameterized SQLite query pattern in Python.",
  },
  {
    mode: "rag",
    tag: "RAG · Unanswerable Check",
    prompt: "What is tomorrow's weather forecast in Hanoi?",
  },
];

const urlNavigation = createUrlNavigation(window);

/**
 * Cross-tab deletion notices over the native BroadcastChannel (same origin only, in-browser, no
 * server round trip). Messages carry only { type, conversationId } — never content.
 */
function createTabBroadcast() {
  if (typeof BroadcastChannel !== "function") return null;
  const channel = new BroadcastChannel("localmind-conversations");
  return {
    post: (message) => channel.postMessage(message),
    subscribe(handler) {
      const listener = (event) => handler(event.data);
      channel.addEventListener("message", listener);
      return () => channel.removeEventListener("message", listener);
    },
  };
}

function createStoreFromBrowserSession() {
  let savedMode = "live";
  let savedToken = "";
  try {
    savedMode = sessionStorage.getItem(SESSION_MODE_KEY) || "live";
    savedToken = sessionStorage.getItem(SESSION_TOKEN_KEY) || "";
  } catch {
    // Ignore storage access errors
  }

  const mockBackend = new MockBackend({
    storage: typeof localStorage !== "undefined" ? localStorage : null,
    latencyMs: 240,
  });

  const apiClient = new LocalMindApiClient({
    baseUrl: "/api/v1",
    // Live is the default; mock only when the user explicitly selected it this session.
    connectionMode: normalizeConnectionMode(savedMode),
    token: savedToken,
    mockBackend,
  });

  // Before this fix the open conversation id was kept in localStorage, which every tab shares
  // (last tab wins on reload). Drop those stale ids; the URL is now the per-tab source of truth.
  try {
    localStorage.removeItem("localmind_active_conversation:live");
    localStorage.removeItem("localmind_active_conversation:mock");
  } catch {
    // Ignore storage access errors
  }
  const store = new ChatStore(apiClient, {
    navigation: urlNavigation,
    broadcast: createTabBroadcast(),
  });
  return { store, savedToken };
}

function mountApp() {
  const { store, savedToken } = createStoreFromBrowserSession();

  const els = {
    sidebar: document.getElementById("sidebar"),
    backdrop: document.getElementById("sidebar-backdrop"),
    openSidebarBtn: document.getElementById("open-sidebar-btn"),
    closeSidebarBtn: document.getElementById("close-sidebar-btn"),
    statusStrip: document.getElementById("status-strip"),
    newChatBtn: document.getElementById("new-chat-btn"),
    convCountBadge: document.getElementById("conv-count-badge"),
    conversationList: document.getElementById("conversation-list"),
    toggleSettingsBtn: document.getElementById("toggle-settings-btn"),
    settingsChevron: document.getElementById("settings-chevron"),
    settingsPanel: document.getElementById("settings-panel"),
    connectionModeSelect: document.getElementById("connection-mode-select"),
    apiTokenInput: document.getElementById("api-token-input"),

    activeTitle: document.getElementById("active-conversation-title"),
    mockBannerPill: document.getElementById("mock-banner-pill"),
    modeChatBtn: document.getElementById("mode-chat-btn"),
    modeRagBtn: document.getElementById("mode-rag-btn"),
    modelSelect: document.getElementById("model-select"),
    degradedBanner: document.getElementById("degraded-banner"),
    degradedBannerText: document.getElementById("degraded-banner-text"),

    errorBanner: document.getElementById("error-banner"),
    errorTitle: document.getElementById("error-title"),
    errorCode: document.getElementById("error-code"),
    errorMessage: document.getElementById("error-message"),
    errorRetryBtn: document.getElementById("error-retry-btn"),
    errorDismissBtn: document.getElementById("error-dismiss-btn"),

    viewport: document.getElementById("message-viewport"),
    composerForm: document.getElementById("composer-form"),
    messageInput: document.getElementById("message-input"),
    composerModeHint: document.getElementById("composer-mode-hint"),
    charCounter: document.getElementById("char-counter"),
    sendBtn: document.getElementById("send-btn"),
    sendBtnLabel: document.getElementById("send-btn-label"),
  };

  els.apiTokenInput.value = savedToken;

  let lastRenderedSignature = "";

  function autoResizeTextarea() {
    els.messageInput.style.height = "auto";
    const nextHeight = Math.min(180, Math.max(28, els.messageInput.scrollHeight));
    els.messageInput.style.height = `${nextHeight}px`;
  }

  function renderStatus(state) {
    if (state.isInitializing) {
      els.statusStrip.innerHTML = `
        <span class="status-dot status-loading"></span>
        <span class="status-label">Checking local runtime…</span>
      `;
      return;
    }

    if (state.usingMockFallback) {
      els.statusStrip.innerHTML = `
        <span class="status-dot status-degraded"></span>
        <span class="status-label" title="${escapeHtml(state.fallbackReason || "Mock backend active")}">
          Mock Backend · Ready
        </span>
      `;
      return;
    }

    if (!state.health) {
      els.statusStrip.innerHTML = `
        <span class="status-dot status-degraded"></span>
        <span class="status-label">API unreachable</span>
      `;
      return;
    }

    const isOk = state.health.status === "ok" && state.health.ollama === "up";
    const dotClass = isOk ? "status-ok" : "status-degraded";
    const label = isOk
      ? `API ok · Ollama up`
      : `API ${escapeHtml(state.health.status)} · Ollama ${escapeHtml(state.health.ollama)}`;

    els.statusStrip.innerHTML = `
      <span class="status-dot ${dotClass}"></span>
      <span class="status-label">${label}</span>
    `;
  }

  function renderConversationList(state) {
    els.convCountBadge.textContent = String(state.totalConversations);
    els.conversationList.setAttribute("aria-busy", String(state.isLoadingConversations));

    if (state.conversationsError) {
      els.conversationList.innerHTML = `
        <div class="sidebar-empty" role="alert">
          History could not be loaded (${escapeHtml(state.conversationsError.code)}).<br />
          ${escapeHtml(state.conversationsError.message)}
          <div class="confirm-actions">
            <button type="button" class="ghost-mini-btn" data-action="retry-list">Retry</button>
          </div>
        </div>
      `;
      return;
    }

    if (state.isLoadingConversations && state.conversations.length === 0) {
      els.conversationList.innerHTML = `
        <div class="skeleton-block"></div>
        <div class="skeleton-block"></div>
        <div class="skeleton-block"></div>
      `;
      return;
    }

    if (state.conversations.length === 0) {
      els.conversationList.innerHTML = `
        <div class="sidebar-empty">
          No saved conversations yet.<br />Send a message to start your local history.
        </div>
      `;
      return;
    }

    els.conversationList.innerHTML = state.conversations
      .map((conv) => {
        const isActive = conv.id === state.activeConversationId;
        const isConfirmingDelete = conv.id === state.pendingDeleteId;
        const msgCount = Number(conv.message_count ?? 0);
        const countLabel = msgCount === 1 ? "1 msg" : `${msgCount} msgs`;
        const timeLabel = formatTimestamp(conv.updated_at);

        return `
          <div class="conv-item ${isActive ? "is-active" : ""}" data-conv-id="${escapeHtml(conv.id)}">
            <div class="conv-row">
              <button
                type="button"
                class="conv-select-btn"
                data-action="select-conv"
                data-conv-id="${escapeHtml(conv.id)}"
              >
                <span class="conv-title">${escapeHtml(conv.title)}</span>
                <span class="conv-meta">${escapeHtml(countLabel)} · ${escapeHtml(timeLabel)}</span>
              </button>
              <button
                type="button"
                class="conv-delete-btn"
                data-action="request-delete"
                data-conv-id="${escapeHtml(conv.id)}"
                aria-label="Delete conversation ${escapeHtml(conv.title)}"
                title="Delete conversation"
              >
                🗑
              </button>
            </div>
            ${
              isConfirmingDelete
                ? `
              <div class="conv-confirm-bar" role="region" aria-label="Confirm deletion">
                <span>Delete this chat?</span>
                <div class="confirm-actions">
                  <button
                    type="button"
                    class="danger-mini-btn"
                    data-action="confirm-delete"
                    data-conv-id="${escapeHtml(conv.id)}"
                    ${state.isDeletingConversation ? "disabled" : ""}
                  >
                    Delete
                  </button>
                  <button
                    type="button"
                    class="ghost-mini-btn"
                    data-action="cancel-delete"
                  >
                    Cancel
                  </button>
                </div>
              </div>
            `
                : ""
            }
          </div>
        `;
      })
      .join("") +
      (state.conversations.length < state.totalConversations
        ? `
        <div class="confirm-actions">
          <button type="button" class="ghost-mini-btn" data-action="load-more"
            ${state.isLoadingConversations ? "disabled" : ""}>
            Load older (${state.totalConversations - state.conversations.length})
          </button>
        </div>
      `
        : "");
  }

  function renderHeaderAndControls(state) {
    els.activeTitle.textContent = conversationTitle(state);

    els.mockBannerPill.hidden = !state.usingMockFallback;
    if (state.usingMockFallback) {
      els.mockBannerPill.title = state.fallbackReason || "Using mock responses";
    }

    const isRag = state.mode === "rag";
    els.modeChatBtn.classList.toggle("is-active", !isRag);
    els.modeChatBtn.setAttribute("aria-pressed", String(!isRag));
    els.modeRagBtn.classList.toggle("is-active", isRag);
    els.modeRagBtn.setAttribute("aria-pressed", String(isRag));

    // Populate models select
    const modelOptionsHtml =
      state.models.length > 0
        ? state.models
            .map((m) => {
              const sizeStr = m.size_bytes ? ` (${formatBytes(m.size_bytes)})` : "";
              const selected = m.name === state.selectedModel ? "selected" : "";
              return `<option value="${escapeHtml(m.name)}" ${selected}>${escapeHtml(m.name)}${escapeHtml(sizeStr)}</option>`;
            })
            .join("")
        : `<option value="${escapeHtml(state.defaultChatModel)}">${escapeHtml(state.defaultChatModel)}</option>`;

    if (els.modelSelect.innerHTML !== modelOptionsHtml) {
      els.modelSelect.innerHTML = modelOptionsHtml;
    }
    if (state.selectedModel) {
      els.modelSelect.value = state.selectedModel;
    }

    // Degraded /health banner (TASKS.md CHAT-F2)
    const isDegraded =
      !state.usingMockFallback &&
      state.health &&
      (state.health.status === "degraded" || state.health.chat_model_available === false);
    els.degradedBanner.hidden = !isDegraded;
    if (isDegraded) {
      els.degradedBannerText.textContent =
        state.health.ollama === "down"
          ? "LocalMind API is running, but Ollama is unreachable on 127.0.0.1:11434. Start Ollama before sending messages."
          : "The configured default chat model is missing in Ollama. Pull it with `ollama pull <model>` or choose an installed model.";
    }

    // Connection settings drawer
    els.connectionModeSelect.value = state.connectionMode;
    els.settingsPanel.hidden = !state.isSettingsOpen;
    els.toggleSettingsBtn.setAttribute("aria-expanded", String(state.isSettingsOpen));
    els.settingsChevron.textContent = state.isSettingsOpen ? "▴" : "▾";

    // Mobile drawer
    els.sidebar.classList.toggle("is-open", state.isSidebarOpen);
    els.backdrop.hidden = !state.isSidebarOpen;
  }

  function renderErrorBanner(state) {
    if (!state.error) {
      els.errorBanner.hidden = true;
      return;
    }
    els.errorBanner.hidden = false;
    els.errorTitle.textContent = state.error.title;
    els.errorCode.textContent = state.error.code;
    els.errorMessage.textContent = state.error.message;
    els.errorRetryBtn.hidden = !state.error.canRetry;
  }

  function renderCitationsHtml(msg) {
    if (msg.mode !== "rag" || msg.role !== "assistant") {
      return "";
    }

    const citations = Array.isArray(msg.citations) ? msg.citations : [];
    if (citations.length === 0) {
      return `
        <div class="citations-panel">
          <span class="grounding-status is-ungrounded">
            No matching sources above relevance threshold
          </span>
        </div>
      `;
    }

    const cards = citations
      .map((cit) => {
        const fileName = basenameFromPath(cit.document_path);
        const pageLabel = cit.page != null ? ` · p.${cit.page}` : "";
        const scoreLabel =
          typeof cit.score === "number" ? `score ${cit.score.toFixed(2)}` : "";
        return `
          <details class="citation-card">
            <summary class="citation-summary">
              <span class="citation-path">[${escapeHtml(cit.source_index)}] ${escapeHtml(fileName)}${escapeHtml(pageLabel)}</span>
              <span class="citation-score">${escapeHtml(scoreLabel)}</span>
            </summary>
            <div class="citation-details-body">
              <div class="citation-full-path">${escapeHtml(cit.document_path)}</div>
              <div>“${escapeHtml(cit.snippet)}”</div>
            </div>
          </details>
        `;
      })
      .join("");

    return `
      <div class="citations-panel">
        <span class="grounding-status">
          Grounded in ${citations.length} indexed ${citations.length === 1 ? "source" : "sources"}
        </span>
        ${cards}
      </div>
    `;
  }

  function renderViewport(state) {
    const signature = JSON.stringify({
      loadingMsgs: state.isLoadingMessages,
      init: state.isInitializing,
      activeId: state.activeConversationId,
      msgIds: state.messages.map((m) => m.id),
      pendingId: state.pendingUserMessage?.id || null,
      mode: state.mode,
      mock: state.usingMockFallback,
    });

    if (signature === lastRenderedSignature) {
      return;
    }
    lastRenderedSignature = signature;

    // The typing indicator belongs to the conversation the pending request was sent to only.
    const isGeneratingHere = Boolean(state.pendingUserMessage);
    els.viewport.setAttribute("aria-busy", String(state.isLoadingMessages || isGeneratingHere));

    if (state.isLoadingMessages) {
      els.viewport.innerHTML = `
        <div class="thread-container">
          <div class="skeleton-block"></div>
          <div class="skeleton-block"></div>
          <div class="skeleton-block"></div>
        </div>
      `;
      return;
    }

    const allMessages = state.pendingUserMessage
      ? [...state.messages, state.pendingUserMessage]
      : state.messages;

    if (allMessages.length === 0 && state.activeConversationId) {
      // A saved conversation whose messages could not be loaded (backend down): not a new chat.
      els.viewport.innerHTML = `
        <div class="empty-state">
          <h3 class="empty-title">This conversation could not be loaded</h3>
          <p class="empty-subtitle">It is still saved. Use Retry above once the local API is reachable.</p>
        </div>
      `;
      return;
    }

    if (allMessages.length === 0) {
      const modeTitle =
        state.mode === "rag"
          ? "Ask questions grounded in your approved local folders"
          : "Private local chat & coding assistant";
      const modeDesc =
        state.mode === "rag"
          ? "Answers cite exact file paths, page numbers, and snippets from your local ChromaDB index — or clearly report when information is not found."
          : "Chat directly with your local Ollama model on 127.0.0.1. Multi-turn history stays on your machine.";

      const cardsHtml = STARTER_PROMPTS.map(
        (item, idx) => `
          <button
            type="button"
            class="starter-card"
            data-starter-idx="${idx}"
          >
            <span class="starter-tag">${escapeHtml(item.tag)}</span>
            <span class="starter-prompt">${escapeHtml(item.prompt)}</span>
          </button>
        `
      ).join("");

      els.viewport.innerHTML = `
        <div class="empty-state">
          <span class="empty-badge">
            ${state.usingMockFallback ? "Mock mode — simulated answers, not from your local model" : "Live API · 127.0.0.1"}
          </span>
          <h3 class="empty-title">${escapeHtml(modeTitle)}</h3>
          <p class="empty-subtitle">${escapeHtml(modeDesc)}</p>
          <div class="starter-grid">${cardsHtml}</div>
        </div>
      `;
      return;
    }

    const rowsHtml = allMessages
      .map((msg) => {
        const isUser = msg.role === "user";
        const roleLabel = isUser ? "You" : "LocalMind";
        const modeLabel = msg.mode === "rag" ? "RAG" : msg.mode || "chat";
        const modelBadge =
          !isUser && msg.model
            ? `<span class="model-tag">${escapeHtml(msg.model)}</span>`
            : "";
        const timeStr = formatTimestamp(msg.created_at);

        return `
          <article class="message-row ${isUser ? "is-user" : "is-assistant"}">
            <div class="message-meta">
              <span class="role-badge">${roleLabel}</span>
              <span class="mode-tag">${escapeHtml(modeLabel)}</span>
              ${modelBadge}
              <span>${escapeHtml(timeStr)}</span>
            </div>
            <div class="message-bubble">
              ${renderMessageHtml(msg.content, msg.citations)}
              ${renderCitationsHtml(msg)}
            </div>
          </article>
        `;
      })
      .join("");

    const typingHtml = isGeneratingHere
      ? `
        <div class="message-row is-assistant" aria-label="Assistant is generating a response">
          <div class="typing-indicator">
            <div class="typing-dots" aria-hidden="true">
              <span></span><span></span><span></span>
            </div>
            <span>Generating response locally…</span>
          </div>
        </div>
      `
      : "";

    els.viewport.innerHTML = `<div class="thread-container">${rowsHtml}${typingHtml}</div>`;
    els.viewport.scrollTop = els.viewport.scrollHeight;
  }

  function renderComposer(state) {
    if (els.messageInput.value !== state.draftMessage) {
      els.messageInput.value = state.draftMessage;
      autoResizeTextarea();
    }

    const trimmedLen = state.draftMessage.trim().length;
    els.charCounter.textContent = `${trimmedLen.toLocaleString()} / ${MAX_MESSAGE_LENGTH.toLocaleString()}`;
    els.charCounter.classList.toggle("is-over-limit", trimmedLen > MAX_MESSAGE_LENGTH);

    els.composerModeHint.textContent =
      state.mode === "rag" ? "Mode: Document Q&A (RAG)" : "Mode: Plain Chat";

    els.messageInput.placeholder =
      state.mode === "rag"
        ? "Ask about your indexed PDF, DOCX, or TXT files… (Enter to send)"
        : "Ask LocalMind anything locally… (Enter to send, Shift+Enter for new line)";

    els.messageInput.disabled = state.isSending;
    els.sendBtn.disabled = state.isSending || trimmedLen === 0 || trimmedLen > MAX_MESSAGE_LENGTH;
    els.sendBtnLabel.textContent = state.isSending ? "Sending…" : "Send";
  }

  function render(state) {
    renderStatus(state);
    renderConversationList(state);
    renderHeaderAndControls(state);
    renderErrorBanner(state);
    renderViewport(state);
    renderComposer(state);
  }

  // Event Listeners
  store.subscribe(render);

  els.openSidebarBtn.addEventListener("click", () => store.toggleSidebar(true));
  els.closeSidebarBtn.addEventListener("click", () => store.toggleSidebar(false));
  els.backdrop.addEventListener("click", () => store.toggleSidebar(false));

  els.newChatBtn.addEventListener("click", () => {
    store.startNewConversation();
    els.messageInput.focus();
  });

  els.conversationList.addEventListener("click", (event) => {
    const btn = event.target.closest("button[data-action]");
    if (!btn) return;
    const action = btn.dataset.action;
    const convId = btn.dataset.convId;

    if (action === "select-conv" && convId) {
      store.selectConversation(convId);
    } else if (action === "request-delete" && convId) {
      store.requestDeleteConversation(convId);
    } else if (action === "confirm-delete" && convId) {
      store.confirmDeleteConversation(convId);
    } else if (action === "cancel-delete") {
      store.cancelDeleteConversation();
    } else if (action === "retry-list") {
      store.loadConversations();
    } else if (action === "load-more") {
      store.loadMoreConversations();
    }
  });

  els.toggleSettingsBtn.addEventListener("click", () => store.toggleSettings());

  els.connectionModeSelect.addEventListener("change", (event) => {
    const mode = event.target.value;
    try {
      sessionStorage.setItem(SESSION_MODE_KEY, mode);
    } catch {
      // Ignore
    }
    store.setConnectionMode(mode);
  });

  els.apiTokenInput.addEventListener("input", (event) => {
    const token = event.target.value;
    try {
      sessionStorage.setItem(SESSION_TOKEN_KEY, token);
    } catch {
      // Ignore
    }
    store.setApiToken(token);
  });

  els.modeChatBtn.addEventListener("click", () => store.setMode("chat"));
  els.modeRagBtn.addEventListener("click", () => store.setMode("rag"));

  els.modelSelect.addEventListener("change", (event) => {
    store.setSelectedModel(event.target.value);
  });

  els.errorDismissBtn.addEventListener("click", () => store.clearError());
  els.errorRetryBtn.addEventListener("click", () => store.retryLastAction());

  els.viewport.addEventListener("click", (event) => {
    const card = event.target.closest("button[data-starter-idx]");
    if (!card) return;
    const starter = STARTER_PROMPTS[Number(card.dataset.starterIdx)];
    if (!starter) return;
    store.setMode(starter.mode);
    store.setDraftMessage(starter.prompt);
    store.sendMessage(starter.prompt);
  });

  els.messageInput.addEventListener("input", (event) => {
    store.setDraftMessage(event.target.value);
    autoResizeTextarea();
  });

  els.messageInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      store.sendMessage();
    }
  });

  els.composerForm.addEventListener("submit", (event) => {
    event.preventDefault();
    store.sendMessage();
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      if (store.state.pendingDeleteId) {
        store.cancelDeleteConversation();
      } else if (store.state.isSidebarOpen) {
        store.toggleSidebar(false);
      }
    }
  });

  // Back/forward (and manual edits of the #conversation= fragment) open what the URL names.
  // Both events can fire for one traversal; navigateTo is idempotent.
  const followUrl = () => {
    urlNavigation.cleanInvalid();
    store.navigateTo(urlNavigation.read());
  };
  window.addEventListener("popstate", followUrl);
  window.addEventListener("hashchange", followUrl);

  // Coming back to this tab: catch up on changes a missed broadcast would have told us about
  // (one list request + one messages request; no background polling).
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") store.revalidate();
  });

  render(store.state);
  urlNavigation.cleanInvalid();
  store.initialize();
}

mountApp();
