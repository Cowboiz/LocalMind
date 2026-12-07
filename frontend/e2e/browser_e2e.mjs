/**
 * Real-browser E2E for conversation navigation (reload, tabs, back/forward, deletion).
 *
 * Opt-in, not part of `npm test`. Zero dependencies: drives an installed Edge/Chrome in headless
 * mode over the DevTools protocol with Node's built-in WebSocket (Node >= 22).
 *
 * Isolation: starts its own API (port 8765) on a throwaway SQLite database seeded with synthetic
 * conversations, and its own frontend server (port 4180) proxying to it, plus a temporary browser
 * profile. Your running LocalMind (8000/4173) and its data are never touched.
 *
 *   cd frontend; node e2e/browser_e2e.mjs
 *
 * Env: LOCALMIND_E2E_BROWSER (browser path), LOCALMIND_E2E_CHAT_MODEL (default qwen3:4b; the
 * send test runs only when Ollama reports that model available), LOCALMIND_PYTHON.
 */

import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const frontendDir = path.resolve(here, "..");
const repoDir = path.resolve(frontendDir, "..");
const isWin = process.platform === "win32";
const python = process.env.LOCALMIND_PYTHON
  || path.join(repoDir, ".venv", isWin ? "Scripts/python.exe" : "bin/python");
const API_PORT = 8765;
const WEB_PORT = 4180;
const CDP_PORT = 9333;
const BASE = `http://127.0.0.1:${WEB_PORT}/`;
const CHAT_MODEL = process.env.LOCALMIND_E2E_CHAT_MODEL || "qwen3:4b";

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function findBrowser() {
  const candidates = [
    process.env.LOCALMIND_E2E_BROWSER,
    "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
    "C:/Program Files/Google/Chrome/Application/chrome.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  ];
  return candidates.find((p) => p && fs.existsSync(p)) || null;
}

async function waitHttp(url, timeoutMs = 30000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    try {
      const res = await fetch(url);
      if (res.ok) return res.json();
    } catch {
      // not up yet
    }
    await sleep(200);
  }
  throw new Error(`timeout waiting for ${url}`);
}

// ------------------------------------------------------------------ minimal CDP client

class Cdp {
  constructor(url) {
    this.url = url;
    this.nextId = 0;
    this.pending = new Map();
    this.listeners = new Set();
  }

  async open() {
    this.ws = new WebSocket(this.url);
    await new Promise((resolve, reject) => {
      this.ws.onopen = resolve;
      this.ws.onerror = reject;
    });
    this.ws.onmessage = (event) => {
      const msg = JSON.parse(event.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(msg.error.message));
        else resolve(msg.result);
      } else {
        for (const listener of this.listeners) listener(msg);
      }
    };
  }

  send(method, params = {}, sessionId = undefined) {
    const id = ++this.nextId;
    this.ws.send(JSON.stringify({ id, method, params, sessionId }));
    return new Promise((resolve, reject) => this.pending.set(id, { resolve, reject }));
  }
}

const SNAPSHOT = `(() => {
  const banner = document.getElementById("error-banner");
  return {
    hash: location.hash,
    title: document.getElementById("active-conversation-title").textContent.trim(),
    text: document.getElementById("message-viewport").innerText,
    emptyState: Boolean(document.querySelector("#message-viewport .starter-grid")), // the New Conversation screen
    error: banner.hidden ? null : document.getElementById("error-code").textContent,
    errorMessage: banner.hidden ? null : document.getElementById("error-message").textContent,
    retry: banner.hidden ? false : !document.getElementById("error-retry-btn").hidden,
    activeInList: document.querySelector(".conv-item.is-active")?.dataset.convId || null,
    listed: [...document.querySelectorAll(".conv-item")].map((e) => e.dataset.convId),
  };
})()`;

const IDLE = `document.readyState === "complete" && !window.__e2eOldDocument
  && !document.querySelector("#status-strip .status-loading")
  && document.getElementById("message-viewport").getAttribute("aria-busy") !== "true"
  && document.getElementById("conversation-list").getAttribute("aria-busy") !== "true"`;

