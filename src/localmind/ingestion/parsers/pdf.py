"""Page-based PDF text extraction with scoped pypdf limits."""

import ast
import hashlib
import importlib.util
import inspect
import io
import logging
import struct
import unicodedata
import zlib
from textwrap import dedent

import pypdf
from pypdf.errors import DependencyError, FileNotDecryptedError, PyPdfError
from pypdf.generic import DictionaryObject, NameObject

from ..errors import CorruptDocument, EncryptedDocument, ErrorCode, ResourceLimitExceeded
from ..models import IngestionLimits, ParsedDocument
from ..normalize import RawBlock, RawDocument, normalize_document, normalize_text


def _check_hook_compatibility(reader_cls: type[object]) -> None:
    hook = getattr(reader_cls, "_handle_encryption", None)
    try:
        if callable(hook):
            parameters = inspect.signature(hook).parameters
            if tuple(parameters) == ("self", "password") and all(
                param.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
                for param in parameters.values()
            ):
                constructor = ast.parse(dedent(inspect.getsource(reader_cls.__init__)))
                if any(
                    isinstance(node, ast.Call)
                    and ast.unparse(node.func) == "self._handle_encryption"
                    for node in ast.walk(constructor)
                ):
                    return
    except (OSError, SyntaxError, TypeError, ValueError):
        pass
    raise ImportError("Incompatible PDF reader encryption hook") from None


_check_hook_compatibility(pypdf.PdfReader)
if importlib.util.find_spec("pypdf._crypt_providers") is None:
    raise ImportError("Incompatible PDF crypto provider layout") from None

PDF_PARSER_VERSION = "pdf-1"
PDF_PYPDF_CONFIGURATION = pypdf.Configuration(jbig2dec_binary=None, disable_legacy_handling=True)

_logger = logging.getLogger("pypdf")
_logger.propagate = False
# Descendants inherit this level even when a host attaches a handler directly here.
_logger.setLevel(logging.CRITICAL + 1)
if not any(isinstance(handler, logging.NullHandler) for handler in _logger.handlers):
    _logger.addHandler(logging.NullHandler())


def _supports_encryption(encryption: DictionaryObject) -> bool:
    filter_name = encryption.get("/Filter")
    filter_name = filter_name.get_object() if filter_name is not None else None
    if type(filter_name) is not NameObject or filter_name != "/Standard":
        return False
    if "/SubFilter" in encryption:
        return False

    version, revision, length = (
        entry.get_object() if entry is not None else None
        for entry in (encryption.get("/V"), encryption.get("/R"), encryption.get("/Length"))
    )
    if not isinstance(version, int) or isinstance(version, bool):
        return False
    if not isinstance(revision, int) or isinstance(revision, bool):
        return False
    if version == 1 and revision == 2 and "/Length" not in encryption:
        return True
    if not isinstance(length, int) or isinstance(length, bool):
        return False
    return (version == 1 and revision == 2 and length == 40) or (
        version == 2 and revision == 3 and 40 <= length <= 128 and length % 8 == 0
    )


class _UnsupportedEncryption(Exception):  # noqa: N818
    pass


class _PolicyPdfReader(pypdf.PdfReader):
    def _handle_encryption(self, password: str | bytes | None) -> None:
        # In 7.2.0 the constructor can raise PdfReadError for wrong-typed encryption
        # fields before returning a reader. Classify the parsed trailer at this hook.
        encryption = self.trailer["/Encrypt"].get_object()
        if not isinstance(encryption, DictionaryObject) or not _supports_encryption(encryption):
            raise _UnsupportedEncryption
        self._localmind_encryption_checked = True
        super()._handle_encryption(password)


