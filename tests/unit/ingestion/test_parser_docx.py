"""Synthetic DOCX fixture tests, including mocked loader failure and identity checks."""

import builtins
import hashlib
import io
import os
import random
import re
import socket
import struct
import subprocess
import tempfile
import traceback
import tracemalloc
import unicodedata
import warnings
import zipfile
import zlib
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from time import perf_counter
from typing import Any
from unittest.mock import MagicMock, patch

import docx
import pytest
from docx.enum.style import WD_STYLE_TYPE
from docx.opc.constants import CONTENT_TYPE as CT
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.oxml.text.run import CT_R
from lxml import etree

from localmind.ingestion.errors import (
    CorruptDocument,
    ErrorCode,
    IngestionError,
    NoExtractableText,
    ResourceLimitExceeded,
    UnsupportedFile,
)
from localmind.ingestion.models import IngestionLimits, ParsedDocument
from localmind.ingestion.normalize import RawBlock
from localmind.ingestion.parsers import DOCX_PARSER_VERSION, parse_docx
from localmind.ingestion.parsers import docx as docx_parser
from localmind.ingestion.parsers.docx import _is_survivor, parse

_LIMITS = IngestionLimits()
_MEMBER_LIMITS = replace(_LIMITS, max_docx_uncompressed_bytes=16 * 1024)
_PRIVATE = "private-synthetic-docx-marker"
_MAIN = "word/document.xml"
_TYPES = "[Content_Types].xml"
_RELS = "word/_rels/document.xml.rels"
_PACKAGE_RELS = "_rels/.rels"
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_CT = "http://schemas.openxmlformats.org/package/2006/content-types"
_REL = "http://schemas.openxmlformats.org/package/2006/relationships"


def _save(document: docx.document.Document) -> bytes:
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


@pytest.fixture(scope="module")
def package() -> bytes:
    document = docx.Document()
    document.add_paragraph(_PRIVATE)
    return _save(document)


def _member(package: bytes, name: str) -> bytes:
    with zipfile.ZipFile(BytesIO(package)) as archive:
        return archive.read(name)


def _rewrite(
    package: bytes,
    changes: dict[str, bytes | None],
    extras: tuple[tuple[str, bytes], ...] = (),
    *,
    compression: int = zipfile.ZIP_DEFLATED,
    member_compression: dict[str, int] | None = None,
) -> bytes:
    stream = BytesIO()
    methods = member_compression or {}
    with (
        zipfile.ZipFile(BytesIO(package)) as original,
        zipfile.ZipFile(stream, "w", compression=compression) as archive,
    ):
        for name in original.namelist():
            payload = changes[name] if name in changes else original.read(name)
            if payload is not None:
                archive.writestr(zipfile.ZipInfo(name), payload, methods.get(name, compression))
        for name, data in extras:
            # Write explicit ZipInfo entries so duplicate names are retained.
            info = zipfile.ZipInfo(name)
            info.compress_type = methods.get(name, compression)
            archive.writestr(info, data)
    return stream.getvalue()


def _body(package: bytes, content: str) -> bytes:
    xml = (
        f'<w:document xmlns:w="{_W}" xmlns:mc="http://schemas.openxmlformats.org/'
        f'markup-compatibility/2006" xmlns:v="urn:schemas-microsoft-com:vml">'
        f"<w:body>{content}</w:body></w:document>"
    )
    return _rewrite(package, {_MAIN: xml.encode()})


def _run(text: str) -> str:
    return f'<w:r><w:t xml:space="preserve">{text}</w:t></w:r>'


def _p(text: str) -> str:
    return f"<w:p>{_run(text)}</w:p>"


def _sdt(content: str, *, placeholder: bool = False) -> str:
    props = "<w:sdtPr><w:showingPlcHdr/></w:sdtPr>" if placeholder else ""
    return f"<w:sdt>{props}<w:sdtContent>{content}</w:sdtContent></w:sdt>"


def _fail(*args: Any, **kwargs: Any) -> Any:
    pytest.fail("Unexpected loader, file, or socket call")


@pytest.fixture
def sockets_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "socket", _fail)


def _safe_failure(
    data: bytes,
    expected: type[IngestionError],
    code: ErrorCode,
    caplog: pytest.LogCaptureFixture,
    limits: IngestionLimits = _LIMITS,
) -> None:
    with caplog.at_level("DEBUG"), pytest.raises(expected) as caught:
        parse_docx(data, limits)
    error = caught.value
    assert error.code == code
    assert error.__cause__ is None
    assert error.__context__ is None
    assert error.__suppress_context__
    assert str(error) == repr(error) == str(IngestionError(code))
    assert _PRIVATE not in "".join(traceback.format_exception(error))
    assert not caplog.records


def test_real_headings_normalization_and_determinism() -> None:
    document = docx.Document()
    custom = document.styles.add_style("Custom Heading", WD_STYLE_TYPE.PARAGRAPH)
    custom.base_style = document.styles["Heading 1"]
    second_heading = document.styles["Heading 2"]
    second_heading.name = "hEaDiNg 2"
    word = "Ti\u1ebfng Vi\u1ec7t"
    document.add_paragraph("Start", "Title")
    document.add_paragraph("First", "Heading 1")
    document.add_paragraph(word)
    document.add_paragraph("Second", second_heading)
    document.add_paragraph(unicodedata.normalize("NFD", word), custom)
    data = _save(document)
    parsed = parse_docx(data, _LIMITS)
    assert parsed == parse_docx(data, _LIMITS)
    assert parsed.text == f"Start\n\nFirst\n\n{word}\n\nSecond\n\n{word}"
    assert [(block.kind, block.heading_level, block.page) for block in parsed.blocks] == [
        ("heading", 0, None),
        ("heading", 1, None),
        ("paragraph", None, None),
        ("heading", 2, None),
        ("paragraph", None, None),
    ]
    assert parsed.file_type == "docx"
    assert parsed.source_sha256 == hashlib.sha256(data).hexdigest()
    assert parsed.parser_version == DOCX_PARSER_VERSION == "docx-1"


def test_real_no_styles_part(package: bytes, sockets_blocked: None) -> None:
    rels = re.sub(rb'<Relationship [^>]+/styles"[^>]*/>', b"", _member(package, _RELS))
    assert rels != _member(package, _RELS)
    data = _rewrite(package, {_RELS: rels})
    assert parse(data, _LIMITS).blocks == (RawBlock("paragraph", None, None, _PRIVATE),)


def test_real_tables(package: bytes) -> None:
    nested = f"<w:tbl><w:tr><w:tc>{_p('nested')}</w:tc><w:tc>{_p('two')}</w:tc></w:tr></w:tbl>"
    cells = (
        f"<w:tc><w:tcPr><w:gridSpan w:val='2'/><w:vMerge w:val='restart'/></w:tcPr>"
        f"{_p('first')}{_p('second')}{nested}{_p('last')}</w:tc>"
        f"<w:tc>{_p('side')}</w:tc><w:tc>{_p('   ')}</w:tc>"
    )
    continuation = "".join(
        f"<w:tc><w:tcPr>{merge}</w:tcPr>{_p(_PRIVATE)}</w:tc>"
        for merge in ("<w:vMerge/>", "<w:vMerge w:val='continue'/>", "<w:hMerge w:val='continue'/>")
    )
    table = (
        f"<w:tbl><w:tr>{cells}</w:tr><w:tr>{continuation}<w:tc>{_p('next')}</w:tc></w:tr>"
        f"<w:tr>{continuation}</w:tr></w:tbl>"
    )
    assert parse(_body(package, _p("before") + table + _p("after")), _LIMITS).blocks == (
        RawBlock("paragraph", None, None, "before"),
        RawBlock("table", None, None, "first second nested two last | side\nnext"),
        RawBlock("paragraph", None, None, "after"),
    )


