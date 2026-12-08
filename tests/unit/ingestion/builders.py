"""Deterministic, synthetic PDF fixtures built with only the standard library."""

import zlib
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class PageSpec:
    lines: tuple[str, ...] = ()
    to_unicode: bool = False
    image: bool = False
    flate: bool = False


def _stream(data: bytes, attributes: bytes = b"") -> bytes:
    return b"<< /Length %d %s >>\nstream\n%s\nendstream" % (len(data), attributes, data)


def _text(spec: PageSpec) -> tuple[bytes, bytes | None]:
    if not spec.lines:
        return b"", None
    cmap = None
    if spec.to_unicode:
        codes = {char: index for index, char in enumerate(dict.fromkeys("".join(spec.lines)), 33)}
        entries = b"\n".join(
            b"<%02X> <%s>" % (code, char.encode("utf-16-be").hex().encode("ascii"))
            for char, code in codes.items()
        )
        cmap = (
            b"/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
            b"/CIDSystemInfo << /Registry (Synthetic) /Ordering (Test) /Supplement 0 >> def\n"
            b"/CMapName /Synthetic def\n/CMapType 2 def\n"
            b"1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
            b"%d beginbfchar\n%s\nendbfchar\n"
            b"endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend"
        ) % (len(codes), entries)
        operands = [
            b"<" + bytes(codes[char] for char in line).hex().encode("ascii") + b"> Tj"
            for line in spec.lines
        ]
    else:
        operands = []
        for line in spec.lines:
            encoded = line.encode("ascii")
            escaped = encoded.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
            operands.append(b"(" + escaped + b") Tj")
    return b"BT /F1 12 Tf 10 90 Td 14 TL\n" + b"\nT*\n".join(operands) + b"\nET\n", cmap


def build_pdf(
    pages: Sequence[PageSpec],
    *,
    encrypt: bytes | None = None,
    startxref_adjustment: int = 0,
    flate_xref: bool = False,
) -> bytes:
    """Build a PDF with small page streams and classic or compressed cross-references."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    kids = []
    for spec in pages:
        content, cmap = _text(spec)
        resources = b""
        if spec.lines:
            font = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica"
            if cmap is not None:
                font += b" /ToUnicode %d 0 R" % add(_stream(cmap))
            resources += b" /Font << /F1 %d 0 R >>" % add(font + b" >>")
        if spec.image:
            image = add(
                _stream(
                    b"\x80",
                    b"/Type /XObject /Subtype /Image /Width 1 /Height 1 "
                    b"/ColorSpace /DeviceGray /BitsPerComponent 8",
                )
            )
            resources += b" /XObject << /Im1 %d 0 R >>" % image
            content += b"q 1 0 0 1 0 0 cm /Im1 Do Q\n"
        stream = add(
            _stream(zlib.compress(content), b"/Filter /FlateDecode")
            if spec.flate
            else _stream(content)
        )
        page = add(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] "
            b"/Resources <<%s >> /Contents %d 0 R >>" % (resources, stream)
        )
        kids.append(b"%d 0 R" % page)
    objects[1] = b"<< /Type /Pages /Count %d /Kids [%s] >>" % (len(kids), b" ".join(kids))
    encryption = b" /Encrypt %d 0 R" % add(encrypt) if encrypt is not None else b""

    output = bytearray(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(b"%d 0 obj\n%s\nendobj\n" % (number, body))
    startxref = len(output)
    if flate_xref:
        xref_number = len(objects) + 1
        entries = b"\x00\x00\x00\x00\x00\xff\xff" + b"".join(
            b"\x01" + offset.to_bytes(4, "big") + b"\x00\x00" for offset in (*offsets, startxref)
        )
        attributes = b"/Type /XRef /W [1 4 2] /Size %d /Root 1 0 R /Filter /FlateDecode%s" % (
            xref_number + 1,
            encryption,
        )
        output.extend(
            b"%d 0 obj\n%s\nendobj\n"
            % (
                xref_number,
                _stream(zlib.compress(entries), attributes),
            )
        )
    else:
        output.extend(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
        for offset in offsets:
            output.extend(b"%010d 00000 n \n" % offset)
        output.extend(b"trailer\n<< /Size %d /Root 1 0 R%s >>\n" % (len(objects) + 1, encryption))
    output.extend(b"startxref\n%d\n%%%%EOF\n" % (startxref + startxref_adjustment))
    return bytes(output)
