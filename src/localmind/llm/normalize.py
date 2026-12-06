"""Extract final answers from Ollama message content."""

import re
from collections.abc import Iterator

REASONING_MODEL_PREFIXES = (
    "qwen3",
    "deepseek-r1",
    "qwq",
    "magistral",
    "phi4-reasoning",
    "cogito",
)

_FENCED_CODE = re.compile(
    r"^[ \t]*(?P<fence>`{3,})(?!`)[^`\r\n]*(?:\r?\n|\Z)"
    r".*?(?:^[ \t]*(?P=fence)`*[ \t]*(?=\r?$)|\Z)",
    re.MULTILINE | re.DOTALL,
)
_INLINE_CODE = re.compile(r"(?<!`)(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`)", re.DOTALL)
_THINK_TAG = re.compile(r"""<think(?:\s+(?:[^<>"']|"[^"]*"|'[^']*')*)?>|</think\s*>""", re.I)


def _tags_outside_inline_code(content: str, start: int, end: int) -> Iterator[re.Match[str]]:
    for span in _INLINE_CODE.finditer(content, start, end):
        yield from _THINK_TAG.finditer(content, start, span.start())
        start = span.end()
    yield from _THINK_TAG.finditer(content, start, end)


def _reasoning_tags(content: str) -> Iterator[re.Match[str]]:
    start = 0
    for fence in _FENCED_CODE.finditer(content):
        yield from _tags_outside_inline_code(content, start, fence.start())
        start = fence.end()
    yield from _tags_outside_inline_code(content, start, len(content))


def normalize_model_output(content: str, model: str) -> str:
    """Remove reasoning blocks whose delimiters appear outside Markdown code."""
    model_name = model.rsplit("/", 1)[-1].partition(":")[0].lower()
    strip_unmatched_prefix = model_name.startswith(REASONING_MODEL_PREFIXES)
    answer_parts: list[str] = []
    keep_from = 0
    depth = 0

    for tag in _reasoning_tags(content):
        if tag[0].startswith("</"):
            if depth:
                depth -= 1
                if depth == 0:
                    keep_from = tag.end()
            elif strip_unmatched_prefix:
                answer_parts.clear()
                keep_from = tag.end()
                strip_unmatched_prefix = False
        else:
            if depth == 0:
                answer_parts.append(content[keep_from : tag.start()])
            depth += 1

    if depth == 0:
        answer_parts.append(content[keep_from:])
    return "".join(answer_parts).strip()
