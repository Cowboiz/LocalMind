/**
 * Security Gate B for frontend/server.mjs: proxy lifecycle (F4, H1), static allowlist (F5) and
 * filesystem boundary (F6, H2).
 *
 * Real local HTTP on ephemeral 127.0.0.1 ports with isolated fake upstreams and short, bounded
 * timeouts; temporary synthetic web roots for link/junction fixtures. No real API, data or model.
 */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { createFrontendServer, PUBLIC_ASSETS, resolvePublicAsset } from "../server.mjs";

const FRONTEND_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const SHORT_TIMEOUT_MS = 300;
const uncaught = [];
process.on("uncaughtException", (err) => uncaught.push(err));

const listen = (server) =>
  new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve(server.address().port)));
const closeServer = (server) => new Promise((resolve) => {
  server.closeAllConnections?.();
  server.close(() => resolve());
});
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function startFrontend(upstreamPort, options = {}) {
  const server = createFrontendServer({
    upstreamUrl: `http://127.0.0.1:${upstreamPort}`, proxyTimeoutMs: SHORT_TIMEOUT_MS, ...options,
  });
  return { server, port: await listen(server) };
}

/**
 * GET through the frontend. Resolves with the outcome; never hangs: gives up after limitMs and
 * reports "hang" so a regression fails the assertion instead of the whole run.
 */
function get(port, urlPath, { limitMs = 3000, abortAfterMs, method = "GET" } = {}) {
  return new Promise((resolve) => {
    const started = Date.now();
    let done = false;
    const finish = (outcome) => {
      if (done) return;
      done = true;
      clearTimeout(timer);
      resolve({ ...outcome, ms: Date.now() - started });
    };
    const req = http.request(
      { host: "127.0.0.1", port, path: urlPath, method, headers: { host: `127.0.0.1:${port}` } },
      (res) => {
        let body = "";
        res.on("data", (c) => { body += c; });
        res.on("end", () => finish({ kind: "complete", status: res.statusCode, headers: res.headers, body }));
        res.on("error", () => finish({ kind: "cut", status: res.statusCode, body }));
        res.on("aborted", () => finish({ kind: "cut", status: res.statusCode, body }));
        res.on("close", () => { if (!res.complete) finish({ kind: "cut", status: res.statusCode, body }); });
      },
    );
    req.on("error", (err) => finish({ kind: "error", code: err.code }));
    const timer = setTimeout(() => { req.destroy(); finish({ kind: "hang" }); }, limitMs);
    if (abortAfterMs !== undefined) setTimeout(() => { req.destroy(); finish({ kind: "aborted-by-client" }); }, abortAfterMs);
    req.end();
  });
}

/** Fake upstream; `behaviour(req, res, log)` decides what happens. Logs request close events. */
async function fakeUpstream(behaviour) {
  const log = { requests: 0, closedBeforeAnswer: 0 };
  const server = http.createServer((req, res) => {
    log.requests += 1;
    res.on("close", () => { if (!res.writableFinished) log.closedBeforeAnswer += 1; });
    behaviour(req, res);
  });
  return { server, port: await listen(server), log };
}

// --------------------------------------------------------------------- F4 / H1: proxy lifecycle

test("F4: a normal API response passes through unchanged", async () => {
  const up = await fakeUpstream((req, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.end('{"status":"ok"}');
  });
  const fe = await startFrontend(up.port);
  try {
    const r = await get(fe.port, "/api/v1/health");
    assert.equal(r.kind, "complete");
    assert.equal(r.status, 200);
    assert.equal(r.body, '{"status":"ok"}');
  } finally {
    await closeServer(fe.server);
    await closeServer(up.server);
  }
});

