"""SQLite persistence for conversations and their messages."""

from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from localmind.storage.db import connect


class ConversationNotFoundError(Exception):
    """The requested conversation no longer exists."""


@dataclass(frozen=True)
class ConversationSummary:
    id: str
    title: str
    created_at: str
    updated_at: str
    message_count: int


@dataclass(frozen=True)
class Message:
    id: str
    role: Literal["user", "assistant"]
    mode: Literal["chat", "rag", "code_explain", "code_review"]
    content: str
    model: str | None
    created_at: str


@dataclass(frozen=True)
class ChatTurn:
    conversation_id: str
    message_id: str
    created_at: str


class ConversationRepository:
    def __init__(self, path: Path) -> None:
        self._path = path

    def list_conversations(self, limit: int, offset: int) -> tuple[list[ConversationSummary], int]:
        with closing(connect(self._path)) as connection, connection:
            connection.execute("BEGIN")
            total = int(connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0])
            rows = connection.execute(
                """
                SELECT c.id, c.title, c.created_at, c.updated_at,
                       (SELECT COUNT(*) FROM messages WHERE conversation_id = c.id) AS message_count
                FROM conversations AS c
                ORDER BY c.updated_at DESC, c.rowid DESC
                LIMIT ? OFFSET ?
                """,
                (limit, min(offset, 2**63 - 1)),
            ).fetchall()
        return [ConversationSummary(**row) for row in rows], total

    def messages(self, conversation_id: str, *, limit: int | None = None) -> list[Message]:
        with closing(connect(self._path)) as connection, connection:
            connection.execute("BEGIN")
            exists = connection.execute(
                "SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
            if exists is None:
                raise ConversationNotFoundError
            rows = connection.execute(
                """
                SELECT id, role, mode, content, model, created_at
                FROM messages WHERE conversation_id = ?
                ORDER BY created_at DESC, rowid DESC LIMIT ?
                """,
                (conversation_id, -1 if limit is None else limit),
            ).fetchall()
        return [Message(**row) for row in reversed(rows)]

    def save_turn(
        self,
        *,
        conversation_id: str | None,
        title: str,
        prompt: str,
        answer: str,
        model: str,
    ) -> ChatTurn:
        user_id, assistant_id = str(uuid4()), str(uuid4())
        with closing(connect(self._path)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            created_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            if conversation_id is None:
                conversation_id = str(uuid4())
                connection.execute(
                    "INSERT INTO conversations VALUES (?, ?, ?, ?)",
                    (conversation_id, title, created_at, created_at),
                )
            else:
                updated = connection.execute(
                    "UPDATE conversations SET updated_at = ? WHERE id = ?",
                    (created_at, conversation_id),
                )
                if updated.rowcount == 0:
                    raise ConversationNotFoundError
            connection.executemany(
                """
                INSERT INTO messages (id, conversation_id, role, mode, content, model, created_at)
                VALUES (?, ?, ?, 'chat', ?, ?, ?)
                """,
                [
                    (user_id, conversation_id, "user", prompt, None, created_at),
                    (assistant_id, conversation_id, "assistant", answer, model, created_at),
                ],
            )
        return ChatTurn(conversation_id, assistant_id, created_at)

    def delete(self, conversation_id: str) -> None:
        with closing(connect(self._path)) as connection, connection:
            deleted = connection.execute(
                "DELETE FROM conversations WHERE id = ?", (conversation_id,)
            )
            if deleted.rowcount == 0:
                raise ConversationNotFoundError
