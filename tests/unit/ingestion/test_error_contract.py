import pickle

import pytest

from localmind.ingestion.errors import (
    CorruptDocument,
    EncryptedDocument,
    ErrorCode,
    FileChanged,
    IngestionError,
    IngestionJobError,
    NoExtractableText,
    ParseTimeout,
    PathRejected,
    ResourceLimitExceeded,
    RootRejected,
    UnsupportedFile,
)
from localmind.ingestion.models import IngestionResult


@pytest.mark.parametrize(
    "error",
    [
        IngestionError(ErrorCode.PARSER_CRASHED),
        PathRejected(ErrorCode.OUTSIDE_ROOT),
        UnsupportedFile(ErrorCode.UNSUPPORTED_TYPE),
        ResourceLimitExceeded(ErrorCode.FILE_TOO_LARGE),
        FileChanged(),
        EncryptedDocument(ErrorCode.ENCRYPTED),
        CorruptDocument(ErrorCode.CORRUPT_DOCUMENT),
        NoExtractableText(ErrorCode.NO_TEXT),
        NoExtractableText(
            ErrorCode.NO_TEXT,
            "No visible text.",
            warnings=("PDF_UNMAPPED_GLYPHS", "DOCX_TRACKED_CHANGES", "PDF_UNMAPPED_GLYPHS"),
        ),
        ParseTimeout(ErrorCode.PARSE_TIMEOUT),
    ],
    ids=lambda error: type(error).__name__,
)
def test_ingestion_error_pickle_round_trip(error: IngestionError) -> None:
    restored = pickle.loads(pickle.dumps(error))  # noqa: S301 - trusted test instance
    assert type(restored) is type(error)
    assert restored.args == error.args
    assert restored.code == error.code
    assert restored.safe_message == error.safe_message
    assert restored.retryable == error.retryable
    assert restored.status == error.status
    if isinstance(error, NoExtractableText):
        expected = ("DOCX_TRACKED_CHANGES", "PDF_UNMAPPED_GLYPHS") if error.warnings else ()
        assert restored.warnings == error.warnings == expected


@pytest.mark.parametrize("error_type", [IngestionJobError, RootRejected])
def test_job_error_pickle_round_trip(error_type: type[IngestionJobError]) -> None:
    error = error_type(ErrorCode.ROOT_UNAVAILABLE, "test-directory", "test-check")
    restored = pickle.loads(pickle.dumps(error))  # noqa: S301 - trusted test instance
    assert type(restored) is error_type
    assert restored.args == error.args
    assert vars(restored) == vars(error)


def test_ingestion_result_keeps_existing_constructor_forms() -> None:
    positional = IngestionResult(
        "notes",
        "file.txt",
        "file.txt",
        "ref",
        "no_text",
        "txt",
        0,
        None,
        None,
        None,
        None,
        (),
        None,
    )
    keyword = IngestionResult(
        directory_id="notes",
        rel_path="file.txt",
        path_key="file.txt",
        path_ref="ref",
        status="no_text",
        file_type="txt",
        size=0,
        final_path=None,
        source_sha256=None,
        pipeline_fingerprint=None,
        document=None,
        chunks=(),
        error=None,
    )
    assert positional == keyword
    assert positional.warnings == keyword.warnings == ()
