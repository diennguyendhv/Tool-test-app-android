"""Chạy một chạm: cắm điện thoại -> tự test đủ mục tiêu (mặc định 50 app) rồi tự dừng.

Cách dùng:
    python launcher.py            # chạy tự động tới khi đủ daily_target trong config.yaml
    python launcher.py --target 30
    python launcher.py --check    # chỉ kiểm tra kết nối điện thoại, không chạy test
"""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
os.chdir(BASE_DIR)

import adbutils  # noqa: E402

from db import TestDatabase  # noqa: E402
from device import DeviceController  # noqa: E402
from orchestrator import PAUSE_FLAG, STOP_FLAG, TestCheoOrchestrator  # noqa: E402
from run import load_config, setup_logging  # noqa: E402
from app_paths import data_dir, ensure_data_dirs  # noqa: E402

MAX_PASSES = 4          # số lượt quét lại tab "Hôm nay" nếu lượt trước chưa đủ mục tiêu
MAX_NO_PROGRESS = 2     # dừng nếu liên tiếp N lượt không nộp thêm được app nào
HOST_PKG = "com.dmtrinc.testcheo12"


def say(msg: str) -> None:
    logging.info(msg)


def popup(title: str, text: str) -> None:
    """Hiện hộp thoại Windows khi xong (không lỗi nếu không có GUI)."""
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x40 | 0x40000)
    except Exception:
        pass


def start_adb_server() -> None:
    try:
        bundled_or_configured_adb = adbutils.adb_path()
    except Exception:
        bundled_or_configured_adb = None
    for exe in (bundled_or_configured_adb, "adb"):
        if not exe:
            continue
        try:
            result = subprocess.run([exe, "start-server"], capture_output=True, timeout=30)
            if result.returncode == 0:
                return
        except Exception:
            continue


def wait_for_device(preferred: str, timeout_sec: int | None = None) -> str:
    """Chờ tới khi có điện thoại đã cho phép gỡ lỗi USB. Trả về serial."""
    start = time.monotonic()
    warned_unauth = False
    warned_none = False
    while True:
        try:
            infos = adbutils.adb.list()
        except Exception:
            start_adb_server()
            infos = []
        online = [i.serial for i in infos if i.state == "device"]
        unauth = [i.serial for i in infos if i.state == "unauthorized"]
        if preferred in online:
            return preferred
        if online:
            say(f"Không thấy máy {preferred}, dùng máy đang cắm: {online[0]}")
            return online[0]
        if unauth and not warned_unauth:
            say("Điện thoại chưa cho phép gỡ lỗi USB -> mở khóa máy và bấm 'Cho phép' trên popup.")
            warned_unauth = True
        elif not infos and not warned_none:
            say("Đang chờ cắm điện thoại qua cáp USB (bật Gỡ lỗi USB trong Tùy chọn nhà phát triển)...")
            warned_none = True
        if timeout_sec is not None and time.monotonic() - start > timeout_sec:
            raise TimeoutError("Không tìm thấy điện thoại.")
        time.sleep(3)


def battery_level(dev: DeviceController) -> int | None:
    try:
        out = dev.adb.shell("dumpsys battery | grep level")
        for line in out.splitlines():
            if line.strip().startswith("level:"):
                return int(line.split(":")[1].strip())
    except Exception:
        pass
    return None


def reset_host_app(dev: DeviceController) -> None:
    """Đưa app Test chéo về đầu tab Hôm nay trước mỗi lượt quét."""
    try:
        dev.adb.shell(f"am force-stop {HOST_PKG}")
        time.sleep(1.0)
    except Exception:
        pass


