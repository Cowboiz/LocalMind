"""Shared text normalization and document assembly."""

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from .errors import ErrorCode, NoExtractableText, ResourceLimitExceeded
from .models import BlockKind, IngestionLimits, ParsedDocument, TextBlock

NORMALIZER_VERSION = "norm-1"
KNOWN_WARNINGS: frozenset[str] = frozenset(
    {
        "PDF_UNMAPPED_GLYPHS",
        "DOCX_TRACKED_CHANGES",
        "DOCX_TEXTBOX_IGNORED",
        "DOCX_HEADER_FOOTER_OMITTED",
        "DOCX_NOTES_OMITTED",
        "DOCX_COMMENTS_OMITTED",
        "TXT_LEGACY_ENCODING_GUESSED",
    }
)

_SURROGATES = re.compile(r"[\ud800-\udfff]")
_PARAGRAPH_BREAK = re.compile(r"\n{3,}")
_NEWLINE_TRANSLATION = str.maketrans("\r\u2028\u2029", "\n\n\n")
# Unicode Cc is exactly C0, DEL, and C1.
_CHAR_TRANSLATION = dict.fromkeys(
    set(range(0x20)).union(range(0x7F, 0xA0)) - {ord("\n"), ord("\t")},
    None,
) | str.maketrans({"\ufeff": None, "\u00ad": None, "\u00a0": " "})


@dataclass(frozen=True, slots=True)
class RawBlock:
    kind: BlockKind
    page: int | None
    heading_level: int | None
    text: str


@dataclass(frozen=True, slots=True)
class RawDocument:
    file_type: Literal["pdf", "docx", "txt"]
    blocks: tuple[RawBlock, ...]
    encoding: str | None = None
    page_count: int | None = None
    empty_pages: tuple[int, ...] = ()
    warnings: tuple[str, ...] = ()


def unify_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").translate(_NEWLINE_TRANSLATION)


def normalize_text(text: str) -> str:
    """Apply the shared normalization rules to one block."""
    text = _SURROGATES.sub("\ufffd", text)
    text = unify_newlines(text)
    text = text.translate(_CHAR_TRANSLATION)
    text = unicodedata.normalize("NFC", text)
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return _PARAGRAPH_BREAK.sub("\n\n", text).strip()


def normalize_document(
    raw: RawDocument, *, source_sha256: str, parser_version: str, limits: IngestionLimits
) -> ParsedDocument:
    """Normalize blocks and assign code-point spans in the joined text."""
    warnings = tuple(sorted(set(raw.warnings)))
    if any(warning not in KNOWN_WARNINGS for warning in warnings):
        raise ValueError("Unknown ingestion warning code")

    texts: list[str] = []
    blocks: list[TextBlock] = []
    char_end = 0
    for block in raw.blocks:
        text = normalize_text(block.text)
        if not text:
            continue
        char_start = char_end + 2 if texts else 0
        char_end = char_start + len(text)
        if char_end > limits.max_document_chars:
            raise ResourceLimitExceeded(ErrorCode.TOO_MUCH_TEXT) from None
        blocks.append(
            TextBlock(
                index=len(blocks),
                kind=block.kind,
                page=block.page,
                heading_level=block.heading_level,
                char_start=char_start,
                char_end=char_end,
            )
        )
        texts.append(text)

    document_text = "\n\n".join(texts)
    if not any(unicodedata.category(char)[0] in "LN" for char in document_text):
        raise NoExtractableText(ErrorCode.NO_TEXT, warnings=warnings) from None

    return ParsedDocument(
        file_type=raw.file_type,
        source_sha256=source_sha256,
        text=document_text,
        blocks=tuple(blocks),
        page_count=raw.page_count,
        empty_pages=raw.empty_pages,
        encoding=raw.encoding,
        parser_version=parser_version,
        normalizer_version=NORMALIZER_VERSION,
        warnings=warnings,
    )
