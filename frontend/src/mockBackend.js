/**
 * Deterministic mock backend implementing docs/API.md (v1) contracts
 * for offline development and when backend M1 routes are not yet available.
 */

const STORAGE_KEY = "localmind_mock_state_v1";

export const DEFAULT_MOCK_MODELS = {
  models: [
    { name: "qwen2.5:7b-instruct", size_bytes: 4683087332 },
    { name: "llama3.1:8b-instruct", size_bytes: 4920738816 },
    { name: "qwen2.5-coder:7b", size_bytes: 4712301568 },
  ],
  default_chat_model: "qwen2.5:7b-instruct",
  embed_model: "bge-m3",
};

export const DEFAULT_MOCK_DOCUMENTS = [
  {
    id: "7b2e4f10-8a11-4c2a-9e12-000000000001",
    path: "D:/Docs/Notes/hop_dong_dich_vu.pdf",
    directory_id: "notes",
    file_type: "pdf",
    size_bytes: 182233,
    status: "indexed",
    chunk_count: 48,
    error: null,
    indexed_at: "2026-12-05T08:00:00Z",
  },
  {
    id: "9c4a1d22-3b55-4e91-8a40-000000000002",
    path: "D:/Work/Specs/architecture_security.md.txt",
    directory_id: "specs",
    file_type: "txt",
    size_bytes: 24580,
    status: "indexed",
    chunk_count: 19,
    error: null,
    indexed_at: "2026-12-05T08:05:00Z",
  },
];

function makeUuid() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (ch) => {
    const rand = Math.floor(Math.random() * 16);
    const val = ch === "x" ? rand : (rand & 0x3) | 0x8;
    return val.toString(16);
  });
}

function nowIso() {
  return new Date().toISOString().replace(/\.\d{3}Z$/, "Z");
}

export function autoTitleFromMessage(message) {
  const normalized = String(message || "").trim().replace(/\s+/g, " ");
  if (normalized.length <= 56) {
    return normalized || "New conversation";
  }
  return `${normalized.slice(0, 53).trimEnd()}…`;
}

function createSeedState() {
  const convId = "1d6c9a00-1111-4222-8333-444455556666";
  return {
    conversations: [
      {
        id: convId,
        title: "Hợp đồng có điều khoản phạt chậm thanh toán không?",
        created_at: "2026-12-05T08:29:00Z",
        updated_at: "2026-12-05T08:30:00Z",
      },
    ],
    messagesByConv: {
      [convId]: [
        {
          id: "a9f00000-1111-4222-8333-000000000001",
          role: "user",
          mode: "rag",
          content: "Hợp đồng có điều khoản phạt chậm thanh toán không?",
          model: null,
          citations: [],
          created_at: "2026-12-05T08:29:30Z",
        },
        {
          id: "a9f00000-1111-4222-8333-000000000002",
          role: "assistant",
          mode: "rag",
          content:
            "Có. Hợp đồng quy định phạt 0,05%/ngày trên số tiền chậm thanh toán, tối đa không vượt quá 8% giá trị phần nghĩa vụ bị vi phạm [1].",
          model: "qwen2.5:7b-instruct",
          citations: [
            {
              source_index: 1,
              document_id: "7b2e4f10-8a11-4c2a-9e12-000000000001",
              document_path: "D:/Docs/Notes/hop_dong_dich_vu.pdf",
              page: 4,
              chunk_id: "7b2e4f10-8a11-4c2a-9e12-000000000001:12",
              score: 0.86,
              snippet:
                "Điều 7.2 — Bên B chịu phạt chậm thanh toán 0,05% mỗi ngày trên số tiền chậm thanh toán, nhưng tổng mức phạt không quá 8% giá trị phần nghĩa vụ vi phạm.",
            },
          ],
          created_at: "2026-12-05T08:30:00Z",
        },
      ],
    },
  };
}

