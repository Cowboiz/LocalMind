import base64
import hashlib
import io
import json
import logging
import os
import struct
import subprocess
import sys
import traceback
import unicodedata
import zlib
from dataclasses import replace
from functools import partial
from pathlib import Path

import pypdf
import pytest
from pypdf import _encryption
from pypdf._crypt_providers import crypt_provider
from pypdf.errors import DependencyError, FileNotDecryptedError, PdfReadError
from pypdf.filters import JBIG2Decode

from localmind.ingestion.errors import (
    CorruptDocument,
    EncryptedDocument,
    ErrorCode,
    IngestionError,
    NoExtractableText,
    ResourceLimitExceeded,
)
from localmind.ingestion.models import IngestionLimits
from localmind.ingestion.parsers import PDF_PARSER_VERSION, parse_pdf, pdf

from .builders import PageSpec, build_pdf

LIMITS = IngestionLimits()
SECRET = "synthetic-private-page"  # noqa: S105
LIBRARY_MESSAGE = "synthetic library diagnostic"
VIETNAMESE = "Ti\u1ebfng Vi\u1ec7t"
UNMAPPED = "PDF_UNMAPPED_GLYPHS"
SOURCE = Path(__file__).resolve().parents[3] / "src"


def _assert_safe(error: IngestionError, code: ErrorCode) -> None:
    assert error.code == code
    assert str(error) == repr(error) == str(IngestionError(code))
    assert error.__cause__ is None
    assert error.__context__ is None
    for output in (str(error), repr(error), "".join(traceback.format_exception(error))):
        assert all(private not in output for private in (SECRET, LIBRARY_MESSAGE, "pypdf"))


def _assert_failure(data: bytes, code: ErrorCode, limits: IngestionLimits = LIMITS) -> None:
    error_type = {
        ErrorCode.CORRUPT_DOCUMENT: CorruptDocument,
        ErrorCode.ENCRYPTED: EncryptedDocument,
        ErrorCode.ENCRYPTED_UNSUPPORTED: EncryptedDocument,
        ErrorCode.FILE_TOO_LARGE: ResourceLimitExceeded,
        ErrorCode.TOO_MANY_PAGES: ResourceLimitExceeded,
        ErrorCode.TOO_MUCH_TEXT: ResourceLimitExceeded,
        ErrorCode.NO_TEXT: NoExtractableText,
    }[code]
    with pytest.raises(error_type) as exc:
        parse_pdf(data, limits)
    _assert_safe(exc.value, code)


def test_real_ascii_order_spans_and_determinism() -> None:
    assert Path(pdf.__file__).resolve().is_relative_to(SOURCE)
    first = PageSpec((r"first (escaped) \ line", "second line"))
    data = build_pdf([first, PageSpec(("next page",), flate=True)])
    document = parse_pdf(data, LIMITS)
    assert document == parse_pdf(data, LIMITS)
    assert document.source_sha256 == hashlib.sha256(data).hexdigest()
    assert document.parser_version == PDF_PARSER_VERSION == "pdf-1"
    assert (document.file_type, document.encoding, document.page_count) == ("pdf", None, 2)
    assert document.empty_pages == ()
    assert [(block.index, block.kind, block.page) for block in document.blocks] == [
        (0, "page", 1),
        (1, "page", 2),
    ]
    texts = ["\n".join(first.lines), "next page"]
    assert document.text == "\n\n".join(texts)
    assert [document.text[b.char_start : b.char_end] for b in document.blocks] == texts


def test_real_short_single_page() -> None:
    document = parse_pdf(build_pdf([PageSpec(("OK",))]), LIMITS)
    assert document.text == "OK"
    assert document.page_count == 1


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_real_vietnamese_to_unicode(form: str) -> None:
    text = unicodedata.normalize(form, VIETNAMESE)
    document = parse_pdf(build_pdf([PageSpec((text,), to_unicode=True)]), LIMITS)
    assert document.text == VIETNAMESE


