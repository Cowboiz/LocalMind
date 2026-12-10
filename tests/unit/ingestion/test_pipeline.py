import io
import pickle
import re
import sys
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Literal
from unicodedata import normalize
from unittest.mock import Mock

import pytest
from docx import Document
from docx.oxml import OxmlElement
from pypdf import PdfReader, PdfWriter

from localmind.ingestion import (
    ErrorCode,
    ErrorInfo,
    FileChanged,
    IngestionError,
    IngestionLimits,
    IngestionResult,
    ParseTimeout,
    PathGuard,
    ProtectedLocations,
    RootRejected,
    ValidatedFile,
    ingest_file,
    pipeline,
    pipeline_fingerprint,
)
from localmind.ingestion.models import FileType, ParsedDocument
from tests.unit.ingestion.builders import PageSpec, build_pdf
from tests.unit.ingestion.conftest import DIRECTORY_ID, TEXT, assert_safe

LIMITS = IngestionLimits()
PRIVATE_NAME = "private-sensitive"
DOCX_BODY = " ".join([TEXT.decode()] * 12)


def _assert_private_diagnostics(
    caplog: pytest.LogCaptureFixture, root: Path, name: str, error: ErrorInfo | None
) -> None:
    diagnostics = caplog.text + str(error) + repr(error)
    for private in (TEXT.decode(), name, ascii(name)[1:-1], str(root), root.as_posix()):
        assert private not in diagnostics


def _assert_identity(result: IngestionResult, name: str) -> None:
    expected_key = normalize("NFC", name)
    payload = "\x1f".join((DIRECTORY_ID, expected_key)).encode("utf-8", "surrogatepass")
    assert result.directory_id == DIRECTORY_ID
    assert result.rel_path == name
    assert result.path_key == expected_key
    assert result.path_ref == "p_" + sha256(payload).hexdigest()[:16]


def _assert_validated(
    result: IngestionResult,
    path: Path,
    data: bytes,
    file_type: FileType,
    limits: IngestionLimits,
    *,
    was_read: bool = True,
) -> None:
    assert result.file_type == file_type
    assert result.size == len(data)
    assert result.final_path == str(path.resolve(strict=True))
    assert result.source_sha256 == (sha256(data).hexdigest() if was_read else None)
    assert result.pipeline_fingerprint == pipeline_fingerprint(file_type, limits)


def _assert_failure(
    result: IngestionResult,
    code: ErrorCode,
    *,
    status: Literal["failed", "no_text"] = "failed",
    retryable: bool = False,
    warnings: tuple[str, ...] = (),
    message: str | None = None,
) -> None:
    assert result.status == status
    assert result.error == ErrorInfo(code, message or IngestionError(code).safe_message, retryable)
    assert result.document is None
    assert result.chunks == ()
    assert result.warnings == warnings


def _assert_pickle_round_trip(result: IngestionResult) -> None:
    assert pickle.loads(pickle.dumps(result)) == result  # noqa: S301 (trusted in-process data)


def _docx_bytes(*, header_only: bool = False) -> bytes:
    document = Document()
    if header_only:
        document.sections[0].header.paragraphs[0].text = TEXT.decode()
    else:
        document.add_paragraph("Title", style="Title")
        document.add_heading("Section", level=1)
        document.add_heading("Details", level=2)
        paragraph = document.add_paragraph()
        inserted = OxmlElement("w:ins")
        inserted.append(paragraph.add_run(DOCX_BODY)._r)
        paragraph._p.append(inserted)
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


def _failure_bytes(case: str) -> bytes:
    if case == "locked-pdf":
        reader = PdfReader(io.BytesIO(build_pdf([PageSpec((TEXT.decode(),))])))
        writer = PdfWriter(clone_from=reader)
        writer.encrypt("user-synthetic", algorithm="RC4-128")
        output = io.BytesIO()
        writer.write(output)
        return output.getvalue()
    if case == "aes-pdf":
        # The policy rejects this dictionary before decrypting any streams.
        return build_pdf(
            [PageSpec((TEXT.decode(),))],
            encrypt=(
                b"/Filter /Standard /V 4 /R 4 /Length 128 "
                b"/CF << /StdCF << /CFM /AESV2 /Length 16 >> >> /StmF /StdCF /StrF /StdCF"
            ),
        )
    if case == "header-only":
        return _docx_bytes(header_only=True)
    if case == "blank":
        return b"  \r\n\t"
    if case == "chunk-limit":
        return (TEXT + b" ") * 50
    return TEXT


