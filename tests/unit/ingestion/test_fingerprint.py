import json
import subprocess
import sys
import unicodedata
from dataclasses import replace
from hashlib import sha256
from importlib.metadata import PackageNotFoundError
from pathlib import Path

import pytest

from localmind.ingestion import chunker, models, parsers
from localmind.ingestion.chunker import chunk_document, chunk_id
from localmind.ingestion.models import (
    DocumentChunk,
    FileType,
    IngestionLimits,
    ParsedDocument,
    pipeline_fingerprint,
    pipeline_version,
)
from localmind.ingestion.parsers import pdf

from .test_chunker import SOURCE_SHA256, make_document

LIMITS = IngestionLimits()
FILE_TYPES: tuple[FileType, ...] = ("pdf", "docx", "txt")
DISTRIBUTIONS = {"pypdf": "7.2.0", "python-docx": "1.2.0", "lxml": "6.2.1"}
DOCUMENTS = {
    "pdf": make_document("pdf", ("Page one", "page", 1, None), ("Page two", "page", 2, None)),
    "docx": make_document(
        "docx",
        ("Manual", "heading", None, 0),
        ("Setup", "heading", None, 1),
        ("Checklist", "heading", None, 2),
        ("Ready.", "paragraph", None, None),
    ),
    "txt": make_document("txt", ("Notes: Tiếng Việt 🙂", "text", None, None)),
}
SOURCE = Path(__file__).resolve().parents[3] / "src"

# Computed from the documented JSON and UTF-8 field serialization with standalone hashlib.
GOLDEN_FINGERPRINTS = {
    "pdf": "pf1_eee7b334d2c2e2a9a492e518",
    "docx": "pf1_4cc4751f67cf449586b30009",
    "txt": "pf1_7d59de2e6fb588b474f06909",
}
GOLDEN_CHUNKS = {
    "pdf": (
        (
            "c_f885edb4174425aeae954296c3a54b9b",
            "28e0625eda76aa6207504a2ca9fef59461ca0037e3b08440d0602464c08c9aea",
        ),
        (
            "c_ddc64d608f53a0860747f93555cf92f4",
            "6dfe19d4a65c3301a7016a2ffcff68f700d3e727437917edb7dd3ec5ae8706b3",
        ),
    ),
    "docx": (
        (
            "c_4c01ddec8ecb43af74007bc196c14eb9",
            "3a080f9fe88d892a9f4b2c980f7466ec227e7d692375f2174fb482ace040f60e",
        ),
    ),
    "txt": (
        (
            "c_5d88fd0f8580d6fed1b565360e165d05",
            "64a5dc336e34f8728e062a7413572a402d9c9bec414204b327959b0c0a81c1f8",
        ),
    ),
}


@pytest.fixture
def pinned_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "_distribution_version", DISTRIBUTIONS.__getitem__)
    monkeypatch.setattr(models, "_libxml2_version", lambda: "2.11.9")
    monkeypatch.setattr(models, "_unicode_version", lambda: "15.1.0")


def _chunks(
    document: ParsedDocument, fingerprint: str, limits: IngestionLimits = LIMITS
) -> tuple[DocumentChunk, ...]:
    return chunk_document(
        document,
        directory_id="notes",
        path_key=f"Tài liệu/sample.{document.file_type}",
        fingerprint=fingerprint,
        limits=limits,
    )


@pytest.mark.usefixtures("pinned_versions")
@pytest.mark.parametrize("file_type", FILE_TYPES)
def test_golden_fingerprint_and_chunks(file_type: FileType) -> None:
    fingerprint = pipeline_fingerprint(file_type, LIMITS)
    assert fingerprint == GOLDEN_FINGERPRINTS[file_type]
    chunks = _chunks(DOCUMENTS[file_type], GOLDEN_FINGERPRINTS[file_type])
    assert len(chunks) == {"pdf": 2, "docx": 1, "txt": 1}[file_type]
    assert (
        tuple((chunk.chunk_id, chunk.text_sha256) for chunk in chunks) == GOLDEN_CHUNKS[file_type]
    )
    assert all(
        chunk.pipeline_version
        == pipeline_version(file_type, LIMITS)
        == f"{file_type}-1+norm-1+chunk-1:1000/150"
        for chunk in chunks
    )


@pytest.mark.usefixtures("pinned_versions")
def test_handwritten_canonical_fingerprint() -> None:
    canonical = (
        '{"chunk_id_scheme":"cid-1","chunk_overlap":150,"chunk_size":1000,"chunker":"chunk-1",'
        '"libs":{"pypdf":"7.2.0"},"normalizer":"norm-1","options":'
        '{"encryption_policy":"rc4-standard-v1v2","extraction_mode":"plain","pypdf_config":'
        '{"disable_legacy_handling":true,"jbig2dec_binary":null}},"parser":"pdf-1","unicode":"15.1.0"}'
    )
    expected = "pf1_" + sha256(canonical.encode("ascii")).hexdigest()[:24]
    assert pipeline_fingerprint("pdf", LIMITS) == expected


