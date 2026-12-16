from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS app_setting (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_folder (
    id TEXT PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    recursive INTEGER NOT NULL DEFAULT 1 CHECK (recursive IN (0, 1)),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL,
    last_scan_at TEXT
);

CREATE TABLE IF NOT EXISTS person (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    last_selected_at TEXT
);

CREATE TABLE IF NOT EXISTS media_asset (
    id TEXT PRIMARY KEY,
    content_sha256 TEXT NOT NULL UNIQUE,
    full_path TEXT NOT NULL,
    filename TEXT NOT NULL,
    person_id TEXT NOT NULL REFERENCES person(id),
    source_folder_id TEXT NOT NULL REFERENCES source_folder(id),
    file_size INTEGER NOT NULL,
    file_mtime_ns INTEGER NOT NULL,
    file_created_at TEXT,
    discovered_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('AVAILABLE', 'RESERVED', 'PUBLISHED', 'SKIPPED', 'MISSING')),
    reservation_task_id TEXT UNIQUE,
    published_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_asset_status ON media_asset(status);
CREATE INDEX IF NOT EXISTS idx_asset_person_status ON media_asset(person_id, status);
CREATE INDEX IF NOT EXISTS idx_asset_path ON media_asset(full_path);

CREATE TABLE IF NOT EXISTS copy_item (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('TITLE', 'DESCRIPTION', 'TAGS')),
    style TEXT NOT NULL DEFAULT 'HUMAN' CHECK (style IN ('HUMAN', 'NSFW')),
    content TEXT NOT NULL,
    source_path TEXT,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    use_count INTEGER NOT NULL DEFAULT 0,
    last_used_at TEXT,
    consumed_at TEXT,
    consumption_reason TEXT CHECK (consumption_reason IN ('USED', 'DELETED')),
    created_at TEXT NOT NULL,
    UNIQUE(kind, content)
);
CREATE INDEX IF NOT EXISTS idx_copy_selection ON copy_item(kind, active, use_count, last_used_at);

CREATE TABLE IF NOT EXISTS platform_account (
    id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    name TEXT NOT NULL,
    website_url TEXT,
    username TEXT,
    credential_target TEXT,
    profile_path TEXT,
    adapter_type TEXT NOT NULL DEFAULT 'mock',
    config_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at TEXT NOT NULL,
    UNIQUE(platform, name)
);

CREATE TABLE IF NOT EXISTS publish_task (
    id TEXT PRIMARY KEY,
    asset_id TEXT NOT NULL REFERENCES media_asset(id),
    selection_mode TEXT NOT NULL CHECK (selection_mode IN ('RANDOM', 'ROTATION', 'SEQUENTIAL', 'MANUAL')),
    title_copy_id TEXT REFERENCES copy_item(id),
    description_copy_id TEXT REFERENCES copy_item(id),
    tags_copy_id TEXT REFERENCES copy_item(id),
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    tags TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('DRAFT', 'QUEUED', 'RUNNING', 'SUCCEEDED', 'PARTIAL_SUCCESS', 'FAILED', 'CANCELLED')),
    copy_usage_counted INTEGER NOT NULL DEFAULT 0 CHECK (copy_usage_counted IN (0, 1)),
    created_at TEXT NOT NULL,
    confirmed_at TEXT,
    completed_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_status ON publish_task(status);
CREATE INDEX IF NOT EXISTS idx_task_asset ON publish_task(asset_id);

CREATE TABLE IF NOT EXISTS task_target (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES publish_task(id) ON DELETE CASCADE,
    account_id TEXT NOT NULL REFERENCES platform_account(id),
    platform TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CANCELLED')),
    idempotency_key TEXT NOT NULL UNIQUE,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    published_url TEXT,
    error_code TEXT,
    error_message TEXT,
    started_at TEXT,
    completed_at TEXT,
    UNIQUE(task_id, account_id)
);
CREATE INDEX IF NOT EXISTS idx_target_task_status ON task_target(task_id, status);
CREATE INDEX IF NOT EXISTS idx_target_platform_status ON task_target(platform, status);

CREATE TABLE IF NOT EXISTS event_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    level TEXT NOT NULL,
    event TEXT NOT NULL,
    entity_type TEXT,
    entity_id TEXT,
    details_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_log_created ON event_log(created_at DESC);
"""


class Database:
    def __init__(self, db_path: Path) -> None:
        self.path = db_path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(db_path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode = WAL")
        self.connection.execute("PRAGMA busy_timeout = 5000")
        self.connection.executescript(SCHEMA)
        self._migrate_copy_inventory()
        self._migrate_platform_accounts()
        self.connection.commit()

    def _migrate_copy_inventory(self) -> None:
        """Add inventory fields without rewriting existing rows or their references."""
        columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(copy_item)")}
        if "style" not in columns:
            self.connection.execute("ALTER TABLE copy_item ADD COLUMN style TEXT NOT NULL DEFAULT 'HUMAN'")
        if "consumed_at" not in columns:
            self.connection.execute("ALTER TABLE copy_item ADD COLUMN consumed_at TEXT")
        if "consumption_reason" not in columns:
            self.connection.execute("ALTER TABLE copy_item ADD COLUMN consumption_reason TEXT")

    def _migrate_platform_accounts(self) -> None:
        columns = {row["name"] for row in self.connection.execute("PRAGMA table_info(platform_account)")}
        for name, definition in (
            ("website_url", "TEXT"),
            ("username", "TEXT"),
            ("credential_target", "TEXT"),
        ):
            if name not in columns:
                self.connection.execute(f"ALTER TABLE platform_account ADD COLUMN {name} {definition}")

    @contextmanager
    def write_transaction(self) -> Iterator[sqlite3.Connection]:
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            yield self.connection
        except Exception:
            self.connection.rollback()
            raise
        else:
            self.connection.commit()

    def close(self) -> None:
        self.connection.close()
