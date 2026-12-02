"""屏幕提示（Toast / OSD）：深色卡片，无边框、置顶、半透明、点击穿透、自动消失。

对外只有一个自由函数 :func:`show`（契约要求），另外提供 :func:`hide` 便于退出时清理。

设计要点：
* **全局只复用一个 Toplevel**：连续调用只更新文字并重置计时器，绝不堆叠。
* 用 ``-alpha`` 做半透明，并用 Win32 扩展样式
  ``WS_EX_TRANSPARENT | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW``
  实现「点击穿透 / 不抢焦点 / 不进 Alt-Tab」。
* 不调用 ``focus_force``，因此不会抢走主窗口焦点。
* 计时器到期后销毁窗口；``master`` 已销毁时静默忽略（只记 debug 日志），不抛异常。
* 模块导入时无副作用（不创建窗口）。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import logging
import threading
import tkinter as tk
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

__all__ = ["show", "hide", "BG_COLOR", "TEXT_COLOR", "ACCENT_COLOR", "DETAIL_COLOR", "FONT_FAMILY", "ALPHA"]

# ---------------------------------------------------------------------------
# 视觉常量（与 GUI 深色主题一致）
# ---------------------------------------------------------------------------
BG_COLOR = "#2a2c33"
TEXT_COLOR = "#e8e9ed"
ACCENT_COLOR = "#4c8dff"
DETAIL_COLOR = "#9aa0ad"
FONT_FAMILY = "Microsoft YaHei UI"
ALPHA = 0.94

# ---------------------------------------------------------------------------
# Win32 扩展样式
# ---------------------------------------------------------------------------
_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_LAYERED = 0x00080000
_WS_EX_NOACTIVATE = 0x08000000

_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010
_HWND_TOPMOST = -1

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowLongW.restype = ctypes.c_long
_user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
_user32.SetWindowLongW.restype = ctypes.c_long
_user32.SetLayeredWindowAttributes.argtypes = [
    wintypes.HWND,
    wintypes.DWORD,
    wintypes.BYTE,
    wintypes.DWORD,
]
_user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
_user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
_user32.SetWindowPos.restype = wintypes.BOOL

_LWA_ALPHA = 0x00000002

# 窗口尺寸约束
_MIN_WIDTH = 300
_MAX_WIDTH = 560
_WRAP_LENGTH = 420
_MARGIN_RIGHT_RATIO = 1.0 / 64.0
_MARGIN_BOTTOM_RATIO = 1.0 / 12.0


class _ToastState:
    """模块级单例状态：复用的 Toplevel 及其子控件、计时器 id。"""

    def __init__(self) -> None:
        self.window: Optional[tk.Toplevel] = None
        self.master: Optional[tk.Misc] = None
        self.after_id: Optional[str] = None
        self.title_label: Optional[tk.Label] = None
        self.detail_label: Optional[tk.Label] = None


_STATE = _ToastState()


# ---------------------------------------------------------------------------
# 公开接口
# ---------------------------------------------------------------------------
def show(master: tk.Misc, text: str, detail: str = "", ms: int = 1800) -> None:
    """在屏幕右下角显示一个无边框、置顶、半透明、点击穿透的短暂提示。

    参数
    ----
    master: 任意 tkinter 控件（通常是 ``tk.Tk`` 主窗口），提示窗口挂在它下面。
    text:   主标题（大号加粗）。
    detail: 次要说明（小号灰色，可空）。
    ms:     自动消失的毫秒数。

    行为约定：
    * 连续调用会**复用同一个** Toplevel：更新文字、重置计时器，不会堆叠；
    * 不抢焦点（不调用 ``focus_force``），不阻塞调用方；
    * 计时器到期后自动销毁，下次调用重新创建；
    * ``master`` 已销毁时静默忽略，不抛异常。

    .. note::
        建议在 GUI 线程调用。若从其他线程（例如热键线程）调用，会尽力通过
        ``master.after(0, ...)`` 转投到 GUI 线程；投递失败只记录日志。
    """
    if master is None:
        return

    if threading.current_thread() is not threading.main_thread():
        try:
            master.after(0, lambda: _show_now(master, text, detail, ms))
        except (tk.TclError, RuntimeError):
            logger.debug("无法把提示投递到 GUI 线程（master 可能已销毁）", exc_info=True)
        return

    _show_now(master, text, detail, ms)


def hide() -> None:
    """立即隐藏并销毁当前提示窗口（幂等，可在程序退出时调用）。"""
    _destroy_window()


# ---------------------------------------------------------------------------
# 内部实现
# ---------------------------------------------------------------------------
def _show_now(master: tk.Misc, text: str, detail: str, ms: int) -> None:
    """在 GUI 线程里真正创建/更新提示窗口并重置计时器。"""
    try:
        window = _ensure_window(master)
        if window is None:
            return
        _apply_content(window, text, detail)
        _place_window(window)
        try:
            window.deiconify()
            window.lift()
        except tk.TclError:
            _destroy_window()
            return
        # 窗口映射后再确认一次扩展样式，确保点击穿透/不激活真正生效
        _make_click_through(window)
        _raise_without_activation(window)
        _schedule_hide(window, ms)
    except tk.TclError:
        logger.debug("显示提示失败（master 可能已销毁），已忽略", exc_info=True)
        _destroy_window()
    except Exception:  # noqa: BLE001 - 提示是附属功能，绝不能影响主流程
        logger.exception("显示提示时出现意外错误，已忽略")
        _destroy_window()


def _ensure_window(master: tk.Misc) -> Optional[tk.Toplevel]:
    """返回可复用的 Toplevel；不存在或已失效时重新创建。"""
    state = _STATE
    window = state.window
    if window is not None:
        alive = False
        try:
            alive = bool(window.winfo_exists())
        except tk.TclError:
            alive = False
        if alive and state.master is master:
            return window
        _destroy_window()

    # ---- 新建窗口 ----
    window = tk.Toplevel(master)
    state.window = window
    state.master = master

    window.withdraw()  # 先隐藏，设置好样式/位置后再显示，避免闪烁与抢焦点
    window.overrideredirect(True)
    window.title("AudioSwitch 提示")
    for attribute, value in (("-topmost", True), ("-alpha", ALPHA), ("-toolwindow", True)):
        try:
            window.attributes(attribute, value)
        except tk.TclError:
            # -toolwindow 等属性并非所有 Tk 构建都支持；失败不影响主要功能
            logger.debug("设置窗口属性 %s 失败", attribute, exc_info=True)
    window.configure(bg=BG_COLOR, bd=0, highlightthickness=0, takefocus=0)

    # 左侧强调条 + 右侧文字区
    outer = tk.Frame(window, bg=BG_COLOR, bd=0, highlightthickness=0)
    outer.pack(fill="both", expand=True)
    accent = tk.Frame(outer, bg=ACCENT_COLOR, width=4, bd=0, highlightthickness=0)
    accent.pack(side="left", fill="y")

    text_frame = tk.Frame(outer, bg=BG_COLOR, bd=0, highlightthickness=0)
    text_frame.pack(side="left", fill="both", expand=True, padx=(14, 20), pady=12)

    title_label = tk.Label(
        text_frame,
        text="",
        font=(FONT_FAMILY, 13, "bold"),
        fg=TEXT_COLOR,
        bg=BG_COLOR,
        anchor="w",
        justify="left",
        wraplength=_WRAP_LENGTH,
        bd=0,
        highlightthickness=0,
    )
    title_label.pack(fill="x")

    detail_label = tk.Label(
        text_frame,
        text="",
        font=(FONT_FAMILY, 9),
        fg=DETAIL_COLOR,
        bg=BG_COLOR,
        anchor="w",
        justify="left",
        wraplength=_WRAP_LENGTH,
        bd=0,
        highlightthickness=0,
    )
    detail_label.pack(fill="x", pady=(3, 0))

    state.title_label = title_label
    state.detail_label = detail_label

    # 未映射时就尝试设置扩展样式（映射后再补一次）
    window.update_idletasks()
    _make_click_through(window)
    return window


def _apply_content(window: tk.Toplevel, text: str, detail: str) -> None:
    """更新标题/说明文字；detail 为空时隐藏该行。"""
    state = _STATE
    title_label = state.title_label
    detail_label = state.detail_label
    if title_label is None or detail_label is None:
        return

    title_label.configure(text="" if text is None else str(text))

    detail_text = "" if detail is None else str(detail)
    if detail_text:
        detail_label.configure(text=detail_text)
        if not detail_label.winfo_manager():
            detail_label.pack(fill="x", pady=(3, 0))
    else:
        detail_label.configure(text="")
        if detail_label.winfo_manager():
            detail_label.pack_forget()

    window.update_idletasks()


def _place_window(window: tk.Toplevel) -> None:
    """按内容尺寸计算窗口大小，并放到屏幕右下角（避开任务栏）。"""
    window.update_idletasks()
    width = int(window.winfo_reqwidth())
    height = int(window.winfo_reqheight())
    width = max(_MIN_WIDTH, min(width, _MAX_WIDTH))
    height = max(height, 48)

    screen_width = int(window.winfo_screenwidth())
    screen_height = int(window.winfo_screenheight())
    margin_x = max(16, int(screen_width * _MARGIN_RIGHT_RATIO))
    margin_y = max(24, int(screen_height * _MARGIN_BOTTOM_RATIO))
    x = max(0, screen_width - width - margin_x)
    y = max(0, screen_height - height - margin_y)
    window.geometry(f"{width}x{height}+{x}+{y}")


def _window_handles(window: tk.Toplevel) -> List[int]:
    """返回提示窗口的顶层包装窗口句柄（Tk 的 ``-alpha`` 作用在包装窗口上）。"""
    handles: List[int] = []
    try:
        frame = window.wm_frame()
        if frame:
            handles.append(int(str(frame), 16))
    except (tk.TclError, ValueError):
        logger.debug("获取 wm_frame 失败", exc_info=True)
    if not handles:
        try:
            handles.append(int(window.winfo_id()))
        except (tk.TclError, ValueError):
            logger.debug("获取 winfo_id 失败", exc_info=True)
    return list(dict.fromkeys(handles))


def _make_click_through(window: tk.Toplevel) -> None:
    """给提示窗口的顶层包装窗口设置 点击穿透/分层/不激活/工具窗口 扩展样式。

    只修改顶层包装窗口（``wm_frame``），**不要**给 Tk 的内容子窗口叠加
    ``WS_EX_LAYERED``：分层窗口若没有 ``SetLayeredWindowAttributes`` 会完全不绘制
    （窗口看起来"隐形"），这正是早期版本提示看不见的原因。
    """
    for handle in _window_handles(window):
        _apply_extended_style(handle)


def _apply_extended_style(hwnd: int) -> None:
    """在原有扩展样式上叠加 TRANSPARENT/NOACTIVATE/TOOLWINDOW，并保证分层窗口可绘制。"""
    try:
        current = int(_user32.GetWindowLongW(wintypes.HWND(hwnd), _GWL_EXSTYLE)) & 0xFFFFFFFF
    except Exception:  # noqa: BLE001
        return

    wanted = current | _WS_EX_TRANSPARENT | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW
    added_layered = False
    if not wanted & _WS_EX_LAYERED:
        wanted |= _WS_EX_LAYERED
        added_layered = True

    if wanted != current:
        try:
            _user32.SetWindowLongW(wintypes.HWND(hwnd), _GWL_EXSTYLE, wanted)
        except Exception:  # noqa: BLE001
            logger.debug("设置窗口扩展样式失败（hwnd=%s）", hwnd, exc_info=True)
            return

    if added_layered:
        # 新加 WS_EX_LAYERED 的窗口必须设置透明度属性，否则不会被绘制
        try:
            _user32.SetLayeredWindowAttributes(
                wintypes.HWND(hwnd), 0, int(round(ALPHA * 255)), _LWA_ALPHA
            )
        except Exception:  # noqa: BLE001
            logger.debug("设置分层窗口 alpha 失败（hwnd=%s）", hwnd, exc_info=True)


def _raise_without_activation(window: tk.Toplevel) -> None:
    """在不抢焦点的前提下把提示窗口置顶（SetWindowPos + SWP_NOACTIVATE）。"""
    for handle in _window_handles(window):
        try:
            _user32.SetWindowPos(
                wintypes.HWND(handle),
                wintypes.HWND(_HWND_TOPMOST),
                0,
                0,
                0,
                0,
                _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
            )
        except Exception:  # noqa: BLE001
            logger.debug("SetWindowPos 置顶提示窗口失败（hwnd=%s）", handle, exc_info=True)


def _schedule_hide(window: tk.Toplevel, ms: int) -> None:
    """重置自动消失计时器。"""
    _cancel_hide()
    try:
        delay = max(200, int(ms))
    except (TypeError, ValueError):
        delay = 1800
    try:
        _STATE.after_id = window.after(delay, _hide)
    except tk.TclError:
        _STATE.after_id = None


def _cancel_hide() -> None:
    """取消尚未触发的自动消失计时器。"""
    state = _STATE
    after_id = state.after_id
    state.after_id = None
    if after_id is None:
        return
    window = state.window
    if window is None:
        return
    try:
        window.after_cancel(after_id)
    except tk.TclError:
        pass


def _hide() -> None:
    """计时器回调：销毁提示窗口。"""
    _STATE.after_id = None
    _destroy_window()


def _destroy_window() -> None:
    """销毁并清理提示窗口（幂等）。"""
    _cancel_hide()
    state = _STATE
    window = state.window
    state.window = None
    state.master = None
    state.title_label = None
    state.detail_label = None
    if window is not None:
        try:
            window.destroy()
        except tk.TclError:
            pass


def _active_window() -> Optional[tk.Toplevel]:
    """返回当前存活的提示窗口（测试/调试用）；没有则返回 None。"""
    window = _STATE.window
    if window is None:
        return None
    try:
        if window.winfo_exists():
            return window
    except tk.TclError:
        pass
    return None
