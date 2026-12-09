"""Extract DOCX body text from bytes.

Empty cells and merged continuations leave no placeholders for omitted grid positions.
"""

import hashlib
import lzma
import re
import struct
import unicodedata
import zipfile
import zlib
from collections.abc import Iterator
from io import BytesIO
from typing import cast

import docx
from docx.document import Document
from docx.opc.constants import CONTENT_TYPE as CT
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.packuri import PackURI
from docx.opc.part import Part, XmlPart
from docx.oxml.ns import qn
from docx.oxml.text.run import CT_R
from lxml import etree  # type: ignore[import-untyped]

from ..errors import CorruptDocument, ErrorCode, ResourceLimitExceeded, UnsupportedFile
from ..models import BlockKind, IngestionLimits, ParsedDocument
from ..normalize import RawBlock, RawDocument, normalize_document, normalize_text

DOCX_PARSER_VERSION = "docx-1"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")
_CONTENT_TYPES = "[Content_Types].xml"
_PACKAGE_RELS = "_rels/.rels"
_CT_NS = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_UNSUPPORTED_MAIN_TYPES = {
    "application/vnd.ms-word.document.macroEnabled.main+xml",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml",
    "application/vnd.ms-word.template.macroEnabledTemplate.main+xml",
}
_ZIP_ERRORS = (zipfile.BadZipFile, ValueError, OSError, EOFError, struct.error, OverflowError)
_ZIP_READ_ERRORS = (RuntimeError, NotImplementedError, zlib.error, lzma.LZMAError)
_CHUNK = 64 * 1024
_WORD_NS = qn("w:t").removesuffix("t")
_VAL = qn("w:val")
_INLINE_CONTAINERS = {"hyperlink", "ins", "moveTo", "smartTag", "fldSimple"}
_TRACKED_TAGS = tuple(qn(f"w:{name}") for name in ("ins", "del", "moveFrom", "moveTo"))
_OMITTED_PARTS = {
    CT.WML_HEADER: "DOCX_HEADER_FOOTER_OMITTED",
    CT.WML_FOOTER: "DOCX_HEADER_FOOTER_OMITTED",
    CT.WML_FOOTNOTES: "DOCX_NOTES_OMITTED",
    CT.WML_ENDNOTES: "DOCX_NOTES_OMITTED",
    CT.WML_COMMENTS: "DOCX_COMMENTS_OMITTED",
}
_HEADING_LEVELS = {"title": 0, **{f"heading {level}": level for level in range(1, 10)}}


def _read_xml(data: bytes) -> etree._Element:
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
    )
    return etree.fromstring(data, parser)


def _content_type_maps(
    root: etree._Element, tag: str, key: str
) -> tuple[dict[str, str], dict[str, str]]:
    if root.tag != f"{_CT_NS}Types":
        raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None
    lowered: dict[str, str] = {}
    folded: dict[str, str] = {}
    for entry in root.findall(f"{_CT_NS}{tag}"):
        value = entry.get(key, "")
        content_type = entry.get("ContentType")
        lower_key, folded_key = value.lower(), value.casefold()
        if not value or not content_type or lower_key in lowered or folded_key in folded:
            raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None
        lowered[lower_key] = folded[folded_key] = content_type
    return lowered, folded


def _effective_type(
    partname: PackURI,
    overrides: tuple[dict[str, str], dict[str, str]],
    defaults: tuple[dict[str, str], dict[str, str]],
) -> str:
    # python-docx uses lower(); package preflight also requires an unambiguous casefold lookup.
    extension = partname.ext
    lowered = overrides[0].get(partname.lower(), defaults[0].get(extension.lower(), ""))
    folded = overrides[1].get(partname.casefold(), defaults[1].get(extension.casefold(), ""))
    if lowered != folded:
        raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None
    return lowered


def _reject_doctype(archive: zipfile.ZipFile, name: str) -> None:
    with archive.open(name) as stream:
        prolog = etree.iterparse(
            stream,
            events=("start",),
            resolve_entities=False,
            no_network=True,
            load_dtd=False,
            dtd_validation=False,
            huge_tree=False,
        )
        _, root = next(prolog)
        info = root.getroottree().docinfo
        if info.doctype or info.internalDTD is not None or info.externalDTD is not None:
            raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None


