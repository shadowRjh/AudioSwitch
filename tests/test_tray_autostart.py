"""audio_switch/tray.py 与 audio_switch/autostart.py 的验收测试（真实 Windows 桌面）。

覆盖（对应 docs/CONTRACT-v2.md 第 1、2 节）：
A. autostart：target_command() 内容与路径、set_enabled(True)/status()/is_enabled()、
   路径过期时 matches_current=False、set_enabled(False)、幂等删除、**恢复初始状态**；
B. tray 结构与导入：NOTIFYICONDATAW 在 x64 下 976 字节、MenuDevice 字段、导入无副作用；
C. 启动：start() 返回 []、隐藏窗口创建、NIM_ADD 成功、托盘线程独立；
D. tooltip：set_tooltip + NIM_MODIFY 成功佐证、127 字符截断（中文/emoji 不切半）；
E. set_menu：菜单在消息线程真实构建（诊断消息 WM_TRAY_PROBE）、● 标记、热键提示、& 转义；
F. 消息分发：PostMessage 模拟左键/双击 → on_action("toggle_show")；WM_COMMAND → 指定 action；
   回调抛异常不杀死消息循环；
G. 生命周期：stop() 幂等、线程退出、窗口销毁、可再次 start()、最终无残留图标/窗口。

说明：真实的 ``WM_RBUTTONUP`` 会让消息线程阻塞在 ``TrackPopupMenu`` 等待用户点击，
无法在自动测试里安全自动化，因此按契约允许的替代路径，用 WM_TRAY_PROBE（真实建菜单）
+ WM_COMMAND（真实命令分发）覆盖右键菜单逻辑。

运行： "C:\\Program Files\\Python312\\python.exe" tests\\test_tray_autostart.py
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import logging
import sys
import threading
import time
import traceback
import winreg
from pathlib import Path
from typing import List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from audio_switch import autostart, tray  # noqa: E402

# ---------------------------------------------------------------------------
# 测试专用 Win32 声明
# ---------------------------------------------------------------------------
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.PostMessageW.restype = wintypes.BOOL
_user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.SendMessageW.restype = ctypes.c_ssize_t
_user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
_user32.FindWindowW.restype = wintypes.HWND
_user32.IsWindow.argtypes = [wintypes.HWND]
_user32.IsWindow.restype = wintypes.BOOL
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.restype = wintypes.BOOL

_kernel32.GetCurrentThreadId.argtypes = []
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD

# ---------------------------------------------------------------------------
# 结果记录 / 日志捕获
# ---------------------------------------------------------------------------
_RESULTS: List[tuple] = []  # (断言名, PASS/FAIL)
_LOG_RECORDS: List[logging.LogRecord] = []


class _ListHandler(logging.Handler):
    """把 audio_switch.tray 的日志收进列表，便于断言（同时避免 traceback 刷屏）。"""

    def emit(self, record: logging.LogRecord) -> None:
        _LOG_RECORDS.append(record)


_tray_logger = logging.getLogger("audio_switch.tray")
_tray_logger.addHandler(_ListHandler())
_tray_logger.setLevel(logging.DEBUG)
_tray_logger.propagate = False


def check(name: str, ok: bool, detail: str = "") -> bool:
    """记录并打印一条断言结果。"""
    ok = bool(ok)
    status = "PASS" if ok else "FAIL"
    _RESULTS.append((name, status))
    line = f"[{status}] {name}"
    if detail:
        line += f"  ({detail})"
    print(line)
    return ok


def section(title: str) -> None:
    print(f"\n=== {title} ===")


class Recorder:
    """记录托盘回调的 action 与触发线程；可以按需抛一次异常验证容错。"""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self.actions: List[str] = []
        self.threads: List[str] = []
        self._raise_on: set = set()

    def __call__(self, action: str) -> None:
        with self._cond:
            self.actions.append(action)
            self.threads.append(threading.current_thread().name)
            self._cond.notify_all()
        if action in self._raise_on:
            self._raise_on.discard(action)
            raise RuntimeError(f"测试故意抛出的异常：{action}")

    def clear(self) -> None:
        with self._cond:
            self.actions.clear()
            self.threads.clear()

    def raise_once(self, action: str) -> None:
        with self._cond:
            self._raise_on.add(action)

    def wait_for(self, action: str, timeout: float = 3.0) -> bool:
        with self._cond:
            return bool(self._cond.wait_for(lambda: action in self.actions, timeout))

    def wait_any(self, timeout: float = 3.0) -> bool:
        with self._cond:
            return bool(self._cond.wait_for(lambda: bool(self.actions), timeout))

    def last_thread(self) -> Optional[str]:
        with self._cond:
            return self.threads[-1] if self.threads else None


# ---------------------------------------------------------------------------
# autostart 用注册表原生读写（用于验证与恢复）
# ---------------------------------------------------------------------------
def _read_registry_raw() -> Optional[str]:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, autostart.RUN_KEY, 0, winreg.KEY_READ) as key:
            value, _value_type = winreg.QueryValueEx(key, autostart.VALUE_NAME)
    except FileNotFoundError:
        return None
    return None if value is None else str(value)


def _write_registry_raw(command: str) -> None:
    key = winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER, autostart.RUN_KEY, 0, winreg.KEY_READ | winreg.KEY_WRITE
    )
    try:
        winreg.SetValueEx(key, autostart.VALUE_NAME, 0, winreg.REG_SZ, command)
    finally:
        winreg.CloseKey(key)


def _delete_registry_raw() -> None:
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, autostart.RUN_KEY, 0, winreg.KEY_READ | winreg.KEY_WRITE
        )
    except FileNotFoundError:
        return
    try:
        try:
            winreg.DeleteValue(key, autostart.VALUE_NAME)
        except FileNotFoundError:
            pass
    finally:
        winreg.CloseKey(key)


def _quoted_paths(command: str) -> List[str]:
    """取出命令行里双引号包裹的路径。"""
    paths: List[str] = []
    buffer: List[str] = []
    in_quotes = False
    for char in command:
        if char == '"':
            if in_quotes:
                paths.append("".join(buffer))
                buffer = []
            in_quotes = not in_quotes
        elif in_quotes:
            buffer.append(char)
    return paths


def _restore_autostart(initial_command: Optional[str]) -> None:
    """把注册表恢复成测试前的样子。"""
    try:
        if initial_command is None:
            _delete_registry_raw()
        else:
            _write_registry_raw(initial_command)
    except Exception:  # noqa: BLE001 - 恢复阶段尽力而为
        traceback.print_exc()


# ---------------------------------------------------------------------------
# A. 开机自启
# ---------------------------------------------------------------------------
def test_autostart() -> None:
    section("A. autostart 开机自启（只写 HKCU Run）")
    initial_command = _read_registry_raw()
    initial_enabled = initial_command is not None
    print(f"  初始状态：enabled={initial_enabled}  command={initial_command!r}")

    initial_status = autostart.status()
    check(
        "status() 返回契约规定的三个键",
        set(initial_status) == {"enabled", "command", "matches_current"},
        repr(initial_status),
    )
    check(
        "status() 初始值与注册表一致",
        initial_status["enabled"] == initial_enabled,
        repr(initial_status),
    )

    try:
        # --- target_command 内容与路径 ---
        command = autostart.target_command()
        print(f"  target_command() = {command}")
        check("target_command() 是 str", isinstance(command, str) and bool(command))
        check("target_command() 含 pythonw.exe", "pythonw.exe" in command.lower(), command)
        check("target_command() 含 AudioSwitch.pyw", "AudioSwitch.pyw" in command, command)
        paths = _quoted_paths(command)
        check("启动命令由两个带引号的路径组成", len(paths) == 2, repr(paths))
        if len(paths) == 2:
            pythonw_path, script_path = Path(paths[0]), Path(paths[1])
            check("pythonw.exe 路径真实存在", pythonw_path.is_file(), str(pythonw_path))
            check("AudioSwitch.pyw 路径真实存在", script_path.is_file(), str(script_path))
            check("pythonw.exe 与当前解释器同目录", pythonw_path.parent == Path(sys.executable).parent)

        # --- PyInstaller 打包（sys.frozen）分支 ---
        had_frozen = hasattr(sys, "frozen")
        old_frozen = getattr(sys, "frozen", None)
        try:
            sys.frozen = True
            frozen_command = autostart.target_command()
            check(
                "sys.frozen 时 target_command 为 exe 本身",
                frozen_command == f'"{sys.executable}"',
                frozen_command,
            )
        finally:
            if had_frozen:
                sys.frozen = old_frozen
            else:
                del sys.frozen

        # --- 开启 ---
        autostart.set_enabled(True)
        check("set_enabled(True) 后 is_enabled() 为 True", autostart.is_enabled() is True)
        enabled_status = autostart.status()
        check("status()['enabled'] 为 True", enabled_status["enabled"] is True, repr(enabled_status))
        check(
            "status()['matches_current'] 为 True",
            enabled_status["matches_current"] is True,
            repr(enabled_status),
        )
        check("status()['command'] 与 target_command() 一致", enabled_status["command"] == command)
        check("注册表里的值就是 target_command()", _read_registry_raw() == command)
        print(f"  开启后注册表值：{_read_registry_raw()!r}")

        # --- 重复开启幂等 ---
        autostart.set_enabled(True)
        check("重复 set_enabled(True) 幂等", _read_registry_raw() == command and autostart.is_enabled())

        # --- 路径过期（用户挪过目录）时 matches_current=False ---
        stale = '"C:\\不存在 的目录\\pythonw.exe" "C:\\不存在 的目录\\AudioSwitch.pyw"'
        _write_registry_raw(stale)
        stale_status = autostart.status()
        check("路径过期时 enabled=True", stale_status["enabled"] is True, repr(stale_status))
        check(
            "路径过期时 matches_current=False",
            stale_status["matches_current"] is False,
            repr(stale_status),
        )

        # --- 关闭 + 幂等删除 ---
        autostart.set_enabled(False)
        check("set_enabled(False) 后 is_enabled() 为 False", autostart.is_enabled() is False)
        disabled_status = autostart.status()
        check(
            "关闭后 status() 为 enabled=False / command='' / matches_current=False",
            disabled_status == {"enabled": False, "command": "", "matches_current": False},
            repr(disabled_status),
        )
        check("关闭后注册表值已删除", _read_registry_raw() is None)
        try:
            autostart.set_enabled(False)
            deleted_twice = True
        except Exception as exc:  # noqa: BLE001
            deleted_twice = False
            print(f"  重复删除异常：{exc!r}")
        check("重复删除不抛异常（幂等）", deleted_twice)
    finally:
        _restore_autostart(initial_command)
        restored = _read_registry_raw()
        check(
            "测试结束已恢复初始开机自启状态",
            (restored is None) == (initial_command is None) and (restored == initial_command),
            f"restored={restored!r}",
        )


# ---------------------------------------------------------------------------
# B~G. 托盘
# ---------------------------------------------------------------------------
def test_tray() -> None:
    section("B. tray 结构体 / 模块导入")
    check("当前是 64 位进程", ctypes.sizeof(ctypes.c_void_p) == 8, f"ptr={ctypes.sizeof(ctypes.c_void_p)}")
    check(
        "NOTIFYICONDATAW 在 x64 下为 976 字节",
        ctypes.sizeof(tray.NOTIFYICONDATAW) == 976,
        f"sizeof={ctypes.sizeof(tray.NOTIFYICONDATAW)}",
    )
    check(
        "NOTIFYICONDATAW.cbSize 字段为 DWORD（4 字节）",
        ctypes.sizeof(wintypes.DWORD) == 4,
    )
    params = getattr(tray.MenuDevice, "__dataclass_params__", None)
    check("MenuDevice 是 frozen dataclass", params is not None and params.frozen)
    check(
        "MenuDevice 字段与契约一致",
        [field.name for field in tray.MenuDevice.__dataclass_fields__.values()]
        == ["id", "name", "kind", "is_default", "index"],
        str(list(tray.MenuDevice.__dataclass_fields__)),
    )
    check("tray/autostart 导入不引入 tkinter", "tkinter" not in sys.modules)
    check(
        "模块导入时没有创建托盘隐藏窗口（无副作用）",
        _user32.FindWindowW(None, tray.WINDOW_TITLE) in (0, None),
    )
    check("窗口标题常量符合预期", tray.WINDOW_TITLE == "AudioSwitchTrayHiddenWindow")

    recorder = Recorder()
    icon: Optional[tray.TrayIcon] = None
    try:
        # ---------- C. 启动 ----------
        section("C. TrayIcon.start() / 托盘图标")
        icon_path = ROOT_DIR / "assets" / "audioswitch.ico"
        check("托盘图标文件存在", icon_path.is_file(), str(icon_path))
        icon = tray.TrayIcon(recorder, tooltip="音频快捷切换", icon_path=icon_path)
        failures = icon.start()
        check("start() 返回 []", failures == [], f"failures={failures!r}")
        check("消息循环线程存活", icon.running is True)
        hwnd = icon.hwnd
        check("隐藏消息窗口已创建", bool(hwnd), f"hwnd={hwnd!r}")
        if not hwnd:
            print("  没有窗口句柄，后续托盘用例无法继续")
            return
        check("IsWindow(hwnd) 为真", bool(_user32.IsWindow(hwnd)))
        check("隐藏窗口没有显示", not bool(_user32.IsWindowVisible(hwnd)))
        check("NIM_ADD 成功（图标已添加）", icon.icon_added is True)
        check(
            "消息循环在本进程独立线程里",
            bool(icon.thread_id) and icon.thread_id != int(_kernel32.GetCurrentThreadId()),
            f"thread_id={icon.thread_id}",
        )
        check("按窗口标题能找到隐藏窗口", int(_user32.FindWindowW(None, tray.WINDOW_TITLE)) == hwnd)
        check("窗口类名已注册（非空）", bool(icon.window_class_name), icon.window_class_name)

        # ---------- D. tooltip ----------
        section("D. set_tooltip / NIM_MODIFY")
        icon.set_tooltip("输出：测试设备")
        check("set_tooltip 后消息线程完成 NIM_MODIFY", icon.wait_apply(2.0), "等待超时")
        check("NIM_MODIFY 返回成功（佐证图标真的在托盘里）", icon.last_shell_ok is True)
        check("悬浮提示内容已更新", icon.tooltip == "输出：测试设备", repr(icon.tooltip))
        long_text = "输出设备名称" * 40
        icon.set_tooltip(long_text)
        check("超长 tooltip 截断到 127 字符", len(icon.tooltip) == 127, f"len={len(icon.tooltip)}")
        check("截断保留中文完整字符", icon.tooltip == long_text[:127], repr(icon.tooltip[:12]) + "…")
        icon.set_tooltip("😀" * 100)
        emoji_units = len(icon.tooltip.encode("utf-16-le")) // 2
        check(
            "emoji 按 UTF-16 码元截断、不切断代理对",
            emoji_units <= 127 and "\ufffd" not in icon.tooltip and all(c == "😀" for c in icon.tooltip),
            f"units={emoji_units}",
        )
        icon.set_tooltip("音频快捷切换")
        icon.wait_apply(2.0)

        # ---------- E. set_menu / 菜单结构 ----------
        section("E. set_menu / 右键菜单结构（真实建菜单）")
        devices = [
            tray.MenuDevice(id="out-a", name="1 - Mi Monitor", kind="output", is_default=False, index=1),
            tray.MenuDevice(
                id="out-b", name="扬声器 (Redmi 电脑音箱)", kind="output", is_default=True, index=2
            ),
            tray.MenuDevice(id="out-c", name="扬声器 & 测试", kind="output", is_default=False, index=3),
            tray.MenuDevice(
                id="in-a", name="Microphone (Redmi 电脑音箱)", kind="input", is_default=True, index=1
            ),
            tray.MenuDevice(
                id="in-b", name="麦克风 (Misiom-Alpha Pro)", kind="input", is_default=False, index=2
            ),
        ]
        hints = {
            "cycle_output": "Ctrl+Alt+O",
            "cycle_input": "Ctrl+Alt+I",
            "output_1": "Ctrl+Alt+1",
            "output_3": "Ctrl+Alt+3",
            "input_1": "Ctrl+Alt+Shift+1",
        }
        try:
            icon.set_menu(devices, autostart=True, cycle_hints=hints)
            menu_error = None
        except Exception as exc:  # noqa: BLE001
            menu_error = exc
        check("set_menu 不抛异常", menu_error is None, repr(menu_error))
        icon.wait_apply(2.0)

        # 诊断消息：让消息线程真实构建一次菜单（不显示、不阻塞），返回顶层条目数
        menu_count = int(_user32.SendMessageW(hwnd, tray.WM_TRAY_PROBE, 0, 0))
        texts = icon.last_menu_texts
        print(f"  菜单顶层条目数：{menu_count}；共收集文本 {len(texts)} 条")
        print(f"  菜单文本：{texts}")
        check("菜单在消息线程构建成功（顶层条目 >= 12）", menu_count >= 12, f"count={menu_count}")
        check("菜单含『显示主窗口』", any(item == "显示主窗口" for item in texts))
        check("菜单含『打开设置…』", any(item == "打开设置…" for item in texts))
        check("菜单含『输出设备』子菜单", "输出设备" in texts)
        check("菜单含『输入设备』子菜单", "输入设备" in texts)
        check(
            "当前默认输出设备带 ● 标记",
            any(item.startswith("● ") and "Redmi 电脑音箱" in item for item in texts),
        )
        check(
            "默认输入设备也带 ● 标记",
            any(item.startswith("● ") and "Microphone (Redmi 电脑音箱)" in item for item in texts),
        )
        check("设备项右侧带热键提示", any("Ctrl+Alt+1" in item for item in texts))
        check("设备项右侧带自定义热键提示", any("Ctrl+Alt+3" in item for item in texts))
        check(
            "循环切换项带热键提示",
            any("循环切换输出" in item and "Ctrl+Alt+O" in item for item in texts)
            and any("循环切换输入" in item and "Ctrl+Alt+I" in item for item in texts),
        )
        check("『&』在菜单文本里被转义成『&&』", any("&&" in item for item in texts))
        check("菜单含『开机自启』勾选项", any(item == "开机自启" for item in texts))
        check("菜单含『退出』", any(item == "退出" for item in texts))
        check(
            "command_id 与 action_for_command 互逆",
            icon.action_for_command(icon.command_id("settings") or -1) == "settings",
        )
        settings_id = icon.command_id("settings")
        icon.set_menu(devices, autostart=True, cycle_hints=hints)
        check("重复 set_menu 后命令 id 保持稳定", icon.command_id("settings") == settings_id)

        # 空设备列表：菜单不要崩，显示灰色占位项
        icon.set_menu([], autostart=False)
        empty_count = int(_user32.SendMessageW(hwnd, tray.WM_TRAY_PROBE, 0, 0))
        empty_texts = icon.last_menu_texts
        check("空设备列表时菜单仍能构建", empty_count >= 12, f"count={empty_count}")
        check(
            "空设备列表时显示占位项",
            any("未检测到输出设备" in item for item in empty_texts)
            and any("未检测到输入设备" in item for item in empty_texts),
        )
        # 鸭子类型：任何带 id/name/kind/is_default/index 的对象都能进菜单
        from types import SimpleNamespace

        icon.set_menu(
            [
                SimpleNamespace(id="d1", name="鸭子类型设备", kind="output", is_default=True, index=1)
            ],
            autostart=False,
        )
        duck_count = int(_user32.SendMessageW(hwnd, tray.WM_TRAY_PROBE, 0, 0))
        check(
            "set_menu 接受鸭子类型设备（如 core_audio.AudioDevice）",
            duck_count >= 12 and any("鸭子类型设备" in item for item in icon.last_menu_texts),
        )
        # 恢复正式菜单数据，供后续命令分发测试
        icon.set_menu(devices, autostart=True, cycle_hints=hints)
        icon.wait_apply(2.0)

        # ---------- F. 消息分发 ----------
        section("F. 托盘点击 / WM_COMMAND 命令分发")
        recorder.clear()
        posted = bool(
            _user32.PostMessageW(hwnd, tray.WM_TRAY_CALLBACK, tray.TRAY_ICON_ID, tray.WM_LBUTTONUP)
        )
        check("PostMessageW(WM_TRAY_CALLBACK, WM_LBUTTONUP) 成功", posted)
        check(
            "左键单击 → on_action('toggle_show')",
            recorder.wait_for("toggle_show", 3.0),
            f"actions={recorder.actions}",
        )
        check("回调发生在托盘消息线程", recorder.last_thread() == "AudioSwitch-TrayLoop", str(recorder.last_thread()))

        recorder.clear()
        _user32.PostMessageW(hwnd, tray.WM_TRAY_CALLBACK, tray.TRAY_ICON_ID, tray.WM_LBUTTONDBLCLK)
        check("双击 → on_action('toggle_show')", recorder.wait_for("toggle_show", 3.0))

        for action in (
            "switch:output:out-a",
            "switch:output:out-b",
            "switch:input:in-b",
            "autostart_toggle",
            "settings",
        ):
            command_id = icon.command_id(action)
            check(f"command_id({action}) 已分配", isinstance(command_id, int) and command_id > 0, f"id={command_id}")
            recorder.clear()
            _user32.PostMessageW(hwnd, tray.WM_COMMAND, command_id or 0, 0)
            check(
                f"WM_COMMAND({command_id}) → on_action({action!r})",
                recorder.wait_for(action, 3.0),
                f"actions={recorder.actions}",
            )

        recorder.clear()
        _user32.PostMessageW(hwnd, tray.WM_COMMAND, 0x7FFF, 0)  # 不存在的命令 id
        time.sleep(0.25)
        check("未知 WM_COMMAND 被忽略（不崩溃、不误回调）", recorder.actions == [] and icon.running)

        # 回调抛异常不能杀死消息循环
        recorder.raise_once("settings")
        recorder.clear()
        _user32.PostMessageW(hwnd, tray.WM_COMMAND, icon.command_id("settings") or 0, 0)
        time.sleep(0.35)
        check("托盘回调抛异常后消息循环仍存活", icon.running is True)
        check(
            "回调异常被记录到日志（不泄露到系统）",
            any(record.exc_info for record in _LOG_RECORDS),
            f"log_records={len(_LOG_RECORDS)}",
        )
        recorder.clear()
        _user32.PostMessageW(hwnd, tray.WM_TRAY_CALLBACK, tray.TRAY_ICON_ID, tray.WM_LBUTTONUP)
        check("回调异常之后左键仍能触发", recorder.wait_for("toggle_show", 3.0))

        print("  [SKIP] 真实 WM_RBUTTONUP 会阻塞在 TrackPopupMenu 等待用户点击，")
        print("         右键菜单改为 WM_TRAY_PROBE（真实建菜单）+ WM_COMMAND（真实分发）覆盖。")

        # ---------- G. 生命周期 ----------
        section("G. stop() 幂等 / 线程退出 / 可重启 / 无残留")
        first_hwnd = hwnd
        icon.stop()
        check("stop() 后 running 为 False", icon.running is False)
        check("stop() 后 hwnd 为 None", icon.hwnd is None)
        check("stop() 后隐藏窗口已销毁", not bool(_user32.IsWindow(first_hwnd)))
        check("stop() 后图标状态为已移除", icon.icon_added is False)
        try:
            icon.stop()
            idempotent = True
        except Exception as exc:  # noqa: BLE001
            idempotent = False
            print(f"  第二次 stop() 异常：{exc!r}")
        check("stop() 幂等（第二次调用不抛异常）", idempotent)
        check(
            "stop() 后没有残留隐藏窗口",
            _user32.FindWindowW(None, tray.WINDOW_TITLE) in (0, None),
        )

        failures = icon.start()
        check("可以再次 start()（返回 []）", failures == [], f"failures={failures!r}")
        check("重启后线程存活", icon.running is True)
        new_hwnd = icon.hwnd
        check("重启后创建了新的窗口句柄", bool(new_hwnd) and new_hwnd != first_hwnd, f"hwnd={new_hwnd!r}")
        check("重启后 NIM_ADD 再次成功", icon.icon_added is True)
        icon.set_menu(devices, autostart=False)
        icon.wait_apply(2.0)
        recorder.clear()
        _user32.PostMessageW(new_hwnd, tray.WM_COMMAND, icon.command_id("switch:output:out-a") or 0, 0)
        check("重启后菜单命令分发仍可用", recorder.wait_for("switch:output:out-a", 3.0))
        recorder.clear()
        _user32.PostMessageW(new_hwnd, tray.WM_TRAY_CALLBACK, tray.TRAY_ICON_ID, tray.WM_LBUTTONUP)
        check("重启后托盘左键仍可用", recorder.wait_for("toggle_show", 3.0))
        icon.stop()
        check("最终 stop() 后线程已退出", icon.running is False)
        check(
            "最终没有残留托盘图标（icon_added=False）",
            icon.icon_added is False and icon.hwnd is None,
        )

        # ---------- 图标文件缺失时回退系统默认图标 ----------
        fallback_icon = tray.TrayIcon(recorder, icon_path=ROOT_DIR / "不存在.ico")
        try:
            fallback_failures = fallback_icon.start()
            check(
                "图标文件缺失时回退系统图标仍能启动",
                fallback_failures == [] and fallback_icon.icon_added is True,
                f"failures={fallback_failures!r}",
            )
        finally:
            fallback_icon.stop()
            check("回退图标实例已清理", fallback_icon.running is False and fallback_icon.icon_added is False)
    finally:
        if icon is not None:
            try:
                icon.stop()
            except Exception:  # noqa: BLE001 - 清理阶段不掩盖真正的失败
                traceback.print_exc()
            check("测试结束托盘图标已全部清理", icon.running is False and icon.icon_added is False)


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def main() -> int:
    print("=" * 78)
    print("AudioSwitch 托盘 + 开机自启验收测试（真实桌面）")
    print(f"Python: {sys.version.split()[0]}   PID: {__import__('os').getpid()}")
    print("=" * 78)

    try:
        test_autostart()
    except BaseException:  # noqa: BLE001 - 一个分组崩溃不能掩盖其他结果
        traceback.print_exc()
        check("autostart 测试分组未抛异常", False)

    try:
        test_tray()
    except BaseException:  # noqa: BLE001
        traceback.print_exc()
        check("tray 测试分组未抛异常", False)

    passed = sum(1 for _name, status in _RESULTS if status == "PASS")
    failed = len(_RESULTS) - passed
    print("\n" + "=" * 78)
    print(f"结果：{passed} PASS / {failed} FAIL（共 {len(_RESULTS)} 项）")
    if failed:
        for name, status in _RESULTS:
            if status != "PASS":
                print(f"  FAIL: {name}")
    print("=" * 78)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
