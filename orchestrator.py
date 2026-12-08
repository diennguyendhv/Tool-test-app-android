"""Main orchestrator driving com.dmtrinc.testcheo12 on Pixel 7a."""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from crawler import HumanAppCrawler
from db import TestDatabase
from device import DeviceController, UiNode
from reporter import ReportGenerator
from app_paths import data_dir

PKG_RE = re.compile(r"^[a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)+$")

PAUSE_FLAG = data_dir() / "PAUSE"
STOP_FLAG = data_dir() / "STOP"
STATUS_FILE = data_dir() / "status.json"
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


class TestCheoOrchestrator:
    """Runs the real-device cross-testing loop with pause/stop controls and live telemetry."""

    def __init__(self, cfg: dict[str, Any], db: TestDatabase, dev: DeviceController) -> None:
        self.cfg = cfg
        self.db = db
        self.dev = dev
        self.host_pkg = cfg["host_app"]["package"]
        self.host_act = cfg["host_app"]["activity"]
        self.crawler = HumanAppCrawler(dev, db, cfg)
        self.reporter = ReportGenerator(cfg)
        self.log = logging.getLogger("testcheo")
        self.recent_events: list[str] = []
        self.installs_this_run = 0

    def _update_status(
        self,
        phase: str,
        current_app: str = "",
        extra: dict[str, Any] | None = None,
    ) -> None:
        STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "device": self.dev.serial,
            "phase": phase,
            "current_app": current_app,
            "completed_today": self.db.count_submitted_today(),
            "daily_target": int(self.cfg["session"]["daily_target"]),
            "installs_this_run": self.installs_this_run,
            "paused": PAUSE_FLAG.exists(),
            "summary_today": self.db.get_summary_today(),
            "recent_events": self.recent_events[-12:],
        }
        if extra:
            payload.update(extra)
        STATUS_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def _event(self, msg: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        self.recent_events.append(line)
        self.log.info(msg)

    def _managed_installed(self) -> tuple[list[dict[str, Any]], set[str]]:
        rows = self.db.get_app_retention_rows()
        excluded = set(self.cfg.get("safety", {}).get("ignore_packages", []))
        excluded.update({self.host_pkg, self.cfg["host_app"].get("my_app_package", "")})
        try:
            raw = self.dev.adb.shell("pm list packages")
            installed_pkgs = {
                line.replace("package:", "", 1).strip()
                for line in raw.splitlines()
                if line.strip().startswith("package:")
            }
        except Exception:
            installed_pkgs = None
        managed = [
            row
            for row in rows
            if row["package_name"] not in excluded
            and (
                row["package_name"] in installed_pkgs
                if installed_pkgs is not None
                else self.dev.is_installed(row["package_name"])
            )
        ]
        installed = {row["package_name"] for row in managed}
        return managed, installed

    def _enforce_retained_app_limit(self, limit: int | None = None) -> int:
        """Keep only the highest-priority successfully tested managed apps on device."""
        configured_limit = int(self.cfg["session"].get("max_retained_test_apps", 50))
        limit = configured_limit if limit is None else max(0, limit)
        managed, installed = self._managed_installed()
        foreground_pkg, _ = self.dev.get_foreground()
        configured_protected = set(self.cfg.get("safety", {}).get("protected_packages", []))
        priority_packages = set(self.cfg.get("safety", {}).get("priority_packages", []))
        protected_names = {
            str(name).strip().casefold()
            for name in self.cfg.get("safety", {}).get("priority_app_names", [])
            if str(name).strip()
        }
        protected = (configured_protected | priority_packages) & {r["package_name"] for r in managed}
        protected.update(
            row["package_name"]
            for row in managed
            if str(row["app_name"]).strip().casefold() in protected_names
        )
        today = datetime.now(VN_TZ).date().isoformat()
        protected.update(
            row["package_name"]
            for row in managed
            if (row["last_success_at"] or "").startswith(today)
        )
        if foreground_pkg in {r["package_name"] for r in managed}:
            protected.add(foreground_pkg)

        unsuccessful = [r for r in managed if not r["has_success"] or r["status"] in ("unavailable", "login_blocked")]
        successful = [r for r in managed if r["has_success"] and r["status"] not in ("unavailable", "login_blocked")]
        priority_names = {
            str(name).strip().casefold()
            for name in self.cfg.get("safety", {}).get("priority_app_names", [])
            if str(name).strip()
        }
        priority_packages = set(self.cfg.get("safety", {}).get("priority_packages", []))
        successful.sort(
            key=lambda r: (
                r["package_name"] in priority_packages or r["app_name"].strip().casefold() in priority_names,
                int(r["total_tests"] or 0),
                r["last_success_at"] or "",
                r["app_name"].casefold(),
            ),
            reverse=True,
        )

        # Preserve the currently foreground app if it belongs to the managed set.
        protected_rows = [r for r in managed if r["package_name"] in protected]
        keep_slots = max(0, limit - len(protected_rows))
        keep = {r["package_name"] for r in protected_rows}
        for row in successful:
            if row["package_name"] in keep:
                continue
            if keep_slots:
                keep.add(row["package_name"])
                keep_slots -= 1

        removals = [r for r in unsuccessful + successful if r["package_name"] not in keep]
        if not self.cfg["session"].get("cleanup_unfinished_apps", True):
            removals = [r for r in removals if r["has_success"]]

        allow_existing = set(self.cfg.get("safety", {}).get("cleanup_allow_existing_packages", []))
        blocked_unknown_origin = [r for r in removals if not r["installed_by_tool"] and r["package_name"] not in allow_existing]
        eligible_removals = [r for r in removals if r not in blocked_unknown_origin]

        plan_path = data_dir() / "cleanup_plan.json"
        plan_path.parent.mkdir(parents=True, exist_ok=True)
        plan_path.write_text(
            json.dumps(
                {
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                    "managed_installed_count": len(managed),
                    "retention_limit": limit,
                    "protected_packages": sorted(protected),
                    "blocked_unknown_install_origin": [
                        {"package_name": row["package_name"], "app_name": row["app_name"]}
                        for row in blocked_unknown_origin
                    ],
                    "candidates": [
                        {
                            "package_name": row["package_name"],
                            "app_name": row["app_name"],
                            "successful_tests": int(row["total_tests"] or 0),
                            "last_success_at": row["last_success_at"] or "",
                            "status": row["status"],
                            "reason": "no_success_or_skipped"
                            if not row["has_success"] or row["status"] in ("unavailable", "login_blocked")
                            else "below_retention_rank",
                        }
                        for row in eligible_removals
                    ],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        if (eligible_removals or blocked_unknown_origin) and not self.cfg["session"].get("apply_retention_cleanup", False):
            self._event(
                f"Audit cần xem: {len(eligible_removals)} ứng viên có nguồn cài xác định, "
                f"{len(blocked_unknown_origin)} app bị chặn do không rõ nguồn; chưa gỡ. Kế hoạch: {plan_path}"
            )
            return len(managed)

        removed = 0
        for row in eligible_removals:
            pkg = row["package_name"]
            if pkg == foreground_pkg:
                self._event(f"Giữ {row['app_name']} vì đang mở; chưa thể gỡ an toàn.")
                continue
            try:
                if self.dev.uninstall_app(pkg):
                    removed += 1
                    self.db.mark_app_status(pkg, "removed_for_retention")
                    self._event(f"Đã gỡ {row['app_name']} ({pkg}) khỏi máy theo giới hạn giữ app test.")
                else:
                    self._event(f"Không gỡ được {row['app_name']} ({pkg}); Android không xác nhận thành công.")
            except Exception as exc:
                self._event(f"Lỗi khi gỡ {row['app_name']} ({pkg}): {exc}")

        after, _ = self._managed_installed()
        self._event(f"Kiểm tra app test trên máy: {len(after)} đang cài, giới hạn {limit}; đã gỡ {removed} app.")
        return len(after)

    def _make_room_for_install(self, package_name: str) -> bool:
        limit = int(self.cfg["session"].get("max_retained_test_apps", 50))
        current = self._enforce_retained_app_limit(limit=max(0, limit - 1))
        managed, installed = self._managed_installed()
        return current < limit and package_name not in installed

    def _check_control_flags(self) -> bool:
        """Return False if STOP requested; block cleanly while PAUSE exists."""
        if STOP_FLAG.exists():
            self._event("Nhận lệnh STOP — dừng an toàn.")
            return False
        while PAUSE_FLAG.exists():
            self._update_status("paused")
            self._event("Đang tạm dừng (PAUSE)...")
            time.sleep(3.0)
            if STOP_FLAG.exists():
                return False
        return True

    def _ensure_in_host(self) -> None:
        fg, _ = self.dev.get_foreground()
        if fg != self.host_pkg:
            self.dev.launch_app(self.host_pkg, self.host_act)
            time.sleep(2.2)

    def _find_node(
        self,
        nodes: list[UiNode],
        *,
        desc_contains: str = "",
        text_contains: str = "",
        hint_contains: str = "",
        clickable_only: bool = False,
    ) -> UiNode | None:
        matches: list[UiNode] = []
        for n in nodes:
            if clickable_only and not (n.clickable and n.enabled):
                continue
            if desc_contains and desc_contains.lower() in n.content_desc.lower():
                matches.append(n)
            elif text_contains and text_contains.lower() in n.text.lower():
                matches.append(n)
            elif hint_contains and hint_contains.lower() in n.hint.lower():
                matches.append(n)
        if not matches:
            return None
        # Prefer actual Button widgets over parent container Views
        for m in matches:
            if "Button" in m.class_name:
                return m
        return matches[0]

    def _go_home_tab(self) -> None:
        self._ensure_in_host()
        for _ in range(5):
            nodes = self.dev.get_nodes()
            home_tab = next(
                (n for n in nodes if "Button" in n.class_name and n.content_desc.startswith("Hôm nay")),
                None,
            )
            if home_tab:
                if not home_tab.selected:
                    self.dev.tap_node(home_tab)
                    time.sleep(1.5)
                return
            self.dev.back()
            time.sleep(1.2)
            self._ensure_in_host()

    def _active_filter_dot_index(self, bounds: tuple[int, int, int, int]) -> int | None:
        """Detect which of the 5 filter dots is currently filled black from a screenshot."""
        _, y1, _, y2 = bounds
        ym = (y1 + y2) // 2
        dot_xs = (328, 365, 401, 439, 475)
        try:
            im = self.dev.screenshot_pil()
        except Exception:
            return None
        means: list[float] = []
        for dx in dot_xs:
            if dx + 4 >= im.width or ym - 4 < 0 or ym + 4 >= im.height:
                return None
            vals = [
                sum(im.getpixel((x, y))[:3]) / 3.0
                for x in range(dx - 4, dx + 5)
                for y in range(ym - 4, ym + 5)
            ]
            means.append(sum(vals) / len(vals))
        active = min(range(len(means)), key=lambda i: means[i])
        return active if means[active] < 90.0 else None

    def _select_app_list_filter(self, label: str) -> bool:
        """Select a TestCheo app-list filter such as 'App đã tải' or 'App cần test'."""
        wanted_map = {
            "app cần test": 0,
            "app ưa thích": 2,
            "app đã tải": 3,
            "production": 4,
        }
        wanted_key = label.strip().casefold()
        wanted_idx = wanted_map.get(wanted_key, 3 if "đã tải" in wanted_key else 0)

        # App cards look like "... 4 hôm nay · 68 đã cài"; seeing them without the filter
        # row means we scrolled past it (row is above), otherwise it is still below.
        app_card_re = re.compile(r"\d+\s*hôm nay\s*·\s*\d+\s*đã cài")
        row = None
        for _ in range(45):
            nodes = self.dev.get_nodes()
            row = next(
                (
                    node
                    for node in nodes
                    if node.enabled
                    and "App đã tải" in (node.content_desc or "")
                    and "App cần test" in (node.content_desc or "")
                    and node.bounds[1] >= 300
                    and node.bounds[3] <= self.dev.height - 210
                ),
                None,
            )
            if row:
                break
            below_row = any(app_card_re.search(node.content_desc or "") for node in nodes)
            if below_row:
                self.dev.scroll_up(0.45)
            else:
                self.dev.scroll_down(0.35)
            time.sleep(0.6)

        if not row:
            self._event(f"Không tìm thấy nút lọc '{label}' trong app TestChéo.")
            return False

        _, y1, _, y2 = row.bounds
        ym = (y1 + y2) // 2
        for _ in range(6):
            active_idx = self._active_filter_dot_index(row.bounds)
            if active_idx == wanted_idx:
                return True
            self.dev.tap(401, ym, jitter=0)
            time.sleep(1.1)

        self._event(f"Không chuyển được sang bộ lọc '{label}' trong app TestChéo.")
        return False

    def _parse_visible_app_cards(self, nodes: list[UiNode], allow_new_installs: bool = True) -> list[tuple[str, str, bool, UiNode]]:
        """Return (app_name, owner_name, is_installed_hint, node) for untested cards on Home."""
        cards: list[tuple[str, str, bool, UiNode]] = []
        ignore_names = {self.cfg["host_app"]["my_app_name"].lower()}
        allow_install = allow_new_installs and bool(self.cfg["session"].get("auto_install_new", True))
        seen_in_frame: set[str] = set()
        for n in nodes:
            if not (n.enabled and ("ImageView" in n.class_name or "View" in n.class_name)):
                continue
            desc = n.content_desc or ""
            if "\n" not in desc:
                continue
            desc_lower = desc.casefold()
            if not any(
                marker in desc_lower
                for marker in ("đã cài", "chưa cài", "có trên máy", "nộp hôm nay", "đã test hôm nay")
            ):
                continue
            if any(marker in desc_lower for marker in ("đã test hôm nay", "đã nộp hôm nay", "đã chấp nhận")):
                continue
            is_installed_hint = any(marker in desc_lower for marker in ("đã cài", "có trên máy"))
            if not allow_install and not is_installed_hint:
                continue
            x1, y1, x2, y2 = n.bounds
            if y1 < 350 or y2 > self.dev.height - 210:
                continue
            if (x2 - x1) < 500 or (y2 - y1) < 120:
                continue
            lines = [ln.strip() for ln in desc.splitlines() if ln.strip()]
            if len(lines) < 2:
                continue
            app_name = lines[0]
            owner_name = lines[1] if lines[1] != "😊" else (lines[2] if len(lines) > 2 else "")
            if app_name.lower() in ignore_names or app_name in seen_in_frame:
                continue
            seen_in_frame.add(app_name)
            cards.append((app_name, owner_name, is_installed_hint, n))
        return cards

    def _extract_detail_info(self, nodes: list[UiNode]) -> tuple[str, str, str]:
        """Return (app_name, package_name, owner_note) from App Detail screen."""
        app_name = ""
        pkg = ""
        owner_note = ""
        for n in nodes:
            if "ImageView" in n.class_name and n.content_desc:
                lines = [ln.strip() for ln in n.content_desc.splitlines() if ln.strip()]
                for i, ln in enumerate(lines):
                    if PKG_RE.match(ln):
                        pkg = ln
                        if i > 0:
                            app_name = lines[0]
                        break
            if n.hint == "Ghi chú từ chủ app" and n.text:
                owner_note = n.text.strip()
        return app_name, pkg, owner_note

    def _install_from_play_store(self, pkg: str) -> str:
        """Click Install in Play Store bottom sheet or full page. Returns 'installed' | 'unavailable' | 'timeout'."""
        timeout = int(self.cfg["session"].get("install_wait_timeout", 75))
        deadline = time.monotonic() + 12.0
        install_clicked = False

        while time.monotonic() < deadline:
            fg, _ = self.dev.get_foreground()
            if fg == "com.android.vending":
                nodes = self.dev.get_nodes()
                joined = " ".join((n.label or "").lower() for n in nodes)
                if any(err in joined for err in ("không tìm thấy mục nào", "item not found", "không có sẵn", "not available", "liên kết hỏng")):
                    return "unavailable"
                # Look for Play Store Install button
                btn = next(
                    (
                        n
                        for n in nodes
                        if (n.text.strip().lower() in ("cài đặt", "install") or n.content_desc.strip().lower() in ("cài đặt", "install"))
                    ),
                    None,
                )
                if btn:
                    self.dev.tap_node(btn)
                    install_clicked = True
                    self.installs_this_run += 1
                    self._event(f"Đang tải {pkg} từ Google Play...")
                    break
                # Maybe it's already installed / has Mở / Open button
                open_btn = next(
                    (n for n in nodes if n.text.strip().lower() in ("mở", "open", "phát", "play")),
                    None,
                )
                if open_btn and self.dev.is_installed(pkg):
                    return "installed"
            time.sleep(1.2)

        if not install_clicked:
            if self.dev.is_installed(pkg):
                return "installed"
            return "unavailable"

        wait_end = time.monotonic() + timeout
        while time.monotonic() < wait_end:
            if self.dev.is_installed(pkg):
                time.sleep(1.5)
                return "installed"
            time.sleep(2.5)
        return "timeout"

    def _pick_latest_photo_in_picker(self) -> bool:
        """Select the newest clean screenshot (slot #1) in Android Photo Picker."""
        deadline = time.monotonic() + 18.0
        picker_seen_at: float | None = None
        while time.monotonic() < deadline:
            nodes = self.dev.get_nodes()
            in_picker = any(n.package == "com.google.android.photopicker" for n in nodes)
            if not in_picker:
                fg, _ = self.dev.get_foreground()
                in_picker = fg == "com.google.android.photopicker"
            if in_picker:
                if picker_seen_at is None:
                    picker_seen_at = time.monotonic()

                # Wait briefly for Photo Picker grid tiles to populate before tapping
                tile = next(
                    (
                        n
                        for n in nodes
                        if n.package == "com.google.android.photopicker"
                        and any(
                            p in n.content_desc
                            for p in (
                                "Ảnh được chụp",
                                "Ảnh chuyển động",
                                "Ảnh đã chọn",
                                "Photo taken",
                                "Motion photo",
                                "Screenshot",
                            )
                        )
                        and n.bounds[1] >= 1050
                    ),
                    None,
                )
                if not tile and (time.monotonic() - picker_seen_at) < 3.5:
                    time.sleep(0.7)
                    continue

                if tile:
                    if "Ảnh đã chọn" not in tile.content_desc:
                        self.dev.tap_node(tile)
                else:
                    # Fallback tap slot #1 top-left grid tile
                    self.dev.tap(179, 1312)

                # Wait up to 4.5s for picker to auto-close OR show "Xong"/"Thêm"/"Done"/"Add"
                confirm_deadline = time.monotonic() + 4.5
                while time.monotonic() < confirm_deadline:
                    time.sleep(0.8)
                    nodes2 = self.dev.get_nodes()
                    still_picker = any(n.package == "com.google.android.photopicker" for n in nodes2)
                    if not still_picker:
                        fg2, _ = self.dev.get_foreground()
                        if fg2 != "com.google.android.photopicker":
                            return True
                    done_btn = next(
                        (
                            n
                            for n in nodes2
                            if n.package == "com.google.android.photopicker"
                            and n.enabled
                            and (
                                n.text.strip().lower() in ("xong", "thêm", "done", "add")
                                or n.content_desc.strip().lower() in ("xong", "thêm", "done", "add")
                            )
                        ),
                        None,
                    )
                    if done_btn:
                        self.dev.tap_node(done_btn)
                        close_deadline = time.monotonic() + 4.0
                        while time.monotonic() < close_deadline:
                            time.sleep(0.7)
                            nodes3 = self.dev.get_nodes()
                            if not any(n.package == "com.google.android.photopicker" for n in nodes3):
                                return True
                        break
                # Still in picker -> loop again to re-try tile/done within outer deadline
                continue
            time.sleep(0.8)

        # Cleanly dismiss Photo Picker if stuck open before returning host control
        fg, _ = self.dev.get_foreground()
        if fg == "com.google.android.photopicker":
            self.dev.back()
            time.sleep(1.0)
        return False

    def _submit_report(self, app_name: str, pkg: str, report_text: str, local_shot_path: str, dry_run: bool) -> bool:
        """Open report form, attach clean screenshot, enter detailed feedback, and submit."""
        self._ensure_in_host()
        time.sleep(1.2)
        nodes = self.dev.get_nodes()
        submit_entry = self._find_node(nodes, desc_contains="Nộp báo cáo hôm nay", clickable_only=True)
        if not submit_entry:
            self._event(f"Không thấy nút 'Nộp báo cáo hôm nay' cho {app_name}.")
            return False

        # Ensure ONLY this single clean screenshot exists in device_dir before opening Photo Picker
        device_dir = self.cfg["screenshots"]["device_dir"]
        self.dev.cleanup_device_screenshots(device_dir)
        self.dev.push_screenshot_to_gallery(Path(local_shot_path), device_dir)

        self.dev.tap_node(submit_entry)
        pick_btn = None
        for attempt in range(4):
            time.sleep(1.5)
            nodes = self.dev.get_nodes()
            pick_btn = self._find_node(nodes, desc_contains="Chọn ảnh chụp màn hình") or self._find_node(nodes, desc_contains="Thêm ảnh")
            if pick_btn:
                break
            if attempt == 1:
                # Retry tap in case Flutter was still settling after returning from target app
                retry_entry = self._find_node(nodes, desc_contains="Nộp báo cáo hôm nay", clickable_only=True)
                if retry_entry:
                    self.dev.tap_node(retry_entry)
        if not pick_btn:
            self._event(f"Không mở được form nộp báo cáo cho {app_name}.")
            return False

        self.dev.tap_node(pick_btn)
        attached = False
        for _ in range(2):
            if not self._pick_latest_photo_in_picker():
                continue
            self._ensure_in_host()
            time.sleep(1.5)
            nodes = self.dev.get_nodes()
            # Only true submit buttons enable once at least 1 screenshot is attached
            # (Do NOT match top-right "Gửi & test app kế tiếp" which is always enabled!)
            send_ready = any(
                "Button" in n.class_name
                and n.enabled
                and n.content_desc in ("Gửi báo cáo", "Gửi & Home")
                for n in nodes
            )
            if send_ready:
                attached = True
                break
            # Retry opening picker if image did not attach
            retry_pick = self._find_node(nodes, desc_contains="Chọn ảnh chụp màn hình") or self._find_node(nodes, desc_contains="Thêm ảnh")
            if retry_pick:
                self.dev.tap_node(retry_pick)

        if not attached:
            self._event(f"Không chọn được ảnh trong Photo Picker cho {app_name}.")
            return False

        self._ensure_in_host()
        time.sleep(1.0)
        nodes = self.dev.get_nodes()
        edit_box = next((n for n in nodes if "EditText" in n.class_name), None)
        if edit_box:
            self.dev.input_unicode_text(edit_box, report_text)
            self.dev.hide_keyboard()
            time.sleep(1.2)

        if dry_run:
            dry_img = data_dir() / f"dry_run_{pkg}.png"
            self.dev.screenshot_pil().save(dry_img)
            self._event(f"[DRY-RUN] Đã điền ảnh + góp ý cho {app_name} (chưa bấm Gửi). Ảnh xem trước: {dry_img}")
            self.dev.cleanup_device_screenshots(device_dir)
            self.dev.back()
            time.sleep(1.0)
            self.dev.back()
            time.sleep(1.0)
            return True

        nodes = self.dev.get_nodes()
        send_home = next(
            (n for n in nodes if "Button" in n.class_name and n.enabled and "Gửi & Home" in n.content_desc),
            None,
        )
        send_only = next(
            (n for n in nodes if "Button" in n.class_name and n.enabled and n.content_desc == "Gửi báo cáo"),
            None,
        )
        if not (send_home or send_only):
            # Try scrolling down slightly or hiding keyboard again
            self.dev.hide_keyboard()
            self.dev.scroll_down(0.25)
            time.sleep(1.0)
            nodes = self.dev.get_nodes()
            send_home = next(
                (n for n in nodes if "Button" in n.class_name and n.enabled and "Gửi & Home" in n.content_desc),
                None,
            )
            send_only = next(
                (n for n in nodes if "Button" in n.class_name and n.enabled and n.content_desc == "Gửi báo cáo"),
                None,
            )
        target_btn = send_home or send_only
        if not target_btn:
            self._event(f"Nút Gửi báo cáo chưa khả dụng cho {app_name} (có thể thiếu ảnh).")
            return False

        self.dev.tap_node(target_btn)
        time.sleep(3.0)
        self.dev.cleanup_device_screenshots(device_dir)
        self._event(f"Đã nộp báo cáo thành công cho {app_name}!")
        return True

    def _process_opened_app_detail(
        self, hint_name: str, owner_name: str, dry_run: bool, allow_new_install: bool = True
    ) -> str:
        """Handle one opened App Detail screen. Returns outcome string."""
        app_name = ""
        pkg = ""
        owner_note = ""
        nodes: list[UiNode] = []
        for _ in range(7):
            time.sleep(1.0)
            nodes = self.dev.get_nodes()
            # Handle TestChéo popup "App đã đủ người test" ("Để sau" / "Vẫn test")
            quota_popup = self._find_node(nodes, desc_contains="App đã đủ người test")
            if quota_popup:
                still_test_btn = self._find_node(nodes, desc_contains="Vẫn test", clickable_only=True)
                if still_test_btn:
                    self.dev.tap_node(still_test_btn)
                    time.sleep(1.0)
                    continue
            app_name, pkg, owner_note = self._extract_detail_info(nodes)
            if pkg:
                break
        app_name = app_name or hint_name

        if not pkg or pkg in self.cfg["safety"]["ignore_packages"]:
            self.dev.back()
            return "ignored"

        if self._find_node(nodes, desc_contains="Đã nộp hôm nay") or self._find_node(nodes, desc_contains="Đã chấp nhận"):
            self.dev.back()
            return "already_done"

        db_status = self.db.get_app_status(pkg)
        if db_status in ("unavailable", "login_blocked", "removed_for_retention"):
            self.dev.back()
            return f"skipped_{db_status}"

        if self.db.was_tested_today(pkg):
            self.dev.back()
            return "already_done"

        installed_now = self.dev.is_installed(pkg)
        self.db.upsert_app(pkg, app_name, owner_name, owner_note, installed=installed_now)

        install_btn = self._find_node(nodes, desc_contains="Cài đặt / Xác nhận đã cài", clickable_only=True)
        # Handle apps previously installed on another device or uninstalled earlier ("Không thấy ... trên máy này")
        if not installed_now and not install_btn:
            if not allow_new_install or not self.cfg["session"].get("auto_install_new", True):
                self.dev.back()
                return "skipped_not_installed"
            mark_uninstalled_btn = self._find_node(nodes, desc_contains="Chưa cài", clickable_only=True)
            if mark_uninstalled_btn:
                self._event(f"{app_name} ({pkg}) đã bị gỡ trước đó — chuyển lại trạng thái để cài lại từ Play Store...")
                self.dev.tap_node(mark_uninstalled_btn)
                time.sleep(2.0)
                nodes = self.dev.get_nodes()
                install_btn = self._find_node(nodes, desc_contains="Cài đặt / Xác nhận đã cài", clickable_only=True)

        if install_btn:
            if installed_now:
                self._event(f"{app_name} ({pkg}) đã có sẵn trên máy — xác nhận với app...")
                self.dev.tap_node(install_btn)
                time.sleep(2.5)
                nodes = self.dev.get_nodes()
            else:
                if not allow_new_install or not self.cfg["session"].get("auto_install_new", True):
                    self.dev.back()
                    return "skipped_not_installed"
                if self.installs_this_run >= int(self.cfg["session"].get("max_installs_per_run", 40)):
                    self.dev.back()
                    return "skipped_install_limit"

                if not self._make_room_for_install(pkg):
                    self._event(f"Đã đủ {self.cfg['session'].get('max_retained_test_apps', 50)} app test trên máy; chưa cài {app_name}.")
                    self.dev.back()
                    return "skipped_retention_limit"

                self._event(f"Mở Play Store để cài {app_name} ({pkg})...")
                self.dev.tap_node(install_btn)
                res_install = self._install_from_play_store(pkg)
                self._ensure_in_host()
                time.sleep(1.5)
                if res_install == "unavailable":
                    self._event(f"{app_name} ({pkg}) không tải được từ Play Store — đánh dấu bỏ qua.")
                    self.db.mark_app_status(pkg, "unavailable")
                    nodes = self.dev.get_nodes()
                    unavail_btn = self._find_node(nodes, desc_contains="Không tải được", clickable_only=True)
                    if unavail_btn and not dry_run:
                        self.dev.tap_node(unavail_btn)
                        time.sleep(1.5)
                    self.dev.back()
                    return "skipped_unavailable"
                if res_install != "installed":
                    self._event(f"Quá thời gian cài {app_name} ({pkg}) — tạm bỏ qua.")
                    self.dev.back()
                    return "install_timeout"

                self.db.mark_installed_by_tool(pkg)

                # Confirm installation back inside TestChéo
                nodes = self.dev.get_nodes()
                confirm_btn = self._find_node(nodes, desc_contains="Cài đặt / Xác nhận đã cài", clickable_only=True)
                if confirm_btn:
                    self.dev.tap_node(confirm_btn)
                    time.sleep(2.5)
                    nodes = self.dev.get_nodes()

        test_btn = self._find_node(nodes, desc_contains="Test app (mở app trên máy)", clickable_only=True)
        if not test_btn:
            self._event(f"Không thấy nút Test app trên {app_name} ({pkg}).")
            self.db.record_session(pkg, 0.0, [], [], "", "", "", [], submitted=False, outcome="no_test_button")
            self.dev.back()
            return "no_test_btn"

        self._update_status("testing", current_app=f"{app_name} ({pkg})")
        self._event(f"Bắt đầu test thật {app_name} ({pkg})...")
        self.dev.tap_node(test_btn)

        crawl_res = self.crawler.run(pkg, app_name, owner_note)
        if crawl_res.login_blocked and not crawl_res.visited_labels:
            self._event(f"{app_name} bị chặn bởi màn hình đăng nhập bắt buộc — bỏ qua để tránh bị từ chối.")
            self.db.mark_app_status(pkg, "login_blocked")
            self.db.record_session(
                pkg,
                crawl_res.duration_sec,
                crawl_res.visited_labels,
                crawl_res.visited_activities,
                crawl_res.screenshot_local_path,
                crawl_res.screenshot_dhash,
                "",
                crawl_res.crashes,
                submitted=False,
                outcome="skipped_login",
            )
            self._ensure_in_host()
            self.dev.back()
            return "skipped_login"

        if not crawl_res.screenshot_local_path:
            self._event(f"Không chụp được ảnh hợp lệ cho {app_name} — bỏ qua.")
            self.db.record_session(
                package_name=pkg,
                duration_sec=crawl_res.duration_sec,
                visited_labels=crawl_res.visited_labels,
                visited_activities=crawl_res.visited_activities,
                screenshot_path=crawl_res.screenshot_local_path,
                screenshot_dhash=crawl_res.screenshot_dhash,
                report_text="",
                crashes_found=crawl_res.crashes,
                submitted=False,
                outcome="no_screenshot",
            )
            self._ensure_in_host()
            self.dev.back()
            return "no_screenshot"

        report_text = self.reporter.generate(crawl_res)
        self._update_status("submitting", current_app=f"{app_name} ({pkg})", extra={"last_report": report_text})
        ok = self._submit_report(app_name, pkg, report_text, crawl_res.screenshot_local_path, dry_run=dry_run)

        outcome = ("dry_run" if dry_run else "submitted") if ok else "submit_error"
        self.db.record_session(
            package_name=pkg,
            duration_sec=crawl_res.duration_sec,
            visited_labels=crawl_res.visited_labels,
            visited_activities=crawl_res.visited_activities,
            screenshot_path=crawl_res.screenshot_local_path,
            screenshot_dhash=crawl_res.screenshot_dhash,
            report_text=report_text,
            crashes_found=crawl_res.crashes,
            submitted=(ok and not dry_run),
            outcome=outcome,
        )
        return outcome

    def run_daily_loop(self, target: int | None = None, dry_run: bool | None = None, limit: int | None = None) -> None:
        if STOP_FLAG.exists():
            STOP_FLAG.unlink()

        daily_target = target if target is not None else int(self.cfg["session"]["daily_target"])
        is_dry = dry_run if dry_run is not None else bool(self.cfg["session"].get("dry_run", False))
        processed_this_run = 0
        seen_card_names: set[str] = set()
        empty_scrolls = 0
        installed_first = bool(self.cfg["session"].get("prefer_installed_apps", True))
        install_phase = not installed_first

        if self.cfg["device"].get("stay_awake", True):
            self.dev.stay_awake(True)

        self._event(f"Khởi động phiên test (Mục tiêu ngày: {daily_target} | Dry-run: {is_dry})")
        try:
            self._enforce_retained_app_limit()
            if self.dev.is_locked():
                self._update_status("waiting_unlock")
                self._event("Màn hình Pixel 7a đang bị khóa — vui lòng mở khóa để tool chạy tiếp...")
                while self.dev.is_locked() and self._check_control_flags():
                    time.sleep(2.5)
            self._go_home_tab()
            # Scroll back to top first
            for _ in range(3):
                self.dev.scroll_up(0.6)
                time.sleep(0.5)

            filter_applied = False
            while self._check_control_flags():
                done_today = self.db.count_submitted_today()
                if not is_dry and done_today >= daily_target:
                    self._event(f"Đã đạt mục tiêu {done_today}/{daily_target} app hôm nay!")
                    self._update_status("completed")
                    break
                if limit is not None and processed_this_run >= limit:
                    self._event(f"Đã xong giới hạn chạy thử {processed_this_run}/{limit} app.")
                    self._update_status("completed")
                    break

                self._go_home_tab()
                source_filter = "App cần test" if install_phase else "App đã tải"
                if not filter_applied:
                    if not self._select_app_list_filter(source_filter):
                        self._update_status("app_filter_unavailable", current_app=source_filter)
                        break
                    filter_applied = True
                nodes = self.dev.get_nodes()
                cards = self._parse_visible_app_cards(nodes, allow_new_installs=install_phase)
                # Prefer already-installed apps first, then new apps
                priority_names = {
                    str(name).strip().casefold()
                    for name in self.cfg.get("safety", {}).get("priority_app_names", [])
                    if str(name).strip()
                }
                cards.sort(
                    key=lambda c: (
                        0 if c[0].strip().casefold() in priority_names else 1,
                        0 if c[2] else 1,
                    )
                )

                candidate = next((c for c in cards if c[0] not in seen_card_names), None)
                if candidate is None:
                    empty_scrolls += 1
                    max_empty = 20 if install_phase else 70
                    if empty_scrolls >= max_empty:
                        if (
                            not install_phase
                            and self.cfg["session"].get("auto_install_new", True)
                        ):
                            install_phase = True
                            filter_applied = False
                            seen_card_names.clear()
                            empty_scrolls = 0
                            self._event("Đã rà hết app có sẵn trên máy; chuyển sang cài app mới nếu còn chỗ.")
                            for _ in range(3):
                                self.dev.scroll_up(0.6)
                                time.sleep(0.4)
                            continue
                        self._event("Đã cuộn hết danh sách app khả dụng trên tab Hôm nay.")
                        self._update_status("exhausted")
                        break
                    self._update_status("scanning")
                    self.dev.scroll_down(0.55)
                    time.sleep(1.1)
                    continue

                empty_scrolls = 0
                app_name, owner_name, _, card_node = candidate
                seen_card_names.add(app_name)
                self._update_status("opening_app", current_app=app_name)
                self.dev.tap_node(card_node)
                outcome = self._process_opened_app_detail(
                    app_name, owner_name, dry_run=is_dry, allow_new_install=install_phase
                )
                self._event(f"Kết quả {app_name}: {outcome}")
                if outcome in ("submitted", "dry_run"):
                    processed_this_run += 1
                    # After returning from submitting, verify filter bar is still active
                    filter_applied = False
                time.sleep(1.5)
        finally:
            if self.cfg["device"].get("stay_awake", True):
                self.dev.stay_awake(False)
            self._update_status("idle")
