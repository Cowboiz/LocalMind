import random
import unicodedata
from dataclasses import replace
from hashlib import sha256
from math import ceil

import pytest

from localmind.ingestion.chunker import _windows, chunk_document
from localmind.ingestion.errors import ErrorCode, ResourceLimitExceeded
from localmind.ingestion.models import (
    BlockKind,
    DocumentChunk,
    FileType,
    IngestionLimits,
    ParsedDocument,
    TextBlock,
)

SOURCE_SHA256 = "ab" * 32
LIMITS = IngestionLimits(chunk_size=200, chunk_overlap=0)


def make_document(
    file_type: FileType, *specs: tuple[str, BlockKind, int | None, int | None]
) -> ParsedDocument:
    texts: list[str] = []
    blocks: list[TextBlock] = []
    start = 0
    for index, (text, kind, page, level) in enumerate(specs):
        end = start + len(text)
        blocks.append(TextBlock(index, kind, page, level, start, end))
        texts.append(text)
        start = end + 2
    return ParsedDocument(
        file_type=file_type,
        source_sha256=SOURCE_SHA256,
        text="\n\n".join(texts),
        blocks=tuple(blocks),
        page_count=max((block.page or 0 for block in blocks), default=0)
        if file_type == "pdf"
        else None,
        empty_pages=(),
        encoding="utf-8" if file_type == "txt" else None,
        parser_version=f"{file_type}-1",
        normalizer_version="norm-1",
        warnings=(),
    )


def _chunks(
    document: ParsedDocument, limits: IngestionLimits = LIMITS
) -> tuple[DocumentChunk, ...]:
    return chunk_document(
        document,
        directory_id="notes",
        path_key=f"sample.{document.file_type}",
        fingerprint="pf1_" + "0" * 24,
        limits=limits,
    )


def test_no_blocks() -> None:
    assert _chunks(make_document("txt")) == ()


@pytest.mark.parametrize(
    ("length", "spans"), [(5, [(0, 5)]), (200, [(0, 200)]), (201, [(0, 200), (200, 201)])]
)
def test_lengths(length: int, spans: list[tuple[int, int]]) -> None:
    chunks = _chunks(make_document("txt", ("x" * length, "text", None, None)))
    assert [(chunk.char_start, chunk.char_end) for chunk in chunks] == spans


def test_multiblock_provenance() -> None:
    document = make_document(
        "docx", ("First", "paragraph", None, None), ("Table", "table", None, None)
    )
    (chunk,) = _chunks(document)
    assert chunk.text == "First\n\nTable"
    assert (chunk.char_start, chunk.char_end) == (0, 12)
    assert (chunk.block_start, chunk.block_end) == (0, 1)
    assert chunk.page_start is chunk.page_end is None
    assert chunk.text_sha256 == sha256(b"First\n\nTable").hexdigest()
    assert chunk.pipeline_version == "docx-1+norm-1+chunk-1:200/0"
    assert chunk.pipeline_fingerprint == "pf1_" + "0" * 24


def test_pdf_consecutive_blocks_grouped_by_page() -> None:
    document = make_document(
        "pdf",
        ("First", "page", 1, 0),
        ("More", "page", 1, 1),
        ("Next", "page", 3, None),
    )
    first, second = _chunks(document)
    assert (first.text, second.text) == ("First\n\nMore", "Next")
    assert (first.char_start, first.char_end, second.char_start, second.char_end) == (0, 11, 13, 17)
    assert (first.block_start, first.block_end, second.block_start, second.block_end) == (
        0,
        1,
        2,
        2,
    )
    assert first.page_start == first.page_end == 1
    assert second.page_start == second.page_end == 3
    assert first.heading_path == second.heading_path == ()
    assert [first.chunk_index, second.chunk_index] == [0, 1]


def test_pdf_requires_page_numbers() -> None:
    document = make_document("pdf", ("First", "page", 1, None), ("Second", "page", None, None))
    with pytest.raises(ValueError, match="page number"):
        _chunks(document)


