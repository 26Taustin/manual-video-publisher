from __future__ import annotations

import queue
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from .domain import CopyKind, CopyStyle
from .database import Database
from .services import PublisherService, ServiceError


class DesktopPublisherApp:
    """A compact always-on-top helper for manual browser publishing."""

    def __init__(self, service: PublisherService) -> None:
        self.service = service
        self.root = tk.Tk()
        self.root.title("本地发布辅助工具")
        self.root.configure(bg="#f4f7fb")
        self.root.minsize(400, 620)
        self._place_on_left()
        self.topmost = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value="就绪：先导入文案和作品文件夹 TXT。")
        self.current_style = CopyStyle.HUMAN
        self.title_style: CopyStyle = CopyStyle.HUMAN
        self.description_style: CopyStyle = CopyStyle.HUMAN
        self.title_items: list[dict[str, Any]] = []
        self.description_items: list[dict[str, Any]] = []
        self.asset_items: list[dict[str, Any]] = []
        self.uploaded_items: list[dict[str, Any]] = []
        self.selected_asset_id: str | None = None
        self.selected_title_id: str | None = None
        self.selected_description_id: str | None = None
        self.selected_uploaded_id: str | None = None
        self.scan_events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.scan_running = False
        self.scan_imported: dict[str, int] | None = None
        self.scan_config: str | None = None
        self.asset_page = 0
        self.search_after: str | None = None

        self._build_window()
        self.refresh()

    def _place_on_left(self) -> None:
        self.root.update_idletasks()
        height = min(700, self.root.winfo_screenheight() - 120)
        self.root.geometry(f"440x{height}+8+55")
        self.root.attributes("-topmost", True)

    def _build_window(self) -> None:
        style = ttk.Style(self.root)
        style.configure("Title.TLabel", font=("Microsoft YaHei", 12, "bold"))
        style.configure("Section.TLabelframe.Label", font=("Microsoft YaHei", 10, "bold"))
        style.configure("Hint.TLabel", foreground="#607086")
        style.configure("Danger.TButton", foreground="#a5242a")
        style.configure("Copy.TButton", padding=(3, 0))
        style.configure("Danger.Copy.TButton", foreground="#a5242a")

        outer = ttk.Frame(self.root, padding=6)
        outer.pack(fill="both", expand=True)

        top = ttk.Frame(outer)
        top.pack(fill="x", pady=(0, 3))
        ttk.Label(top, text="本地发布辅助工具", style="Title.TLabel").pack(side="left")
        ttk.Checkbutton(top, text="置顶", variable=self.topmost, command=self._set_topmost).pack(side="right")
        nav = ttk.Frame(top)
        nav.pack(side="right", padx=(4, 6))
        self.copy_nav = tk.Button(nav, text="文案库", font=("Microsoft YaHei", 9, "bold"), bd=0, highlightthickness=0, padx=8, pady=3, command=lambda: self.show_page("copy"))
        self.copy_nav.pack(side="left", padx=(0, 2))
        self.asset_nav = tk.Button(nav, text="作品上传", font=("Microsoft YaHei", 9, "bold"), bd=0, highlightthickness=0, padx=8, pady=3, command=lambda: self.show_page("asset"))
        self.asset_nav.pack(side="left")
        content = ttk.Frame(outer)
        content.pack(fill="both", expand=True)
        self.copy_tab = ttk.Frame(content)
        self.asset_tab = ttk.Frame(content, padding=3)

        self.copy_tab.columnconfigure(0, weight=1)
        self.copy_tab.rowconfigure((1, 2), weight=1)
        self._build_copy_style_bar()
        self._build_copy_section(self.copy_tab, "标题文案", CopyKind.TITLE)
        self._build_copy_section(self.copy_tab, "简介文案", CopyKind.DESCRIPTION)

        self.current_frame = ttk.LabelFrame(self.asset_tab, text="当前准备上传", style="Section.TLabelframe", padding=8)
        self.current_name = ttk.Label(self.current_frame, text="未选择作品", style="Hint.TLabel", wraplength=380)
        self.current_name.pack(anchor="w")
        self.current_path = ttk.Label(self.current_frame, text="在下方点选一条视频后，软件会记住它。", style="Hint.TLabel", wraplength=380)
        self.current_path.pack(anchor="w", pady=(2, 6))
        current_buttons = ttk.Frame(self.current_frame)
        current_buttons.pack(fill="x")
        ttk.Button(current_buttons, text="打开所在文件夹并选中", command=self.open_selected_asset).pack(side="left", expand=True, fill="x", padx=(0, 4))
        ttk.Button(current_buttons, text="复制文件名", command=self.copy_selected_filename).pack(side="left", expand=True, fill="x", padx=2)
        ttk.Button(current_buttons, text="已上传，改名", command=self.mark_selected_uploaded, style="Danger.TButton").pack(side="left", expand=True, fill="x", padx=(4, 0))

        self.current_frame.pack(fill="x", pady=(0, 8))
        self._build_asset_section(self.asset_tab)

        ttk.Label(outer, textvariable=self.status, style="Hint.TLabel", wraplength=380).pack(side="bottom", fill="x", pady=(4, 0), before=content)
        self.show_page("copy")

    def _build_copy_style_bar(self) -> None:
        bar = ttk.Frame(self.copy_tab)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        bar.columnconfigure(2, weight=1)
        self.human_style_btn = tk.Button(
            bar, text="全部：真人亲切", font=("Microsoft YaHei", 9, "bold"), bd=0, highlightthickness=0, padx=6, pady=3,
            command=lambda: self.switch_copy_style(CopyStyle.HUMAN),
        )
        self.human_style_btn.grid(row=0, column=0, padx=(0, 2))
        self.nsfw_style_btn = tk.Button(
            bar, text="全部：NSFW引流", font=("Microsoft YaHei", 9, "bold"), bd=0, highlightthickness=0, padx=6, pady=3,
            command=lambda: self.switch_copy_style(CopyStyle.NSFW),
        )
        self.nsfw_style_btn.grid(row=0, column=1)
        # Preserve the old count attributes without adding visible header rows.
        self.human_style_count = ttk.Label(bar, style="Hint.TLabel", anchor="center")
        self.nsfw_style_count = ttk.Label(bar, style="Hint.TLabel", anchor="center")
        self.random_pair_btn = ttk.Button(bar, text="一键随机配对", width=0, command=self.select_random_pair)
        self.random_pair_btn.grid(row=0, column=2, sticky="e", padx=(6, 0))

    def _build_copy_section(self, parent: ttk.Frame, label: str, kind: CopyKind) -> None:
        frame = ttk.LabelFrame(parent, text=label, style="Section.TLabelframe", padding=2)
        frame.grid(row=1 if kind is CopyKind.TITLE else 2, column=0, sticky="nsew", pady=(0, 4))
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        header = ttk.Frame(frame)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 3))
        header.columnconfigure(0, weight=1)
        human_btn = tk.Button(
            header, font=("Microsoft YaHei", 9), bd=0, highlightthickness=0, padx=6, pady=0,
            command=lambda: self.switch_section_style(kind, CopyStyle.HUMAN),
        )
        nsfw_btn = tk.Button(
            header, font=("Microsoft YaHei", 9), bd=0, highlightthickness=0, padx=6, pady=0,
            command=lambda: self.switch_section_style(kind, CopyStyle.NSFW),
        )
        human_btn.grid(row=0, column=1, padx=(0, 2))
        nsfw_btn.grid(row=0, column=2)
        list_frame = ttk.Frame(frame)
        preview_frame = ttk.Frame(frame)
        if kind is CopyKind.TITLE:
            self.title_human_btn, self.title_nsfw_btn = human_btn, nsfw_btn
            self.title_count = ttk.Label(header, style="Hint.TLabel")
            self.title_list = tk.Listbox(list_frame, height=6, exportselection=False)
            self.title_preview = tk.Text(preview_frame, height=2, wrap="word", state="disabled", font=("Microsoft YaHei", 9))
            self.title_list.bind("<<ListboxSelect>>", lambda _event: self.select_copy(kind))
        else:
            self.description_human_btn, self.description_nsfw_btn = human_btn, nsfw_btn
            self.description_count = ttk.Label(header, style="Hint.TLabel")
            self.description_list = tk.Listbox(list_frame, height=7, exportselection=False)
            self.description_preview = tk.Text(preview_frame, height=3, wrap="word", state="disabled", font=("Microsoft YaHei", 9))
            self.description_list.bind("<<ListboxSelect>>", lambda _event: self.select_copy(kind))

        count = self.title_count if kind is CopyKind.TITLE else self.description_count
        listbox = self.title_list if kind is CopyKind.TITLE else self.description_list
        preview = self.title_preview if kind is CopyKind.TITLE else self.description_preview
        count.grid(row=0, column=0, sticky="w")
        list_frame.grid(row=1, column=0, sticky="nsew")
        listbox.configure(bg="#ffffff", fg="#1f2937", relief="solid", bd=1, highlightthickness=0,
                          selectbackground="#2563eb", selectforeground="#ffffff", selectborderwidth=0, activestyle="none")
        listbox.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=listbox.yview)
        scrollbar.pack(side="right", fill="y")
        listbox.configure(yscrollcommand=scrollbar.set)
        preview_frame.grid(row=2, column=0, sticky="ew", pady=2)
        preview.configure(width=1, bg="#ffffff", fg="#1f2937", relief="solid", bd=1, highlightthickness=0, padx=6, pady=4)
        preview_scrollbar = ttk.Scrollbar(preview_frame, orient="vertical", command=preview.yview)
        preview_scrollbar.pack(side="right", fill="y")
        preview.pack(side="left", fill="x", expand=True)
        preview.configure(yscrollcommand=preview_scrollbar.set)
        preview.bind("<Key>", lambda _event: "break")
        buttons = ttk.Frame(frame)
        buttons.grid(row=3, column=0, sticky="ew")
        ttk.Button(buttons, text="导入 TXT", width=0, command=lambda: self.import_copy(kind), style="Copy.TButton").pack(side="left", expand=True, fill="x", padx=(0, 3))
        ttk.Button(buttons, text="随机选一条", width=0, command=lambda: self.select_random_copy(kind), style="Copy.TButton").pack(side="left", expand=True, fill="x", padx=(0, 3))
        ttk.Button(buttons, text="复制所选", width=0, command=lambda: self.copy_selected_copy(kind), style="Copy.TButton").pack(side="left", expand=True, fill="x", padx=(0, 3))
        ttk.Button(buttons, text="已使用并删除", width=0, command=lambda: self.consume_selected_copy(kind), style="Danger.Copy.TButton").pack(side="left", expand=True, fill="x")

    def _build_asset_section(self, parent: ttk.Frame) -> None:
        frame = ttk.LabelFrame(parent, text="未上传作品", style="Section.TLabelframe", padding=7)
        frame.pack(fill="both", expand=True)
        toolbar = ttk.Frame(frame)
        toolbar.pack(fill="x", pady=(0, 5))
        self.import_sources_button = ttk.Button(toolbar, text="导入作品文件夹 TXT", command=self.import_sources)
        self.import_sources_button.pack(side="left", expand=True, fill="x", padx=(0, 3))
        self.scan_sources_button = ttk.Button(toolbar, text="重新扫描", command=self.start_scan)
        self.scan_sources_button.pack(side="left", expand=True, fill="x", padx=(3, 0))
        self.asset_search = tk.StringVar()
        search = ttk.Entry(frame, textvariable=self.asset_search)
        search.pack(fill="x", pady=(0, 5))
        search.insert(0, "输入文件名筛选")
        search.bind("<FocusIn>", self._clear_search_hint)
        search.bind("<KeyRelease>", self.schedule_asset_search)
        pages = ttk.Frame(frame)
        pages.pack(fill="x", pady=(0, 4))
        self.asset_previous = ttk.Button(pages, text="上一页", command=lambda: self.change_asset_page(-1))
        self.asset_previous.pack(side="left")
        self.asset_page_label = ttk.Label(pages, style="Hint.TLabel")
        self.asset_page_label.pack(side="left", expand=True)
        self.asset_next = ttk.Button(pages, text="下一页", command=lambda: self.change_asset_page(1))
        self.asset_next.pack(side="right")
        asset_list_frame = ttk.Frame(frame)
        asset_list_frame.pack(fill="both", expand=True)
        self.asset_list = tk.Listbox(asset_list_frame, height=9, exportselection=False)
        self.asset_list.pack(side="left", fill="both", expand=True)
        asset_scrollbar = ttk.Scrollbar(asset_list_frame, orient="vertical", command=self.asset_list.yview)
        asset_scrollbar.pack(side="right", fill="y")
        self.asset_list.configure(yscrollcommand=asset_scrollbar.set)
        self.asset_list.bind("<<ListboxSelect>>", self.select_asset)
        self.asset_list.bind("<Double-Button-1>", lambda _event: self.open_selected_asset())
        self.asset_preview = ttk.Label(frame, text="单击选择；双击可打开所在文件夹并选中该文件。", style="Hint.TLabel", wraplength=380)
        self.asset_preview.pack(anchor="w", pady=(5, 3))
        uploaded = ttk.Frame(frame)
        uploaded.pack(fill="x", pady=(3, 0))
        self.uploaded_choice = ttk.Combobox(uploaded, state="readonly")
        self.uploaded_choice.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.uploaded_choice.bind("<<ComboboxSelected>>", self.select_uploaded)
        ttk.Button(uploaded, text="撤销上次改名", command=self.undo_selected_uploaded).pack(side="right")

    def _set_topmost(self) -> None:
        self.root.attributes("-topmost", bool(self.topmost.get()))

    def show_page(self, page: str) -> None:
        self.copy_tab.pack_forget()
        self.asset_tab.pack_forget()
        active = self.copy_nav if page == "copy" else self.asset_nav
        inactive = self.asset_nav if page == "copy" else self.copy_nav
        (self.copy_tab if page == "copy" else self.asset_tab).pack(fill="both", expand=True)
        active.configure(bg="#2563eb", fg="white", activebackground="#1d4ed8", activeforeground="white")
        inactive.configure(bg="#e7eef8", fg="#29415f", activebackground="#d7e3f4", activeforeground="#29415f")

    def _clear_search_hint(self, _event: tk.Event) -> None:
        if self.asset_search.get() == "输入文件名筛选":
            self.asset_search.set("")

    def refresh(self) -> None:
        try:
            self._refresh_copy_library()
            self.asset_items = self.service.list_uploadable_assets()
            self.uploaded_items = self.service.list_marked_uploaded_assets()
            if not any(item["id"] == self.selected_asset_id for item in self.asset_items):
                self.selected_asset_id = None
            self.render_assets()
            self.render_uploaded()
            self.render_current_asset()
        except Exception as error:
            self.show_error(error)

    def _copy_style(self, kind: CopyKind) -> CopyStyle:
        return self.title_style if kind is CopyKind.TITLE else self.description_style

    def _refresh_copy_library(self, kind: CopyKind | None = None) -> None:
        self._refresh_copy_style_buttons()
        for section in ((kind,) if kind is not None else (CopyKind.TITLE, CopyKind.DESCRIPTION)):
            items = self.service.list_copy_items(kind=section, style=self._copy_style(section))
            if section is CopyKind.TITLE:
                self.title_items = items
            else:
                self.description_items = items
            self._render_copy_list(section)

    @staticmethod
    def _highlight_style_button(button: tk.Button, selected: bool) -> None:
        if selected:
            button.configure(bg="#2563eb", fg="white", activebackground="#1d4ed8", activeforeground="white")
        else:
            button.configure(bg="#e7eef8", fg="#29415f", activebackground="#d7e3f4", activeforeground="#29415f")

    def _refresh_copy_style_buttons(self) -> None:
        counts = self.service.count_copy_items_by_style()
        for style, button, count in (
            (CopyStyle.HUMAN, self.human_style_btn, self.human_style_count),
            (CopyStyle.NSFW, self.nsfw_style_btn, self.nsfw_style_count),
        ):
            self._highlight_style_button(button, self.title_style is style and self.description_style is style)
            count.configure(text=f"标题 {counts[style]['TITLE']} / 简介 {counts[style]['DESCRIPTION']}")
        for kind, human_btn, nsfw_btn in (
            (CopyKind.TITLE, self.title_human_btn, self.title_nsfw_btn),
            (CopyKind.DESCRIPTION, self.description_human_btn, self.description_nsfw_btn),
        ):
            for style, button, label in ((CopyStyle.HUMAN, human_btn, "真人"), (CopyStyle.NSFW, nsfw_btn, "NSFW")):
                button.configure(text=f"{label} {counts[style][kind]}")
                self._highlight_style_button(button, self._copy_style(kind) is style)

    def switch_copy_style(self, style: CopyStyle | str) -> None:
        self.current_style = CopyStyle(style)
        self.title_style = self.current_style
        self.description_style = self.current_style
        self.selected_title_id = None
        self.selected_description_id = None
        self.title_items = []
        self.description_items = []
        self._render_copy_list(CopyKind.TITLE)
        self._render_copy_list(CopyKind.DESCRIPTION)
        try:
            self._refresh_copy_library()
            label = "真人亲切版" if self.current_style is CopyStyle.HUMAN else "NSFW引流版"
            self.status.set(f"已切换到{label}：可手动点选或随机选择文案。")
        except Exception as error:
            self.show_error(error)

    def switch_section_style(self, kind: CopyKind, style: CopyStyle | str) -> None:
        style = CopyStyle(style)
        if kind is CopyKind.TITLE:
            self.title_style = style
            self.selected_title_id = None
            self.title_items = []
        else:
            self.description_style = style
            self.selected_description_id = None
            self.description_items = []
        self._render_copy_list(kind)
        try:
            self._refresh_copy_library(kind)
            label = "标题" if kind is CopyKind.TITLE else "简介"
            style_label = "真人亲切版" if style is CopyStyle.HUMAN else "NSFW引流版"
            self.status.set(f"{label}已切换到{style_label}，另一区保持不变。")
        except Exception as error:
            self.show_error(error)

    def _render_copy_list(self, kind: CopyKind) -> None:
        items = self.title_items if kind is CopyKind.TITLE else self.description_items
        listbox = self.title_list if kind is CopyKind.TITLE else self.description_list
        count = self.title_count if kind is CopyKind.TITLE else self.description_count
        listbox.delete(0, tk.END)
        for item in items:
            first_line = item["content"].splitlines()[0].strip()
            listbox.insert(tk.END, first_line[:46] + ("…" if len(first_line) > 46 else ""))
        label = "真人" if self._copy_style(kind) is CopyStyle.HUMAN else "NSFW"
        count.configure(text=f"{label} {len(items)} 条")
        selected_id = self.selected_title_id if kind is CopyKind.TITLE else self.selected_description_id
        self._select_copy_id(kind, selected_id)

    def _select_copy_id(self, kind: CopyKind, copy_id: str | None) -> bool:
        items = self.title_items if kind is CopyKind.TITLE else self.description_items
        listbox = self.title_list if kind is CopyKind.TITLE else self.description_list
        index = next((index for index, item in enumerate(items) if item["id"] == copy_id), None)
        if index is None and items:
            index = 0
        listbox.selection_clear(0, tk.END)
        if index is not None:
            listbox.selection_set(index)
            listbox.activate(index)
            listbox.see(index)
            self.select_copy(kind)
            return True
        if kind is CopyKind.TITLE:
            self.selected_title_id = None
        else:
            self.selected_description_id = None
        self._set_preview(kind, "当前风格暂无文案", empty=True)
        return False

    def _pick_random_copy(self, kind: CopyKind) -> bool:
        selected_id = self.selected_title_id if kind is CopyKind.TITLE else self.selected_description_id
        item = self.service.pick_random_copy_item(kind, self._copy_style(kind), exclude_id=selected_id)
        return self._select_copy_id(kind, item["id"] if item else None)

    def select_random_copy(self, kind: CopyKind) -> None:
        try:
            self._refresh_copy_library(kind)
            label = "标题" if kind is CopyKind.TITLE else "简介"
            if self._pick_random_copy(kind):
                self.status.set(f"已随机选择一条{label}，可直接复制或手动改选。")
            else:
                self.status.set(f"当前风格暂无可用{label}，请先导入 TXT。")
        except Exception as error:
            self.show_error(error)

    def select_random_pair(self) -> None:
        try:
            self._refresh_copy_library()
            title_selected = self._pick_random_copy(CopyKind.TITLE)
            description_selected = self._pick_random_copy(CopyKind.DESCRIPTION)
            if title_selected and description_selected:
                self.status.set("已随机配对标题和简介，可分别复制或手动改选。")
            else:
                missing = "、".join(label for label, selected in (("标题", title_selected), ("简介", description_selected)) if not selected)
                self.status.set(f"未完成配对：当前风格缺少{missing}；已有文案已选中。")
        except Exception as error:
            self.show_error(error)

    def select_copy(self, kind: CopyKind) -> None:
        listbox = self.title_list if kind is CopyKind.TITLE else self.description_list
        items = self.title_items if kind is CopyKind.TITLE else self.description_items
        selected = listbox.curselection()
        if not selected:
            return
        item = items[selected[0]]
        if kind is CopyKind.TITLE:
            self.selected_title_id = item["id"]
        else:
            self.selected_description_id = item["id"]
        self._set_preview(kind, item["content"])

    def _set_preview(self, kind: CopyKind, content: str, *, empty: bool = False) -> None:
        preview = self.title_preview if kind is CopyKind.TITLE else self.description_preview
        preview.configure(state="normal")
        preview.delete("1.0", tk.END)
        preview.insert("1.0", content)
        preview.configure(state="disabled", fg="#94a3b8" if empty else "#1f2937")

    def import_copy(self, kind: CopyKind) -> None:
        label = "标题" if kind is CopyKind.TITLE else "简介"
        path = filedialog.askopenfilename(title=f"选择{label} TXT", filetypes=[("TXT 文件", "*.txt"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            result = self.service.import_copy_file(kind, path, style=self._copy_style(kind))
            self.status.set(f"{label}导入完成：新增 {result['added']} 条，已有 {result['existing']} 条。")
            self.refresh()
        except Exception as error:
            self.show_error(error)

    def copy_selected_copy(self, kind: CopyKind) -> None:
        selected_id = self.selected_title_id if kind is CopyKind.TITLE else self.selected_description_id
        items = self.title_items if kind is CopyKind.TITLE else self.description_items
        item = next((value for value in items if value["id"] == selected_id), None)
        if not item:
            self.show_info("请先从列表选择一条文案。")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(item["content"])
        self.root.update()
        self.status.set("已复制到剪贴板。请手动粘贴到网站；确认使用后再删除库存。")

    def consume_selected_copy(self, kind: CopyKind) -> None:
        selected_id = self.selected_title_id if kind is CopyKind.TITLE else self.selected_description_id
        if not selected_id:
            self.show_info("请先选择一条已使用的文案。")
            return
        if not messagebox.askyesno("确认删除", "确认这条文案已经使用？删除后不会再次出现在库存中。", parent=self.root):
            return
        try:
            self.service.consume_copy_item(selected_id)
            if kind is CopyKind.TITLE:
                self.selected_title_id = None
            else:
                self.selected_description_id = None
            self.status.set("已从文案库存删除。")
            self.refresh()
        except Exception as error:
            self.show_error(error)

    def import_sources(self) -> None:
        if self.scan_running:
            return
        path = filedialog.askopenfilename(title="选择作品文件夹 TXT", filetypes=[("TXT 文件", "*.txt"), ("所有文件", "*.*")])
        if not path:
            return
        self.start_scan(source_config=path)

    def start_scan(self, source_config: str | None = None) -> None:
        if self.scan_running:
            self.status.set("后台扫描仍在进行，请稍候。")
            return
        self.scan_running = True
        self.scan_imported = None
        self.scan_config = source_config
        self.scan_events = queue.Queue()
        self.import_sources_button.state(["disabled"])
        self.scan_sources_button.state(["disabled"])
        self.status.set("正在后台扫描作品路径和文件名… 文案库仍可继续使用。")
        threading.Thread(target=self._scan_worker, name="video-source-scan", daemon=True).start()
        self.root.after(100, self._poll_scan_events)

    def _scan_worker(self) -> None:
        database: Database | None = None
        try:
            database = Database(self.service.database.path)
            worker = PublisherService(database)
            if self.scan_config:
                imported = worker.import_source_config(self.scan_config)
                self.scan_events.put(("imported", imported))
            result = worker.scan_sources(progress=lambda update: self.scan_events.put(("progress", update)))
            self.scan_events.put(("done", result))
        except Exception as error:
            self.scan_events.put(("error", error))
        finally:
            if database is not None:
                database.close()

    def _poll_scan_events(self) -> None:
        finished = False
        for _ in range(40):
            try:
                event, value = self.scan_events.get_nowait()
            except queue.Empty:
                break
            if event == "imported":
                self.scan_imported = value
            elif event == "progress":
                self.status.set(
                    f"后台扫描：已检查 {value['scanned']} 条，未变 {value['unchanged']} 条，"
                    f"目录 {value['folders_done']}/{value['folders_total']}。"
                )
            elif event == "done":
                self.scan_running = False
                self.import_sources_button.state(["!disabled"])
                self.scan_sources_button.state(["!disabled"])
                prefix = ""
                if self.scan_imported is not None:
                    prefix = f"导入 {self.scan_imported['added']} 个目录；"
                self.status.set(
                    f"{prefix}扫描完成：新增 {value['added']}，未变 {value['unchanged']}，"
                    f"已跳过上传标记 {value['marked_uploaded']}。"
                )
                self.scan_imported = None
                self.refresh()
                finished = True
            elif event == "error":
                self.scan_running = False
                self.import_sources_button.state(["!disabled"])
                self.scan_sources_button.state(["!disabled"])
                self.scan_imported = None
                self.show_error(value)
                finished = True
        if not finished:
            self.root.after(100, self._poll_scan_events)

    def schedule_asset_search(self, _event: tk.Event | None = None) -> None:
        if self.search_after is not None:
            self.root.after_cancel(self.search_after)
        self.asset_page = 0
        self.search_after = self.root.after(180, self._run_asset_search)

    def _run_asset_search(self) -> None:
        self.search_after = None
        self.render_assets()

    def change_asset_page(self, direction: int) -> None:
        self.asset_page += direction
        self.render_assets()

    def render_assets(self) -> None:
        query = self.asset_search.get().strip().lower()
        if query == "输入文件名筛选":
            query = ""
        matches = [
            item for item in self.asset_items
            if not query or query in f"{item['filename']} {item['full_path']} {item['person_name']}".lower()
        ]
        pages = max(1, (len(matches) + 199) // 200)
        self.asset_page = max(0, min(self.asset_page, pages - 1))
        start = self.asset_page * 200
        self.visible_assets = matches[start:start + 200]
        self.asset_list.delete(0, tk.END)
        if self.visible_assets:
            self.asset_list.insert(tk.END, *(f"{item['filename']}  ·  {item['person_name']}" for item in self.visible_assets))
        self.asset_page_label.configure(text=f"共 {len(matches)} 条 · 第 {self.asset_page + 1}/{pages} 页")
        self.asset_previous.state(["disabled" if self.asset_page == 0 else "!disabled"])
        self.asset_next.state(["disabled" if self.asset_page == pages - 1 else "!disabled"])
        selected_index = next((index for index, item in enumerate(self.visible_assets) if item["id"] == self.selected_asset_id), None)
        if selected_index is not None:
            self.asset_list.selection_set(selected_index)
            self.asset_list.see(selected_index)
        self.asset_preview.configure(text="单击选择；双击可打开所在文件夹并选中该文件。" if not self.selected_asset_id else self._selected_asset()["full_path"])

    def select_asset(self, _event: tk.Event | None = None) -> None:
        selected = self.asset_list.curselection()
        if not selected:
            return
        self.selected_asset_id = self.visible_assets[selected[0]]["id"]
        self.render_current_asset()
        self.asset_preview.configure(text=self._selected_asset()["full_path"])

    def _selected_asset(self) -> dict[str, Any] | None:
        return next((item for item in self.asset_items if item["id"] == self.selected_asset_id), None)

    def render_current_asset(self) -> None:
        asset = self._selected_asset()
        if not asset:
            self.current_name.configure(text="未选择作品")
            self.current_path.configure(text="在下方点选一条视频后，软件会记住它。")
            return
        self.current_name.configure(text=asset["filename"])
        self.current_path.configure(text=asset["full_path"])

    def open_selected_asset(self) -> None:
        asset = self._selected_asset()
        if not asset:
            self.show_info("请先选择一条未上传作品。")
            return
        try:
            checked = self.service.get_uploadable_asset(asset["id"])
            subprocess.Popen(["explorer.exe", f"/select,{checked['full_path']}"])
            self.status.set("资源管理器已打开并选中当前作品。拖入网站后，再回来确认改名。")
        except Exception as error:
            self.show_error(error)

    def copy_selected_filename(self) -> None:
        asset = self._selected_asset()
        if not asset:
            self.show_info("请先选择一条未上传作品。")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(asset["filename"])
        self.root.update()
        self.status.set("当前作品文件名已复制。")

    def mark_selected_uploaded(self) -> None:
        asset = self._selected_asset()
        if not asset:
            self.show_info("请先选择一条未上传作品。")
            return
        target_name = Path(asset["filename"]).with_name(f"{Path(asset['filename']).stem}____UPLOADED{Path(asset['filename']).suffix}").name
        if not messagebox.askyesno("确认上传成功", f"确认已经上传：\n{asset['filename']}\n\n软件将改名为：\n{target_name}", parent=self.root):
            return
        try:
            self.service.mark_asset_uploaded(asset["id"])
            self.selected_asset_id = None
            self.status.set("已改名并从未上传列表移除。")
            self.refresh()
        except Exception as error:
            self.show_error(error)

    def render_uploaded(self) -> None:
        values = [item["filename"] for item in self.uploaded_items]
        self.uploaded_choice.configure(values=values)
        if values:
            self.uploaded_choice.current(0)
            self.selected_uploaded_id = self.uploaded_items[0]["id"]
        else:
            self.uploaded_choice.set("暂无可撤销记录")
            self.selected_uploaded_id = None

    def select_uploaded(self, _event: tk.Event | None = None) -> None:
        index = self.uploaded_choice.current()
        self.selected_uploaded_id = self.uploaded_items[index]["id"] if index >= 0 else None

    def undo_selected_uploaded(self) -> None:
        item = next((value for value in self.uploaded_items if value["id"] == self.selected_uploaded_id), None)
        if not item:
            self.show_info("没有可撤销的上传改名记录。")
            return
        if not messagebox.askyesno("撤销上传标记", f"恢复文件名并重新列为未上传作品？\n{item['filename']}", parent=self.root):
            return
        try:
            self.service.undo_asset_uploaded(item["id"])
            self.status.set("已恢复原文件名和未上传状态。")
            self.refresh()
        except Exception as error:
            self.show_error(error)

    def show_info(self, message: str) -> None:
        messagebox.showinfo("本地发布辅助工具", message, parent=self.root)

    def show_error(self, error: Exception) -> None:
        message = str(error) if isinstance(error, ServiceError) else f"操作失败：{error}"
        self.status.set(message)
        messagebox.showerror("本地发布辅助工具", message, parent=self.root)

    def run(self) -> None:
        self.root.mainloop()
