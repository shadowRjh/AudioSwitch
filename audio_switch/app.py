"""装配层：把音频核心、全局热键、系统托盘、主窗口、屏幕提示串起来。

线程模型
--------
- **GUI 主线程**：只跑 tkinter（MainWindow、设置窗口、toast、after 轮询队列）。
- **工作线程 AudioWorker**：所有 COM 调用（枚举、切换、音量）都在这里，避免卡界面；
  结果与提示通过 ``queue.Queue`` 投回 GUI 线程。
- **热键线程 HotkeyManager**：只把 action 名塞进队列，自己不碰 COM 和 tkinter。
- **托盘线程 TrayIcon**：只跑 Win32 消息循环，点击/菜单只回调 action 名，同样不碰 COM 和 tkinter。

单实例
------
用命名互斥体保证只跑一份；再次双击桌面快捷方式时，第二个进程唤起已有窗口后立即退出。
"""

from __future__ import annotations

import ctypes
import logging
import os
import queue
import sys
import threading
import time
import tkinter as tk
import traceback
from ctypes import wintypes
from pathlib import Path

from . import APP_NAME, APP_TITLE, __version__
from . import autostart
from . import config as config_mod
from . import core_audio, gui, hotkeys, settings_dialog, toast, tray

LOG_FILENAME = "audioswitch.log"
MUTEX_NAME = "Local\\AudioSwitch.SingleInstance"
SHOW_EVENT_NAME = "Local\\AudioSwitch.ShowWindow"
ERROR_ALREADY_EXISTS = 183
WAIT_OBJECT_0 = 0x0
EVENT_MODIFY_STATE = 0x0002
ICON_PATH = Path(__file__).resolve().parent.parent / "assets" / "audioswitch.ico"


# --------------------------------------------------------------------------- 日志


def setup_logging() -> Path:
    """日志写到 %APPDATA%\\AudioSwitch\\audioswitch.log（用 pythonw 启动时没有控制台）。"""
    log_dir = config_mod.config_dir()
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        log_dir = Path.home()
    log_path = log_dir / LOG_FILENAME
    handlers: list[logging.Handler] = []
    try:  # 目录不可写（权限、只读用户配置、便携运行）时不能因此启动失败
        handlers.append(logging.FileHandler(log_path, encoding="utf-8"))
    except Exception:
        log_path = Path(os.devnull)
    if sys.stderr is not None:
        try:
            handlers.append(logging.StreamHandler())
        except Exception:
            pass
    if not handlers:
        handlers.append(logging.NullHandler())
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    return log_path


log = logging.getLogger("audioswitch")


# --------------------------------------------------------------------- 单实例控制


