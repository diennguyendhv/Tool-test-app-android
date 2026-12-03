"""Simple one-click Windows interface for the TestCheo12 runner."""

from __future__ import annotations

import logging
import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from app_paths import app_dir
from launcher import run_auto, run_check, start_adb_server, wait_for_device
from run import load_config, setup_logging


class QueueHandler(logging.Handler):
    def __init__(self, output: queue.Queue[str]) -> None:
        super().__init__()
        self.output = output

    def emit(self, record: logging.LogRecord) -> None:
        self.output.put(self.format(record))


class ToolApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Test chéo 12 tester")
        self.root.geometry("680x510")
        self.root.minsize(560, 400)
        self.messages: queue.Queue[str] = queue.Queue()
        self.worker: threading.Thread | None = None

        frame = ttk.Frame(root, padding=18)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Tool tự động test chéo", font=("Segoe UI", 17, "bold")).pack(anchor="w")
        ttk.Label(frame, text="Cắm điện thoại, mở khóa và chấp nhận USB debugging nếu được hỏi.").pack(anchor="w", pady=(5, 14))

        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=(0, 10))
        ttk.Label(controls, text="Mục tiêu hôm nay:").pack(side="left")
        self.target = tk.StringVar(value="50")
        ttk.Spinbox(controls, from_=1, to=500, width=7, textvariable=self.target).pack(side="left", padx=(7, 14))
        self.dry_run = tk.BooleanVar(value=False)
        ttk.Checkbutton(controls, text="Chạy thử (không gửi báo cáo)", variable=self.dry_run).pack(side="left")

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(0, 10))
        self.start_btn = ttk.Button(buttons, text="Kiểm tra và chạy", command=self.start)
        self.start_btn.pack(side="left")
        self.pause_btn = ttk.Button(buttons, text="Tạm dừng", command=self.pause, state="disabled")
        self.pause_btn.pack(side="left", padx=8)
        self.stop_btn = ttk.Button(buttons, text="Dừng an toàn", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left")
        self.status = tk.StringVar(value="Sẵn sàng")
        ttk.Label(frame, textvariable=self.status).pack(anchor="w", pady=(2, 6))
        self.log = tk.Text(frame, height=18, wrap="word", state="disabled", font=("Consolas", 9))
        self.log.pack(fill="both", expand=True)
        ttk.Label(frame, text=f"Dữ liệu và log lưu tại: %LOCALAPPDATA%\\TestCheo12  |  {app_dir()}", wraplength=630).pack(anchor="w", pady=(8, 0))
        self.root.after(200, self.poll)

    def write(self, line: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def start(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        try:
            target = int(self.target.get())
            if target < 1:
                raise ValueError
        except ValueError:
            messagebox.showerror("Mục tiêu không hợp lệ", "Nhập số app từ 1 trở lên.")
            return
        from orchestrator import PAUSE_FLAG, STOP_FLAG

        PAUSE_FLAG.unlink(missing_ok=True)
        STOP_FLAG.unlink(missing_ok=True)
        self.start_btn.configure(state="disabled")
        self.pause_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.status.set("Đang kiểm tra ADB và điện thoại...")
        self.worker = threading.Thread(target=self.work, args=(target, self.dry_run.get()), daemon=True)
        self.worker.start()

    def work(self, target: int, dry_run: bool) -> None:
        try:
            setup_logging()
            handler = QueueHandler(self.messages)
            handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
            logging.getLogger().addHandler(handler)
            config_path = app_dir() / "config.yaml"
            if not config_path.exists():
                config_path = app_dir() / "config.template.yaml"
            if not config_path.exists():
                raise FileNotFoundError(f"Không tìm thấy cấu hình: {config_path}")
            cfg = load_config()
            start_adb_server()
            serial = wait_for_device(cfg["device"]["serial"], timeout_sec=60)
            cfg["device"]["serial"] = serial
            self.messages.put(f"Đã kết nối điện thoại {serial}. Đang bắt đầu.")
            from orchestrator import STOP_FLAG

            if STOP_FLAG.exists():
                self.messages.put("Đã hủy trước khi bắt đầu.")
                return
            if dry_run:
                cfg["session"]["dry_run"] = True
            run_check(cfg)
            if STOP_FLAG.exists():
                self.messages.put("Đã hủy trước khi bắt đầu.")
                return
            self.messages.put("__READY__")
            run_auto(cfg, target, dry_run=dry_run or bool(cfg["session"].get("dry_run", False)))
            self.messages.put("Đã kết thúc lượt chạy.")
        except Exception as exc:
            self.messages.put(f"Lỗi: {exc}")
        finally:
            logging.getLogger().removeHandler(handler) if "handler" in locals() else None
            self.messages.put("__DONE__")

    def pause(self) -> None:
        from orchestrator import PAUSE_FLAG

        if PAUSE_FLAG.exists():
            PAUSE_FLAG.unlink()
            self.pause_btn.configure(text="Tạm dừng")
            self.status.set("Đã tiếp tục")
        else:
            PAUSE_FLAG.parent.mkdir(parents=True, exist_ok=True)
            PAUSE_FLAG.write_text("pause", encoding="utf-8")
            self.pause_btn.configure(text="Tiếp tục")
            self.status.set("Sẽ tạm dừng sau bước hiện tại")

    def stop(self) -> None:
        from orchestrator import PAUSE_FLAG, STOP_FLAG

        STOP_FLAG.parent.mkdir(parents=True, exist_ok=True)
        STOP_FLAG.write_text("stop", encoding="utf-8")
        PAUSE_FLAG.unlink(missing_ok=True)
        self.status.set("Đã yêu cầu dừng an toàn")

    def poll(self) -> None:
        while not self.messages.empty():
            line = self.messages.get_nowait()
            if line == "__READY__":
                self.pause_btn.configure(state="normal")
                self.status.set("Đang chạy")
                continue
            if line == "__DONE__":
                self.start_btn.configure(state="normal")
                self.pause_btn.configure(state="disabled", text="Tạm dừng")
                self.stop_btn.configure(state="disabled")
                self.status.set("Sẵn sàng")
            else:
                self.write(line)
                self.status.set(line[-100:])
        self.root.after(200, self.poll)


def main() -> None:
    root = tk.Tk()
    ToolApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
