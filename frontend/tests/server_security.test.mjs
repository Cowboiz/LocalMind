/**
 * Security Gate A for frontend/server.mjs: Host validation (F1), browser origin policy for
 * state-changing API calls (F2) and loopback-only upstream configuration (F7).
 *
 * Real local HTTP: the frontend server and an isolated fake upstream API listen on ephemeral
 * 127.0.0.1 ports. The fake upstream records every request, proving that rejected requests
 * never reach the API. No real backend, database or model is involved.
 */
import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import net from "node:net";

import {
  checkBrowserRequest,
  ConfigError,
  createFrontendServer,
  validateUpstreamUrl,
} from "../server.mjs";

function listen(server) {
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve(server.address().port)));
}

async function startStack() {
  const seen = [];
  const upstream = http.createServer((req, res) => {
    let body = "";
    req.on("data", (c) => { body += c; });
    req.on("end", () => {
      seen.push({ method: req.method, url: req.url, headers: req.headers, body });
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ ok: true }));
    });
  });
  const upstreamPort = await listen(upstream);
  const frontend = createFrontendServer({ upstreamUrl: `http://127.0.0.1:${upstreamPort}` });
  const port = await listen(frontend);
  const close = () => Promise.all([
    new Promise((r) => frontend.close(r)), new Promise((r) => upstream.close(r)),
  ]);
  return { port, upstreamPort, seen, close };
}

/** HTTP request with full control over headers (Host included). */
function request(port, { method = "GET", path = "/api/v1/health", headers = {}, body } = {}) {
  return new Promise((resolve, reject) => {
    const req = http.request(
      { host: "127.0.0.1", port, method, path, headers, setHost: false },
      (res) => {
        let data = "";
        res.on("data", (c) => { data += c; });
        res.on("end", () => resolve({ status: res.statusCode, headers: res.headers, body: data }));
      },
    );
    req.on("error", reject);
    if (body !== undefined) req.write(body);
    req.end();
  });
}

/** Raw bytes on a socket: for duplicated or missing Host headers that http.request won't send. */
function rawRequest(port, text) {
  return new Promise((resolve, reject) => {
    const socket = net.connect(port, "127.0.0.1", () => socket.end(text));
    let data = "";
    socket.on("data", (c) => { data += c; });
    socket.on("end", () => resolve(Number(data.split(" ")[1])));
    socket.on("error", reject);
  });
}

// ------------------------------------------------------------------------------- F1 Host

test("F1: only exact 127.0.0.1:<port> / localhost:<port> Host headers are served", async () => {
  const { port, seen, close } = await startStack();
  try {
    for (const host of [`127.0.0.1:${port}`, `localhost:${port}`, `LOCALHOST:${port}`]) {
      assert.equal((await request(port, { headers: { host } })).status, 200, host);
      assert.equal((await request(port, { path: "/", headers: { host } })).status, 200, host);
    }
    assert.equal(seen.length, 3); // the three API calls reached the upstream

    const bad = [
      "evil.example", `evil.example:${port}`, "127.0.0.1", "localhost", `127.0.0.1:${port + 1}`,
      `127.0.0.1:${port}.evil.example`, `evil.example.127.0.0.1:${port}`, `localhost.:${port}`,
      `127.0.0.1:${port}@evil.example`, `[::1]:${port}`, `127.0.0.1:0${port}`, "",
    ];
    for (const host of bad) {
      const res = await request(port, { method: "POST", path: "/api/v1/chat", headers: { host, "content-type": "application/json" }, body: "{}" });
      assert.equal(res.status, 400, `Host ${JSON.stringify(host)}`);
      assert.equal(JSON.parse(res.body).error.code, "INVALID_HOST");
      assert.equal((await request(port, { path: "/", headers: { host } })).status, 400, `static ${host}`);
    }
    assert.equal(seen.length, 3, "rejected requests never reach the upstream");
  } finally {
    await close();
  }
});