class Tab {
  constructor(cdp, sessionId) {
    this.cdp = cdp;
    this.sessionId = sessionId;
    this.interceptors = [];
  }

  send(method, params = {}) {
    return this.cdp.send(method, params, this.sessionId);
  }

  async eval(expression) {
    const res = await this.send("Runtime.evaluate", {
      expression, awaitPromise: true, returnByValue: true,
    });
    if (res.exceptionDetails) {
      throw new Error(res.exceptionDetails.exception?.description || res.exceptionDetails.text);
    }
    return res.result.value;
  }

  async waitFor(expression, timeoutMs = 15000) {
    const end = Date.now() + timeoutMs;
    while (Date.now() < end) {
      try {
        if (await this.eval(`Boolean(${expression})`)) return;
      } catch {
        // document is being replaced
      }
      await sleep(100);
    }
    throw new Error(`timeout: ${expression.slice(0, 120)}`);
  }

  async idle() {
    await this.waitFor(IDLE);
  }

  /** Full page load of `url` (via about:blank, so a hash-only change is a real load too). */
  async goto(url) {
    await this.send("Page.navigate", { url: "about:blank" });
    await this.waitFor(`location.href === "about:blank"`);
    await this.send("Page.navigate", { url });
    await this.idle();
  }

  async reload({ wait = true } = {}) {
    await this.eval("window.__e2eOldDocument = true");
    await this.send("Page.reload", {});
    if (wait) await this.idle();
  }

  snapshot() {
    return this.eval(SNAPSHOT);
  }

  /** Intercept API requests whose URL contains `fragment`; handler returns "fail", "pass" or a delay in ms. */
  async intercept(fragment, handler) {
    this.interceptors.push({ fragment, handler });
    await this.send("Fetch.enable", {
      patterns: this.interceptors.map((i) => ({ urlPattern: `*${i.fragment}*` })),
    });
  }

  async clearIntercepts() {
    this.interceptors = [];
    await this.send("Fetch.disable");
  }

  onEvent(msg) {
    if (msg.sessionId !== this.sessionId || msg.method !== "Fetch.requestPaused") return;
    const { requestId, request } = msg.params;
    const match = this.interceptors.find((i) => request.url.includes(i.fragment));
    const action = match ? match.handler(request) : "pass";
    if (action === "fail") {
      void this.send("Fetch.failRequest", { requestId, errorReason: "ConnectionRefused" });
    } else if (typeof action === "number") {
      setTimeout(() => void this.send("Fetch.continueRequest", { requestId }), action);
    } else {
      void this.send("Fetch.continueRequest", { requestId });
    }
  }
}

async function openTab(cdp, url) {
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const tab = new Tab(cdp, sessionId);
  cdp.listeners.add((msg) => tab.onEvent(msg));
  await tab.send("Page.enable");
  await tab.send("Runtime.enable");
  if (url) await tab.goto(url);
  return tab;
}

// ------------------------------------------------------------------------- test runner

const results = [];
async function check(name, fn) {
  try {
    await fn();
    results.push({ name, ok: true });
    console.log(`PASS ${name}`);
  } catch (err) {
    results.push({ name, ok: false, detail: err.message });
    console.log(`FAIL ${name}\n     ${err.message}`);
  }
}

function expect(condition, message, data) {
  if (!condition) throw new Error(`${message}${data === undefined ? "" : ` :: ${JSON.stringify(data)}`}`);
}

// ------------------------------------------------------------------------------- main

