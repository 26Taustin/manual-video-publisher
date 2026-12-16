"""Run from a source checkout without installing the package first."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from videopublisher.__main__ import main


if __name__ == "__main__":
    pid_file = Path(__file__).with_name(".publisher.pid")
    pid_file.write_text(str(os.getpid()), encoding="utf-8")
    try:
        main()
    finally:
        if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip() == str(os.getpid()):
            pid_file.unlink()