class TestRealPipeline:
    @pytest.mark.parametrize("file_type", ["txt", "pdf", "docx"])
    def test_parse_and_chunk(
        self, root: Path, guard: PathGuard, caplog: pytest.LogCaptureFixture, file_type: FileType
    ) -> None:
        name = f"{PRIVATE_NAME}.{file_type}"
        if file_type == "txt":
            name = normalize("NFD", f"{PRIVATE_NAME}-ghi chú.txt")
        limits = replace(LIMITS, chunk_size=200, chunk_overlap=0)
        secret = TEXT.decode()
        if file_type == "pdf":
            data = build_pdf([PageSpec((secret,)), PageSpec(), PageSpec(("Tiếng Việt",), True)])
            expected_text = f"{secret}\n\nTiếng Việt"
            blocks = [("page", 1, None), ("page", 3, None)]
            chunk_metadata = [(1, 1, 0, 0, ()), (3, 3, 1, 1, ())]
            warnings = ()
        elif file_type == "docx":
            data = _docx_bytes()
            expected_text = f"Title\n\nSection\n\nDetails\n\n{DOCX_BODY}"
            blocks = [
                ("heading", None, 0),
                ("heading", None, 1),
                ("heading", None, 2),
                ("paragraph", None, None),
            ]
            chunk_metadata = [
                (None, None, 0, 3, ("Title",)),
                (None, None, 3, 3, ("Title", "Section", "Details")),
            ]
            warnings = ("DOCX_TRACKED_CHANGES",)
        else:
            expected_text = f"{secret}\n\nTiếng Việt"
            data = normalize("NFD", expected_text.replace("\n", "\r\n")).encode("utf-8")
            blocks = [("text", None, None), ("text", None, None)]
            chunk_metadata = [(None, None, 0, 1, ())]
            warnings = ()
        path = root / name
        path.write_bytes(data)

        result = ingest_file(guard, DIRECTORY_ID, name, limits)

        assert result.status == "parsed"
        assert result.error is None
        _assert_identity(result, name)
        _assert_validated(result, path, data, file_type, limits)
        document = result.document
        assert document is not None
        assert document.file_type == file_type
        assert document.text == expected_text
        assert document.source_sha256 == result.source_sha256
        assert [(b.kind, b.page, b.heading_level) for b in document.blocks] == blocks
        assert document.page_count == (3 if file_type == "pdf" else None)
        assert document.empty_pages == ((2,) if file_type == "pdf" else ())
        assert result.warnings == document.warnings == warnings
        assert [
            (c.page_start, c.page_end, c.block_start, c.block_end, c.heading_path)
            for c in result.chunks
        ] == chunk_metadata
        for chunk in result.chunks:
            assert chunk.pipeline_fingerprint == result.pipeline_fingerprint
            assert chunk.text == document.text[chunk.char_start : chunk.char_end]
            assert chunk.text_sha256 == sha256(chunk.text.encode("utf-8")).hexdigest()
        first = result.chunks[0]
        fields = (
            "cid-1",
            DIRECTORY_ID,
            normalize("NFC", name),
            document.source_sha256,
            pipeline_fingerprint(file_type, limits),
            str(first.chunk_index),
            str(first.char_start),
            str(first.char_end),
        )
        assert first.chunk_id == "c_" + sha256("\x1f".join(fields).encode("utf-8")).hexdigest()[:32]
        _assert_pickle_round_trip(result)
        _assert_private_diagnostics(caplog, root, name, result.error)

    def test_stable_identity_across_spellings_and_changes(
        self, root: Path, protected: ProtectedLocations, guard: PathGuard
    ) -> None:
        other_root = root.with_name("other-approved")
        other_root.mkdir()
        other_guard = PathGuard({DIRECTORY_ID: other_root}, protected, LIMITS)
        nfc = "ghi chú.txt"
        nfd = normalize("NFD", nfc)
        path = root / nfc
        path.write_bytes(TEXT)
        (other_root / nfd).write_bytes(TEXT)

        original = ingest_file(guard, DIRECTORY_ID, nfc, LIMITS)
        decomposed = ingest_file(other_guard, DIRECTORY_ID, nfd, LIMITS)
        assert original == ingest_file(guard, DIRECTORY_ID, nfc, LIMITS)
        assert original.status == decomposed.status == "parsed"
        assert original.rel_path == nfc
        assert decomposed.rel_path == nfd != nfc
        assert original.path_key == decomposed.path_key == nfc
        assert original.path_ref == decomposed.path_ref
        assert original.chunks == decomposed.chunks

        rechunked = ingest_file(guard, DIRECTORY_ID, nfc, replace(LIMITS, chunk_size=1_200))
        path.write_bytes(TEXT + b" updated")
        updated = ingest_file(guard, DIRECTORY_ID, nfc, LIMITS)
        assert updated.status == rechunked.status == "parsed"
        assert updated.source_sha256 != original.source_sha256 == rechunked.source_sha256
        assert updated.pipeline_fingerprint == original.pipeline_fingerprint
        assert rechunked.pipeline_fingerprint != original.pipeline_fingerprint
        assert len({r.chunks[0].chunk_id for r in (original, rechunked, updated)}) == 3

    @pytest.mark.parametrize(
        ("name", "code", "retryable"),
        [
            (f"../{PRIVATE_NAME}.txt", ErrorCode.OUTSIDE_ROOT, False),
            (f"{PRIVATE_NAME}.txt", ErrorCode.NOT_FOUND, True),
            (f"{PRIVATE_NAME}.exe", ErrorCode.UNSUPPORTED_TYPE, False),
            ("a/\ud800.txt", ErrorCode.INVALID_PATH, False),
            ("a/\udc80.txt", ErrorCode.INVALID_PATH, False),
        ],
        ids=["outside-root", "not-found", "unsupported", "high-surrogate", "low-surrogate"],
    )
    def test_failure_before_validated_file(
        self,
        root: Path,
        guard: PathGuard,
        caplog: pytest.LogCaptureFixture,
        name: str,
        code: ErrorCode,
        retryable: bool,
    ) -> None:
        if code == ErrorCode.UNSUPPORTED_TYPE:
            (root / name).write_bytes(TEXT)
        result = ingest_file(guard, DIRECTORY_ID, name, LIMITS)

        _assert_failure(result, code, retryable=retryable)
        _assert_identity(result, name)
        assert result.file_type is result.size is result.final_path is None
        assert result.source_sha256 is result.pipeline_fingerprint is None
        if code == ErrorCode.INVALID_PATH:
            assert re.fullmatch(r"p_[0-9a-f]{16}", result.path_ref)
            assert result == ingest_file(guard, DIRECTORY_ID, name, LIMITS)
        _assert_pickle_round_trip(result)
        _assert_private_diagnostics(caplog, root, name, result.error)

    @pytest.mark.parametrize("guard_limit", [True, False], ids=["guard-limit", "per-call-limit"])
    def test_file_byte_limits(
        self,
        root: Path,
        protected: ProtectedLocations,
        caplog: pytest.LogCaptureFixture,
        guard_limit: bool,
    ) -> None:
        name = f"{PRIVATE_NAME}.txt"
        path = root / name
        path.write_bytes(TEXT)
        smaller = replace(LIMITS, max_file_bytes=2)
        guard = PathGuard({DIRECTORY_ID: root}, protected, smaller if guard_limit else LIMITS)
        result = ingest_file(guard, DIRECTORY_ID, name, LIMITS if guard_limit else smaller)

        _assert_failure(
            result, ErrorCode.FILE_TOO_LARGE, message="The file exceeds the size limit of 2 bytes."
        )
        _assert_identity(result, name)
        if guard_limit:
            assert result.file_type is result.size is result.final_path is None
            assert result.source_sha256 is result.pipeline_fingerprint is None
        else:
            _assert_validated(result, path, TEXT, "txt", smaller, was_read=False)
        _assert_private_diagnostics(caplog, root, name, result.error)

    @pytest.mark.parametrize(
        ("case", "file_type", "code", "warnings", "limits"),
        [
            ("corrupt-pdf", "pdf", ErrorCode.CORRUPT_DOCUMENT, (), LIMITS),
            ("corrupt-docx", "docx", ErrorCode.CORRUPT_DOCUMENT, (), LIMITS),
            ("locked-pdf", "pdf", ErrorCode.ENCRYPTED, (), LIMITS),
            ("aes-pdf", "pdf", ErrorCode.ENCRYPTED_UNSUPPORTED, (), LIMITS),
            ("blank", "txt", ErrorCode.NO_TEXT, (), LIMITS),
            ("header-only", "docx", ErrorCode.NO_TEXT, ("DOCX_HEADER_FOOTER_OMITTED",), LIMITS),
            (
                "text-limit",
                "txt",
                ErrorCode.TOO_MUCH_TEXT,
                (),
                replace(LIMITS, max_document_chars=2),
            ),
            (
                "chunk-limit",
                "txt",
                ErrorCode.TOO_MANY_CHUNKS,
                (),
                replace(LIMITS, max_chunks_per_document=1),
            ),
        ],
        ids=[
            "corrupt-pdf",
            "corrupt-docx",
            "locked-pdf",
            "aes-pdf",
            "blank",
            "header-only",
            "text-limit",
            "chunk-limit",
        ],
    )
    def test_failure_after_read(
        self,
        root: Path,
        guard: PathGuard,
        caplog: pytest.LogCaptureFixture,
        case: str,
        file_type: FileType,
        code: ErrorCode,
        warnings: tuple[str, ...],
        limits: IngestionLimits,
    ) -> None:
        name = f"{PRIVATE_NAME}.{file_type}"
        path = root / name
        data = _failure_bytes(case)
        path.write_bytes(data)

        result = ingest_file(guard, DIRECTORY_ID, name, limits)

        status = "no_text" if code == ErrorCode.NO_TEXT else "failed"
        _assert_failure(result, code, status=status, warnings=warnings)
        _assert_identity(result, name)
        _assert_validated(result, path, data, file_type, limits)
        _assert_pickle_round_trip(result)
        _assert_private_diagnostics(caplog, root, name, result.error)

    def test_pdf_replacement_only_preserves_no_text_warning(
        self, root: Path, guard: PathGuard, caplog: pytest.LogCaptureFixture
    ) -> None:
        name = f"{PRIVATE_NAME}.pdf"
        path = root / name
        data = build_pdf([PageSpec(("\ufffd\ufffd",), to_unicode=True)])
        path.write_bytes(data)

        result = ingest_file(guard, DIRECTORY_ID, name, LIMITS)

        _assert_failure(
            result, ErrorCode.NO_TEXT, status="no_text", warnings=("PDF_UNMAPPED_GLYPHS",)
        )
        _assert_validated(result, path, data, "pdf", LIMITS)
        _assert_private_diagnostics(caplog, root, name, result.error)
        diagnostics = f"{result.warnings!r} {result.error!r} {caplog.text}"
        assert "\ufffd" not in diagnostics
        assert r"\ufffd" not in diagnostics.lower()

    @pytest.mark.parametrize(
        "outcome", ["parsed", "corrupt-pdf", "per-call-limit", "unexpected-parser-error"]
    )
    def test_real_handle_closes_on_pipeline_exit(
        self, root: Path, guard: PathGuard, monkeypatch: pytest.MonkeyPatch, outcome: str
    ) -> None:
        suffix = ".pdf" if outcome == "corrupt-pdf" else ".txt"
        path = root / f"{PRIVATE_NAME}{suffix}"
        path.write_bytes(TEXT)
        limits = replace(LIMITS, max_file_bytes=2) if outcome == "per-call-limit" else LIMITS
        real_open = guard.open_validated
        opened: list[ValidatedFile] = []

        def record_open(directory_id: str, rel_path: str) -> ValidatedFile:
            validated = real_open(directory_id, rel_path)
            assert validated._fd is not None
            opened.append(validated)
            return validated

        monkeypatch.setattr(guard, "open_validated", record_open)

        if outcome == "unexpected-parser-error":
            unexpected = RuntimeError("Unexpected synthetic parser failure")

            def fail_parser(data: bytes, call_limits: IngestionLimits) -> ParsedDocument:
                assert data == TEXT
                assert call_limits == limits
                assert len(opened) == 1 and opened[0]._fd is None
                raise unexpected

            monkeypatch.setattr(pipeline, "parse_txt", fail_parser)
            with pytest.raises(RuntimeError) as caught:
                ingest_file(guard, DIRECTORY_ID, path.name, limits)
            assert caught.value is unexpected
            assert_safe(caught.value, path.name, str(root))
        else:
            result = ingest_file(guard, DIRECTORY_ID, path.name, limits)
            if outcome == "corrupt-pdf":
                _assert_failure(result, ErrorCode.CORRUPT_DOCUMENT)
            elif outcome == "per-call-limit":
                _assert_failure(
                    result,
                    ErrorCode.FILE_TOO_LARGE,
                    message="The file exceeds the size limit of 2 bytes.",
                )
            else:
                assert result.status == "parsed"
                assert result.error is None

        assert len(opened) == 1
        assert opened[0]._fd is None
        if sys.platform == "win32":
            # Rename success supports the closure check but is not proof under every sharing mode.
            moved = path.rename(path.with_stem("renamed"))
            moved.unlink()
            assert not path.exists()
            assert not moved.exists()

    def test_missing_root_propagates(
        self, root: Path, guard: PathGuard, caplog: pytest.LogCaptureFixture
    ) -> None:
        root.rename(root.with_name("moved-approved"))
        name = f"{PRIVATE_NAME}.txt"
        with pytest.raises(RootRejected) as caught:
            ingest_file(guard, DIRECTORY_ID, name, LIMITS)
        assert caught.value.code == ErrorCode.ROOT_UNAVAILABLE
        assert_safe(caught.value, name, str(root))
        _assert_private_diagnostics(caplog, root, name, None)