async function main() {
  const browserPath = findBrowser();
  if (!browserPath) {
    console.log("SKIPPED: no Edge/Chrome found (set LOCALMIND_E2E_BROWSER).");
    return 2;
  }
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "localmind-e2e-"));
  const dataDir = path.join(tmp, "data");
  fs.mkdirSync(dataDir);
  const children = [];

  try {
    const seed = spawnSync(python, [path.join(here, "seed_e2e_db.py"), path.join(dataDir, "localmind.db")], {
      encoding: "utf-8",
    });
    if (seed.status !== 0) throw new Error(`seed failed: ${seed.stderr}`);
    const ids = JSON.parse(seed.stdout.trim().split("\n").pop());

    const apiEnv = Object.fromEntries(
      Object.entries(process.env).filter(([k]) => !k.startsWith("LOCALMIND_") && k !== "OLLAMA_BASE_URL"),
    );
    children.push(spawn(python, [
      "-m", "uvicorn", "localmind.api.main:create_app", "--factory",
      "--host", "127.0.0.1", "--port", String(API_PORT), "--log-level", "warning",
    ], {
      cwd: tmp, // no .env from the repo: no token, isolated data dir
      env: { ...apiEnv, LOCALMIND_DATA_DIR: dataDir, LOCALMIND_CHAT_MODEL: CHAT_MODEL },
      stdio: "ignore",
    }));
    const health = await waitHttp(`http://127.0.0.1:${API_PORT}/api/v1/health`);

    children.push(spawn(process.execPath, ["server.mjs"], {
      cwd: frontendDir,
      env: { ...process.env, FRONTEND_PORT: String(WEB_PORT), LOCALMIND_API_URL: `http://127.0.0.1:${API_PORT}` },
      stdio: "ignore",
    }));
    await waitHttp(`${BASE}api/v1/health`);

    children.push(spawn(browserPath, [
      "--headless=new", `--remote-debugging-port=${CDP_PORT}`, `--user-data-dir=${path.join(tmp, "profile")}`,
      "--no-first-run", "--no-default-browser-check", "--disable-extensions", "about:blank",
    ], { stdio: "ignore" }));
    const version = await waitHttp(`http://127.0.0.1:${CDP_PORT}/json/version`);
    console.log(`browser: ${version.Browser}; ollama ${health.ollama}, chat model available: ${health.chat_model_available}`);
    const cdp = new Cdp(version.webSocketDebuggerUrl);
    await cdp.open();

    const url = (id) => `${BASE}#conversation=${id}`;
    const shows = (snap, label) => snap.text.includes(`Synthetic ${label} answer 2`);

    await check("legacy shared localStorage key is removed at startup", async () => {
      const tab = await openTab(cdp, BASE);
      await tab.eval(`localStorage.setItem("localmind_active_conversation:live", "${ids.B}")`);
      await tab.reload();
      const left = await tab.eval(`localStorage.getItem("localmind_active_conversation:live")`);
      const snap = await tab.snapshot();
      expect(left === null && snap.emptyState && snap.hash === "", "legacy key must neither survive nor restore", { left, snap });
    });

    await check("reload restores A, reload restores B (single tab)", async () => {
      const tab = await openTab(cdp, url(ids.A));
      let snap = await tab.snapshot();
      expect(shows(snap, "A") && snap.hash.includes(ids.A), "A opened from URL", snap);
      await tab.reload();
      snap = await tab.snapshot();
      expect(shows(snap, "A") && snap.hash.includes(ids.A) && snap.activeInList === ids.A, "A after reload", snap);
      await tab.goto(url(ids.B));
      await tab.reload();
      snap = await tab.snapshot();
      expect(shows(snap, "B") && snap.hash.includes(ids.B), "B after reload", snap);
    });

    await check("sidebar click then reload keeps the clicked conversation", async () => {
      const tab = await openTab(cdp, url(ids.A));
      await tab.eval(`document.querySelector('[data-action="select-conv"][data-conv-id="${ids.B}"]').click()`);
      await tab.idle();
      await tab.reload();
      const snap = await tab.snapshot();
      expect(shows(snap, "B") && snap.hash.includes(ids.B), "B after click + reload", snap);
    });

    await check("two tabs keep independent conversations across reloads", async () => {
      const t1 = await openTab(cdp, url(ids.A));
      const t2 = await openTab(cdp, url(ids.B));
      await t1.reload();
      await t2.reload();
      await t1.reload();
      const [s1, s2] = [await t1.snapshot(), await t2.snapshot()];
      expect(shows(s1, "A") && shows(s2, "B"), "tab1=A, tab2=B", { s1: s1.hash, s2: s2.hash });
    });

    await check("conversation beyond the first sidebar page restores with its title", async () => {
      const tab = await openTab(cdp, url(ids.OLD));
      await tab.reload();
      const snap = await tab.snapshot();
      expect(!snap.listed.includes(ids.OLD), "precondition: OLD is not in the first page", snap.listed.length);
      expect(shows(snap, "OLD") && snap.hash.includes(ids.OLD), "OLD restored", snap);
      expect(snap.title !== "New Conversation", "title must not claim a new conversation", snap.title);
    });

    await check("back/forward move between conversations", async () => {
      const tab = await openTab(cdp, url(ids.A));
      await tab.eval(`document.querySelector('[data-action="select-conv"][data-conv-id="${ids.B}"]').click()`);
      await tab.idle();
      await tab.eval("history.back()");
      await tab.waitFor(`location.hash.includes("${ids.A}")`);
      await tab.idle();
      let snap = await tab.snapshot();
      expect(shows(snap, "A"), "back shows A", snap);
      await tab.eval("history.forward()");
      await tab.waitFor(`location.hash.includes("${ids.B}")`);
      await tab.idle();
      snap = await tab.snapshot();
      expect(shows(snap, "B"), "forward shows B", snap);
    });

    await check("slow startup shows the URL's conversation, never the New Conversation screen", async () => {
      const tab = await openTab(cdp, url(ids.A));
      await tab.intercept("/api/v1/models", () => 2500);
      await tab.reload({ wait: false });
      await sleep(1200);
      const mid = await tab.snapshot();
      await tab.idle();
      await tab.clearIntercepts();
      const done = await tab.snapshot();
      expect(mid.hash.includes(ids.A) && !mid.emptyState && mid.title !== "New Conversation",
        "during a slow /models the view must already be the restored conversation", mid);
      expect(shows(done, "A"), "A shown after startup", done);
    });

    await check("backend down during reload keeps the URL id and offers Retry", async () => {
      const tab = await openTab(cdp, url(ids.A));
      let down = true;
      await tab.intercept("/api/v1/", () => (down ? "fail" : "pass"));
      await tab.reload();
      const failed = await tab.snapshot();
      down = false;
      expect(failed.hash.includes(ids.A) && failed.retry, "URL kept and Retry offered", failed);
      expect(!failed.emptyState && failed.title !== "New Conversation", "must not pretend to be a new chat", failed);
      await tab.eval(`document.getElementById("error-retry-btn").click()`);
      await tab.idle();
      await tab.waitFor(`document.getElementById("message-viewport").innerText.includes("Synthetic A answer 2")`, 5000);
      await tab.clearIntercepts();
      const snap = await tab.snapshot();
      expect(shows(snap, "A") && snap.hash.includes(ids.A), "Retry restores A", snap);
    });

    await check("malformed id is dropped from the URL and never sent to the API", async () => {
      const tab = await openTab(cdp, `${BASE}#conversation=not-a-uuid`);
      const snap = await tab.snapshot();
      const sent = await tab.eval(`performance.getEntriesByType("resource").some((e) => e.name.includes("not-a-uuid"))`);
      expect(snap.hash === "" && snap.emptyState && !snap.error && !sent, "clean fallback", { snap, sent });
    });

    await check("unknown (well-formed) id falls back quietly and clears the URL", async () => {
      const tab = await openTab(cdp, url("3f0e6a1c-2b4d-4c8e-9f10-123456789abc"));
      const snap = await tab.snapshot();
      expect(snap.hash === "" && snap.emptyState && !snap.error, "quiet fallback", snap);
    });

    await check("deleting in another tab updates the tab showing it (BroadcastChannel)", async () => {
      const viewer = await openTab(cdp, url(ids.A));
      const other = await openTab(cdp, url(ids.B));
      await other.eval(`document.querySelector('[data-action="request-delete"][data-conv-id="${ids.A}"]').click()`);
      await other.eval(`document.querySelector('[data-action="confirm-delete"][data-conv-id="${ids.A}"]').click()`);
      await other.waitFor(`!document.querySelector('.conv-item[data-conv-id="${ids.A}"]')`);
      await other.idle();
      await viewer.waitFor(`location.hash === ""`, 3000);
      await viewer.idle();
      const v = await viewer.snapshot();
      const o = await other.snapshot();
      expect(v.emptyState && !v.listed.includes(ids.A), "viewer back to a new chat without A", v);
      expect(v.error !== null && /deleted/i.test(v.errorMessage || ""), "viewer told why", v);
      expect(shows(o, "B") && o.hash.includes(ids.B) && !o.listed.includes(ids.A), "deleting tab keeps B", o);
    });

    await check("a missed deletion is caught when the tab becomes visible again", async () => {
      const viewer = await openTab(cdp, url(ids.OLD));
      // Delete behind the tab's back (no broadcast), then simulate returning to the tab.
      const res = await fetch(`${BASE}api/v1/conversations/${ids.OLD}`, { method: "DELETE" });
      expect(res.status === 204, "precondition: deleted via API", res.status);
      await viewer.eval(`document.dispatchEvent(new Event("visibilitychange"))`);
      await viewer.waitFor(`location.hash === ""`, 3000);
      const v = await viewer.snapshot();
      expect(v.emptyState, "viewer back to a new chat", v);
    });

    await check("same-tab delete of the open conversation returns to New Conversation", async () => {
      const tab = await openTab(cdp, url(ids.B));
      await tab.eval(`document.querySelector('[data-action="request-delete"][data-conv-id="${ids.B}"]').click()`);
      await tab.eval(`document.querySelector('[data-action="confirm-delete"][data-conv-id="${ids.B}"]').click()`);
      await tab.waitFor(`location.hash === ""`);
      await tab.idle();
      const snap = await tab.snapshot();
      expect(snap.hash === "" && snap.emptyState && !snap.listed.includes(ids.B) && !snap.error, "clean new chat", snap);
    });

    if (health.ollama === "up" && health.chat_model_available) {
      await check(`send in a new chat names it in the URL; reload restores it (real ${CHAT_MODEL})`, async () => {
        const tab = await openTab(cdp, BASE);
        await tab.eval(`(() => { const i = document.getElementById("message-input");
          i.value = "E2E synthetic: reply with the single word OK."; i.dispatchEvent(new Event("input"));
          document.getElementById("send-btn").click(); })()`);
        await tab.waitFor(`location.hash.includes("conversation=")`, 180000);
        const id = await tab.eval(`location.hash.split("=")[1]`);
        await tab.reload();
        const snap = await tab.snapshot();
        expect(snap.hash.includes(id) && snap.text.includes("E2E synthetic") && snap.activeInList === id, "restored", snap);
      });
    } else {
      console.log("SKIP send test: Ollama or the chat model is unavailable");
    }
  } finally {
    for (const child of children.reverse()) {
      if (isWin) spawnSync("taskkill", ["/pid", String(child.pid), "/T", "/F"], { stdio: "ignore" });
      else child.kill();
    }
    await sleep(500);
    try {
      fs.rmSync(tmp, { recursive: true, force: true, maxRetries: 5, retryDelay: 300 });
    } catch {
      console.log(`note: could not remove ${tmp}`);
    }
  }

  const failed = results.filter((r) => !r.ok);
  console.log(`\n${results.length - failed.length}/${results.length} browser checks passed`);
  return failed.length ? 1 : 0;
}

main().then((code) => process.exit(code), (err) => {
  console.error(err);
  process.exit(1);
});
