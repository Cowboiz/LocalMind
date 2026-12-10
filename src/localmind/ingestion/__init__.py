"""Public interfaces for local document ingestion."""

from .discovery import discover
from .errors import (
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
from .models import (
    ApprovedRoot,
    DiscoveredFile,
    DiscoveryReport,
    DocumentChunk,
    ErrorInfo,
    IngestionLimits,
    IngestionResult,
    ParsedDocument,
    ProtectedLocations,
    RootIdentity,
    TextBlock,
    pipeline_fingerprint,
)
from .path_guard import PathGuard, ValidatedFile
from .pipeline import ingest_file

__all__ = [
    "ApprovedRoot",
    "CorruptDocument",
    "DiscoveredFile",
    "DiscoveryReport",
    "DocumentChunk",
    "EncryptedDocument",
    "ErrorCode",
    "ErrorInfo",
    "FileChanged",
    "IngestionError",
    "IngestionJobError",
    "IngestionLimits",
    "IngestionResult",
    "NoExtractableText",
    "ParseTimeout",
    "ParsedDocument",
    "PathGuard",
    "PathRejected",
    "ProtectedLocations",
    "ResourceLimitExceeded",
    "RootIdentity",
    "RootRejected",
    "TextBlock",
    "UnsupportedFile",
    "ValidatedFile",
    "discover",
    "ingest_file",
    "pipeline_fingerprint",
]
