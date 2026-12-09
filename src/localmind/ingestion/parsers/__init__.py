"""Document parser entry points."""

from .docx import DOCX_PARSER_VERSION, parse_docx
from .pdf import PDF_PARSER_VERSION, parse_pdf
from .txt import TXT_PARSER_VERSION, parse_txt

__all__ = [
    "DOCX_PARSER_VERSION",
    "PDF_PARSER_VERSION",
    "TXT_PARSER_VERSION",
    "parse_docx",
    "parse_pdf",
    "parse_txt",
]
