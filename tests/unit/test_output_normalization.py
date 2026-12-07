import pytest

from localmind.llm.normalize import normalize_model_output


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("Plain text\nwith  spacing.", "Plain text\nwith  spacing."),
        ("  <tHiNk note='a > b'>private\nreasoning</THINK >\nAnswer  ", "Answer"),
        ("Answer<think>unfinished reasoning", "Answer"),
        ("A<think>first</think>B<THINK>second</THINK>C<think>unfinished", "ABC"),
        ("<think>outer <think>inner</think> still private</think>Answer", "Answer"),
        ("<think>reasoning</think>", ""),
        (
            "<thinking>literal</thinking> <think-example>literal",
            "<thinking>literal</thinking> <think-example>literal",
        ),
    ],
)
def test_normalize_reasoning_blocks(content: str, expected: str) -> None:
    assert normalize_model_output(content, "llama3.1:8b") == expected


@pytest.mark.parametrize(
    "model",
    [
        "qwen3:4b",
        "registry:11434/team/Qwen3-Coder:latest",
        "deepseek-r1:8b",
        "qwq",
        "magistral:latest",
        "phi4-reasoning:plus",
        "cogito:3b",
    ],
)
def test_strips_unmatched_closing_tag_prefix_for_reasoning_models(model: str) -> None:
    content = "<think>first</think>private prose\n</tHiNk >A<think>second</think>B<think>unfinished"
    assert normalize_model_output(content, model) == "AB"


@pytest.mark.parametrize("model", ["llama3.1:8b", "qwen3/llama3.1:qwen3"])
def test_preserves_unmatched_closing_tag_for_other_models(model: str) -> None:
    content = "Reasoning-like prose\n</think>\nLOCALMIND_OK"
    assert normalize_model_output(content, model) == content


@pytest.mark.parametrize(
    "code",
    [
        "`<think>…</think>`",
        "``literal ` and <think>…</think>``",
        "```xml\n  <think>…</think>  \n```",
        "````xml\r\n```\r\n  <think>…</think>  \r\n````",
    ],
)
def test_preserves_code_while_removing_surrounding_reasoning(code: str) -> None:
    content = f"<think>private</think>\n{code}\n<think>also private</think>Answer"
    assert normalize_model_output(content, "qwen3:4b") == f"{code}\nAnswer"


def test_preserves_unterminated_fence_through_end_of_content() -> None:
    code = "```xml\n</think>\n<think>literal without a closing tag"
    assert normalize_model_output(f"<think>private</think>\n{code}", "qwen3:4b") == code


def test_code_tags_do_not_open_or_close_reasoning_blocks() -> None:
    content = "`<think>` private prefix </think>Answer<think>private `</think>` still private"
    assert normalize_model_output(content, "qwen3:4b") == "Answer"


def test_unmatched_inline_backtick_leaves_following_tag_in_prose() -> None:
    content = "Answer ` with a literal backtick<think>private</think>"
    assert normalize_model_output(content, "qwen3:4b") == "Answer ` with a literal backtick"


@pytest.mark.parametrize("model", ["qwen3:4b", "qwen2.5:7b-instruct"])
def test_legitimate_role_labels_and_transcripts_are_kept(model: str) -> None:
    """No broad label filter: a transcript or code example the user asked for must survive.

    Unwanted role labels from a model are steered by the system prompt (best effort), not by
    deleting text that may be legitimate.
    """
    content = (
        "Example dialogue:\nUser: What is 2+2?\nAssistant: 4\n\n"
        "```python\nprint('User:', name)\nprint('Assistant:', reply)\n```"
    )
    assert normalize_model_output(content, model) == content
