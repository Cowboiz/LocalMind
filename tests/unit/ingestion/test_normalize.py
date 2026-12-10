import random
import unicodedata
from dataclasses import replace

import pytest

from localmind.ingestion.errors import ErrorCode, NoExtractableText, ResourceLimitExceeded
from localmind.ingestion.models import IngestionLimits, ParsedDocument, TextBlock
from localmind.ingestion.normalize import RawBlock, RawDocument, normalize_document, normalize_text

_LIMITS = IngestionLimits()


def _normalize(raw: RawDocument, limits: IngestionLimits = _LIMITS) -> ParsedDocument:
    return normalize_document(raw, source_sha256="a" * 64, parser_version="test-1", limits=limits)


def test_mixed_newlines() -> None:
    assert normalize_text("a\r\nb\rc\u2028d\u2029e\nf") == "a\nb\nc\nd\ne\nf"


def test_remove_all_disallowed_controls_and_formatting_characters() -> None:
    controls = "".join(
        chr(code) for code in (*range(32), *range(127, 160)) if code not in (9, 10, 13)
    )
    text = f"a{controls}\ufeff\u00ad\u00a0b\t!\u3000\u2003c"
    assert normalize_text(text) == "a b\t!\u3000\u2003c"


@pytest.mark.parametrize("removed", ["\x01", "\x85", "\u00ad", "\ufeff"])
def test_nfc_composes_across_removed_character(removed: str) -> None:
    assert normalize_text(f"e{removed}\u0302\u0301") == "ế"


def test_surrogates_are_replaced() -> None:
    assert normalize_text("a\ud800\udfff𝔘") == "a\ufffd\ufffd𝔘"


def test_strip_line_ends_collapse_blank_lines_and_strip_block() -> None:
    assert normalize_text(" \tFirst \t\n  second\u3000\n\t\n  \n\nthird \n ") == (
        "First\n  second\n\nthird"
    )


def test_fixed_seed_invariants_and_idempotence() -> None:
    randomizer = random.Random(218)  # noqa: S311 - deterministic synthetic test data
    alphabet = [
        *"aăâđeêioôơuưy",
        *map(chr, range(0x0300, 0x0324)),
        *" \t\x01\x7f\x85\r\n\u2028\u2029\u00a0\u00ad\ufeff\ud800\udfff\u3000𝔘🙂",
    ]
    for _ in range(400):
        raw = "".join(randomizer.choices(alphabet, k=randomizer.randrange(100)))
        normalized = normalize_text(raw)
        assert normalize_text(normalized) == normalized
        assert unicodedata.is_normalized("NFC", normalized)
        assert "\r" not in normalized
        assert "\n\n\n" not in normalized
        assert all(
            char in "\n\t" or unicodedata.category(char) not in {"Cc", "Cs"}
            for char in normalized
        )


def test_drop_empty_blocks_preserve_metadata_and_assign_code_point_spans() -> None:
    raw = RawDocument(
        file_type="pdf",
        blocks=(
            RawBlock("page", 1, None, "\ufeff \t"),
            RawBlock("page", 2, None, "\r\n 𝔘🙂\n\n A "),
            RawBlock("page", 3, None, "\u00ad"),
            RawBlock("heading", 4, 2, " e\u0302 "),
        ),
        page_count=4,
        empty_pages=(1, 3),
        warnings=("PDF_UNMAPPED_GLYPHS", "DOCX_TRACKED_CHANGES", "PDF_UNMAPPED_GLYPHS"),
    )
    document = _normalize(raw)

    assert document == _normalize(raw)
    assert document.file_type == "pdf"
    assert document.page_count == 4
    assert document.empty_pages == (1, 3)
    assert document.warnings == ("DOCX_TRACKED_CHANGES", "PDF_UNMAPPED_GLYPHS")
    assert document.text == "𝔘🙂\n\n A\n\nê"
    assert document.blocks == (
        TextBlock(0, "page", 2, None, 0, 6),
        TextBlock(1, "heading", 4, 2, 8, 9),
    )
    first, second = document.blocks
    assert document.text[first.char_start : first.char_end] == "𝔘🙂\n\n A"
    assert document.text[second.char_start : second.char_end] == "ê"
    assert second.char_start == first.char_end + 2


def test_document_limit_counts_join_separators_and_normalized_code_points() -> None:
    raw = RawDocument(
        "txt", (RawBlock("text", None, None, " ế "), RawBlock("text", None, None, "𝔘"))
    )
    assert _normalize(raw, replace(_LIMITS, max_document_chars=4)).text == "ế\n\n𝔘"

    with pytest.raises(ResourceLimitExceeded) as caught:
        _normalize(raw, replace(_LIMITS, max_document_chars=3))
    assert caught.value.code == ErrorCode.TOO_MUCH_TEXT


def test_document_limit_takes_precedence_over_no_text() -> None:
    raw = RawDocument("txt", (RawBlock("text", None, None, "!!!"),))
    with pytest.raises(ResourceLimitExceeded) as caught:
        _normalize(raw, replace(_LIMITS, max_document_chars=2))
    assert caught.value.code == ErrorCode.TOO_MUCH_TEXT


@pytest.mark.parametrize("text", ["", " \r\n\u00ad", "!? ★", "\ufffd", "\ue000", "\u0301"])
def test_no_text_requires_a_letter_or_number(text: str) -> None:
    raw = RawDocument("txt", (RawBlock("text", None, None, text),))
    with pytest.raises(NoExtractableText) as caught:
        _normalize(raw)
    assert caught.value.code == ErrorCode.NO_TEXT
    assert caught.value.warnings == ()


@pytest.mark.parametrize("text", ["", "Readable text"])
def test_unknown_warning_is_rejected_with_a_fixed_message(text: str) -> None:
    raw = RawDocument(
        "txt", (RawBlock("text", None, None, text),), warnings=("synthetic-private-path.txt",)
    )
    with pytest.raises(ValueError, match="^Unknown ingestion warning code$"):
        _normalize(raw)


def test_no_text_preserves_only_sorted_unique_warnings() -> None:
    raw = RawDocument(
        "docx",
        (RawBlock("text", None, None, "!?!"),),
        warnings=("DOCX_TRACKED_CHANGES", "DOCX_TEXTBOX_IGNORED", "DOCX_TRACKED_CHANGES"),
    )
    with pytest.raises(NoExtractableText) as caught:
        _normalize(raw)
    error = caught.value
    assert error.warnings == ("DOCX_TEXTBOX_IGNORED", "DOCX_TRACKED_CHANGES")
    assert str(error) == repr(error) == "NO_TEXT: The document contains no extractable text."
    assert error.args == (ErrorCode.NO_TEXT, "The document contains no extractable text.")
    assert error.__cause__ is None
    assert error.__context__ is None


def test_number_other_satisfies_no_text_rule() -> None:
    raw = RawDocument("txt", (RawBlock("text", None, None, "½"),))
    assert _normalize(raw).text == "½"
