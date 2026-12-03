"""Human-like QA app crawler that avoids traps and varies screens across days."""

from __future__ import annotations

import hashlib
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import imagehash
import numpy as np
from PIL import Image

from db import TestDatabase
from app_paths import data_dir
from device import DeviceController, UiNode

PERMISSION_PACKAGES = {
    "com.google.android.permissioncontroller",
    "com.android.permissioncontroller",
    "com.android.packageinstaller",
}

PERMISSION_ALLOW_LABELS = (
    "trong khi dùng ứng dụng",
    "chỉ lần này",
    "cho phép",
    "allow",
    "while using the app",
    "only this time",
)

ONBOARDING_LABELS = (
    "tiếp tục với google",
    "dùng thử không cần tài khoản",
    "tiếp tục",
    "tiếp theo",
    "bắt đầu",
    "bỏ qua",
    "đồng ý",
    "tôi hiểu",
    "dùng thử",
    "xong",
    "next",
    "continue",
    "get started",
    "skip",
    "agree",
    "done",
    "ok",
)

GOOGLE_SIGNIN_PACKAGES = {
    "com.google.android.gms",
}


@dataclass
class CrawlResult:
    package_name: str
    app_name: str
    duration_sec: float
    visited_labels: list[str] = field(default_factory=list)
    visited_activities: list[str] = field(default_factory=list)
    screen_samples: list[str] = field(default_factory=list)
    crashes: list[str] = field(default_factory=list)
    screenshot_local_path: str = ""
    screenshot_dhash: str = ""
    login_blocked: bool = False
    note_hints_followed: list[str] = field(default_factory=list)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _clean_display_text(text: str) -> str:
    """Strip Private-Use-Area icon glyphs (e.g. FontAwesome/Material icons) and newlines."""
    cleaned = "".join(ch for ch in text if not (0xE000 <= ord(ch) <= 0xF8FF))
    return re.sub(r"\s+", " ", cleaned).strip()


def _hamming_hex(h1: str, h2: str) -> int:
    try:
        return imagehash.hex_to_hash(h1) - imagehash.hex_to_hash(h2)
    except Exception:
        return 64


def _is_valid_app_image(img: Image.Image) -> bool:
    """Reject nearly blank / solid-color splash screens."""
    gray = np.asarray(img.convert("L"), dtype=np.float32)
    return float(np.std(gray)) > 14.0


