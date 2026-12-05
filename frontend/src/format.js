/**
 * XSS-safe formatting helpers for untrusted model outputs, citations, and metadata.
 * Per docs/ARCHITECTURE.md §7, model outputs and document chunks are always treated as data.
 */

const HTML_ESCAPES = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

export function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => HTML_ESCAPES[ch]);
}

export function basenameFromPath(filePath) {
  const normalized = String(filePath ?? "").replace(/\\/g, "/");
  const parts = normalized.split("/").filter(Boolean);
  return parts.length > 0 ? parts[parts.length - 1] : normalized;
}

export function formatBytes(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n < 0) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 * 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  return `${(n / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

export function formatTimestamp(isoString) {
  if (!isoString) return "";
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return String(isoString);
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function formatInlineMarkdown(escapedText, validCitationIndices) {
  // Inline code first so markers inside backticks are not transformed
  const codeTokens = [];
  let text = escapedText.replace(/`([^`\n]+)`/g, (_, code) => {
    const idx = codeTokens.push(`<code>${code}</code>`) - 1;
    return `\u0000CODE_${idx}\u0000`;
  });

  // Bold (**text**) and italic (*text*)
  text = text.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/(^|[\s(])\*([^*\n]+)\*(?=[\s).,!?:;]|$)/g, "$1<em>$2</em>");

  // Highlight validated citation references [1], [2]
  if (validCitationIndices && validCitationIndices.size > 0) {
    text = text.replace(/\[(\d+)\]/g, (full, numStr) => {
      const idx = Number(numStr);
      if (validCitationIndices.has(idx)) {
        return `<span class="citation-ref" title="Source [${idx}]">[${idx}]</span>`;
      }
      return full;
    });
  }

  // Restore inline code spans
  text = text.replace(/\u0000CODE_(\d+)\u0000/g, (_, i) => codeTokens[Number(i)] || "");
  return text;
}

/**
 * Safely renders message content into HTML with code fences, quotes, lists, and citation badges.
 * Raw HTML in the source string is always escaped first.
 *
 * @param {string} rawContent
 * @param {Array<{ source_index: number }>} citations
 * @returns {string}
 */
export function renderMessageHtml(rawContent, citations = []) {
  const source = String(rawContent ?? "").replace(/\r\n/g, "\n");
  if (!source.trim()) {
    return "<p></p>";
  }

  const validCitationIndices = new Set(
    Array.isArray(citations)
      ? citations.map((c) => Number(c.source_index)).filter((n) => Number.isInteger(n) && n > 0)
      : []
  );

  // Split by fenced code blocks ```lang\n...\n```
  const segments = [];
  const fenceRegex = /```([a-zA-Z0-9_+-]*)\n?([\s\S]*?)```/g;
  let lastIndex = 0;
  let match;

  while ((match = fenceRegex.exec(source)) !== null) {
    if (match.index > lastIndex) {
      segments.push({ type: "prose", text: source.slice(lastIndex, match.index) });
    }
    segments.push({
      type: "code",
      lang: match[1] || "text",
      code: match[2].replace(/\n$/, ""),
    });
    lastIndex = fenceRegex.lastIndex;
  }
  if (lastIndex < source.length) {
    segments.push({ type: "prose", text: source.slice(lastIndex) });
  }

  const htmlBlocks = [];

  for (const seg of segments) {
    if (seg.type === "code") {
      const langLabel = escapeHtml(seg.lang);
      const escapedCode = escapeHtml(seg.code);
      htmlBlocks.push(
        `<div class="code-block"><div class="code-block-header"><span>${langLabel}</span></div><pre><code>${escapedCode}</code></pre></div>`
      );
      continue;
    }

    const lines = seg.text.split("\n");
    let paragraphLines = [];
    let listItems = [];
    let quoteLines = [];

    const flushParagraph = () => {
      if (paragraphLines.length > 0) {
        const joined = paragraphLines
          .map((line) => formatInlineMarkdown(escapeHtml(line), validCitationIndices))
          .join("<br>");
        htmlBlocks.push(`<p>${joined}</p>`);
        paragraphLines = [];
      }
    };

    const flushList = () => {
      if (listItems.length > 0) {
        const itemsHtml = listItems
          .map((item) => `<li>${formatInlineMarkdown(escapeHtml(item), validCitationIndices)}</li>`)
          .join("");
        htmlBlocks.push(`<ul>${itemsHtml}</ul>`);
        listItems = [];
      }
    };

    const flushQuote = () => {
      if (quoteLines.length > 0) {
        const joined = quoteLines
          .map((line) => formatInlineMarkdown(escapeHtml(line), validCitationIndices))
          .join("<br>");
        htmlBlocks.push(`<blockquote>${joined}</blockquote>`);
        quoteLines = [];
      }
    };

    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed) {
        flushParagraph();
        flushList();
        flushQuote();
        continue;
      }

      if (trimmed.startsWith(">")) {
        flushParagraph();
        flushList();
        quoteLines.push(trimmed.replace(/^>\s?/, ""));
        continue;
      }

      const bulletMatch = /^[-*]\s+(.+)$/.exec(trimmed);
      if (bulletMatch) {
        flushParagraph();
        flushQuote();
        listItems.push(bulletMatch[1]);
        continue;
      }

      flushList();
      flushQuote();
      paragraphLines.push(line);
    }

    flushParagraph();
    flushList();
    flushQuote();
  }

  return htmlBlocks.join("") || "<p></p>";
}
