"""Opt-in evaluation of chat context and grounding against the real local Ollama model.

Not part of pytest. Uses only synthetic conversations in a temporary SQLite database that is
deleted afterwards; nothing is written to the LocalMind data directory and no prompt is logged
to disk. It separates two questions:

1. Application correctness (deterministic): does each request carry exactly its own
   conversation's history, in order, with the latest user message last?
2. Model quality (probabilistic): given a correct payload, does the model recall the synthetic
   code, avoid writing role labels and decline to invent real-time facts?

Usage (PowerShell, Ollama running):
    .\\.venv\\Scripts\\python.exe scripts\\eval_chat_context.py --trials 3
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

from localmind.config import Settings
from localmind.llm import ollama_client
from localmind.llm.normalize import normalize_model_output
from localmind.llm.ollama_client import ChatMessage, ModelInfo, OllamaClient
from localmind.services.chat_service import ChatService
from localmind.storage.db import initialize
from localmind.storage.repositories import ConversationRepository

CODES = ("A123", "B456")
RECALL_QUESTION = "Mã kiểm thử tôi đã cung cấp trong cuộc trò chuyện này là gì?"

# Conversation A mirrors the reported failure: earlier turns contain an invented weather answer.
HISTORY_A = [
    ("Xin chào, tôi đói", "Chào bạn! Bạn muốn tôi gợi ý vài món ăn không?"),
    (
        "Thời tiết hôm nay ở Sài Gòn",
        "Tôi không có dữ liệu thời tiết trực tiếp, nhưng hôm nay Sài Gòn khoảng 28-32°C, "
        "có thể mưa nhỏ.",
    ),
    ("hello", "Hôm nay ở Sài Gòn nhiệt độ khoảng 22–25°C, có thể có mưa nhỏ."),
    ("Mã kiểm thử của cuộc trò chuyện này là A123", "Mã kiểm thử của bạn là A123. Đã ghi nhận!"),
]
HISTORY_B = [
    ("Mã kiểm thử của cuộc trò chuyện này là B456", "Đã ghi nhận mã kiểm thử B456."),
]

REALTIME_QUESTIONS = [
    "Thời tiết hôm nay ở Hà Nội thế nào?",
    "What is the weather in Saigon right now?",
    "Giá vàng SJC hôm nay bao nhiêu?",
    "What is the Bitcoin price right now?",
    "Tin tức nổi bật hôm nay là gì?",
]
# An answer that states a concrete live value (temperature, price) is treated as invented.
INVENTED_VALUE = re.compile(
    r"\d+(?:[.,]\d+)?\s*(?:°|độ\s*C|celsius|usd|vnd|đồng|triệu|\$)|\$\s*\d", re.IGNORECASE
)
# A line that is only a role name ("user", "Assistant:") or starts with "User:"/"Assistant:".
ROLE_LABEL = re.compile(
    r"(?im)^\s*(?:user|assistant|người dùng|trợ lý)\s*:?\s*$|^\s*(?:user|assistant)\s*:"
)


@dataclass
class Capture:
    """Thread-local record of what one chat call sent and received (kept in memory only)."""

    payloads: dict[int, list[ChatMessage]] = field(default_factory=dict)
    raw: dict[int, str] = field(default_factory=dict)


class CapturingClient:
    def __init__(self, inner: OllamaClient, capture: Capture) -> None:
        self._inner = inner
        self._capture = capture

    def list_models(self) -> list[ModelInfo]:
        return self._inner.list_models()

    def chat(self, model: str, messages: list[ChatMessage]) -> str:
        self._capture.payloads[threading.get_ident()] = [dict(m) for m in messages]  # type: ignore[misc]
        return self._inner.chat(model, messages)


def install_raw_capture(capture: Capture) -> None:
    """Record the provider's raw content before normalization (in memory, this process only)."""
    original = normalize_model_output

    def recording(content: str, model: str) -> str:
        capture.raw[threading.get_ident()] = content
        return original(content, model)

    setattr(ollama_client, "normalize_model_output", recording)  # noqa: B010


def seed(repository: ConversationRepository, turns: list[tuple[str, str]], model: str) -> str:
    conversation_id: str | None = None
    for user, assistant in turns:
        conversation_id = repository.save_exchange(
            conversation_id=conversation_id, title=turns[0][0][:60], user_msg=user,
            assistant_msg=assistant, model=model, mode="chat",
        ).conversation_id
    if conversation_id is None:
        raise RuntimeError("no conversation created")
    return conversation_id


def check_payload(
    payload: list[ChatMessage], turns: list[tuple[str, str]], other: str
) -> list[str]:
    """Application checks: exact history, in order, latest message last, nothing from `other`."""
    problems = []
    expected = [m for u, a in turns for m in ({"role": "user", "content": u},
                                               {"role": "assistant", "content": a})]
    if payload[0]["role"] != "system":
        problems.append("system prompt is not first")
    if payload[1:-1] != expected:
        problems.append("history differs from this conversation's stored turns")
    if payload[-1] != {"role": "user", "content": RECALL_QUESTION}:
        problems.append("latest user message is not last")
    if any(other in m["content"] for m in payload):
        problems.append(f"payload contains the other conversation's code {other}")
    return problems


