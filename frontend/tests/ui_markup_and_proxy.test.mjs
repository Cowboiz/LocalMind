import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, "..");

test("Every document.getElementById() in src/app.js matches an element id in index.html", async () => {
  const [html, appJs] = await Promise.all([
    fs.readFile(path.join(frontendRoot, "index.html"), "utf8"),
    fs.readFile(path.join(frontendRoot, "src", "app.js"), "utf8"),
  ]);

  const htmlIds = new Set(
    [...html.matchAll(/\bid="([^"]+)"/g)].map((match) => match[1])
  );

  const referencedIds = [
    ...appJs.matchAll(/document\.getElementById\("([^"]+)"\)/g),
  ].map((match) => match[1]);

  assert.ok(referencedIds.length >= 20, "Expected app.js to bind UI controls");
  for (const id of referencedIds) {
    assert.ok(htmlIds.has(id), `Missing id="${id}" in index.html (referenced in src/app.js)`);
  }
});

test("index.html and styles.css include accessibility landmarks and mobile responsive drawer rules", async () => {
  const [html, css] = await Promise.all([
    fs.readFile(path.join(frontendRoot, "index.html"), "utf8"),
    fs.readFile(path.join(frontendRoot, "src", "styles.css"), "utf8"),
  ]);

  // Landmarks and live regions for loading & error states
  assert.match(html, /role="log"/);
  assert.match(html, /aria-live="polite"/);
  assert.match(html, /role="alert"/);
  assert.match(html, /127\.0\.0\.1/);

  // Responsive layout & keyboard focus indicators
  assert.match(css, /@media\s*\(max-width:\s*768px\)/);
  assert.match(css, /\.sidebar\.is-open\s*\{[\s\S]*?transform:\s*translateX\(0\)/);
  assert.match(css, /:focus-visible/);
  assert.match(css, /\.typing-indicator/);
  assert.match(css, /\.skeleton-block/);
});
