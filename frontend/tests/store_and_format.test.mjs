import test from "node:test";
import assert from "node:assert/strict";

import { LocalMindApiClient } from "../src/api.js";
import { MockBackend } from "../src/mockBackend.js";
import { ChatStore } from "../src/store.js";
import { escapeHtml, renderMessageHtml } from "../src/format.js";
import { createFrontendHandler, resolvePublicAsset, validateUpstreamUrl } from "../server.mjs";

const handleFrontendRequest = createFrontendHandler(validateUpstreamUrl("http://127.0.0.1:8000"));
/** A minimal request as Node's http server delivers it (valid Host, local port 4173). */
const localRequest = (url) => ({
  url, method: "GET", headers: { host: "127.0.0.1:4173" },
  rawHeaders: ["Host", "127.0.0.1:4173"], socket: { localPort: 4173 },
});

function makeTestStore({ seed = false } = {}) {
  const mockBackend = new MockBackend({ latencyMs: 0, seed });
  const api = new LocalMindApiClient({
    connectionMode: "mock",
    mockBackend,
  });
  return new ChatStore(api);
}

test("ChatStore lifecycle: empty state -> send chat -> history persisted -> RAG citations -> delete with confirm", async () => {
  const store = makeTestStore({ seed: false });
  await store.initialize();

  assert.equal(store.state.isInitializing, false);
  assert.equal(store.state.conversations.length, 0);
  assert.equal(store.state.messages.length, 0);

  // Send first message (creates new conversation automatically)
  store.setDraftMessage("Explain parameterized queries in Python");
  await store.sendMessage();

  assert.equal(store.state.isSending, false);
  assert.equal(store.state.draftMessage, "");
  assert.ok(store.state.activeConversationId);
  assert.equal(store.state.conversations.length, 1);
  assert.equal(store.state.messages.length, 2);
  assert.equal(store.state.messages[0].role, "user");
  assert.equal(store.state.messages[1].role, "assistant");

  const firstConvId = store.state.activeConversationId;

  // Start a new RAG conversation and verify grounded citations + unanswerable handling
  store.startNewConversation();
  assert.equal(store.state.activeConversationId, null);
  assert.equal(store.state.messages.length, 0);

  store.setMode("rag");
  await store.sendMessage("Hợp đồng có điều khoản phạt chậm thanh toán không?");
  assert.equal(store.state.messages.length, 2);
  assert.equal(store.state.messages[1].grounded, true);
  assert.equal(store.state.messages[1].citations.length, 1);
  assert.equal(store.state.messages[1].citations[0].page, 4);

  // Unanswerable RAG query -> grounded: false, citations: []
  await store.sendMessage("What is tomorrow's weather forecast?");
  assert.equal(store.state.messages.length, 4);
  assert.equal(store.state.messages[3].grounded, false);
  assert.deepEqual(store.state.messages[3].citations, []);

  // Switch back to first conversation
  await store.selectConversation(firstConvId);
  assert.equal(store.state.activeConversationId, firstConvId);
  assert.equal(store.state.messages.length, 2);

  // Delete requires confirmation: request -> cancel -> request -> confirm
  store.requestDeleteConversation(firstConvId);
  assert.equal(store.state.pendingDeleteId, firstConvId);
  store.cancelDeleteConversation();
  assert.equal(store.state.pendingDeleteId, null);
  assert.equal(store.state.conversations.length, 2);

  store.requestDeleteConversation(firstConvId);
  await store.confirmDeleteConversation();
  assert.equal(store.state.conversations.length, 1);
  assert.equal(store.state.activeConversationId, null);
  assert.equal(store.state.messages.length, 0);
});

test("ChatStore preserves user draft and enables retry when LLM fails (503)", async () => {
  const store = makeTestStore({ seed: false });
  await store.initialize();

  store.setDraftMessage("/simulate-ollama-down");
  await store.sendMessage();

  assert.equal(store.state.isSending, false);
  assert.equal(store.state.draftMessage, "/simulate-ollama-down");
  assert.ok(store.state.error);
  assert.equal(store.state.error.code, "LLM_UNAVAILABLE");
  assert.equal(store.state.error.canRetry, true);
});

test("renderMessageHtml escapes untrusted HTML/XSS in prose and code blocks and links valid citations", () => {
  const malicious = [
    'Alert: <script>alert("xss")</script> and <img src=x onerror=alert(1)> [1] plus invalid [9].',
    "",
    "```html",
    "<script>steal()</script>",
    "```",
  ].join("\n");

  const html = renderMessageHtml(malicious, [{ source_index: 1 }]);

  assert.equal(html.includes("<script>"), false);
  assert.equal(html.includes("<img"), false);
  assert.equal(html.includes("&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;"), true);
  assert.equal(html.includes('class="citation-ref"'), true);
  assert.equal(html.includes("[9]"), true);
  assert.equal(html.includes('title="Source [9]"'), false);
  assert.equal(escapeHtml(`"a'b<c>&d`), "&quot;a&#39;b&lt;c&gt;&amp;d");
});

test("Frontend static handler serves index.html and blocks path traversal", async () => {
  // Direct path guard assertions
  assert.equal(resolvePublicAsset("/").status, 200);
  assert.equal(resolvePublicAsset("/src/app.js").status, 200);
  assert.equal(resolvePublicAsset("/..%2fpyproject.toml").status, 404); // not an approved asset
  assert.equal(resolvePublicAsset("/..%5cpyproject.toml").status, 400); // backslash never valid
  assert.equal(resolvePublicAsset("/%E0%A4%A").status, 400);

  // Full HTTP handler assertion without opening sockets
  let statusCode = 0;
  let headers = {};
  let body = Buffer.alloc(0);
  const mockRes = {
    writeHead(code, hdrs) {
      statusCode = code;
      headers = hdrs;
    },
    end(chunk) {
      body = Buffer.isBuffer(chunk) ? chunk : Buffer.from(String(chunk || ""));
    },
  };

  await handleFrontendRequest(localRequest("/"), mockRes);
  assert.equal(statusCode, 200);
  assert.match(headers["content-type"], /text\/html/);
  assert.match(body.toString("utf8"), /LocalMind/);

  await handleFrontendRequest(localRequest("/..%2f.env"), mockRes);
  assert.equal(statusCode, 404);
});