def _extract(reader: pypdf.PdfReader, limits: IngestionLimits) -> RawDocument:
    if reader.is_encrypted and reader.decrypt("") == pypdf.PasswordType.NOT_DECRYPTED:
        raise EncryptedDocument(ErrorCode.ENCRYPTED) from None

    page_count = len(reader.pages)
    if page_count > limits.max_pdf_pages:
        raise ResourceLimitExceeded(ErrorCode.TOO_MANY_PAGES) from None

    blocks: list[RawBlock] = []
    empty_pages: list[int] = []
    document_chars = visible_chars = unmapped_chars = 0
    for page_number, page in enumerate(reader.pages, 1):
        text = page.extract_text(extraction_mode="plain")
        normalized = normalize_text(text)
        if normalized:
            document_chars += len(normalized) + (2 if document_chars else 0)
            if document_chars > limits.max_document_chars:
                raise ResourceLimitExceeded(ErrorCode.TOO_MUCH_TEXT) from None
        blocks.append(RawBlock("page", page_number, None, text))

        has_text = False
        for char in normalized:
            if char.isspace():
                continue
            visible_chars += 1
            category = unicodedata.category(char)
            if category[0] in "LN":
                has_text = True
            if char == "\ufffd" or category == "Co":
                unmapped_chars += 1
        if not has_text:
            empty_pages.append(page_number)

    warnings = ("PDF_UNMAPPED_GLYPHS",) if unmapped_chars * 100 > 5 * visible_chars else ()
    return RawDocument(
        "pdf",
        tuple(blocks),
        page_count=page_count,
        empty_pages=tuple(empty_pages),
        warnings=warnings,
    )


def parse(data: bytes, limits: IngestionLimits) -> RawDocument:
    """Read one PDF and return its physical page blocks without normalization."""
    if len(data) > limits.max_file_bytes:
        raise ResourceLimitExceeded(ErrorCode.FILE_TOO_LARGE) from None

    try:
        with pypdf.apply_configuration(PDF_PYPDF_CONFIGURATION):
            reader = _PolicyPdfReader(io.BytesIO(data), strict=False)
            # This check runs after any constructor decryption attempts. The hook
            # guards those attempts, while the compatibility and invocation checks
            # make a bypass fail closed before extraction.
            if reader.is_encrypted:
                encryption = reader.trailer["/Encrypt"].get_object()
                if (
                    not isinstance(encryption, DictionaryObject)
                    or not _supports_encryption(encryption)
                    or getattr(reader, "_localmind_encryption_checked", False) is not True
                ):
                    raise _UnsupportedEncryption
            return _extract(reader, limits)
    except _UnsupportedEncryption:
        code = ErrorCode.ENCRYPTED_UNSUPPORTED
    except DependencyError as exc:
        origin = exc.__traceback__
        while origin is not None and origin.tb_next is not None:
            origin = origin.tb_next
        code = ErrorCode.CORRUPT_DOCUMENT
        if origin is not None and origin.tb_frame.f_globals.get("__name__", "").startswith(
            "pypdf._crypt_providers"
        ):
            code = ErrorCode.ENCRYPTED_UNSUPPORTED
        del origin
    except FileNotDecryptedError:
        code = ErrorCode.ENCRYPTED
    except (
        PyPdfError,
        NotImplementedError,
        ValueError,  # Also covers UnicodeError.
        KeyError,
        IndexError,
        TypeError,
        AttributeError,
        AssertionError,
        RecursionError,
        zlib.error,
        struct.error,
        OverflowError,
    ):
        code = ErrorCode.CORRUPT_DOCUMENT

    if code == ErrorCode.CORRUPT_DOCUMENT:
        raise CorruptDocument(code) from None
    raise EncryptedDocument(code) from None


def parse_pdf(data: bytes, limits: IngestionLimits) -> ParsedDocument:
    """Parse and normalize a PDF and hash its original bytes."""
    return normalize_document(
        parse(data, limits),
        source_sha256=hashlib.sha256(data).hexdigest(),
        parser_version=PDF_PARSER_VERSION,
        limits=limits,
    )
