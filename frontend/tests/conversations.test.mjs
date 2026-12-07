/**
 * M1b conversation management in live mode against a scripted fake API:
 * list/open/delete, history restore after reload, stale responses, send/switch/delete races.
 * Pure store tests (no DOM, no browser): they verify state transitions, not rendering.
 * Browser tabs are SIMULATED by fakeTab(): its own location + history driven through the real
 * createUrlNavigation(). These are not browser E2E tests.
 */
import test from "node:test";
import assert from "node:assert/strict";

import { LocalMindApiClient } from "../src/api.js";
import { ChatStore, conversationTitle } from "../src/store.js";
import { conversationIdFromHash, createUrlNavigation } from "../src/navigation.js";

const A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const NEW = "cccccccc-cccc-4ccc-8ccc-cccccccccccc";

function deferred() {
  let resolve;
  const promise = new Promise((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

function json(status, body) {
  return new Response(body === undefined ? null : JSON.stringify(body), { status });
}

const notFound = () =>
  json(404, { error: { code: "NOT_FOUND", message: "Conversation not found.", details: {} } });

/**
 * In-memory server following docs/API_CONTRACT.md. `hold[key]` (e.g. "GET A", "POST chat")
 * delays that response until the returned deferred is resolved.
 */
function makeServer() {
  const server = {
    convs: new Map([
      [A, { id: A, title: "Conversation A", created_at: "t01", updated_at: "t02", msgs: [] }],
      [B, { id: B, title: "Conversation B", created_at: "t00", updated_at: "t01", msgs: [] }],
    ]),
    calls: [],
    hold: {},
    listFails: false,
  };
  server.convs.get(A).msgs = [
    { id: "a1", role: "user", mode: "chat", content: "A question", model: null, citations: [], created_at: "t2" },
    { id: "a2", role: "assistant", mode: "chat", content: "A answer", model: "qwen3:4b", citations: [], created_at: "t2" },
  ];
  server.convs.get(B).msgs = [
    { id: "b1", role: "user", mode: "chat", content: "B question", model: null, citations: [], created_at: "t1" },
    { id: "b2", role: "assistant", mode: "chat", content: "B answer", model: "qwen3:4b", citations: [], created_at: "t1" },
  ];
  let clock = 10;

  server.fetch = async (url, init = {}) => {
    const method = init.method || "GET";
    const path = new URL(url, "http://x").pathname.replace("/api/v1", "");
    server.calls.push(`${method} ${path}`);
    const id = path.split("/")[2];
    const key =
      path === "/chat" ? "POST chat" : `${method} ${id === A ? "A" : id === B ? "B" : id}`;
    if (server.hold[key]) await server.hold[key].promise;

    if (path === "/health") {
      return json(200, { status: "ok", ollama: "up", chat_model_available: true, embed_model_available: true, version: "0.1.0" });
    }
    if (path === "/models") {
      return json(200, { models: [{ name: "qwen3:4b", size_bytes: 1 }], default_chat_model: "qwen3:4b", embed_model: "e" });
    }
    if (path === "/conversations") {
      if (server.listFails) return json(503, { error: { code: "SERVICE_UNAVAILABLE", message: "x", details: {} } });
      const items = [...server.convs.values()]
        .sort((x, y) => (x.updated_at < y.updated_at ? 1 : -1))
        .map(({ msgs, ...c }) => ({ ...c, message_count: msgs.length }));
      return json(200, { items, total: items.length });
    }
    if (path.endsWith("/messages")) {
      const conv = server.convs.get(id);
      return conv ? json(200, { conversation_id: id, items: conv.msgs }) : notFound();
    }
    if (method === "DELETE") {
      return server.convs.delete(id) ? new Response(null, { status: 204 }) : notFound();
    }
    if (path === "/chat") {
      const body = JSON.parse(init.body);
      const convId = body.conversation_id ?? NEW;
      if (body.conversation_id && !server.convs.has(convId)) return notFound();
      if (!server.convs.has(convId)) {
        server.convs.set(convId, { id: convId, title: body.message, created_at: "t09", updated_at: "t09", msgs: [] });
      }
      const conv = server.convs.get(convId);
      const at = `t${++clock}`;
      conv.updated_at = at;
      conv.msgs.push(
        { id: `u${clock}`, role: "user", mode: "chat", content: body.message, model: null, citations: [], created_at: at },
        { id: `m${clock}`, role: "assistant", mode: "chat", content: `answer to ${body.message}`, model: "qwen3:4b", citations: [], created_at: at },
      );
      return json(200, {
        conversation_id: convId, message_id: `m${clock}`, mode: "chat", answer: `answer to ${body.message}`,
        model: "qwen3:4b", grounded: false, citations: [], created_at: at,
      });
    }
    return notFound();
  };
  return server;
}

const ORIGIN = "http://127.0.0.1:4173/";

/** A simulated browser tab: own URL and session history (back/forward), like a real tab. */
function fakeTab(url = ORIGIN) {
  const tab = {
    entries: [url],
    index: 0,
    location: { href: url, hash: new URL(url).hash },
    _go(i) {
      tab.index = i;
      tab.location.href = tab.entries[i];
      tab.location.hash = new URL(tab.entries[i]).hash;
    },
    history: {
      pushState(_d, _u, next) {
        tab.entries = [...tab.entries.slice(0, tab.index + 1), next];
        tab._go(tab.entries.length - 1);
      },
      replaceState(_d, _u, next) {
        tab.entries[tab.index] = next;
        tab._go(tab.index);
      },
    },
    get conversation() {
      return conversationIdFromHash(tab.location.hash);
    },
  };
  return tab;
}

/** Open the app in a tab (first load or reload: a new store reading the tab's current URL). */
function makeStore(server, tab = fakeTab()) {
  const api = new LocalMindApiClient({
    connectionMode: "live",
    fetchImpl: server.fetch,
    mockBackend: { listConversations: () => assert.fail("mock backend must not be used in live mode") },
  });
  const navigation = createUrlNavigation(tab);
  return { store: new ChatStore(api, { navigation }), tab, navigation };
}

/** What app.js does on popstate/hashchange. */
async function goBack(tab, store, navigation) {
  tab._go(tab.index - 1);
  await store.navigateTo(navigation.read());
}
async function goForward(tab, store, navigation) {
  tab._go(tab.index + 1);
  await store.navigateTo(navigation.read());
}


test("list comes from the API in server order with total; opening shows saved messages", async () => {
  const server = makeServer();
  const { store } = makeStore(server);
  await store.initialize();

  assert.deepEqual(store.state.conversations.map((c) => c.id), [A, B]);
  assert.equal(store.state.totalConversations, 2);
  assert.equal(store.state.conversations[0].message_count, 2);

  await store.selectConversation(B);
  assert.equal(store.state.activeConversationId, B);
  assert.deepEqual(store.state.messages.map((m) => m.content), ["B question", "B answer"]);
});

test("continuing a conversation appends the turn and moves it to the top of the list", async () => {
  const server = makeServer();
  const { store } = makeStore(server);
  await store.initialize();
  await store.selectConversation(B);

  await store.sendMessage("follow-up");
  assert.equal(store.state.activeConversationId, B);
  assert.deepEqual(store.state.messages.map((m) => m.role), ["user", "assistant", "user", "assistant"]);
  assert.deepEqual(store.state.conversations.map((c) => c.id), [B, A]);
});

test("a new conversation through the chat flow becomes active and listed", async () => {
  const server = makeServer();
  const { store, tab } = makeStore(server);
  await store.initialize();
  store.startNewConversation();

  await store.sendMessage("brand new");
  assert.equal(store.state.activeConversationId, NEW);
  assert.equal(store.state.conversations[0].id, NEW);
  assert.equal(store.state.totalConversations, 3);
  assert.equal(tab.conversation, NEW);
  assert.equal(tab.entries.length, 1); // the new id replaced the entry, no extra history step
});

test("stale messages response: the last opened conversation wins", async () => {
  const server = makeServer();
  const { store } = makeStore(server);
  await store.initialize();

  server.hold["GET A"] = deferred();
  const slowA = store.selectConversation(A);
  await store.selectConversation(B);
  server.hold["GET A"].resolve();
  await slowA;

  assert.equal(store.state.activeConversationId, B);
  assert.deepEqual(store.state.messages.map((m) => m.content), ["B question", "B answer"]);
  assert.equal(store.state.isLoadingMessages, false);
});

test("duplicate send is prevented while a request is pending", async () => {
  const server = makeServer();
  const { store } = makeStore(server);
  await store.initialize();
  await store.selectConversation(A);

  server.hold["POST chat"] = deferred();
  const first = store.sendMessage("once");
  const second = store.sendMessage("twice");
  assert.equal(store.state.isSending, true);
  server.hold["POST chat"].resolve();
  await Promise.all([first, second]);

  assert.equal(server.calls.filter((c) => c === "POST /chat").length, 1);
  assert.equal(server.convs.get(A).msgs.length, 4);
});

test("switching while a send is pending: the answer never lands in the other conversation", async () => {
  const server = makeServer();
  const { store } = makeStore(server);
  await store.initialize();
  await store.selectConversation(A);

  server.hold["POST chat"] = deferred();
  const sending = store.sendMessage("for A");
  assert.equal(store.state.pendingUserMessage?.content, "for A");

  await store.selectConversation(B);
  assert.equal(store.state.pendingUserMessage, null); // typing indicator only in A
  server.hold["POST chat"].resolve();
  await sending;

  assert.equal(store.state.activeConversationId, B);
  assert.deepEqual(store.state.messages.map((m) => m.content), ["B question", "B answer"]);
  assert.equal(store.state.isSending, false);

  // Back in A, the stored turn is loaded from the server (no local duplicate).
  await store.selectConversation(A);
  assert.deepEqual(store.state.messages.map((m) => m.content), [
    "A question", "A answer", "for A", "answer to for A",
  ]);
});

test("leaving and returning while pending reloads A from the server, no duplicate turn", async () => {
  const server = makeServer();
  const { store } = makeStore(server);
  await store.initialize();
  await store.selectConversation(A);

  server.hold["POST chat"] = deferred();
  const sending = store.sendMessage("round trip");
  await store.selectConversation(B);
  await store.selectConversation(A);
  assert.equal(store.state.pendingUserMessage?.content, "round trip");
  server.hold["POST chat"].resolve();
  await sending;
  await new Promise((r) => setTimeout(r, 0)); // let the reload settle

  const contents = store.state.messages.map((m) => m.content);
  assert.deepEqual(contents, ["A question", "A answer", "round trip", "answer to round trip"]);
});

test("delete requires confirmation; deleting the open conversation resets to a new chat", async () => {
  const server = makeServer();
  const { store, tab } = makeStore(server);
  await store.initialize();
  await store.selectConversation(A);

  store.requestDeleteConversation(A);
  store.cancelDeleteConversation();
  assert.ok(server.convs.has(A));

  store.requestDeleteConversation(A);
  await store.confirmDeleteConversation();
  assert.equal(server.convs.has(A), false);
  assert.equal(store.state.activeConversationId, null);
  assert.deepEqual(store.state.messages, []);
  assert.deepEqual(store.state.conversations.map((c) => c.id), [B]);
  assert.equal(store.state.totalConversations, 1);
  assert.equal(tab.conversation, null); // the deleted id is dropped from the URL
});

test("deleting an already-deleted conversation is not an error", async () => {
  const server = makeServer();
  const { store } = makeStore(server);
  await store.initialize();
  server.convs.delete(B); // deleted in another tab

  await store.confirmDeleteConversation(B);
  assert.equal(store.state.error, null);
  assert.deepEqual(store.state.conversations.map((c) => c.id), [A]);
});

test("send to a conversation deleted meanwhile: 404, nothing shown as answered, draft kept", async () => {
  const server = makeServer();
  const { store } = makeStore(server);
  await store.initialize();
  await store.selectConversation(A);
  server.convs.delete(A);

  await store.sendMessage("too late");
  assert.equal(store.state.error?.code, "NOT_FOUND");
  assert.equal(store.state.activeConversationId, null);
  assert.deepEqual(store.state.messages, []);
  assert.equal(store.state.draftMessage, "too late");
  assert.deepEqual(store.state.conversations.map((c) => c.id), [B]);
});

test("history list failure shows its own error with retry and keeps chat usable", async () => {
  const server = makeServer();
  server.listFails = true;
  const { store } = makeStore(server);
  await store.initialize();

  assert.equal(store.state.isInitializing, false);
  assert.equal(store.state.error, null);
  assert.equal(store.state.conversationsError?.code, "SERVICE_UNAVAILABLE");
  assert.deepEqual(store.state.conversations, []);

  server.listFails = false;
  assert.equal(await store.loadConversations(), true);
  assert.equal(store.state.conversationsError, null);
  assert.equal(store.state.conversations.length, 2);
});

test("stale list response: only the newest list request is applied", async () => {
  const server = makeServer();
  const { store } = makeStore(server);
  await store.initialize();

  const gate = deferred();
  const baseFetch = server.fetch;
  let listCalls = 0;
  store.api.fetchImpl = async (url, init) => {
    if (!url.includes("/conversations?")) return baseFetch(url, init);
    listCalls += 1;
    if (listCalls === 1) {
      const stale = await baseFetch(url, init); // snapshot taken now: [A, B]
      await gate.promise; // ...but delivered after the newer request
      return stale;
    }
    return baseFetch(url, init);
  };

  const older = store.loadConversations();
  await new Promise((r) => setTimeout(r, 0));
  server.convs.delete(B);
  assert.equal(await store.loadConversations(), true);
  gate.resolve();
  assert.equal(await older, false);
  assert.deepEqual(store.state.conversations.map((c) => c.id), [A]);
});

// ------------------------------------------------- reload restore (per tab, simulated)

test("single tab: reload restores the conversation that was open (A and B)", async () => {
  const server = makeServer();
  for (const id of [A, B]) {
    const first = makeStore(server);
    await first.store.initialize();
    await first.store.selectConversation(id);
    assert.equal(first.tab.conversation, id);

    const reloaded = makeStore(server, first.tab).store; // same tab, same URL
    await reloaded.initialize();
    assert.equal(reloaded.state.activeConversationId, id);
    assert.equal(reloaded.state.messages[0].content, id === A ? "A question" : "B question");
  }
});

test("two tabs keep different conversations; reloading one never changes the other", async () => {
  const server = makeServer();
  const tab1 = makeStore(server);
  const tab2 = makeStore(server);
  await tab1.store.initialize();
  await tab2.store.initialize();
  await tab1.store.selectConversation(A);
  await tab2.store.selectConversation(B); // opened last: with localStorage this won on reload

  const reload1 = makeStore(server, tab1.tab).store;
  await reload1.initialize();
  assert.equal(reload1.state.activeConversationId, A);

  const reload2 = makeStore(server, tab2.tab).store;
  await reload2.initialize();
  assert.equal(reload2.state.activeConversationId, B);
  assert.equal(tab1.tab.conversation, A);
});

test("list refresh never replaces the open conversation with the first list item", async () => {
  const server = makeServer();
  const { store, tab } = makeStore(server);
  await store.initialize();
  await store.selectConversation(B); // B is second in the list (A is newer)

  await store.loadConversations();
  await store.sendMessage("bump"); // B moves to the top, list reloads
  await store.loadConversations();
  assert.equal(store.state.activeConversationId, B);
  assert.equal(tab.conversation, B);

  const reloaded = makeStore(server, tab).store;
  server.convs.get(A).updated_at = "t99"; // A is now first in the list
  await reloaded.initialize();
  assert.equal(reloaded.state.conversations[0].id, A);
  assert.equal(reloaded.state.activeConversationId, B);
});

test("deleted or malformed ids in the URL fall back to a new chat quietly", async () => {
  const server = makeServer();
  const deletedTab = fakeTab(`${ORIGIN}#conversation=${A}`);
  server.convs.delete(A);
  const deleted = makeStore(server, deletedTab).store;
  await deleted.initialize();
  assert.equal(deleted.state.activeConversationId, null);
  assert.equal(deleted.state.error, null);
  assert.equal(deletedTab.conversation, null);
  assert.equal(deletedTab.location.href, ORIGIN);

  const badTab = fakeTab(`${ORIGIN}#conversation=not-a-uuid`);
  const bad = makeStore(server, badTab);
  bad.navigation.cleanInvalid(); // what app.js does before initialize()
  await bad.store.initialize();
  assert.equal(badTab.location.href, ORIGIN);
  assert.equal(bad.store.state.activeConversationId, null);
  assert.equal(server.calls.some((c) => c.includes("not-a-uuid")), false);
});

test("back/forward move between conversations without extra history entries", async () => {
  const server = makeServer();
  const { store, tab, navigation } = makeStore(server);
  await store.initialize();
  await store.selectConversation(A);
  await store.selectConversation(B);
  await store.selectConversation(B); // re-click: no duplicate entry
  assert.equal(tab.entries.length, 3); // start, A, B

  await goBack(tab, store, navigation);
  assert.equal(store.state.activeConversationId, A);
  assert.deepEqual(store.state.messages.map((m) => m.content), ["A question", "A answer"]);
  assert.equal(tab.entries.length, 3);

  await goBack(tab, store, navigation);
  assert.equal(store.state.activeConversationId, null); // back to the new-chat start page
  await goForward(tab, store, navigation);
  assert.equal(store.state.activeConversationId, A);

  // popstate and hashchange may both fire: navigating to the open id is a no-op
  const calls = server.calls.length;
  await store.navigateTo(A);
  assert.equal(server.calls.length, calls);
});

test("switching while a send is pending keeps the URL on the conversation being viewed", async () => {
  const server = makeServer();
  const { store, tab } = makeStore(server);
  await store.initialize();
  await store.selectConversation(A);

  server.hold["POST chat"] = deferred();
  const sending = store.sendMessage("for A");
  await store.selectConversation(B);
  server.hold["POST chat"].resolve();
  await sending;

  assert.equal(store.state.activeConversationId, B);
  assert.equal(tab.conversation, B); // the finished send for A did not rewrite the URL
  const reloaded = makeStore(server, tab).store;
  await reloaded.initialize();
  assert.equal(reloaded.state.activeConversationId, B);
});

test("new conversation after reload: New Conversation clears the URL, send names it", async () => {
  const server = makeServer();
  const first = makeStore(server);
  await first.store.initialize();
  await first.store.selectConversation(A);

  const { store, tab } = makeStore(server, first.tab); // reload on A
  await store.initialize();
  assert.equal(store.state.activeConversationId, A);

  store.startNewConversation();
  assert.equal(tab.conversation, null);
  await store.sendMessage("fresh after reload");
  assert.equal(store.state.activeConversationId, NEW);
  assert.equal(tab.conversation, NEW);

  const again = makeStore(server, tab).store;
  await again.initialize();
  assert.equal(again.state.activeConversationId, NEW);
  assert.deepEqual(again.state.messages.map((m) => m.content), [
    "fresh after reload", "answer to fresh after reload",
  ]);
});

test("live errors stay visible on restore: a failing messages call is an error, not a fallback", async () => {
  const server = makeServer();
  const tab = fakeTab(`${ORIGIN}#conversation=${A}`);
  const base = server.fetch;
  server.fetch = async (url, init) =>
    url.includes("/messages")
      ? json(503, { error: { code: "LLM_UNAVAILABLE", message: "x", details: {} } })
      : base(url, init);
  const { store } = makeStore(server, tab);
  await store.initialize();

  assert.equal(store.state.error?.code, "LLM_UNAVAILABLE");
  assert.equal(store.state.error?.canRetry, true);
  assert.equal(store.state.activeConversationId, A); // kept: Retry reloads the same conversation
  assert.equal(tab.conversation, A);
  assert.deepEqual(store.state.messages, []); // never simulated
});

// ------------------------------- M1b final: startup restore, cross-tab deletion (simulated)

/** Simulated BroadcastChannel: delivers asynchronously to every other subscriber, never to the sender. */
function makeHub() {
  const members = new Set();
  const flush = () => new Promise((r) => setTimeout(r, 0));
  return {
    sent: [],
    flush,
    adapter() {
      const member = { handler: null };
      members.add(member);
      return {
        post: (message) => {
          this.sent.push(message);
          for (const other of members) {
            if (other !== member && other.handler) setTimeout(() => other.handler(structuredClone(message)), 0);
          }
        },
        subscribe: (handler) => {
          member.handler = handler;
          return () => members.delete(member);
        },
      };
    },
  };
}

function makeSyncedStore(server, hub, tab = fakeTab()) {
  const api = new LocalMindApiClient({ connectionMode: "live", fetchImpl: server.fetch });
  const navigation = createUrlNavigation(tab);
  return { store: new ChatStore(api, { navigation, broadcast: hub.adapter() }), tab, navigation };
}

test("startup: the URL's conversation opens before health/models finish (no New Conversation flash)", async () => {
  const server = makeServer();
  server.hold["GET undefined"] = deferred(); // /health has no id segment
  const tab = fakeTab(`${ORIGIN}#conversation=${A}`);
  const { store } = makeStore(server, tab);
  const init = store.initialize();
  await new Promise((r) => setTimeout(r, 0));

  assert.equal(store.state.isInitializing, true);
  assert.equal(store.state.activeConversationId, A);
  assert.notEqual(conversationTitle(store.state), "New Conversation");
  assert.deepEqual(store.state.messages.map((m) => m.content), ["A question", "A answer"]);

  server.hold["GET undefined"].resolve();
  await init;
  assert.equal(conversationTitle(store.state), "Conversation A");
  assert.equal(tab.conversation, A);
});

test("backend down on reload keeps the URL id; Retry restores the same conversation", async () => {
  const server = makeServer();
  const base = server.fetch;
  let down = true;
  server.fetch = async (url, init) => {
    if (down) throw new TypeError("Failed to fetch");
    return base(url, init);
  };
  const tab = fakeTab(`${ORIGIN}#conversation=${B}`);
  const { store } = makeStore(server, tab);
  await store.initialize();

  assert.equal(store.state.activeConversationId, B);
  assert.equal(tab.conversation, B); // not cleared by a temporary failure
  assert.equal(store.state.error?.canRetry, true);
  assert.notEqual(conversationTitle(store.state), "New Conversation");

  down = false;
  await store.retryLastAction();
  assert.equal(store.state.error, null);
  assert.deepEqual(store.state.messages.map((m) => m.content), ["B question", "B answer"]);
  assert.equal(tab.entries.length, 1); // Retry added no history entry
});

test("an open conversation missing from the first list page is kept and titled", async () => {
  const server = makeServer();
  const base = server.fetch;
  server.fetch = async (url, init) => {
    const res = await base(url, init);
    if (!url.includes("/conversations?")) return res;
    const page = await res.json(); // simulate A being older than the first page
    return json(200, { items: page.items.filter((c) => c.id !== A), total: page.total });
  };
  const tab = fakeTab(`${ORIGIN}#conversation=${A}`);
  const { store } = makeStore(server, tab);
  await store.initialize();

  assert.equal(store.state.activeConversationId, A);
  assert.equal(store.state.conversations.some((c) => c.id === A), false);
  assert.equal(conversationTitle(store.state), "A question");
  await store.loadConversations();
  assert.equal(store.state.activeConversationId, A);
});

test("cross-tab delete: the viewing tab clears its URL and is told; unrelated tabs are untouched", async () => {
  const server = makeServer();
  const hub = makeHub();
  const viewer = makeSyncedStore(server, hub);
  const deleter = makeSyncedStore(server, hub);
  const bystander = makeSyncedStore(server, hub);
  for (const t of [viewer, deleter, bystander]) await t.store.initialize();
  await viewer.store.selectConversation(A);
  await deleter.store.selectConversation(B);
  await bystander.store.selectConversation(B);

  await deleter.store.confirmDeleteConversation(A);
  await hub.flush();

  assert.deepEqual(hub.sent, [{ type: "conversation-deleted", conversationId: A }]); // id only
  assert.equal(viewer.store.state.activeConversationId, null);
  assert.equal(viewer.tab.conversation, null);
  assert.equal(viewer.store.state.error?.code, "CONVERSATION_DELETED");
  assert.deepEqual(viewer.store.state.conversations.map((c) => c.id), [B]);
  assert.equal(viewer.store.state.totalConversations, 1);

  for (const t of [deleter, bystander]) {
    assert.equal(t.store.state.activeConversationId, B);
    assert.equal(t.tab.conversation, B);
    assert.equal(t.store.state.error, null);
    assert.deepEqual(t.store.state.conversations.map((c) => c.id), [B]);
  }
});

test("duplicate deletion notices are idempotent", async () => {
  const server = makeServer();
  const hub = makeHub();
  const viewer = makeSyncedStore(server, hub);
  const other = hub.adapter();
  await viewer.store.initialize();
  await viewer.store.selectConversation(B);

  other.post({ type: "conversation-deleted", conversationId: A });
  other.post({ type: "conversation-deleted", conversationId: A });
  other.post({ type: "something-else", conversationId: B });
  await hub.flush();

  assert.equal(viewer.store.state.activeConversationId, B);
  assert.equal(viewer.store.state.error, null);
  assert.deepEqual(viewer.store.state.conversations.map((c) => c.id), [B]);
  assert.equal(viewer.store.state.totalConversations, 1); // decremented once
});

test("a late send response after the conversation was deleted in another tab stays quiet", async () => {
  const server = makeServer();
  const hub = makeHub();
  const viewer = makeSyncedStore(server, hub);
  const deleter = makeSyncedStore(server, hub);
  await viewer.store.initialize();
  await deleter.store.initialize();
  await viewer.store.selectConversation(A);

  server.hold["POST chat"] = deferred();
  const sending = viewer.store.sendMessage("written before the delete");
  await deleter.store.confirmDeleteConversation(A);
  await hub.flush();
  assert.equal(viewer.store.state.error?.code, "CONVERSATION_DELETED");

  server.hold["POST chat"].resolve(); // server answers 404: A is gone, nothing stored
  await sending;
  assert.equal(viewer.store.state.activeConversationId, null);
  assert.equal(viewer.store.state.error?.code, "CONVERSATION_DELETED"); // not replaced by NOT_FOUND
  assert.equal(viewer.store.state.draftMessage, "written before the delete"); // text not lost
  assert.equal(viewer.store.state.messages.length, 0);
  assert.equal(server.convs.has(A), false);
});

test("switching away while the old conversation is deleted elsewhere keeps the new one", async () => {
  const server = makeServer();
  const hub = makeHub();
  const viewer = makeSyncedStore(server, hub);
  const deleter = makeSyncedStore(server, hub);
  await viewer.store.initialize();
  await deleter.store.initialize();
  await viewer.store.selectConversation(A);

  server.hold["GET B"] = deferred();
  const switching = viewer.store.selectConversation(B);
  await deleter.store.confirmDeleteConversation(A);
  await hub.flush();
  server.hold["GET B"].resolve();
  await switching;

  assert.equal(viewer.store.state.activeConversationId, B);
  assert.equal(viewer.tab.conversation, B);
  assert.equal(viewer.store.state.error, null);
  assert.deepEqual(viewer.store.state.messages.map((m) => m.content), ["B question", "B answer"]);
});

test("revalidate on return: catches a missed deletion, picks up new turns, stays quiet on errors", async () => {
  const server = makeServer();
  const base = server.fetch;
  let down = false;
  server.fetch = async (url, init) => {
    if (down) throw new TypeError("Failed to fetch");
    return base(url, init);
  };
  const { store, tab } = makeStore(server);
  await store.initialize();
  await store.selectConversation(B);

  // Another tab added a turn to B while this one was hidden (no broadcast for that).
  server.convs.get(B).msgs.push(
    { id: "b3", role: "user", mode: "chat", content: "more", model: null, citations: [], created_at: "t5" },
    { id: "b4", role: "assistant", mode: "chat", content: "more answer", model: "m", citations: [], created_at: "t5" },
  );
  await store.revalidate();
  assert.equal(store.state.messages.at(-1).id, "b4");

  down = true;
  await store.revalidate();
  assert.equal(store.state.activeConversationId, B); // a temporary failure changes nothing
  assert.equal(store.state.error, null);
  assert.equal(store.state.conversationsError?.code, "API_UNREACHABLE"); // list shows its own Retry
  down = false;

  server.convs.delete(B); // deleted while the broadcast was missed
  await store.revalidate();
  assert.equal(store.state.activeConversationId, null);
  assert.equal(tab.conversation, null);
  assert.equal(store.state.error?.code, "CONVERSATION_DELETED");
});