@pytest.mark.parametrize(
    ("suffix", "untrimmed_end", "trimmed_end"),
    [
        ("\n\nxx\n\nxx\nxx. xx xx", 106, 104),
        ("\nxx\nxx. xx xx", 104, 103),
        (". xx… xx xx", 106, 105),
        (" xx\t xx", 105, 103),
        ("x" * 100 + ". ", 200, 200),
        ("x" * 99 + "; ", 200, 200),  # Sentence whitespace lies outside the window.
    ],
)
def test_boundary_priority(suffix: str, untrimmed_end: int, trimmed_end: int) -> None:
    text = "x" * 100 + suffix + "x" * 201
    assert next(_windows(text, 0, len(text), 200, 0)) == (0, untrimmed_end)
    chunk = _chunks(make_document("txt", (text, "text", None, None)))[0]
    assert (chunk.char_start, chunk.char_end) == (0, trimmed_end)


def test_boundary_search_stays_in_window() -> None:
    text = "x" * 99 + "\n\n" + "x" * 99 + "\n\n" + "x" * 100
    assert next(_windows(text, 0, len(text), 200, 0)) == (0, 101)


@pytest.mark.parametrize(
    ("text", "overlap", "expected"),
    [
        ("x" * 350, 0, [(0, 200), (200, 350)]),
        ("x" * 350, 50, [(0, 200), (150, 350)]),
        ("x" * 159 + " " + "y" * 20 + " " + "z" * 130, 50, [(0, 181), (160, 311)]),
        ("x" * 129 + " " + "y" * 49 + " " + "z" * 99, 50, [(0, 180), (130, 279)]),
    ],
)
def test_overlap_and_word_alignment(
    text: str, overlap: int, expected: list[tuple[int, int]]
) -> None:
    assert list(_windows(text, 0, len(text), 200, overlap)) == expected


def test_whitespace_trim_and_empty_window() -> None:
    document = make_document("txt", (" " * 205 + "\t Hi \u3000", "text", None, None))
    (chunk,) = _chunks(document)
    assert (chunk.text, chunk.char_start, chunk.char_end) == ("Hi", 207, 209)
    assert _chunks(make_document("txt", (" " * 201, "text", None, None))) == ()


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_code_point_offsets(form: str) -> None:
    text = unicodedata.normalize(form, "Tiếng Việt 🙂") * 40
    document = make_document("txt", (text, "text", None, 0))
    chunks = _chunks(document)
    assert chunks[-1].char_end == len(text)
    assert len(text.encode("utf-8")) > len(text)
    for chunk in chunks:
        assert chunk.text == text[chunk.char_start : chunk.char_end]
        assert chunk.heading_path == ()


@pytest.mark.parametrize(
    ("run", "expected_end"),
    [("\u0301" * 32, 168), ("\u0301" * 33, 200), ("\u200d\ufe0f\U000e0100", 197)],
)
def test_hard_cut_joiners(run: str, expected_end: int) -> None:
    text = "x" * (201 - len(run)) + run + "x" * 200
    assert next(_windows(text, 0, len(text), 200, 0)) == (0, expected_end)


def test_chunk_limit_counts_emitted_chunks() -> None:
    document = make_document("txt", ("x" * 201, "text", None, None))
    assert len(_chunks(document, replace(LIMITS, max_chunks_per_document=2))) == 2
    with pytest.raises(ResourceLimitExceeded) as raised:
        _chunks(document, replace(LIMITS, max_chunks_per_document=1))
    assert raised.value.code is ErrorCode.TOO_MANY_CHUNKS
    assert raised.value.__suppress_context__


@pytest.mark.parametrize(("size", "overlap"), [(199, 0), (4001, 0), (200, -1), (200, 51)])
def test_invalid_limits(size: int, overlap: int) -> None:
    with pytest.raises(ValueError, match="chunk size or overlap"):
        _chunks(make_document("txt"), replace(LIMITS, chunk_size=size, chunk_overlap=overlap))


def _heading_document(*specs: tuple[str, int | None]) -> ParsedDocument:
    # Each block fills enough of a 200-character window to end at its separator.
    return make_document(
        "docx",
        *(
            (label.ljust(170, "_"), "paragraph" if level is None else "heading", None, level)
            for label, level in specs
        ),
    )