test("F1: duplicated or missing Host headers are rejected", async () => {
  const { port, seen, close } = await startStack();
  try {
    const good = `127.0.0.1:${port}`;
    assert.equal(await rawRequest(port, `GET /api/v1/health HTTP/1.1\r\nHost: ${good}\r\nHost: evil.example\r\nConnection: close\r\n\r\n`), 400);
    assert.equal(await rawRequest(port, `GET /api/v1/health HTTP/1.1\r\nHost: evil.example\r\nHost: ${good}\r\nConnection: close\r\n\r\n`), 400);
    assert.equal(await rawRequest(port, `GET /api/v1/health HTTP/1.1\r\nConnection: close\r\n\r\n`), 400);
    assert.equal(await rawRequest(port, `GET /api/v1/health HTTP/1.0\r\n\r\n`), 400);
    assert.equal(await rawRequest(port, `GET http://evil.example/api/v1/health HTTP/1.1\r\nHost: ${good}\r\nConnection: close\r\n\r\n`), 400);
    assert.equal(seen.length, 0);
  } finally {
    await close();
  }
});

test("F1: X-Forwarded-Host is neither trusted nor forwarded", async () => {
  const { port, seen, close } = await startStack();
  try {
    const spoof = await request(port, { headers: { host: "evil.example", "x-forwarded-host": `127.0.0.1:${port}` } });
    assert.equal(spoof.status, 400);
    const ok = await request(port, { headers: { host: `127.0.0.1:${port}`, "x-forwarded-host": "evil.example" } });
    assert.equal(ok.status, 200);
    assert.equal(seen.length, 1);
    assert.equal(seen[0].headers["x-forwarded-host"], undefined);
  } finally {
    await close();
  }
});

// ----------------------------------------------------------------------- F2 browser policy

test("F2: the legitimate page flow is proxied with only the allowlisted headers", async () => {
  const { port, upstreamPort, seen, close } = await startStack();
  try {
    const res = await request(port, {
      method: "POST", path: "/api/v1/chat", body: '{"message":"hi"}',
      headers: {
        host: `127.0.0.1:${port}`, origin: `http://127.0.0.1:${port}`, "sec-fetch-site": "same-origin",
        "content-type": "application/json", "x-localmind-token": "synthetic-token", cookie: "a=b",
        "sec-fetch-mode": "cors",
      },
    });
    assert.equal(res.status, 200);
    assert.equal(res.headers["access-control-allow-origin"], undefined); // never any CORS
    const fwd = seen[0].headers;
    assert.equal(seen[0].body, '{"message":"hi"}');
    assert.equal(fwd["x-localmind-token"], "synthetic-token"); // the user's own token, not injected
    assert.equal(fwd.host, `127.0.0.1:${upstreamPort}`); // the API's own Host, never the browser's
    for (const dropped of ["origin", "sec-fetch-site", "sec-fetch-mode", "cookie"]) {
      assert.equal(fwd[dropped], undefined, dropped);
    }

    const del = await request(port, {
      method: "DELETE", path: "/api/v1/conversations/x",
      headers: { host: `localhost:${port}`, origin: `http://localhost:${port}`, "sec-fetch-site": "same-origin" },
    });
    assert.equal(del.status, 200);
  } finally {
    await close();
  }
});

test("F2: cross-site, foreign-origin and null-origin state changes get 403 and never reach the API", async () => {
  const { port, seen, close } = await startStack();
  try {
    const host = `127.0.0.1:${port}`;
    const attacks = [
      { origin: "http://evil.example" },
      { origin: "null" },
      { origin: `http://127.0.0.1:${port + 1}` }, // same site, different application
      { origin: `https://127.0.0.1:${port}` },
      { "sec-fetch-site": "cross-site" },
      { "sec-fetch-site": "same-site" },
      { "sec-fetch-site": "unexpected" },
      { origin: `http://127.0.0.1:${port}`, "sec-fetch-site": "cross-site" },
    ];
    for (const extra of attacks) {
      for (const [method, path, body] of [
        ["POST", "/api/v1/chat", '{"message":"x"}'],
        ["DELETE", "/api/v1/conversations/3f0e6a1c-2b4d-4c8e-9f10-123456789abc", undefined], // bodyless
      ]) {
        const res = await request(port, { method, path, body, headers: { host, "content-type": "application/json", ...extra } });
        assert.equal(res.status, 403, `${method} ${JSON.stringify(extra)}`);
        assert.deepEqual(JSON.parse(res.body).error.code, "FORBIDDEN_ORIGIN");
      }
    }
    assert.equal(seen.length, 0);
  } finally {
    await close();
  }
});

