"""Deterministic chunk windows, provenance, and stable identifiers."""

import re
import unicodedata
from bisect import bisect_right
from collections.abc import Iterator
from hashlib import sha256

from .errors import ErrorCode, ResourceLimitExceeded
from .models import DocumentChunk, IngestionLimits, ParsedDocument

CHUNKER_VERSION = "chunk-1"
CHUNK_ID_SCHEME = "cid-1"

_SEPARATOR = "\x1f"
_SOURCE_SHA256 = re.compile(r"[0-9a-f]{64}")
_FINGERPRINT = re.compile(r"pf1_[0-9a-f]{24}")


def chunk_id(
    *,
    directory_id: str,
    path_key: str,
    source_sha256: str,
    fingerprint: str,
    chunk_index: int,
    char_start: int,
    char_end: int,
) -> str:
    fields = (
        CHUNK_ID_SCHEME,
        directory_id,
        path_key,
        source_sha256,
        fingerprint,
        str(chunk_index),
        str(char_start),
        str(char_end),
    )
    if any(_SEPARATOR in field for field in fields):
        raise ValueError("A chunk identifier field contains a unit separator")
    if (
        not path_key
        or not unicodedata.is_normalized("NFC", path_key)
        or path_key.startswith("/")
        or "\\" in path_key
    ):
        raise ValueError("Invalid chunk path key")
    if not _SOURCE_SHA256.fullmatch(source_sha256):
        raise ValueError("Invalid source SHA-256")
    if not _FINGERPRINT.fullmatch(fingerprint):
        raise ValueError("Invalid pipeline fingerprint")
    if min(chunk_index, char_start, char_end) < 0 or char_end < char_start:
        raise ValueError("Invalid chunk index or offsets")
    payload = _SEPARATOR.join(fields).encode("utf-8")
    return "c_" + sha256(payload).hexdigest()[:32]


def _is_joiner(char: str) -> bool:
    return (
        unicodedata.combining(char) != 0
        or char == "\u200d"
        or "\ufe00" <= char <= "\ufe0f"
        or "\U000e0100" <= char <= "\U000e01ef"
    )


def _boundary(text: str, lo: int, hard_end: int) -> int:
    paragraph = text.rfind("\n\n", lo, hard_end)
    if paragraph != -1:
        return paragraph + 2
    newline = text.rfind("\n", lo, hard_end)
    if newline != -1:
        return newline + 1

    whitespace_end = None
    for i in range(hard_end - 1, lo - 1, -1):
        char = text[i]
        if char in ".!?…;" and i + 1 < hard_end and text[i + 1].isspace():
            return i + 2
        if whitespace_end is None and char.isspace():
            whitespace_end = i + 1
    if whitespace_end is not None:
        return whitespace_end

    end = hard_end
    while hard_end - end < 32 and _is_joiner(text[end]):
        end -= 1
    if end <= lo or _is_joiner(text[end]):
        return hard_end
    return end


def _windows(text: str, a: int, b: int, size: int, overlap: int) -> Iterator[tuple[int, int]]:
    start = a
    while start < b:
        hard_end = min(start + size, b)
        end = b if hard_end == b else _boundary(text, start + size // 2, hard_end)
        yield start, end
        if end == b:
            return

        next_start = max(end - overlap, start + 1)
        for pos in range(next_start, min(next_start + overlap, end)):
            if not text[pos].isspace() and (pos == a or text[pos - 1].isspace()):
                next_start = pos
                break
        start = next_start


def _segments(document: ParsedDocument) -> Iterator[tuple[int, int]]:
    if document.file_type != "pdf":
        yield document.blocks[0].char_start, document.blocks[-1].char_end
        return

    first_block = document.blocks[0]
    page = first_block.page
    start = end = first_block.char_start
    for block in document.blocks:
        if block.page is None:
            raise ValueError("PDF blocks must have a page number")
        if block.page != page:
            yield start, end
            page = block.page
            start = block.char_start
        end = block.char_end
    yield start, end


def _heading_paths(document: ParsedDocument) -> list[tuple[str, ...]]:
    stack: list[tuple[int, str]] = []
    paths: list[tuple[str, ...]] = []
    path: tuple[str, ...] = ()
    for block in document.blocks:
        level = block.heading_level
        if level is not None:
            while stack and stack[-1][0] >= level:
                stack.pop()
            label_end = min(block.char_start + 120, block.char_end)
            stack.append((level, document.text[block.char_start:label_end].rstrip()))
            if len(stack) > 3 and stack[0][0] == 0:
                path = (stack[0][1], stack[-2][1], stack[-1][1])
            else:
                path = tuple(label for _, label in stack[-3:])
        paths.append(path)
    return paths


def chunk_document(
    document: ParsedDocument,
    *,
    directory_id: str,
    path_key: str,
    fingerprint: str,
    limits: IngestionLimits,
) -> tuple[DocumentChunk, ...]:
    size, overlap = limits.chunk_size, limits.chunk_overlap
    if not 200 <= size <= 4000 or not 0 <= overlap <= size // 4:
        raise ValueError("Invalid chunk size or overlap")
    if not document.blocks:
        return ()

    text = document.text
    block_starts = [block.char_start for block in document.blocks]
    heading_paths = _heading_paths(document) if document.file_type == "docx" else None
    version = (
        f"{document.parser_version}+{document.normalizer_version}+{CHUNKER_VERSION}:{size}/{overlap}"
    )
    chunks: list[DocumentChunk] = []
    for a, b in _segments(document):
        for start, end in _windows(text, a, b, size, overlap):
            while start < end and text[start].isspace():
                start += 1
            while end > start and text[end - 1].isspace():
                end -= 1
            if start == end:
                continue

            index = len(chunks)
            if index >= limits.max_chunks_per_document:
                raise ResourceLimitExceeded(ErrorCode.TOO_MANY_CHUNKS) from None
            block_start = bisect_right(block_starts, start) - 1
            block_end = bisect_right(block_starts, end - 1) - 1
            page = document.blocks[block_start].page
            chunk_text = text[start:end]
            chunks.append(
                DocumentChunk(
                    chunk_id=chunk_id(
                        directory_id=directory_id,
                        path_key=path_key,
                        source_sha256=document.source_sha256,
                        fingerprint=fingerprint,
                        chunk_index=index,
                        char_start=start,
                        char_end=end,
                    ),
                    chunk_index=index,
                    text=chunk_text,
                    char_start=start,
                    char_end=end,
                    page_start=page,
                    page_end=page,
                    block_start=block_start,
                    block_end=block_end,
                    heading_path=heading_paths[block_start] if heading_paths is not None else (),
                    text_sha256=sha256(chunk_text.encode("utf-8")).hexdigest(),
                    pipeline_fingerprint=fingerprint,
                    pipeline_version=version,
                )
            )
    return tuple(chunks)
