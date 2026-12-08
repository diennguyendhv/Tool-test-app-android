"""Pixel 7a ADB & UIAutomator2 device controller."""

from __future__ import annotations

import io
import random
import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import adbutils
import uiautomator2 as u2
from lxml import etree
from PIL import Image

BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


@dataclass
class UiNode:
    text: str
    content_desc: str
    hint: str
    resource_id: str
    class_name: str
    package: str
    clickable: bool
    enabled: bool
    scrollable: bool
    focusable: bool
    selected: bool
    bounds: tuple[int, int, int, int]

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2

    @property
    def width(self) -> int:
        return self.bounds[2] - self.bounds[0]

    @property
    def height(self) -> int:
        return self.bounds[3] - self.bounds[1]

    @property
    def label(self) -> str:
        parts = [p.strip() for p in (self.content_desc, self.text, self.hint) if p and p.strip()]
        return " | ".join(dict.fromkeys(parts))


class DeviceController:
    """Wraps adbutils + uiautomator2 safely for Android 17 / Pixel 7a."""

    def __init__(self, serial: str = "3A131JEHN01127") -> None:
        self.serial = serial
        self.adb = adbutils.adb.device(serial=serial)
        self.u2 = u2.connect(serial)
        win = self.adb.window_size()
        self.width = win.width
        self.height = win.height

    def get_window_size(self) -> tuple[int, int]:
        win = self.adb.window_size()
        self.width, self.height = win.width, win.height
        return win.width, win.height

    def stay_awake(self, enabled: bool) -> None:
        val = "usb" if enabled else "false"
        self.adb.shell(f"svc power stayon {val}")

    def is_locked(self) -> bool:
        try:
            out = self.adb.shell("dumpsys window | grep -E 'mDreamingLockscreen|isStatusBarKeyguard|Keyguard'")
            if "mDreamingLockscreen=true" in out or "isStatusBarKeyguard=true" in out:
                return True
        except Exception:
            pass
        return False

    def get_foreground(self) -> tuple[str, str]:
        try:
            out = self.adb.shell("dumpsys activity activities | grep -E 'topResumedActivity|mResumedActivity'")
            # Prefer topResumedActivity over mResumedActivity
            for key in ("topResumedActivity", "mResumedActivity"):
                for line in out.splitlines():
                    if key in line:
                        m = re.search(r"([a-zA-Z0-9_.]+)/([a-zA-Z0-9_.$]+)", line)
                        if m:
                            return m.group(1), m.group(2)
        except Exception:
            pass
        try:
            cur = self.adb.app_current()
            return cur.package or "", cur.activity or ""
        except Exception:
            return "", ""

    def is_installed(self, package_name: str) -> bool:
        out = self.adb.shell(f"pm list packages {package_name}")
        return f"package:{package_name}" in out

    def list_installed_packages(self) -> set[str]:
        """Return package names installed for the connected Android user."""
        return set(self.adb.list_packages())

    def uninstall_app(self, package_name: str) -> bool:
        """Uninstall one validated package and report whether Android succeeded."""
        if not re.fullmatch(r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+", package_name):
            raise ValueError(f"Invalid Android package name: {package_name!r}")
        result = self.adb.uninstall(package_name)
        return "success" in str(result).lower()

    def launch_app(self, package_name: str, activity: str = "") -> None:
        if activity:
            self.adb.shell(f"am start -n {activity}")
        else:
            self.adb.app_start(package_name)

    def stop_app(self, package_name: str) -> None:
        self.adb.shell(f"am force-stop {package_name}")

    def is_keyboard_visible(self) -> bool:
        out = self.adb.shell("dumpsys input_method")
        return "mInputShown=true" in out

    def hide_keyboard(self) -> None:
        if self.is_keyboard_visible():
            self.adb.shell("input keyevent 111")  # KEYCODE_ESCAPE
            time.sleep(0.5)
            if self.is_keyboard_visible():
                self.adb.shell("input keyevent 4")  # KEYCODE_BACK
                time.sleep(0.5)

    def tap(self, x: int, y: int, jitter: int = 4) -> None:
        w, h = self.get_window_size()
        rx = max(1, min(w - 1, x + random.randint(-jitter, jitter)))
        ry = max(1, min(h - 1, y + random.randint(-jitter, jitter)))
        self.adb.click(rx, ry)

    def tap_node(self, node: UiNode, jitter: int = 6) -> None:
        cx, cy = node.center
        max_jx = max(1, min(jitter, node.width // 6))
        max_jy = max(1, min(jitter, node.height // 6))
        rx = cx + random.randint(-max_jx, max_jx)
        ry = cy + random.randint(-max_jy, max_jy)
        self.adb.click(rx, ry)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: float = 0.45) -> None:
        self.adb.swipe(x1, y1, x2, y2, duration=duration)

    def scroll_down(self, distance_ratio: float = 0.45) -> None:
        w, h = self.get_window_size()
        x = w // 2 + random.randint(-40, 40)
        y_start = int(h * 0.72)
        y_end = int(h * (0.72 - distance_ratio))
        self.swipe(x, y_start, x + random.randint(-15, 15), y_end, duration=random.uniform(0.35, 0.58))

    def scroll_up(self, distance_ratio: float = 0.45) -> None:
        w, h = self.get_window_size()
        x = w // 2 + random.randint(-40, 40)
        y_start = int(h * 0.30)
        y_end = int(h * (0.30 + distance_ratio))
        self.swipe(x, y_start, x + random.randint(-15, 15), y_end, duration=random.uniform(0.35, 0.58))

    def back(self) -> None:
        self.adb.keyevent("BACK")

    def input_unicode_text(self, node: UiNode, text: str) -> bool:
        """Set UTF-8 Vietnamese text natively via UIAutomator2 Accessibility without extra APKs."""
        self.tap_node(node, jitter=3)
        time.sleep(0.7)
        try:
            edit = self.u2(className="android.widget.EditText", focused=True)
            if not edit.exists:
                edit = self.u2(className="android.widget.EditText")
            edit.set_text(text)
            time.sleep(0.6)
            return True
        except Exception:
            try:
                self.u2.set_clipboard(text)
                time.sleep(0.3)
                self.adb.shell("input keyevent 279")  # KEYCODE_PASTE
                time.sleep(0.5)
                return True
            except Exception:
                return False

    def dump_xml(self) -> str:
        try:
            return self.u2.dump_hierarchy(compressed=False)
        except Exception:
            self.adb.shell("mkdir -p /data/local/tmp/testcheo")
            self.adb.shell("uiautomator dump /data/local/tmp/testcheo/ui.xml")
            return self.adb.shell("cat /data/local/tmp/testcheo/ui.xml")

    def get_nodes(self, xml_str: Optional[str] = None) -> list[UiNode]:
        if xml_str is None:
            xml_str = self.dump_xml()
        if not xml_str or "<hierarchy" not in xml_str:
            return []
        try:
            root = etree.fromstring(xml_str.encode("utf-8"))
        except Exception:
            return []

        nodes: list[UiNode] = []
        for elem in root.iter("node"):
            b_str = elem.attrib.get("bounds", "")
            m = BOUNDS_RE.match(b_str)
            if not m:
                continue
            bounds = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
            nodes.append(
                UiNode(
                    text=unicodedata.normalize("NFC", elem.attrib.get("text", "")),
                    content_desc=unicodedata.normalize("NFC", elem.attrib.get("content-desc", "")),
                    hint=unicodedata.normalize("NFC", elem.attrib.get("hint", "")),
                    resource_id=elem.attrib.get("resource-id", ""),
                    class_name=elem.attrib.get("class", ""),
                    package=elem.attrib.get("package", ""),
                    clickable=elem.attrib.get("clickable") == "true",
                    enabled=elem.attrib.get("enabled") == "true",
                    scrollable=elem.attrib.get("scrollable") == "true",
                    focusable=elem.attrib.get("focusable") == "true",
                    selected=elem.attrib.get("selected") == "true",
                    bounds=bounds,
                )
            )
        return nodes

    def screenshot_pil(self) -> Image.Image:
        img = self.adb.screenshot()
        if isinstance(img, Image.Image):
            return img
        return Image.open(io.BytesIO(img))

    def push_screenshot_to_gallery(
        self,
        local_path: Path,
        device_dir: str = "/sdcard/Pictures/TestCheo",
    ) -> str:
        """Push verified clean screenshot and register in Android MediaStore so Photo Picker shows it at #1."""
        self.adb.shell(f"mkdir -p {device_dir}")
        remote_path = f"{device_dir}/{local_path.name}"
        self.adb.sync.push(str(local_path), remote_path)
        now_sec = int(time.time())
        now_ms = int(time.time() * 1000)
        # Convert /sdcard/... to /storage/emulated/0/... for MediaStore _data matching
        storage_path = remote_path.replace("/sdcard/", "/storage/emulated/0/", 1)
        rel_path = device_dir.replace("/sdcard/", "", 1).strip("/")
        self.adb.shell(
            f'content insert --uri content://media/external/images/media '
            f'--bind _data:s:{storage_path} '
            f'--bind mime_type:s:image/png '
            f'--bind relative_path:s:{rel_path} '
            f'--bind date_added:l:{now_sec} '
            f'--bind date_modified:l:{now_sec} '
            f'--bind datetaken:l:{now_ms}'
        )
        time.sleep(0.8)
        return remote_path

    def cleanup_device_screenshots(self, device_dir: str = "/sdcard/Pictures/TestCheo") -> None:
        self.adb.shell(
            'content delete --uri content://media/external/images/media '
            '--where "_data LIKE \'%/Pictures/TestCheo/%\'"'
        )
        self.adb.shell(f"rm -rf {device_dir}/*")

    def clear_logcat(self) -> None:
        self.adb.shell("logcat -c")

    def read_crashes(self, package_name: str) -> list[str]:
        """Extract FATAL EXCEPTION / ANR snippets relevant to the tested package."""
        try:
            raw = self.adb.shell("logcat -d -v brief AndroidRuntime:E ActivityManager:E *:S")
        except Exception:
            return []
        crashes: list[str] = []
        lines = raw.splitlines()
        capture = False
        buf: list[str] = []
        for line in lines:
            if "FATAL EXCEPTION" in line or (f"ANR in {package_name}" in line):
                capture = True
                buf = [line]
                continue
            if capture:
                if line.startswith("E/") or line.startswith("W/"):
                    buf.append(line)
                    if len(buf) >= 6:
                        block = "\n".join(buf)
                        if package_name in block or "FATAL EXCEPTION" in block:
                            crashes.append(block)
                        capture = False
                        buf = []
                else:
                    capture = False
        if capture and buf:
            block = "\n".join(buf)
            if package_name in block:
                crashes.append(block)
        return crashes[:3]
