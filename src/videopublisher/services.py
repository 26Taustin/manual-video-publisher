from __future__ import annotations

import csv
import json
import logging
import random
import re
import sqlite3
import stat
import time
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from .adapters import AdapterRegistry
from .credentials import CredentialStore, CredentialStoreError, WindowsCredentialStore
from .database import Database
from .domain import (
    AssetStatus,
    CopyKind,
    CopyStyle,
    PlatformAccount,
    PublishRequest,
    SelectionMode,
    TargetStatus,
    TaskStatus,
)


VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".avi", ".webm", ".mkv"}
UPLOADED_SUFFIX = "____UPLOADED"


class ServiceError(RuntimeError):
    """An operation cannot be completed without changing persistent state."""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def new_id() -> str:
    return str(uuid.uuid4())


def as_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


class PublisherService:
    def __init__(
        self,
        database: Database,
        adapters: AdapterRegistry | None = None,
        credentials: CredentialStore | None = None,
    ) -> None:
        self.database = database
        self.connection = database.connection
        self.adapters = adapters or AdapterRegistry()
        self.credentials = credentials

    def bootstrap(self) -> None:
        """Create useful local defaults and recover targets interrupted by a shutdown."""
        with self.database.write_transaction() as conn:
            for platform, website_url in (
                ("YouTube", "https://studio.youtube.com/"),
                ("X", "https://x.com/compose/post"),
                ("Instagram", "https://www.instagram.com/"),
            ):
                exists = conn.execute(
                    "SELECT 1 FROM platform_account WHERE platform = ? AND name = ?",
                    (platform, f"{platform} Mock 1"),
                ).fetchone()
                if not exists:
                    conn.execute(
                        """INSERT INTO platform_account
                           (id, platform, name, website_url, adapter_type, enabled, created_at)
                           VALUES (?, ?, ?, ?, 'mock', 1, ?)""",
                        (new_id(), platform, f"{platform} Mock 1", website_url, now()),
                    )

            interrupted = conn.execute(
                "SELECT id FROM task_target WHERE status = ?", (TargetStatus.RUNNING,)
            ).fetchall()
            for target in interrupted:
                conn.execute(
                    """UPDATE task_target SET status = ?, error_code = ?, error_message = ?,
                       completed_at = ? WHERE id = ?""",
                    (
                        TargetStatus.FAILED,
                        "INTERRUPTED",
                        "Application stopped while this target was running; retry it after review.",
                        now(),
                        target["id"],
                    ),
                )
            for task in conn.execute(
                "SELECT id FROM publish_task WHERE status = ?", (TaskStatus.RUNNING,)
            ).fetchall():
                self._recompute_task_state(conn, task["id"])
            if interrupted:
                self._log(conn, "WARNING", "recovered_interrupted_targets", details={"count": len(interrupted)})

    # Source folders and scanning -------------------------------------------------

    def add_source_folder(self, path: str, display_name: str | None = None) -> dict[str, Any]:
        root = Path(path).expanduser().resolve()
        if not root.is_dir():
            raise ServiceError(f"素材目录不存在：{root}")
        with self.database.write_transaction() as conn:
            existing = conn.execute("SELECT * FROM source_folder WHERE path = ?", (str(root),)).fetchone()
            if existing:
                return dict(existing)
            folder_id = new_id()
            conn.execute(
                """INSERT INTO source_folder (id, path, display_name, created_at)
                   VALUES (?, ?, ?, ?)""",
                (folder_id, str(root), display_name or root.name, now()),
            )
            self._log(conn, "INFO", "source_folder_added", "source_folder", folder_id, {"path": str(root)})
            return dict(conn.execute("SELECT * FROM source_folder WHERE id = ?", (folder_id,)).fetchone())

    def import_source_config(self, file_path: str) -> dict[str, int]:
        path = Path(file_path)
        if not path.is_file():
            raise ServiceError(f"配置文件不存在：{path}")
        suffix = path.suffix.lower()
        raw = path.read_text(encoding="utf-8-sig")
        entries: list[tuple[str, str | None]] = []
        if suffix == ".json":
            value = json.loads(raw)
            if isinstance(value, dict):
                value = value.get("folders", [])
            for item in value:
                if isinstance(item, str):
                    entries.append((item, None))
                elif isinstance(item, dict) and item.get("path"):
                    entries.append((str(item["path"]), item.get("display_name")))
        elif suffix == ".csv":
            for row in csv.DictReader(raw.splitlines()):
                if row.get("path"):
                    entries.append((row["path"], row.get("display_name")))
        else:
            entries = [(line.strip(), None) for line in raw.splitlines() if line.strip() and not line.startswith("#")]

        added = 0
        existing = 0
        for folder_path, display_name in entries:
            before = self.connection.execute("SELECT 1 FROM source_folder WHERE path = ?", (str(Path(folder_path).expanduser().resolve()),)).fetchone()
            self.add_source_folder(folder_path, display_name)
            if before:
                existing += 1
            else:
                added += 1
        return {"added": added, "existing": existing}

    def list_source_folders(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.connection.execute("SELECT * FROM source_folder ORDER BY display_name")]

    def scan_sources(
        self,
        source_folder_id: str | None = None,
        progress: Callable[[dict[str, int]], None] | None = None,
    ) -> dict[str, int]:
        """Record video file metadata without reading the video contents.

        A video can be several GB, so calculating a content hash while scanning makes
        a normal source-folder import needlessly slow.  The upload marker in the
        filename is the duplication guard for this local manual workflow; the
        database uses the normalized path only as its internal unique identifier.
        """
        sql = "SELECT * FROM source_folder WHERE active = 1"
        params: tuple[str, ...] = ()
        if source_folder_id:
            sql += " AND id = ?"
            params = (source_folder_id,)
        sources = [dict(row) for row in self.connection.execute(sql, params)]
        result = {"scanned": 0, "added": 0, "unchanged": 0, "duplicates": 0, "marked_uploaded": 0, "errors": 0}
        discoveries: list[dict[str, Any]] = []
        existing_by_path = {
            self._path_key(row["full_path"]): dict(row)
            for row in self.connection.execute(
                "SELECT id, full_path, file_size, file_mtime_ns, content_sha256 FROM media_asset"
            )
        }
        discovered_paths: set[str] = set()

        def report(folders_done: int) -> None:
            if progress is None:
                return
            update = dict(result)
            update["folders_done"] = folders_done
            update["folders_total"] = len(sources)
            progress(update)

        for source_index, source in enumerate(sources, start=1):
            root = Path(source["path"])
            if not root.is_dir():
                result["errors"] += 1
                self.log("ERROR", "source_folder_missing", "source_folder", source["id"], {"path": str(root)})
                report(source_index)
                continue
            iterator = root.rglob("*") if source["recursive"] else root.glob("*")
            for file_path in iterator:
                if file_path.suffix.lower() not in VIDEO_EXTENSIONS:
                    continue
                try:
                    file_stat = file_path.stat()
                    if not stat.S_ISREG(file_stat.st_mode):
                        continue
                    if self._has_uploaded_marker(file_path):
                        result["marked_uploaded"] += 1
                        continue
                    result["scanned"] += 1
                    path_key = self._path_key(file_path)
                    if path_key in discovered_paths:
                        result["duplicates"] += 1
                        continue
                    existing = existing_by_path.get(path_key)
                    if existing and existing["file_size"] == file_stat.st_size and existing["file_mtime_ns"] == file_stat.st_mtime_ns:
                        result["unchanged"] += 1
                        continue
                    discovered_paths.add(path_key)
                    discoveries.append(
                        {
                            "path": file_path,
                            "path_identity": self._path_identity(file_path),
                            "existing_id": existing["id"] if existing else None,
                            "file_size": file_stat.st_size,
                            "file_mtime_ns": file_stat.st_mtime_ns,
                            "file_created_at": datetime.fromtimestamp(file_stat.st_ctime, UTC).isoformat(timespec="seconds"),
                            "source": source,
                            "person_name": self._person_name(root, file_path, source["display_name"]),
                        }
                    )
                except OSError as error:
                    result["errors"] += 1
                    self.log("ERROR", "scan_file_error", details={"path": str(file_path), "error": str(error)})
                finally:
                    processed = result["scanned"] + result["marked_uploaded"] + result["errors"]
                    if processed and processed % 25 == 0:
                        report(source_index - 1)
                        time.sleep(0.01)

            report(source_index)

        with self.database.write_transaction() as conn:
            person_ids = {row["name"]: row["id"] for row in conn.execute("SELECT id, name FROM person")}
            for item in discoveries:
                person_id = person_ids.get(item["person_name"])
                if not person_id:
                    person_id = self._ensure_person(conn, item["person_name"])
                    person_ids[item["person_name"]] = person_id
                if item["existing_id"]:
                    conn.execute(
                        """UPDATE media_asset
                           SET content_sha256 = ?, full_path = ?, filename = ?, person_id = ?, source_folder_id = ?,
                               file_size = ?, file_mtime_ns = ?, file_created_at = ?, discovered_at = ?
                           WHERE id = ?""",
                        (
                            item["path_identity"],
                            str(item["path"]),
                            item["path"].name,
                            person_id,
                            item["source"]["id"],
                            item["file_size"],
                            item["file_mtime_ns"],
                            item["file_created_at"],
                            now(),
                            item["existing_id"],
                        ),
                    )
                    continue
                asset_id = new_id()
                conn.execute(
                    """INSERT INTO media_asset
                       (id, content_sha256, full_path, filename, person_id, source_folder_id,
                        file_size, file_mtime_ns, file_created_at, discovered_at, status)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        asset_id,
                        item["path_identity"],
                        str(item["path"]),
                        item["path"].name,
                        person_id,
                        item["source"]["id"],
                        item["file_size"],
                        item["file_mtime_ns"],
                        item["file_created_at"],
                        now(),
                        AssetStatus.AVAILABLE,
                    ),
                )
                result["added"] += 1
            for source in sources:
                conn.execute("UPDATE source_folder SET last_scan_at = ? WHERE id = ?", (now(), source["id"]))
            self._log(conn, "INFO", "source_scan_completed", details=result)
        report(len(sources))
        return result

    @staticmethod
    def _path_key(path: Path | str) -> str:
        return str(path).casefold()

    @classmethod
    def _path_identity(cls, path: Path) -> str:
        return f"path:{cls._path_key(path)}"

    @staticmethod
    def _has_uploaded_suffix(path: Path) -> bool:
        return path.stem.upper().endswith(UPLOADED_SUFFIX)

    @staticmethod
    def _has_uploaded_marker(path: Path) -> bool:
        return bool(re.search(r"(?:^|[^a-z0-9])(?:uploaded|upload|uplaoud)(?=$|[^a-z0-9])|已上传", path.stem, re.IGNORECASE))

    @staticmethod
    def _person_name(_root: Path, file_path: Path, fallback: str) -> str:
        """Use the third folder from the end of the video's full path as its model name."""
        try:
            return file_path.parents[2].name or fallback
        except IndexError:
            return fallback

    def _ensure_person(self, conn: sqlite3.Connection, name: str) -> str:
        row = conn.execute("SELECT id FROM person WHERE name = ?", (name,)).fetchone()
        if row:
            return row["id"]
        person_id = new_id()
        conn.execute("INSERT INTO person (id, name) VALUES (?, ?)", (person_id, name))
        return person_id

    def list_assets(self, limit: int = 500) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in self.connection.execute(
                """SELECT a.*, p.name AS person_name FROM media_asset a
                   JOIN person p ON p.id = a.person_id
                   ORDER BY a.discovered_at DESC LIMIT ?""",
                (limit,),
            )
        ]

    def list_uploadable_assets(self) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """SELECT a.*, p.name AS person_name FROM media_asset a
               JOIN person p ON p.id = a.person_id
               WHERE a.status = ? ORDER BY p.name, a.filename""",
            (AssetStatus.AVAILABLE,),
        ).fetchall()
        return [dict(row) for row in rows if not self._has_uploaded_marker(Path(row["filename"]))]

    def list_marked_uploaded_assets(self) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """SELECT a.*, p.name AS person_name FROM media_asset a
               JOIN person p ON p.id = a.person_id
               WHERE a.status = ? ORDER BY a.published_at DESC, a.filename LIMIT 30""",
            (AssetStatus.PUBLISHED,),
        ).fetchall()
        return [dict(row) for row in rows if self._has_uploaded_suffix(Path(row["filename"]))]

    def _refresh_asset_person_names(self) -> None:
        rows = self.connection.execute(
            """SELECT a.id, a.full_path, a.source_folder_id, a.person_id, p.name AS person_name,
                      s.display_name AS source_name
               FROM media_asset a JOIN person p ON p.id = a.person_id
               JOIN source_folder s ON s.id = a.source_folder_id"""
        ).fetchall()
        updates: list[tuple[str, str]] = []
        for row in rows:
            name = self._person_name(Path(), Path(row["full_path"]), row["source_name"])
            if name != row["person_name"]:
                updates.append((row["id"], name))
        if not updates:
            return
        with self.database.write_transaction() as conn:
            for asset_id, name in updates:
                person_id = self._ensure_person(conn, name)
                conn.execute("UPDATE media_asset SET person_id = ? WHERE id = ?", (person_id, asset_id))
                self._log(conn, "INFO", "asset_model_name_refreshed", "media_asset", asset_id, {"person_name": name})

    def get_uploadable_asset(self, asset_id: str) -> dict[str, Any]:
        row = self.connection.execute(
            """SELECT a.*, p.name AS person_name FROM media_asset a
               JOIN person p ON p.id = a.person_id WHERE a.id = ?""",
            (asset_id,),
        ).fetchone()
        if not row:
            raise ServiceError("作品不存在")
        asset = dict(row)
        if asset["status"] != AssetStatus.AVAILABLE:
            raise ServiceError("这条作品已被标记上传，不能再次选择")
        if self._has_uploaded_marker(Path(asset["filename"])):
            raise ServiceError("文件名已带上传标记，不能再次选择")
        if not Path(asset["full_path"]).is_file():
            with self.database.write_transaction() as conn:
                conn.execute("UPDATE media_asset SET status = ? WHERE id = ?", (AssetStatus.MISSING, asset_id))
            raise ServiceError("作品文件已不存在，请重新扫描目录")
        return asset

    def mark_asset_uploaded(self, asset_id: str) -> dict[str, Any]:
        asset = self.get_uploadable_asset(asset_id)
        original = Path(asset["full_path"])
        renamed = original.with_name(f"{original.stem}{UPLOADED_SUFFIX}{original.suffix}")
        if renamed.exists():
            raise ServiceError(f"无法改名：目标文件已存在：{renamed.name}")
        try:
            original.rename(renamed)
        except OSError as error:
            raise ServiceError(f"无法改名作品文件：{error}") from error
        try:
            stat = renamed.stat()
            with self.database.write_transaction() as conn:
                conn.execute(
                    """UPDATE media_asset SET full_path = ?, filename = ?, file_size = ?, file_mtime_ns = ?,
                       status = ?, reservation_task_id = NULL, published_at = ? WHERE id = ?""",
                    (str(renamed.resolve()), renamed.name, stat.st_size, stat.st_mtime_ns, AssetStatus.PUBLISHED, now(), asset_id),
                )
                self._log(conn, "INFO", "asset_marked_uploaded", "media_asset", asset_id, {"from": str(original), "to": str(renamed)})
        except Exception:
            renamed.rename(original)
            raise
        return self._asset_by_id(asset_id)

    def undo_asset_uploaded(self, asset_id: str) -> dict[str, Any]:
        asset = self._asset_by_id(asset_id)
        current = Path(asset["full_path"])
        if asset["status"] != AssetStatus.PUBLISHED or not self._has_uploaded_suffix(current):
            raise ServiceError("这条作品不是由本工具标记的已上传文件")
        restored_stem = current.stem[: -len(UPLOADED_SUFFIX)]
        restored = current.with_name(f"{restored_stem}{current.suffix}")
        if restored.exists():
            raise ServiceError(f"无法撤销：原文件名已存在：{restored.name}")
        if not current.is_file():
            raise ServiceError("已上传文件不存在，无法撤销")
        try:
            current.rename(restored)
        except OSError as error:
            raise ServiceError(f"无法恢复作品文件名：{error}") from error
        try:
            stat = restored.stat()
            with self.database.write_transaction() as conn:
                conn.execute(
                    """UPDATE media_asset SET full_path = ?, filename = ?, file_size = ?, file_mtime_ns = ?,
                       status = ?, published_at = NULL WHERE id = ?""",
                    (str(restored.resolve()), restored.name, stat.st_size, stat.st_mtime_ns, AssetStatus.AVAILABLE, asset_id),
                )
                self._log(conn, "INFO", "asset_upload_mark_undone", "media_asset", asset_id, {"from": str(current), "to": str(restored)})
        except Exception:
            restored.rename(current)
            raise
        return self._asset_by_id(asset_id)

    def _asset_by_id(self, asset_id: str) -> dict[str, Any]:
        row = self.connection.execute(
            """SELECT a.*, p.name AS person_name FROM media_asset a
               JOIN person p ON p.id = a.person_id WHERE a.id = ?""",
            (asset_id,),
        ).fetchone()
        if not row:
            raise ServiceError("作品不存在")
        return dict(row)

    def set_asset_status(self, asset_id: str, status: str) -> None:
        new_status = AssetStatus(status)
        with self.database.write_transaction() as conn:
            asset = conn.execute("SELECT * FROM media_asset WHERE id = ?", (asset_id,)).fetchone()
            if not asset:
                raise ServiceError("素材不存在")
            if asset["status"] == AssetStatus.RESERVED and new_status == AssetStatus.AVAILABLE:
                raise ServiceError("该素材由草稿任务预留；请先取消任务")
            conn.execute(
                "UPDATE media_asset SET status = ?, reservation_task_id = NULL WHERE id = ?",
                (new_status, asset_id),
            )
            self._log(conn, "WARNING", "asset_status_changed_manually", "media_asset", asset_id, {"status": new_status})

    # Copy library ----------------------------------------------------------------

    def import_copy_file(
        self, kind: CopyKind | str, file_path: str, style: CopyStyle | str = CopyStyle.HUMAN
    ) -> dict[str, int]:
        copy_kind = CopyKind(kind)
        copy_style = CopyStyle(style)
        if copy_kind is CopyKind.TAGS:
            raise ServiceError("标签库存已移除，请将标签直接写入简介 TXT")
        path = Path(file_path)
        if not path.is_file():
            raise ServiceError(f"文案文件不存在：{path}")
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as error:
            raise ServiceError("文案文件必须为 UTF-8 编码") from error
        items = self._parse_copy_items(text)
        added = 0
        existing = 0
        with self.database.write_transaction() as conn:
            for content in items:
                if self._stock_copy_item(conn, copy_kind, content, str(path.resolve()), copy_style):
                    added += 1
                else:
                    existing += 1
            self._log(
                conn,
                "INFO",
                "copy_file_imported",
                details={"kind": copy_kind, "style": copy_style, "path": str(path), "added": added, "existing": existing},
            )
        return {"added": added, "existing": existing}

    def add_copy_item(self, kind: str, content: str) -> dict[str, Any]:
        copy_kind = CopyKind(kind)
        if copy_kind is CopyKind.TAGS:
            raise ServiceError("标签库存已移除，请将标签直接写入简介 TXT")
        normalized = content.strip()
        if not normalized:
            raise ServiceError("库存文案不能为空")
        with self.database.write_transaction() as conn:
            stocked = self._stock_copy_item(conn, copy_kind, normalized, None)
            item = conn.execute(
                "SELECT * FROM copy_item WHERE kind = ? AND content = ?", (copy_kind, normalized)
            ).fetchone()
            self._log(
                conn,
                "INFO",
                "copy_item_stocked",
                "copy_item",
                item["id"],
                {"kind": copy_kind, "restocked": bool(stocked and item["use_count"])},
            )
            return dict(item)

    @staticmethod
    def _stock_copy_item(
        conn: sqlite3.Connection, kind: CopyKind, content: str, source_path: str | None,
        style: CopyStyle = CopyStyle.HUMAN,
    ) -> bool:
        existing = conn.execute(
            "SELECT id, active FROM copy_item WHERE kind = ? AND content = ?", (kind, content)
        ).fetchone()
        if not existing:
            conn.execute(
                """INSERT INTO copy_item (id, kind, content, source_path, style, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (new_id(), kind, content, source_path, style, now()),
            )
            return True
        if not existing["active"]:
            conn.execute(
                """UPDATE copy_item SET active = 1, source_path = COALESCE(?, source_path),
                   consumed_at = NULL, consumption_reason = NULL WHERE id = ?""",
                (source_path, existing["id"]),
            )
            return True
        return False

    @staticmethod
    def _parse_copy_items(text: str) -> list[str]:
        normalized = text.replace("\r\n", "\n").strip()
        if not normalized:
            return []
        if re.search(r"\n\s*\n", normalized):
            raw_items = re.split(r"\n\s*\n+", normalized)
        else:
            raw_items = normalized.splitlines()
        return [
            re.sub(r"^\s*\d+\s*[.、)）]\s*", "", item.strip())
            for item in raw_items
            if item.strip()
        ]

    def list_copy_items(
        self, kind: CopyKind | str | bool | None = None, style: CopyStyle | str | None = None,
        *, include_consumed: bool = False,
    ) -> list[dict[str, Any]]:
        # Keep the original positional boolean and keyword audit API working.
        if isinstance(kind, bool):
            include_consumed = kind
            kind = None
        clauses = ["1 = 1"]
        params: list[str] = []
        if not include_consumed:
            clauses.extend(["active = 1", "kind != 'TAGS'"])
        if kind is not None:
            clauses.append("kind = ?")
            params.append(CopyKind(kind))
        if style is not None:
            clauses.append("style = ?")
            params.append(CopyStyle(style))
        sql = "SELECT * FROM copy_item WHERE " + " AND ".join(clauses)
        sql += " ORDER BY kind, use_count, created_at"
        return [dict(row) for row in self.connection.execute(sql, params)]

    def pick_random_copy_item(
        self, kind: CopyKind | str, style: CopyStyle | str | None = None,
        exclude_id: str | None = None,
    ) -> dict[str, Any] | None:
        items = self.list_copy_items(CopyKind(kind), style)
        if len(items) > 1 and exclude_id is not None:
            items = [item for item in items if item["id"] != exclude_id]
        return random.choice(items) if items else None

    def count_copy_items_by_style(self) -> dict[str, dict[str, int]]:
        counts = {style.value: {"TITLE": 0, "DESCRIPTION": 0} for style in CopyStyle}
        for row in self.connection.execute(
            """SELECT style, kind, COUNT(*) AS count FROM copy_item
               WHERE active = 1 AND kind IN ('TITLE', 'DESCRIPTION') GROUP BY style, kind"""
        ):
            counts[row["style"]][row["kind"]] = row["count"]
        return counts

    def consume_copy_item(self, copy_id: str, reason: str = "DELETED") -> None:
        if reason not in {"USED", "DELETED"}:
            raise ServiceError("文案库存消耗原因无效")
        with self.database.write_transaction() as conn:
            item = conn.execute("SELECT * FROM copy_item WHERE id = ?", (copy_id,)).fetchone()
            if not item:
                raise ServiceError("文案库存不存在")
            if not item["active"]:
                raise ServiceError("该文案已被消耗")
            conn.execute(
                """UPDATE copy_item SET active = 0, consumed_at = ?, consumption_reason = ?
                   WHERE id = ?""",
                (now(), reason, copy_id),
            )
            self._log(conn, "INFO", "copy_item_consumed", "copy_item", copy_id, {"reason": reason})

    def _choose_copy(self, conn: sqlite3.Connection, kind: CopyKind) -> sqlite3.Row:
        rows = conn.execute(
            """SELECT * FROM copy_item WHERE kind = ? AND active = 1
               ORDER BY use_count ASC, COALESCE(last_used_at, '') ASC""",
            (kind,),
        ).fetchall()
        if not rows:
            labels = {CopyKind.TITLE: "标题", CopyKind.DESCRIPTION: "简介"}
            raise ServiceError(f"文案库缺少可用{labels[kind]}，请先导入 TXT")
        lowest = rows[0]["use_count"]
        candidates = [row for row in rows if row["use_count"] == lowest]
        return random.choice(candidates)

    # Accounts --------------------------------------------------------------------

    def list_accounts(self) -> list[dict[str, Any]]:
        accounts = [dict(row) for row in self.connection.execute("SELECT * FROM platform_account ORDER BY platform, name")]
        for account in accounts:
            account["has_password"] = bool(account["credential_target"])
        return accounts

    def add_account(
        self,
        platform: str,
        name: str,
        website_url: str | None = None,
        username: str | None = None,
        profile_path: str | None = None,
        adapter_type: str = "mock",
        enabled: bool = True,
    ) -> dict[str, Any]:
        if not platform.strip() or not name.strip():
            raise ServiceError("平台和账号名称不能为空")
        account_id = new_id()
        with self.database.write_transaction() as conn:
            try:
                conn.execute(
                    """INSERT INTO platform_account
                       (id, platform, name, website_url, username, profile_path, adapter_type, enabled, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        account_id,
                        platform.strip(),
                        name.strip(),
                        website_url.strip() if website_url else None,
                        username.strip() if username else None,
                        profile_path or None,
                        adapter_type,
                        int(enabled),
                        now(),
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise ServiceError("相同平台下的账号名称已存在") from error
            self._log(
                conn,
                "INFO",
                "platform_account_added",
                "platform_account",
                account_id,
                {"platform": platform, "name": name, "website_url": website_url},
            )
            return dict(conn.execute("SELECT * FROM platform_account WHERE id = ?", (account_id,)).fetchone())

    def save_account_password(self, account_id: str, password: str) -> None:
        with self.database.write_transaction() as conn:
            account = conn.execute("SELECT * FROM platform_account WHERE id = ?", (account_id,)).fetchone()
            if not account:
                raise ServiceError("平台账号不存在")
            if not account["username"]:
                raise ServiceError("请先填写该账号的登录用户名")
            target = account["credential_target"] or f"ManualVideoPublisher/{account_id}"
            try:
                (self.credentials or WindowsCredentialStore()).save(target, account["username"], password)
            except CredentialStoreError as error:
                raise ServiceError(f"无法保存登录密码：{error}") from error
            conn.execute("UPDATE platform_account SET credential_target = ? WHERE id = ?", (target, account_id))
            self._log(conn, "INFO", "account_password_saved", "platform_account", account_id)

    def update_account(
        self,
        account_id: str,
        platform: str,
        name: str,
        website_url: str | None,
        username: str | None,
        profile_path: str | None,
    ) -> dict[str, Any]:
        if not platform.strip() or not name.strip():
            raise ServiceError("平台和账号名称不能为空")
        with self.database.write_transaction() as conn:
            account = conn.execute("SELECT * FROM platform_account WHERE id = ?", (account_id,)).fetchone()
            if not account:
                raise ServiceError("平台账号不存在")
            try:
                conn.execute(
                    """UPDATE platform_account SET platform = ?, name = ?, website_url = ?, username = ?,
                       profile_path = ? WHERE id = ?""",
                    (
                        platform.strip(),
                        name.strip(),
                        website_url.strip() if website_url else None,
                        username.strip() if username else None,
                        profile_path.strip() if profile_path else None,
                        account_id,
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise ServiceError("相同平台下的账号名称已存在") from error
            self._log(conn, "INFO", "platform_account_updated", "platform_account", account_id)
            return dict(conn.execute("SELECT * FROM platform_account WHERE id = ?", (account_id,)).fetchone())

    def set_account_enabled(self, account_id: str, enabled: bool) -> None:
        with self.database.write_transaction() as conn:
            conn.execute("UPDATE platform_account SET enabled = ? WHERE id = ?", (int(enabled), account_id))
            self._log(conn, "INFO", "platform_account_toggled", "platform_account", account_id, {"enabled": enabled})

    # Task selection and lifecycle -------------------------------------------------

    def create_next_task(
        self,
        mode: str = SelectionMode.RANDOM,
        account_ids: list[str] | None = None,
        manual_asset_id: str | None = None,
    ) -> dict[str, Any]:
        selection_mode = SelectionMode(mode)
        task_id = new_id()
        with self.database.write_transaction() as conn:
            accounts = self._selected_accounts(conn, account_ids)
            asset = self._choose_asset(conn, selection_mode, manual_asset_id=manual_asset_id)
            title = self._choose_copy(conn, CopyKind.TITLE)
            description = self._choose_copy(conn, CopyKind.DESCRIPTION)
            timestamp = now()
            conn.execute(
                """INSERT INTO publish_task
                   (id, asset_id, selection_mode, title_copy_id, description_copy_id, tags_copy_id,
                    title, description, tags, status, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    task_id,
                    asset["id"],
                    selection_mode,
                    title["id"],
                    description["id"],
                    None,
                    title["content"],
                    description["content"],
                    "",
                    TaskStatus.DRAFT,
                    timestamp,
                    timestamp,
                ),
            )
            locked = conn.execute(
                """UPDATE media_asset SET status = ?, reservation_task_id = ?
                   WHERE id = ? AND status = ?""",
                (AssetStatus.RESERVED, task_id, asset["id"], AssetStatus.AVAILABLE),
            )
            if locked.rowcount != 1:
                raise ServiceError("素材刚被其他任务预留，请再次生成")
            for account in accounts:
                target_id = new_id()
                conn.execute(
                    """INSERT INTO task_target
                       (id, task_id, account_id, platform, status, idempotency_key)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (target_id, task_id, account["id"], account["platform"], TargetStatus.PENDING, new_id()),
                )
            conn.execute("UPDATE person SET last_selected_at = ? WHERE id = ?", (timestamp, asset["person_id"]))
            conn.execute(
                "INSERT INTO app_setting (key, value) VALUES ('last_person_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (asset["person_id"],),
            )
            self._log(
                conn,
                "INFO",
                "publish_task_created",
                "publish_task",
                task_id,
                {"asset_id": asset["id"], "mode": selection_mode, "target_count": len(accounts)},
            )
        return self.get_task(task_id)

    def _selected_accounts(self, conn: sqlite3.Connection, account_ids: list[str] | None) -> list[sqlite3.Row]:
        if account_ids is None:
            rows = conn.execute("SELECT * FROM platform_account WHERE enabled = 1 ORDER BY platform, name").fetchall()
        else:
            if not account_ids:
                raise ServiceError("至少选择一个发布账号")
            placeholders = ",".join("?" for _ in account_ids)
            rows = conn.execute(
                f"SELECT * FROM platform_account WHERE id IN ({placeholders}) AND enabled = 1", account_ids
            ).fetchall()
            if len(rows) != len(set(account_ids)):
                raise ServiceError("存在不可用或未启用的发布账号")
        if not rows:
            raise ServiceError("没有启用的发布账号")
        return rows

    def _choose_asset(
        self,
        conn: sqlite3.Connection,
        mode: SelectionMode,
        *,
        manual_asset_id: str | None = None,
        excluded_ids: set[str] | None = None,
    ) -> sqlite3.Row:
        candidates = [
            row
            for row in conn.execute(
                """SELECT a.*, p.name AS person_name, p.last_selected_at
                   FROM media_asset a JOIN person p ON p.id = a.person_id
                   WHERE a.status = ? ORDER BY a.discovered_at, a.filename""",
                (AssetStatus.AVAILABLE,),
            )
            if Path(row["full_path"]).is_file() and row["id"] not in (excluded_ids or set())
        ]
        if mode == SelectionMode.MANUAL:
            if not manual_asset_id:
                raise ServiceError("手动指定模式需要提供素材 ID")
            selected = next((row for row in candidates if row["id"] == manual_asset_id), None)
            if not selected:
                raise ServiceError("指定素材不可发布（可能已发布、被预留或文件不存在）")
            return selected
        if not candidates:
            raise ServiceError("没有可发布素材；请扫描目录、取消草稿或检查文件状态")
        if mode == SelectionMode.RANDOM:
            return random.choice(candidates)
        if mode == SelectionMode.SEQUENTIAL:
            return candidates[0]

        groups: dict[str, list[sqlite3.Row]] = defaultdict(list)
        for row in candidates:
            groups[row["person_id"]].append(row)
        last_person = conn.execute("SELECT value FROM app_setting WHERE key = 'last_person_id'").fetchone()
        selectable_ids = list(groups)
        if last_person and len(selectable_ids) > 1:
            selectable_ids = [person_id for person_id in selectable_ids if person_id != last_person["value"]]
        oldest = min(groups[person_id][0]["last_selected_at"] or "" for person_id in selectable_ids)
        people = [person_id for person_id in selectable_ids if (groups[person_id][0]["last_selected_at"] or "") == oldest]
        return random.choice(groups[random.choice(people)])

    def get_task(self, task_id: str) -> dict[str, Any]:
        task = self.connection.execute(
            """SELECT t.*, a.full_path, a.filename, a.status AS asset_status, p.name AS person_name
               FROM publish_task t
               JOIN media_asset a ON a.id = t.asset_id JOIN person p ON p.id = a.person_id
               WHERE t.id = ?""",
            (task_id,),
        ).fetchone()
        if not task:
            raise ServiceError("发布任务不存在")
        result = dict(task)
        result["targets"] = [
            dict(row)
            for row in self.connection.execute(
                """SELECT tt.*, pa.name AS account_name, pa.adapter_type
                   FROM task_target tt JOIN platform_account pa ON pa.id = tt.account_id
                   WHERE tt.task_id = ? ORDER BY tt.platform, pa.name""",
                (task_id,),
            )
        ]
        return result

    def list_tasks(self) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in self.connection.execute(
                """SELECT t.*, a.filename, p.name AS person_name,
                   (SELECT COUNT(*) FROM task_target tt WHERE tt.task_id = t.id) AS target_count
                   FROM publish_task t JOIN media_asset a ON a.id = t.asset_id
                   JOIN person p ON p.id = a.person_id ORDER BY t.created_at DESC"""
            )
        ]

    def reroll_task(self, task_id: str, component: str) -> dict[str, Any]:
        component = component.lower()
        valid = {"video", "title", "description"}
        if component not in valid:
            raise ServiceError("只能重新随机 video、title 或 description")
        with self.database.write_transaction() as conn:
            task = conn.execute("SELECT * FROM publish_task WHERE id = ?", (task_id,)).fetchone()
            if not task:
                raise ServiceError("发布任务不存在")
            if task["status"] != TaskStatus.DRAFT:
                raise ServiceError("只有草稿任务可以重新随机")
            timestamp = now()
            if component == "video":
                old_asset = conn.execute("SELECT * FROM media_asset WHERE id = ?", (task["asset_id"],)).fetchone()
                conn.execute(
                    """UPDATE media_asset SET status = ?, reservation_task_id = NULL
                       WHERE id = ? AND reservation_task_id = ?""",
                    (AssetStatus.AVAILABLE, old_asset["id"], task_id),
                )
                asset = self._choose_asset(conn, SelectionMode(task["selection_mode"]), excluded_ids={old_asset["id"]})
                conn.execute(
                    "UPDATE media_asset SET status = ?, reservation_task_id = ? WHERE id = ?",
                    (AssetStatus.RESERVED, task_id, asset["id"]),
                )
                conn.execute("UPDATE publish_task SET asset_id = ?, updated_at = ? WHERE id = ?", (asset["id"], timestamp, task_id))
                conn.execute("UPDATE person SET last_selected_at = ? WHERE id = ?", (timestamp, asset["person_id"]))
            else:
                kind = {"title": CopyKind.TITLE, "description": CopyKind.DESCRIPTION}[component]
                copy = self._choose_copy(conn, kind)
                conn.execute(
                    f"UPDATE publish_task SET {component}_copy_id = ?, {component} = ?, updated_at = ? WHERE id = ?",
                    (copy["id"], copy["content"], timestamp, task_id),
                )
            self._log(conn, "INFO", "task_component_rerolled", "publish_task", task_id, {"component": component})
        return self.get_task(task_id)

    def cancel_task(self, task_id: str) -> None:
        with self.database.write_transaction() as conn:
            task = conn.execute("SELECT * FROM publish_task WHERE id = ?", (task_id,)).fetchone()
            if not task:
                raise ServiceError("发布任务不存在")
            if task["status"] not in (TaskStatus.DRAFT, TaskStatus.FAILED):
                raise ServiceError("只能取消草稿或全部失败的任务")
            conn.execute("UPDATE publish_task SET status = ?, updated_at = ? WHERE id = ?", (TaskStatus.CANCELLED, now(), task_id))
            conn.execute(
                """UPDATE task_target SET status = ?, completed_at = ? WHERE task_id = ?
                   AND status IN (?, ?)""",
                (TargetStatus.CANCELLED, now(), task_id, TargetStatus.PENDING, TargetStatus.FAILED),
            )
            conn.execute(
                """UPDATE media_asset SET status = ?, reservation_task_id = NULL
                   WHERE id = ? AND reservation_task_id = ? AND status = ?""",
                (AssetStatus.AVAILABLE, task["asset_id"], task_id, AssetStatus.RESERVED),
            )
            self._log(conn, "INFO", "publish_task_cancelled", "publish_task", task_id)

    def execute_task(self, task_id: str) -> dict[str, Any]:
        """Confirm a draft if needed, then execute only pending or failed targets."""
        with self.database.write_transaction() as conn:
            task = conn.execute("SELECT * FROM publish_task WHERE id = ?", (task_id,)).fetchone()
            if not task:
                raise ServiceError("发布任务不存在")
            if task["status"] == TaskStatus.DRAFT:
                conn.execute(
                    "UPDATE publish_task SET status = ?, confirmed_at = ?, updated_at = ? WHERE id = ?",
                    (TaskStatus.QUEUED, now(), now(), task_id),
                )
            elif task["status"] not in (TaskStatus.FAILED, TaskStatus.PARTIAL_SUCCESS, TaskStatus.QUEUED):
                raise ServiceError("该任务当前不能执行")

            targets = conn.execute(
                """SELECT tt.*, pa.platform AS account_platform, pa.name AS account_name,
                          pa.website_url, pa.username, pa.credential_target, pa.profile_path, pa.adapter_type, pa.enabled
                   FROM task_target tt JOIN platform_account pa ON pa.id = tt.account_id
                   WHERE tt.task_id = ? AND tt.status IN (?, ?)""",
                (task_id, TargetStatus.PENDING, TargetStatus.FAILED),
            ).fetchall()
            if not targets:
                raise ServiceError("没有可执行的目标；成功目标不会重复发布")
            conn.execute("UPDATE publish_task SET status = ?, updated_at = ? WHERE id = ?", (TaskStatus.RUNNING, now(), task_id))
            for target in targets:
                conn.execute(
                    """UPDATE task_target SET status = ?, attempt_count = attempt_count + 1,
                       started_at = ?, error_code = NULL, error_message = NULL WHERE id = ?""",
                    (TargetStatus.RUNNING, now(), target["id"]),
                )
            if not task["copy_usage_counted"]:
                consumed_at = now()
                for copy_id in (task["title_copy_id"], task["description_copy_id"]):
                    if copy_id:
                        conn.execute(
                            """UPDATE copy_item SET active = 0, use_count = use_count + 1, last_used_at = ?,
                               consumed_at = ?, consumption_reason = 'USED' WHERE id = ?""",
                            (consumed_at, consumed_at, copy_id),
                        )
                        self._log(conn, "INFO", "copy_item_consumed", "copy_item", copy_id, {"reason": "USED", "task_id": task_id})
                conn.execute("UPDATE publish_task SET copy_usage_counted = 1 WHERE id = ?", (task_id,))
            self._log(conn, "INFO", "publish_task_started", "publish_task", task_id, {"target_count": len(targets)})

        task = self.get_task(task_id)
        for target_snapshot in targets:
            account = PlatformAccount(
                id=target_snapshot["account_id"],
                platform=target_snapshot["account_platform"],
                name=target_snapshot["account_name"],
                website_url=target_snapshot["website_url"],
                username=target_snapshot["username"],
                credential_target=target_snapshot["credential_target"],
                profile_path=target_snapshot["profile_path"],
                adapter_type=target_snapshot["adapter_type"],
                enabled=bool(target_snapshot["enabled"]),
            )
            request = PublishRequest(
                task_id=task_id,
                target_id=target_snapshot["id"],
                idempotency_key=target_snapshot["idempotency_key"],
                video_path=Path(task["full_path"]),
                title=task["title"],
                description=task["description"],
                account=account,
            )
            try:
                adapter = self.adapters.get(account.adapter_type)
                result = adapter.publish(request)
            except Exception as error:  # Adapter failures must be persisted, not leaked as orphan RUNNING targets.
                result = type("AdapterFailure", (), {"succeeded": False, "published_url": None, "error_code": "ADAPTER_EXCEPTION", "error_message": str(error)})()
            with self.database.write_transaction() as conn:
                if result.succeeded:
                    conn.execute(
                        """UPDATE task_target SET status = ?, published_url = ?, completed_at = ? WHERE id = ?""",
                        (TargetStatus.SUCCEEDED, result.published_url, now(), target_snapshot["id"]),
                    )
                    self._log(conn, "INFO", "target_published", "task_target", target_snapshot["id"], {"url": result.published_url})
                else:
                    conn.execute(
                        """UPDATE task_target SET status = ?, error_code = ?, error_message = ?, completed_at = ?
                           WHERE id = ?""",
                        (TargetStatus.FAILED, result.error_code, result.error_message, now(), target_snapshot["id"]),
                    )
                    self._log(conn, "ERROR", "target_publish_failed", "task_target", target_snapshot["id"], {"error": result.error_message})
                self._recompute_task_state(conn, task_id)
        return self.get_task(task_id)

    def _recompute_task_state(self, conn: sqlite3.Connection, task_id: str) -> None:
        task = conn.execute("SELECT asset_id FROM publish_task WHERE id = ?", (task_id,)).fetchone()
        if not task:
            return
        counts = {
            row["status"]: row["count"]
            for row in conn.execute(
                "SELECT status, COUNT(*) AS count FROM task_target WHERE task_id = ? GROUP BY status", (task_id,)
            )
        }
        succeeded = counts.get(TargetStatus.SUCCEEDED, 0)
        running_or_pending = counts.get(TargetStatus.RUNNING, 0) + counts.get(TargetStatus.PENDING, 0)
        failed = counts.get(TargetStatus.FAILED, 0)
        if running_or_pending:
            status = TaskStatus.RUNNING
        elif succeeded and failed:
            status = TaskStatus.PARTIAL_SUCCESS
        elif succeeded:
            status = TaskStatus.SUCCEEDED
        else:
            status = TaskStatus.FAILED
        completed_at = now() if not running_or_pending else None
        conn.execute(
            "UPDATE publish_task SET status = ?, completed_at = ?, updated_at = ? WHERE id = ?",
            (status, completed_at, now(), task_id),
        )
        if succeeded:
            conn.execute(
                """UPDATE media_asset SET status = ?, reservation_task_id = NULL,
                   published_at = COALESCE(published_at, ?) WHERE id = ?""",
                (AssetStatus.PUBLISHED, now(), task["asset_id"]),
            )

    # Read models -----------------------------------------------------------------

    def dashboard(self) -> dict[str, Any]:
        conn = self.connection
        totals = {
            row["status"]: row["count"]
            for row in conn.execute("SELECT status, COUNT(*) AS count FROM media_asset GROUP BY status")
        }
        today = datetime.now(UTC).date().isoformat()
        today_published = conn.execute(
            "SELECT COUNT(*) AS count FROM task_target WHERE status = ? AND substr(completed_at, 1, 10) = ?",
            (TargetStatus.SUCCEEDED, today),
        ).fetchone()["count"]
        people = [
            dict(row)
            for row in conn.execute(
                """SELECT p.name, COUNT(a.id) AS remaining
                   FROM person p LEFT JOIN media_asset a ON a.person_id = p.id AND a.status = ?
                   GROUP BY p.id ORDER BY remaining DESC, p.name LIMIT 20""",
                (AssetStatus.AVAILABLE,),
            )
        ]
        platforms = [
            dict(row)
            for row in conn.execute(
                """SELECT platform, COUNT(*) AS published FROM task_target
                   WHERE status = ? GROUP BY platform ORDER BY published DESC""",
                (TargetStatus.SUCCEEDED,),
            )
        ]
        return {
            "total": sum(totals.values()),
            "available": totals.get(AssetStatus.AVAILABLE, 0),
            "reserved": totals.get(AssetStatus.RESERVED, 0),
            "published": totals.get(AssetStatus.PUBLISHED, 0),
            "today_published": today_published,
            "people": people,
            "platforms": platforms,
        }

    def history(self, filters: dict[str, str] | None = None) -> list[dict[str, Any]]:
        filters = filters or {}
        clauses = ["1 = 1"]
        params: list[str] = []
        joins = """FROM task_target tt JOIN publish_task t ON t.id = tt.task_id
                   JOIN media_asset a ON a.id = t.asset_id JOIN person p ON p.id = a.person_id
                   JOIN platform_account pa ON pa.id = tt.account_id"""
        for name, column in {
            "person": "p.name",
            "platform": "tt.platform",
            "account": "pa.name",
            "status": "tt.status",
        }.items():
            if filters.get(name):
                clauses.append(f"{column} = ?")
                params.append(filters[name])
        if filters.get("date_from"):
            clauses.append("substr(COALESCE(tt.completed_at, t.created_at), 1, 10) >= ?")
            params.append(filters["date_from"])
        if filters.get("date_to"):
            clauses.append("substr(COALESCE(tt.completed_at, t.created_at), 1, 10) <= ?")
            params.append(filters["date_to"])
        sql = f"""SELECT tt.*, t.title, t.description, t.tags, a.filename, a.full_path,
                         p.name AS person_name, pa.name AS account_name
                  {joins} WHERE {' AND '.join(clauses)} ORDER BY COALESCE(tt.completed_at, t.created_at) DESC"""
        return [dict(row) for row in self.connection.execute(sql, params)]

    def logs(self, limit: int = 300) -> list[dict[str, Any]]:
        return [dict(row) for row in self.connection.execute("SELECT * FROM event_log ORDER BY id DESC LIMIT ?", (limit,))]

    # Logging ---------------------------------------------------------------------

    def log(
        self,
        level: str,
        event: str,
        entity_type: str | None = None,
        entity_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        with self.database.write_transaction() as conn:
            self._log(conn, level, event, entity_type, entity_id, details)

    @staticmethod
    def _log(
        conn: sqlite3.Connection,
        level: str,
        event: str,
        entity_type: str | None = None,
        entity_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        conn.execute(
            """INSERT INTO event_log (created_at, level, event, entity_type, entity_id, details_json)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (now(), level, event, entity_type, entity_id, json.dumps(details or {}, ensure_ascii=False)),
        )
        logging.getLogger("videopublisher").log(
            getattr(logging, level.upper(), logging.INFO), "%s %s", event, json.dumps(details or {}, ensure_ascii=False)
        )
