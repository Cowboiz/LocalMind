import hashlib
import unicodedata
from codecs import BOM_UTF8, BOM_UTF16_BE, BOM_UTF16_LE, BOM_UTF32_BE, BOM_UTF32_LE
from dataclasses import replace

import pytest

from localmind.ingestion.errors import (
    CorruptDocument,
    ErrorCode,
    IngestionError,
    NoExtractableText,
    ResourceLimitExceeded,
    UnsupportedFile,
)
from localmind.ingestion.models import IngestionLimits, TextBlock
from localmind.ingestion.normalize import RawBlock, RawDocument
from localmind.ingestion.parsers import TXT_PARSER_VERSION, parse_txt
from localmind.ingestion.parsers.txt import parse
from tests.unit.ingestion.conftest import assert_safe

_LIMITS = IngestionLimits()
_VIETNAMESE = "Tiếng Việt"
_LEGACY_WARNING = "TXT_LEGACY_ENCODING_GUESSED"
_PRIVATE_MARKER = b"synthetic-private-fixture"


def _assert_safe(error: IngestionError, code: ErrorCode, data: bytes) -> None:
    expected = IngestionError(code)
    assert error.code == code
    assert str(error) == repr(error) == str(expected)
    assert repr(data) not in repr(error)
    assert _PRIVATE_MARKER.decode("ascii") not in str(error)
    assert error.__cause__ is None
    assert error.__context__ is None
    assert error.__suppress_context__


@pytest.mark.parametrize("data", [b"Plain ASCII text", b"OK"])
def test_ascii_and_short_text(data: bytes) -> None:
    document = parse_txt(data, _LIMITS)
    assert document.text == data.decode("ascii")
    assert document.encoding == "utf-8"
    assert document.warnings == ()


def test_vietnamese_nfc_and_nfd_utf8_normalize_to_same_text() -> None:
    nfc = _VIETNAMESE.encode("utf-8")
    nfd = unicodedata.normalize("NFD", _VIETNAMESE).encode("utf-8")
    assert nfc != nfd
    for data in (nfc, nfd):
        document = parse_txt(data, _LIMITS)
        assert document.text == _VIETNAMESE
        assert document.encoding == "utf-8"
        assert document.source_sha256 == hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize(
    ("bom", "codec", "encoding"),
    [
        (BOM_UTF8, "utf-8", "utf-8-sig"),
        (BOM_UTF16_LE, "utf-16-le", "utf-16"),
        (BOM_UTF16_BE, "utf-16-be", "utf-16"),
    ],
)
def test_bom_decoding_and_metadata(bom: bytes, codec: str, encoding: str) -> None:
    data = bom + f"A {_VIETNAMESE}".encode(codec)
    document = parse_txt(data, _LIMITS)
    assert document.text == f"A {_VIETNAMESE}"
    assert document.file_type == "txt"
    assert document.page_count is None
    assert document.empty_pages == ()
    assert document.encoding == encoding
    assert document.source_sha256 == hashlib.sha256(data).hexdigest()
    assert document.parser_version == TXT_PARSER_VERSION == "txt-1"
    assert document.normalizer_version == "norm-1"
    assert document.warnings == ()