class SingleInstance:
    """命名互斥体 + 命名事件：第二份进程只负责把现有窗口唤到前台。"""

    def __init__(self) -> None:
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.CreateMutexW.restype = wintypes.HANDLE
        self._kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        self._kernel32.CreateEventW.restype = wintypes.HANDLE
        self._kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        self._kernel32.OpenEventW.restype = wintypes.HANDLE
        self._kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        self._kernel32.SetEvent.argtypes = [wintypes.HANDLE]
        self._kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]

        self._mutex = self._kernel32.CreateMutexW(None, False, MUTEX_NAME)
        self.is_primary = ctypes.get_last_error() != ERROR_ALREADY_EXISTS
        self._event = None
        if self.is_primary:
            self._event = self._kernel32.CreateEventW(None, False, False, SHOW_EVENT_NAME)
        self._stop = threading.Event()

    def signal_primary(self) -> bool:
        """（第二份进程）通知已存在的实例把窗口显示出来。"""
        handle = self._kernel32.OpenEventW(EVENT_MODIFY_STATE, False, SHOW_EVENT_NAME)
        if not handle:
            return False
        try:
            return bool(self._kernel32.SetEvent(handle))
        finally:
            self._kernel32.CloseHandle(handle)

    def start_watch(self, on_show) -> None:
        """（主实例）后台等待唤出事件。"""
        if not self._event:
            return

        def _wait() -> None:
            while not self._stop.is_set():
                rc = self._kernel32.WaitForSingleObject(self._event, 250)
                if rc == WAIT_OBJECT_0:
                    try:
                        on_show()
                    except Exception:
                        log.exception("唤出窗口失败")

        threading.Thread(target=_wait, name="show-watch", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        for handle in (self._mutex, self._event):
            if handle:
                try:
                    self._kernel32.CloseHandle(handle)
                except Exception:
                    pass


# ---------------------------------------------------------------------- 工作线程


def _signature(outputs, inputs) -> tuple:
    """设备快照指纹：只有真的变化（插拔/默认切换/改名）才推送界面刷新。"""
    return tuple(
        (d.id, d.name, d.iface, d.is_default, d.index)
        for d in list(outputs) + list(inputs)
    )


class AudioWorker(threading.Thread):
    """单线程串行执行 COM 操作：定时枚举、读音量、执行切换命令。"""

    def __init__(self, out: "queue.Queue", poll_interval_s: float, volumes_enabled: bool = True) -> None:
        super().__init__(name="audio-worker", daemon=True)
        self._out = out
        self._cmds: "queue.Queue" = queue.Queue()
        # 注意：不能命名为 _stop，会覆盖 threading.Thread._stop() 导致 is_alive()/join() 崩溃
        self._stop_evt = threading.Event()
        self.poll_interval_s = poll_interval_s
        self.volumes_enabled = volumes_enabled
        self.outputs: list = []
        self.inputs: list = []
        self.volumes: dict[str, float | None] = {"output": None, "input": None}
        self.last_sig: tuple | None = None
        self._lock = threading.Lock()
        self._error_at = 0.0

    # -- 对外 -----------------------------------------------------------
    def submit(self, fn) -> None:
        """把需要在 COM 线程执行的可调用对象排进队列。"""
        self._cmds.put(fn)

    def request_scan(self) -> None:
        """请求立刻重新枚举一次（线程安全）。"""
        self.submit(lambda: self.scan(force=True))

    def stop(self) -> None:
        self._stop_evt.set()

    def topology(self):
        with self._lock:
            return list(self.outputs), list(self.inputs)

    def volume_levels(self) -> dict[str, float | None]:
        with self._lock:
            return dict(self.volumes)

    # -- 内部 -----------------------------------------------------------
    def _emit(self, kind: str, payload) -> None:
        self._out.put((kind, payload))

    def _report_error(self, exc: BaseException) -> None:
        now = time.monotonic()
        if now - self._error_at > 5.0:  # 同一条错误 5 秒内不刷屏
            self._error_at = now
            self._emit("error", str(exc) or exc.__class__.__name__)
        log.warning("音频操作失败: %s", exc)

    def scan(self, force: bool = False) -> None:
        """枚举设备（+ 音量），有变化（或 force）时推给界面。"""
        try:
            outputs, inputs = core_audio.list_topology()
        except Exception as exc:  # noqa: BLE001 - 全部转成界面提示
            self._report_error(exc)
            return
        sig = _signature(outputs, inputs)
        with self._lock:
            self.outputs, self.inputs = outputs, inputs
        if force or sig != self.last_sig:
            self.last_sig = sig
            self._emit("snapshot", (outputs, inputs))
        self.scan_volumes(force=force)

    def scan_volumes(self, force: bool = False) -> None:
        """读取两类设备当前默认设备的音量并推给界面。"""
        if not self.volumes_enabled:
            return
        levels: dict[str, float | None] = {}
        for kind in ("output", "input"):
            try:
                levels[kind] = core_audio.get_volume(kind)
            except Exception:  # 音量拿不到不算错误，界面显示 "—"
                levels[kind] = None
        changed = force or levels != self.volumes
        with self._lock:
            self.volumes = levels
        if changed:
            self._emit("volumes", levels)

    def run(self) -> None:
        next_poll = 0.0
        while not self._stop_evt.is_set():
            did_work = False
            while True:
                try:
                    fn = self._cmds.get_nowait()
                except queue.Empty:
                    break
                did_work = True
                try:
                    fn()
                except Exception as exc:  # noqa: BLE001
                    self._report_error(exc)
            now = time.monotonic()
            if did_work or now >= next_poll:
                self.scan(force=did_work)
                next_poll = time.monotonic() + self.poll_interval_s
            self._stop_evt.wait(0.05)


# --------------------------------------------------------------------------- App


class App:
    """满足 gui.GuiController / settings_dialog controller 协议（见 docs/CONTRACT-v2.md）。"""

    def __init__(self, single: SingleInstance, log_path: Path) -> None:
        self.single = single
        self.log_path = log_path
        self.config = config_mod.load_config()
        self.queue: "queue.Queue" = queue.Queue()
        volumes_enabled = bool((self.config.get("volume") or {}).get("enabled", True))
        self.worker = AudioWorker(
            self.queue, self.config.get("poll_interval_ms", 1200) / 1000.0, volumes_enabled
        )
        self.win = gui.MainWindow(self, self.config)
        self._apply_window_icon()
        self.hotkeys: hotkeys.HotkeyManager | None = None
        self.tray: tray.TrayIcon | None = None
        self._settings: settings_dialog.HotkeySettingsDialog | None = None
        self._closing = False
        self._autostart_cache = False

        self.win.set_hotkey_help(self.config.get("hotkeys", {}))
        self.win.set_status("正在检测音频设备…")
        self.win.protocol("WM_DELETE_WINDOW", self.hide_window)

        self.worker.start()
        self.worker.request_scan()
        self._start_hotkeys()
        self._start_tray()
        self.single.start_watch(lambda: self.queue.put(("show", None)))
        self.win.after(120, self._drain)

    # -- 热键 -----------------------------------------------------------
    def _apply_window_icon(self) -> None:
        """让标题栏 / 任务栏 / Alt+Tab 也用应用图标（default= 会作用于所有 Toplevel）。"""
        if not ICON_PATH.is_file():
            return
        try:
            self.win.iconbitmap(default=str(ICON_PATH))
            log.debug("窗口图标已设置: %s", ICON_PATH)
        except tk.TclError:
            log.warning("设置窗口图标失败", exc_info=True)

    def _start_hotkeys(self) -> None:
        bindings = config_mod.bindings_for_hotkeys(self.config)
        self.hotkeys = hotkeys.HotkeyManager(bindings, self._on_action)
        failures = self.hotkeys.start()
        if failures:
            log.warning("热键注册失败: %s", "; ".join(failures))
            self.win.set_status("部分热键注册失败： " + "; ".join(failures))
            if len(failures) == len(bindings):
                self.win.notify_error("所有全局热键都被占用，仍可在界面上点击切换设备。")

    def _start_tray(self) -> None:
        if not bool((self.config.get("tray") or {}).get("enabled", True)):
            log.info("配置里关闭了托盘图标")
            return
        try:
            self.tray = tray.TrayIcon(self._on_action, tooltip=APP_NAME, icon_path=ICON_PATH)
            failures = self.tray.start()
        except Exception as exc:  # 托盘不可用不能阻止主程序运行
            log.exception("托盘初始化失败")
            failures = [str(exc)]
        if failures:
            log.warning("托盘不可用: %s", "; ".join(failures))
        self._sync_tray()

    def _sync_tray(self) -> None:
        """把最新设备/自启状态推给托盘菜单（GUI 线程调用）。"""
        if not self.tray:
            return
        try:
            outputs, inputs = self.worker.topology()
            devices = [
                tray.MenuDevice(
                    id=dev.id, name=dev.name, kind=dev.kind, is_default=dev.is_default, index=dev.index
                )
                for dev in list(outputs) + list(inputs)
            ]
            cfg_hotkeys = self.config.get("hotkeys") or {}
            hints = {}
            for action in ("cycle_output", "cycle_input"):
                spec = cfg_hotkeys.get(action)
                if spec:
                    try:
                        hints[action] = hotkeys.format_spec(spec)
                    except Exception:
                        pass
            self.tray.set_menu(devices, self._current_autostart(), hints)
            current_out = next((d.name for d in outputs if d.is_default), "无")
            current_in = next((d.name for d in inputs if d.is_default), "无")
            self.tray.set_tooltip(f"输出：{current_out}\n输入：{current_in}")
        except Exception:
            log.exception("更新托盘菜单失败")

    # -- 动作分发（热键线程 / 托盘线程调用，只投队列）----------------------
    def _on_action(self, action: str) -> None:
        if action == "quit":
            self.queue.put(("quit", None))
        elif action == "toggle_show":
            self.queue.put(("toggle", None))
        elif action == "settings":
            self.queue.put(("settings", None))
        elif action == "autostart_toggle":
            self.queue.put(("autostart", None))
        elif action.startswith("switch:"):
            parts = action.split(":", 2)
            if len(parts) == 3:
                self.worker.submit(lambda k=parts[1], i=parts[2]: self._do_switch_by_id(k, i))
            else:
                log.warning("非法的托盘切换动作: %s", action)
        elif action in ("cycle_output", "cycle_input"):
            kind = "output" if action.endswith("output") else "input"
            self.worker.submit(lambda k=kind: self._do_cycle(k))
        elif action.startswith("output_") or action.startswith("input_"):
            kind, _, number = action.rpartition("_")
            kind = "output" if kind == "output" else "input"
            self.worker.submit(lambda k=kind, n=number: self._do_switch_by_index(k, n))
        else:
            log.warning("未知动作: %s", action)

    # -- 工作线程里执行的动作 --------------------------------------------
    def _device_by_index(self, kind: str, number: str):
        outputs, inputs = self.worker.topology()
        devices = outputs if kind == "output" else inputs
        try:
            idx = int(number)
        except ValueError:
            return None
        return next((dev for dev in devices if dev.index == idx), None)

    def _do_switch_by_index(self, kind: str, number: str) -> None:
        dev = self._device_by_index(kind, number)
        if dev is None:
            self._emit_info(kind, f"没有第 {number} 个设备")
            return
        self._switch_now(kind, dev)

    def _do_switch_by_id(self, kind: str, device_id: str) -> None:
        outputs, inputs = self.worker.topology()
        devices = outputs if kind == "output" else inputs
        dev = next((d for d in devices if d.id == device_id), None)
        if dev is None:
            self._emit_info(kind, "设备已消失，正在刷新列表")
            return
        self._switch_now(kind, dev)

    def _do_cycle(self, kind: str) -> None:
        outputs, inputs = self.worker.topology()
        devices = outputs if kind == "output" else inputs
        if not devices:
            self._emit_info(kind, "未检测到设备")
            return
        current = next((i for i, d in enumerate(devices) if d.is_default), -1)
        nxt = devices[(current + 1) % len(devices)]
        self._switch_now(kind, nxt)

    def _switch_now(self, kind: str, dev) -> None:
        core_audio.set_default(kind, dev.id)  # 失败由 worker.run 统一捕获并提示
        label = "输出设备" if kind == "output" else "输入设备"
        self.queue.put(("toast", (f"{label} → {dev.name}", dev.iface)))
        log.info("已切换 %s -> %s", label, dev.name)

    def _do_set_volume(self, kind: str, value: float) -> None:
        core_audio.set_volume(kind, value)
        self.worker.scan_volumes(force=True)

    def _emit_info(self, kind: str, text: str) -> None:
        label = "输出" if kind == "output" else "输入"
        self.queue.put(("toast", (f"{label}：{text}", "")))

    # -- GuiController / settings controller 协议 ------------------------
    def switch_device(self, kind: str, device_id: str) -> None:
        self.worker.submit(lambda: self._do_switch_by_id(kind, device_id))

    def cycle(self, kind: str) -> None:
        self.worker.submit(lambda: self._do_cycle(kind))

    def set_volume(self, kind: str, value: float) -> None:
        self.worker.submit(lambda: self._do_set_volume(kind, value))

    def hide_window(self) -> None:
        try:
            self.win.withdraw()
        except tk.TclError:
            pass

    def reload_devices(self) -> None:
        self.worker.request_scan()

    def open_settings(self) -> None:
        """打开（或唤出）热键/自启设置窗口（GUI 线程调用）。"""
        dialog = self._settings
        if dialog is not None:
            try:
                if dialog.winfo_exists():
                    dialog.deiconify()
                    dialog.lift()
                    return
            except tk.TclError:
                pass
        self._settings = settings_dialog.HotkeySettingsDialog(self.win, self, self.config)

    def apply_hotkeys(self, bindings: dict[str, str]) -> list[str]:
        """应用新的热键绑定；失败时保持旧绑定并返回失败说明。"""
        normalized = {
            str(action): str(spec).strip().lower()
            for action, spec in (bindings or {}).items()
            if isinstance(spec, str) and spec.strip()
        }
        if not normalized:
            return ["没有可用的热键绑定"]
        new_manager = hotkeys.HotkeyManager(normalized, self._on_action)
        failures = new_manager.start()
        if failures:
            new_manager.stop()
            return failures
        old = self.hotkeys
        self.hotkeys = new_manager
        if old is not None:
            try:
                old.stop()
            except Exception:
                log.exception("停用旧热键失败")
        merged = dict(config_mod.DEFAULT_BINDINGS)
        merged.update(normalized)
        self.config["hotkeys"] = merged
        if not config_mod.save_config(self.config):
            log.warning("热键配置保存失败")
        self.win.set_hotkey_help(merged)
        self._sync_tray()
        log.info("热键已更新（%d 项）", len(normalized))
        return []

    def _current_autostart(self) -> bool:
        try:
            self._autostart_cache = autostart.is_enabled()
        except Exception:
            log.exception("读取开机自启状态失败")
        return self._autostart_cache

    def get_autostart(self) -> bool:
        return self._current_autostart()

    def set_autostart(self, enabled: bool) -> list[str]:
        try:
            autostart.set_enabled(bool(enabled))
        except Exception as exc:  # noqa: BLE001 - 返回给界面展示
            log.warning("设置开机自启失败: %s", exc)
            return [str(exc)]
        self._autostart_cache = bool(enabled)
        self._sync_tray()
        return []

    def quit_app(self) -> None:
        if self._closing:
            return
        self._closing = True
        log.info("退出应用")
        try:
            self._save_geometry()
            config_mod.save_config(self.config)
        except Exception:
            log.exception("保存配置失败")
        for name, closer in (
            ("托盘", lambda: self.tray.stop() if self.tray else None),
            ("热键", lambda: self.hotkeys.stop() if self.hotkeys else None),
        ):
            try:
                closer()
            except Exception:
                log.exception("停止%s失败", name)
        self.worker.stop()
        self.single.stop()
        try:
            self.win.destroy()
        except tk.TclError:
            pass

    # -- GUI 线程：消费队列 ---------------------------------------------
    def _save_geometry(self) -> None:
        try:
            geo = self.win.geometry()
            self.config.setdefault("window", {})["geometry"] = geo
        except tk.TclError:
            pass

    def _drain(self) -> None:
        if self._closing:
            return
        while True:
            try:
                kind, payload = self.queue.get_nowait()
            except queue.Empty:
                break
            try:
                if kind == "snapshot":
                    outputs, inputs = payload
                    self.win.refresh(outputs, inputs)
                    self.win.set_status(f"已连接 {len(outputs)} 个输出设备 · {len(inputs)} 个输入设备")
                    self._sync_tray()
                elif kind == "volumes":
                    for dev_kind, level in (payload or {}).items():
                        self.win.set_volume_level(dev_kind, level)
                elif kind == "toast":
                    text, detail = payload
                    toast.show(self.win, text, detail, ms=self.config.get("toast_ms", 1600))
                elif kind == "error":
                    self.win.notify_error(payload)
                elif kind == "settings":
                    self.open_settings()
                elif kind == "autostart":
                    self._toggle_autostart()
                elif kind == "toggle":
                    self.win.toggle_show()
                elif kind == "show":
                    self.win.toggle_show(force_show=True)
                elif kind == "quit":
                    self.quit_app()
                    return
            except Exception:
                log.exception("处理界面事件失败: %s", kind)
        try:
            self.win.after(120, self._drain)
        except tk.TclError:
            pass

    def _toggle_autostart(self) -> None:
        enabled = self.get_autostart()
        failures = self.set_autostart(not enabled)
        if failures:
            self.win.notify_error("设置开机自启失败：" + "; ".join(failures))
            return
        if enabled:
            toast.show(self.win, "已关闭开机自启", "")
        else:
            toast.show(self.win, "已开启开机自启", autostart.target_command())

    def run(self) -> None:
        log.info("启动 %s %s（python %s）", APP_TITLE, __version__, sys.version.split()[0])
        self.win.mainloop()


# --------------------------------------------------------------------------- 入口


def _show_fatal(message: str) -> None:
    """pythonw 没有控制台，出错时弹窗告知用户并写日志。"""
    try:
        import tkinter.messagebox as mb

        root = tk.Tk()
        root.withdraw()
        mb.showerror(APP_TITLE, message)
        root.destroy()
    except Exception:
        pass


def main() -> int:
    log_path = setup_logging()
    log.info("=" * 60)
    single = SingleInstance()
    if not single.is_primary:
        log.info("已有实例在运行，唤起它的窗口后退出")
        single.signal_primary()
        return 0
    app = None
    try:
        app = App(single, log_path)
        app.run()
        return 0
    except Exception:
        detail = traceback.format_exc()
        log.error("未捕获异常:\n%s", detail)
        _show_fatal(f"{APP_NAME} 启动失败：\n\n{detail.strip().splitlines()[-1]}\n\n详细日志：{log_path}")
        return 1
    finally:
        if app is not None:
            try:
                app.quit_app()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
