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

function proxyApiRequest(req, res, upstream) {
  const forwardHeaders = { host: upstream.hostHeader };
  for (const name of FORWARDED_HEADERS) {
    if (req.headers[name] !== undefined) forwardHeaders[name] = req.headers[name];
  }
  forwardHeaders.accept ??= "application/json";

  const upstreamReq = http.request(
    {
      hostname: upstream.hostname,
      port: upstream.port,
      path: req.url,
      method: req.method,
      headers: forwardHeaders,
      timeout: PROXY_TIMEOUT_MS,
    },
    (upstreamRes) => {
      res.writeHead(upstreamRes.statusCode || 502, {
        "content-type": upstreamRes.headers["content-type"] || "application/json; charset=utf-8",
        "cache-control": "no-store",
      });
      upstreamRes.pipe(res);
    }
  );

  upstreamReq.on("error", () => {
    if (!res.headersSent) {
      res.writeHead(502, {
        "content-type": "application/json; charset=utf-8",
        "cache-control": "no-store",
      });
    }
    res.end(
      JSON.stringify({
        error: {
          code: "BACKEND_UNREACHABLE",
          message: `Cannot reach LocalMind FastAPI server at ${upstream.hostHeader}.`,
          details: {},
        },
      })
    );
  });

  req.pipe(upstreamReq);
}

export function resolveSafeStaticPath(rawUrl) {
  const reqUrl = new URL(rawUrl || "/", `http://${HOST}`);
  let decodedPathname;
  try {
    decodedPathname = decodeURIComponent(reqUrl.pathname);
  } catch {
    return { status: 400, filePath: null };
  }

  if (decodedPathname.includes("\0")) {
    return { status: 400, filePath: null };
  }

  const relativePath = decodedPathname === "/" ? "index.html" : decodedPathname.replace(/^\/+/, "");
  const resolved = path.resolve(__dirname, relativePath);

  // Path traversal guard: serve only inside frontend directory
  const rootWithSep = __dirname.endsWith(path.sep) ? __dirname : __dirname + path.sep;
  if (resolved !== path.join(__dirname, "index.html") && !resolved.startsWith(rootWithSep)) {
    return { status: 403, filePath: null };
  }

  return { status: 200, filePath: resolved };
}

async function serveStatic(req, res) {
  const check = resolveSafeStaticPath(req.url || "/");
  if (check.status !== 200 || !check.filePath) {
    res.writeHead(check.status, { "content-type": "text/plain; charset=utf-8" });
    res.end(check.status === 403 ? "Forbidden" : "Bad Request");
    return;
  }

  const resolved = check.filePath;
  try {
    const stat = await fs.stat(resolved);
    if (!stat.isFile()) {
      res.writeHead(404, { "content-type": "text/plain; charset=utf-8" });
      res.end("Not Found");
      return;
    }
    const ext = path.extname(resolved).toLowerCase();
    const contentType = MIME_TYPES[ext] || "application/octet-stream";
    const content = await fs.readFile(resolved);

    res.writeHead(200, {
      "content-type": contentType,
      "cache-control": "no-cache",
      "x-content-type-options": "nosniff",
    });
    res.end(content);
  } catch {
    res.writeHead(404, { "content-type": "text/plain; charset=utf-8" });
    res.end("Not Found");
  }
}

/**
 * Request handler bound to a validated upstream. The allowed Host values and origins come from
 * the local port the connection actually arrived on (req.socket.localPort).
 */
export function createFrontendHandler(upstream) {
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
      proxyApiRequest(req, res, upstream);
      return undefined;
    }
    return serveStatic(req, res);
  };
}

/** @param {{ upstreamUrl?: string }} [options] */
export function createFrontendServer({ upstreamUrl = DEFAULT_UPSTREAM } = {}) {
  return http.createServer(createFrontendHandler(validateUpstreamUrl(upstreamUrl)));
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
