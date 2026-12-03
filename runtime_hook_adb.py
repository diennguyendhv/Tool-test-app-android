"""Point adbutils at the ADB executable bundled beside the frozen app."""

import os
import sys
from pathlib import Path

root = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
adb = root / "adb.exe"
if adb.is_file():
    os.environ["ADBUTILS_ADB_PATH"] = str(adb)
