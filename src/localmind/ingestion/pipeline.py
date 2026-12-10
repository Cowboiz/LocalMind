"""Read, parse, and chunk one file from an approved root."""

from .chunker import chunk_document
from .errors import ErrorCode, IngestionError, NoExtractableText, ResourceLimitExceeded
from .models import ErrorInfo, IngestionLimits, IngestionResult, pipeline_fingerprint
from .parsers import parse_docx, parse_pdf, parse_txt
from .path_guard import PathGuard, ValidatedFile, _path_identifiers


def ingest_file(
    guard: PathGuard, directory_id: str, rel_path: str, limits: IngestionLimits
) -> IngestionResult:
    """Ingest once, converting per-file failures into typed results."""
    vf: ValidatedFile | None = None
    fingerprint = None
    source_sha256 = None
    try:
        vf = guard.open_validated(directory_id, rel_path)
        with vf:
            fingerprint = pipeline_fingerprint(vf.file_type, limits)
            if vf.size > limits.max_file_bytes:
                raise ResourceLimitExceeded(
                    ErrorCode.FILE_TOO_LARGE,
                    f"The file exceeds the size limit of {limits.max_file_bytes} bytes.",
                )
            data = vf.read_all()
            source_sha256 = vf.source_sha256

        parser = {"pdf": parse_pdf, "docx": parse_docx, "txt": parse_txt}[vf.file_type]
        document = parser(data, limits)
        if document.source_sha256 != source_sha256 or document.file_type != vf.file_type:
            raise RuntimeError("Parsed document metadata does not match the validated file.")
        chunks = chunk_document(
            document,
            directory_id=directory_id,
            path_key=vf.path_key,
            fingerprint=fingerprint,
            limits=limits,
        )
    except IngestionError as exc:
        if vf is None:
            path_key, path_ref = _path_identifiers(directory_id, rel_path)
        else:
            rel_path, path_key, path_ref = vf.rel_path, vf.path_key, vf.path_ref
        return IngestionResult(
            directory_id=directory_id,
            rel_path=rel_path,
            path_key=path_key,
            path_ref=path_ref,
            status=exc.status,
            file_type=vf.file_type if vf is not None else None,
            size=vf.size if vf is not None else None,
            final_path=vf.final_path if vf is not None else None,
            source_sha256=source_sha256,
            pipeline_fingerprint=fingerprint,
            document=None,
            chunks=(),
            error=ErrorInfo(exc.code, exc.safe_message, exc.retryable),
            warnings=exc.warnings if isinstance(exc, NoExtractableText) else (),
        )

    return IngestionResult(
        directory_id=directory_id,
        rel_path=vf.rel_path,
        path_key=vf.path_key,
        path_ref=vf.path_ref,
        status="parsed",
        file_type=vf.file_type,
        size=vf.size,
        final_path=vf.final_path,
        source_sha256=source_sha256,
        pipeline_fingerprint=fingerprint,
        document=document,
        chunks=chunks,
        error=None,
        warnings=document.warnings,
    )