def today_summary(db: TestDatabase) -> list[tuple[str, str]]:
    rows = db._conn.execute(
        "SELECT DISTINCT t.package_name, COALESCE(a.app_name, t.package_name) "
        "FROM test_sessions t LEFT JOIN apps a ON t.package_name = a.package_name "
        "WHERE t.test_date = ? AND t.submitted = 1 ORDER BY t.id",
        (date.today().isoformat(),),
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def run_check(cfg: dict) -> int:
    start_adb_server()
    serial = wait_for_device(cfg["device"]["serial"], timeout_sec=60)
    dev = DeviceController(serial)
    db = TestDatabase()
    say(f"OK: đã kết nối điện thoại {serial} ({dev.width}x{dev.height})")
    say(f"Màn hình đang khóa: {'CÓ - hãy mở khóa' if dev.is_locked() else 'không'}")
    lvl = battery_level(dev)
    say(f"Pin: {lvl}%" if lvl is not None else "Pin: không đọc được")
    say(f"Đã nộp hôm nay: {db.count_submitted_today()}/{cfg['session']['daily_target']} app")
    db.close()
    return 0


def run_auto(cfg: dict, target: int, dry_run: bool | None = None) -> int:
    for flag in (STOP_FLAG, PAUSE_FLAG):
        if flag.exists():
            flag.unlink()

    start_adb_server()
    db = TestDatabase()
    preferred = cfg["device"]["serial"]
    no_progress = 0
    dev: DeviceController | None = None
    say(f"=== BẮT ĐẦU CHẠY TỰ ĐỘNG — mục tiêu {target} app hôm nay ({date.today().isoformat()}) ===")
    say("Muốn dừng giữa chừng: bấm đúp 'DUNG_TOOL.bat' (hoặc đóng cửa sổ này).")

    try:
        for pass_no in range(1, MAX_PASSES + 1):
            done_before = db.count_submitted_today()
            if done_before >= target:
                break
            if STOP_FLAG.exists():
                say("Đã nhận lệnh dừng.")
                break

            serial = wait_for_device(preferred)
            try:
                dev = DeviceController(serial)
                if pass_no == 1:
                    lvl = battery_level(dev)
                    if lvl is not None and lvl < 15:
                        say(f"CẢNH BÁO: pin còn {lvl}% — nên cắm sạc để chạy đủ {target} app.")
                reset_host_app(dev)
                say(f"--- Lượt quét {pass_no}/{MAX_PASSES} (đã nộp {done_before}/{target}) ---")
                orch = TestCheoOrchestrator(cfg, db, dev)
                orch.run_daily_loop(target=target, dry_run=dry_run)
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # mất kết nối USB, app treo...
                say(f"Lỗi trong lượt {pass_no}: {exc!r} — chờ kết nối lại rồi thử tiếp...")
                time.sleep(10)

            done_after = db.count_submitted_today()
            if done_after >= target:
                break
            if STOP_FLAG.exists():
                say("Đã nhận lệnh dừng.")
                break
            if done_after <= done_before:
                no_progress += 1
                if no_progress >= MAX_NO_PROGRESS:
                    say("Không còn app nào test được trên tab Hôm nay — dừng.")
                    break
            else:
                no_progress = 0
    except KeyboardInterrupt:
        say("Dừng bởi người dùng.")
    finally:
        if dev is not None:
            try:
                dev.stay_awake(False)
            except Exception:
                pass

    apps = today_summary(db)
    total = len(apps)
    db.close()
    say(f"=== KẾT THÚC: đã nộp {total}/{target} app hôm nay ===")
    for i, (pkg, name) in enumerate(apps, 1):
        say(f"  {i:>2}. {name} ({pkg})")

    if total >= target:
        popup("Test chéo 12 tester", f"Xong! Đã nộp đủ {total}/{target} app hôm nay.\nCó thể rút cáp điện thoại.")
    else:
        popup(
            "Test chéo 12 tester",
            f"Đã dừng: nộp được {total}/{target} app hôm nay.\nXem chi tiết trong {data_dir()}\\run.log",
        )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Chạy một chạm tool test chéo")
    parser.add_argument("--target", type=int, default=None, help="Số app mục tiêu (mặc định theo config.yaml)")
    parser.add_argument("--check", action="store_true", help="Chỉ kiểm tra kết nối, không chạy test")
    args = parser.parse_args()

    setup_logging()
    ensure_data_dirs()
    cfg = load_config()
    if args.check:
        sys.exit(run_check(cfg))
    target = args.target or int(cfg["session"]["daily_target"])
    sys.exit(run_auto(cfg, target))


if __name__ == "__main__":
    main()
