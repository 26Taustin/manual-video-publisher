from __future__ import annotations

import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import font, ttk
from unittest.mock import Mock, call, patch

from videopublisher.database import Database
from videopublisher.desktop import DesktopPublisherApp
from videopublisher.domain import CopyKind, CopyStyle
from videopublisher.services import PublisherService


class DesktopCopyStyleTests(unittest.TestCase):
    def setUp(self):
        self.app = app = DesktopPublisherApp.__new__(DesktopPublisherApp)
        app.current_style = CopyStyle.HUMAN
        app.title_style = CopyStyle.HUMAN
        app.description_style = CopyStyle.HUMAN
        app.selected_title_id = None
        app.selected_description_id = None
        app.title_items = []
        app.description_items = []
        app.service = Mock()
        app.status = Mock()
        app.root = Mock()
        app.show_error = Mock()
        app.show_info = Mock()
        for name in ("title_count", "description_count", "title_preview", "description_preview",
                     "human_style_btn", "nsfw_style_btn", "human_style_count", "nsfw_style_count",
                     "title_human_btn", "title_nsfw_btn", "description_human_btn", "description_nsfw_btn"):
            setattr(app, name, Mock())
        app.title_list = self.make_listbox()
        app.description_list = self.make_listbox()
        self.items = [
            dict(id=f"{style}-{kind}-{i}", style=style, kind=kind, content=f"{style}-{kind}-{i}\n完整正文 #标签")
            for style in CopyStyle for kind in (CopyKind.TITLE, CopyKind.DESCRIPTION) for i in range(2)
        ]
        app.service.list_copy_items.side_effect = lambda *, kind, style: [
            item for item in self.items if item["style"] == style and item["kind"] == kind
        ]
        app.service.count_copy_items_by_style.return_value = {
            style.value: {"TITLE": 2, "DESCRIPTION": 2} for style in CopyStyle
        }

        def pick(kind, style, exclude_id=None):
            items = [item for item in self.items if item["kind"] == kind and item["style"] == style]
            if len(items) > 1:
                items = [item for item in items if item["id"] != exclude_id]
            return items[0] if items else None

        app.service.pick_random_copy_item.side_effect = pick
        app._refresh_copy_library()

    @staticmethod
    def make_listbox():
        listbox = Mock()
        selection = []
        listbox.delete.side_effect = lambda *_: selection.clear()
        listbox.selection_clear.side_effect = lambda *_: selection.clear()
        listbox.selection_set.side_effect = lambda index: selection.__setitem__(slice(None), [index])
        listbox.curselection.side_effect = lambda: tuple(selection)
        return listbox

    def assert_selection(self, kind, item):
        app = self.app
        title = kind is CopyKind.TITLE
        self.assertEqual(app.selected_title_id if title else app.selected_description_id, item["id"])
        items = app.title_items if title else app.description_items
        listbox = app.title_list if title else app.description_list
        preview = app.title_preview if title else app.description_preview
        index = items.index(item)
        self.assertEqual(listbox.curselection(), (index,))
        listbox.see.assert_called_with(index)
        preview.insert.assert_called_with("1.0", item["content"])

    def test_initial_refresh_selects_first_items_and_previews_full_content(self):
        for kind in (CopyKind.TITLE, CopyKind.DESCRIPTION):
            items = self.app.title_items if kind is CopyKind.TITLE else self.app.description_items
            self.assert_selection(kind, items[0])

    def test_switch_filters_lists_highlights_style_and_selects_first_items(self):
        app = self.app
        app.select_random_pair()
        app.switch_copy_style("NSFW")
        self.assertIs(app.current_style, CopyStyle.NSFW)
        self.assertIs(app.title_style, CopyStyle.NSFW)
        self.assertIs(app.description_style, CopyStyle.NSFW)
        self.assertEqual({item["style"] for item in app.title_items + app.description_items}, {CopyStyle.NSFW})
        self.assert_selection(CopyKind.TITLE, app.title_items[0])
        self.assert_selection(CopyKind.DESCRIPTION, app.description_items[0])
        self.assertEqual(app.nsfw_style_btn.configure.call_args.kwargs["bg"], "#2563eb")
        self.assertEqual(app.human_style_btn.configure.call_args.kwargs["bg"], "#e7eef8")
        app.copy_selected_copy(CopyKind.TITLE)
        app.root.clipboard_append.assert_called_once_with(app.title_items[0]["content"])
        app.service.consume_copy_item.assert_not_called()
        app.service.list_uploadable_assets.assert_not_called()

    def test_independent_switch_refreshes_only_target_and_mixed_styles_clear_global_highlight(self):
        app = self.app
        app._select_copy_id(CopyKind.TITLE, app.title_items[1]["id"])
        title = app.title_items[1]
        app.title_list.reset_mock()
        app.title_preview.reset_mock()
        app.service.list_copy_items.reset_mock()
        app.switch_section_style(CopyKind.DESCRIPTION, "NSFW")
        self.assertIs(app.current_style, CopyStyle.HUMAN)
        self.assertIs(app.title_style, CopyStyle.HUMAN)
        self.assertIs(app.description_style, CopyStyle.NSFW)
        app.service.list_copy_items.assert_called_once_with(kind=CopyKind.DESCRIPTION, style=CopyStyle.NSFW)
        app.title_list.delete.assert_not_called()
        app.title_preview.delete.assert_not_called()
        self.assertEqual(app.selected_title_id, title["id"])
        self.assertEqual(app.title_list.curselection(), (1,))
        self.assert_selection(CopyKind.DESCRIPTION, app.description_items[0])
        for button in (app.human_style_btn, app.nsfw_style_btn):
            self.assertEqual(button.configure.call_args.kwargs["bg"], "#e7eef8")
        app.switch_section_style(CopyKind.TITLE, CopyStyle.NSFW)
        self.assertIs(app.title_style, CopyStyle.NSFW)
        self.assertEqual(app.nsfw_style_btn.configure.call_args.kwargs["bg"], "#2563eb")
        self.assertEqual(app.title_nsfw_btn.configure.call_args.kwargs["bg"], "#2563eb")
        self.assertEqual(app.description_nsfw_btn.configure.call_args.kwargs["bg"], "#2563eb")
        app.switch_copy_style(CopyStyle.HUMAN)
        self.assertIs(app.title_style, CopyStyle.HUMAN)
        self.assertIs(app.description_style, CopyStyle.HUMAN)
        self.assertEqual(app.human_style_btn.configure.call_args.kwargs["bg"], "#2563eb")

    def test_random_single_selects_scrolls_and_previews_full_content(self):
        app = self.app
        for kind in (CopyKind.TITLE, CopyKind.DESCRIPTION):
            with self.subTest(kind=kind):
                app.select_random_copy(kind)
                items = app.title_items if kind is CopyKind.TITLE else app.description_items
                first, second = items
                self.assert_selection(kind, second)
                app.select_random_copy(kind)
                app.service.pick_random_copy_item.assert_called_with(kind, CopyStyle.HUMAN, exclude_id=second["id"])
                self.assert_selection(kind, first)
                self.assertIn("已随机选择", app.status.set.call_args.args[0])
        app.service.consume_copy_item.assert_not_called()

    def test_random_pair_uses_current_style_and_excludes_each_previous_id(self):
        app = self.app
        app.switch_copy_style(CopyStyle.NSFW)
        app.select_random_pair()
        previous_title, previous_description = app.selected_title_id, app.selected_description_id
        app.service.pick_random_copy_item.reset_mock()
        app.select_random_pair()
        app.service.pick_random_copy_item.assert_has_calls([
            call(CopyKind.TITLE, CopyStyle.NSFW, exclude_id=previous_title),
            call(CopyKind.DESCRIPTION, CopyStyle.NSFW, exclude_id=previous_description),
        ])
        self.assert_selection(CopyKind.TITLE, app.title_items[0])
        self.assert_selection(CopyKind.DESCRIPTION, app.description_items[0])
        self.assertIn("已随机配对", app.status.set.call_args.args[0])

    def test_random_pair_and_single_use_each_sections_style_in_mixed_mode(self):
        app = self.app
        app.switch_section_style(CopyKind.DESCRIPTION, CopyStyle.NSFW)
        previous = (app.selected_title_id, app.selected_description_id)
        app.service.pick_random_copy_item.reset_mock()
        app.select_random_pair()
        app.service.pick_random_copy_item.assert_has_calls([
            call(CopyKind.TITLE, CopyStyle.HUMAN, exclude_id=previous[0]),
            call(CopyKind.DESCRIPTION, CopyStyle.NSFW, exclude_id=previous[1]),
        ])
        self.assert_selection(CopyKind.TITLE, app.title_items[1])
        self.assert_selection(CopyKind.DESCRIPTION, app.description_items[1])
        app.select_random_copy(CopyKind.DESCRIPTION)
        app.service.pick_random_copy_item.assert_called_with(
            CopyKind.DESCRIPTION, CopyStyle.NSFW, exclude_id=app.description_items[1]["id"]
        )
        self.assert_selection(CopyKind.DESCRIPTION, app.description_items[0])

    def test_manual_selection_can_replace_random_choice_and_copy_full_content(self):
        app = self.app
        app.select_random_pair()
        description_id = app.selected_description_id
        app.title_list.selection_set(0)
        app.select_copy(CopyKind.TITLE)
        app.title_list.selection_set(1)
        app.select_copy(CopyKind.TITLE)
        self.assertEqual(app.selected_title_id, app.title_items[1]["id"])
        app.copy_selected_copy(CopyKind.TITLE)
        app.root.clipboard_append.assert_called_once_with(app.title_items[1]["content"])
        self.assertEqual(app.selected_description_id, description_id)

    def test_empty_and_partial_pair_clear_stale_ids_and_report_missing_kind(self):
        app = self.app
        app.select_random_pair()
        self.items[:] = [item for item in self.items if item["kind"] == CopyKind.TITLE]
        app.select_random_pair()
        self.assertIsNotNone(app.selected_title_id)
        self.assertIsNone(app.selected_description_id)
        app.description_preview.insert.assert_called_with("1.0", "当前风格暂无文案")
        self.assertEqual(app.description_preview.configure.call_args.kwargs["fg"], "#94a3b8")
        self.assertIn("缺少简介", app.status.set.call_args.args[0])
        self.items.clear()
        app.select_random_pair()
        self.assertIsNone(app.selected_title_id)
        self.assertIsNone(app.selected_description_id)
        self.assertIn("缺少标题、简介", app.status.set.call_args.args[0])
        app.select_random_copy(CopyKind.TITLE)
        self.assertIn("暂无可用标题", app.status.set.call_args.args[0])

    def test_refresh_preserves_valid_selection_and_replaces_removed_selection_with_first(self):
        app = self.app
        app.select_random_pair()
        selected = next(item for item in self.items if item["id"] == app.selected_title_id)
        self.items.reverse()
        app._refresh_copy_library()
        self.assert_selection(CopyKind.TITLE, selected)
        self.items.remove(selected)
        app._refresh_copy_library()
        self.assert_selection(CopyKind.TITLE, app.title_items[0])

    def test_refresh_repairs_missing_selection_without_changing_valid_id(self):
        app = self.app
        app.title_list.selection_clear(0, tk.END)
        app.selected_description_id = "removed-id"
        app._refresh_copy_library()
        self.assert_selection(CopyKind.TITLE, app.title_items[0])
        self.assert_selection(CopyKind.DESCRIPTION, app.description_items[0])

    def test_import_uses_section_style_and_cancellation_does_nothing(self):
        app = self.app
        app.switch_section_style(CopyKind.DESCRIPTION, CopyStyle.NSFW)
        app.refresh = Mock()
        app.service.import_copy_file.return_value = {"added": 2, "existing": 0}
        for kind in (CopyKind.TITLE, CopyKind.DESCRIPTION):
            with patch("videopublisher.desktop.filedialog.askopenfilename", return_value="copy.fixture"):
                app.import_copy(kind)
            style = CopyStyle.HUMAN if kind is CopyKind.TITLE else CopyStyle.NSFW
            app.service.import_copy_file.assert_called_with(kind, "copy.fixture", style=style)
        app.service.import_copy_file.reset_mock()
        with patch("videopublisher.desktop.filedialog.askopenfilename", return_value=""):
            app.import_copy(CopyKind.TITLE)
        app.service.import_copy_file.assert_not_called()

    def test_failed_switch_cannot_copy_or_consume_old_style(self):
        app = self.app
        app.select_random_pair()
        app.service.list_copy_items.side_effect = RuntimeError("unavailable")
        app.switch_copy_style(CopyStyle.NSFW)
        self.assertEqual(app.title_items + app.description_items, [])
        self.assertIsNone(app.selected_title_id)
        self.assertIsNone(app.selected_description_id)
        app.show_error.assert_called_once()
        app.copy_selected_copy(CopyKind.TITLE)
        app.consume_selected_copy(CopyKind.DESCRIPTION)
        app.root.clipboard_append.assert_not_called()
        app.service.consume_copy_item.assert_not_called()

    def test_failed_section_switch_clears_only_its_old_items(self):
        app = self.app
        title_id = app.selected_title_id
        app.service.list_copy_items.side_effect = RuntimeError("unavailable")
        app.switch_section_style(CopyKind.DESCRIPTION, CopyStyle.NSFW)
        self.assertEqual(app.description_items, [])
        self.assertIsNone(app.selected_description_id)
        self.assertEqual(app.selected_title_id, title_id)
        self.assertEqual(len(app.title_items), 2)
        app.show_error.assert_called_once()


