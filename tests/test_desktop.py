from __future__ import annotations

import queue
import unittest
from unittest.mock import Mock, patch

from videopublisher.desktop import DesktopPublisherApp


class DesktopPerformanceTests(unittest.TestCase):
    def test_import_queues_path_without_reading_directories_on_ui_thread(self):
        app = DesktopPublisherApp.__new__(DesktopPublisherApp)
        app.scan_running = False
        app.service = Mock()
        app.start_scan = Mock()
        with patch('videopublisher.desktop.filedialog.askopenfilename', return_value='folders.txt'):
            app.import_sources()
        app.service.import_source_config.assert_not_called()
        app.start_scan.assert_called_once_with(source_config='folders.txt')

    def make_list_app(self):
        app = DesktopPublisherApp.__new__(DesktopPublisherApp)
        app.asset_items = [dict(id=str(i), filename=f'clip{i:05}.mp4', full_path=f'fixture/clip{i:05}.mp4', person_name='test') for i in range(10000)]
        app.asset_search = Mock()
        app.asset_search.get.return_value = ''
        app.asset_page = 0
        app.selected_asset_id = None
        app.asset_list = Mock()
        app.asset_preview = Mock()
        app.asset_page_label = Mock()
        app.asset_previous = Mock()
        app.asset_next = Mock()
        return app

    def test_large_list_renders_only_one_page_and_all_pages_are_reachable(self):
        app = self.make_list_app()
        seen = set()
        for page in range(50):
            app.asset_page = page
            app.render_assets()
            self.assertLessEqual(len(app.visible_assets), 200)
            seen.update(item['id'] for item in app.visible_assets)
        self.assertEqual(len(seen), 10000)

    def test_search_finds_matches_outside_first_page(self):
        app = self.make_list_app()
        app.asset_search.get.return_value = 'clip09999'
        app.render_assets()
        self.assertEqual([item['id'] for item in app.visible_assets], ['9999'])

    def test_progress_queue_yields_to_other_ui_events(self):
        app = DesktopPublisherApp.__new__(DesktopPublisherApp)
        app.scan_events = queue.Queue()
        app.root = Mock()
        app.status = Mock()
        for _ in range(500):
            app.scan_events.put(('progress', dict(scanned=1, unchanged=0, folders_done=0, folders_total=1)))
        app._poll_scan_events()
        self.assertGreater(app.scan_events.qsize(), 0)
        app.root.after.assert_called_once()