def test_independent_chunk_id_serialization() -> None:
    fingerprint = GOLDEN_FINGERPRINTS["pdf"]
    _, second = _chunks(DOCUMENTS["pdf"], fingerprint)
    payload = (
        f"cid-1\x1fnotes\x1fTài liệu/sample.pdf\x1f{SOURCE_SHA256}"
        f"\x1f{fingerprint}\x1f1\x1f10\x1f18"
    )
    assert second.chunk_id == "c_" + sha256(payload.encode("utf-8")).hexdigest()[:32]


@pytest.mark.usefixtures("pinned_versions")
@pytest.mark.parametrize(
    ("dependency", "affected"),
    [
        ("pypdf", {"pdf"}),
        ("python-docx", {"docx"}),
        ("lxml", {"docx"}),
        ("libxml2", {"docx"}),
        ("unicode", set(FILE_TYPES)),
    ],
)
def test_version_isolation(
    monkeypatch: pytest.MonkeyPatch, dependency: str, affected: set[str]
) -> None:
    original = {kind: pipeline_fingerprint(kind, LIMITS) for kind in FILE_TYPES}
    if dependency in DISTRIBUTIONS:
        versions = DISTRIBUTIONS | {dependency: "99.0.0"}
        monkeypatch.setattr(models, "_distribution_version", versions.__getitem__)
    else:
        monkeypatch.setattr(models, f"_{dependency}_version", lambda: "99.0.0")
    assert {
        kind for kind in FILE_TYPES if pipeline_fingerprint(kind, LIMITS) != original[kind]
    } == affected