class TestMockedPipeline:
    @pytest.mark.parametrize(
        "outcome",
        [
            "parsed",
            "read-changed",
            "call-limit",
            "parser-error",
            "timeout",
            "unexpected",
            "hash",
            "file-type",
        ],
    )
    def test_handle_lifetime_and_error_boundary(
        self,
        root: Path,
        guard: PathGuard,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        outcome: str,
    ) -> None:
        name = normalize("NFD", f"{PRIVATE_NAME}-ghi chú.txt")
        path = root / name
        path.write_bytes(TEXT)
        limits = replace(LIMITS, max_file_bytes=2) if outcome == "call-limit" else LIMITS
        real_open = guard.open_validated
        real_read = ValidatedFile.read_all
        real_close = ValidatedFile.close
        real_parser = pipeline.parse_txt
        unexpected = RuntimeError("Unexpected synthetic parser failure")
        parser_error = IngestionError(ErrorCode.CORRUPT_DOCUMENT)
        timeout = ParseTimeout(ErrorCode.PARSE_TIMEOUT)
        opened: list[ValidatedFile] = []

        def open_file(directory_id: str, rel_path: str) -> ValidatedFile:
            vf = real_open(directory_id, rel_path)
            opened.append(vf)
            return vf

        def read_file(vf: ValidatedFile) -> bytes:
            if outcome == "read-changed":
                raise FileChanged()
            return real_read(vf)

        def parse(data: bytes, call_limits: IngestionLimits) -> ParsedDocument:
            close_spy.assert_called_once_with(opened[0])
            if outcome == "parser-error":
                raise parser_error
            if outcome == "timeout":
                raise timeout
            if outcome == "unexpected":
                raise unexpected
            document = real_parser(data, call_limits)
            if outcome == "hash":
                return replace(document, source_sha256="0" * 64)
            if outcome == "file-type":
                return replace(document, file_type="pdf")
            return document

        open_spy = Mock(side_effect=open_file)
        read_spy = Mock(side_effect=read_file)
        close_spy = Mock(side_effect=real_close)
        parser_spy = Mock(side_effect=parse)
        monkeypatch.setattr(guard, "open_validated", open_spy)
        monkeypatch.setattr(ValidatedFile, "read_all", lambda vf: read_spy(vf))
        monkeypatch.setattr(ValidatedFile, "close", lambda vf: close_spy(vf))
        monkeypatch.setattr(pipeline, "parse_txt", parser_spy)

        error = None
        if outcome in {"unexpected", "hash", "file-type"}:
            with pytest.raises(RuntimeError) as caught:
                ingest_file(guard, DIRECTORY_ID, name, limits)
            if outcome == "unexpected":
                assert caught.value is unexpected
            else:
                assert (
                    str(caught.value)
                    == "Parsed document metadata does not match the validated file."
                )
            assert_safe(caught.value, name, str(root))
        else:
            result = ingest_file(guard, DIRECTORY_ID, name, limits)
            error = result.error
            _assert_identity(result, name)
            _assert_validated(
                result,
                path,
                TEXT,
                "txt",
                limits,
                was_read=outcome not in {"read-changed", "call-limit"},
            )
            if outcome == "read-changed":
                _assert_failure(result, ErrorCode.FILE_CHANGED, retryable=True)
            elif outcome == "call-limit":
                _assert_failure(
                    result,
                    ErrorCode.FILE_TOO_LARGE,
                    message="The file exceeds the size limit of 2 bytes.",
                )
            elif outcome == "parser-error":
                _assert_failure(result, ErrorCode.CORRUPT_DOCUMENT)
                assert_safe(parser_error, name, str(root))
            elif outcome == "timeout":
                _assert_failure(result, ErrorCode.PARSE_TIMEOUT, retryable=True)
                assert_safe(timeout, name, str(root))
            else:
                assert result.status == "parsed"
                assert result.error is None

        open_spy.assert_called_once_with(DIRECTORY_ID, name)
        close_spy.assert_called_once_with(opened[0])
        if outcome == "call-limit":
            read_spy.assert_not_called()
        else:
            read_spy.assert_called_once_with(opened[0])
        if outcome in {"read-changed", "call-limit"}:
            parser_spy.assert_not_called()
        else:
            parser_spy.assert_called_once_with(TEXT, limits)
        if sys.platform == "win32":
            path.rename(root / "renamed.txt")
        _assert_private_diagnostics(caplog, root, name, error)