def _resolve_main_part(archive: zipfile.ZipFile, names: set[str]) -> PackURI:
    root = _read_xml(archive.read(_PACKAGE_RELS))
    if root.tag != f"{_REL_NS}Relationships":
        raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None
    relationships = [
        rel
        for rel in root.findall(f"{_REL_NS}Relationship")
        if rel.get("Type") == RT.OFFICE_DOCUMENT
    ]
    if len(relationships) != 1 or relationships[0].get("TargetMode") == "External":
        raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None
    target: str = relationships[0].get("Target", "").removeprefix("/")
    if (
        any(char in "\\:?#%" or unicodedata.category(char) == "Cc" for char in target)
        or any(segment in ("", ".", "..") for segment in target.split("/"))
        or target not in names
    ):
        raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None
    # PackURI.from_rel_ref joins against "/" and applies POSIX abspath.
    # With the segments validated above, both relative and absolute targets resolve here.
    return PackURI(f"/{target}")


def _verify_members(
    archive: zipfile.ZipFile, members: list[zipfile.ZipInfo], limits: IngestionLimits
) -> None:
    # zipfile validates CRC over the bytes it exposes, which are capped at file_size.
    # Logical EOF does not prove the compressed stream completed or consumed all its input.
    total = 0
    for info in members:
        if info.is_dir():
            continue
        actual = 0
        with archive.open(info) as stream:
            while chunk := stream.read(_CHUNK):
                actual += len(chunk)
                total += len(chunk)
                if total > limits.max_docx_uncompressed_bytes:
                    raise ResourceLimitExceeded(ErrorCode.ZIP_LIMIT) from None
        if actual != info.file_size:
            raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None


def _check_archive(archive: zipfile.ZipFile, data: bytes, limits: IngestionLimits) -> PackURI:
    members = archive.infolist()
    if (
        len(members) > limits.max_docx_entries
        or sum(member.file_size for member in members) > limits.max_docx_uncompressed_bytes
        or any(
            member.file_size > 1024 * 1024
            and member.file_size / max(member.compress_size, 1) > limits.max_docx_ratio
            for member in members
        )
    ):
        raise ResourceLimitExceeded(ErrorCode.ZIP_LIMIT) from None

    seen: set[str] = set()
    for member in members:
        # ZipInfo.filename can already be truncated at a NUL or have Windows slashes replaced.
        name = member.orig_filename
        folded = name.casefold()
        if (
            name.startswith("/")
            or _DRIVE_PREFIX.match(name)
            or "\\" in name
            or any(ord(char) < 0x20 for char in name)
            or any(segment in ("", ".", "..") for segment in name.removesuffix("/").split("/"))
            or folded in seen
        ):
            raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None
        seen.add(folded)

    if any(member.flag_bits & 1 for member in members):
        raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None
    # Word uses stored and deflated entries. zipfile decompresses bzip2 and LZMA
    # without a per-call output bound.
    if any(
        member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
        for member in members
    ):
        raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None
    names = {member.filename for member in members if not member.is_dir()}
    if _CONTENT_TYPES not in names or _PACKAGE_RELS not in names:
        raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None

    # Reject prefixes and verify member data before XML preflight.
    # Check both OPC prologs before parsing them, then scan parts before classifying the main type.
    if not data.startswith(b"PK\x03\x04") or min(member.header_offset for member in members) != 0:
        raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None
    _verify_members(archive, members, limits)

    _reject_doctype(archive, _CONTENT_TYPES)
    _reject_doctype(archive, _PACKAGE_RELS)
    types = _read_xml(archive.read(_CONTENT_TYPES))
    overrides = _content_type_maps(types, "Override", "PartName")
    defaults = _content_type_maps(types, "Default", "Extension")
    for member in members:
        if member.is_dir():
            continue
        name = member.filename
        content_type = _effective_type(PackURI(f"/{name}"), overrides, defaults).casefold()
        if name in {_CONTENT_TYPES, _PACKAGE_RELS}:
            continue
        if (
            name.casefold().endswith((".rels", ".xml"))
            or content_type.endswith("+xml")
            or content_type in {"application/xml", "text/xml"}
        ):
            _reject_doctype(archive, name)

    partname = _resolve_main_part(archive, names)
    content_type = _effective_type(partname, overrides, defaults)
    if content_type in _UNSUPPORTED_MAIN_TYPES:
        raise UnsupportedFile(ErrorCode.UNSUPPORTED_TYPE) from None
    if content_type != CT.WML_DOCUMENT_MAIN:
        raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None
    return partname


