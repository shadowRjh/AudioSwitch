"""系统托盘常驻图标 + 右键菜单（ctypes + ``Shell_NotifyIconW``，不使用第三方库）。

设计要点
--------
* **独立消息循环线程**：``start()`` 创建一个不可见的普通窗口（``WS_POPUP``，位置 0,0，
  从不 ``ShowWindow``）并添加托盘图标，然后在自己的线程里跑 ``GetMessageW`` 循环；
  ``start()`` 只等待初始化完成，不阻塞调用方、不抛异常，失败以中文说明列表返回。
* **WNDPROC 回调对象必须保存在实例上**（``self._wndproc``）。``ctypes.WINFUNCTYPE``
  创建的回调一旦被 GC 回收，收到窗口消息时进程会直接崩溃——这是 ctypes 写窗口过程最常见的坑。
* **句柄一律用 ``wintypes.HANDLE``（``c_void_p``）声明**，64 位下不会被截断；
  ``NOTIFYICONDATAW`` 完整声明（x64 下 976 字节），``cbSize`` 用 ``ctypes.sizeof()``。
* **监听 ``TaskbarCreated``**：资源管理器（explorer.exe）重启后会广播这条注册消息，
  收到后重新 ``NIM_ADD``，否则托盘图标会消失。
* **托盘线程绝不碰 tkinter / COM**：只回调 ``on_action(str)``；回调抛出的异常被吞掉并记日志，
  消息循环继续存活。需要操作界面/音频的调用方应自己把 action 投递到正确的线程。
* 右键菜单用 ``TrackPopupMenu(TPM_RETURNCMD | TPM_NONOTIFY)``，返回值即命令 id（不依赖
  ``WM_COMMAND``）；弹出前后按 Win32 惯例 ``SetForegroundWindow`` / ``PostMessage(WM_NULL)``，
  否则点击菜单外面菜单不会消失。
* ``stop()`` 幂等、可重复调用，也可以在 ``on_action`` 回调（托盘线程）里调用。
* 模块导入时无副作用（不建窗口、不起线程、不加载图标）。

用法::

    def on_action(action: str) -> None:      # action 字符串协议见 docs/CONTRACT-v2.md
        print("托盘动作", action)

    tray = TrayIcon(on_action, tooltip="音频快捷切换")
    failures = tray.start()                  # [] 表示成功
    tray.set_tooltip("输出：扬声器 / 输入：麦克风")
    tray.set_menu([MenuDevice(...)], autostart=False,
                  cycle_hints={"cycle_output": "Ctrl+Alt+O"})
    ...
    tray.stop()
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import logging
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

__all__ = [
    "MenuDevice",
    "TrayIcon",
    "TRAY_ICON_ID",
    "WINDOW_TITLE",
    "WINDOW_CLASS_PREFIX",
    "WM_TRAY_CALLBACK",
    "WM_TRAY_APPLY",
    "WM_TRAY_PROBE",
    "WM_LBUTTONUP",
    "WM_LBUTTONDBLCLK",
    "WM_RBUTTONUP",
    "WM_COMMAND",
    "NOTIFYICONDATAW",
]


# ---------------------------------------------------------------------------
# Win32 常量
# ---------------------------------------------------------------------------
WM_APP = 0x8000
#: 托盘图标回调消息（NOTIFYICONDATAW.uCallbackMessage），lParam 低 16 位是鼠标事件
WM_TRAY_CALLBACK = WM_APP + 1
#: 内部消息：数据已更新，请消息线程刷新提示文本（``set_tooltip`` / ``set_menu`` 投递）
WM_TRAY_APPLY = WM_APP + 2
#: 内部消息（诊断/测试用）：在消息线程构建一次菜单但不显示，返回条目数
WM_TRAY_PROBE = WM_APP + 3

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_CONTEXTMENU = 0x007B
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_QUIT = 0x0012
PM_NOREMOVE = 0x0000

WS_POPUP = 0x80000000

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

MF_STRING = 0x00000000
MF_GRAYED = 0x00000001
MF_CHECKED = 0x00000008
MF_POPUP = 0x00000010
MF_SEPARATOR = 0x00000800
MF_BYPOSITION = 0x00000400

TPM_LEFTALIGN = 0x0000
TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
IDI_APPLICATION = 32512

#: 托盘图标在 NOTIFYICONDATAW 里的标识（同一个 hWnd 下唯一即可）
TRAY_ICON_ID = 1
#: 隐藏窗口的类名前缀（每次 ``start()`` 追加 pid + 序号，保证可重启）
WINDOW_CLASS_PREFIX = "AudioSwitchTrayWnd"
#: 隐藏窗口标题（测试里用 ``FindWindowW(None, WINDOW_TITLE)`` 检查残留）
WINDOW_TITLE = "AudioSwitchTrayHiddenWindow"

#: 悬浮提示最大长度：szTip 有 128 个 wchar，末尾留 NUL
_MAX_TOOLTIP_CHARS = 127

_EVENT_MASK = 0xFFFF
_IDI_APPLICATION_PTR = ctypes.cast(ctypes.c_void_p(IDI_APPLICATION), wintypes.LPCWSTR)
_LRESULT = ctypes.c_ssize_t


# ---------------------------------------------------------------------------
# DLL 与函数原型（显式声明 argtypes/restype，避免 64 位下句柄被截断）
# ---------------------------------------------------------------------------
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_shell32 = ctypes.WinDLL("shell32", use_last_error=True)


class GUID(ctypes.Structure):
    """GUID（16 字节）；仅占位 NOTIFYICONDATAW.guidItem 的布局，不使用其值。"""

    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


#: 窗口过程回调类型：LRESULT CALLBACK WndProc(HWND, UINT, WPARAM, LPARAM)
WNDPROC = ctypes.WINFUNCTYPE(_LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    """``WNDCLASSEXW``：``RegisterClassExW`` 的入参结构体。"""

    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    """``NOTIFYICONDATAW``（V4）。

    x64 下大小 976 字节；结构体里 ``uTimeout`` 与 ``uVersion`` 是 4 字节联合体，
    两者大小/对齐一致，这里只保留一个 ``UINT`` 字段占同样的偏移。
    """

    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeoutOrVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


_user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
_user32.RegisterClassExW.restype = wintypes.WORD
_user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
_user32.UnregisterClassW.restype = wintypes.BOOL
_user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
]
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.DefWindowProcW.restype = _LRESULT
_user32.DestroyWindow.argtypes = [wintypes.HWND]
_user32.DestroyWindow.restype = wintypes.BOOL
_user32.IsWindow.argtypes = [wintypes.HWND]
_user32.IsWindow.restype = wintypes.BOOL
_user32.GetMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
]
_user32.GetMessageW.restype = ctypes.c_int
_user32.PeekMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.UINT,
]
_user32.PeekMessageW.restype = wintypes.BOOL
_user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
_user32.TranslateMessage.restype = wintypes.BOOL
_user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
_user32.DispatchMessageW.restype = _LRESULT
_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.PostMessageW.restype = wintypes.BOOL
_user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.PostThreadMessageW.restype = wintypes.BOOL
_user32.PostQuitMessage.argtypes = [ctypes.c_int]
_user32.PostQuitMessage.restype = None
_user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
_user32.RegisterWindowMessageW.restype = wintypes.UINT
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
_user32.GetCursorPos.restype = wintypes.BOOL
_user32.CreatePopupMenu.argtypes = []
_user32.CreatePopupMenu.restype = wintypes.HMENU
_user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR]
_user32.AppendMenuW.restype = wintypes.BOOL
_user32.TrackPopupMenu.argtypes = [
    wintypes.HMENU,
    wintypes.UINT,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    ctypes.c_void_p,
]
_user32.TrackPopupMenu.restype = ctypes.c_int
_user32.DestroyMenu.argtypes = [wintypes.HMENU]
_user32.DestroyMenu.restype = wintypes.BOOL
_user32.GetMenuItemCount.argtypes = [wintypes.HMENU]
_user32.GetMenuItemCount.restype = ctypes.c_int
_user32.GetMenuStringW.argtypes = [
    wintypes.HMENU,
    wintypes.UINT,
    wintypes.LPWSTR,
    ctypes.c_int,
    wintypes.UINT,
]
_user32.GetMenuStringW.restype = ctypes.c_int
_user32.GetSubMenu.argtypes = [wintypes.HMENU, ctypes.c_int]
_user32.GetSubMenu.restype = wintypes.HMENU
_user32.LoadImageW.argtypes = [
    wintypes.HINSTANCE,
    wintypes.LPCWSTR,
    wintypes.UINT,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
_user32.LoadImageW.restype = wintypes.HANDLE
_user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
_user32.LoadIconW.restype = wintypes.HICON
_user32.DestroyIcon.argtypes = [wintypes.HICON]
_user32.DestroyIcon.restype = wintypes.BOOL

_kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE
_kernel32.GetCurrentThreadId.argtypes = []
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD

_shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
_shell32.Shell_NotifyIconW.restype = wintypes.BOOL


# ---------------------------------------------------------------------------
# 数据模型与工具函数
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class MenuDevice:
    """托盘右键菜单里的一台设备（由调用方从音频快照转换成这个轻量结构）。"""

    id: str
    name: str
    kind: str  # "output" | "input"
    is_default: bool
    index: int


def _default_icon_path() -> Optional[Path]:
    """托盘图标默认位置：``<项目根>/assets/audioswitch.ico``（打包后找 exe 同级目录）。"""
    candidates = [Path(__file__).resolve().parent.parent / "assets" / "audioswitch.ico"]
    if getattr(sys, "frozen", False):
        candidates.insert(0, Path(sys.executable).resolve().parent / "assets" / "audioswitch.ico")
        candidates.insert(1, Path(sys.executable).resolve().parent / "audioswitch.ico")
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]


def _truncate_tip(text: str, limit: int = _MAX_TOOLTIP_CHARS) -> str:
    """把悬浮提示截断到 ``limit`` 个 UTF-16 码元以内。

    ``szTip`` 只有 128 个 wchar（含结尾 NUL），并且 Windows 按 UTF-16 计数；
    这里按 UTF-16 码元截断，避免把 emoji 的代理对切成半个字符。保留中文完整字符。
    """
    raw = "" if text is None else str(text)
    raw = raw.replace("\r", " ").replace("\n", " ").strip()
    if not raw:
        return ""
    try:
        encoded = raw.encode("utf-16-le")
    except UnicodeEncodeError:  # 孤立代理项等异常文本：替换后再处理
        raw = raw.encode("utf-16-le", errors="replace").decode("utf-16-le", errors="replace")
        encoded = raw.encode("utf-16-le")
    limit = max(1, int(limit))
    max_bytes = limit * 2
    if len(encoded) <= max_bytes:
        return raw
    return encoded[:max_bytes].decode("utf-16-le", errors="ignore")


def _menu_text(text: str) -> str:
    """菜单文本转义：``&`` 在 Win32 菜单里是助记符前缀，必须写成 ``&&`` 才显示原字符。"""
    return str(text).replace("&", "&&")


def _normalize_devices(devices: Optional[Sequence[object]]) -> Tuple[MenuDevice, ...]:
    """把调用方传入的设备序列归一化成 ``MenuDevice``（同类按 index 升序）。

    接受任何带 ``id / name / kind / is_default / index`` 属性的对象（例如
    ``core_audio.AudioDevice``），无法解析的条目记日志后跳过，不抛异常。
    """
    grouped: Dict[str, List[MenuDevice]] = {"output": [], "input": []}
    for raw in devices or ():
        try:
            kind = str(getattr(raw, "kind", "")).strip().lower()
            if kind not in grouped:
                logger.warning("托盘菜单忽略未知类型的设备：%r", raw)
                continue
            dev_id = str(getattr(raw, "id", "") or "")
            if not dev_id:
                logger.warning("托盘菜单忽略没有 id 的设备：%r", raw)
                continue
            name = str(getattr(raw, "name", "") or dev_id)
            grouped[kind].append(
                MenuDevice(
                    id=dev_id,
                    name=name,
                    kind=kind,
                    is_default=bool(getattr(raw, "is_default", False)),
                    index=int(getattr(raw, "index", 0) or 0),
                )
            )
        except Exception:  # noqa: BLE001 - 菜单数据问题不应影响托盘主流程
            logger.warning("托盘菜单忽略无法解析的设备：%r", raw, exc_info=True)
    ordered: List[MenuDevice] = []
    for kind in ("output", "input"):
        ordered.extend(sorted(grouped[kind], key=lambda dev: (dev.index, dev.name)))
    return tuple(ordered)


# ---------------------------------------------------------------------------
# 托盘图标
# ---------------------------------------------------------------------------
class TrayIcon:
    """系统托盘图标 + 右键菜单。

    参数
    ----
    on_action:
        ``on_action(action)``，**在托盘消息线程里**被调用；action 字符串协议见
        ``docs/CONTRACT-v2.md``。回调里只能做轻量工作（例如投递队列），
        **绝对不要**碰 tkinter / COM；回调抛出的异常会被吞掉并记日志。
    tooltip:
        初始悬浮提示（超过 127 字符会被截断）。
    icon_path:
        ``.ico`` 文件路径；``None`` 表示用 ``<项目根>/assets/audioswitch.ico``，
        加载失败回退系统默认图标。

    生命周期
    --------
    ``start()`` 不阻塞、不抛异常，返回失败说明列表（成功为 ``[]``），可重复调用
    （已运行时直接返回上次结果）；``stop()`` 移除图标并结束线程，幂等，可重复调用，
    也可以在 ``on_action`` 回调里调用。停掉之后可以再次 ``start()``。
    """

    def __init__(
        self,
        on_action: Callable[[str], None],
        tooltip: str = "音频快捷切换",
        icon_path: "str | Path | None" = None,
    ) -> None:
        if not callable(on_action):
            raise TypeError("on_action 必须是可调用对象")
        self._on_action = on_action
        self._tooltip = _truncate_tip(tooltip or "")
        self._icon_path: Optional[Path] = (
            Path(icon_path).expanduser() if icon_path is not None else _default_icon_path()
        )

        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._hwnd: Optional[int] = None
        self._ready = threading.Event()
        self._apply_event = threading.Event()
        self._apply_event.set()  # 未启动时等待不会卡住
        self._failures: List[str] = []

        # 关键：WNDPROC 回调对象必须一直持有，否则被 GC 回收后收到消息会崩溃进程。
        self._wndproc: Optional[WNDPROC] = None
        self._class_name: str = ""
        self._taskbar_created_msg: int = 0

        self._hicon: Optional[int] = None
        self._owns_icon = False
        self._icon_added = False
        self._last_shell_ok: Optional[bool] = None

        self._menu_devices: Tuple[MenuDevice, ...] = ()
        self._menu_autostart = False
        self._menu_hints: Dict[str, str] = {}
        self._action_to_id: Dict[str, int] = {}
        self._id_to_action: Dict[int, str] = {}
        self._next_command_id = 0
        self._last_menu_texts: List[str] = []
        self._last_menu_count = 0

        self._instance_seq = 0
        self._quit_posted = False

    # -- 只读状态（诊断 / 测试） ------------------------------------------
    @property
    def running(self) -> bool:
        """消息循环线程是否存活。"""
        thread = self._thread
        return thread is not None and thread.is_alive()

    @property
    def hwnd(self) -> Optional[int]:
        """隐藏消息窗口句柄（未启动或已停止时为 ``None``）。"""
        hwnd = self._hwnd
        return int(hwnd) if hwnd else None

    @property
    def thread_id(self) -> Optional[int]:
        """消息循环线程 id（未启动时为 ``None``）。"""
        return self._thread_id

    @property
    def failures(self) -> List[str]:
        """最近一次 ``start()`` 的失败说明列表（副本）。"""
        return list(self._failures)

    @property
    def tooltip(self) -> str:
        """当前生效的悬浮提示（已截断）。"""
        return self._tooltip

    @property
    def icon_id(self) -> int:
        """托盘图标的 uID。"""
        return TRAY_ICON_ID

    @property
    def icon_added(self) -> bool:
        """托盘图标当前是否已通过 ``NIM_ADD`` 成功添加。"""
        return self._icon_added

    @property
    def last_shell_ok(self) -> Optional[bool]:
        """最近一次 ``NIM_MODIFY`` 是否成功（``None`` 表示还没调用过）。"""
        return self._last_shell_ok

    @property
    def window_class_name(self) -> str:
        """本次运行注册的窗口类名。"""
        return self._class_name

    @property
    def last_menu_texts(self) -> List[str]:
        """最近一次菜单诊断（``WM_TRAY_PROBE``）收集到的菜单项文本。"""
        return list(self._last_menu_texts)

    @property
    def last_menu_count(self) -> int:
        """最近一次菜单诊断（``WM_TRAY_PROBE``）的顶层条目数。"""
        return self._last_menu_count

    def command_id(self, action: str) -> Optional[int]:
        """返回某个 action 对应的菜单命令 id（测试可据此投递 ``WM_COMMAND``）。"""
        with self._lock:
            return self._action_to_id.get(str(action))

    def action_for_command(self, command_id: int) -> Optional[str]:
        """返回菜单命令 id 对应的 action。"""
        try:
            with self._lock:
                return self._id_to_action.get(int(command_id))
        except (TypeError, ValueError):
            return None

    def wait_apply(self, timeout: float = 2.0) -> bool:
        """等待消息线程应用最新的提示文本（诊断 / 测试用）。"""
        return bool(self._apply_event.wait(max(0.0, float(timeout))))

    # -- 公开接口 ---------------------------------------------------------
    def start(self) -> List[str]:
        """创建隐藏消息窗口 + 添加托盘图标 + 启动消息循环线程。

        返回失败说明（中文）列表，成功返回 ``[]``；不阻塞调用方、不抛异常。
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return list(self._failures)  # 已在运行：不重复创建
            self._failures = []
            self._ready = threading.Event()
            ready = self._ready
            self._apply_event = threading.Event()
            self._apply_event.set()
            self._thread_id = None
            self._hwnd = None
            self._icon_added = False
            self._last_shell_ok = None
            self._wndproc = None
            self._instance_seq += 1
            instance_seq = self._instance_seq
            thread = threading.Thread(
                target=self._run,
                args=(instance_seq, ready),
                name="AudioSwitch-TrayLoop",
                daemon=True,
            )
            self._thread = thread
            thread.start()

        if not ready.wait(5.0):
            with self._lock:
                self._failures.append("托盘消息线程启动超时（5 秒内未完成初始化）")
            return list(self._failures)
        return list(self._failures)

    def stop(self) -> None:
        """移除托盘图标并结束消息循环线程；幂等，可重复调用。"""
        with self._lock:
            thread = self._thread
            hwnd = self._hwnd
        if thread is None:
            return

        # 先在任意线程移除图标（Shell_NotifyIcon 可以跨线程调用），再让消息循环退出
        self._remove_icon()
        if thread is threading.current_thread():
            # 在 on_action 回调（托盘线程）里调用 stop()：只投递关闭消息，不能 join 自己
            self._request_close(hwnd)
            return

        self._request_close(hwnd)
        thread.join(timeout=2.0)
        if thread.is_alive():
            logger.warning("托盘消息循环线程未在 2 秒内退出，投递 WM_QUIT 强制结束")
            self._post_quit()
            thread.join(timeout=1.5)

        with self._lock:
            if self._thread is thread:
                self._thread = None
                self._thread_id = None
                self._hwnd = None
                self._icon_added = False

    def set_tooltip(self, text: str) -> None:
        """更新悬浮提示（截断到 127 个 UTF-16 码元以内，保留中文完整字符）。

        任意线程可调用：只更新内存状态并投递消息，真正的 ``NIM_MODIFY`` 在消息线程执行。
        """
        tip = _truncate_tip(text or "")
        with self._lock:
            self._tooltip = tip
            hwnd = self._hwnd
            self._apply_event.clear()
        if hwnd:
            _user32.PostMessageW(hwnd, WM_TRAY_APPLY, 0, 0)

    def set_menu(
        self,
        devices: Sequence[MenuDevice],
        autostart: bool,
        cycle_hints: "Dict[str, str] | None" = None,
    ) -> None:
        """更新右键菜单数据（任意线程可调用，内部转投消息线程）。

        参数
        ----
        devices:
            设备列表（``MenuDevice`` 或任何带 ``id/name/kind/is_default/index`` 的对象）。
        autostart:
            「开机自启」菜单项是否显示为勾选状态。
        cycle_hints:
            可选的菜单热键提示，如 ``{"cycle_output": "Ctrl+Alt+O",
            "cycle_input": "Ctrl+Alt+I"}``；也可以额外给设备项传
            ``"output_1"/"input_2"`` 这类键，设备项右侧就会显示对应热键。
        """
        normalized = _normalize_devices(devices)
        hints: Dict[str, str] = {}
        for key, value in (cycle_hints or {}).items():
            try:
                hints[str(key)] = str(value)
            except Exception:  # noqa: BLE001 - 提示文本有问题不影响菜单
                logger.debug("忽略无法解析的热键提示 %r=%r", key, value)
        with self._lock:
            self._menu_devices = normalized
            self._menu_autostart = bool(autostart)
            self._menu_hints = hints
            self._refresh_command_ids_locked()
            hwnd = self._hwnd
        if hwnd:
            _user32.PostMessageW(hwnd, WM_TRAY_APPLY, 0, 0)

    # -- 线程主体 ---------------------------------------------------------
    def _run(self, instance_seq: int, ready: threading.Event) -> None:
        """托盘线程主体：建窗口 -> 加图标 -> 消息循环 -> 清理。"""
        hwnd: Optional[int] = None
        atom = 0
        class_name = f"{WINDOW_CLASS_PREFIX}_{os.getpid()}_{instance_seq}"
        failures: List[str] = []
        try:
            thread_id = int(_kernel32.GetCurrentThreadId())
            with self._lock:
                self._thread_id = thread_id
                self._class_name = class_name
                self._quit_posted = False

            # 先创建线程消息队列，保证 stop() 的 PostThreadMessageW 一定能找到目标队列
            msg = wintypes.MSG()
            _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)

            hinst = _kernel32.GetModuleHandleW(None)
            # 关键：回调对象保存到 self，防止被 GC 回收
            wndproc = WNDPROC(self._wnd_proc)
            self._wndproc = wndproc

            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = wndproc
            wc.hInstance = hinst
            wc.lpszClassName = class_name
            atom = int(_user32.RegisterClassExW(ctypes.byref(wc)))
            if not atom:
                raise OSError(f"RegisterClassExW 失败（Windows 错误码 {ctypes.get_last_error()}）")

            hwnd = _user32.CreateWindowExW(
                0, class_name, WINDOW_TITLE, WS_POPUP, 0, 0, 0, 0, None, None, hinst, None
            )
            if not hwnd:
                raise OSError(f"CreateWindowExW 失败（Windows 错误码 {ctypes.get_last_error()}）")

            with self._lock:
                self._hwnd = hwnd
                self._taskbar_created_msg = int(_user32.RegisterWindowMessageW("TaskbarCreated"))

            self._load_icon_handle()
            if not self._add_icon_with_retry(hwnd):
                failures.append(
                    f"添加托盘图标失败（Windows 错误码 {ctypes.get_last_error()}）"
                )
        except BaseException as exc:  # noqa: BLE001 - 初始化失败只记录，不抛给调用方
            logger.exception("托盘初始化失败")
            failures.append(f"托盘初始化失败：{exc}")
        finally:
            with self._lock:
                self._failures = list(failures)
            ready.set()

        if failures and not hwnd:
            # 连隐藏窗口都没建起来：没有消息循环可跑，直接清理，不留残余
            self._cleanup(hwnd, atom, class_name)
            return

        # 即使托盘图标添加失败也继续跑消息循环：调用方已经通过 start() 拿到失败说明；
        # 程序随登录自启时 explorer 可能还没准备好，后续 set_menu()/set_tooltip()
        # 触发的 WM_TRAY_APPLY 会再尝试 NIM_ADD，晚一点就能把图标加上。
        try:
            self._message_loop()
        except BaseException:  # noqa: BLE001 - 消息循环异常也要走清理
            logger.exception("托盘消息循环异常退出")
        finally:
            self._cleanup(hwnd, atom, class_name)

    def _message_loop(self) -> None:
        """``GetMessageW`` 消息循环；收到 ``WM_QUIT`` 返回。"""
        msg = wintypes.MSG()
        while True:
            result = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if result == 0:  # WM_QUIT
                return
            if result == -1:  # 出错
                logger.error(
                    "GetMessageW 失败，错误码 %s，托盘消息循环退出", ctypes.get_last_error()
                )
                return
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))

    def _cleanup(self, hwnd: Optional[int], atom: int, class_name: str) -> None:
        """线程退出前清理：删图标、销毁窗口、注销窗口类、释放图标句柄。"""
        try:
            self._remove_icon()
        except Exception:  # noqa: BLE001 - 收尾阶段尽力而为
            logger.debug("清理托盘图标失败", exc_info=True)
        try:
            if hwnd and _user32.IsWindow(hwnd):
                _user32.DestroyWindow(hwnd)
        except Exception:  # noqa: BLE001
            logger.debug("销毁托盘隐藏窗口失败", exc_info=True)
        if atom:
            try:
                _user32.UnregisterClassW(class_name, _kernel32.GetModuleHandleW(None))
            except Exception:  # noqa: BLE001
                logger.debug("注销窗口类 %s 失败", class_name, exc_info=True)
        icon = self._hicon
        if icon and self._owns_icon:
            try:
                _user32.DestroyIcon(icon)
            except Exception:  # noqa: BLE001
                logger.debug("释放托盘图标句柄失败", exc_info=True)
        with self._lock:
            self._hwnd = None
            self._icon_added = False
            self._hicon = None
            self._owns_icon = False
            self._thread_id = None
            if self._thread is threading.current_thread():
                self._thread = None
        self._ready.set()

    # -- 窗口过程 ---------------------------------------------------------
    def _wnd_proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        """隐藏窗口的窗口过程。任何异常都吞掉，绝不让消息循环崩掉。"""
        message = int(msg)
        try:
            wparam = int(wparam)
            lparam = int(lparam)

            if message == WM_TRAY_CALLBACK:
                event = lparam & _EVENT_MASK
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self._dispatch("toggle_show")
                elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_context_menu()
                return 0

            if message == WM_COMMAND:
                action = self._action_for_command_id(wparam & _EVENT_MASK)
                if action is not None:
                    self._dispatch(action)
                return 0

            if message == WM_TRAY_APPLY:
                self._apply_tooltip()
                return 0

            if message == WM_TRAY_PROBE:
                return self._probe_menu()

            if self._taskbar_created_msg and message == self._taskbar_created_msg:
                self._on_taskbar_created()
                return 0

            if message == WM_CLOSE:
                self._destroy_window(hwnd)
                return 0

            if message == WM_DESTROY:
                self._post_quit()
                return 0
        except BaseException:  # noqa: BLE001 - 窗口过程绝不能把异常抛回系统
            logger.exception("托盘窗口过程处理消息 0x%04X 时异常", message)
            return 0
        return int(_user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def _dispatch(self, action: str) -> None:
        """在托盘线程里回调用户 ``on_action``；异常只记日志。"""
        try:
            self._on_action(str(action))
        except BaseException:  # noqa: BLE001 - 回调异常不能杀死消息循环
            logger.exception("托盘动作 %r 的回调抛出异常（已忽略，消息循环继续）", action)

    def _request_close(self, hwnd: Optional[int]) -> None:
        """请求消息线程关窗退出。"""
        if hwnd:
            if not _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0):
                logger.warning("PostMessageW(WM_CLOSE) 失败，错误码 %s", ctypes.get_last_error())
                self._post_quit()
        else:
            self._post_quit()

    def _post_quit(self) -> None:
        """向托盘线程投递 ``WM_QUIT``（幂等）。"""
        with self._lock:
            if self._quit_posted:
                return
            self._quit_posted = True
            thread_id = self._thread_id
        if thread_id:
            if not _user32.PostThreadMessageW(int(thread_id), WM_QUIT, 0, 0):
                logger.warning(
                    "PostThreadMessageW(WM_QUIT) 失败，错误码 %s", ctypes.get_last_error()
                )

    def _destroy_window(self, hwnd: int) -> None:
        """删除图标并销毁隐藏窗口；``WM_DESTROY`` 里再投递 ``WM_QUIT``。"""
        self._remove_icon()
        destroyed = False
        if hwnd and _user32.IsWindow(hwnd):
            destroyed = bool(_user32.DestroyWindow(hwnd))
        if not destroyed:
            self._post_quit()

    # -- 托盘图标 ---------------------------------------------------------
    def _load_icon_handle(self) -> None:
        """从 ``.ico`` 加载图标；失败回退 ``LoadIconW(None, IDI_APPLICATION)``。"""
        icon: Optional[int] = None
        owns = False
        path = self._icon_path
        if path is not None:
            try:
                loaded = _user32.LoadImageW(
                    None,
                    str(path),
                    IMAGE_ICON,
                    0,
                    0,
                    LR_LOADFROMFILE | LR_DEFAULTSIZE,
                )
                if loaded:
                    icon = int(loaded)
                    owns = True
            except Exception:  # noqa: BLE001
                logger.debug("LoadImageW 加载托盘图标失败", exc_info=True)
        if not icon:
            fallback = _user32.LoadIconW(None, _IDI_APPLICATION_PTR)
            if fallback:
                icon = int(fallback)
            logger.warning("无法加载托盘图标 %s，回退系统默认图标", path)
        with self._lock:
            self._hicon = icon
            self._owns_icon = owns

    def _make_notify_data(
        self,
        hwnd: int,
        flags: int = 0,
        icon: Optional[int] = None,
        tip: Optional[str] = None,
    ) -> NOTIFYICONDATAW:
        """构造 ``NOTIFYICONDATAW``（cbSize 一律用 ``ctypes.sizeof``）。"""
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd = hwnd
        data.uID = TRAY_ICON_ID
        data.uFlags = int(flags)
        if flags & NIF_MESSAGE:
            data.uCallbackMessage = WM_TRAY_CALLBACK
        if flags & NIF_ICON:
            data.hIcon = icon if icon is not None else self._hicon
        if flags & NIF_TIP:
            data.szTip = _truncate_tip(tip if tip is not None else self._tooltip)
        return data

    def _add_icon_with_retry(self, hwnd: int, attempts: int = 3) -> bool:
        """``NIM_ADD``（explorer 刚启动时可能短暂失败，重试几次）。"""
        for attempt in range(1, max(1, attempts) + 1):
            with self._lock:
                icon = self._hicon
            data = self._make_notify_data(
                hwnd, flags=NIF_MESSAGE | NIF_ICON | NIF_TIP, icon=icon
            )
            if _shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)):
                with self._lock:
                    self._icon_added = True
                logger.info("已添加托盘图标（uID=%s）", TRAY_ICON_ID)
                return True
            logger.warning(
                "NIM_ADD 第 %s 次失败，错误码 %s", attempt, ctypes.get_last_error()
            )
            if attempt < attempts:
                threading.Event().wait(0.12)
        return False

    def _remove_icon(self) -> None:
        """``NIM_DELETE``（幂等，未添加时什么也不做）。"""
        with self._lock:
            added = self._icon_added
            hwnd = self._hwnd
            self._icon_added = False
        if not added:
            return
        if not hwnd:
            return
        data = self._make_notify_data(hwnd, flags=0)
        if not _shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data)):
            # 图标可能已被系统移除（例如 explorer 重启），不算错误
            logger.debug("NIM_DELETE 失败，错误码 %s", ctypes.get_last_error())
        else:
            logger.info("已移除托盘图标")

    def _apply_tooltip(self) -> None:
        """消息线程里执行 ``NIM_MODIFY`` 更新悬浮提示。"""
        with self._lock:
            hwnd = self._hwnd
            tip = self._tooltip
            added = self._icon_added
        ok = False
        if hwnd and not added:
            # 启动时 NIM_ADD 可能因 explorer 未就绪而失败：每次数据刷新时再试一次，
            # 这样托盘图标不会因为「开机自启比任务栏快」而永久缺失。
            if self._add_icon_with_retry(hwnd):
                added = True
        if hwnd and added:
            data = self._make_notify_data(hwnd, flags=NIF_TIP, tip=tip)
            ok = bool(_shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data)))
            if not ok:
                logger.warning("NIM_MODIFY 更新提示失败，错误码 %s", ctypes.get_last_error())
        with self._lock:
            self._last_shell_ok = ok
        self._apply_event.set()

    def _on_taskbar_created(self) -> None:
        """资源管理器重启（``TaskbarCreated``）后重新添加图标。"""
        with self._lock:
            hwnd = self._hwnd
            self._icon_added = False
        if not hwnd:
            return
        logger.info("检测到任务栏重建，重新添加托盘图标")
        if not self._add_icon_with_retry(hwnd):
            logger.warning("任务栏重建后重新添加托盘图标失败")

    # -- 右键菜单 ---------------------------------------------------------
    def _refresh_command_ids_locked(self) -> None:
        """为菜单里出现的所有 action 分配稳定命令 id（调用方需持有 ``self._lock``）。"""
        actions: List[str] = ["toggle_show", "settings"]
        for dev in self._menu_devices:
            actions.append(f"switch:{dev.kind}:{dev.id}")
        actions.extend(["cycle_output", "cycle_input", "autostart_toggle", "quit"])
        for action in actions:
            if action not in self._action_to_id:
                self._next_command_id += 1
                self._action_to_id[action] = self._next_command_id
                self._id_to_action[self._next_command_id] = action

    def _action_id(self, action: str) -> int:
        """取（必要时分配）action 的菜单命令 id。"""
        with self._lock:
            command_id = self._action_to_id.get(action)
            if command_id is None:
                self._next_command_id += 1
                command_id = self._next_command_id
                self._action_to_id[action] = command_id
                self._id_to_action[command_id] = action
            return command_id

    def _action_for_command_id(self, command_id: int) -> Optional[str]:
        with self._lock:
            return self._id_to_action.get(int(command_id))

    def _append(self, menu: int, flags: int, item_id: int, text: Optional[str]) -> None:
        if not _user32.AppendMenuW(menu, flags, item_id, text):
            raise OSError(f"AppendMenuW 失败（Windows 错误码 {ctypes.get_last_error()}）")

    def _build_menu(self) -> Optional[int]:
        """在**消息线程**里构建右键菜单，返回 HMENU（由调用方 ``DestroyMenu``）。"""
        with self._lock:
            devices = self._menu_devices
            autostart = self._menu_autostart
            hints = dict(self._menu_hints)

        menu = _user32.CreatePopupMenu()
        if not menu:
            logger.warning("CreatePopupMenu 失败，错误码 %s", ctypes.get_last_error())
            return None
        try:
            self._append(menu, MF_STRING, self._action_id("toggle_show"), "显示主窗口")
            self._append(menu, MF_STRING, self._action_id("settings"), "打开设置…")
            self._append(menu, MF_SEPARATOR, 0, None)

            for kind, label, empty_text in (
                ("output", "输出设备", "（未检测到输出设备）"),
                ("input", "输入设备", "（未检测到输入设备）"),
            ):
                submenu = _user32.CreatePopupMenu()
                if not submenu:
                    raise OSError(
                        f"CreatePopupMenu 失败（Windows 错误码 {ctypes.get_last_error()}）"
                    )
                items = [dev for dev in devices if dev.kind == kind]
                if not items:
                    self._append(submenu, MF_STRING | MF_GRAYED, 0, _menu_text(empty_text))
                for dev in items:
                    text = ("● " if dev.is_default else "   ") + _menu_text(dev.name)
                    hint = hints.get(f"{kind}_{dev.index}")
                    if hint:
                        text += "\t" + _menu_text(hint)
                    self._append(submenu, MF_STRING, self._action_id(f"switch:{kind}:{dev.id}"), text)
                self._append(menu, MF_POPUP, submenu, label)

            self._append(menu, MF_SEPARATOR, 0, None)
            for action, label, hint_key in (
                ("cycle_output", "循环切换输出", "cycle_output"),
                ("cycle_input", "循环切换输入", "cycle_input"),
            ):
                text = label
                hint = hints.get(hint_key)
                if hint:
                    text += "\t" + _menu_text(hint)
                self._append(menu, MF_STRING, self._action_id(action), text)

            self._append(menu, MF_SEPARATOR, 0, None)
            autostart_flags = MF_STRING | (MF_CHECKED if autostart else 0)
            self._append(menu, autostart_flags, self._action_id("autostart_toggle"), "开机自启")
            self._append(menu, MF_SEPARATOR, 0, None)
            self._append(menu, MF_STRING, self._action_id("quit"), "退出")
        except BaseException:
            _user32.DestroyMenu(menu)
            raise
        return menu

    def _show_context_menu(self) -> None:
        """弹出右键菜单（阻塞直到菜单关闭，所以只能在消息线程调用）。"""
        hwnd = self._hwnd
        if not hwnd:
            return
        point = wintypes.POINT()
        _user32.GetCursorPos(ctypes.byref(point))
        menu = self._build_menu()
        if not menu:
            return
        command = 0
        try:
            # Win32 惯例：弹出前把窗口设为前台，弹出后补一条 WM_NULL，否则点菜单外面不消失
            _user32.SetForegroundWindow(hwnd)
            command = int(
                _user32.TrackPopupMenu(
                    menu,
                    TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                    point.x,
                    point.y,
                    0,
                    hwnd,
                    None,
                )
            )
        finally:
            _user32.DestroyMenu(menu)
            _user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        if not command:
            return  # 用户点了菜单外面 / 按 Esc
        action = self._action_for_command_id(command)
        if action is not None:
            self._dispatch(action)

    def _probe_menu(self) -> int:
        """诊断用：构建一次菜单并枚举文本，然后销毁；返回顶层条目数。

        结果放在 ``last_menu_texts`` / ``last_menu_count`` 上，供测试断言菜单结构，
        不显示菜单，因此不会阻塞消息循环。
        """
        menu = self._build_menu()
        if not menu:
            with self._lock:
                self._last_menu_texts = []
                self._last_menu_count = 0
            return 0
        try:
            count = int(_user32.GetMenuItemCount(menu))
            texts = self._collect_menu_texts(menu)
        finally:
            _user32.DestroyMenu(menu)
        with self._lock:
            self._last_menu_count = count
            self._last_menu_texts = texts
        return count

    def _collect_menu_texts(self, menu: int, depth: int = 0) -> List[str]:
        """递归收集菜单项文本（父项 → 子菜单项），深度最多 3 层。"""
        texts: List[str] = []
        count = int(_user32.GetMenuItemCount(menu))
        for position in range(count):
            buffer = ctypes.create_unicode_buffer(256)
            length = _user32.GetMenuStringW(menu, position, buffer, 256, MF_BYPOSITION)
            text = buffer.value if length > 0 else ""
            submenu = _user32.GetSubMenu(menu, position)
            if submenu:
                texts.append(text)
                if depth < 2:
                    texts.extend(self._collect_menu_texts(submenu, depth + 1))
            elif text:
                texts.append(text)
        return texts