@pytest.mark.parametrize(
    ("data", "error_type", "code"),
    [
        (BOM_UTF32_LE + _PRIVATE_MARKER, UnsupportedFile, ErrorCode.UNSUPPORTED_TYPE),
        (BOM_UTF32_BE + _PRIVATE_MARKER, UnsupportedFile, ErrorCode.UNSUPPORTED_TYPE),
        (BOM_UTF8 + _PRIVATE_MARKER + b"\xff", CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        (BOM_UTF16_LE + b"A", CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        (BOM_UTF16_BE + b"\xd8\x00", CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        (_PRIVATE_MARKER + b"\x81", UnsupportedFile, ErrorCode.BINARY_TEXT_FILE),
        (_PRIVATE_MARKER + b"\x00", UnsupportedFile, ErrorCode.BINARY_TEXT_FILE),
        (b"A" * 98 + b"\x01", UnsupportedFile, ErrorCode.BINARY_TEXT_FILE),
        (BOM_UTF8 + b"A\xc2\x85", UnsupportedFile, ErrorCode.BINARY_TEXT_FILE),
        (BOM_UTF16_LE + "A\x00".encode("utf-16-le"), UnsupportedFile, ErrorCode.BINARY_TEXT_FILE),
        (b"\xc3\x7f", UnsupportedFile, ErrorCode.BINARY_TEXT_FILE),
    ],
)
def test_typed_errors_hide_fixture_content(
    data: bytes, error_type: type[IngestionError], code: ErrorCode
) -> None:
    with pytest.raises(error_type) as caught:
        parse_txt(data, _LIMITS)
    _assert_safe(caught.value, code, data)


@pytest.mark.parametrize(
    ("bom", "encoding", "suffix"),
    [
        (BOM_UTF16_LE, "utf-16-le", b"\x00\xd8"),
        (BOM_UTF16_LE, "utf-16-le", b"\x00\xdc"),
        (BOM_UTF16_BE, "utf-16-be", b"A"),
        (BOM_UTF16_BE, "utf-16-be", b"\xdc\x00"),
    ],
    ids=["le-unpaired-high", "le-unpaired-low", "be-odd-byte-count", "be-unpaired-low"],
)
def test_malformed_utf16_bom_does_not_fall_back(bom: bytes, encoding: str, suffix: bytes) -> None:
    marker = _PRIVATE_MARKER.decode("ascii")
    encoded_marker = marker.encode(encoding)
    data = bom + encoded_marker + suffix

    with pytest.raises(CorruptDocument) as caught:
        parse_txt(data, _LIMITS)

    assert caught.value.code == ErrorCode.CORRUPT_DOCUMENT
    assert_safe(caught.value, marker, repr(encoded_marker)[2:-1], repr(data))


def test_cp1258_combining_tones_compose_to_nfc() -> None:
    # The code page encodes the circumflex vowel directly and the tone as a combining mark.
    data = "Tiê\u0301ng Viê\u0323t".encode("cp1258")
    document = parse_txt(data, _LIMITS)
    assert document.text == _VIETNAMESE
    assert document.encoding == "cp1258"
    assert document.warnings == (_LEGACY_WARNING,)


def test_cp1252_fallback_for_bytes_undefined_in_cp1258() -> None:
    document = parse_txt(b"\x8a\x9a", _LIMITS)
    assert document.text == "Šš"
    assert document.encoding == "cp1252"
    assert document.warnings == (_LEGACY_WARNING,)


def test_ambiguous_cp1252_is_interpreted_as_cp1258_by_policy() -> None:
    data = "Ã".encode("cp1252")
    document = parse_txt(data, _LIMITS)
    assert document.text == "Ă"
    assert document.encoding == "cp1258"
    assert document.warnings == (_LEGACY_WARNING,)


def test_exactly_one_percent_controls_passes() -> None:
    assert parse_txt(b"A" * 99 + b"\x7f", _LIMITS).text == "A" * 99


@pytest.mark.parametrize("data", [b"", b" \t\r\n\f ", b"!!! --- ***", "★☆".encode()])
def test_no_text_policy_also_rejects_punctuation_and_symbol_only_documents(data: bytes) -> None:
    with pytest.raises(NoExtractableText) as caught:
        parse_txt(data, _LIMITS)
    _assert_safe(caught.value, ErrorCode.NO_TEXT, data)


@pytest.mark.parametrize("data", [b" \xa0\t", b"\x85\x97 !"])
def test_legacy_no_text_preserves_encoding_warning(data: bytes) -> None:
    assert parse(data, _LIMITS).encoding == "cp1258"
    with pytest.raises(NoExtractableText) as caught:
        parse_txt(data, _LIMITS)
    _assert_safe(caught.value, ErrorCode.NO_TEXT, data)
    assert caught.value.warnings == (_LEGACY_WARNING,)


def test_file_size_limit_checks_before_decoding() -> None:
    limits = replace(IngestionLimits(), max_txt_bytes=2)
    assert parse_txt(b"OK", limits).text == "OK"
    data = b"OK\x00"
    with pytest.raises(ResourceLimitExceeded) as caught:
        parse_txt(data, limits)
    _assert_safe(caught.value, ErrorCode.FILE_TOO_LARGE, data)


def test_blank_lines_split_runs_and_preserve_internal_non_newline_controls_in_raw_text() -> None:
    data = "\r\nFirst\r\nline\fpart\r\n \t\r\nSecond\u2028\u00ad\u2029Third\r\n".encode("utf-8")
    assert parse(data, _LIMITS) == RawDocument(
        "txt",
        (
            RawBlock("text", None, None, "First\nline\fpart"),
            RawBlock("text", None, None, "Second"),
            RawBlock("text", None, None, "Third"),
        ),
        encoding="utf-8",
    )
    document = parse_txt(data, _LIMITS)
    assert document.text == "First\nlinepart\n\nSecond\n\nThird"
    assert document.blocks == (
        TextBlock(0, "text", None, None, 0, 14),
        TextBlock(1, "text", None, None, 16, 22),
        TextBlock(2, "text", None, None, 24, 29),
    )
