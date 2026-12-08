"""Document parser entry points."""

from .pdf import PDF_PARSER_VERSION, parse_pdf
from .txt import TXT_PARSER_VERSION, parse_txt

__all__ = ["PDF_PARSER_VERSION", "TXT_PARSER_VERSION", "parse_pdf", "parse_txt"]
