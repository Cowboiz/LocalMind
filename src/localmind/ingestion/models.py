"""Immutable ingestion inputs and results."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .errors import ErrorCode

type FileType = Literal["pdf", "docx", "txt"]
type BlockKind = Literal["page", "paragraph", "heading", "table", "text"]


@dataclass(frozen=True, slots=True)
class IngestionLimits:
    max_file_bytes: int = 50 * 1024 * 1024
    max_pdf_pages: int = 2_000
    max_document_chars: int = 5_000_000
    max_chunks_per_document: int = 10_000
    max_docx_entries: int = 2_000
    max_docx_uncompressed_bytes: int = 200 * 1024 * 1024
    max_docx_ratio: int = 100
    max_txt_bytes: int = 20 * 1024 * 1024
    max_discovery_files: int = 20_000
    max_discovery_entries: int = 200_000
    max_discovery_depth: int = 32
    chunk_size: int = 1_000
    chunk_overlap: int = 150


@dataclass(frozen=True, slots=True)
class RootIdentity:
    volume_serial: int
    file_id: int
    drive_type: int
    filesystem: str


@dataclass(frozen=True, slots=True)
class ApprovedRoot:
    directory_id: str
    configured: Path
    canonical: str
    identity: RootIdentity


@dataclass(frozen=True, slots=True)
class ProtectedLocations:
    data_dir: Path
    repository_root: Path | None
    python_prefix: Path


@dataclass(frozen=True, slots=True)
class DiscoveredFile:
    directory_id: str
    rel_path: str
    path_key: str
    path_ref: str
    file_type: FileType
    size: int
    mtime_ns: int


@dataclass(frozen=True, slots=True)
class DiscoveryReport:
    directory_id: str
    complete: bool
    incomplete_reasons: tuple[str, ...]
    files: tuple[DiscoveredFile, ...]
    skipped: tuple[tuple[str, int], ...]
    entries_examined: int


@dataclass(frozen=True, slots=True)
class TextBlock:
    index: int
    kind: BlockKind
    page: int | None
    heading_level: int | None
    char_start: int
    char_end: int


@dataclass(frozen=True, slots=True)
class ParsedDocument:
    file_type: FileType
    source_sha256: str
    text: str
    blocks: tuple[TextBlock, ...]
    page_count: int | None
    empty_pages: tuple[int, ...]
    encoding: str | None
    parser_version: str
    normalizer_version: str
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DocumentChunk:
    chunk_id: str
    chunk_index: int
    text: str
    char_start: int
    char_end: int
    page_start: int | None
    page_end: int | None
    block_start: int
    block_end: int
    heading_path: tuple[str, ...]
    text_sha256: str
    pipeline_fingerprint: str
    pipeline_version: str


@dataclass(frozen=True, slots=True)
class ErrorInfo:
    code: ErrorCode
    safe_message: str
    retryable: bool


@dataclass(frozen=True, slots=True)
class IngestionResult:
    directory_id: str
    rel_path: str
    path_key: str
    path_ref: str
    status: Literal["parsed", "no_text", "failed"]
    file_type: str | None
    size: int | None
    final_path: str | None
    source_sha256: str | None
    pipeline_fingerprint: str | None
    document: ParsedDocument | None
    chunks: tuple[DocumentChunk, ...]
    error: ErrorInfo | None
    warnings: tuple[str, ...] = ()


def pipeline_fingerprint(file_type: FileType, limits: IngestionLimits) -> str:  # pragma: no cover
    raise NotImplementedError