export class MockBackend {
  /**
   * @param {{ storage?: Storage | null, latencyMs?: number, seed?: boolean }} options
   */
  constructor(options = {}) {
    this.storage = options.storage ?? null;
    this.latencyMs = options.latencyMs ?? 220;
    this.seed = options.seed !== false;
    this.state = this._load();
  }

  _load() {
    if (this.storage) {
      try {
        const raw = this.storage.getItem(STORAGE_KEY);
        if (raw) {
          const parsed = JSON.parse(raw);
          if (parsed && Array.isArray(parsed.conversations) && parsed.messagesByConv) {
            return parsed;
          }
        }
      } catch {
        // Ignore corrupted storage and reset cleanly.
      }
    }
    const initial = this.seed ? createSeedState() : { conversations: [], messagesByConv: {} };
    this._save(initial);
    return initial;
  }

  _save(state = this.state) {
    if (!this.storage) {
      return;
    }
    try {
      this.storage.setItem(STORAGE_KEY, JSON.stringify(state));
    } catch {
      // Ignore quota errors in restricted environments.
    }
  }

  async _delay() {
    if (this.latencyMs > 0) {
      await new Promise((resolve) => setTimeout(resolve, this.latencyMs));
    }
  }

  _makeApiError(status, code, message, details = {}) {
    const err = new Error(message);
    err.status = status;
    err.code = code;
    err.details = details;
    return err;
  }

  async health() {
    await this._delay();
    return {
      status: "ok",
      ollama: "up",
      chat_model_available: true,
      embed_model_available: true,
      indexed_documents: DEFAULT_MOCK_DOCUMENTS.length,
      version: "0.1.0",
    };
  }

  async listModels() {
    await this._delay();
    return structuredClone(DEFAULT_MOCK_MODELS);
  }

  async listDocuments({ status = "indexed", limit = 20, offset = 0 } = {}) {
    await this._delay();
    const filtered = status
      ? DEFAULT_MOCK_DOCUMENTS.filter((doc) => doc.status === status)
      : DEFAULT_MOCK_DOCUMENTS;
    return {
      items: structuredClone(filtered.slice(offset, offset + limit)),
      total: filtered.length,
    };
  }

  async listConversations({ limit = 20, offset = 0 } = {}) {
    await this._delay();
    const sorted = [...this.state.conversations].sort((a, b) =>
      b.updated_at.localeCompare(a.updated_at)
    );
    const items = sorted.slice(offset, offset + limit).map((conv) => ({
      id: conv.id,
      title: conv.title,
      message_count: (this.state.messagesByConv[conv.id] || []).length,
      created_at: conv.created_at,
      updated_at: conv.updated_at,
    }));
    return {
      items,
      total: sorted.length,
    };
  }

  async getConversationMessages(conversationId) {
    await this._delay();
    const conv = this.state.conversations.find((item) => item.id === conversationId);
    if (!conv) {
      throw this._makeApiError(404, "NOT_FOUND", `Conversation ${conversationId} not found.`);
    }
    return {
      conversation_id: conversationId,
      items: structuredClone(this.state.messagesByConv[conversationId] || []),
    };
  }

  async deleteConversation(conversationId) {
    await this._delay();
    const idx = this.state.conversations.findIndex((item) => item.id === conversationId);
    if (idx === -1) {
      throw this._makeApiError(404, "NOT_FOUND", `Conversation ${conversationId} not found.`);
    }
    this.state.conversations.splice(idx, 1);
    delete this.state.messagesByConv[conversationId];
    this._save();
  }

