"""Plain-text parser with a deterministic decoding policy."""

import hashlib
import unicodedata

from ..errors import CorruptDocument, ErrorCode, ResourceLimitExceeded, UnsupportedFile
from ..models import IngestionLimits, ParsedDocument
from ..normalize import RawBlock, RawDocument, _unify_newlines, normalize_document, normalize_text

TXT_PARSER_VERSION = "txt-1"
_LEGACY_WARNING = "TXT_LEGACY_ENCODING_GUESSED"


def _decode_bom(data: bytes, encoding: str) -> tuple[str, str]:
    try:
        return data.decode(encoding), encoding
    except UnicodeDecodeError:
        pass
    # Raise after leaving the handler so the decoding error cannot be retained as context.
    raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None


def _decode(data: bytes) -> tuple[str, str]:
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        raise UnsupportedFile(ErrorCode.UNSUPPORTED_TYPE) from None
    if data.startswith(b"\xef\xbb\xbf"):
        return _decode_bom(data, "utf-8-sig")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return _decode_bom(data, "utf-16")
    if b"\x00" in data:
        raise UnsupportedFile(ErrorCode.BINARY_TEXT_FILE) from None

    for encoding in ("utf-8", "cp1258", "cp1252"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise UnsupportedFile(ErrorCode.BINARY_TEXT_FILE) from None


def parse(data: bytes, limits: IngestionLimits) -> RawDocument:
    """Decode by policy without detecting encodings and split on normalized blank lines."""
    if len(data) > limits.max_txt_bytes:
        raise ResourceLimitExceeded(ErrorCode.FILE_TOO_LARGE) from None

    text, encoding = _decode(data)
    control_count = sum(
        unicodedata.category(char) == "Cc" and char not in "\t\n\r\f" for char in text
    )
    if control_count * 100 > len(text):
        raise UnsupportedFile(ErrorCode.BINARY_TEXT_FILE) from None

    blocks: list[RawBlock] = []
    lines: list[str] = []
    for line in _unify_newlines(text).split("\n"):
        if normalize_text(line):
            lines.append(line)
        elif lines:
            blocks.append(RawBlock("text", None, None, "\n".join(lines)))
            lines.clear()
    if lines:
        blocks.append(RawBlock("text", None, None, "\n".join(lines)))

    warnings = (_LEGACY_WARNING,) if encoding in ("cp1258", "cp1252") else ()
    return RawDocument("txt", tuple(blocks), encoding=encoding, warnings=warnings)


def parse_txt(data: bytes, limits: IngestionLimits) -> ParsedDocument:
    """Parse and normalize a TXT document and hash its original bytes."""
    return normalize_document(
        parse(data, limits),
        source_sha256=hashlib.sha256(data).hexdigest(),
        parser_version=TXT_PARSER_VERSION,
        limits=limits,
    )
