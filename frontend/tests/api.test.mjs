import test from "node:test";
import assert from "node:assert/strict";

import {
  CHAT_TIMEOUT_MS,
  DEFAULT_TIMEOUT_MS,
  LocalMindApiClient,
  LocalMindApiError,
  formatActionableError,
} from "../src/api.js";
import { MockBackend } from "../src/mockBackend.js";
import { ChatStore } from "../src/store.js";

test("configured timeouts match ARCHITECTURE.md §4.1a (130s chat, 10s default)", () => {
  const client = new LocalMindApiClient();
  assert.equal(CHAT_TIMEOUT_MS, 130_000);
  assert.equal(DEFAULT_TIMEOUT_MS, 10_000);
  assert.equal(client.chatTimeoutMs, 130_000);
  assert.equal(client.defaultTimeoutMs, 10_000);
});

test("sendChat sends exact CHAT v1 schema {message, mode, conversation_id, model} (extra='forbid' safe)", async () => {
  const captured = [];
  const fakeFetch = async (url, init) => {
    captured.push({ url, init, body: JSON.parse(init.body) });
    return new Response(
      JSON.stringify({
        conversation_id: "11111111-1111-4111-8111-111111111111",
        message_id: "22222222-2222-4222-8222-222222222222",
        mode: "chat",
        answer: "Hello locally!",
        model: "qwen2.5:7b-instruct",
        grounded: false,
        citations: [],
        created_at: "2026-12-05T09:00:00Z",
      }),
      { status: 200, headers: { "Content-Type": "application/json" } }
    );
  };

  const client = new LocalMindApiClient({
    baseUrl: "http://127.0.0.1:8000/api/v1",
    connectionMode: "live",
    token: "secret-local-token",
    fetchImpl: fakeFetch,
  });

  const res = await client.sendChat({
    message: "  Explain WAL mode in SQLite  ",
    mode: "chat",
    conversationId: null,
    model: "qwen2.5:7b-instruct",
    extraIgnoredField: "must-not-be-sent",
  });

  assert.equal(captured.length, 1);
  assert.equal(captured[0].url, "http://127.0.0.1:8000/api/v1/chat");
  assert.equal(captured[0].init.method, "POST");
  assert.equal(captured[0].init.headers["Content-Type"], "application/json");
  assert.equal(captured[0].init.headers["X-LocalMind-Token"], "secret-local-token");
  assert.ok(captured[0].init.signal instanceof AbortSignal);
  assert.deepEqual(captured[0].body, {
    message: "Explain WAL mode in SQLite",
    mode: "chat",
    conversation_id: null,
    model: "qwen2.5:7b-instruct",
  });
  assert.equal(res.answer, "Hello locally!");
});

test("sendChat validates empty, >8,000 chars, and invalid model names before network call", async () => {
  let called = false;
  const client = new LocalMindApiClient({
    connectionMode: "live",
    fetchImpl: async () => {
      called = true;
      return new Response("{}", { status: 200 });
    },
  });

  await assert.rejects(
    () => client.sendChat({ message: "   \n\t  " }),
    (err) => err instanceof LocalMindApiError && err.code === "VALIDATION_ERROR" && err.status === 400
  );

  await assert.rejects(
    () => client.sendChat({ message: "a".repeat(8001) }),
    (err) => err instanceof LocalMindApiError && err.code === "VALIDATION_ERROR" && err.status === 400
  );

  await assert.rejects(
    () => client.sendChat({ message: "Valid msg", model: "bad model spaces!" }),
    (err) => err instanceof LocalMindApiError && err.code === "VALIDATION_ERROR" && err.status === 400
  );

  assert.equal(called, false);
});

test("auto mode keeps live /models and /chat active even when M1b /conversations returns 404", async () => {
  let liveChatCalls = 0;
  const fakeFetch = async (url, init) => {
    if (url.endsWith("/health")) {
      return new Response(
        JSON.stringify({
          status: "ok",
          ollama: "up",
          chat_model_available: true,
          embed_model_available: true,
          version: "0.1.0",
        }),
        { status: 200 }
      );
    }
    if (url.endsWith("/models")) {
      return new Response(
        JSON.stringify({
          models: [{ name: "qwen3:4b", size_bytes: 2500000000 }],
          default_chat_model: "qwen3:4b",
          embed_model: "bge-m3",
        }),
        { status: 200 }
      );
    }
    if (url.includes("/conversations")) {
      return new Response(
        JSON.stringify({ error: { code: "NOT_FOUND", message: "Not Found", details: {} } }),
        { status: 404 }
      );
    }
    if (url.endsWith("/chat") && init?.method === "POST") {
      liveChatCalls += 1;
      return new Response(
        JSON.stringify({
          conversation_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
          message_id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
          mode: "chat",
          answer: "Live M1 backend answer!",
          model: "qwen3:4b",
          grounded: false,
          citations: [],
          created_at: "2026-12-05T09:10:00Z",
        }),
        { status: 200 }
      );
    }
    return new Response("{}", { status: 404 });
  };

  const client = new LocalMindApiClient({
    connectionMode: "auto",
    fetchImpl: fakeFetch,
    mockBackend: new MockBackend({ latencyMs: 0 }),
  });
  const store = new ChatStore(client);
  await store.initialize();

  assert.equal(client.usingMockFallback, false);
  assert.equal(client.usingConversationsFallback, true);
  assert.equal(store.state.selectedModel, "qwen3:4b");

  await store.sendMessage("Hello live M1 backend");
  assert.equal(liveChatCalls, 1);
  assert.equal(store.state.messages[1].content, "Live M1 backend answer!");
  assert.equal(store.state.conversations.length, 1);
});

test("auto mode falls back to MockBackend when backend is unreachable (API_UNREACHABLE)", async () => {
  const client = new LocalMindApiClient({
    connectionMode: "auto",
    fetchImpl: async () => {
      throw new TypeError("connect ECONNREFUSED 127.0.0.1:8000");
    },
    mockBackend: new MockBackend({ latencyMs: 0, seed: true }),
  });

  const health = await client.health();
  assert.equal(health.status, "ok");
  assert.equal(client.usingMockFallback, true);
});

test("all API_CONTRACT.md error codes map to distinct user-friendly messages without echoing private text", async () => {
  const codes = [
    [503, "LLM_UNAVAILABLE", /ollama/i],
    [504, "LLM_TIMEOUT", /timed out|shorter prompt/i],
    [400, "MODEL_NOT_FOUND", /ollama pull/i],
    [501, "NOT_IMPLEMENTED", /Plain Chat/i],
    [404, "NOT_FOUND", /no longer exists/i],
    [401, "UNAUTHORIZED", /X-LocalMind-Token/i],
    [0, "API_UNREACHABLE", /run_api\.ps1/i],
  ];

  for (const [status, code, pattern] of codes) {
    const err = new LocalMindApiError({ status, code, message: `Server reported ${code}.` });
    const formatted = formatActionableError(err);
    assert.equal(formatted.code, code);
    assert.match(formatted.message, pattern);
  }
});