def test_real_empty_and_image_pages_are_omitted() -> None:
    data = build_pdf([PageSpec(("one",)), PageSpec(), PageSpec(image=True), PageSpec(("four",))])
    document = parse_pdf(data, LIMITS)
    assert document.page_count == 4
    assert document.empty_pages == (2, 3)
    assert [block.page for block in document.blocks] == [1, 4]
    assert document.text == "one\n\nfour"
    assert [block.page for block in pdf.parse(data, LIMITS).blocks] == [1, 2, 3, 4]


@pytest.mark.parametrize(
    "pages",
    [
        [PageSpec(), PageSpec()],
        [PageSpec(image=True)],
        [PageSpec(("\ufffd\ufffd",), to_unicode=True)],
    ],
    ids=["empty", "image-only", "replacement-only"],
)
def test_real_no_text(pages: list[PageSpec]) -> None:
    data = build_pdf(pages)
    raw = pdf.parse(data, LIMITS)
    assert raw.empty_pages == tuple(range(1, len(pages) + 1))
    if pages[0].to_unicode:
        assert raw.warnings == (UNMAPPED,)
    with pytest.raises(NoExtractableText) as caught:
        parse_pdf(data, LIMITS)
    _assert_safe(caught.value, ErrorCode.NO_TEXT)
    assert caught.value.warnings == ((UNMAPPED,) if pages[0].to_unicode else ())


@pytest.mark.parametrize(
    ("text", "warnings"),
    [
        ("ABCDEFGHIJKLMNOPQR \ufffd", (UNMAPPED,)),
        ("ABCDEFGHIJKLMNOPQRS \ufffd", ()),
        ("ABCDEFGHIJKLMNOPQR \ue000", (UNMAPPED,)),
    ],
)
def test_real_glyph_warning_threshold(text: str, warnings: tuple[str, ...]) -> None:
    document = parse_pdf(build_pdf([PageSpec((text,), to_unicode=True)]), LIMITS)
    assert document.text == text
    assert document.warnings == warnings


@pytest.mark.parametrize(
    "data",
    [build_pdf([PageSpec((SECRET,))])[:-30], SECRET.encode("ascii"), b""],
    ids=["truncated", "random", "empty"],
)
def test_real_corrupt_input(data: bytes) -> None:
    _assert_failure(data, ErrorCode.CORRUPT_DOCUMENT)