def test_library_lookups_are_type_specific(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def distribution(name: str) -> str:
        calls.append(name)
        return DISTRIBUTIONS[name]

    def libxml2() -> str:
        calls.append("libxml2")
        return "2.11.9"

    monkeypatch.setattr(models, "_distribution_version", distribution)
    monkeypatch.setattr(models, "_libxml2_version", libxml2)
    for kind, expected in (
        ("txt", []),
        ("pdf", ["pypdf"]),
        ("docx", ["libxml2", "lxml", "python-docx"]),
    ):
        pipeline_fingerprint(kind, LIMITS)
        assert sorted(calls) == expected
        calls.clear()


@pytest.mark.usefixtures("pinned_versions")
@pytest.mark.parametrize(
    "limits", [replace(LIMITS, chunk_size=1001), replace(LIMITS, chunk_overlap=151)]
)
def test_chunk_settings_change_fingerprints_and_ids(limits: IngestionLimits) -> None:
    for kind in FILE_TYPES:
        document = DOCUMENTS[kind]
        before = pipeline_fingerprint(kind, LIMITS)
        after = pipeline_fingerprint(kind, limits)
        assert before != after
        assert {chunk.chunk_id for chunk in _chunks(document, before)}.isdisjoint(
            chunk.chunk_id for chunk in _chunks(document, after, limits)
        )


@pytest.mark.usefixtures("pinned_versions")
def test_rejection_limits_excluded() -> None:
    constrained = replace(LIMITS, max_pdf_pages=1, max_chunks_per_document=1, max_file_bytes=1)
    for kind in FILE_TYPES:
        assert pipeline_fingerprint(kind, constrained) == pipeline_fingerprint(kind, LIMITS)


@pytest.mark.usefixtures("pinned_versions")
def test_pdf_config_matches_parser_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    dumps = json.dumps
    observed: dict[str, object] = {}

    def record(payload: dict[str, object], **kwargs: object) -> str:
        observed.update(payload)
        return dumps(payload, **kwargs)

    monkeypatch.setattr(models.json, "dumps", record)
    original = pipeline_fingerprint("pdf", LIMITS)
    config = pdf.PDF_PYPDF_CONFIGURATION
    assert observed["options"] == {
        "encryption_policy": "rc4-standard-v1v2",
        "extraction_mode": "plain",
        "pypdf_config": {
            "disable_legacy_handling": config.disable_legacy_handling,
            "jbig2dec_binary": config.jbig2dec_binary,
        },
    }
    with monkeypatch.context() as changed:
        changed.setattr(
            pdf, "PDF_PYPDF_CONFIGURATION", replace(config, disable_legacy_handling=False)
        )
        assert pipeline_fingerprint("pdf", LIMITS) != original
    monkeypatch.setattr(models, "_PDF_ENCRYPTION_POLICY", "synthetic-policy-v2")
    assert pipeline_fingerprint("pdf", LIMITS) != original


@pytest.mark.usefixtures("pinned_versions")
def test_version_constant_changes_fingerprint_and_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    document = DOCUMENTS["txt"]
    before = pipeline_fingerprint("txt", LIMITS)
    monkeypatch.setattr(parsers, "TXT_PARSER_VERSION", "txt-2")
    after = pipeline_fingerprint("txt", LIMITS)
    assert before != after
    assert _chunks(document, before)[0].chunk_id != _chunks(document, after)[0].chunk_id


def test_missing_distribution_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    missing = PackageNotFoundError("pypdf")

    def missing_distribution(name: str) -> str:
        assert name == "pypdf"
        raise missing

    monkeypatch.setattr(models.metadata, "version", missing_distribution)
    with pytest.raises(PackageNotFoundError) as raised:
        pipeline_fingerprint("pdf", LIMITS)
    assert raised.value is missing


def test_runtime_versions() -> None:
    from lxml import etree

    assert models._distribution_version("pypdf") == models.metadata.version("pypdf")
    assert models._libxml2_version() == ".".join(map(str, etree.LIBXML_VERSION))
    assert models._unicode_version() == unicodedata.unidata_version


@pytest.mark.parametrize("versioner", [pipeline_fingerprint, pipeline_version])
def test_unknown_type(versioner) -> None:
    with pytest.raises(ValueError, match="Unknown ingestion file type"):
        versioner("other", LIMITS)


def _identity(rel_path: str) -> str:
    return chunk_id(
        directory_id="notes",
        path_key=unicodedata.normalize("NFC", rel_path),
        source_sha256=SOURCE_SHA256,
        fingerprint=GOLDEN_FINGERPRINTS["txt"],
        chunk_index=0,
        char_start=0,
        char_end=19,
    )


def test_normalized_path_preserves_ids_and_case() -> None:
    nfc = "Tài liệu/sample.txt"
    nfd = unicodedata.normalize("NFD", nfc)
    assert nfc != nfd
    assert _identity(nfc) == _identity(nfd) == GOLDEN_CHUNKS["txt"][0][0]
    assert _identity(nfc) != _identity("Tài liệu/Sample.txt")


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("directory_id", "a\x1fb"),
        ("path_key", "a\x1fb"),
        ("path_key", ""),
        ("path_key", "Ta\u0300i.txt"),
        ("path_key", "/note.txt"),
        ("path_key", r"a\note.txt"),
        ("source_sha256", "a" * 63),
        ("source_sha256", "A" * 64),
        ("source_sha256", "g" * 64),
        ("source_sha256", "a" * 64 + "\n"),
        ("fingerprint", "pf2_" + "a" * 24),
        ("fingerprint", "pf1_" + "a" * 25),
        ("fingerprint", "pf1_" + "A" * 24),
        ("fingerprint", "pf1_" + "a" * 24 + "\n"),
        ("chunk_index", -1),
        ("char_start", -1),
        ("char_end", -1),
        ("char_end", 0),
    ],
)
def test_chunk_id_rejects_invalid_fields(field: str, bad: str | int) -> None:
    fields = dict(
        directory_id="notes",
        path_key="sample.txt",
        source_sha256=SOURCE_SHA256,
        fingerprint=GOLDEN_FINGERPRINTS["txt"],
        chunk_index=0,
        char_start=1,
        char_end=2,
    )
    fields[field] = bad
    with pytest.raises(ValueError):
        chunk_id(**fields)


def test_chunk_id_validates_scheme_separator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chunker, "CHUNK_ID_SCHEME", "cid\x1f1")
    with pytest.raises(ValueError, match="unit separator"):
        _identity("sample.txt")


def _process_snapshot() -> dict[str, dict[str, str | list[str]]]:
    result: dict[str, dict[str, str | list[str]]] = {}
    for kind in FILE_TYPES:
        fingerprint = pipeline_fingerprint(kind, LIMITS)
        result[kind] = {
            "fingerprint": fingerprint,
            "ids": [chunk.chunk_id for chunk in _chunks(DOCUMENTS[kind], fingerprint)],
        }
    return result


@pytest.mark.usefixtures("pinned_versions")
def test_cross_process_repeatability() -> None:
    code = """
import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
sys.path.insert(1, str(Path(sys.argv[1]).parent))
import localmind
from tests.unit.ingestion.test_fingerprint import DISTRIBUTIONS, _process_snapshot, models

models._distribution_version = DISTRIBUTIONS.__getitem__
models._libxml2_version = lambda: "2.11.9"
models._unicode_version = lambda: "15.1.0"
print(localmind.__file__)
print(json.dumps(_process_snapshot()))
"""
    expected = _process_snapshot()
    for _ in range(2):
        process = subprocess.run(  # noqa: S603
            [sys.executable, "-I", "-c", code, str(SOURCE)],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        origin, payload = process.stdout.splitlines()
        assert Path(origin).resolve().is_relative_to(SOURCE.resolve())
        assert json.loads(payload) == expected
