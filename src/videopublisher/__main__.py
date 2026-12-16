from __future__ import annotations

import argparse
import os
from pathlib import Path

from .database import Database
from .desktop import DesktopPublisherApp
from .services import PublisherService


def default_data_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ManualVideoPublisher"


def main() -> None:
    parser = argparse.ArgumentParser(description="本地发布辅助工具")
    parser.add_argument("--db", type=Path, default=default_data_dir() / "publisher.sqlite3", help="本地数据库路径")
    args = parser.parse_args()

    database = Database(args.db)
    try:
        DesktopPublisherApp(PublisherService(database)).run()
    finally:
        database.close()


if __name__ == "__main__":
    main()
