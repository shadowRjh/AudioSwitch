"""生成文档用的界面截图：docs/images/main.png（主窗口）、docs/images/settings.png（设置窗口）。

用法：python tools/make_screenshots.py
说明：使用真实设备列表；配置/日志重定向到 tests/_appdata，不污染用户真实配置。
"""

from __future__ import annotations

import os
import sys
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

os.environ["APPDATA"] = str(ROOT / "tests" / "_appdata_shots")
(ROOT / "tests" / "_appdata_shots").mkdir(parents=True, exist_ok=True)
(ROOT / "docs" / "images").mkdir(parents=True, exist_ok=True)

from PIL import ImageGrab  # noqa: E402

from audio_switch import app as app_mod  # noqa: E402


def pump(application, seconds: float) -> None:
    end = time.time() + seconds
    while time.time() < end:
        try:
            application.win.update()
        except tk.TclError:
            break
        time.sleep(0.02)


def pump_until(application, predicate, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            application.win.update()
        except tk.TclError:
            break
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def capture(window, out: Path) -> None:
    window.update_idletasks()
    window.attributes("-topmost", True)
    window.lift()
    window.update()
    time.sleep(0.3)
    window.update()
    x, y = window.winfo_rootx(), window.winfo_rooty()
    w, h = window.winfo_width(), window.winfo_height()
    ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(out)
    window.attributes("-topmost", False)
    print(f"已保存 {out}  ({w}x{h}, {out.stat().st_size} 字节)")


def main() -> int:
    single = app_mod.SingleInstance()
    if not single.is_primary:
        print("已有 AudioSwitch 实例在运行，请先退出再截图")
        return 2
    application = None
    try:
        application = app_mod.App(single, app_mod.setup_logging())
        if not pump_until(
            application,
            lambda: bool(application.worker.outputs) and bool(application.worker.inputs),
            15.0,
        ):
            print("未能在 15 秒内枚举到设备")
            return 1
        pump(application, 1.0)
        capture(application.win, ROOT / "docs" / "images" / "main.png")

        application.open_settings()
        pump(application, 1.2)
        dialog = application._settings
        if dialog is None or not dialog.winfo_exists():
            print("设置窗口未打开")
            return 1
        pump(application, 0.6)
        capture(dialog, ROOT / "docs" / "images" / "settings.png")
        dialog.destroy()
        pump(application, 0.3)
        return 0
    finally:
        if application is not None:
            try:
                application.quit_app()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
