"""Generates authentic, varied Vietnamese QA feedback from real crawl observations."""

from __future__ import annotations

import random
from typing import Any

import requests

from crawler import CrawlResult


class ReportGenerator:
    """Synthesizes genuine QA test reports (offline UI-aware + optional Gemini Vision)."""

    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.report_cfg = cfg.get("report", {})

    def _offline_qa_report(self, res: CrawlResult) -> str:
        dur = int(round(res.duration_sec))
        visited = [v for v in res.visited_labels if len(v) >= 2][:4]
        samples = [s for s in res.screen_samples if len(s) >= 2][:4]

        openers = [
            f"Đã mở và test thực tế {res.app_name} khoảng {dur}s trên Pixel 7a.",
            f"Vừa trải nghiệm {res.app_name} ({dur}s) trên Android 17 (Pixel 7a).",
            f"Đã kiểm tra các màn hình chính của {res.app_name} trong {dur}s.",
            f"Test {res.app_name} hôm nay trên Pixel 7a thấy app chạy khá ổn định.",
        ]
        parts = [random.choice(openers)]

        if res.note_hints_followed:
            hints = ", ".join(res.note_hints_followed[:2])
            parts.append(f"Đã thử theo hướng dẫn ({hints}).")
        elif visited:
            joined = ", ".join(visited[:3])
            parts.append(f"Đã thao tác qua các mục: {joined}.")
        elif samples:
            joined = ", ".join(samples[:3])
            parts.append(f"Đã xem qua giao diện ({joined}).")

        if res.crashes:
            parts.append("Phát hiện có lỗi exception trong logcat khi thao tác, nhờ chủ app kiểm tra thêm.")
        else:
            observations = [
                "Chuyển màn hình mượt, bố cục dễ nhìn, chưa gặp crash hay đơ app.",
                "Phản hồi nút bấm nhanh, hiển thị rõ ràng trên màn hình dọc.",
                "Các thao tác cuộn và điều hướng hoạt động bình thường, không phát sinh lỗi.",
                "Giao diện gọn gàng, font chữ dễ đọc, chạy mượt chưa thấy văng app.",
            ]
            parts.append(random.choice(observations))

        if self.report_cfg.get("include_cross_test_invite", True):
            invites = self.report_cfg.get("cross_test_invites") or []
            if invites:
                parts.append(random.choice(invites))

        text = " ".join(parts)
        return text[:950]

    def _gemini_qa_report(self, res: CrawlResult, api_key: str) -> str | None:
        """Optional Gemini API enhancement if the user provides a key in config.yaml."""
        import base64

        if not res.screenshot_local_path:
            return None
        model = self.report_cfg.get("gemini_model", "gemini-2.5-flash")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        with open(res.screenshot_local_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")

        invite = ""
        if self.report_cfg.get("include_cross_test_invite", True):
            invites = self.report_cfg.get("cross_test_invites") or []
            if invites:
                invite = random.choice(invites)

        prompt = (
            f"Bạn là QA tester người Việt dùng Pixel 7a vừa test app '{res.app_name}' trong {int(res.duration_sec)}s. "
            f"Các mục đã bấm: {', '.join(res.visited_labels[:5]) or 'khám phá giao diện chính'}. "
            f"Lỗi crash phát hiện: {'Có' if res.crashes else 'Không'}. "
            "Hãy viết 1 nhận xét ngắn gọn (2-3 câu, tối đa 240 ký tự), tự nhiên như người thật, "
            "nêu đúng chi tiết trong ảnh chụp màn hình và góp ý nhẹ nhàng nếu có. "
            + (f"Kết bằng lời mời test chéo lịch sự: '{invite}'." if invite else "")
        )
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": prompt},
                        {"inline_data": {"mime_type": "image/png", "data": b64}},
                    ]
                }
            ]
        }
        try:
            resp = requests.post(url, json=payload, timeout=20)
            if resp.status_code == 200:
                data = resp.json()
                txt = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                if txt:
                    return txt[:950]
        except Exception:
            pass
        return None

    def generate(self, res: CrawlResult) -> str:
        api_key = (self.report_cfg.get("gemini_api_key") or "").strip()
        if api_key:
            ai_txt = self._gemini_qa_report(res, api_key)
            if ai_txt:
                return ai_txt
        return self._offline_qa_report(res)