def test_heading_stack_with_title_and_section_transitions() -> None:
    document = _heading_document(
        ("Old title", 0),
        ("Title", 0),
        ("First", 1),
        ("Skipped", 3),
        ("Second", 2),
        ("Repeat", 3),
        ("Repeat", 3),
        ("Fourth", 4),
        ("Body", None),
        ("New section", 1),
    )
    chunks = _chunks(document)
    assert [chunk.block_start for chunk in chunks] == list(range(10))
    assert [tuple(label.rstrip("_") for label in chunk.heading_path) for chunk in chunks] == [
        ("Old title",),
        ("Title",),
        ("Title", "First"),
        ("Title", "First", "Skipped"),
        ("Title", "First", "Second"),
        ("Title", "Second", "Repeat"),
        ("Title", "Second", "Repeat"),
        ("Title", "Repeat", "Fourth"),
        ("Title", "Repeat", "Fourth"),
        ("Title", "New section"),
    ]


def test_heading_depth_without_title_and_code_point_truncation() -> None:
    label = "🙂" * 119
    document = _heading_document(("One", 1), ("Two", 2), ("Three", 3), (label + " more", 4))
    assert _chunks(document)[-1].heading_path == (
        "Two".ljust(120, "_"),
        "Three".ljust(120, "_"),
        label,
    )


def test_generated_corpus() -> None:
    rng = random.Random(14271)  # noqa: S311 - deterministic synthetic corpus
    file_types: tuple[FileType, ...] = ("pdf", "docx", "txt")
    for case in range(200):
        file_type = file_types[case % len(file_types)]
        specs: list[tuple[str, BlockKind, int | None, int | None]] = []
        for index in range(rng.randint(1, 9)):
            style = rng.randrange(4)
            count = rng.randint(5, 120)
            if style == 0:
                text = " ".join(
                    rng.choices(["Tiếng", "Việt", "đoạn.", "nội", "dung!", "🙂"], k=count)
                )
            elif style == 1:
                text = "x" * (count * 8)
            elif style == 2:
                text = "\n".join(rng.choices(["a", "B", "dòng", "x."], k=count))
            else:
                text = "\n".join(f"{row}\tô\tgiá trị" for row in range(count))
            page = index // 2 + 1 if file_type == "pdf" else None
            kind: BlockKind = "page" if page else "table" if style == 3 else "text"
            specs.append((text, kind, page, None))
        document = make_document(file_type, *specs)
        size = rng.randint(200, 600)
        limits = replace(LIMITS, chunk_size=size, chunk_overlap=rng.randint(0, size // 4))
        chunks = _chunks(document, limits)
        assert chunks == _chunks(document, limits)
        assert len(chunks) <= limits.max_chunks_per_document
        covered = bytearray(len(document.text))
        previous = None
        for index, chunk in enumerate(chunks):
            start, end = chunk.char_start, chunk.char_end
            assert chunk.chunk_index == index
            assert 0 < len(chunk.text) <= size
            assert chunk.text == document.text[start:end] == chunk.text.strip()
            first, last = document.blocks[chunk.block_start], document.blocks[chunk.block_end]
            assert first.char_start <= start < first.char_end
            assert last.char_start < end <= last.char_end
            assert chunk.page_start == chunk.page_end == first.page == last.page
            if previous is not None:
                assert previous.char_start <= start and previous.char_end <= end
                if previous.page_start == chunk.page_start:
                    assert previous.char_end - start <= limits.chunk_overlap
            covered[start:end] = b"\x01" * (end - start)
            previous = chunk
        assert all(
            mark or char.isspace() for mark, char in zip(covered, document.text, strict=True)
        )


@pytest.mark.parametrize(
    "text",
    [
        "a" + "\u0301" * 10_000,
        "x" * 2_000_000,
        " " * 20_000,
        "\n" * 20_000,
        "👩\u200d💻" * 5_000,
        " \t! ; ?  … " * 3_000,
    ],
    ids=["combining", "long-word", "spaces", "newlines", "emoji-zwj", "punctuation"],
)
def test_pathological_windows_have_bounded_iterations(text: str) -> None:
    size, overlap = 200, 50
    bound = ceil(len(text) / (size // 4 - 32)) + 1
    previous_start, end = -1, 0
    for count, (start, end) in enumerate(_windows(text, 0, len(text), size, overlap), 1):
        assert count <= bound
        assert previous_start < start < end <= len(text)
        if end < len(text):
            assert end >= start + size // 2 - 32
        previous_start = start
    assert end == len(text)
