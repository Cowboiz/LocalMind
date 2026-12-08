/**
 * Zero-dependency loopback static dev server & /api/v1 reverse proxy.
 *
 * Security alignment (docs/ARCHITECTURE.md §7):
 * - Binds strictly to 127.0.0.1 (never 0.0.0.0).
 * - Every request must carry exactly one Host header naming this server
 *   (127.0.0.1:<port> or localhost:<port>), checked before static files or the proxy:
 *   a DNS-rebinding page (Host: attacker.example) gets 400 and never reaches the API.
 * - State-changing API requests from a browser must come from this server's own origin
 *   (Origin + Sec-Fetch-Site), else 403. Non-browser clients send neither header and are
 *   governed by the API token alone.
 * - Proxies /api/v1/* only to a validated loopback upstream (LOCALMIND_API_URL), forwarding an
 *   explicit allowlist of headers, so the FastAPI backend needs no CORS headers at all.
 */

import http from "node:http";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const HOST = "127.0.0.1";
const DEFAULT_PORT = 4173;
const DEFAULT_UPSTREAM = "http://127.0.0.1:8000";

// Above the API's own chat timeout (120 s) so the API normally reports LLM_TIMEOUT first.
const PROXY_TIMEOUT_MS = 135_000;

const MIME_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".ico": "image/x-icon",
};

// Request headers the proxy forwards (lower-case). Browser headers such as Origin, Cookie,
// Sec-Fetch-* and X-Forwarded-* are validated here and never forwarded.
const FORWARDED_HEADERS = ["accept", "content-type", "content-length", "x-localmind-token"];
const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
const ALLOWED_FETCH_SITES = new Set(["same-origin", "none"]);

// Loopback destinations the proxy may connect to. "localhost" is accepted in configuration but
// always connected as 127.0.0.1, so name resolution can never move the upstream off-machine.
const LOOPBACK_UPSTREAM_HOSTS = new Map([
  ["127.0.0.1", "127.0.0.1"],
  ["localhost", "127.0.0.1"],
  ["[::1]", "::1"],
]);

export class ConfigError extends Error {}

/**
 * Validate LOCALMIND_API_URL. Only `http://<loopback>:<port>` with nothing else is accepted.
 * Error messages never echo the raw value (it could contain credentials).
 * @returns {{ hostname: string, port: number, hostHeader: string }}
 */
