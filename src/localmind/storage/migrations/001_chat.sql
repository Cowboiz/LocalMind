CREATE TABLE conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    mode TEXT NOT NULL CHECK (mode IN ('chat', 'rag', 'code_explain', 'code_review')),
    content TEXT NOT NULL,
    model TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX idx_messages_conv ON messages(conversation_id, created_at);