def test_real_inline_runs_and_revisions(package: bytes) -> None:
    inline = (
        "<w:r><w:t>A</w:t><w:tab/><w:t>B</w:t><w:br/><w:t>C</w:t><w:cr/>"
        "<w:t>D</w:t><w:noBreakHyphen/><w:t>E</w:t><w:ptab/><w:t>F</w:t>"
        "<w:br w:type='page'/><w:delText>hidden</w:delText><w:instrText>hidden</w:instrText>"
        "<w:drawing><w:t>hidden</w:t></w:drawing></w:r>"
        f"<w:ins>{_run('G')}</w:ins><w:del>{_run('hidden')}</w:del>"
        f"<w:hyperlink><w:ins>{_run('H')}</w:ins></w:hyperlink>"
        f"<w:moveTo>{_run('I')}</w:moveTo><w:moveFrom>{_run('hidden')}</w:moveFrom>"
        f"<w:smartTag><w:fldSimple>{_run('J')}</w:fldSimple></w:smartTag>"
    )
    result = parse_docx(_body(package, f"<w:p>{inline}</w:p>"), _LIMITS)
    assert result.text == "A\tB\nC\nD-E\tFGHIJ"
    assert result.warnings == ("DOCX_TRACKED_CHANGES",)


def test_real_wrappers_and_alternate_content(package: bytes) -> None:
    skipped = _sdt(_p("placeholder"), placeholder=True)
    inline = _sdt(_run("inline")) + _sdt(_run("hidden"), placeholder=True)
    cells = _sdt(f"<w:tc>{_sdt(_p('cell'))}</w:tc>") + (
        f"<w:customXml><w:tc>{_p('wrapped cell')}</w:tc></w:customXml>"
    )
    row = _sdt(f"<w:tr>{cells}</w:tr>") + _sdt(
        f"<w:tr><w:tc>{_p('hidden')}</w:tc></w:tr>", placeholder=True
    )
    alternate = (
        "<mc:AlternateContent><mc:Choice Requires='v'><v:textbox><w:txbxContent>"
        f"{_p('choice')}</w:txbxContent></v:textbox></mc:Choice>"
        f"<mc:Fallback>{_p('fallback')}</mc:Fallback></mc:AlternateContent>"
    )
    body = (
        skipped + _sdt(_p("body")) + f"<w:customXml><w:p>{inline}"
        f"<w:customXml>{_run(' custom')}</w:customXml></w:p></w:customXml>"
        f"<w:tbl><w:customXml>{row}</w:customXml></w:tbl>{alternate}"
    )
    result = parse_docx(_body(package, body), _LIMITS)
    assert result.text == "body\n\ninline custom\n\ncell | wrapped cell"
    assert result.warnings == ("DOCX_TEXTBOX_IGNORED",)


@pytest.mark.parametrize("first_page", [False, True], ids=["default", "first-page"])
def test_real_omitted_parts_read_only(
    monkeypatch: pytest.MonkeyPatch, sockets_blocked: None, first_page: bool
) -> None:
    document = docx.Document()
    document.add_paragraph("Body")
    section = document.sections[0]
    header = section.first_page_header if first_page else section.header
    footer = section.first_page_footer if first_page else section.footer
    for part in (header, footer):
        part.paragraphs[0].text = _PRIVATE
    data = _save(document)
    extra_parts = (
        ("endnotes", "endnotes", CT.WML_ENDNOTES, RT.ENDNOTES)
        if first_page
        else ("footnotes", "footnotes", CT.WML_FOOTNOTES, RT.FOOTNOTES),
        ("comments", "comments", CT.WML_COMMENTS, RT.COMMENTS),
    )
    types = etree.fromstring(_member(data, _TYPES))
    rels = etree.fromstring(_member(data, _RELS))
    extra = []
    for filename, tag, content_type, reltype in extra_parts:
        name = f"word/{filename}.xml"
        etree.SubElement(types, f"{{{_CT}}}Override", PartName=f"/{name}", ContentType=content_type)
        etree.SubElement(
            rels,
            f"{{{_REL}}}Relationship",
            Id=f"rId{filename}",
            Type=reltype,
            Target=f"{filename}.xml",
        )
        extra.append((name, f'<w:{tag} xmlns:w="{_W}">{_p(_PRIVATE)}</w:{tag}>'.encode()))
    parts = {_TYPES: etree.tostring(types), _RELS: etree.tostring(rels)}
    data = _rewrite(data, parts, tuple(extra))
    loaded = docx.Document(BytesIO(data))
    partnames = tuple(part.partname for part in loaded.part.package.iter_parts())
    monkeypatch.setattr(docx, "Document", lambda _: loaded)
    result = parse_docx(data, _LIMITS)
    assert result.text == "Body"
    assert result.warnings == (
        "DOCX_COMMENTS_OMITTED",
        "DOCX_HEADER_FOOTER_OMITTED",
        "DOCX_NOTES_OMITTED",
    )
    assert tuple(part.partname for part in loaded.part.package.iter_parts()) == partnames


@pytest.mark.parametrize("content", ["", _p(" \t ")], ids=["empty", "whitespace"])
def test_real_no_text(package: bytes, content: str, caplog: pytest.LogCaptureFixture) -> None:
    _safe_failure(_body(package, content), NoExtractableText, ErrorCode.NO_TEXT, caplog)


def test_real_no_text_preserves_omitted_header_footer_warning() -> None:
    document = docx.Document()
    section = document.sections[0]
    section.header.paragraphs[0].text = _PRIVATE
    section.footer.paragraphs[0].text = _PRIVATE
    with pytest.raises(NoExtractableText) as caught:
        parse_docx(_save(document), _LIMITS)
    assert caught.value.warnings == ("DOCX_HEADER_FOOTER_OMITTED",)


def test_real_no_text_preserves_tracked_deletion_warning(package: bytes) -> None:
    content = f"<w:p><w:del>{_run(_PRIVATE)}</w:del></w:p>"
    with pytest.raises(NoExtractableText) as caught:
        parse_docx(_body(package, content), _LIMITS)
    assert caught.value.warnings == ("DOCX_TRACKED_CHANGES",)


def _with_content_type(package: bytes, content_type: str | None, *, default: bool = False) -> bytes:
    root = etree.fromstring(_member(package, _TYPES))
    override = next(child for child in root if child.get("PartName") == f"/{_MAIN}")
    if default:
        root.remove(override)
        override = next(child for child in root if child.get("Extension") == "xml")
    else:
        override.set("PartName", f"/{_MAIN.upper()}")
    if content_type is None:
        del override.attrib["ContentType"]
    else:
        override.set("ContentType", content_type)
    return _rewrite(package, {_TYPES: etree.tostring(root)})


def _encrypted_member(package: bytes) -> bytes:
    # The ZIP writer clears a ZipInfo's encryption flag. Patch the stored flags.
    data = bytearray(package)
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        position = data.index(signature) + offset
        flags = struct.unpack_from("<H", data, position)[0]
        struct.pack_into("<H", data, position, flags | 1)
    return bytes(data)


