import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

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
    messages = repository.messages(turn.conversation_id)
    assert [(item.role, item.content, item.model, item.created_at) for item in messages] == [
        ("user", "Xin chào", None, turn.created_at),
        ("assistant", "Chào bạn", "local", turn.created_at),
        ("user", "Again", None, second.created_at),
        ("assistant", "Welcome back", "local", second.created_at),
    ]
    with closing(connect(path)) as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 1
        tables = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        assert {row["name"] for row in tables} == {"conversations", "messages", "schema_version"}
    repository.delete(turn.conversation_id)
    with closing(connect(path)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    with pytest.raises(ConversationNotFoundError):
        repository.delete(turn.conversation_id)
    with pytest.raises(ConversationNotFoundError):
        repository.messages(turn.conversation_id)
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


def test_list_orders_and_counts_conversations_before_paging(tmp_path: Path) -> None:
    path = tmp_path / "chat.db"
    initialize(path)
    repository = ConversationRepository(path)
    turn = repository.save_exchange(
        conversation_id=None,
        title="Lịch sử trò chuyện",
        user_msg="Xin chào",
        assistant_msg="Chào bạn",
        model="local",
        mode="chat",
    )
    empty_id, second_empty_id, older_id = sorted(str(uuid4()) for _ in range(3))
    old_timestamp = "2000-01-01T00:00:00.000000Z"
    with closing(connect(path)) as connection, connection:
        connection.executemany(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            [
                (empty_id, "Empty", old_timestamp, turn.created_at),
                (second_empty_id, "Also empty", old_timestamp, turn.created_at),
                (older_id, "Older", old_timestamp, old_timestamp),
            ],
        )

    items, total = repository.list_page(limit=20, offset=0)
    assert total == 4
    assert [item.id for item in items] == [
        *sorted([turn.conversation_id, empty_id, second_empty_id], reverse=True),
        older_id,
    ]
    summaries = {item.id: item for item in items}
    assert summaries[turn.conversation_id].title == "Lịch sử trò chuyện"
    assert summaries[turn.conversation_id].message_count == 2
    assert all(summaries[id].message_count == 0 for id in (empty_id, second_empty_id, older_id))
    assert repository.messages(empty_id) == []
    assert repository.list_page(limit=1, offset=1) == (items[1:2], 4)
    assert repository.list_page(limit=1, offset=4) == ([], 4)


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
