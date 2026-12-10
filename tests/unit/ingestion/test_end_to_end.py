import stat
import sys
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from unicodedata import normalize

import pytest

from localmind.ingestion import (
    DiscoveredFile,
    DiscoveryReport,
    ErrorCode,
    IngestionLimits,
    IngestionResult,
    PathGuard,
    discover,
    ingest_file,
    pipeline_fingerprint,
)
from tests.unit.ingestion.builders import PageSpec, build_pdf
from tests.unit.ingestion.conftest import DIRECTORY_ID, TEXT
from tests.unit.ingestion.test_path_guard_windows import set_attributes
from tests.unit.ingestion.test_pipeline import DOCX_BODY, _docx_bytes


def _assert_parsed(
    file: DiscoveredFile, result: IngestionResult, data: bytes, limits: IngestionLimits
) -> None:
    document = result.document
    assert document is not None
    assert result.error is None
    assert document.file_type == result.file_type == file.file_type
    source_sha256 = sha256(data).hexdigest()
    fingerprint = pipeline_fingerprint(file.file_type, limits)
    assert result.source_sha256 == document.source_sha256 == source_sha256
    assert result.pipeline_fingerprint == fingerprint
    expected_warnings = ("DOCX_TRACKED_CHANGES",) if file.file_type == "docx" else ()
    assert result.warnings == document.warnings == expected_warnings

    assert result.chunks
    for index, chunk in enumerate(result.chunks):
        start, end = chunk.char_start, chunk.char_end
        assert chunk.chunk_index == index
        assert 0 <= start < end <= len(document.text)
        assert chunk.text == document.text[start:end]
        assert chunk.text_sha256 == sha256(chunk.text.encode("utf-8")).hexdigest()
        assert chunk.pipeline_fingerprint == fingerprint
        fields = (
            "cid-1",
            DIRECTORY_ID,
            normalize("NFC", file.rel_path),
            source_sha256,
            fingerprint,
            str(index),
            str(start),
            str(end),
        )
        serialized = "\x1f".join(fields).encode("utf-8")
        assert chunk.chunk_id == "c_" + sha256(serialized).hexdigest()[:32]


def test_discover_and_ingest_synthetic_root_twice(
    root: Path, guard: PathGuard, caplog: pytest.LogCaptureFixture
) -> None:
    txt_name = normalize("NFD", "Tài liệu.txt")
    pdf_name, docx_name = "synthetic-pages.pdf", "synthetic-outline.docx"
    txt_text = "Tiếng Việt trong tài liệu tổng hợp."
    pdf_pages = ("Synthetic first-page payload", "Synthetic last-page payload")
    corrupt_text = "Synthetic corrupt payload"
    files = {
        pdf_name: build_pdf([PageSpec((pdf_pages[0],)), PageSpec(), PageSpec((pdf_pages[1],))]),
        "synthetic-broken.pdf": corrupt_text.encode(),
        txt_name: txt_text.encode(),
        "synthetic-empty.txt": b"",
        docx_name: _docx_bytes(),
        "synthetic-broken.docx": corrupt_text.encode(),
    }
    expected_outcomes = {
        txt_name: ("parsed", None),
        pdf_name: ("parsed", None),
        docx_name: ("parsed", None),
        "synthetic-empty.txt": ("no_text", ErrorCode.NO_TEXT),
        "synthetic-broken.pdf": ("failed", ErrorCode.CORRUPT_DOCUMENT),
        "synthetic-broken.docx": ("failed", ErrorCode.CORRUPT_DOCUMENT),
    }
    excluded = ["synthetic-unsupported.xyz", ".env.txt", "~$temp.docx"]
    skipped = {"DOT_NAME": 2, "TEMPORARY": 1, "UNSUPPORTED_TYPE": 1}
    hidden = root / "synthetic-hidden.txt"
    if sys.platform == "win32":
        excluded.append(hidden.name)
        skipped["HIDDEN_OR_SYSTEM"] = 1
    for name, data in files.items():
        (root / name).write_bytes(data)
    for name in excluded:
        (root / name).write_bytes(TEXT)
    excluded_dir = root / ".synthetic-subdir"
    excluded_dir.mkdir()
    excluded_child = excluded_dir / "synthetic-nested.txt"
    excluded_child.write_bytes(TEXT)

    limits = replace(guard.limits, chunk_size=200, chunk_overlap=0)
    expected_names = sorted(files, key=lambda name: (normalize("NFC", name), name))

    def discover_and_ingest() -> tuple[DiscoveryReport, tuple[IngestionResult, ...]]:
        report = discover(guard, DIRECTORY_ID)
        assert report.directory_id == DIRECTORY_ID
        assert report.complete is True
        assert report.incomplete_reasons == ()
        assert [file.rel_path for file in report.files] == expected_names
        assert report.skipped == tuple(sorted(skipped.items()))
        assert report.entries_examined == len(files) + len(excluded) + 1
        return report, tuple(
            ingest_file(guard, file.directory_id, file.rel_path, limits) for file in report.files
        )

    try:
        if sys.platform == "win32":
            set_attributes(hidden, stat.FILE_ATTRIBUTE_HIDDEN)
        report, results = discover_and_ingest()
        assert discover_and_ingest() == (report, results)
    finally:
        if sys.platform == "win32":
            set_attributes(hidden, stat.FILE_ATTRIBUTE_NORMAL)

    parsed = {}
    for file, result in zip(report.files, results, strict=True):
        assert result.directory_id == file.directory_id == DIRECTORY_ID
        assert result.rel_path == file.rel_path
        assert result.path_key == file.path_key == normalize("NFC", file.rel_path)
        assert result.path_ref == file.path_ref
        status, code = expected_outcomes[file.rel_path]
        assert result.status == status
        if code is None:
            _assert_parsed(file, result, (root / file.rel_path).read_bytes(), limits)
            parsed[file.file_type] = result
        else:
            assert result.error is not None and result.error.code == code
            assert result.document is None
            assert result.chunks == ()

    txt, pdf, docx = parsed["txt"], parsed["pdf"], parsed["docx"]
    assert txt.document is not None and txt.document.text == txt_text
    assert pdf.document is not None and pdf.document.text == "\n\n".join(pdf_pages)
    assert pdf.document.page_count == 3
    assert pdf.document.empty_pages == (2,)
    assert [block.page for block in pdf.document.blocks] == [1, 3]
    assert docx.document is not None
    assert docx.document.text == f"Title\n\nSection\n\nDetails\n\n{DOCX_BODY}"
    assert [block.heading_level for block in docx.document.blocks] == [0, 1, 2, None]
    for result, expected_metadata in (
        (txt, [(None, None, ())]),
        (pdf, [(1, 1, ()), (3, 3, ())]),
        (docx, [(None, None, ("Title",)), (None, None, ("Title", "Section", "Details"))]),
    ):
        metadata = [
            (chunk.page_start, chunk.page_end, chunk.heading_path) for chunk in result.chunks
        ]
        assert metadata == expected_metadata

    # The autouse private_diagnostics fixture captures DEBUG at the root logger.
    private_values = (
        *files,
        *excluded,
        excluded_dir.name,
        excluded_child.name,
        str(root.parent),
        root.parent.as_posix(),
        txt_text,
        *pdf_pages,
        "Title",
        "Section",
        "Details",
        TEXT.decode(),
        corrupt_text,
    )
    for private in private_values:
        assert private not in caplog.text
        assert ascii(private)[1:-1] not in caplog.text