  async sendChat(payload) {
    await this._delay();

    const allowedKeys = new Set([
      "message",
      "mode",
      "conversation_id",
      "model",
    ]);
    for (const key of Object.keys(payload || {})) {
      if (!allowedKeys.has(key)) {
        throw this._makeApiError(400, "VALIDATION_ERROR", `Unknown field: ${key}`);
      }
    }

    const trimmed = typeof payload?.message === "string" ? payload.message.trim() : "";
    if (!trimmed) {
      throw this._makeApiError(400, "VALIDATION_ERROR", "message must not be empty");
    }
    if (trimmed.length > 8000) {
      throw this._makeApiError(
        400,
        "VALIDATION_ERROR",
        "message must be at most 8,000 characters after trim"
      );
    }

    // Deterministic hooks for QA / automated testing of error codes per docs/API_CONTRACT.md
    if (trimmed === "/simulate-ollama-down") {
      throw this._makeApiError(
        503,
        "LLM_UNAVAILABLE",
        "Ollama is unreachable at 127.0.0.1:11434. Start Ollama and retry."
      );
    }
    if (trimmed === "/simulate-timeout") {
      throw this._makeApiError(
        504,
        "LLM_TIMEOUT",
        "Ollama did not answer within LOCALMIND_OLLAMA_CHAT_TIMEOUT_SECONDS (120s)."
      );
    }

    const mode = payload.mode || "chat";
    if (mode !== "chat" && mode !== "rag") {
      throw this._makeApiError(400, "VALIDATION_ERROR", "mode must be 'chat' or 'rag'");
    }

    const selectedModel = payload.model || DEFAULT_MOCK_MODELS.default_chat_model;
    const knownModels = new Set(DEFAULT_MOCK_MODELS.models.map((m) => m.name));
    if (payload.model && !knownModels.has(selectedModel)) {
      throw this._makeApiError(
        400,
        "MODEL_NOT_FOUND",
        `Model '${selectedModel}' is not installed in Ollama.`
      );
    }

    let conversationId = payload.conversation_id ?? null;
    const timestamp = nowIso();

    if (conversationId) {
      const existing = this.state.conversations.find((c) => c.id === conversationId);
      if (!existing) {
        throw this._makeApiError(404, "NOT_FOUND", `Conversation ${conversationId} not found.`);
      }
      existing.updated_at = timestamp;
    } else {
      conversationId = makeUuid();
      this.state.conversations.unshift({
        id: conversationId,
        title: autoTitleFromMessage(trimmed),
        created_at: timestamp,
        updated_at: timestamp,
      });
      this.state.messagesByConv[conversationId] = [];
    }

    const history = this.state.messagesByConv[conversationId];
    const userMessage = {
      id: makeUuid(),
      role: "user",
      mode,
      content: trimmed,
      model: null,
      citations: [],
      created_at: timestamp,
    };
    history.push(userMessage);

    const reply = this._buildReply({
      message: trimmed,
      mode,
      documentIds: payload.document_ids ?? null,
      historyCount: history.length,
    });

    const assistantMessageId = makeUuid();
    const assistantCreatedAt = nowIso();
    history.push({
      id: assistantMessageId,
      role: "assistant",
      mode,
      content: reply.answer,
      model: selectedModel,
      citations: reply.citations,
      created_at: assistantCreatedAt,
    });

    this._save();

    return {
      conversation_id: conversationId,
      message_id: assistantMessageId,
      mode,
      answer: reply.answer,
      model: selectedModel,
      grounded: reply.grounded,
      citations: reply.citations,
      created_at: assistantCreatedAt,
    };
  }

