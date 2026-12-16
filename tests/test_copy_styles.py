from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from videopublisher.database import Database
from videopublisher.domain import CopyKind, CopyStyle
from videopublisher.services import PublisherService


class CopyStyleMigrationTests(unittest.TestCase):
    def test_old_database_migration_preserves_rows_audit_and_references(self):
        for with_audit in (False, True):
            with self.subTest(with_audit=with_audit), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "old.sqlite3"
                connection = sqlite3.connect(path)
                connection.row_factory = sqlite3.Row
                connection.executescript("""
                    PRAGMA foreign_keys = ON;
                    CREATE TABLE copy_item (
                        id TEXT PRIMARY KEY, kind TEXT NOT NULL, content TEXT NOT NULL,
                        source_path TEXT, active INTEGER NOT NULL DEFAULT 1,
                        use_count INTEGER NOT NULL DEFAULT 0, last_used_at TEXT,
                        created_at TEXT NOT NULL, UNIQUE(kind, content)
                    );
                    CREATE TABLE copy_reference (copy_id TEXT REFERENCES copy_item(id));
                    INSERT INTO copy_item VALUES
                        ('title', 'TITLE', '旧标题', 'original.txt', 1, 3, 'last-used', 'created'),
                        ('description', 'DESCRIPTION', '旧简介', NULL, 0, 7, 'last-used', 'created');
                    INSERT INTO copy_reference VALUES ('description');
                """)
                if with_audit:
                    connection.executescript("""
                        ALTER TABLE copy_item ADD COLUMN consumed_at TEXT;
                        ALTER TABLE copy_item ADD COLUMN consumption_reason TEXT;
                        UPDATE copy_item SET consumed_at = 'consumed', consumption_reason = 'USED'
                        WHERE id = 'description';
                    """)
                before = [dict(row) for row in connection.execute("SELECT * FROM copy_item ORDER BY id")]
                connection.close()

                # Reopening twice also verifies that migration is idempotent.
                for _ in range(2):
                    database = Database(path)
                    try:
                        after = [dict(row) for row in database.connection.execute("SELECT * FROM copy_item ORDER BY id")]
                        self.assertEqual([{key: row[key] for key in old} for old, row in zip(before, after)], before)
                        self.assertEqual(len(after), len(before))
                        self.assertEqual([row["style"] for row in after], ["HUMAN", "HUMAN"])
                        columns = {row["name"]: row for row in database.connection.execute("PRAGMA table_info(copy_item)")}
                        self.assertEqual(columns["style"]["notnull"], 1)
                        self.assertEqual(columns["style"]["dflt_value"], "'HUMAN'")
                        self.assertEqual(database.connection.execute("SELECT copy_id FROM copy_reference").fetchone()[0], "description")
                        self.assertEqual(database.connection.execute("PRAGMA foreign_key_check").fetchall(), [])
                        self.assertEqual(database.connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    finally:
                        database.close()


class CopyStyleServiceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database = Database(self.root / "test.sqlite3")
        self.addCleanup(self.database.close)
        self.service = PublisherService(self.database)

    def import_items(self, kind, style, *contents):
        path = self.root / f"{kind}-{style}.fixture"
        path.write_text("\n\n".join(contents), encoding="utf-8")
        before = path.read_bytes()
        result = self.service.import_copy_file(kind, str(path), style)
        self.assertEqual(path.read_bytes(), before)
        return result

    def test_import_and_kind_style_filters_are_independent(self):
        for style in CopyStyle:
            for kind in (CopyKind.TITLE, CopyKind.DESCRIPTION):
                content = f"{style}-{kind}正文 #标签"
                self.assertEqual(self.import_items(kind, style, content), {"added": 1, "existing": 0})
                items = self.service.list_copy_items(kind.value, style.value)
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["content"], content)
                self.assertEqual(items[0]["style"], style)
        self.assertEqual(len(self.service.list_copy_items()), 4)
        self.assertEqual(len(self.service.list_copy_items(CopyKind.TITLE)), 2)
        self.assertEqual(len(self.service.list_copy_items(style=CopyStyle.NSFW)), 2)

    def test_default_import_style_is_human(self):
        path = self.root / "default.fixture"
        path.write_text("默认标题", encoding="utf-8")
        self.service.import_copy_file(CopyKind.TITLE, str(path))
        self.assertEqual(self.service.list_copy_items()[0]["style"], CopyStyle.HUMAN)
        self.assertEqual(self.service.add_copy_item(CopyKind.TITLE, "手动新增")["style"], CopyStyle.HUMAN)

    def test_duplicate_and_restock_preserve_original_style_and_id(self):
        self.import_items(CopyKind.TITLE, CopyStyle.NSFW, "相同内容")
        original = self.service.list_copy_items()[0]
        self.assertEqual(self.import_items(CopyKind.TITLE, CopyStyle.HUMAN, "相同内容"), {"added": 0, "existing": 1})
        self.service.consume_copy_item(original["id"], "USED")
        self.assertEqual(self.import_items(CopyKind.TITLE, CopyStyle.HUMAN, "相同内容"), {"added": 1, "existing": 0})
        restored = self.service.list_copy_items()
        self.assertEqual(len(restored), 1)
        self.assertEqual(restored[0]["id"], original["id"])
        self.assertEqual(restored[0]["style"], CopyStyle.NSFW)
        self.assertIsNone(restored[0]["consumed_at"])
        self.assertIsNone(restored[0]["consumption_reason"])
        self.assertEqual(self.service.list_copy_items(style=CopyStyle.HUMAN), [])

    def test_consumed_items_hidden_but_legacy_audit_queries_still_work(self):
        item = self.service.add_copy_item(CopyKind.TITLE, "已使用")
        self.service.consume_copy_item(item["id"])
        self.assertEqual(self.service.list_copy_items(), [])
        self.assertEqual(self.service.list_copy_items(False), [])
        self.assertEqual(len(self.service.list_copy_items(True)), 1)
        self.assertEqual(len(self.service.list_copy_items(include_consumed=True)), 1)
        self.assertEqual(len(self.service.list_copy_items(CopyKind.TITLE, CopyStyle.HUMAN, include_consumed=True)), 1)
        self.assertEqual(self.service.list_copy_items(style=CopyStyle.NSFW, include_consumed=True), [])

    def test_random_empty_singleton_and_consumed(self):
        self.assertIsNone(self.service.pick_random_copy_item(CopyKind.TITLE, CopyStyle.HUMAN))
        item = self.service.add_copy_item(CopyKind.TITLE, "唯一标题")
        self.assertEqual(self.service.pick_random_copy_item("TITLE", "HUMAN", item["id"]), item)
        self.assertIsNone(self.service.pick_random_copy_item(CopyKind.TITLE, CopyStyle.NSFW))
        self.assertIsNone(self.service.pick_random_copy_item(CopyKind.DESCRIPTION, CopyStyle.HUMAN))
        self.service.consume_copy_item(item["id"])
        self.assertIsNone(self.service.pick_random_copy_item(CopyKind.TITLE))

    def test_random_filters_candidates_and_avoids_repeat_without_mutation(self):
        self.import_items(CopyKind.TITLE, CopyStyle.HUMAN, "甲", "乙", "已消耗")
        self.import_items(CopyKind.TITLE, CopyStyle.NSFW, "另一风格")
        self.import_items(CopyKind.DESCRIPTION, CopyStyle.HUMAN, "另一类型")
        first, second, consumed = self.service.list_copy_items(CopyKind.TITLE, CopyStyle.HUMAN)
        self.service.consume_copy_item(consumed["id"])
        before = self.service.list_copy_items(include_consumed=True)
        with patch("videopublisher.services.random.choice", side_effect=lambda values: values[-1]) as choose:
            self.assertEqual(self.service.pick_random_copy_item(CopyKind.TITLE, CopyStyle.HUMAN, first["id"]), second)
            choose.assert_called_once_with([second])
        previous = first["id"]
        for _ in range(20):
            picked = self.service.pick_random_copy_item(CopyKind.TITLE, CopyStyle.HUMAN, previous)
            self.assertNotEqual(picked["id"], previous)
            self.assertIn(picked["id"], (first["id"], second["id"]))
            previous = picked["id"]
        with patch("videopublisher.services.random.choice", side_effect=lambda values: values[0]) as choose:
            self.service.pick_random_copy_item(CopyKind.TITLE, exclude_id="unknown")
            self.assertEqual({item["style"] for item in choose.call_args.args[0]}, {"HUMAN", "NSFW"})
            self.assertEqual(len(choose.call_args.args[0]), 3)
        self.assertEqual(self.service.list_copy_items(include_consumed=True), before)

    def test_counts_include_empty_styles_and_only_active_titles_descriptions(self):
        empty = {"HUMAN": {"TITLE": 0, "DESCRIPTION": 0}, "NSFW": {"TITLE": 0, "DESCRIPTION": 0}}
        self.assertEqual(self.service.count_copy_items_by_style(), empty)
        self.import_items(CopyKind.TITLE, CopyStyle.HUMAN, "甲", "乙")
        self.import_items(CopyKind.DESCRIPTION, CopyStyle.NSFW, "简介")
        item = self.service.list_copy_items(CopyKind.TITLE)[0]
        self.service.consume_copy_item(item["id"])
        self.assertEqual(self.service.count_copy_items_by_style(), {
            "HUMAN": {"TITLE": 1, "DESCRIPTION": 0}, "NSFW": {"TITLE": 0, "DESCRIPTION": 1},
        })

    def test_invalid_style_rejected_and_fresh_schema_has_check_constraint(self):
        path = self.root / "invalid.fixture"
        path.write_text("正文", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.service.import_copy_file(CopyKind.TITLE, str(path), "invalid")
        with self.assertRaises(ValueError):
            self.service.list_copy_items(style="invalid")
        with self.assertRaises(ValueError):
            self.service.pick_random_copy_item(CopyKind.TITLE, "invalid")
        with self.assertRaises(sqlite3.IntegrityError), self.database.write_transaction() as conn:
            conn.execute("INSERT INTO copy_item (id, kind, content, style, created_at) VALUES ('bad', 'TITLE', 'bad', 'invalid', 'now')")
        self.assertEqual(self.service.list_copy_items(), [])
