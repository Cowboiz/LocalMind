// Regression tests for M1.5: live mode is the default and a failed live request must
// never be answered by the MockBackend. Mock mode exists only as an explicit choice.
import test from "node:test";
import assert from "node:assert/strict";

import {
  LocalMindApiClient,
  LocalMindApiError,
  formatActionableError,
  normalizeConnectionMode,
} from "../src/api.js";
import { MockBackend } from "../src/mockBackend.js";
import { ChatStore } from "../src/store.js";

/** MockBackend whose every method records a call; live mode must never touch it. */
function spyMockBackend() {
  const mock = new MockBackend({ latencyMs: 0, seed: true });
  const calls = [];
  for (const name of [
    "health",
    "listModels",
    "listConversations",
    "getConversationMessages",
    "deleteConversation",
    "sendChat",
  ]) {
    const original = mock[name].bind(mock);
    mock[name] = async (...args) => {
      calls.push(name);
      return original(...args);
    };
  }
  return { mock, calls };
}

const refusedFetch = async () => {
  throw new TypeError("connect ECONNREFUSED 127.0.0.1:8000");
};

const proxy502Fetch = async () =>
  new Response(
    JSON.stringify({
      error: {
        code: "BACKEND_UNREACHABLE",
        message: "Cannot reach LocalMind FastAPI server at http://127.0.0.1:8000.",
        details: {},
      },
    }),
    { status: 502 }
  );

test("live is the default connection mode", () => {
  const client = new LocalMindApiClient();
  assert.equal(client.connectionMode, "live");
  assert.equal(client.usingMockFallback, false);
});

test("legacy or unknown modes normalise to live; only an explicit 'mock' selects mock", () => {
  assert.equal(normalizeConnectionMode("auto"), "live");
  assert.equal(normalizeConnectionMode(undefined), "live");
  assert.equal(normalizeConnectionMode("LIVE"), "live");
  assert.equal(normalizeConnectionMode("mock"), "mock");
  assert.equal(new LocalMindApiClient({ connectionMode: "auto" }).connectionMode, "live");
});

for (const [label, fetchImpl] of [
  ["network refusal", refusedFetch],
  ["proxy 502 BACKEND_UNREACHABLE", proxy502Fetch],
]) {
  test(`live mode surfaces API_UNREACHABLE and never uses the mock (${label})`, async () => {
    const { mock, calls } = spyMockBackend();
    const client = new LocalMindApiClient({ fetchImpl, mockBackend: mock });

    for (const call of [
      () => client.health(),
      () => client.listModels(),
      () => client.listConversations(),
      () => client.sendChat({ message: "synthetic question", conversationId: null }),
    ]) {
      await assert.rejects(call(), (err) => {
        assert.ok(err instanceof LocalMindApiError);
        assert.equal(err.code, "API_UNREACHABLE");
        return true;
      });
    }
    assert.deepEqual(calls, []);
    assert.equal(client.usingMockFallback, false);
  });
}

test("live sendChat 404 on a new conversation is an error, not a simulated answer", async () => {
  const { mock, calls } = spyMockBackend();
  const client = new LocalMindApiClient({
    fetchImpl: async () => new Response("{}", { status: 404 }),
    mockBackend: mock,
  });
  await assert.rejects(client.sendChat({ message: "hello", conversationId: null }), {
    status: 404,
  });
  assert.deepEqual(calls, []);
});

test("store in live mode with backend down shows an actionable, retryable error and no answer", async () => {
  const { mock, calls } = spyMockBackend();
  const store = new ChatStore(new LocalMindApiClient({ fetchImpl: refusedFetch, mockBackend: mock }));

  await store.initialize();
  assert.equal(store.state.error.code, "API_UNREACHABLE");
  assert.equal(store.state.error.canRetry, true);
  assert.match(store.state.error.message, /run_api\.ps1/);
  assert.match(store.state.error.message, /No answer was generated/);

  await store.sendMessage("synthetic question");
  assert.equal(store.state.error.code, "API_UNREACHABLE");
  assert.equal(
    store.state.messages.filter((m) => m.role === "assistant").length,
    0,
    "no assistant message may appear when the live request failed"
  );
  assert.equal(store.state.usingMockFallback, false);
  assert.deepEqual(calls, []);
});

test("API_UNREACHABLE guidance no longer suggests an automatic mock fallback", () => {
  const formatted = formatActionableError(
    new LocalMindApiError({ status: 0, code: "API_UNREACHABLE", message: "x", isNetworkError: true })
  );
  assert.doesNotMatch(formatted.message, /Auto/);
  assert.match(formatted.message, /Retry/);
});

test("explicitly selected mock mode still works and is flagged as mock", async () => {
  const { mock, calls } = spyMockBackend();
  const client = new LocalMindApiClient({ connectionMode: "mock", fetchImpl: refusedFetch, mockBackend: mock });
  const answer = await client.sendChat({ message: "preview", conversationId: null });
  assert.equal(typeof answer.answer, "string");
  assert.equal(client.usingMockFallback, true);
  assert.deepEqual(calls, ["sendChat"]);
});

test("switching from mock back to live stops using the mock", async () => {
  const { mock, calls } = spyMockBackend();
  const client = new LocalMindApiClient({ connectionMode: "mock", fetchImpl: refusedFetch, mockBackend: mock });
  client.setConnectionMode("live");
  assert.equal(client.usingMockFallback, false);
  await assert.rejects(client.health(), { code: "API_UNREACHABLE" });
  assert.deepEqual(calls, []);
});