  _buildReply({ message, mode, documentIds, historyCount }) {
    const lower = message.toLowerCase();

    if (mode === "rag") {
      const allowedDocs = Array.isArray(documentIds) && documentIds.length > 0
        ? new Set(documentIds)
        : null;

      // Simulate FR-RAG-5: unanswerable question returns fixed not-found message, grounded=false, citations=[]
      const mentionsNotIndexed =
        lower.includes("weather") ||
        lower.includes("stock price") ||
        lower.includes("flight") ||
        lower.includes("không có trong tài liệu") ||
        lower.includes("unanswerable");

      if (mentionsNotIndexed) {
        return {
          answer: "Not found in indexed documents. Try indexing relevant files or switching to Chat mode.",
          grounded: false,
          citations: [],
        };
      }

      const candidates = [
        {
          match: ["phạt", "thanh toán", "hợp đồng", "contract", "penalty", "payment"],
          docId: "7b2e4f10-8a11-4c2a-9e12-000000000001",
          answer:
            "Based on the indexed service contract, late payments incur a penalty of 0.05% per day on the overdue amount, capped at 8% of the breached obligation value [1].",
          citation: {
            source_index: 1,
            document_id: "7b2e4f10-8a11-4c2a-9e12-000000000001",
            document_path: "D:/Docs/Notes/hop_dong_dich_vu.pdf",
            page: 4,
            chunk_id: "7b2e4f10-8a11-4c2a-9e12-000000000001:12",
            score: 0.86,
            snippet:
              "Điều 7.2 — Bên B chịu phạt chậm thanh toán 0,05% mỗi ngày trên số tiền chậm thanh toán, nhưng tổng mức phạt không quá 8% giá trị phần nghĩa vụ vi phạm.",
          },
        },
        {
          match: ["security", "privacy", "loopback", "127.0.0.1", "architecture", "bảo mật", "pathguard"],
          docId: "9c4a1d22-3b55-4e91-8a40-000000000002",
          answer:
            "LocalMind enforces strict local-only privacy: the API binds exclusively to `127.0.0.1`, disables ChromaDB and FastAPI telemetry, and validates all file access through `PathGuard` against `.env` approved directories [1].",
          citation: {
            source_index: 1,
            document_id: "9c4a1d22-3b55-4e91-8a40-000000000002",
            document_path: "D:/Work/Specs/architecture_security.md.txt",
            page: null,
            chunk_id: "9c4a1d22-3b55-4e91-8a40-000000000002:3",
            score: 0.91,
            snippet:
              "Section 7: API binds 127.0.0.1; OLLAMA_BASE_URL must resolve to loopback; PathGuard resolves paths strictly against approved roots and rejects UNC or symlink escapes.",
          },
        },
      ];

      const filteredCandidates = candidates.filter(
        (c) => !allowedDocs || allowedDocs.has(c.docId)
      );

      for (const item of filteredCandidates) {
        if (item.match.some((kw) => lower.includes(kw))) {
          return {
            answer: item.answer,
            grounded: true,
            citations: [item.citation],
          };
        }
      }

      if (filteredCandidates.length === 0) {
        return {
          answer: "Not found in indexed documents.",
          grounded: false,
          citations: [],
        };
      }

      const fallback = filteredCandidates[0];
      return {
        answer: `From your indexed local documents regarding "${message.slice(0, 80)}": ${fallback.answer}`,
        grounded: true,
        citations: [fallback.citation],
      };
    }

    // Plain chat mode (mode="chat"): grounded=false, citations=[]
    if (lower.includes("python") || lower.includes("code") || lower.includes("sql") || lower.includes("async")) {
      return {
        answer: [
          "Here is a safe, parameterized pattern you can use locally:",
          "",
          "```python",
          "def get_conversation(conn, conversation_id: str) -> dict | None:",
          '    row = conn.execute(',
          '        "SELECT id, title, updated_at FROM conversations WHERE id = ?",',
          "        (conversation_id,),",
          "    ).fetchone()",
          "    return dict(row) if row else None",
          "```",
          "",
          "Passing parameters as a tuple prevents SQL injection and keeps query plans reusable.",
        ].join("\n"),
        grounded: false,
        citations: [],
      };
    }

    const turnNote =
      historyCount > 2
        ? ` (continuing this local conversation — ${Math.ceil(historyCount / 2)} turns recorded)`
        : "";

    return {
      answer: `I received your message${turnNote}:\n\n> ${message}\n\n*(Mock response active because the FastAPI M1 chat endpoint is not running yet. Switch to **Document Q&A (RAG)** to preview grounded answers with file/page citations.)*`,
      grounded: false,
      citations: [],
    };
  }
}
