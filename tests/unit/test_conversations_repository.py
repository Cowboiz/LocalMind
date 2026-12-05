import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from localmind.storage.db import connect, initialize
from localmind.storage.repositories import ConversationNotFoundError, ConversationRepository


def test_repository_crud_and_cascade(tmp_path: Path) -> None:
    path = tmp_path / "chat.db"
    initialize(path)
    initialize(path)
    repository = ConversationRepository(path)
    turn = repository.save_turn(
        conversation_id=None, title="Hello", prompt="Hello", answer="Hi", model="local"
    )
    second = repository.save_turn(
        conversation_id=turn.conversation_id,
        title="Unchanged title",
        prompt="Again",
        answer="Welcome back",
        model="local",
    )
    items, total = repository.list_conversations(20, 0)
    assert total == 1
    assert len(items) == 1
    assert items[0].title == "Hello"
    assert items[0].message_count == 4
    assert items[0].created_at == turn.created_at
    assert items[0].updated_at == second.created_at
    assert [item.content for item in repository.messages(turn.conversation_id)] == [
        "Hello",
        "Hi",
        "Again",
        "Welcome back",
    ]
    with closing(connect(path)) as connection, connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 1
        connection.execute(
            """
            INSERT INTO citations (id, message_id, source_index, document_path, chunk_id,
                                   score, snippet)
            VALUES (?, ?, 1, 'example.txt', 'chunk', 1.0, 'sample')
            """,
            (str(uuid4()), turn.message_id),
        )
    repository.delete(turn.conversation_id)
    with closing(connect(path)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM citations").fetchone()[0] == 0
    with pytest.raises(ConversationNotFoundError):
        repository.messages(turn.conversation_id)
    with pytest.raises(ConversationNotFoundError):
        repository.save_turn(
            conversation_id=turn.conversation_id,
            title="Hello",
            prompt="Hi",
            answer="Hi",
            model="local",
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
        repository.save_turn(
            conversation_id=None, title="Hello", prompt="Hello", answer="Hi", model="local"
        )
    assert repository.list_conversations(20, 0) == ([], 0)
