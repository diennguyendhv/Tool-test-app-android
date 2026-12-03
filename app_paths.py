"""Paths shared by the source app and frozen Windows build."""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def data_dir() -> Path:
    root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    return root / "TestCheo12"


def ensure_data_dirs() -> Path:
    root = data_dir()
    (root / "screenshots").mkdir(parents=True, exist_ok=True)
    legacy_db = app_dir() / "data" / "tester.db"
    new_db = root / "tester.db"
    if legacy_db.is_file() and not new_db.exists():
        try:
            source = sqlite3.connect(legacy_db)
            target = sqlite3.connect(new_db)
            try:
                source.backup(target)
            finally:
                source.close()
                target.close()
        except sqlite3.Error:
            new_db.unlink(missing_ok=True)
            raise
    return root