def _preflight(data: bytes, limits: IngestionLimits) -> PackURI:
    if len(data) > limits.max_file_bytes:
        raise ResourceLimitExceeded(ErrorCode.FILE_TOO_LARGE) from None
    if data.startswith(_OLE_MAGIC):
        raise UnsupportedFile(ErrorCode.LEGACY_OR_ENCRYPTED_OFFICE) from None
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            return _check_archive(archive, data, limits)
    except (*_ZIP_ERRORS, *_ZIP_READ_ERRORS, etree.LxmlError, StopIteration):
        pass
    raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None


def _enter(depth: int) -> int:
    if depth >= 64:
        raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None
    return depth + 1


def _children(
    parent: etree._Element,
    depth: int,
    wanted: set[str],
    transparent: set[str] | None = None,
) -> Iterator[tuple[str, etree._Element, int]]:
    """Yield direct content in order through the wrappers allowed in this context."""
    for child in parent:
        tag = child.tag
        if not isinstance(tag, str) or not tag.startswith(_WORD_NS):
            continue
        name = tag[len(_WORD_NS) :]
        if name in wanted:
            yield name, child, depth if name in {"p", "r"} else _enter(depth)
        elif name == "sdt" and child.find(f"{qn('w:sdtPr')}/{qn('w:showingPlcHdr')}") is None:
            wrapper_depth = _enter(depth)
            content = child.find(qn("w:sdtContent"))
            if content is not None:
                yield from _children(content, _enter(wrapper_depth), wanted, transparent)
        elif name == "customXml" or (transparent is not None and name in transparent):
            yield from _children(child, _enter(depth), wanted, transparent)


def _is_survivor(char: str) -> bool:
    # Hangul vowel and trailing jamo can compose despite having combining class zero.
    point = ord(char)
    return (
        unicodedata.category(char)[0] in "LN"
        and unicodedata.combining(char) == 0
        and not (0x1160 <= point <= 0x11FF or 0xD7B0 <= point <= 0xD7FF)
    )


class _Budget:
    """Lower bound on normalized length while extracting run text."""

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._length = 0
        self._block_has_survivor = False

    def start_block(self) -> None:
        self._block_has_survivor = False

    def add(self, fragment: str) -> None:
        for char in fragment:
            if not _is_survivor(char):
                continue
            if not self._block_has_survivor:
                if self._length:
                    self._length += 2
                self._block_has_survivor = True
            self._length += 1
            if self._length > self._limit:
                raise ResourceLimitExceeded(ErrorCode.TOO_MUCH_TEXT) from None


def _paragraph_text(paragraph: etree._Element, depth: int, budget: _Budget) -> str:
    fragments: list[str] = []
    for _, run, _ in _children(paragraph, depth, {"r"}, _INLINE_CONTAINERS):
        fragment = cast(CT_R, run).text
        budget.add(fragment)
        fragments.append(fragment)
    return "".join(fragments)


def _is_merge_continuation(cell: etree._Element) -> bool:
    for name in ("vMerge", "hMerge"):
        merge = cell.find(f"{qn('w:tcPr')}/{qn(f'w:{name}')}")
        if merge is not None and merge.get(_VAL, "continue") == "continue":
            return True
    return False


