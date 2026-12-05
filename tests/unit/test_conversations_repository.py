import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from localmind.storage.db import connect, initialize
from localmind.storage.repositories import ConversationNotFoundError, ConversationRepository


def test_repository_migrates_and_stores_messages_with_cascade(tmp_path: Path) -> None:
    path = tmp_path / "chat.db"
    initialize(path)
    initialize(path)
    repository = ConversationRepository(path)
    turn = repository.save_exchange(
        conversation_id=None,
        title="Xin chào",
        user_msg="Xin chào",
        assistant_msg="Chào bạn",
        model="local",
        mode="chat",
    )
    second = repository.save_exchange(
        conversation_id=turn.conversation_id,
        title="Unchanged title",
        user_msg="Again",
        assistant_msg="Welcome back",
        model="local",
        mode="chat",
    )
    conversation = repository.get(turn.conversation_id)
    assert conversation.title == "Xin chào"
    assert conversation.created_at == turn.created_at
    assert conversation.updated_at == second.created_at
    assert [item.content for item in repository.recent_messages(turn.conversation_id, 4)] == [
        "Xin chào",
        "Chào bạn",
        "Again",
        "Welcome back",
    ]
    with closing(connect(path)) as connection, connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 1
        tables = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        assert {row["name"] for row in tables} == {"conversations", "messages", "schema_version"}
        connection.execute("DELETE FROM conversations WHERE id = ?", (turn.conversation_id,))
    with closing(connect(path)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    with pytest.raises(ConversationNotFoundError):
        repository.recent_messages(turn.conversation_id, 10)
    with pytest.raises(ConversationNotFoundError):
        repository.save_exchange(
            conversation_id=turn.conversation_id,
            title="Hello",
            user_msg="Hi",
            assistant_msg="Hi",
            model="local",
            mode="chat",
        )


def test_failed_message_insert_rolls_back_entire_turn(tmp_path: Path) -> None:
    path = tmp_path / "chat.db"
    initialize(path)
    repository = ConversationRepository(path)
    with closing(connect(path)) as connection, connection:
        connection.execute(
            """
            CREATE TRIGGER fail_assistant BEFORE INSERT ON messages
            WHEN NEW.role = 'assistant'
            BEGIN
                SELECT RAISE(ABORT, 'test failure');
            END
            """
        )
    with pytest.raises(sqlite3.IntegrityError, match="test failure"):
        repository.save_exchange(
            conversation_id=None,
            title="Hello",
            user_msg="Hello",
            assistant_msg="Hi",
            model="local",
            mode="chat",
        )
    with closing(connect(path)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