@pytest.mark.parametrize(
    "case,expected,code",
    [
        ("file", ResourceLimitExceeded, ErrorCode.FILE_TOO_LARGE),
        ("ole", UnsupportedFile, ErrorCode.LEGACY_OR_ENCRYPTED_OFFICE),
        ("truncated", CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        ("random", CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        ("entries", ResourceLimitExceeded, ErrorCode.ZIP_LIMIT),
        ("total", ResourceLimitExceeded, ErrorCode.ZIP_LIMIT),
        ("ratio", ResourceLimitExceeded, ErrorCode.ZIP_LIMIT),
        ("encrypted", CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        (_MAIN, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        (_TYPES, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        (_PACKAGE_RELS, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        ("macro", UnsupportedFile, ErrorCode.UNSUPPORTED_TYPE),
        ("template", UnsupportedFile, ErrorCode.UNSUPPORTED_TYPE),
        ("macro-template", UnsupportedFile, ErrorCode.UNSUPPORTED_TYPE),
        ("unknown", CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        ("missing-type", CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        ("bad-xml", CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        ("wrong-root", CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        ("no-declaration", CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        ("name-before-type", CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
        ("encryption-before-type", CorruptDocument, ErrorCode.CORRUPT_DOCUMENT),
    ],
)
def test_real_preflight(
    package: bytes,
    case: str,
    expected: type[IngestionError],
    code: ErrorCode,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(docx, "Document", _fail)
    limits = _LIMITS
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + _PRIVATE.encode()
    types = {
        "macro": "application/vnd.ms-word.document.macroEnabled.main+xml",
        "template": (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml"
        ),
        "macro-template": "application/vnd.ms-word.template.macroEnabledTemplate.main+xml",
        "unknown": _PRIVATE,
        "missing-type": None,
    }
    if case in types:
        package = _with_content_type(package, types[case])
    elif case in {_MAIN, _TYPES, _PACKAGE_RELS}:
        package = _rewrite(package, {case: None})
    elif case == "bad-xml":
        package = _rewrite(package, {_TYPES: f"<{_PRIVATE}>".encode()})
    elif case == "wrong-root":
        package = _rewrite(package, {_TYPES: b"<wrong/>"})
    elif case == "no-declaration":
        package = _rewrite(package, {_TYPES: f'<Types xmlns="{_CT}"/>'.encode()})
    elif case in {"name-before-type", "encryption-before-type"}:
        package = _with_content_type(package, types["macro"])
        if case == "name-before-type":
            package = _rewrite(package, {}, (("../x", b""),))
        else:
            package = _encrypted_member(package)
    elif case in {"file", "ole"}:
        package = ole
        if case == "file":
            limits = replace(limits, max_file_bytes=len(ole) - 1)
    elif case == "truncated":
        package = package[:-18]
    elif case == "random":
        package = _PRIVATE.encode()
    elif case == "encrypted":
        package = _encrypted_member(package)
    elif case == "entries":
        # This also contains a bad name, an encrypted member, and missing required members.
        incomplete = _rewrite(package, {_MAIN: None, _TYPES: None}, (("../x", b""),))
        package = _encrypted_member(incomplete)
        limits = replace(limits, max_docx_entries=1)
    elif case == "total":
        limits = replace(limits, max_docx_uncompressed_bytes=64)
    elif case == "ratio":
        package = _rewrite(package, {}, (("large", b"A" * (1024 * 1024 + 1)),))
        limits = replace(limits, max_docx_ratio=4)
    _safe_failure(package, expected, code, caplog, limits)


@pytest.mark.parametrize(
    "name",
    [
        "../x",
        "/x",
        "C:/x",
        "a\\b",
        "a//b",
        "./x",
        "a//",
        "a/../b",
        "a\x01b",
        "a\0b",
        "",
        _MAIN,
        _MAIN.upper(),
    ],
)
def test_real_preflight_member_names(
    package: bytes,
    name: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(docx, "Document", _fail)
    stored = {"a\0b": "a!b", "a\\b": "a!b", "": "!"}.get(name, name)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Duplicate name", category=UserWarning)
        data = _rewrite(package, {}, ((stored, b""),))
    if stored == "a!b":
        data = data.replace(b"a!b", name.encode())
    elif name == "":
        # An empty path still arrives via ZipInfo when both filename lengths are zero.
        stream = BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            entry = zipfile.ZipInfo("!")
            entry.filename = ""
            archive.writestr(entry, b"")
        data = stream.getvalue()
    _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


@pytest.mark.parametrize("default", [False, True], ids=["override", "default"])
def test_real_allowed_content_type_and_directory(
    package: bytes, default: bool, sockets_blocked: None
) -> None:
    data = _with_content_type(package, CT.WML_DOCUMENT_MAIN, default=default)
    data = _rewrite(data, {}, (("extra/", b""),))
    assert parse_docx(data, _LIMITS).text == _PRIVATE


@pytest.mark.parametrize("depth", [64, 65])
def test_real_depth_boundary(package: bytes, depth: int, caplog: pytest.LogCaptureFixture) -> None:
    data = _body(package, "<w:customXml>" * depth + _p(_PRIVATE) + "</w:customXml>" * depth)
    if depth == 64:
        assert parse_docx(data, _LIMITS).text == _PRIVATE
    else:
        _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


def test_real_missing_body(package: bytes, caplog: pytest.LogCaptureFixture) -> None:
    data = _rewrite(package, {_MAIN: f'<w:document xmlns:w="{_W}"/>'.encode()})
    _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


def test_real_character_limit_stops_before_later_blocks(
    package: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    prefix = _p("  A  ") + _p(" ") + _p("B")
    too_deep = "<w:customXml>" * 65 + _p(_PRIVATE) + "</w:customXml>" * 65
    at_limit = replace(_LIMITS, max_document_chars=4)
    assert parse_docx(_body(package, prefix), at_limit).text == "A\n\nB"
    _safe_failure(
        _body(package, prefix + too_deep),
        ResourceLimitExceeded,
        ErrorCode.TOO_MUCH_TEXT,
        caplog,
        replace(_LIMITS, max_document_chars=3),
    )


@pytest.mark.parametrize("part", [_MAIN, _TYPES, _RELS])
@pytest.mark.parametrize("entity", ["external", "nested", "malformed"])
def test_real_entities(
    package: bytes,
    part: str,
    entity: str,
    sockets_blocked: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(docx, "Document", _fail)
    original = _member(package, part)
    dtd = {
        "external": '<!ENTITY probe SYSTEM "file:///localmind-synthetic-entity-never-read">',
        "nested": f'<!ENTITY nested "{_PRIVATE}-entity"><!ENTITY probe "&nested;">',
        "malformed": f'<!ENTITY probe "&{_PRIVATE}">',
    }[entity]
    root = etree.fromstring(original).prefix
    doctype = {
        _MAIN: f"{root}:document",
        _TYPES: "Types",
        _RELS: "Relationships",
    }[part]
    declaration = f"<!DOCTYPE {doctype} [{dtd}]>".encode()
    edited = re.sub(rb"^<\?xml[^?]+\?>", b"", original).lstrip()
    if part == _MAIN:
        edited = edited.replace(_PRIVATE.encode(), b"A&probe;B")
    else:
        end = edited.rindex(b"</")
        edited = edited[:end] + b"&probe;" + edited[end:]
    data = _rewrite(package, {part: declaration + edited})
    # D-1 rejects all DTDs, including declarations the loader previously ignored.
    _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


def test_real_external_image_relationship(package: bytes, sockets_blocked: None) -> None:
    root = etree.fromstring(_member(package, _RELS))
    etree.SubElement(
        root,
        f"{{{_REL}}}Relationship",
        Id="rIdExternalImage",
        Type=RT.IMAGE,
        Target="https://example.invalid/image.png",
        TargetMode="External",
    )
    data = _rewrite(package, {_RELS: etree.tostring(root)})
    assert parse_docx(data, _LIMITS).text == _PRIVATE


@pytest.mark.parametrize("error", [ValueError(_PRIVATE), etree.XMLSyntaxError(_PRIVATE, 0, 1, 1)])
def test_mocked_loader_error_mapping(
    package: bytes,
    error: Exception,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail(_: BytesIO) -> None:
        raise error

    monkeypatch.setattr(docx, "Document", fail)
    _safe_failure(package, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


@pytest.mark.parametrize(
    "part",
    [
        _MAIN,
        _TYPES,
        _PACKAGE_RELS,
        _RELS,
        "word/styles.xml",
        "word/header1.xml",
        "word/footnotes.xml",
        "word/comments.xml",
        "customXml/item1.xml",
        "customXml/item.data",
        "customXml/item.payload",
        "customXml/item.PAYLOAD2",
        "customXml/item.RELS",
        "customXml/item.XML",
    ],
)
def test_real_doctype_in_package_member(
    package: bytes, part: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    types = etree.fromstring(_member(package, _TYPES))
    if part == "customXml/item.data":
        etree.SubElement(
            types, f"{{{_CT}}}Override", PartName=f"/{part.upper()}", ContentType="example/data+xml"
        )
    elif part.endswith((".payload", ".PAYLOAD2")):
        etree.SubElement(
            types,
            f"{{{_CT}}}Default",
            Extension=part.rsplit(".", 1)[1].swapcase(),
            ContentType="application/xml" if part.endswith(".payload") else "text/xml",
        )
    with zipfile.ZipFile(BytesIO(package)) as archive:
        present = part in archive.namelist()
        original = etree.fromstring(archive.read(part)) if present else etree.Element("root")
    if part == _TYPES:
        original = types
    root = etree.QName(original).localname
    root = f"{original.prefix}:{root}" if original.prefix else root
    attacked = f'<!DOCTYPE {root} SYSTEM "file:///localmind-synthetic-dtd">'.encode()
    attacked += etree.tostring(original)
    changes = {_TYPES: etree.tostring(types)}
    extras = ()
    if present:
        changes[part] = attacked
    else:
        extras = ((part, attacked),)
    data = _rewrite(package, changes, extras)

    with pytest.raises(CorruptDocument) as caught, monkeypatch.context() as guards:
        guards.setattr(docx, "Document", _fail)
        guards.setattr(builtins, "open", _fail)
        guards.setattr(io, "open", _fail)
        guards.setattr(os, "open", _fail)
        guards.setattr(socket, "socket", _fail)
        parse_docx(data, _LIMITS)
    assert caught.value.code == ErrorCode.CORRUPT_DOCUMENT


@pytest.mark.parametrize("encoding,bom", [("utf-16-le", b"\xff\xfe"), ("utf-16-be", b"\xfe\xff")])
@pytest.mark.parametrize("doctype", [False, True])
def test_real_utf16_main(
    package: bytes,
    encoding: str,
    bom: bytes,
    doctype: bool,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    root = etree.fromstring(_member(package, _MAIN))
    prolog = '<?xml version="1.0" encoding="UTF-16"?>'
    if doctype:
        prolog += "<!DOCTYPE w:document>"
    xml = prolog + etree.tostring(root, encoding="unicode")
    data = _rewrite(package, {_MAIN: bom + xml.encode(encoding)})
    if doctype:
        monkeypatch.setattr(docx, "Document", _fail)
        _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)
    else:
        assert parse_docx(data, _LIMITS).text == _PRIVATE


def test_real_entity_amplification(
    package: bytes, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    declarations = ['<!ENTITY e0 "text">']
    for level in range(1, 5):
        references = f"&e{level - 1};" * 8
        declarations.append(f'<!ENTITY e{level} "{references}">')
    original = etree.tostring(etree.fromstring(_member(package, _MAIN)))
    xml = f"<!DOCTYPE w:document [{''.join(declarations)}]>".encode() + original
    data = _rewrite(package, {_MAIN: xml.replace(_PRIVATE.encode(), b"&e4;")})
    monkeypatch.setattr(docx, "Document", _fail)
    _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


@pytest.mark.parametrize("text", ["<![CDATA[<!DOCTYPE]]>", "&lt;!DOCTYPE"])
def test_real_doctype_literal(package: bytes, text: str) -> None:
    assert parse_docx(_body(package, _p(text)), _LIMITS).text == "<!DOCTYPE"


def test_real_parse_uses_no_file_or_socket_open(
    package: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as guards:
        guards.setattr(builtins, "open", _fail)
        guards.setattr(io, "open", _fail)
        guards.setattr(os, "open", _fail)
        guards.setattr(socket, "socket", _fail)
        result = parse_docx(package, _LIMITS)
    assert result.text == _PRIVATE


def _root_relationships(package: bytes) -> tuple[etree._Element, etree._Element]:
    root = etree.fromstring(_member(package, _PACKAGE_RELS))
    return root, next(rel for rel in root if rel.get("Type") == RT.OFFICE_DOCUMENT)


def _relocated_main(
    package: bytes, target: str, content_type: str, *, decoy: bool = False
) -> bytes:
    rels, main = _root_relationships(package)
    main.set("Target", target)
    types = etree.fromstring(_member(package, _TYPES))
    override = next(child for child in types if child.get("PartName") == f"/{_MAIN}")
    if decoy:
        override = etree.SubElement(types, f"{{{_CT}}}Override")
    name = target.removeprefix("/")
    override.set("PartName", f"/{name}")
    override.set("ContentType", content_type)
    changes = {_TYPES: etree.tostring(types), _PACKAGE_RELS: etree.tostring(rels)}
    if not decoy:
        changes[_MAIN] = None
    xml = _member(package, _MAIN).replace(_PRIVATE.encode(), b"Relocated text")
    return _rewrite(package, changes, ((name, xml),))


@pytest.mark.parametrize("target", ["doc/main.xml", "/doc/main.xml", "Doc/Main.XML"])
@pytest.mark.parametrize("decoy", [False, True])
def test_real_relocated_main(package: bytes, target: str, decoy: bool) -> None:
    data = _relocated_main(package, target, CT.WML_DOCUMENT_MAIN, decoy=decoy)
    assert parse_docx(data, _LIMITS).text == "Relocated text"


@pytest.mark.parametrize("dtd", [False, True], ids=["macro", "dtd-before-macro"])
def test_real_relocated_macro(
    package: bytes, dtd: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    data = _relocated_main(
        package, "doc/main.xml", "application/vnd.ms-word.document.macroEnabled.main+xml"
    )
    monkeypatch.setattr(docx, "Document", _fail)
    if dtd:
        data = _rewrite(data, {}, (("unrelated.xml", b"<!DOCTYPE root><root/>"),))
        _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)
    else:
        _safe_failure(data, UnsupportedFile, ErrorCode.UNSUPPORTED_TYPE, caplog)


@pytest.mark.parametrize(
    "case",
    [
        "none",
        "wrong-root",
        "duplicate",
        "external",
        "missing",
        "case-mismatch",
        "empty",
        "../x.xml",
        r"a\b.xml",
        "x:y.xml",
        "a//b.xml",
        "%2e%2e/x.xml",
        "//x.xml",
        "a/./x.xml",
        "x.xml?query",
        "x.xml#fragment",
        "a\tx.xml",
        "a\x7fx.xml",
    ],
)
def test_real_invalid_main_relationship(
    package: bytes, case: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    rels, main = _root_relationships(package)
    if case == "none":
        rels.remove(main)
    elif case == "wrong-root":
        rels.tag = "wrong"
    elif case == "duplicate":
        rels.append(etree.fromstring(etree.tostring(main)))
    elif case == "external":
        main.set("TargetMode", "External")
    else:
        main.set("Target", {"case-mismatch": _MAIN.upper(), "empty": ""}.get(case, case))
    data = _rewrite(package, {_PACKAGE_RELS: etree.tostring(rels)})
    monkeypatch.setattr(docx, "Document", _fail)
    _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


@pytest.mark.parametrize("tag,key", [("Override", "PartName"), ("Default", "Extension")])
@pytest.mark.parametrize("folded", [False, True])
def test_real_duplicate_content_type(
    package: bytes,
    tag: str,
    key: str,
    folded: bool,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    types = etree.fromstring(_member(package, _TYPES))
    original = types.find(f"{{{_CT}}}{tag}")
    duplicate = etree.SubElement(types, original.tag, **original.attrib)
    if folded:
        duplicate.set(key, original.get(key).swapcase())
    data = _rewrite(package, {_TYPES: etree.tostring(types)})
    monkeypatch.setattr(docx, "Document", _fail)
    _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


def test_mocked_loaded_main_identity_mismatch(
    package: bytes, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    loaded = docx.Document(BytesIO(package))
    loaded.part.partname = PackURI("/doc/main.xml")
    monkeypatch.setattr(docx, "Document", lambda _: loaded)
    _safe_failure(package, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


def _table(*rows: str) -> str:
    return "<w:tbl>" + "".join(f"<w:tr>{row}</w:tr>" for row in rows) + "</w:tbl>"


def _cell(content: str) -> str:
    return f"<w:tc>{content}</w:tc>"


def test_real_cell_line_breaks_and_nested_rows(package: bytes) -> None:
    split = "<w:p><w:r><w:t>a</w:t><w:br/><w:t>b</w:t></w:r></w:p>"
    nested = _table(_cell(_p("d")) + _cell(_p("e")), _cell(_p("f")) + _cell(_p("g")))
    table = _table(
        _cell(split) + _cell(_p("c")) + _cell(_p("")),
        _cell(_p("first") + nested + _p("last")) + _cell(_p("side&#13;text")),
    )
    result = parse_docx(_body(package, split + table), _LIMITS)
    assert result.text == "a\nb\n\na b | c\nfirst d e f g last | side text"


def test_unit_budget_primary_canonical_composites() -> None:
    """Scan the runtime Unicode tables in a bounded, slower unit test."""
    for point in range(0x110000):
        composite = chr(point)
        mapping = unicodedata.decomposition(composite)
        if not mapping or mapping.startswith("<"):
            continue
        parts = "".join(chr(int(value, 16)) for value in mapping.split())
        if _is_survivor(composite):
            assert any(_is_survivor(char) for char in unicodedata.normalize("NFD", composite))
        if len(parts) == 2 and unicodedata.normalize("NFC", parts) == composite:
            assert not _is_survivor(parts[1]), (hex(point), mapping)
            assert not _is_survivor(parts[0]) or _is_survivor(composite), (hex(point), mapping)


@pytest.mark.parametrize("layout", ["runs", "paragraph", "table", "nested"])
def test_real_budget_stops_reading_runs_early(
    package: bytes, layout: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    count = 60
    if layout == "runs":
        body = f"<w:p>{_run('a') * count}</w:p>"
    elif layout == "paragraph":
        body = f"<w:p>{_run('a' * 1000)}{_run('b') * (count - 1)}</w:p>"
    elif layout == "table":
        body = _table(*([_cell(_p("a")) * 3] * (count // 3)))
    else:
        body = _table(_cell(_table(*([_cell(_p("a")) * 3] * (count // 3)))))
    data = _body(package, body)
    original = CT_R.text
    seen = 0

    def read(run: CT_R) -> str:
        nonlocal seen
        seen += 1
        return original.__get__(run, CT_R)

    monkeypatch.setattr(CT_R, "text", property(read))
    limits = replace(_LIMITS, max_document_chars=10)
    _safe_failure(data, ResourceLimitExceeded, ErrorCode.TOO_MUCH_TEXT, caplog, limits)
    assert seen == (1 if layout == "paragraph" else 11) < count


def test_real_budget_exact_limit_and_whitespace(
    package: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    content = " \t" * 500 + "!!!A!!!" + " \t" * 500
    body = _p(content) + _p(" ") + _table(_cell(_table(_cell(_p("B")))))
    at_limit = replace(_LIMITS, max_document_chars=10)
    assert parse_docx(_body(package, body), at_limit).text == "!!!A!!!\n\nB"
    _safe_failure(
        _body(package, body),
        ResourceLimitExceeded,
        ErrorCode.TOO_MUCH_TEXT,
        caplog,
        replace(at_limit, max_document_chars=9),
    )


def test_real_budget_hangul_composition_at_limit(package: bytes) -> None:
    body = f"<w:p>{_run(chr(0x1100))}{_run(chr(0x1161))}{_run(chr(0x11A8))}</w:p>"
    assert parse_docx(_body(package, body), replace(_LIMITS, max_document_chars=1)).text == "\uac01"


@pytest.fixture(scope="module")
def minimal_package() -> bytes:
    """Three required parts with fixed ZIP metadata."""
    parts = {
        _TYPES: f'<Types xmlns="{_CT}"><Override PartName="/{_MAIN}" '
        f'ContentType="{CT.WML_DOCUMENT_MAIN}"/></Types>',
        _PACKAGE_RELS: f'<Relationships xmlns="{_REL}"><Relationship Id="rId1" '
        f'Type="{RT.OFFICE_DOCUMENT}" Target="{_MAIN}"/></Relationships>',
        _MAIN: f'<w:document xmlns:w="{_W}"><w:body>{_p(_PRIVATE)}</w:body></w:document>',
    }
    stream = BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, xml in parts.items():
            archive.writestr(zipfile.ZipInfo(name), xml, compress_type=zipfile.ZIP_DEFLATED)
    return stream.getvalue()


@pytest.mark.parametrize(
    "tag,key,entry,member",
    [
        ("Override", "PartName", "/word/STRASSE.bin", "word/straße.bin"),
        ("Default", "Extension", "STRASSE", "word/unrelated.straße"),
    ],
)
def test_real_content_type_lookup_disagreement(
    minimal_package: bytes,
    tag: str,
    key: str,
    entry: str,
    member: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    types = etree.fromstring(_member(minimal_package, _TYPES))
    etree.SubElement(types, f"{{{_CT}}}Default", Extension="bin", ContentType=CT.WML_STYLES)
    etree.SubElement(types, f"{{{_CT}}}{tag}", {key: entry, "ContentType": "image/png"})
    data = _rewrite(minimal_package, {_TYPES: etree.tostring(types)}, ((member, b"<root/>"),))
    _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


@pytest.mark.parametrize("entries", [("straße", "STRASSE"), ("İ", "i\u0307")])
def test_real_unicode_content_type_duplicates(
    minimal_package: bytes, entries: tuple[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    types = etree.fromstring(_member(minimal_package, _TYPES))
    for extension in entries:
        etree.SubElement(types, f"{{{_CT}}}Default", Extension=extension, ContentType="image/png")
    data = _rewrite(minimal_package, {_TYPES: etree.tostring(types)})
    _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


def _zip_offsets(data: bytes | bytearray, name: str) -> tuple[int, int, zipfile.ZipInfo]:
    with zipfile.ZipFile(BytesIO(data)) as archive:
        end = data.rindex(b"PK\x05\x06")
        central = struct.unpack_from("<I", data, end + 16)[0]
        for info in archive.infolist():
            assert data[central : central + 4] == b"PK\x01\x02"
            if info.filename == name:
                return info.header_offset, central, info
            central += 46 + sum(struct.unpack_from("<HHH", data, central + 28))
    raise AssertionError(f"Missing fixture entry {name}")


@pytest.mark.parametrize("payloads", [(b"binary\x00data",), (b"",), (b"one", b"two", b"three")])
def test_real_unreferenced_members(minimal_package: bytes, payloads: tuple[bytes, ...]) -> None:
    extras = tuple((f"word/media/extra{index}.bin", data) for index, data in enumerate(payloads))
    assert parse_docx(_rewrite(minimal_package, {}, extras), _MEMBER_LIMITS).text == _PRIVATE


@pytest.mark.parametrize(
    ("name", "method", "payload"),
    [
        ("orphan.bin", zipfile.ZIP_BZIP2, b"payload"),
        ("orphan.bin", zipfile.ZIP_LZMA, b"payload"),
        ("orphan/", zipfile.ZIP_BZIP2, b""),
    ],
    ids=["bzip2", "lzma", "directory"],
)
def test_real_unsupported_compression_opens_no_members(
    minimal_package: bytes,
    name: str,
    method: int,
    payload: bytes,
    caplog: pytest.LogCaptureFixture,
) -> None:
    data = _rewrite(minimal_package, {}, ((name, payload),), member_compression={name: method})
    with (
        patch.object(zipfile.ZipFile, "open", side_effect=_fail) as open_member,
        patch.object(docx, "Document", side_effect=_fail) as load_document,
    ):
        _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)
    open_member.assert_not_called()
    load_document.assert_not_called()


def test_real_bzip2_rejection_has_bounded_peak_memory(minimal_package: bytes) -> None:
    name = "orphan.bin"
    payload_size = 8 * 1024 * 1024
    data = _rewrite(
        minimal_package,
        {},
        ((name, bytes(payload_size)),),
        member_compression={name: zipfile.ZIP_BZIP2},
    )
    # Let the highly compressible fixture pass the earlier ratio check.
    limits = replace(_LIMITS, max_docx_ratio=payload_size)
    with pytest.raises(CorruptDocument) as caught:
        tracemalloc.start()
        try:
            parse_docx(data, limits)
        finally:
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
    assert caught.value.code == ErrorCode.CORRUPT_DOCUMENT
    assert peak < payload_size // 2


def test_real_bzip2_referenced_part(package: bytes, caplog: pytest.LogCaptureFixture) -> None:
    data = _rewrite(package, {}, member_compression={"word/styles.xml": zipfile.ZIP_BZIP2})
    _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


def test_real_unsupported_compression_precedes_required_parts(
    minimal_package: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    data = _rewrite(minimal_package, {_PACKAGE_RELS: None}, compression=zipfile.ZIP_BZIP2)
    required_rels = MagicMock(spec=str)
    with patch.object(docx_parser, "_PACKAGE_RELS", required_rels):
        _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)
    required_rels.__hash__.assert_not_called()


def test_real_mixed_stored_and_deflated_members(minimal_package: bytes) -> None:
    data = _rewrite(minimal_package, {}, member_compression={_MAIN: zipfile.ZIP_STORED})
    assert parse_docx(data, _LIMITS).text == _PRIVATE


@pytest.mark.parametrize("case", ["crc", "understated", "overstated", "truncated"])
def test_real_invalid_unreferenced_member_stops_preflight(
    minimal_package: bytes,
    case: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = "word/media/pad.bin"
    payload = bytes(2 * 1024 * 1024 if case == "understated" else 8192)
    original = _rewrite(minimal_package, {}, ((target, payload), ("later.bin", b"later")))
    local, central, info = _zip_offsets(original, target)
    data = bytearray(original)
    if case == "crc":
        struct.pack_into("<I", data, local + 14, info.CRC ^ 1)
        struct.pack_into("<I", data, central + 16, info.CRC ^ 1)
    elif case in {"understated", "overstated"}:
        declared = 1024 if case == "understated" else len(payload) + 1
        struct.pack_into("<I", data, local + 22, declared)
        struct.pack_into("<I", data, central + 24, declared)
    else:
        compressed_size = info.compress_size // 2
        struct.pack_into("<I", data, local + 18, compressed_size)
        struct.pack_into("<I", data, central + 20, compressed_size)

    if case == "overstated":
        # zipfile returns the shorter stream without raising when its CRC matches.
        assert _member(bytes(data), target) == payload

    opened = []
    original_open = zipfile.ZipFile.open

    def record_open(archive: zipfile.ZipFile, name: str | zipfile.ZipInfo) -> zipfile.ZipExtFile:
        opened.append(name.filename if isinstance(name, zipfile.ZipInfo) else name)
        return original_open(archive, name)

    with zipfile.ZipFile(BytesIO(original)) as archive:
        expected_order = archive.namelist()[:-1]
    monkeypatch.setattr(zipfile.ZipFile, "open", record_open)
    monkeypatch.setattr(docx, "Document", _fail)
    _safe_failure(bytes(data), CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog, _MEMBER_LIMITS)
    assert opened == expected_order


def test_real_known_limitation_understated_deflate_size_with_prefix_crc(
    minimal_package: bytes,
) -> None:
    target = "word/media/pad.bin"
    payload = bytes(128 * 1024)
    declared = 1024
    data = bytearray(_rewrite(minimal_package, {}, ((target, payload),)))
    local, central, _ = _zip_offsets(data, target)
    prefix = payload[:declared]
    struct.pack_into("<I", data, local + 14, zlib.crc32(prefix))
    struct.pack_into("<I", data, central + 16, zlib.crc32(prefix))
    struct.pack_into("<I", data, local + 22, declared)
    struct.pack_into("<I", data, central + 24, declared)
    with zipfile.ZipFile(BytesIO(data)) as archive, archive.open(target) as member:
        assert member.read(64 * 1024) == prefix
        assert member.read(64 * 1024) == b""
    assert parse_docx(bytes(data), _MEMBER_LIMITS).text == _PRIVATE


def test_mocked_actual_member_total_limit_stops_reading(
    minimal_package: bytes, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = "word/media/pad.bin"
    chunk_size = 64 * 1024
    payload = bytes(4 * chunk_size)
    data = _rewrite(minimal_package, {}, ((target, payload),))
    with zipfile.ZipFile(BytesIO(minimal_package)) as archive:
        preceding_bytes = sum(info.file_size for info in archive.infolist())
    limits = replace(_LIMITS, max_docx_uncompressed_bytes=preceding_bytes + len(payload))
    verify = docx_parser._verify_members
    original_read = zipfile.ZipExtFile.read
    read_sizes = []

    def with_lower_limit(
        archive: zipfile.ZipFile, members: list[zipfile.ZipInfo], limits: IngestionLimits
    ) -> None:
        lower_limit = preceding_bytes + 2 * chunk_size - 1
        verify(archive, members, replace(limits, max_docx_uncompressed_bytes=lower_limit))

    def record_read(stream: zipfile.ZipExtFile, size: int = -1) -> bytes:
        chunk = original_read(stream, size)
        if stream.name == target:
            assert size == chunk_size
            read_sizes.append(len(chunk))
        return chunk

    monkeypatch.setattr(docx_parser, "_verify_members", with_lower_limit)
    monkeypatch.setattr(zipfile.ZipExtFile, "read", record_read)
    monkeypatch.setattr(docx, "Document", _fail)
    _safe_failure(data, ResourceLimitExceeded, ErrorCode.ZIP_LIMIT, caplog, limits)
    assert read_sizes == [chunk_size, chunk_size]


@pytest.mark.parametrize(
    "case", ["local-name", "method", "prepend", "prepend-signature", "deflate"]
)
def test_real_adversarial_zip_headers(
    minimal_package: bytes, case: str, caplog: pytest.LogCaptureFixture
) -> None:
    original = minimal_package
    if case in {"local-name", "method"}:
        # An unreferenced binary part isolates preflight from the python-docx loader.
        original = _rewrite(original, {}, (("orphan.bin", b"payload"),))
    target = "orphan.bin" if case in {"local-name", "method"} else _MAIN
    local, central, info = _zip_offsets(original, target)
    data = bytearray(original)
    if case == "local-name":
        data[local + 30] ^= 1
    elif case == "method":
        struct.pack_into("<H", data, central + 10, 99)
    elif case in {"prepend", "prepend-signature"}:
        prefix = b"prefix" if case == "prepend" else b"PK\x03\x04prefix"
        data[:0] = prefix
        with zipfile.ZipFile(BytesIO(data)) as archive:
            assert min(entry.header_offset for entry in archive.infolist()) == len(prefix)
    else:
        compressed_size = info.compress_size // 2
        struct.pack_into("<I", data, local + 18, compressed_size)
        struct.pack_into("<I", data, central + 20, compressed_size)
        offset = local + 30 + sum(struct.unpack_from("<HH", data, local + 26))
        inflater = zlib.decompressobj(-zlib.MAX_WBITS)
        inflater.decompress(data[offset : offset + compressed_size])
        assert not inflater.eof
    _safe_failure(bytes(data), CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


def test_real_zip_appended_data(minimal_package: bytes) -> None:
    data = minimal_package + b"synthetic trailer after EOCD"
    # zipfile searches backward for the EOCD and tolerates this short trailer.
    with zipfile.ZipFile(BytesIO(data)) as archive:
        assert archive.read(_MAIN) == _member(minimal_package, _MAIN)
    assert parse_docx(data, _LIMITS).text == _PRIVATE


def test_real_zip64(minimal_package: bytes) -> None:
    stream = BytesIO()
    with (
        zipfile.ZipFile(BytesIO(minimal_package)) as original,
        zipfile.ZipFile(stream, "w", allowZip64=True) as archive,
    ):
        for name in original.namelist():
            with archive.open(zipfile.ZipInfo(name), "w", force_zip64=True) as member:
                member.write(original.read(name))
    data = stream.getvalue()
    local, _, _ = _zip_offsets(data, _MAIN)
    assert struct.unpack_from("<II", data, local + 18) == (0xFFFFFFFF, 0xFFFFFFFF)
    assert parse_docx(data, _LIMITS).text == _PRIVATE


def test_real_zip_underdeclared_file_size(
    minimal_package: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    xml = _member(minimal_package, _MAIN).replace(_PRIVATE.encode(), b"A" * 9000)
    original = _rewrite(minimal_package, {_MAIN: xml}, compression=zipfile.ZIP_STORED)
    data = bytearray(original)
    local, central, info = _zip_offsets(data, _MAIN)
    declared = info.file_size - 1
    struct.pack_into("<I", data, local + 22, declared)
    struct.pack_into("<I", data, central + 24, declared)
    with zipfile.ZipFile(BytesIO(data)) as archive, archive.open(_MAIN) as member:
        prefix = member.read(16)
        assert prefix == xml[:16]
        assert len(prefix) <= declared
        with pytest.raises(zipfile.BadZipFile, match="Bad CRC"):
            member.read()
    _safe_failure(bytes(data), CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)

    # Matching the CRC to the prefix exposes the full capped output.
    prefix_crc = zlib.crc32(xml[:declared])
    struct.pack_into("<I", data, local + 14, prefix_crc)
    struct.pack_into("<I", data, central + 16, prefix_crc)
    assert _member(bytes(data), _MAIN) == xml[:declared]


def _add_relationship(root: etree._Element, rel_id: str, kind: str, target: str) -> None:
    etree.SubElement(root, f"{{{_REL}}}Relationship", Id=rel_id, Type=kind, Target=target)


@pytest.mark.parametrize("target", [_MAIN, "word/media/probe.png"])
def test_real_zip_crc_mismatch(
    minimal_package: bytes, target: str, caplog: pytest.LogCaptureFixture
) -> None:
    original = minimal_package
    if target != _MAIN:
        types = etree.fromstring(_member(original, _TYPES))
        etree.SubElement(types, f"{{{_CT}}}Default", Extension="png", ContentType="image/png")
        relationships = etree.Element(f"{{{_REL}}}Relationships")
        _add_relationship(relationships, "rIdImage", RT.IMAGE, "media/probe.png")
        original = _rewrite(
            original,
            {_TYPES: etree.tostring(types)},
            ((_RELS, etree.tostring(relationships)), (target, b"synthetic image bytes")),
        )
    data = bytearray(original)
    local, central, info = _zip_offsets(data, target)
    struct.pack_into("<I", data, local + 14, info.CRC ^ 1)
    struct.pack_into("<I", data, central + 16, info.CRC ^ 1)
    with pytest.raises(zipfile.BadZipFile, match="Bad CRC"):
        _member(bytes(data), target)
    _safe_failure(bytes(data), CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


@pytest.mark.parametrize("names", [("x", "x"), ("x", "X"), ("straße", "STRASSE")])
def test_real_zip_duplicate_names(
    minimal_package: bytes, names: tuple[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Duplicate name", category=UserWarning)
        data = _rewrite(minimal_package, {}, tuple((name, b"") for name in names))
    _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


@pytest.mark.parametrize("circular", [False, True], ids=["missing-target", "cycle"])
def test_real_internal_relationships(
    minimal_package: bytes, circular: bool, caplog: pytest.LogCaptureFixture
) -> None:
    rels = etree.Element(f"{{{_REL}}}Relationships")
    kind = "urn:localmind:test:custom"
    _add_relationship(rels, "rIdCustom", kind, "first.xml")
    extras = [(_RELS, etree.tostring(rels))]
    if circular:
        for source, target in (("first.xml", "second.xml"), ("second.xml", "first.xml")):
            part_rels = etree.Element(f"{{{_REL}}}Relationships")
            _add_relationship(part_rels, "rIdNext", kind, target)
            extras.extend(
                ((f"word/{source}", b"<custom/>"),
                 (f"word/_rels/{source}.rels", etree.tostring(part_rels)))
            )
    types = etree.fromstring(_member(minimal_package, _TYPES))
    etree.SubElement(types, f"{{{_CT}}}Default", Extension="xml", ContentType="application/xml")
    data = _rewrite(minimal_package, {_TYPES: etree.tostring(types)}, tuple(extras))
    if circular:
        assert parse_docx(data, _LIMITS).text == _PRIVATE
    else:
        _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


@pytest.mark.parametrize("encoding", [b"bogus", b"UTF-16"])
def test_real_xml_invalid_encoding(
    minimal_package: bytes, encoding: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    xml = b'<?xml version="1.0" encoding="' + encoding + b'"?>'
    xml += _member(minimal_package, _MAIN)
    _safe_failure(
        _rewrite(minimal_package, {_MAIN: xml}), CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog
    )


def test_real_xml_depth_limit(minimal_package: bytes, caplog: pytest.LogCaptureFixture) -> None:
    content = "<w:customXml>" * 300 + _p(_PRIVATE) + "</w:customXml>" * 300
    data = _body(minimal_package, content)
    with pytest.raises(etree.XMLSyntaxError, match="Excessive depth"):
        etree.fromstring(_member(data, _MAIN), etree.XMLParser(huge_tree=False))
    _safe_failure(data, CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog)


def test_real_xml_text_node_limit(minimal_package: bytes, caplog: pytest.LogCaptureFixture) -> None:
    started = perf_counter()
    xml = _member(minimal_package, _MAIN).replace(_PRIVATE.encode(), b"A" * 10_000_001)
    data = _rewrite(minimal_package, {_MAIN: xml}, compression=zipfile.ZIP_STORED)
    # Streaming to EOF enforces the libxml2 limit here. The DOCX preflight only
    # consumes the prolog, and this libxml2 accepts the node in its tree parser.
    with pytest.raises(etree.XMLSyntaxError, match="huge text node|Text node too long"):
        list(etree.iterparse(BytesIO(xml), events=("start",), huge_tree=False))
    _safe_failure(
        data,
        ResourceLimitExceeded,
        ErrorCode.TOO_MUCH_TEXT,
        caplog,
        replace(_LIMITS, max_document_chars=32),
    )
    if perf_counter() - started > 2:
        pytest.skip("Stored text-node fixture exceeded the two-second budget")


def test_real_excluded_ancestors(minimal_package: bytes) -> None:
    inline = (
        f"<w:del><w:ins>{_run('hidden')}</w:ins></w:del>"
        f"<w:del><w:hyperlink><w:ins>{_run('hidden')}</w:ins></w:hyperlink></w:del>"
        f"<w:ins>{_run('keep')}<w:del>{_run('hidden')}</w:del>{_run(' me')}</w:ins>"
        + _sdt(f"<w:ins>{_run('hidden')}</w:ins>", placeholder=True)
    )
    nested = _sdt(_p("outer") + _sdt(_p("hidden"), placeholder=True) + _p("after"))
    data = _body(minimal_package, f"<w:p>{inline}</w:p>{nested}")
    assert parse_docx(data, _LIMITS).text == "keep me\n\nouter\n\nafter"


def test_real_combined_horizontal_and_vertical_merges(minimal_package: bytes) -> None:
    lead = (
        "<w:tc><w:tcPr><w:hMerge w:val='restart'/><w:gridSpan w:val='2'/>"
        f"<w:vMerge w:val='restart'/></w:tcPr>{_p('lead')}</w:tc>"
    )
    horizontal = f"<w:tc><w:tcPr><w:hMerge/></w:tcPr>{_p('hidden horizontal')}</w:tc>"
    vertical = f"<w:tc><w:tcPr><w:vMerge/></w:tcPr>{_p('hidden vertical')}</w:tc>"
    body = _table(lead + horizontal + _cell(_p("first")), vertical + _cell(_p("second")))
    assert parse_docx(_body(minimal_package, body), _LIMITS).text == "lead | first\nsecond"


def test_real_heading_level_uses_style_name(package: bytes) -> None:
    styles = etree.fromstring(_member(package, "word/styles.xml"))
    # Replace the other heading-2 style to isolate the custom ID.
    for style in styles.findall(f"{{{_W}}}style"):
        if style.get(f"{{{_W}}}styleId") in {"Heading1", "Heading2", "Title"}:
            styles.remove(style)
    paragraphs = []
    for style_id, name in (("Title", "Title"), ("Heading1", "My Heading"), ("X1", "heading 2")):
        style = etree.SubElement(styles, f"{{{_W}}}style", {f"{{{_W}}}styleId": style_id})
        etree.SubElement(style, f"{{{_W}}}name", {f"{{{_W}}}val": name})
        props = f'<w:pPr><w:pStyle w:val="{style_id}"/></w:pPr>'
        paragraphs.append(f"<w:p>{props}{_run(name)}</w:p>")
    data = _rewrite(
        _body(package, "".join(paragraphs)), {"word/styles.xml": etree.tostring(styles)}
    )
    blocks = parse_docx(data, _LIMITS).blocks
    assert [(block.kind, block.heading_level) for block in blocks] == [
        ("heading", 0), ("paragraph", None), ("heading", 2),
    ]


def test_real_altchunk_external_relationship_and_privacy(
    minimal_package: bytes, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    types = etree.fromstring(_member(minimal_package, _TYPES))
    etree.SubElement(types, f"{{{_CT}}}Default", Extension="html", ContentType="text/html")
    rels = etree.Element(f"{{{_REL}}}Relationships")
    rel_ns = RT.OFFICE_DOCUMENT.rsplit("/", 1)[0]
    _add_relationship(rels, "rIdChunk", f"{rel_ns}/aFChunk", "chunk.html")
    _add_relationship(rels, "rIdExternal", RT.HYPERLINK, "https://example.invalid/private")
    rels[-1].set("TargetMode", "External")
    content = (
        f"<w:p><w:ins>{_run('body')}</w:ins><w:hyperlink xmlns:r='{rel_ns}' "
        f"r:id='rIdExternal'>{_run(' link')}</w:hyperlink></w:p>"
        f"<w:altChunk xmlns:r='{rel_ns}' r:id='rIdChunk'/>"
        "<mc:AlternateContent><mc:Choice Requires='v'><v:textbox><w:txbxContent>"
        f"{_p(_PRIVATE)}</w:txbxContent></v:textbox></mc:Choice></mc:AlternateContent>"
        + _table(_cell(_p("table")))
    )
    data = _rewrite(
        _body(minimal_package, content),
        {_TYPES: etree.tostring(types)},
        ((_RELS, etree.tostring(rels)), ("word/chunk.html", f"<p>{_PRIVATE}</p>".encode())),
    )
    guarded = (
        (socket, ("socket",)),
        (subprocess, ("Popen", "run")),
        (os, ("open", "startfile")),
        (builtins, ("open",)),
        (io, ("open",)),
        (tempfile, ("TemporaryFile", "NamedTemporaryFile", "mkstemp", "mkdtemp")),
    )
    results = []
    for _ in range(2):
        with caplog.at_level("DEBUG"), monkeypatch.context() as guards:
            for module, names in guarded:
                for name in names:
                    if hasattr(module, name):
                        guards.setattr(module, name, _fail)
            results.append(parse_docx(data, _LIMITS))
    first, second = results
    assert first.text == "body link\n\ntable"
    assert first.warnings == second.warnings == ("DOCX_TEXTBOX_IGNORED", "DOCX_TRACKED_CHANGES")
    assert first.warnings == tuple(sorted(first.warnings))
    assert not caplog.records


@pytest.mark.parametrize("part", [_TYPES, _PACKAGE_RELS])
def test_real_external_dtd_ignores_local_file(
    minimal_package: bytes, part: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    dtd = tmp_path / "broken.dtd"
    dtd.write_bytes(b"<!ELEMENT malformed ( >")
    root = etree.fromstring(_member(minimal_package, part))
    declaration = f'<!DOCTYPE {etree.QName(root).localname} SYSTEM "{dtd.as_uri()}">'.encode()
    xml = declaration + etree.tostring(root)
    options = dict(resolve_entities=False, no_network=True, dtd_validation=False, huge_tree=False)
    events = list(etree.iterparse(BytesIO(xml), events=("start",), load_dtd=False, **options))
    assert events[0][1].getroottree().docinfo.system_url == dtd.as_uri()
    with pytest.raises(etree.XMLSyntaxError):
        list(etree.iterparse(BytesIO(xml), events=("start",), load_dtd=True, **options))
    _safe_failure(
        _rewrite(minimal_package, {part: xml}), CorruptDocument, ErrorCode.CORRUPT_DOCUMENT, caplog
    )


@pytest.mark.parametrize("part", [_TYPES, _PACKAGE_RELS])
def test_mocked_opc_doctype_rejected_before_full_parse(
    minimal_package: bytes, part: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = _member(minimal_package, part)
    root = etree.QName(etree.fromstring(original)).localname
    data = _rewrite(minimal_package, {part: f"<!DOCTYPE {root}>".encode() + original})
    with pytest.raises(CorruptDocument) as caught, monkeypatch.context() as guards:
        guards.setattr(docx_parser, "_read_xml", _fail)
        parse_docx(data, _LIMITS)
    assert caught.value.code == ErrorCode.CORRUPT_DOCUMENT


def test_real_deterministic_zip_and_xml_fuzz(minimal_package: bytes) -> None:
    rng = random.Random(20261209)  # noqa: S311 - reproducible test mutations
    xml = _member(minimal_package, _MAIN)
    corpus = []
    for case in range(200):
        mutated = bytearray(xml if case % 2 else minimal_package)
        for _ in range(rng.randint(1, 4)):
            mutated[rng.randrange(len(mutated))] ^= 1 << rng.randrange(8)
        data = bytes(mutated)
        corpus.append(_rewrite(minimal_package, {_MAIN: data}) if case % 2 else data)

    outcomes = []
    for _ in range(2):
        run: list[ParsedDocument | tuple[type[IngestionError], ErrorCode]] = []
        for data in corpus:
            try:
                result = parse_docx(data, _LIMITS)
            except IngestionError as error:
                assert error.__cause__ is None
                assert error.__context__ is None
                run.append((type(error), error.code))
            else:
                assert isinstance(result, ParsedDocument)
                run.append(result)
        outcomes.append(run)
    assert any(isinstance(result, ParsedDocument) for result in outcomes[0])
    assert any(isinstance(result, tuple) for result in outcomes[0])
    assert outcomes[0] == outcomes[1]
