from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from videopublisher.database import Database
from videopublisher.domain import AssetStatus, CopyKind
from videopublisher.services import PublisherService, ServiceError


class PublisherServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.database = Database(self.root / "app.sqlite3")
        self.service = PublisherService(self.database)

    def tearDown(self) -> None:
        self.database.close()
        self.temporary.cleanup()

    def scan_video(self, filename: str = "clip.mp4", content: bytes = b"video") -> dict:
        folder = self.root / "videos" / "person-a"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / filename).write_bytes(content)
        self.service.add_source_folder(str(folder.parent))
        self.service.scan_sources()
        return self.service.list_uploadable_assets()[0]

    def test_source_txt_import_records_each_distinct_path_without_reading_video_contents(self) -> None:
        root = self.root / "videos"
        (root / "a").mkdir(parents=True)
        (root / "b").mkdir(parents=True)
        (root / "a" / "one.mp4").write_bytes(b"same")
        (root / "b" / "copy.mp4").write_bytes(b"same")
        source_txt = self.root / "works.txt"
        source_txt.write_text(f"# folders\n{root}\n", encoding="utf-8")

        imported = self.service.import_source_config(str(source_txt))
        updates: list[dict] = []
        scanned = self.service.scan_sources(progress=updates.append)

        self.assertEqual(imported, {"added": 1, "existing": 0})
        self.assertEqual(scanned["added"], 2)
        self.assertEqual(scanned["duplicates"], 0)
        self.assertTrue(updates)
        self.assertEqual(updates[-1]["folders_done"], 1)
        self.assertEqual(updates[-1]["folders_total"], 1)
        self.assertEqual(self.service.scan_sources()["unchanged"], 2)

    def test_uploaded_suffix_is_ignored_during_scan(self) -> None:
        folder = self.root / "videos"
        folder.mkdir()
        (folder / "done____UPLOADED.mp4").write_bytes(b"already-uploaded")
        self.service.add_source_folder(str(folder))

        result = self.service.scan_sources()

        self.assertEqual(result["marked_uploaded"], 1)
        self.assertEqual(self.service.list_uploadable_assets(), [])

    def test_scan_does_not_open_or_read_the_video_file(self) -> None:
        folder = self.root / "videos"
        folder.mkdir()
        (folder / "large.mp4").write_bytes(b"video" * 1024)
        self.service.add_source_folder(str(folder))

        with patch.object(Path, "open", side_effect=AssertionError("scan must not read video data")):
            result = self.service.scan_sources()

        self.assertEqual(result["added"], 1)

    def test_uploaded_marker_variants_are_excluded_without_renaming(self) -> None:
        folder = self.root / 'videos'
        folder.mkdir()
        names = ['a_DEMO____UPLOADED.mp4', 'b_DEMO————upload.mp4',
                 'c_DEMO______UPlaoud.mp4', 'd______UPlaoud_DEMO.mp4']
        for name in names + ['new_DEMO.mp4']:
            (folder / name).write_bytes(b'video')
        self.service.add_source_folder(str(folder))
        with patch.object(Path, 'rename', side_effect=AssertionError('scan must not rename')):
            result = self.service.scan_sources()
        self.assertEqual(result['marked_uploaded'], 4)
        self.assertEqual([a['filename'] for a in self.service.list_uploadable_assets()], ['new_DEMO.mp4'])
        self.assertEqual({p.name for p in folder.iterdir()}, set(names + ['new_DEMO.mp4']))

    def test_reimport_restores_consumed_copy_without_duplicates(self) -> None:
        path = self.root / 'copy.txt'
        path.write_text('one\n\ntwo', encoding='utf-8')
        self.service.import_copy_file(CopyKind.DESCRIPTION, str(path))
        self.service.consume_copy_item(self.service.list_copy_items()[0]['id'])
        self.assertEqual(self.service.import_copy_file(CopyKind.DESCRIPTION, str(path)), {'added': 1, 'existing': 1})
        self.assertEqual(len(self.service.list_copy_items()), 2)

    def test_model_name_uses_third_folder_from_end_of_video_path(self) -> None:
        folder = self.root / "example-collection" / "example-person-01" / "meta" / "POV"
        folder.mkdir(parents=True)
        (folder / "clip.mp4").write_bytes(b"model-video")
        self.service.add_source_folder(str(self.root / "example-collection" / "example-person-01" / "meta"))
        self.service.scan_sources()

        asset = self.service.list_uploadable_assets()[0]

        self.assertEqual(asset["person_name"], "example-person-01")

    def test_mark_uploaded_renames_file_excludes_it_and_can_undo(self) -> None:
        asset = self.scan_video()
        original = Path(asset["full_path"])

        marked = self.service.mark_asset_uploaded(asset["id"])
        renamed = original.with_name("clip____UPLOADED.mp4")

        self.assertEqual(marked["status"], AssetStatus.PUBLISHED)
        self.assertEqual(marked["filename"], renamed.name)
        self.assertFalse(original.exists())
        self.assertTrue(renamed.exists())
        self.assertEqual(self.service.list_uploadable_assets(), [])
        self.assertEqual(self.service.list_marked_uploaded_assets()[0]["id"], asset["id"])

        restored = self.service.undo_asset_uploaded(asset["id"])

        self.assertEqual(restored["status"], AssetStatus.AVAILABLE)
        self.assertEqual(restored["filename"], "clip.mp4")
        self.assertTrue(original.exists())
        self.assertEqual(self.service.list_uploadable_assets()[0]["id"], asset["id"])

    def test_mark_uploaded_refuses_to_overwrite_existing_file(self) -> None:
        asset = self.scan_video()
        original = Path(asset["full_path"])
        original.with_name("clip____UPLOADED.mp4").write_bytes(b"other")

        with self.assertRaisesRegex(ServiceError, "目标文件已存在"):
            self.service.mark_asset_uploaded(asset["id"])

        self.assertTrue(original.exists())
        self.assertEqual(self.service.get_uploadable_asset(asset["id"])["status"], AssetStatus.AVAILABLE)

    def test_copy_import_copy_consumption_and_tags_in_description(self) -> None:
        title_txt = self.root / "titles.txt"
        description_txt = self.root / "descriptions.txt"
        title_txt.write_text("标题一\n标题二", encoding="utf-8")
        description_txt.write_text("简介一 #标签\n第二行\n\n简介二 #另一个标签", encoding="utf-8")

        self.service.import_copy_file(CopyKind.TITLE, str(title_txt))
        self.service.import_copy_file(CopyKind.DESCRIPTION, str(description_txt))
        items = self.service.list_copy_items()
        descriptions = [item for item in items if item["kind"] == CopyKind.DESCRIPTION]

        self.assertEqual(len(descriptions), 2)
        self.assertEqual(descriptions[0]["content"], "简介一 #标签\n第二行")
        self.service.consume_copy_item(descriptions[0]["id"])
        self.assertNotIn(descriptions[0]["id"], {item["id"] for item in self.service.list_copy_items()})

    def test_tags_library_is_rejected(self) -> None:
        with self.assertRaisesRegex(ServiceError, "标签库存已移除"):
            self.service.add_copy_item(CopyKind.TAGS, "#标签")


if __name__ == "__main__":
    unittest.main()