def _spy_on_text(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    original = pypdf.PageObject.extract_text

    def extract(page, *args, **kwargs):
        calls.append(page.indirect_reference.idnum)
        assert kwargs == {"extraction_mode": "plain"}
        return original(page, *args, **kwargs)

    monkeypatch.setattr(pypdf.PageObject, "extract_text", extract)
    return calls


def test_real_page_limit_precedes_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _spy_on_text(monkeypatch)
    page = PageSpec((SECRET,))
    limits = replace(LIMITS, max_pdf_pages=2)
    assert parse_pdf(build_pdf([page, page]), limits).page_count == 2
    assert len(calls) == 2
    calls.clear()
    _assert_failure(build_pdf([page, page, page]), ErrorCode.TOO_MANY_PAGES, limits)
    assert calls == []


def test_real_file_size_limit_precedes_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    data = build_pdf([PageSpec((SECRET,))])
    limits = replace(LIMITS, max_file_bytes=len(data))
    assert parse_pdf(data, limits).text == SECRET

    def unexpected(*args, **kwargs):
        pytest.fail("Oversized input reached the reader")

    monkeypatch.setattr(pypdf.PdfReader, "__init__", unexpected)
    _assert_failure(data + b" ", ErrorCode.FILE_TOO_LARGE, limits)


def test_real_character_limit_and_early_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _spy_on_text(monkeypatch)
    pages = [PageSpec(("  ab  ",)), PageSpec(), PageSpec(("cd",))]
    limits = replace(LIMITS, max_document_chars=6)
    assert parse_pdf(build_pdf(pages), limits).text == "ab\n\ncd"
    expected_calls = calls.copy()
    calls.clear()
    pages[2] = PageSpec(("cde",))
    pages.append(PageSpec((SECRET,)))
    _assert_failure(build_pdf(pages), ErrorCode.TOO_MUCH_TEXT, limits)
    assert calls == expected_calls


@pytest.mark.parametrize("flate_xref", [False, True], ids=["content", "xref"])
def test_real_scoped_flate_limit(monkeypatch: pytest.MonkeyPatch, flate_xref: bool) -> None:
    data = build_pdf([PageSpec((SECRET,), flate=not flate_xref)], flate_xref=flate_xref)
    monkeypatch.setattr(pypdf.filters, "ZLIB_MAX_OUTPUT_LENGTH", 1)
    assert parse_pdf(data, LIMITS).text == SECRET
    monkeypatch.setattr(
        pdf,
        "PDF_PYPDF_CONFIGURATION",
        replace(pdf.PDF_PYPDF_CONFIGURATION, zlib_maximum_output_length=16),
    )
    _assert_failure(data, ErrorCode.CORRUPT_DOCUMENT)


@pytest.mark.parametrize("xref", [False, True], ids=["content", "xref"])
def test_real_missing_brotli_dependency(monkeypatch: pytest.MonkeyPatch, xref: bool) -> None:
    data = build_pdf([PageSpec((SECRET,), flate=not xref)], flate_xref=xref)
    # Leave stream lengths and object offsets intact. The missing dependency is checked
    # before the decoder reads the payload, so the existing bytes are sufficient.
    data = data.replace(b"/Filter /FlateDecode >>", b"/Filter /BrotliDecode>>", 1)
    monkeypatch.setattr(pypdf.filters, "find_spec", lambda _: None)
    pypdf.filters.BrotliDecode._check_brotli_available.cache_clear()
    if xref:
        # The constructor wraps stream decoding failures in PdfReadError.
        with pytest.raises(PdfReadError, match="Trailer cannot be read") as caught:
            pypdf.PdfReader(io.BytesIO(data), strict=False)
        assert isinstance(caught.value.__cause__, DependencyError)
        assert "brotli is required" in str(caught.value.__cause__)
    else:
        reader = pypdf.PdfReader(io.BytesIO(data), strict=False)
        with pytest.raises(DependencyError, match="brotli is required"):
            reader.pages[0].extract_text()
    _assert_failure(data, ErrorCode.CORRUPT_DOCUMENT)


def _encrypted_data(algorithm: str, user: str, owner: str = "owner-synthetic") -> bytes:
    reader = pypdf.PdfReader(io.BytesIO(build_pdf([PageSpec((SECRET,))])))
    writer = pypdf.PdfWriter(clone_from=reader)
    writer.encrypt(user_password=user, owner_password=owner, algorithm=algorithm)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


class _ExplicitEmptyPassword(str):
    def __bool__(self) -> bool:
        # The writer otherwise substitutes the user password for an empty owner password.
        return True


_HAND_BUILT = {
    "v4-rc4-crypt-filter": (
        b"/Filter /Standard /V 4 /R 4 /Length 128 "
        b"/CF << /StdCF << /CFM /V2 /Length 16 >> >> /StmF /StdCF /StrF /StdCF"
    ),
    "non-standard": b"/Filter /Adobe.PubSec /V 2 /R 3 /Length 128",
    "subfilter": b"/Filter /Standard /SubFilter /Synthetic /V 2 /R 3 /Length 128",
    "length-129": b"/Filter /Standard /V 2 /R 3 /Length 129",
    "length-not-byte-aligned": b"/Filter /Standard /V 2 /R 3 /Length 41",
    "boolean-length": b"/Filter /Standard /V 2 /R 3 /Length true",
    "v1-r3": b"/Filter /Standard /V 1 /R 3 /Length 40",
    "malformed-filter": b"/Filter (/Standard) /V 2 /R 3 /Length 128",
    "malformed-v": b"/Filter /Standard /V /Two /R 3 /Length 128",
    "malformed-r": b"/Filter /Standard /V 2 /R (3) /Length 128",
    "real-number-r": b"/Filter /Standard /V 2 /R 3.0 /Length 128",
    "missing-r": b"/Filter /Standard /V 2 /Length 128",
    "missing-v2-length": b"/Filter /Standard /V 2 /R 3",
    "null-v1-length": b"/Filter /Standard /V 1 /R 2 /Length null",
}
_RC4 = ("RC4-40", "RC4-128")
_AES = ("AES-128", "AES-256-R5", "AES-256")
_UNSUPPORTED = ErrorCode.ENCRYPTED_UNSUPPORTED
_EXPECTED_ENCRYPTION = {
    **{f"{algorithm}-empty": "parsed" for algorithm in _RC4},
    **{f"{algorithm}-locked": ErrorCode.ENCRYPTED for algorithm in _RC4},
    "rc4-40-implicit-length": "parsed",
    "owner-password-only": "parsed",
    "empty-owner-password": "parsed",
    **{algorithm: _UNSUPPORTED for algorithm in _AES},
    **dict.fromkeys(_HAND_BUILT, _UNSUPPORTED),
}


@pytest.fixture(scope="module")
def encryption_fixtures() -> dict[str, bytes]:
    fixtures = {}
    for algorithm in (*_RC4, *_AES):
        name = f"{algorithm}-empty" if algorithm in _RC4 else algorithm
        fixtures[name] = _encrypted_data(algorithm, "")
    fixtures.update(
        {f"{algorithm}-locked": _encrypted_data(algorithm, "user-synthetic") for algorithm in _RC4}
    )
    fixtures["owner-password-only"] = _encrypted_data("RC4-128", "")
    fixtures["empty-owner-password"] = _encrypted_data(
        "RC4-128",
        "user-synthetic",
        _ExplicitEmptyPassword(),
    )
    # Keep all cross-reference offsets intact when removing the optional field.
    prefix, suffix = fixtures["RC4-40-empty"].rsplit(b"/Length 40\n", 1)
    fixtures["rc4-40-implicit-length"] = prefix + b" " * len(b"/Length 40\n") + suffix
    for name, entries in _HAND_BUILT.items():
        dictionary = b"<< /P -4 /O <%s> /U <%s> %s >>" % (b"00" * 32, b"00" * 32, entries)
        fixtures[name] = build_pdf([PageSpec((SECRET,))], encrypt=dictionary)
    return fixtures


def _encryption_status(data: bytes) -> str:
    try:
        document = parse_pdf(data, LIMITS)
    except IngestionError as exc:
        return exc.code
    assert document.text == SECRET
    return "parsed"


@pytest.mark.parametrize("name", _EXPECTED_ENCRYPTION)
def test_real_encryption_policy(
    name: str,
    encryption_fixtures: dict[str, bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _spy_on_text(monkeypatch)
    data = encryption_fixtures[name]
    expected = _EXPECTED_ENCRYPTION[name]
    if isinstance(expected, ErrorCode):

        def unexpected(reader):
            pytest.fail("Rejected encryption reached page access")

        monkeypatch.setattr(pypdf.PdfReader, "pages", property(unexpected))
        _assert_failure(data, expected)
        assert calls == []
    else:
        assert _encryption_status(data) == expected
        assert len(calls) == 1


def test_real_upstream_encryption_behavior(encryption_fixtures: dict[str, bytes]) -> None:
    read = partial(pypdf.PdfReader, strict=False)
    with pytest.raises(NotImplementedError, match="only Standard PDF encryption handler"):
        read(io.BytesIO(encryption_fixtures["non-standard"]))
    with pytest.raises(PdfReadError, match="entry of the encryption dictionary"):
        read(io.BytesIO(encryption_fixtures["boolean-length"]))
    reader = read(io.BytesIO(encryption_fixtures["empty-owner-password"]))
    assert reader.decrypt("") == pypdf.PasswordType.OWNER_PASSWORD


@pytest.mark.parametrize(
    "name",
    [*_AES, "v4-rc4-crypt-filter", *(f"{algorithm}-empty" for algorithm in _RC4)],
)
def test_real_encryption_hook_bypass_fails_closed(
    name: str,
    encryption_fixtures: dict[str, bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _spy_on_text(monkeypatch)
    monkeypatch.setattr(
        pdf._PolicyPdfReader, "_handle_encryption", pypdf.PdfReader._handle_encryption
    )

    def unexpected(*args, **kwargs):
        pytest.fail("Encryption hook bypass reached decryption or page access after construction")

    monkeypatch.setattr(pypdf.PdfReader, "decrypt", unexpected)
    monkeypatch.setattr(pypdf.PdfReader, "pages", property(unexpected))
    # Even supported RC4 must fail closed when the hook has left no approval flag.
    _assert_failure(encryption_fixtures[name], _UNSUPPORTED)
    assert calls == []


@pytest.mark.parametrize(
    "replacement",
    [pypdf.generic.NullObject(), pypdf.generic.DictionaryObject()],
    ids=["not-a-dictionary", "unsupported-dictionary"],
)
def test_real_postcheck_revalidates_encryption_dictionary(
    replacement: pypdf.generic.PdfObject,
    encryption_fixtures: dict[str, bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    init = pdf._PolicyPdfReader.__init__
    calls = _spy_on_text(monkeypatch)

    def replace_encryption(reader, *args, **kwargs):
        init(reader, *args, **kwargs)
        assert reader._localmind_encryption_checked is True
        reader.trailer[pypdf.generic.NameObject("/Encrypt")] = replacement

    monkeypatch.setattr(pdf._PolicyPdfReader, "__init__", replace_encryption)
    _assert_failure(encryption_fixtures["RC4-128-empty"], _UNSUPPORTED)
    assert calls == []


def _trap_aes_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def unexpected(name, *args, **kwargs):
        calls.append(name)
        raise AssertionError(LIBRARY_MESSAGE)

    for name in (
        "CryptAES",
        "aes_cbc_decrypt",
        "aes_cbc_encrypt",
        "aes_ecb_decrypt",
        "aes_ecb_encrypt",
    ):
        monkeypatch.setattr(_encryption, name, partial(unexpected, name))
    return calls


@pytest.mark.parametrize("algorithm", _AES)
@pytest.mark.parametrize("user", ["", "user-synthetic"], ids=["empty", "locked"])
def test_real_aes_rejection_precedes_aes_operations(
    algorithm: str,
    user: str,
    encryption_fixtures: dict[str, bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _encrypted_data(algorithm, user) if user else encryption_fixtures[algorithm]
    calls = _trap_aes_calls(monkeypatch)
    _assert_failure(data, _UNSUPPORTED)
    assert calls == []


@pytest.mark.parametrize("algorithm", _RC4)
def test_real_rc4_parses_without_aes_operations(
    algorithm: str,
    encryption_fixtures: dict[str, bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _trap_aes_calls(monkeypatch)
    assert parse_pdf(encryption_fixtures[f"{algorithm}-empty"], LIMITS).text == SECRET
    _assert_failure(encryption_fixtures[f"{algorithm}-locked"], ErrorCode.ENCRYPTED)
    assert calls == []


def test_real_non_standard_handler_rejected_before_library_hook(
    encryption_fixtures: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected(*args, **kwargs):
        pytest.fail("Non-Standard encryption reached the library handler")

    monkeypatch.setattr(pypdf.PdfReader, "_handle_encryption", unexpected)
    _assert_failure(encryption_fixtures["non-standard"], _UNSUPPORTED)


def test_hook_compatibility_accepts_pinned_reader() -> None:
    pdf._check_hook_compatibility(pypdf.PdfReader)


class _MissingEncryptionHook:
    pass


class _WrongEncryptionHookSignature:
    def __init__(self):
        self._handle_encryption()

    def _handle_encryption(self):
        pass


class _UnusedEncryptionHook:
    def __init__(self):
        # self._handle_encryption(None)
        self.initialized = True

    def _handle_encryption(self, password):
        pass


class _UnavailableConstructorSource:
    def _handle_encryption(self, password):
        pass


@pytest.mark.parametrize(
    "reader_cls",
    [
        _MissingEncryptionHook,
        _WrongEncryptionHookSignature,
        _UnusedEncryptionHook,
        _UnavailableConstructorSource,
    ],
)
def test_hook_compatibility_rejects_incompatible_readers(reader_cls: type[object]) -> None:
    with pytest.raises(ImportError, match="^Incompatible PDF reader encryption hook$") as exc:
        pdf._check_hook_compatibility(reader_cls)
    assert exc.value.__cause__ is None
    assert exc.value.__context__ is None


def test_real_encryption_without_aes_provider(encryption_fixtures: dict[str, bytes]) -> None:
    assert crypt_provider[0] == "cryptography"
    parent = {name: _encryption_status(data) for name, data in encryption_fixtures.items()}
    script = """
import sys

class BlockAES:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] in {"cryptography", "Crypto"}:
            raise ImportError(fullname)

sys.meta_path.insert(0, BlockAES())

import base64
import io
import json
import os
from pathlib import Path

sys.path.insert(0, os.environ["PYTHONPATH"])  # -I ignores PYTHONPATH during startup.
from pypdf import PdfReader
from pypdf._crypt_providers import crypt_provider
from pypdf.errors import DependencyError
from localmind.ingestion.errors import IngestionError
from localmind.ingestion.models import IngestionLimits
from localmind.ingestion.parsers import parse_pdf, pdf

assert crypt_provider[0] == "local_crypt_fallback"
assert Path(pdf.__file__).resolve().is_relative_to(Path(os.environ["PYTHONPATH"]))
fixtures = {name: base64.b64decode(data) for name, data in json.load(sys.stdin).items()}
reader = PdfReader(io.BytesIO(fixtures["AES-128"]), strict=False)
try:
    reader.pages[0].extract_text()
except DependencyError:
    pass
else:
    raise AssertionError("The writer encrypted the page content stream with AES")
for name in ("AES-256-R5", "AES-256"):
    try:
        PdfReader(io.BytesIO(fixtures[name]), strict=False)
    except DependencyError:
        pass
    else:
        raise AssertionError(name)

results = {}
for name, data in fixtures.items():
    try:
        results[name] = "parsed" if parse_pdf(data, IngestionLimits()).text else "no_text"
    except IngestionError as exc:
        assert exc.__cause__ is None and exc.__context__ is None
        results[name] = exc.code
print(json.dumps(results))
"""
    process = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-c", script],
        input=json.dumps(
            {
                name: base64.b64encode(data).decode("ascii")
                for name, data in encryption_fixtures.items()
            }
        ),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
        env={**os.environ, "PYTHONPATH": str(SOURCE)},
    )
    assert process.returncode == 0, process.stderr
    assert process.stderr == ""
    assert json.loads(process.stdout) == parent == _EXPECTED_ENCRYPTION


def test_real_configuration_scope_and_process_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    before = pypdf.get_configuration()
    observed = []
    original_init = pypdf.PdfReader.__init__
    original_extract = pypdf.PageObject.extract_text

    def init(reader, *args, **kwargs):
        observed.append(("init", pypdf.get_configuration()))
        return original_init(reader, *args, **kwargs)

    def extract(page, *args, **kwargs):
        observed.append(("extract", pypdf.get_configuration()))
        with pytest.raises(DependencyError):
            JBIG2Decode.decode(b"x")
        return original_extract(page, *args, **kwargs)

    def unexpected(*args, **kwargs):
        pytest.fail("PDF parsing attempted to start a process")

    monkeypatch.setattr(pypdf.PdfReader, "__init__", init)
    monkeypatch.setattr(pypdf.PageObject, "extract_text", extract)
    monkeypatch.setattr(subprocess, "run", unexpected)
    monkeypatch.setattr(subprocess, "Popen", unexpected)
    if hasattr(os, "startfile"):
        monkeypatch.setattr(os, "startfile", unexpected)
    assert parse_pdf(build_pdf([PageSpec(("OK",))]), LIMITS).text == "OK"
    assert pypdf.get_configuration() is before
    _assert_failure(b"", ErrorCode.CORRUPT_DOCUMENT)
    assert pypdf.get_configuration() is before
    assert [stage for stage, _ in observed] == ["init", "extract", "init"]
    for _, config in observed:
        assert config.jbig2dec_binary is None
        assert config.disable_legacy_handling is True


def test_real_no_library_logs(caplog: pytest.LogCaptureFixture, capsys) -> None:
    caplog.set_level(logging.DEBUG)
    data = build_pdf([PageSpec((SECRET,))], startxref_adjustment=1)
    assert parse_pdf(data, LIMITS).text == SECRET
    assert not any(record.name.startswith("pypdf") for record in caplog.records)
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    ("stage", "exception", "code"),
    [
        ("init", DependencyError, ErrorCode.CORRUPT_DOCUMENT),  # F-4: test-module origin
        ("init", NotImplementedError, ErrorCode.CORRUPT_DOCUMENT),
        ("init", pdf._UnsupportedEncryption, _UNSUPPORTED),
        ("extract", DependencyError, ErrorCode.CORRUPT_DOCUMENT),  # F-4: test-module origin
        ("extract", FileNotDecryptedError, ErrorCode.ENCRYPTED),
        ("extract", NotImplementedError, ErrorCode.CORRUPT_DOCUMENT),
        *[
            ("extract", exception, ErrorCode.CORRUPT_DOCUMENT)
            for exception in (
                PdfReadError,
                ValueError,
                KeyError,
                IndexError,
                TypeError,
                AttributeError,
                AssertionError,
                RecursionError,
                zlib.error,
                struct.error,
                OverflowError,
                UnicodeError,
            )
        ],
    ],
)
def test_mocked_error_mapping(
    stage: str,
    exception: type[Exception],
    code: ErrorCode,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args, **kwargs):
        raise exception(LIBRARY_MESSAGE)

    if stage == "init":
        monkeypatch.setattr(pypdf.PdfReader, "__init__", fail)
    else:
        monkeypatch.setattr(pypdf.PageObject, "extract_text", fail)
    _assert_failure(build_pdf([PageSpec((SECRET,))]), code)


@pytest.mark.parametrize("stage", ["init", "extract"])
@pytest.mark.parametrize(
    ("origin", "code"),
    [
        ("pypdf._crypt_providers._fallback", _UNSUPPORTED),
        ("pypdf.filters", ErrorCode.CORRUPT_DOCUMENT),
        ("unknown_pdf_module", ErrorCode.CORRUPT_DOCUMENT),
    ],
)
def test_dependency_error_uses_innermost_origin(
    stage: str, origin: str, code: ErrorCode, monkeypatch: pytest.MonkeyPatch
) -> None:
    namespace = {"__name__": origin, "DependencyError": DependencyError, "message": LIBRARY_MESSAGE}
    exec("def fail():\n    raise DependencyError(message)", namespace)  # noqa: S102

    def call_dependency(*args, **kwargs):
        namespace["fail"]()

    if stage == "init":
        monkeypatch.setattr(pypdf.PdfReader, "__init__", call_dependency)
    else:
        monkeypatch.setattr(pypdf.PageObject, "extract_text", call_dependency)
    _assert_failure(build_pdf([PageSpec((SECRET,))]), code)