test("F4: upstream silent before headers -> 504 UPSTREAM_TIMEOUT and the upstream request is closed", async () => {
  const up = await fakeUpstream(() => {}); // never answers
  const fe = await startFrontend(up.port);
  try {
    const r = await get(fe.port, "/api/v1/chat");
    assert.equal(r.kind, "complete", JSON.stringify(r));
    assert.equal(r.status, 504);
    const body = JSON.parse(r.body);
    assert.equal(body.error.code, "UPSTREAM_TIMEOUT");
    assert.deepEqual(Object.keys(body.error), ["code", "message", "details"]);
    assert.ok(r.ms < 2000, `bounded: ${r.ms} ms`);
    await sleep(100);
    assert.equal(up.log.closedBeforeAnswer, 1, "timed-out upstream request was terminated");
  } finally {
    await closeServer(fe.server);
    await closeServer(up.server);
  }
});

test("F4: upstream stalls after headers -> the client connection is cut, never left hanging", async () => {
  const up = await fakeUpstream((req, res) => {
    res.writeHead(200, { "content-type": "application/json" });
    res.write('{"partial":'); // then silence
  });
  const fe = await startFrontend(up.port);
  try {
    const r = await get(fe.port, "/api/v1/chat");
    assert.equal(r.kind, "cut", JSON.stringify(r));
    assert.equal(r.status, 200);
    assert.ok(r.ms < 2000, `bounded: ${r.ms} ms`);
  } finally {
    await closeServer(fe.server);
    await closeServer(up.server);
  }
});

test("H1: upstream reset after headers -> partial response is cut; proxy stays healthy", async () => {
  const up = await fakeUpstream((req, res) => {
    if (req.url.includes("reset")) {
      res.writeHead(200, { "content-type": "application/json" });
      res.write('{"partial":');
      setTimeout(() => req.socket.destroy(), 30);
    } else {
      res.writeHead(200, { "content-type": "application/json" });
      res.end('{"ok":true}');
    }
  });
  const fe = await startFrontend(up.port);
  try {
    const r = await get(fe.port, "/api/v1/reset");
    assert.equal(r.kind, "cut", JSON.stringify(r)); // before Gate B: "hang"
    const next = await get(fe.port, "/api/v1/health");
    assert.equal(next.status, 200);
    assert.equal(uncaught.length, 0);
  } finally {
    await closeServer(fe.server);
    await closeServer(up.server);
  }
});

test("F4: upstream reset before headers -> one 502 BACKEND_UNREACHABLE", async () => {
  const up = await fakeUpstream((req) => req.socket.destroy());
  const fe = await startFrontend(up.port);
  try {
    const r = await get(fe.port, "/api/v1/chat");
    assert.equal(r.kind, "complete");
    assert.equal(r.status, 502);
    assert.equal(JSON.parse(r.body).error.code, "BACKEND_UNREACHABLE");
  } finally {
    await closeServer(fe.server);
    await closeServer(up.server);
  }
});

test("F4: upstream not listening -> 502 BACKEND_UNREACHABLE", async () => {
  const placeholder = http.createServer();
  const deadPort = await listen(placeholder);
  await closeServer(placeholder); // port now closed
  const fe = await startFrontend(deadPort);
  try {
    const r = await get(fe.port, "/api/v1/health");
    assert.equal(r.status, 502);
    assert.equal(JSON.parse(r.body).error.code, "BACKEND_UNREACHABLE");
  } finally {
    await closeServer(fe.server);
  }
});

test("F4: client disconnect closes the upstream request (connection only, not a model cancel)", async () => {
  const up = await fakeUpstream(() => {}); // a long generation that never finishes
  const fe = await startFrontend(up.port, { proxyTimeoutMs: 10_000 });
  try {
    const r = await get(fe.port, "/api/v1/chat", { abortAfterMs: 150 });
    assert.equal(r.kind, "aborted-by-client");
    await sleep(300);
    assert.equal(up.log.requests, 1);
    assert.equal(up.log.closedBeforeAnswer, 1, "upstream connection released"); // before Gate B: 0
  } finally {
    await closeServer(fe.server);
    await closeServer(up.server);
  }
});

test("F4/H1: no unhandled error events across all lifecycle scenarios", () => {
  assert.deepEqual(uncaught.map((e) => e.message), []);
});

