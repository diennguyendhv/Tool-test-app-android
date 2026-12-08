"""CLI entrypoint with start / status / pause / resume / stop controls."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import yaml

from db import TestDatabase
from device import DeviceController
from orchestrator import PAUSE_FLAG, STATUS_FILE, STOP_FLAG, TestCheoOrchestrator
from app_paths import app_dir, data_dir, ensure_data_dirs


def load_config(path: str | None = None) -> dict:
    if path is None:
        local_config = app_dir() / "config.yaml"
        path = str(local_config if local_config.exists() else app_dir() / "config.template.yaml")
    with open(path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    cfg["screenshots"]["local_archive_dir"] = str(data_dir() / "screenshots")
    return cfg


def setup_logging() -> None:
    ensure_data_dirs()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.FileHandler(data_dir() / "run.log", encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


def cmd_status() -> None:
    db = TestDatabase()
    payload: dict = {}
    if STATUS_FILE.exists():
        try:
            payload = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
    payload.update(
        {
            "completed_today": db.count_submitted_today(),
            "summary_today": db.get_summary_today(),
            "apps_tested_today": db.get_sessions_today(),
            "paused": PAUSE_FLAG.exists(),
            "stop_flag": STOP_FLAG.exists(),
        }
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Tool tự động test chéo 12 Testers trên Pixel 7a")
    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="Bắt đầu chạy tự động test app")
    p_start.add_argument("--target", type=int, default=None, help="Số app mục tiêu hôm nay (mặc định theo config.yaml)")
    p_start.add_argument("--limit", type=int, default=None, help="Giới hạn số app chạy trong lần này")
    p_start.add_argument("--dry-run", action="store_true", help="Chạy thử đầy đủ nhưng KHÔNG bấm nút Gửi báo cáo")
    p_start.add_argument("--no-install", action="store_true", help="Chỉ test các app đã cài sẵn trên máy")

    sub.add_parser("status", help="Xem tiến độ & trạng thái trực tiếp")
    sub.add_parser("pause", help="Tạm dừng sau khi xong app hiện tại")
    sub.add_parser("resume", help="Tiếp tục chạy lại")
    sub.add_parser("stop", help="Dừng hẳn vòng lặp một cách an toàn")
    sub.add_parser("reset-skipped", help="Đặt lại trạng thái các app từng bị bỏ qua để thử lại")

    args = parser.parse_args()
    ensure_data_dirs()

    if args.command == "reset-skipped":
        db = TestDatabase()
        with db._conn:
            cur = db._conn.execute(
                "UPDATE apps SET status='active' WHERE status IN ('unavailable', 'login_blocked', 'removed_for_retention')"
            )
            print(f"Đã đặt lại {cur.rowcount} app về trạng thái active.")
        db.close()
        return

    if args.command == "status":
        cmd_status()
        return
    if args.command == "pause":
        PAUSE_FLAG.write_text("pause", encoding="utf-8")
        print("Đã đặt cờ PAUSE. Tool sẽ tạm dừng sau khi hoàn thành bước hiện tại.")
        return
    if args.command == "resume":
        if PAUSE_FLAG.exists():
            PAUSE_FLAG.unlink()
        print("Đã gỡ cờ PAUSE. Tool sẽ tiếp tục chạy.")
        return
    if args.command == "stop":
        STOP_FLAG.write_text("stop", encoding="utf-8")
        if PAUSE_FLAG.exists():
            PAUSE_FLAG.unlink()
        print("Đã gửi lệnh STOP an toàn.")
        return

    if args.command == "start":
        setup_logging()
        cfg = load_config()
        if args.no_install:
            cfg["session"]["auto_install_new"] = False

        db = TestDatabase()
        dev = DeviceController(cfg["device"]["serial"])
        orch = TestCheoOrchestrator(cfg, db, dev)
        try:
            orch.run_daily_loop(target=args.target, dry_run=args.dry_run, limit=args.limit)
        except KeyboardInterrupt:
            logging.info("Dừng bởi người dùng (Ctrl+C).")
        finally:
            db.close()


if __name__ == "__main__":
    main()