export function validateUpstreamUrl(raw) {
  let url;
  try {
    url = new URL(String(raw));
  } catch {
    throw new ConfigError("LOCALMIND_API_URL is not a valid URL.");
  }
  if (url.protocol !== "http:") {
    throw new ConfigError("LOCALMIND_API_URL must use http:// (the API listens on loopback).");
  }
  if (url.username || url.password) {
    throw new ConfigError("LOCALMIND_API_URL must not contain credentials.");
  }
  if (url.pathname !== "/" || url.search || url.hash || /[?#]/.test(String(raw))) {
    throw new ConfigError("LOCALMIND_API_URL must not contain a path, query or fragment.");
  }
  const connectHost = LOOPBACK_UPSTREAM_HOSTS.get(url.hostname);
  if (!connectHost) {
    throw new ConfigError(
      "LOCALMIND_API_URL must point to this machine (127.0.0.1, localhost or [::1]).",
    );
  }
  if (!url.port) {
    throw new ConfigError("LOCALMIND_API_URL must include an explicit port, e.g. :8000.");
  }
  const port = Number(url.port);
  if (!Number.isInteger(port) || port < 1) {
    throw new ConfigError("LOCALMIND_API_URL has an invalid port.");
  }
  return { hostname: connectHost, port, hostHeader: `${url.hostname}:${port}` };
}

/** Exact Host values this server answers to, derived from the port it actually listens on. */
export function allowedHosts(port) {
  return new Set([`127.0.0.1:${port}`, `localhost:${port}`]);
}

/** Exact browser origins of this server. */
export function trustedOrigins(port) {
  return new Set([`http://127.0.0.1:${port}`, `http://localhost:${port}`]);
}

/**
 * The request's Host header if it is present exactly once and allowed, else null.
 * Node keeps only the first of duplicated Host headers in req.headers, so count rawHeaders.
 */
export function checkHost(req, port) {
  const raw = req.rawHeaders || [];
  const values = [];
  for (let i = 0; i < raw.length; i += 2) {
    if (String(raw[i]).toLowerCase() === "host") values.push(String(raw[i + 1]));
  }
  if (values.length !== 1) return null;
  const host = values[0].trim().toLowerCase();
  return allowedHosts(port).has(host) ? host : null;
}

/**
 * Browser policy for state-changing API requests (POST, PUT, PATCH, DELETE):
 * - Origin, if present, must be one of this server's exact origins ("null" is rejected);
 * - Sec-Fetch-Site, if present, must be "same-origin" or "none" ("same-site" is rejected:
 *   another port on 127.0.0.1 is same-site but a different application);
 * - neither header: a non-browser client (curl, scripts) — allowed here, the API token decides.
 * @returns {string | null} a rejection reason, or null when allowed.
 */
export function checkBrowserRequest(req, port) {
  if (SAFE_METHODS.has(String(req.method || "GET").toUpperCase())) return null;
  const headers = req.headers || {};
  const origin = headers.origin;
  if (origin !== undefined && !trustedOrigins(port).has(String(origin).toLowerCase())) {
    return "untrusted Origin";
  }
  const site = headers["sec-fetch-site"];
  if (site !== undefined && !ALLOWED_FETCH_SITES.has(String(site).toLowerCase())) {
    return "cross-site request";
  }
  return null;
}

function sendJsonError(res, status, code, message) {
  res.writeHead(status, {
    "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store",
  });
  res.end(JSON.stringify({ error: { code, message, details: {} } }));
}

/**
 * Forward one API call. Lifecycle rules (audit F4/H1):
 * - upstream idle longer than timeoutMs: the upstream request is destroyed; 504 if no response
 *   headers were sent yet, otherwise the client connection is cut (never a hang);
 * - upstream unreachable: 502; upstream reset mid-body: the partial response is cut;
 * - client disconnects: the upstream request is destroyed. This closes the HTTP connection only;
 *   whether the API/Ollama stops generating is up to them (it is not guaranteed);
 * - exactly one outcome per request (settled flag), no unhandled 'error' events.
 */
function proxyApiRequest(req, res, upstream, timeoutMs) {
  const forwardHeaders = { host: upstream.hostHeader };
  for (const name of FORWARDED_HEADERS) {
    if (req.headers[name] !== undefined) forwardHeaders[name] = req.headers[name];
  }
  forwardHeaders.accept ??= "application/json";

  let settled = false;
  const fail = (status, code, message) => {
    if (settled) return;
    settled = true;
    if (!res.headersSent) {
      sendJsonError(res, status, code, message);
    } else {
      res.destroy(); // headers already sent: cut the connection so the client sees an error
    }
  };
  const unreachable = () => fail(502, "BACKEND_UNREACHABLE",
    `Cannot reach LocalMind FastAPI server at ${upstream.hostHeader}.`);

  const upstreamReq = http.request(
    {
      hostname: upstream.hostname,
      port: upstream.port,
      path: req.url,
      method: req.method,
      headers: forwardHeaders,
      timeout: timeoutMs,
    },
    (upstreamRes) => {
      if (settled) {
        upstreamRes.resume();
        return;
      }
      res.writeHead(upstreamRes.statusCode || 502, {
        "content-type": upstreamRes.headers["content-type"] || "application/json; charset=utf-8",
        "cache-control": "no-store",
      });
      upstreamRes.on("error", unreachable);
      upstreamRes.on("end", () => {
        settled = true;
      });
      upstreamRes.on("close", () => {
        if (!upstreamRes.complete) unreachable(); // reset or timeout mid-body
      });
      upstreamRes.pipe(res);
    }
  );

  upstreamReq.on("timeout", () => {
    const err = new Error("LocalMind API did not respond in time");
    err.code = "LOCALMIND_PROXY_TIMEOUT";
    upstreamReq.destroy(err);
  });
  upstreamReq.on("error", (err) => {
    if (err?.code === "LOCALMIND_PROXY_TIMEOUT") {
      fail(504, "UPSTREAM_TIMEOUT",
        "The LocalMind API did not respond in time. The request was abandoned by the proxy; "
        + "the model may still be working. Try again shortly.");
    } else {
      unreachable();
    }
  });

  // Client went away (tab closed, request aborted): release the upstream connection.
  res.on("close", () => {
    if (!res.writableFinished) {
      settled = true;
      upstreamReq.destroy();
    }
  });
  req.on("error", () => upstreamReq.destroy());

  req.pipe(upstreamReq);
}

// ------------------------------------------------------------------------ static assets

/**
 * The only files served (audit F5): exactly what index.html loads, directly or through ES module
 * imports (tests/server_security.test.mjs checks this list against the real files).
 * URL path -> file relative to the web root. Anything else is 404 — server.mjs, package.json,
 * tests, e2e, dotfiles, databases, logs and temporary files are never reachable.
 */
export const PUBLIC_ASSETS = new Map([
  ["/", "index.html"],
  ["/index.html", "index.html"],
  ["/src/styles.css", "src/styles.css"],
  ["/src/app.js", "src/app.js"],
  ["/src/api.js", "src/api.js"],
  ["/src/store.js", "src/store.js"],
  ["/src/navigation.js", "src/navigation.js"],
  ["/src/format.js", "src/format.js"],
  ["/src/mockBackend.js", "src/mockBackend.js"],
]);
const MAX_ASSET_BYTES = 2 * 1024 * 1024;

/**
 * Map a request target to an approved asset.
 * @returns {{ status: 200, relativePath: string } | { status: 400 | 404, relativePath: null }}
 */
export function resolvePublicAsset(rawUrl) {
  const rawPath = String(rawUrl || "/").split("?", 1)[0].split("#", 1)[0];
  let decoded;
  try {
    decoded = decodeURIComponent(rawPath);
  } catch {
    return { status: 400, relativePath: null }; // invalid percent-encoding / UTF-8
  }
  // NUL, Windows separators and ':' (NTFS alternate data streams, drive letters) are never valid.
  if (/[\0\\:]/.test(decoded)) return { status: 400, relativePath: null };
  const relativePath = PUBLIC_ASSETS.get(decoded);
  return relativePath ? { status: 200, relativePath } : { status: 404, relativePath: null };
}

/**
 * Open an approved asset inside the web root, refusing anything that is not a plain regular file
 * at exactly that canonical location (audit F6/H2):
 * - realpath must equal webRoot/relativePath: a symlink or junction anywhere on the path, or a
 *   reparse point pointing elsewhere, changes the canonical path and is refused;
 * - the opened handle must be a regular file with a single link (no hard link to a file outside
 *   the web root) and a bounded size.
 * Remaining TOCTOU window: a path component could be swapped between realpath() and open().
 * Node offers no portable O_NOFOLLOW/openat on Windows; the window requires write access to the
 * web root, which already implies control of the served code.
 */
async function readPublicAsset(webRootReal, relativePath) {
  const candidate = path.join(webRootReal, relativePath);
  let canonical;
  try {
    canonical = await fs.realpath(candidate);
  } catch {
    return null;
  }
  if (canonical !== candidate) return null;
  let handle;
  try {
    handle = await fs.open(canonical, "r");
    const stat = await handle.stat();
    if (!stat.isFile() || stat.nlink !== 1 || stat.size > MAX_ASSET_BYTES) return null;
    return await handle.readFile();
  } catch {
    return null;
  } finally {
    await handle?.close().catch(() => {});
  }
}

function sendText(res, status, text, extra = {}) {
  res.writeHead(status, { "content-type": "text/plain; charset=utf-8", ...extra });
  res.end(text);
}

async function serveStatic(req, res, webRoot) {
  const method = String(req.method || "GET").toUpperCase();
  if (method !== "GET" && method !== "HEAD") {
    sendText(res, 405, "Method Not Allowed", { allow: "GET, HEAD" });
    return;
  }
  const asset = resolvePublicAsset(req.url || "/");
  if (asset.status !== 200) {
    sendText(res, asset.status, asset.status === 400 ? "Bad Request" : "Not Found");
    return;
  }
  let webRootReal;
  try {
    webRootReal = await fs.realpath(webRoot);
  } catch {
    sendText(res, 404, "Not Found");
    return;
  }
  const content = await readPublicAsset(webRootReal, asset.relativePath);
  if (content === null) {
    sendText(res, 404, "Not Found");
    return;
  }
  res.writeHead(200, {
    "content-type": MIME_TYPES[path.extname(asset.relativePath).toLowerCase()],
    "cache-control": "no-cache",
    "x-content-type-options": "nosniff",
  });
  res.end(method === "HEAD" ? undefined : content);
}

/**
 * Request handler bound to a validated upstream. The allowed Host values and origins come from
 * the local port the connection actually arrived on (req.socket.localPort).
 */
export function createFrontendHandler(
  upstream, { webRoot = __dirname, proxyTimeoutMs = PROXY_TIMEOUT_MS } = {},
) {
  return function handleRequest(req, res) {
    const port = req.socket?.localPort;
    if (!port || !checkHost(req, port)) {
      sendJsonError(res, 400, "INVALID_HOST", "Requests must be addressed to 127.0.0.1 or localhost.");
      return undefined;
    }
    const target = req.url || "/";
    if (!target.startsWith("/")) {
      sendJsonError(res, 400, "VALIDATION_ERROR", "Invalid request target.");
      return undefined;
    }
    if (target === "/api/v1" || target.startsWith("/api/v1/") || target.startsWith("/api/v1?")) {
      if (checkBrowserRequest(req, port) !== null) {
        sendJsonError(res, 403, "FORBIDDEN_ORIGIN",
          "Cross-origin request rejected. Use the LocalMind page served by this server.");
        return undefined;
      }
      proxyApiRequest(req, res, upstream, proxyTimeoutMs);
      return undefined;
    }
    return serveStatic(req, res, webRoot);
  };
}

/**
 * @param {{ upstreamUrl?: string, webRoot?: string, proxyTimeoutMs?: number }} [options]
 *   webRoot and proxyTimeoutMs exist for tests (temporary fixtures, short timeouts).
 */
export function createFrontendServer({ upstreamUrl = DEFAULT_UPSTREAM, ...options } = {}) {
  return http.createServer(createFrontendHandler(validateUpstreamUrl(upstreamUrl), options));
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  let server;
  try {
    server = createFrontendServer({ upstreamUrl: process.env.LOCALMIND_API_URL || DEFAULT_UPSTREAM });
  } catch (err) {
    if (!(err instanceof ConfigError)) throw err;
    console.error(`Configuration error: ${err.message}`);
    process.exit(1);
  }
  const port = Number(process.env.FRONTEND_PORT || DEFAULT_PORT);
  server.listen(port, HOST, () => {
    console.log(`LocalMind frontend listening on http://${HOST}:${port}`);
  });
}
