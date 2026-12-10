"""Stable, privacy-safe errors for document ingestion."""

from enum import StrEnum
from typing import ClassVar, Literal


class ErrorCode(StrEnum):
    OUTSIDE_ROOT = "OUTSIDE_ROOT"
    UNC_OR_DEVICE_PATH = "UNC_OR_DEVICE_PATH"
    ALTERNATE_DATA_STREAM = "ALTERNATE_DATA_STREAM"
    RESERVED_NAME = "RESERVED_NAME"
    INVALID_PATH = "INVALID_PATH"
    EXCLUDED_NAME = "EXCLUDED_NAME"
    LINK_OR_REPARSE_POINT = "LINK_OR_REPARSE_POINT"
    HARD_LINK = "HARD_LINK"
    NOT_REGULAR_FILE = "NOT_REGULAR_FILE"
    CLOUD_PLACEHOLDER = "CLOUD_PLACEHOLDER"
    NOT_FOUND = "NOT_FOUND"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    ROOT_REJECTED = "ROOT_REJECTED"
    ROOT_UNAVAILABLE = "ROOT_UNAVAILABLE"
    ROOT_CHANGED = "ROOT_CHANGED"
    UNSUPPORTED_TYPE = "UNSUPPORTED_TYPE"
    LEGACY_OR_ENCRYPTED_OFFICE = "LEGACY_OR_ENCRYPTED_OFFICE"
    BINARY_TEXT_FILE = "BINARY_TEXT_FILE"
    FILE_TOO_LARGE = "FILE_TOO_LARGE"
    TOO_MANY_PAGES = "TOO_MANY_PAGES"
    TOO_MUCH_TEXT = "TOO_MUCH_TEXT"
    TOO_MANY_CHUNKS = "TOO_MANY_CHUNKS"
    ZIP_LIMIT = "ZIP_LIMIT"
    FILE_CHANGED = "FILE_CHANGED"
    ENCRYPTED = "ENCRYPTED"
    ENCRYPTED_UNSUPPORTED = "ENCRYPTED_UNSUPPORTED"
    CORRUPT_DOCUMENT = "CORRUPT_DOCUMENT"
    NO_TEXT = "NO_TEXT"
    PARSE_TIMEOUT = "PARSE_TIMEOUT"
    PARSER_CRASHED = "PARSER_CRASHED"


_MESSAGES = {
    ErrorCode.OUTSIDE_ROOT: "The path does not match the approved location.",
    ErrorCode.UNC_OR_DEVICE_PATH: "Network and device paths are excluded.",
    ErrorCode.ALTERNATE_DATA_STREAM: "Alternate data streams are excluded.",
    ErrorCode.RESERVED_NAME: "The path contains a reserved name.",
    ErrorCode.INVALID_PATH: "The relative path is invalid.",
    ErrorCode.EXCLUDED_NAME: "The path contains an excluded entry.",
    ErrorCode.LINK_OR_REPARSE_POINT: "Links and reparse points are excluded.",
    ErrorCode.HARD_LINK: "The file must have exactly one link.",
    ErrorCode.NOT_REGULAR_FILE: "The path does not identify a regular file.",
    ErrorCode.CLOUD_PLACEHOLDER: "Offline and recall-on-access entries are excluded.",
    ErrorCode.NOT_FOUND: "The file was not found.",
    ErrorCode.PERMISSION_DENIED: "The file could not be accessed.",
    ErrorCode.ROOT_REJECTED: "The approved root failed configuration validation.",
    ErrorCode.ROOT_UNAVAILABLE: "The approved root is unavailable.",
    ErrorCode.ROOT_CHANGED: "The approved root changed.",
    ErrorCode.UNSUPPORTED_TYPE: "The file type is unsupported.",
    ErrorCode.LEGACY_OR_ENCRYPTED_OFFICE: "The Office container is legacy or encrypted.",
    ErrorCode.BINARY_TEXT_FILE: "The text file contains binary data or cannot be decoded.",
    ErrorCode.FILE_TOO_LARGE: "The file exceeds the size limit.",
    ErrorCode.TOO_MANY_PAGES: "The document exceeds the page limit.",
    ErrorCode.TOO_MUCH_TEXT: "The document exceeds the text limit.",
    ErrorCode.TOO_MANY_CHUNKS: "The document exceeds the chunk limit.",
    ErrorCode.ZIP_LIMIT: "The archive exceeds a resource limit.",
    ErrorCode.FILE_CHANGED: "The file changed while it was being validated or read.",
    ErrorCode.ENCRYPTED: "The document requires a password.",
    ErrorCode.ENCRYPTED_UNSUPPORTED: "The document uses unsupported encryption.",
    ErrorCode.CORRUPT_DOCUMENT: "The document could not be parsed.",
    ErrorCode.NO_TEXT: "The document contains no extractable text.",
    ErrorCode.PARSE_TIMEOUT: "The parser exceeded its time limit.",
    ErrorCode.PARSER_CRASHED: "The parser stopped unexpectedly.",
}
_RETRYABLE = frozenset(
    {
        ErrorCode.NOT_FOUND,
        ErrorCode.PERMISSION_DENIED,
        ErrorCode.FILE_CHANGED,
        ErrorCode.PARSE_TIMEOUT,
        ErrorCode.ROOT_UNAVAILABLE,
    }
)


class IngestionError(Exception):
    """A per-file failure. Any supplied message must be a fixed, safe sentence."""

    status: ClassVar[Literal["failed", "no_text"]] = "failed"

    def __init__(self, code: ErrorCode, safe_message: str | None = None) -> None:
        self.code = code
        self.safe_message = _MESSAGES[code] if safe_message is None else safe_message
        self.retryable = code in _RETRYABLE
        super().__init__(code, self.safe_message)

    def __str__(self) -> str:
        return f"{self.code}: {self.safe_message}"

    __repr__ = __str__


# Exception class names are part of the ingestion contract.
class PathRejected(IngestionError):  # noqa: N818
    pass


class UnsupportedFile(IngestionError):  # noqa: N818
    pass


class ResourceLimitExceeded(IngestionError):  # noqa: N818
    pass


class FileChanged(IngestionError):  # noqa: N818
    def __init__(
        self,
        code: ErrorCode = ErrorCode.FILE_CHANGED,
        safe_message: str | None = None,
    ) -> None:
        super().__init__(code, safe_message)


class EncryptedDocument(IngestionError):  # noqa: N818
    pass


class CorruptDocument(IngestionError):  # noqa: N818
    pass


class NoExtractableText(IngestionError):  # noqa: N818
    status = "no_text"

    def __init__(
        self,
        code: ErrorCode,
        safe_message: str | None = None,
        *,
        warnings: tuple[str, ...] = (),
    ) -> None:
        super().__init__(code, safe_message)
        self.warnings = tuple(sorted(set(warnings)))


class ParseTimeout(IngestionError):  # noqa: N818
    pass


class IngestionJobError(Exception):
    """A failure that stops the job and prevents deletion reconciliation."""

    def __init__(self, code: ErrorCode, directory_id: str, check: str | None = None) -> None:
        self.code = code
        self.directory_id = directory_id
        self.retryable = code in _RETRYABLE
        self.safe_message = _MESSAGES[code]
        if check is not None:
            self.safe_message += f" Directory {directory_id}, check {check}."
        super().__init__(code, directory_id, check)

    def __str__(self) -> str:
        return f"{self.code}: {self.safe_message}"

    __repr__ = __str__


class RootRejected(IngestionJobError):  # noqa: N818
    pass