class DesktopCopyStyleTkTests(unittest.TestCase):
    """Exercise actual Tk controls with an isolated database; skip if no display exists."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root_path = Path(temporary.name)
        database = Database(self.root_path / "ui.sqlite3")
        self.addCleanup(database.close)
        self.service = PublisherService(database)
        for style in CopyStyle:
            for kind in (CopyKind.TITLE, CopyKind.DESCRIPTION):
                path = self.root_path / f"{style}-{kind}.fixture"
                path.write_text(f"{style}-{kind}第一条\n完整内容 #标签\n\n{style}-{kind}第二条", encoding="utf-8")
                self.service.import_copy_file(kind, str(path), style)
        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        root.withdraw()
        self.addCleanup(root.destroy)
        with patch("videopublisher.desktop.tk.Tk", return_value=root), patch.object(
            DesktopPublisherApp, "_place_on_left", lambda app: app.root.withdraw()
        ):
            self.app = DesktopPublisherApp(self.service)
        root.geometry("440x620+20000+20000")
        root.deiconify()
        root.update()

    @staticmethod
    def descendants(widget):
        for child in widget.winfo_children():
            yield child
            yield from DesktopCopyStyleTkTests.descendants(child)

    def test_buttons_fit_400_and_440_pixel_windows_at_minimum_height(self):
        app = self.app
        for width in (400, 440):
            with self.subTest(width=width):
                app.root.geometry(f"{width}x620+20000+20000")
                app.root.update()
                self.assertEqual(app.root.winfo_width(), width)
                for button in self.descendants(app.root):
                    if isinstance(button, (tk.Button, ttk.Button, ttk.Checkbutton)) and button.winfo_ismapped():
                        with self.subTest(button=button.cget("text")):
                            self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
                            self.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight())
                            self.assertGreaterEqual(button.winfo_rootx(), app.root.winfo_rootx())
                            self.assertGreaterEqual(button.winfo_rooty(), app.root.winfo_rooty())
                            self.assertLessEqual(button.winfo_rootx() + button.winfo_width(), app.root.winfo_rootx() + width)
                            self.assertLessEqual(button.winfo_rooty() + button.winfo_height(), app.root.winfo_rooty() + 620)
                for listbox, rows in ((app.title_list, 6), (app.description_list, 7)):
                    self.assertEqual(int(listbox.cget("height")), rows)
                    row_height = font.Font(root=app.root, font=listbox.cget("font")).metrics("linespace")
                    self.assertGreaterEqual(listbox.winfo_height(), rows * row_height + 2)
                for preview in (app.title_preview, app.description_preview):
                    self.assertEqual(preview.winfo_height(), preview.winfo_reqheight())

    def test_compact_two_row_header_and_copy_bar_hidden_on_asset_page(self):
        app = self.app
        self.assertIs(app.copy_nav.master, app.asset_nav.master)
        self.assertEqual(app.copy_nav.cget("text"), "文案库")
        self.assertEqual(app.asset_nav.cget("text"), "作品上传")
        for button in (app.copy_nav, app.asset_nav):
            self.assertEqual(int(button.cget("pady")), 3)
            self.assertEqual(int(button.cget("padx")), 8)
        bar_buttons = (app.human_style_btn, app.nsfw_style_btn, app.random_pair_btn)
        self.assertEqual(len({button.master for button in bar_buttons}), 1)
        self.assertLessEqual(max(button.winfo_rooty() for button in bar_buttons)
                             - min(button.winfo_rooty() for button in bar_buttons), 3)
        self.assertLess(app.title_count.winfo_rooty() - app.root.winfo_rooty(), 110)
        self.assertFalse(app.human_style_count.winfo_ismapped())
        self.assertFalse(app.nsfw_style_count.winfo_ismapped())
        app.asset_nav.invoke()
        app.root.update()
        self.assertTrue(app.asset_tab.winfo_ismapped())
        self.assertFalse(app.copy_tab.winfo_ismapped())
        for button in bar_buttons:
            self.assertFalse(button.winfo_ismapped())
        app.copy_nav.invoke()
        app.root.update()
        self.assertTrue(app.copy_tab.winfo_ismapped())

    def test_white_compact_previews_auto_select_and_empty_hint_recovers(self):
        app = self.app
        for kind, items, listbox, preview, lines in (
            (CopyKind.TITLE, app.title_items, app.title_list, app.title_preview, 2),
            (CopyKind.DESCRIPTION, app.description_items, app.description_list, app.description_preview, 3),
        ):
            self.assertEqual(listbox.curselection(), (0,))
            self.assertEqual(preview.get("1.0", "end-1c"), items[0]["content"])
            self.assertEqual(preview.cget("bg"), "#ffffff")
            self.assertEqual(preview.cget("fg"), "#1f2937")
            self.assertEqual(preview.cget("relief"), "solid")
            self.assertEqual(int(preview.cget("bd")), 1)
            self.assertEqual(int(preview.cget("highlightthickness")), 0)
            self.assertEqual(int(preview.cget("padx")), 6)
            self.assertEqual(int(preview.cget("pady")), 4)
            self.assertEqual(int(preview.cget("height")), lines)
            # A later sibling frame can cover a Text packed with in_=frame.
            self.assertIs(preview.master, preview.pack_info()["in"])
            scrollbars = [child for child in preview.master.winfo_children() if isinstance(child, ttk.Scrollbar)]
            self.assertEqual(len(scrollbars), 1)
            self.assertTrue(scrollbars[0].winfo_ismapped())
            for item in items:
                self.service.consume_copy_item(item["id"])
            app._refresh_copy_library()
            self.assertEqual(listbox.size(), 0)
            self.assertEqual(listbox.curselection(), ())
            self.assertEqual(preview.get("1.0", "end-1c"), "当前风格暂无文案")
            self.assertEqual(preview.cget("bg"), "#ffffff")
            self.assertEqual(preview.cget("fg"), "#94a3b8")
            app.switch_section_style(kind, CopyStyle.NSFW)
            self.assertEqual(listbox.curselection(), (0,))
            self.assertEqual(preview.cget("fg"), "#1f2937")

    def test_real_section_buttons_mix_styles_and_global_buttons_resynchronize(self):
        app = self.app
        title_id = app.selected_title_id
        app.description_nsfw_btn.invoke()
        self.assertEqual(app.selected_title_id, title_id)
        self.assertIs(app.title_style, CopyStyle.HUMAN)
        self.assertIs(app.description_style, CopyStyle.NSFW)
        self.assertEqual(app.human_style_btn.cget("bg"), "#e7eef8")
        self.assertEqual(app.nsfw_style_btn.cget("bg"), "#e7eef8")
        self.assertEqual(app.title_human_btn.cget("bg"), "#2563eb")
        self.assertEqual(app.description_nsfw_btn.cget("bg"), "#2563eb")
        self.assertEqual(app.title_count.cget("text"), "真人 2 条")
        self.assertEqual(app.description_count.cget("text"), "NSFW 2 条")
        app.title_nsfw_btn.invoke()
        self.assertEqual(app.nsfw_style_btn.cget("bg"), "#2563eb")
        app.description_human_btn.invoke()
        self.assertEqual(app.nsfw_style_btn.cget("bg"), "#e7eef8")
        app.title_human_btn.invoke()
        self.assertEqual(app.human_style_btn.cget("bg"), "#2563eb")
        app.nsfw_style_btn.invoke()
        self.assertIs(app.title_style, CopyStyle.NSFW)
        self.assertIs(app.description_style, CopyStyle.NSFW)
        self.assertIs(app.current_style, CopyStyle.NSFW)
        app.human_style_btn.invoke()
        self.assertIs(app.title_style, CopyStyle.HUMAN)
        self.assertIs(app.description_style, CopyStyle.HUMAN)
        self.assertIs(app.current_style, CopyStyle.HUMAN)

    def test_real_imports_follow_mixed_section_styles_without_changing_source_files(self):
        app = self.app
        app.description_nsfw_btn.invoke()
        for kind, style in ((CopyKind.TITLE, CopyStyle.HUMAN), (CopyKind.DESCRIPTION, CopyStyle.NSFW)):
            path = self.root_path / f"new-{kind}.fixture"
            content = f"独立导入{kind}正文，完整内容 #标签"
            path.write_text(content, encoding="utf-8")
            before = path.read_bytes()
            with patch("videopublisher.desktop.filedialog.askopenfilename", return_value=str(path)):
                app.import_copy(kind)
            self.assertEqual(path.read_bytes(), before)
            items = self.service.list_copy_items(kind=kind, style=style)
            self.assertEqual(len(items), 3)
            self.assertEqual(items[-1]["content"], content)
            self.assertEqual(items[-1]["style"], style)
        self.assertEqual(app.title_human_btn.cget("text"), "真人 3")
        self.assertEqual(app.title_nsfw_btn.cget("text"), "NSFW 2")
        self.assertEqual(app.description_human_btn.cget("text"), "真人 2")
        self.assertEqual(app.description_nsfw_btn.cget("text"), "NSFW 3")

    def test_long_status_and_long_previews_remain_visible_and_scrollable_at_minimum_size(self):
        app = self.app
        app.root.geometry("400x620+20000+20000")
        app.status.set("已复制到剪贴板。请手动粘贴到网站；确认使用后再删除库存。")
        content = "\n".join(f"完整预览第 {i} 行 #标签" for i in range(30))
        for kind in (CopyKind.TITLE, CopyKind.DESCRIPTION):
            app._set_preview(kind, content)
        app.root.update()
        status_label = next(widget for widget in self.descendants(app.root)
                            if isinstance(widget, ttk.Label) and str(widget.cget("textvariable")) == str(app.status))
        self.assertTrue(status_label.winfo_ismapped())
        self.assertLessEqual(status_label.winfo_rooty() + status_label.winfo_height(), app.root.winfo_rooty() + 620)
        self.assertLessEqual(app.copy_tab.winfo_rooty() + app.copy_tab.winfo_height(), status_label.winfo_rooty())
        for button in self.descendants(app.copy_tab):
            if isinstance(button, (tk.Button, ttk.Button)):
                self.assertTrue(button.winfo_ismapped())
                self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
                self.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight())
                self.assertLessEqual(button.winfo_rooty() + button.winfo_height(), status_label.winfo_rooty())
        for preview in (app.title_preview, app.description_preview):
            self.assertEqual(preview.get("1.0", "end-1c"), content)
            self.assertEqual(preview.cget("state"), "disabled")
            self.assertEqual(preview.winfo_height(), preview.winfo_reqheight())
            self.assertLess(preview.yview()[1], 1.0)
            preview.yview_moveto(1.0)
            app.root.update()
            self.assertEqual(preview.yview()[1], 1.0)

    def test_real_buttons_pair_switch_manual_selection_and_refresh(self):
        app = self.app
        self.assertIs(app.current_style, CopyStyle.HUMAN)
        self.assertEqual(app.human_style_btn.cget("bg"), "#2563eb")
        self.assertEqual(app.human_style_count.cget("text"), "标题 2 / 简介 2")
        app.random_pair_btn.invoke()
        self.assertIsNotNone(app.selected_title_id)
        self.assertIsNotNone(app.selected_description_id)
        app.nsfw_style_btn.invoke()
        self.assertEqual(app.selected_title_id, app.title_items[0]["id"])
        self.assertEqual(app.selected_description_id, app.description_items[0]["id"])
        self.assertEqual(app.title_preview.get("1.0", "end-1c"), app.title_items[0]["content"])
        self.assertEqual(app.description_preview.get("1.0", "end-1c"), app.description_items[0]["content"])
        self.assertEqual(app.nsfw_style_btn.cget("bg"), "#2563eb")
        random_buttons = [button for button in self.descendants(app.copy_tab)
                          if isinstance(button, ttk.Button) and button.cget("text") == "随机选一条"]
        self.assertEqual(len(random_buttons), 2)
        for button in random_buttons:
            button.invoke()
        before = (app.selected_title_id, app.selected_description_id)
        app.random_pair_btn.invoke()
        self.assertNotEqual(app.selected_title_id, before[0])
        self.assertNotEqual(app.selected_description_id, before[1])
        for items, listbox, preview, selected_id in (
            (app.title_items, app.title_list, app.title_preview, app.selected_title_id),
            (app.description_items, app.description_list, app.description_preview, app.selected_description_id),
        ):
            item = items[listbox.curselection()[0]]
            self.assertEqual(item["style"], CopyStyle.NSFW)
            self.assertEqual(item["id"], selected_id)
            self.assertEqual(preview.get("1.0", "end-1c"), item["content"])
        app.title_list.selection_clear(0, tk.END)
        app.title_list.selection_set(1)
        app.title_list.event_generate("<<ListboxSelect>>")
        self.assertEqual(app.selected_title_id, app.title_items[1]["id"])
        app.refresh()
        self.assertEqual(app.title_list.curselection(), (1,))
        self.assertEqual(app.title_preview.get("1.0", "end-1c"), app.title_items[1]["content"])

    def test_consumption_refreshes_current_style_and_counts_only(self):
        app = self.app
        app.random_pair_btn.invoke()
        before = self.service.list_copy_items(style=CopyStyle.NSFW)
        with patch("videopublisher.desktop.messagebox.askyesno", return_value=True):
            app.consume_selected_copy(CopyKind.TITLE)
        self.assertEqual(app.selected_title_id, app.title_items[0]["id"])
        self.assertEqual(app.title_list.curselection(), (0,))
        self.assertEqual(app.title_preview.get("1.0", "end-1c"), app.title_items[0]["content"])
        self.assertEqual(app.human_style_count.cget("text"), "标题 1 / 简介 2")
        self.assertEqual(app.title_human_btn.cget("text"), "真人 1")
        self.assertEqual(app.title_count.cget("text"), "真人 1 条")
        self.assertEqual(self.service.list_copy_items(style=CopyStyle.NSFW), before)

    def test_500_items_per_kind_per_style_random_pair_scrolls_into_view(self):
        app = self.app
        for style in CopyStyle:
            for kind in (CopyKind.TITLE, CopyKind.DESCRIPTION):
                path = self.root_path / f"batch-{style}-{kind}.fixture"
                path.write_text("\n\n".join(f"{style}-{kind}-批量{i}" for i in range(498)), encoding="utf-8")
                self.service.import_copy_file(kind, str(path), style)
        app.root.geometry("400x620+20000+20000")
        app.root.update()
        for style in CopyStyle:
            app.switch_copy_style(style)
            with patch("videopublisher.services.random.choice", side_effect=lambda items: items[-1]):
                app.random_pair_btn.invoke()
            app.root.update()
            self.assertEqual(app.human_style_count.cget("text"), "标题 500 / 简介 500")
            self.assertEqual(app.nsfw_style_count.cget("text"), "标题 500 / 简介 500")
            for human, nsfw in ((app.title_human_btn, app.title_nsfw_btn),
                                (app.description_human_btn, app.description_nsfw_btn)):
                self.assertEqual(human.cget("text"), "真人 500")
                self.assertEqual(nsfw.cget("text"), "NSFW 500")
                for button in (human, nsfw):
                    self.assertTrue(button.winfo_ismapped())
                    self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
            for listbox in (app.title_list, app.description_list):
                self.assertEqual(listbox.size(), 500)
                self.assertEqual(listbox.curselection(), (499,))
                self.assertIsNotNone(listbox.bbox(499))
                self.assertEqual(listbox.yview()[1], 1.0)
        description_selection, description_view = app.description_list.curselection(), app.description_list.yview()
        app.title_human_btn.invoke()
        self.assertEqual(app.description_list.curselection(), description_selection)
        self.assertEqual(app.description_list.yview(), description_view)
        app._select_copy_id(CopyKind.DESCRIPTION, app.description_items[0]["id"])
        with patch("videopublisher.services.random.choice", side_effect=lambda items: items[-1]):
            app.random_pair_btn.invoke()
        app.root.update()
        self.assertEqual(app.title_items[499]["style"], CopyStyle.HUMAN)
        self.assertEqual(app.description_items[499]["style"], CopyStyle.NSFW)
        for listbox in (app.title_list, app.description_list):
            self.assertEqual(listbox.curselection(), (499,))
            self.assertIsNotNone(listbox.bbox(499))