// ----------------------------------------------------------------------- F5: static allowlist

/** Every file index.html needs: href/src attributes, then ES module imports, recursively. */
async function requiredAssets() {
  const needed = new Set(["index.html"]);
  const queue = ["index.html"];
  while (queue.length) {
    const rel = queue.shift();
    const text = await fs.readFile(path.join(FRONTEND_DIR, rel), "utf8");
    const refs = rel.endsWith(".html")
      ? [...text.matchAll(/(?:href|src)="([^"]+)"/g)].map((m) => m[1])
      : [...text.matchAll(/^\s*(?:import|export)[^"'`]*?from\s+["'](\.[^"']+)["']/gm)].map((m) => m[1]);
    for (const ref of refs) {
      if (/^[a-z]+:/i.test(ref) || ref.startsWith("#")) continue; // no external resources expected
      const next = path.posix.normalize(path.posix.join(path.posix.dirname(rel), ref));
      if (!needed.has(next)) {
        needed.add(next);
        if (/\.(js|mjs)$/.test(next)) queue.push(next);
      }
    }
  }
  return needed;
}

test("F5: the allowlist is exactly what the UI loads (no more, no less)", async () => {
  const needed = await requiredAssets();
  const allowed = new Set(PUBLIC_ASSETS.values());
  assert.deepEqual([...allowed].sort(), [...needed].sort());
  for (const [urlPath, rel] of PUBLIC_ASSETS) {
    if (urlPath !== "/") assert.equal(urlPath, `/${rel}`);
  }
});

test("F5: approved assets are served; everything else in the frontend folder is not", async () => {
  const fe = await startFrontend(1); // upstream unused
  try {
    for (const urlPath of PUBLIC_ASSETS.keys()) {
      const r = await get(fe.port, urlPath);
      assert.equal(r.status, 200, urlPath);
      assert.equal(r.headers["x-content-type-options"], "nosniff");
    }
    const denied = [
      "/server.mjs", "/package.json", "/README.md", "/tests/server_security.test.mjs",
      "/e2e/browser_e2e.mjs", "/e2e/seed_e2e_db.py", "/.env", "/.env.example", "/.git/config",
      "/data/localmind.db", "/localmind.db", "/server.log", "/tmp.tmp", "/src", "/src/",
      "/node_modules/x.js", "/SRC/APP.JS", "/src/app.js.map", "/src/%2e%2e/server.mjs",
      "/src/..%2f..%2fpyproject.toml", "/%2e%2e/%2e%2e/README.md", "/src/app.js%00.css",
      "/index.html%252e", "/favicon.ico",
    ];
    for (const urlPath of denied) {
      const r = await get(fe.port, urlPath);
      assert.ok([400, 404].includes(r.status), `${urlPath} -> ${r.status}`);
      assert.equal(r.body.includes("import "), false, urlPath);
    }
    assert.equal((await get(fe.port, "/", { method: "HEAD" })).status, 200);
    assert.equal((await get(fe.port, "/", { method: "POST" })).status, 405);
  } finally {
    await closeServer(fe.server);
  }
});

test("F6: ADS names, backslashes, NUL and invalid encodings are rejected before any file access", () => {
  for (const raw of [
    "/index.html::$DATA", "/index.html:secret", "/src/app.js:Zone.Identifier", "/C:/Windows/win.ini",
    "/src\\app.js", "/..%5c..%5cREADME.md", "/index.html%00", "/%E0%A4%A", "/%", "/%C0%AE%C0%AE/",
  ]) {
    assert.equal(resolvePublicAsset(raw).status, 400, raw);
  }
  assert.equal(resolvePublicAsset("/src/app.js?v=1").status, 200); // query strings are ignored
  assert.equal(resolvePublicAsset("/src/app%2Ejs").relativePath, "src/app.js");
});

// --------------------------------------------------------------- F6 / H2: filesystem boundary

async function makeFixture() {
  const base = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), "localmind-webroot-")));
  const root = path.join(base, "web");
  const outside = path.join(base, "outside");
  await fs.mkdir(path.join(root, "src"), { recursive: true });
  await fs.mkdir(outside);
  for (const rel of PUBLIC_ASSETS.values()) {
    await fs.writeFile(path.join(root, rel), `/* synthetic ${rel} */`);
  }
  await fs.writeFile(path.join(outside, "app.js"), "SYNTHETIC-OUTSIDE-SECRET");
  await fs.writeFile(path.join(outside, "secret.txt"), "SYNTHETIC-OUTSIDE-SECRET");
  return { base, root, outside, cleanup: () => fs.rm(base, { recursive: true, force: true }) };
}

