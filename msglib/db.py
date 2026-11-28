"""One SQLite file: messages, FTS5 keyword index and sqlite-vec vectors."""

import sqlite3
from pathlib import Path

import sqlite_vec

EMBED_DIM = 1024  # bge-m3

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY,
    display_name TEXT,
    phone_e164 TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY,
    thread_key TEXT UNIQUE NOT NULL,      -- sorted participant numbers, joined by ~
    title TEXT,
    is_group INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS conversation_members (
    conversation_id INTEGER NOT NULL REFERENCES conversations(id),
    contact_id INTEGER NOT NULL REFERENCES contacts(id),
    PRIMARY KEY (conversation_id, contact_id)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    fingerprint TEXT UNIQUE NOT NULL,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id),
    sender_contact_id INTEGER REFERENCES contacts(id),   -- NULL = the owner
    direction TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    sent_at INTEGER NOT NULL,                            -- Unix ms
    body TEXT NOT NULL DEFAULT '',
    lang TEXT,
    body_en TEXT,
    has_attachment INTEGER NOT NULL DEFAULT 0,
    source_file TEXT
);
CREATE INDEX IF NOT EXISTS messages_conv_time ON messages(conversation_id, sent_at);
CREATE INDEX IF NOT EXISTS messages_time ON messages(sent_at);

-- Keyword search over the original and the English. unicode61 handles Cyrillic.
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    body, body_en, content='messages', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, body, body_en) VALUES (new.id, new.body, coalesce(new.body_en, ''));
END;
CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, body, body_en)
    VALUES ('delete', old.id, old.body, coalesce(old.body_en, ''));
END;
CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE OF body, body_en ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, body, body_en)
    VALUES ('delete', old.id, old.body, coalesce(old.body_en, ''));
    INSERT INTO messages_fts(rowid, body, body_en) VALUES (new.id, new.body, coalesce(new.body_en, ''));
END;

-- One vector per message window, keyed by the window's centre message.
CREATE VIRTUAL TABLE IF NOT EXISTS message_vec USING vec0(
    message_id INTEGER PRIMARY KEY,
    embedding float[{EMBED_DIM}] distance_metric=cosine
);

-- Bookkeeping: which backup files were imported, and group chats left out (titles only).
CREATE TABLE IF NOT EXISTS imported_files (
    name TEXT PRIMARY KEY,
    imported_at INTEGER NOT NULL,
    new INTEGER, skipped INTEGER, failed INTEGER
);
CREATE TABLE IF NOT EXISTS skipped_groups (
    thread_key TEXT PRIMARY KEY,
    title TEXT,
    messages INTEGER NOT NULL DEFAULT 0
);
"""


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.executescript(SCHEMA)
    return conn
