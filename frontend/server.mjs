/**
 * Zero-dependency loopback static dev server & /api/v1 reverse proxy.
 *
 * Security alignment (docs/ARCHITECTURE.md §7):
 * - Binds strictly to 127.0.0.1 (never 0.0.0.0).
 * - Proxies /api/v1/* to the local FastAPI server (127.0.0.1:8000) so the FastAPI
 *   backend does not need permissive CORS headers.
 */

import http from "node:http";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const HOST = "127.0.0.1";
const PORT = Number(process.env.FRONTEND_PORT || 4173);
const API_UPSTREAM = new URL(process.env.LOCALMIND_API_URL || "http://127.0.0.1:8000");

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

function proxyApiRequest(req, res) {
  const forwardHeaders = {
    host: API_UPSTREAM.host,
    accept: req.headers.accept || "application/json",
  };
  if (req.headers["content-type"]) {
    forwardHeaders["content-type"] = req.headers["content-type"];
  }
  if (req.headers["content-length"]) {
    forwardHeaders["content-length"] = req.headers["content-length"];
  }
  if (req.headers["x-localmind-token"]) {
    forwardHeaders["x-localmind-token"] = req.headers["x-localmind-token"];
  }

  const upstreamReq = http.request(
    {
      hostname: API_UPSTREAM.hostname,
      port: API_UPSTREAM.port || 8000,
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
          message: `Cannot reach LocalMind FastAPI server at ${API_UPSTREAM.origin}.`,
          details: {},
        },
      })
    );
  });

  req.pipe(upstreamReq);
}

export function resolveSafeStaticPath(rawUrl) {
  const reqUrl = new URL(rawUrl || "/", `http://${HOST}:${PORT}`);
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

export function handleFrontendRequest(req, res) {
  if ((req.url || "").startsWith("/api/v1")) {
    proxyApiRequest(req, res);
    return;
  }
  return serveStatic(req, res);
}

export function createFrontendServer() {
  return http.createServer(handleFrontendRequest);
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const server = createFrontendServer();
  server.listen(PORT, HOST, () => {
    console.log(`LocalMind frontend listening on http://${HOST}:${PORT}`);
  });
}