async function fetchFrom(root, urlPath) {
  const fe = await startFrontend(1, { webRoot: root });
  try {
    return await get(fe.port, urlPath);
  } finally {
    await closeServer(fe.server);
  }
}

test("H2: a junction/directory link escaping the web root is refused", async () => {
  const fx = await makeFixture();
  try {
    assert.equal((await fetchFrom(fx.root, "/src/app.js")).status, 200);
    await fs.rm(path.join(fx.root, "src"), { recursive: true });
    // "junction" needs no privileges on Windows; elsewhere the type is ignored (dir symlink).
    await fs.symlink(fx.outside, path.join(fx.root, "src"), "junction");
    const r = await fetchFrom(fx.root, "/src/app.js");
    assert.equal(r.status, 404);
    assert.equal(r.body.includes("SECRET"), false);
  } finally {
    await fx.cleanup();
  }
});

test("H2: a junction pointing inside the web root is refused too (canonical path must match)", async () => {
  const fx = await makeFixture();
  try {
    const realSrc = path.join(fx.root, "real-src");
    await fs.rename(path.join(fx.root, "src"), realSrc);
    await fs.symlink(realSrc, path.join(fx.root, "src"), "junction");
    assert.equal((await fetchFrom(fx.root, "/src/app.js")).status, 404);
  } finally {
    await fx.cleanup();
  }
});

test("H2: a file symlink escaping the web root is refused", async (t) => {
  const fx = await makeFixture();
  try {
    await fs.rm(path.join(fx.root, "index.html"));
    try {
      await fs.symlink(path.join(fx.outside, "secret.txt"), path.join(fx.root, "index.html"), "file");
    } catch (err) {
      if (err.code === "EPERM" || err.code === "EACCES") {
        t.skip("file symlinks need Developer Mode or admin rights on Windows (SeCreateSymbolicLinkPrivilege)");
        return;
      }
      throw err;
    }
    const r = await fetchFrom(fx.root, "/");
    assert.equal(r.status, 404);
    assert.equal(r.body.includes("SECRET"), false);
  } finally {
    await fx.cleanup();
  }
});

test("F6: a hard link to a file outside the web root is refused", async () => {
  const fx = await makeFixture();
  try {
    await fs.rm(path.join(fx.root, "src", "format.js"));
    await fs.link(path.join(fx.outside, "secret.txt"), path.join(fx.root, "src", "format.js"));
    const r = await fetchFrom(fx.root, "/src/format.js");
    assert.equal(r.status, 404);
    assert.equal(r.body.includes("SECRET"), false);
  } finally {
    await fx.cleanup();
  }
});

test("F6: unexpected filesystem objects (directory, missing file) are 404", async () => {
  const fx = await makeFixture();
  try {
    await fs.rm(path.join(fx.root, "src", "store.js"));
    await fs.mkdir(path.join(fx.root, "src", "store.js"));
    assert.equal((await fetchFrom(fx.root, "/src/store.js")).status, 404);
    await fs.rm(path.join(fx.root, "src", "navigation.js"));
    assert.equal((await fetchFrom(fx.root, "/src/navigation.js")).status, 404);
    assert.equal((await fetchFrom(fx.root, "/src/api.js")).status, 200); // the rest still works
  } finally {
    await fx.cleanup();
  }
});
