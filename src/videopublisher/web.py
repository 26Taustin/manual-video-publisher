from __future__ import annotations

import json
import mimetypes
import re
import subprocess
import threading
import tkinter as tk
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tkinter import filedialog
from typing import Any
from urllib.parse import parse_qs, urlparse

from .services import PublisherService, ServiceError


class LocalPublisherServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], service: PublisherService) -> None:
        super().__init__(address, LocalPublisherHandler)
        self.service = service
        self.static_root = Path(__file__).with_name("static")
        self.service_lock = threading.RLock()


class LocalPublisherHandler(BaseHTTPRequestHandler):
    server: LocalPublisherServer

    def log_message(self, _format: str, *_args: Any) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        try:
            if parsed.path.startswith("/api/"):
                with self.server.service_lock:
                    self._get_api(parsed.path, parse_qs(parsed.query))
            else:
                self._serve_static(parsed.path)
        except ServiceError as error:
            self._json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
        except Exception as error:
            self.server.service.log("ERROR", "http_get_error", details={"path": parsed.path, "error": str(error)})
            self._json({"error": "服务器处理请求失败", "detail": str(error)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        try:
            with self.server.service_lock:
                self._post_api(parsed.path, self._body())
        except ServiceError as error:
            self._json({"error": str(error)}, HTTPStatus.BAD_REQUEST)
        except (KeyError, ValueError) as error:
            self._json({"error": f"请求参数无效：{error}"}, HTTPStatus.BAD_REQUEST)
        except Exception as error:
            self.server.service.log("ERROR", "http_post_error", details={"path": parsed.path, "error": str(error)})
            self._json({"error": "服务器处理请求失败", "detail": str(error)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def _get_api(self, path: str, _query: dict[str, list[str]]) -> None:
        service = self.server.service
        if path == "/api/sources":
            return self._json(service.list_source_folders())
        if path == "/api/copy":
            return self._json(service.list_copy_items())
        if path == "/api/assets":
            return self._json(service.list_uploadable_assets())
        if path == "/api/assets/uploaded":
            return self._json(service.list_marked_uploaded_assets())
        self._json({"error": "找不到 API"}, HTTPStatus.NOT_FOUND)

    def _post_api(self, path: str, data: dict[str, Any]) -> None:
        service = self.server.service
        if path == "/api/dialog/file":
            return self._json({"path": self._pick_file(data.get("title", "选择 TXT 文件"))})
        if path == "/api/sources/import":
            return self._json(service.import_source_config(data["path"]))
        if path == "/api/sources/scan":
            return self._json(service.scan_sources())
        if path == "/api/copy/import":
            return self._json(service.import_copy_file(data["kind"], data["path"]))
        if path == "/api/copy":
            return self._json(service.add_copy_item(data["kind"], data["content"]), HTTPStatus.CREATED)
        if match := re.fullmatch(r"/api/copy/([^/]+)/delete", path):
            service.consume_copy_item(match.group(1))
            return self._json({"ok": True})
        if match := re.fullmatch(r"/api/assets/([^/]+)/open", path):
            asset = service.get_uploadable_asset(match.group(1))
            subprocess.Popen(["explorer.exe", f"/select,{asset['full_path']}"])
            return self._json(asset)
        if match := re.fullmatch(r"/api/assets/([^/]+)/mark-uploaded", path):
            return self._json(service.mark_asset_uploaded(match.group(1)))
        if match := re.fullmatch(r"/api/assets/([^/]+)/undo-uploaded", path):
            return self._json(service.undo_asset_uploaded(match.group(1)))
        self._json({"error": "找不到 API"}, HTTPStatus.NOT_FOUND)

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if not length:
            return {}
        value = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("JSON 请求体必须是对象")
        return value

    @staticmethod
    def _pick_file(title: str) -> str:
        root = tk.Tk()
        root.withdraw()
        try:
            return filedialog.askopenfilename(title=title, parent=root, filetypes=[("TXT files", "*.txt"), ("All files", "*.*")])
        finally:
            root.destroy()

    def _serve_static(self, request_path: str) -> None:
        path = "/index.html" if request_path in ("/", "") else request_path
        candidate = (self.server.static_root / path.lstrip("/")).resolve()
        if self.server.static_root.resolve() not in candidate.parents and candidate != self.server.static_root.resolve():
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        if not candidate.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        payload = candidate.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mimetypes.guess_type(candidate.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
