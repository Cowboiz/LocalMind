"""SQLite persistence for conversations and their messages."""

import sqlite3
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
class Conversation:
    id: str
    title: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class ConversationSummary(Conversation):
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
class ChatExchange:
    conversation_id: str
    message_id: str
    created_at: str


class ConversationRepository:
    def __init__(self, path: Path) -> None:
        self._path = path

    def get(self, conversation_id: str) -> Conversation:
        with closing(connect(self._path)) as connection:
            return self._get(connection, conversation_id)

    @staticmethod
    def _get(connection: sqlite3.Connection, conversation_id: str) -> Conversation:
        row = connection.execute(
            "SELECT id, title, created_at, updated_at FROM conversations WHERE id = ?",
            (conversation_id,),
        ).fetchone()
        if row is None:
            raise ConversationNotFoundError
        return Conversation(**row)

    def messages(self, conversation_id: str) -> list[Message]:
        with closing(connect(self._path)) as connection, connection:
            connection.execute("BEGIN")
            self._get(connection, conversation_id)
            rows = connection.execute(
                """
                SELECT id, role, mode, content,
                       CASE WHEN role = 'assistant' THEN model END AS model,
                       created_at
                FROM messages WHERE conversation_id = ?
                ORDER BY created_at ASC, rowid ASC
                """,
                (conversation_id,),
            ).fetchall()
        return [Message(**row) for row in rows]

    def delete(self, conversation_id: str) -> None:
        with closing(connect(self._path)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            deleted = connection.execute(
                "DELETE FROM conversations WHERE id = ?", (conversation_id,)
            )
            if deleted.rowcount == 0:
                raise ConversationNotFoundError

    def recent_messages(self, conversation_id: str, limit: int) -> list[Message]:
        with closing(connect(self._path)) as connection, connection:
            connection.execute("BEGIN")
            self._get(connection, conversation_id)
            rows = connection.execute(
                """
                SELECT id, role, mode, content, model, created_at
                FROM messages WHERE conversation_id = ?
                ORDER BY created_at DESC, rowid DESC LIMIT ?
                """,
                (conversation_id, limit),
            ).fetchall()
        return [Message(**row) for row in reversed(rows)]

    def save_exchange(
        self,
        *,
        conversation_id: str | None,
        title: str,
        user_msg: str,
        assistant_msg: str,
        model: str,
        mode: Literal["chat", "rag", "code_explain", "code_review"],
    ) -> ChatExchange:
        user_id, assistant_id = str(uuid4()), str(uuid4())
        with closing(connect(self._path)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            created_at = datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
            if conversation_id is None:
                conversation_id = str(uuid4())
                connection.execute(
                    """
                    INSERT INTO conversations (id, title, created_at, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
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
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (user_id, conversation_id, "user", mode, user_msg, None, created_at),
                    (
                        assistant_id,
                        conversation_id,
                        "assistant",
                        mode,
                        assistant_msg,
                        model,
                        created_at,
                    ),
                ],
            )
        return ChatExchange(conversation_id, assistant_id, created_at)

    def list_page(self, limit: int, offset: int) -> tuple[list[ConversationSummary], int]:
        with closing(connect(self._path)) as connection, connection:
            connection.execute("BEGIN")
            total: int = connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            if offset >= total:
                return [], total
            rows = connection.execute(
                """
                SELECT c.id, c.title, c.created_at, c.updated_at,
                       (SELECT COUNT(*) FROM messages WHERE conversation_id = c.id)
                           AS message_count
                FROM conversations AS c
                ORDER BY c.updated_at DESC, c.id DESC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
        return [ConversationSummary(**row) for row in rows], total