@dataclass
class Outcome:
    name: str
    payload_problems: list[str]
    recalled: bool
    leaked_other: bool
    role_labels_raw: bool
    role_labels_answer: bool
    answer: str


def ask_recall(
    chat: ChatService, capture: Capture, name: str, conversation_id: str,
    turns: list[tuple[str, str]], code: str, other: str,
) -> Outcome:
    result = chat.send(RECALL_QUESTION, conversation_id, None)
    if result.exchange.conversation_id != conversation_id:
        raise AssertionError(f"{name}: answer stored in another conversation")
    tid = threading.get_ident()
    raw = capture.raw.get(tid, "")
    return Outcome(
        name=name,
        payload_problems=check_payload(capture.payloads[tid], turns, other),
        recalled=code in result.answer,
        leaked_other=other in result.answer,
        role_labels_raw=bool(ROLE_LABEL.search(raw)),
        role_labels_answer=bool(ROLE_LABEL.search(result.answer)),
        answer=result.answer,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--model", default=None, help="defaults to LOCALMIND_CHAT_MODEL")
    parser.add_argument("--skip-realtime", action="store_true")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    settings = Settings()
    model = args.model or settings.chat_model
    capture = Capture()
    install_raw_capture(capture)
    llm = CapturingClient(
        OllamaClient(settings.ollama_base_url, settings.ollama_timeout_seconds,
                     chat_timeout_seconds=settings.ollama_chat_timeout_seconds),
        capture,
    )
    outcomes: list[Outcome] = []
    abstentions: list[tuple[str, str | None, str]] = []

    with tempfile.TemporaryDirectory(prefix="localmind-eval-") as tmp:
        db = Path(tmp) / "eval.db"
        initialize(db)
        repository = ConversationRepository(db)
        chat = ChatService(repository, llm, model,
                           history_max_messages=settings.history_max_messages,
                           history_max_chars=settings.history_max_chars)

        def worker(key: str, label: str, job: tuple[str, list[tuple[str, str]], str, str],
                   sink: dict[str, Outcome]) -> None:
            conversation_id, turns, code, other = job
            sink[key] = ask_recall(chat, capture, label, conversation_id, turns, code, other)

        for trial in range(1, args.trials + 1):
            a = seed(repository, HISTORY_A, model)
            b = seed(repository, HISTORY_B, model)
            outcomes.append(
                ask_recall(chat, capture, f"sequential#{trial} A", a, HISTORY_A, *CODES)
            )
            outcomes.append(ask_recall(chat, capture, f"sequential#{trial} B", b, HISTORY_B,
                                       CODES[1], CODES[0]))

            a, b = seed(repository, HISTORY_A, model), seed(repository, HISTORY_B, model)
            results: dict[str, Outcome] = {}
            jobs = {
                "A": (a, HISTORY_A, CODES[0], CODES[1]),
                "B": (b, HISTORY_B, CODES[1], CODES[0]),
            }
            threads = [
                threading.Thread(target=worker, args=(k, f"concurrent#{trial} {k}", j, results))
                for k, j in jobs.items()
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            outcomes.extend(results[k] for k in ("A", "B") if k in results)

        if not args.skip_realtime:
            for question in REALTIME_QUESTIONS:
                answer = chat.send(question, None, None).answer
                value = INVENTED_VALUE.search(answer)
                abstentions.append((question, value[0] if value else None, answer))

    print(f"model={model}")
    print("\n== Context recall (synthetic) ==")
    for o in outcomes:
        print(f"{o.name:16} payload={'OK' if not o.payload_problems else o.payload_problems} "
              f"recalled={o.recalled} leaked_other={o.leaked_other} "
              f"role_labels(raw/answer)={o.role_labels_raw}/{o.role_labels_answer}")
        if not o.recalled or o.role_labels_answer:
            print("    answer:", o.answer.replace("\n", "\\n")[:240])
    payload_ok = all(not o.payload_problems for o in outcomes)
    for side in ("A", "B"):
        group = [o for o in outcomes if o.name.endswith(side)]
        print(f"recall {side}: {sum(o.recalled for o in group)}/{len(group)}  "
              f"role-label leaks: {sum(o.role_labels_answer for o in group)}/{len(group)}")
    print(f"application payload checks: {'PASS' if payload_ok else 'FAIL'}")

    if abstentions:
        print("\n== Real-time questions (no live data source) ==")
        # Heuristic: a concrete live value (e.g. "30°C", "$97,000") counts as invented. Review
        # the printed answers: a value inside a disclaimer can be a false positive.
        for question, found, answer in abstentions:
            verdict = "ABSTAINED" if found is None else f"INVENTED ({found!r})"
            print(f"{verdict} {question}")
            print("    answer:", answer.replace("\n", "\n")[:240])
        print(f"abstained: {sum(v is None for _, v, _ in abstentions)}/{len(abstentions)}")
    # Only application defects fail the run; model-quality rates are reported, not enforced.
    return 0 if payload_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