test("F2: non-browser clients (no Origin, no Sec-Fetch-Site) and safe reads pass to the token check", async () => {
  const { port, seen, close } = await startStack();
  try {
    const host = `127.0.0.1:${port}`;
    assert.equal((await request(port, { method: "POST", path: "/api/v1/chat", body: "{}", headers: { host, "content-type": "application/json" } })).status, 200);
    assert.equal((await request(port, { method: "DELETE", path: "/api/v1/conversations/x", headers: { host, "sec-fetch-site": "none" } })).status, 200);
    assert.equal((await request(port, { headers: { host, origin: "http://evil.example", "sec-fetch-site": "cross-site" } })).status, 200); // GET
    assert.equal(seen.length, 3);
    assert.equal(seen[0].headers["x-localmind-token"], undefined); // nothing injected
  } finally {
    await close();
  }
});

test("F2: browser policy function", () => {
  const req = (method, headers) => ({ method, headers });
  assert.equal(checkBrowserRequest(req("GET", { origin: "null" }), 4173), null);
  assert.equal(checkBrowserRequest(req("POST", {}), 4173), null);
  assert.equal(checkBrowserRequest(req("PATCH", { origin: "http://localhost:4173" }), 4173), null);
  assert.notEqual(checkBrowserRequest(req("PUT", { origin: "http://localhost:4174" }), 4173), null);
});

// --------------------------------------------------------------------------- F7 upstream

test("F7: upstream must be http://<loopback>:<port> and nothing else", () => {
  assert.deepEqual(validateUpstreamUrl("http://127.0.0.1:8000"), { hostname: "127.0.0.1", port: 8000, hostHeader: "127.0.0.1:8000" });
  assert.deepEqual(validateUpstreamUrl("http://127.0.0.1:8000/"), { hostname: "127.0.0.1", port: 8000, hostHeader: "127.0.0.1:8000" });
  // localhost is connected as 127.0.0.1: resolution can never move it off the machine
  assert.deepEqual(validateUpstreamUrl("http://localhost:8765"), { hostname: "127.0.0.1", port: 8765, hostHeader: "localhost:8765" });
  assert.deepEqual(validateUpstreamUrl("http://[::1]:8000"), { hostname: "::1", port: 8000, hostHeader: "[::1]:8000" });

  const invalid = [
    "https://127.0.0.1:8000", "ftp://127.0.0.1:8000", "file:///etc/passwd", "ws://127.0.0.1:8000",
    "http://example.com:8000", "http://10.0.0.5:8000", "http://0.0.0.0:8000", "http://127.0.0.2:8000",
    "http://localhost.evil.example:8000", "http://127.0.0.1.nip.io:8000",
    "http://user:secret-pw@127.0.0.1:8000", "http://127.0.0.1:8000/api", "http://127.0.0.1:8000/?x=1",
    "http://127.0.0.1:8000/#f", "http://127.0.0.1:8000?", "http://127.0.0.1", "http://127.0.0.1:0",
    "not a url", "",
  ];
  for (const raw of invalid) {
    assert.throws(() => validateUpstreamUrl(raw), ConfigError, raw);
  }
  // errors never echo the configured value (it may hold credentials)
  try {
    validateUpstreamUrl("http://user:secret-pw@127.0.0.1:8000");
  } catch (err) {
    assert.equal(err.message.includes("secret-pw"), false);
  }
});

test("F7: the server refuses to start with a non-loopback upstream", async () => {
  const { spawnSync } = await import("node:child_process");
  const run = spawnSync(process.execPath, ["server.mjs"], {
    cwd: new URL("..", import.meta.url),
    env: { ...process.env, LOCALMIND_API_URL: "http://user:secret-pw@example.com:8000", FRONTEND_PORT: "0" },
    encoding: "utf-8",
    timeout: 10000,
  });
  assert.equal(run.status, 1);
  assert.match(run.stderr, /Configuration error: LOCALMIND_API_URL/);
  assert.equal(run.stderr.includes("secret-pw"), false);
  assert.equal(run.stdout.includes("listening"), false);
});