def _table_rows(table: etree._Element, depth: int, budget: _Budget) -> Iterator[list[str]]:
    for _, row, row_depth in _children(table, depth, {"tr"}):
        cells: list[str] = []
        for _, cell, cell_depth in _children(row, row_depth, {"tc"}):
            if _is_merge_continuation(cell):
                continue
            pieces: list[str] = []
            for name, element, block_depth in _children(cell, cell_depth, {"p", "tbl"}):
                if name == "p":
                    text = (
                        _paragraph_text(element, block_depth, budget)
                        .replace("\r", " ")
                        .replace("\n", " ")
                    )
                    if text.strip():
                        pieces.append(text)
                else:
                    pieces.extend(
                        " ".join(nested_cells)
                        for nested_cells in _table_rows(element, block_depth, budget)
                    )
            if pieces:
                cells.append(" ".join(pieces))
        if cells:
            yield cells


def _part_root(part: Part) -> etree._Element:
    if isinstance(part, XmlPart):
        return part.element
    return _read_xml(part.blob)


def _heading_styles(document: Document) -> dict[str, int]:
    try:
        part = document.part.part_related_by(RT.STYLES)
    except KeyError:
        return {}
    levels: dict[str, int] = {}
    for style in _part_root(part).findall(qn("w:style")):
        style_id = style.get(qn("w:styleId"))
        name = style.find(qn("w:name"))
        if style_id is not None and name is not None:
            level = _HEADING_LEVELS.get(name.get(_VAL, "").casefold())
            if level is not None:
                levels[style_id] = level
    return levels


def _warnings(document: Document, body: etree._Element) -> tuple[str, ...]:
    warnings: set[str] = set()
    if next(body.iter(*_TRACKED_TAGS), None) is not None:
        warnings.add("DOCX_TRACKED_CHANGES")
    textbox_tags = (qn("w:txbxContent"), "{urn:schemas-microsoft-com:vml}txbxContent")
    if next(body.iter(*textbox_tags), None) is not None:
        warnings.add("DOCX_TEXTBOX_IGNORED")
    for part in document.part.package.iter_parts():
        warning = _OMITTED_PARTS.get(part.content_type)
        if (
            warning is not None
            and warning not in warnings
            and any(
                element.text and element.text.strip()
                for element in _part_root(part).iter(qn("w:t"))
            )
        ):
            warnings.add(warning)
    return tuple(sorted(warnings))


def _extract(document: Document, limits: IngestionLimits) -> RawDocument:
    body = document.element.body
    if body is None:
        raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None
    heading_styles = _heading_styles(document)
    blocks: list[RawBlock] = []
    document_chars = 0
    budget = _Budget(limits.max_document_chars)
    for name, element, depth in _children(body, 0, {"p", "tbl"}):
        budget.start_block()
        if name == "tbl":
            text = "\n".join(" | ".join(cells) for cells in _table_rows(element, depth, budget))
            block = RawBlock("table", None, None, text)
        else:
            style = element.find(f"{qn('w:pPr')}/{qn('w:pStyle')}")
            level = heading_styles.get(style.get(_VAL, "")) if style is not None else None
            kind: BlockKind = "paragraph" if level is None else "heading"
            block = RawBlock(kind, None, level, _paragraph_text(element, depth, budget))
        normalized = normalize_text(block.text)
        if normalized:
            document_chars += len(normalized) + (2 if document_chars else 0)
            if document_chars > limits.max_document_chars:
                raise ResourceLimitExceeded(ErrorCode.TOO_MUCH_TEXT) from None
        blocks.append(block)
    return RawDocument("docx", tuple(blocks), warnings=_warnings(document, body))


def parse(data: bytes, limits: IngestionLimits) -> RawDocument:
    """Read a DOCX package and return its body blocks before normalization."""
    partname = _preflight(data, limits)
    try:
        document = docx.Document(BytesIO(data))
        if str(document.part.partname) != partname:
            raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None
        return _extract(document, limits)
    except (
        *_ZIP_ERRORS,
        *_ZIP_READ_ERRORS,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        etree.LxmlError,
        RecursionError,
    ):
        pass
    raise CorruptDocument(ErrorCode.CORRUPT_DOCUMENT) from None


def parse_docx(data: bytes, limits: IngestionLimits) -> ParsedDocument:
    """Parse and normalize a DOCX and hash its original bytes."""
    return normalize_document(
        parse(data, limits),
        source_sha256=hashlib.sha256(data).hexdigest(),
        parser_version=DOCX_PARSER_VERSION,
        limits=limits,
    )