class HumanAppCrawler:
    """Explores an Android app naturally for 36-48s while logging QA telemetry."""

    def __init__(self, dev: DeviceController, db: TestDatabase, cfg: dict[str, Any]) -> None:
        self.dev = dev
        self.db = db
        self.cfg = cfg
        self.forbidden = [k.lower() for k in cfg["safety"]["forbidden_keywords"]]
        self.min_dhash_dist = int(cfg["screenshots"].get("min_dhash_distance", 8))
        self.archive_dir = Path(cfg["screenshots"].get("local_archive_dir") or data_dir() / "screenshots")
        self.archive_dir.mkdir(parents=True, exist_ok=True)

    def _extract_owner_rules(self, owner_note: str) -> tuple[list[str], list[str]]:
        """Parse extra forbidden words and preferred features from owner's note."""
        note_l = _norm(owner_note)
        extra_forbidden: list[str] = []
        # Detect phrases like "KHÔNG bấm mua gói Premium, KHÔNG bấm Restore"
        for m in re.finditer(r"(?:không|ko|tránh|đừng|do not|don't)\s+(?:bấm|nhấn|click|tap|mở)?\s*([^.,;\n]{3,35})", note_l):
            phrase = m.group(1).strip()
            for token in phrase.split():
                if len(token) >= 4 and token not in ("tính", "năng", "nút", "gói"):
                    extra_forbidden.append(token)

        preferred: list[str] = []
        for kw in (
            "cài đặt",
            "settings",
            "báo cáo",
            "report",
            "thêm",
            "add",
            "tạo",
            "create",
            "tìm",
            "search",
            "check",
            "lịch",
            "biểu đồ",
            "chart",
            "ngôn ngữ",
            "language",
            "thống kê",
        ):
            if kw in note_l:
                preferred.append(kw)
        return extra_forbidden, preferred

    def _extract_credentials(self, owner_note: str) -> tuple[str, str]:
        """Extract test username/email and password if provided in owner's note."""
        if not owner_note:
            return "", ""
        user_patterns = [
            r"(?:tài khoản|tai khoan|tk|username|user|account|email|đăng nhập)\s*[:=\-]\s*([^\s,;\n]+)",
        ]
        pass_patterns = [
            r"(?:mật khẩu|mat khau|mk|password|pass|pw)\s*[:=\-]\s*([^\s,;\n]+)",
        ]
        username = ""
        password = ""
        for pat in user_patterns:
            m = re.search(pat, owner_note, flags=re.IGNORECASE)
            if m:
                username = m.group(1).strip().strip(".,;\"'")
                break
        for pat in pass_patterns:
            m = re.search(pat, owner_note, flags=re.IGNORECASE)
            if m:
                password = m.group(1).strip().strip(".,;\"'")
                break
        return username, password

    def _try_fill_login(self, package_name: str, nodes: list[UiNode], username: str, password: str) -> bool:
        """Fill credentials from owner note into login EditTexts and tap Login."""
        edits = [n for n in nodes if n.package == package_name and "EditText" in n.class_name and n.enabled]
        if len(edits) < 2 or not (username and password):
            return False
        edits.sort(key=lambda n: n.bounds[1])
        self.dev.input_unicode_text(edits[0], username)
        time.sleep(0.5)
        self.dev.input_unicode_text(edits[1], password)
        self.dev.hide_keyboard()
        time.sleep(0.6)
        nodes_after = self.dev.get_nodes()
        login_btn = next(
            (
                n
                for n in nodes_after
                if n.package == package_name
                and n.clickable
                and n.enabled
                and any(w in _norm(n.label) for w in ("đăng nhập", "login", "sign in", "vào"))
            ),
            None,
        )
        if login_btn:
            self.dev.tap_node(login_btn)
            time.sleep(3.5)
            return True
        return False

    def _is_forbidden(self, label: str, extra_forbidden: list[str]) -> bool:
        l = _norm(label)
        if not l:
            return False
        for kw in self.forbidden + extra_forbidden:
            if kw and kw in l:
                return True
        return False

    def _handle_system_dialogs(self, fg_pkg: str) -> bool:
        """Handle Android permission prompts and Google Sign-In pickers."""
        if fg_pkg in PERMISSION_PACKAGES:
            nodes = self.dev.get_nodes()
            for target in PERMISSION_ALLOW_LABELS:
                for n in nodes:
                    if n.clickable and n.enabled and target in _norm(n.label):
                        self.dev.tap_node(n)
                        time.sleep(1.0)
                        return True
        if fg_pkg in GOOGLE_SIGNIN_PACKAGES:
            email = self.cfg["host_app"]["google_email"].lower()
            nodes = self.dev.get_nodes()
            for n in nodes:
                if n.clickable and n.enabled and (
                    email in _norm(n.label)
                    or "tiếp tục dưới tên" in _norm(n.label)
                    or "continue as" in _norm(n.label)
                ):
                    self.dev.tap_node(n)
                    time.sleep(2.0)
                    return True
        return False

    def _has_login_form(self, nodes: list[UiNode]) -> bool:
        """Return True if a username/password login form is currently visible on screen."""
        edit_texts = [n for n in nodes if "EditText" in n.class_name]
        labels = [_norm(n.label) for n in nodes if n.label]
        joined = " | ".join(labels)
        has_login_words = any(w in joined for w in ("mật khẩu", "password", "đăng nhập", "sign in", "log in"))
        return len(edit_texts) >= 2 and has_login_words

    def _detect_login_wall(self, nodes: list[UiNode]) -> bool:
        """Detect if app is stuck at mandatory username/password login without guest option."""
        if not self._has_login_form(nodes):
            return False
        labels = [_norm(n.label) for n in nodes if n.label]
        joined = " | ".join(labels)
        has_guest_or_google = any(
            w in joined for w in ("google", "khách", "guest", "bỏ qua", "skip", "dùng thử", "try without")
        )
        return not has_guest_or_google

    def _pick_next_action(
        self,
        package_name: str,
        nodes: list[UiNode],
        visited_counts: dict[str, int],
        session_clicked: set[str],
        extra_forbidden: list[str],
        preferred: list[str],
    ) -> UiNode | None:
        w, h = self.dev.get_window_size()
        candidates: list[tuple[float, UiNode, str]] = []
        for n in nodes:
            if n.package != package_name:
                continue
            if not (n.clickable and n.enabled):
                continue
            x1, y1, x2, y2 = n.bounds
            if y1 < 110 or y2 > h - 120:
                continue
            if n.width < 30 or n.height < 30:
                continue
            if n.width > w * 0.96 and n.height > h * 0.65:
                # Huge background container, skip
                continue
            if "EditText" in n.class_name:
                continue

            lbl = n.label
            if self._is_forbidden(lbl, extra_forbidden):
                continue

            sig = _norm(lbl) or f"{n.resource_id}@{x1 // 40},{y1 // 40}"
            if sig in session_clicked:
                continue

            score = random.uniform(0.0, 5.0)
            prev_count = visited_counts.get(sig, 0)
            if prev_count == 0:
                score += 50.0  # Strongly prefer screens/buttons NOT visited on previous days!
            else:
                score -= prev_count * 10.0

            lbl_l = _norm(lbl)
            if any(k in lbl_l for k in ONBOARDING_LABELS):
                score += 25.0
            if any(k in lbl_l for k in preferred):
                score += 20.0
            if y1 > h * 0.80:
                # Bottom navigation tabs are great for discovering new sections
                score += 18.0
            if lbl_l:
                score += 8.0

            candidates.append((score, n, sig))

        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        # Pick among top 2 to stay organic
        top_pool = candidates[: min(2, len(candidates))]
        chosen = random.choice(top_pool)
        session_clicked.add(chosen[2])
        return chosen[1]

    def _collect_screen_text_samples(self, package_name: str, nodes: list[UiNode]) -> list[str]:
        samples: list[str] = []
        for n in nodes:
            if n.package != package_name:
                continue
            lbl = _clean_display_text(n.label)
            if lbl and len(lbl) <= 45 and not any(x in _norm(lbl) for x in ("tab ", "điều hướng")):
                samples.append(lbl)
        return list(dict.fromkeys(samples))[:12]

    def run(self, package_name: str, app_name: str, owner_note: str = "") -> CrawlResult:
        min_sec = float(self.cfg["session"]["min_test_seconds"])
        max_sec = float(self.cfg["session"]["max_test_seconds"])
        target_dur = random.uniform(min_sec, max_sec)

        result = CrawlResult(package_name=package_name, app_name=app_name, duration_sec=0.0)
        extra_forbidden, preferred = self._extract_owner_rules(owner_note)
        cred_user, cred_pass = self._extract_credentials(owner_note)
        tried_credentials = False
        visited_counts = self.db.get_visited_element_counts(package_name)
        prev_dhashes = self.db.get_previous_dhashes(package_name)

        self.dev.clear_logcat()
        time.sleep(2.5)  # Allow target app launched from TestChéo to render

        start_ts = time.monotonic()
        session_clicked: set[str] = set()
        new_sigs: list[str] = []
        best_shot_img: Image.Image | None = None
        best_shot_hash: str = ""
        best_shot_dist: int = -1
        step_idx = 0

        while True:
            elapsed = time.monotonic() - start_ts
            if elapsed >= target_dur and best_shot_img is not None:
                break
            if elapsed >= max_sec + 14:
                break

            fg_pkg, fg_act = self.dev.get_foreground()
            if fg_pkg and fg_pkg != package_name:
                if self._handle_system_dialogs(fg_pkg):
                    continue
                # Returned outside target app (ad / browser / launcher) -> recover back
                if fg_pkg != self.cfg["host_app"]["package"]:
                    self.dev.back()
                    time.sleep(1.2)
                    fg_pkg, _ = self.dev.get_foreground()
                if fg_pkg != package_name:
                    self.dev.launch_app(package_name)
                    time.sleep(2.0)
                    continue

            if fg_act and fg_act not in result.visited_activities:
                result.visited_activities.append(fg_act)

            xml = self.dev.dump_xml()
            nodes = self.dev.get_nodes(xml)
            if not nodes:
                time.sleep(1.5)
                continue

            # Collect UI keywords for authentic QA report
            for s in self._collect_screen_text_samples(package_name, nodes):
                if s not in result.screen_samples:
                    result.screen_samples.append(s)

            # Handle Google sign-in or guest mode button inside app
            google_or_guest_btn = next(
                (
                    n
                    for n in nodes
                    if n.package == package_name
                    and n.clickable
                    and n.enabled
                    and (
                        ("google" in _norm(owner_note) and any(g in _norm(n.label) for g in ("đăng nhập bằng google", "tiếp tục với google", "continue with google", "sign in with google")))
                        or any(g in _norm(n.label) for g in ("dùng thử không cần tài khoản", "tiếp tục với tư cách khách", "try without account"))
                    )
                ),
                None,
            )
            if google_or_guest_btn and _norm(google_or_guest_btn.label) not in session_clicked:
                session_clicked.add(_norm(google_or_guest_btn.label))
                self.dev.tap_node(google_or_guest_btn)
                result.note_hints_followed.append(_clean_display_text(google_or_guest_btn.label)[:35])
                time.sleep(3.0)
                continue

            if self._detect_login_wall(nodes):
                if cred_user and cred_pass and not tried_credentials:
                    tried_credentials = True
                    if self._try_fill_login(package_name, nodes, cred_user, cred_pass):
                        result.note_hints_followed.append("Đăng nhập bằng TK ghi chú")
                        continue
                # Owner did not provide credentials (or login failed): skip immediately instead of submitting login screen!
                result.login_blocked = True
                break

            # Wait until at least 12s in and not on keyboard/login before evaluating screenshots
            if elapsed >= 12.0 and not self.dev.is_keyboard_visible() and not self._has_login_form(nodes):
                shot = self.dev.screenshot_pil()
                if _is_valid_app_image(shot):
                    dhash_hex = str(imagehash.dhash(shot))
                    min_dist = min((_hamming_hex(dhash_hex, h) for h in prev_dhashes), default=64)
                    # Keep the screenshot most visually distinct from previous days
                    if min_dist > best_shot_dist:
                        best_shot_img = shot
                        best_shot_hash = dhash_hex
                        best_shot_dist = min_dist

            # Perform next human-like action
            action_node = self._pick_next_action(
                package_name, nodes, visited_counts, session_clicked, extra_forbidden, preferred
            )
            if action_node and step_idx % 4 != 3:
                lbl_clean = _clean_display_text(action_node.label)
                sig = _norm(lbl_clean) or f"{action_node.resource_id}"
                new_sigs.append(sig)
                if lbl_clean and lbl_clean not in result.visited_labels:
                    result.visited_labels.append(lbl_clean[:50])
                    if any(k in _norm(lbl_clean) for k in preferred):
                        result.note_hints_followed.append(lbl_clean[:35])
                self.dev.tap_node(action_node)
            else:
                # Scroll naturally to inspect content
                if step_idx % 2 == 0:
                    self.dev.scroll_down(random.uniform(0.35, 0.55))
                else:
                    self.dev.scroll_up(random.uniform(0.25, 0.45))

            step_idx += 1
            time.sleep(random.uniform(self.cfg["session"]["step_delay_min"], self.cfg["session"]["step_delay_max"]))

        # Final clean screenshot fallback if none captured yet
        self.dev.hide_keyboard()
        final_nodes = self.dev.get_nodes()
        if best_shot_img is None or best_shot_dist < self.min_dhash_dist:
            if not self._has_login_form(final_nodes):
                # Try one extra scroll/back to find a different screen
                self.dev.scroll_down(0.45)
                time.sleep(1.5)
                self.dev.hide_keyboard()
                final_nodes = self.dev.get_nodes()
                if not self._has_login_form(final_nodes):
                    shot = self.dev.screenshot_pil()
                    dhash_hex = str(imagehash.dhash(shot))
                    min_dist = min((_hamming_hex(dhash_hex, h) for h in prev_dhashes), default=64)
                    if best_shot_img is None or min_dist > best_shot_dist:
                        best_shot_img = shot
                        best_shot_hash = dhash_hex
        if best_shot_img is None and self._has_login_form(final_nodes):
            result.login_blocked = True

        result.duration_sec = time.monotonic() - start_ts
        result.crashes = self.dev.read_crashes(package_name)
        self.db.record_visited_elements(package_name, new_sigs)

        if best_shot_img is not None:
            ts_tag = time.strftime("%Y%m%d_%H%M%S")
            safe_pkg = re.sub(r"[^a-zA-Z0-9_.-]", "_", package_name)
            local_file = self.archive_dir / f"{safe_pkg}_{ts_tag}.png"
            best_shot_img.save(local_file, format="PNG")
            result.screenshot_local_path = str(local_file)
            result.screenshot_dhash = best_shot_hash

        return result
