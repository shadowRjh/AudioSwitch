"""全局热键管理（Windows ``RegisterHotKey`` 实现，不使用键盘钩子）。

设计要点：
* 热键在**独立线程**里通过 ``user32.RegisterHotKey(None, id, modifiers, vk)`` 注册，
  随后用 ``GetMessageW`` 消息循环接收 ``WM_HOTKEY``；``stop()`` 通过
  ``PostThreadMessageW(thread_id, WM_QUIT)`` 让循环退出并注销全部热键。
* 不使用 ``SetWindowsHookEx`` 低级键盘钩子——用户机器上的安全软件对钩子敏感。
* 用户回调 ``on_action`` 抛出的任何异常都会被捕获并记录日志，消息循环继续存活。
* 模块导入时无副作用（不注册热键、不创建线程/窗口）。

用法::

    def on_action(action: str) -> None:
        print("触发了", action)

    mgr = HotkeyManager({"cycle_output": "ctrl+alt+o"}, on_action)
    failures = mgr.start()   # [] 表示全部注册成功
    ...
    mgr.stop()
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import logging
import threading
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

__all__ = [
    "HotkeyManager",
    "parse_spec",
    "format_spec",
    "MOD_ALT",
    "MOD_CONTROL",
    "MOD_SHIFT",
    "MOD_WIN",
    "MOD_NOREPEAT",
    "WM_HOTKEY",
    "WM_QUIT",
]

# ---------------------------------------------------------------------------
# Win32 常量
# ---------------------------------------------------------------------------
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000  # 预留：长按热键不重复触发（当前未使用）

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
PM_NOREMOVE = 0x0000

ERROR_HOTKEY_ALREADY_REGISTERED = 1409  # ERROR_HOTKEY_ALREADY_REGISTERED

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# 显式声明参数/返回类型，避免 64 位下句柄被截断。
_user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
_user32.RegisterHotKey.restype = wintypes.BOOL
_user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.UnregisterHotKey.restype = wintypes.BOOL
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
_user32.PostThreadMessageW.argtypes = [
    wintypes.DWORD,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
_user32.PostThreadMessageW.restype = wintypes.BOOL
_kernel32.GetCurrentThreadId.argtypes = []
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD

# ---------------------------------------------------------------------------
# 键名 -> 虚拟键码 / 虚拟键码 -> 展示名
# ---------------------------------------------------------------------------
_MODIFIER_ALIASES: Dict[str, int] = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
    "super": MOD_WIN,
    "meta": MOD_WIN,
}

# 展示顺序固定为 Ctrl、Alt、Shift、Win
_MODIFIER_ORDER: Tuple[Tuple[int, str], ...] = (
    (MOD_CONTROL, "Ctrl"),
    (MOD_ALT, "Alt"),
    (MOD_SHIFT, "Shift"),
    (MOD_WIN, "Win"),
)


def _build_key_tables() -> Tuple[Dict[str, int], Dict[int, str]]:
    """构建 键名->VK 与 VK->展示名 两张表。"""
    lookup: Dict[str, int] = {}

    # 数字 0-9 与字母 a-z（VK 使用大写字母的 ASCII 码）
    for digit in range(10):
        lookup[str(digit)] = 0x30 + digit
    for ch in "abcdefghijklmnopqrstuvwxyz":
        lookup[ch] = ord(ch.upper())

    # 功能键 F1-F24：VK_F1 = 0x70 ... VK_F24 = 0x87
    for index in range(1, 25):
        lookup[f"f{index}"] = 0x6F + index

    named = {
        # 常用控制键
        "space": 0x20,
        "tab": 0x09,
        "esc": 0x1B,
        "escape": 0x1B,
        "enter": 0x0D,
        "return": 0x0D,
        "backspace": 0x08,
        "delete": 0x2E,
        "del": 0x2E,
        "insert": 0x2D,
        "home": 0x24,
        "end": 0x23,
        "pageup": 0x21,
        "pagedown": 0x22,
        "printscreen": 0x2C,
        "pause": 0x13,
        "capslock": 0x14,
        "numlock": 0x90,
        "scrolllock": 0x91,
        # 标点 / 符号（OEM 键）
        "comma": 0xBC,
        "period": 0xBE,
        "dot": 0xBE,
        "minus": 0xBD,
        "plus": 0xBB,
        "equal": 0xBB,
        "slash": 0xBF,
        "backslash": 0xDC,
        "semicolon": 0xBA,
        "apostrophe": 0xDE,
        "quote": 0xDE,
        "backquote": 0xC0,
        "grave": 0xC0,
        "bracketleft": 0xDB,
        "bracketright": 0xDD,
        # 方向键
        "left": 0x25,
        "up": 0x26,
        "right": 0x27,
        "down": 0x28,
        "arrowleft": 0x25,
        "arrowup": 0x26,
        "arrowright": 0x27,
        "arrowdown": 0x28,
        # 媒体键（无需修饰键即可注册）
        "media_play_pause": 0xB3,
        "media_next_track": 0xB0,
        "media_prev_track": 0xB1,
        "media_stop": 0xB2,
        "volume_up": 0xAF,
        "volume_down": 0xAE,
        "volume_mute": 0xAD,
    }
    lookup.update(named)

    display: Dict[int, str] = {}
    for digit in range(10):
        display[0x30 + digit] = str(digit)
    for ch in "abcdefghijklmnopqrstuvwxyz":
        display[ord(ch.upper())] = ch.upper()
    for index in range(1, 25):
        display[0x6F + index] = f"F{index}"
    display.update(
        {
            0x20: "Space",
            0x09: "Tab",
            0x1B: "Esc",
            0x0D: "Enter",
            0x08: "Backspace",
            0x2E: "Delete",
            0x2D: "Insert",
            0x24: "Home",
            0x23: "End",
            0x21: "PageUp",
            0x22: "PageDown",
            0x2C: "PrintScreen",
            0x13: "Pause",
            0x14: "CapsLock",
            0x90: "NumLock",
            0x91: "ScrollLock",
            0xBC: "Comma",
            0xBE: "Period",
            0xBD: "Minus",
            0xBB: "Plus",
            0xBF: "Slash",
            0xDC: "Backslash",
            0xBA: "Semicolon",
            0xDE: "Apostrophe",
            0xC0: "Backquote",
            0xDB: "BracketLeft",
            0xDD: "BracketRight",
            0x25: "Left",
            0x26: "Up",
            0x27: "Right",
            0x28: "Down",
            0xB0: "MediaPrevTrack",
            0xB1: "MediaNextTrack",
            0xB2: "MediaStop",
            0xB3: "MediaPlayPause",
            0xAD: "VolumeMute",
            0xAE: "VolumeDown",
            0xAF: "VolumeUp",
        }
    )
    return lookup, display


_KEY_LOOKUP, _VK_DISPLAY = _build_key_tables()


def parse_spec(spec: str) -> Tuple[int, int]:
    """把 ``"ctrl+alt+shift+1"`` 解析为 ``(modifiers, virtual_key)``。

    modifiers 使用 ``MOD_CONTROL=0x0002 / MOD_ALT=0x0001 / MOD_SHIFT=0x0004 / MOD_WIN=0x0008``
    的组合，返回值可直接传给 ``RegisterHotKey``。

    支持键名：0-9、a-z、f1-f24、space/tab/esc/comma/minus/plus/left/right/up/down
    以及 media_play_pause、volume_up、volume_down、volume_mute 等媒体键。
    修饰键顺序任意、大小写与空格不敏感（``"Ctrl + Alt + F9"`` 亦可）。

    .. note::
        只写一个主键（如 ``"f9"``、``"volume_up"``）也是合法的，此时 modifiers 为 0；
        但把普通字母/数字单独作为全局热键会抢走正常输入，建议始终搭配修饰键。

    非法描述（空串、未知键名、只有修饰键等）抛出 :class:`ValueError`。
    """
    if not isinstance(spec, str):
        raise ValueError(f"热键描述必须是字符串，收到 {type(spec).__name__}")
    raw = spec.strip()
    if not raw:
        raise ValueError("热键描述为空")

    parts = [part.strip().lower() for part in raw.split("+")]
    if any(part == "" for part in parts):
        raise ValueError(f"热键描述格式错误（存在空的键名）：{spec!r}")

    modifiers = 0
    for part in parts[:-1]:
        bit = _MODIFIER_ALIASES.get(part)
        if bit is None:
            raise ValueError(f"无法识别的修饰键 {part!r}（热键：{spec!r}）")
        modifiers |= bit

    key_name = parts[-1]
    if key_name in _MODIFIER_ALIASES:
        raise ValueError(f"热键缺少主键（只有修饰键）：{spec!r}")

    virtual_key = _KEY_LOOKUP.get(key_name)
    if virtual_key is None:
        raise ValueError(f"无法识别的按键 {key_name!r}（热键：{spec!r}）")

    return int(modifiers), int(virtual_key)


def format_spec(spec: str) -> str:
    """把 ``"ctrl+alt+1"`` 格式化为界面展示用的 ``"Ctrl+Alt+1"``。

    无法解析的描述不做异常处理（界面展示不应因此崩溃），原样返回去掉首尾空格后的文本。
    """
    try:
        modifiers, virtual_key = parse_spec(spec)
    except ValueError:
        return str(spec).strip() if spec is not None else ""

    names = [name for bit, name in _MODIFIER_ORDER if modifiers & bit]
    names.append(_VK_DISPLAY.get(virtual_key, f"VK_{virtual_key:#04x}"))
    return "+".join(names)


# ---------------------------------------------------------------------------
# 热键管理器
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class _Plan:
    """一条待注册热键的计划。"""

    action: str
    spec: str
    modifiers: int
    virtual_key: int
    hotkey_id: int


class HotkeyManager:
    """全局热键管理器。

    参数
    ----
    bindings:
        ``{action_id: spec}`` 映射，例如 ``{"cycle_output": "ctrl+alt+o"}``；
        spec 语法见 :func:`parse_spec`。
    on_action:
        ``on_action(action_id)``，在热键消息循环线程中被调用。
        回调实现里不要做耗时操作；抛出的异常会被吞掉并记录日志。

    生命周期
    --------
    ``start()`` 在独立线程注册全部热键并立刻返回失败说明列表（不阻塞运行）；
    ``stop()`` 注销热键并结束线程，可重复调用（幂等），也可在 ``on_action``
    回调里调用（此时只投递退出消息，不会 join 自己）。
    """

    def __init__(self, bindings: Dict[str, str], on_action: Callable[[str], None]) -> None:
        if not callable(on_action):
            raise TypeError("on_action 必须是可调用对象")
        if bindings is None:
            bindings = {}
        if not isinstance(bindings, dict):
            raise TypeError("bindings 必须是 {action_id: spec} 形式字典")

        self._bindings: Dict[str, str] = {str(key): value for key, value in bindings.items()}
        self._on_action = on_action
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._ready = threading.Event()
        self._failures: List[str] = []
        self._registered: Dict[str, int] = {}

    # -- 只读状态 ---------------------------------------------------------
    @property
    def running(self) -> bool:
        """消息循环线程是否存活。"""
        thread = self._thread
        return thread is not None and thread.is_alive()

    @property
    def failures(self) -> List[str]:
        """最近一次 ``start()`` 的失败说明列表（副本）。"""
        return list(self._failures)

    @property
    def registered(self) -> Dict[str, int]:
        """已成功注册的 ``{action_id: hotkey_id}``（副本）。"""
        return dict(self._registered)

    @property
    def thread_id(self) -> Optional[int]:
        """消息循环线程 id（未启动时为 ``None``，供诊断/测试使用）。"""
        return self._thread_id

    # -- 公开接口 ---------------------------------------------------------
    def start(self) -> List[str]:
        """在独立线程注册全部热键，返回注册失败项的可读说明列表。

        全部成功返回 ``[]``；被其他程序占用、重复绑定、spec 非法等情况返回对应中文说明。
        本方法不阻塞调用方，也不抛异常（``bindings`` 本身非法除外）。
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                # 已在运行：重复调用不重复注册，直接返回上次结果
                return list(self._failures)

            plans, failures = self._build_plans()
            self._failures = list(failures)
            self._ready = threading.Event()
            self._thread_id = None
            self._registered = {}

            thread = threading.Thread(
                target=self._run,
                args=(plans,),
                name="AudioSwitch-HotkeyLoop",
                daemon=True,
            )
            self._thread = thread
            ready = self._ready
            thread.start()

        if not ready.wait(3.0):
            logger.error("热键线程启动超时（3 秒内未完成注册）")
            with self._lock:
                self._failures.append("热键线程启动超时，热键可能未生效")
            return list(self._failures)

        return list(self._failures)

    def stop(self) -> None:
        """注销全部热键并结束消息循环线程；幂等，可重复调用。"""
        with self._lock:
            thread = self._thread
            ready = self._ready
        if thread is None:
            return

        # 在 on_action 回调（热键线程自身）里调用 stop()：只投递 WM_QUIT，不能 join 自己
        if thread is threading.current_thread():
            self._post_quit()
            return

        if not ready.wait(2.0):
            logger.warning("等待热键线程就绪超时，仍尝试结束消息循环")
        if thread.is_alive():
            self._post_quit()
        thread.join(timeout=3.0)

        if thread.is_alive():
            logger.warning("热键消息循环线程未在 3 秒内退出，强制注销热键")
            with self._lock:
                for hotkey_id in list(self._registered.values()):
                    try:
                        _user32.UnregisterHotKey(None, hotkey_id)
                    except Exception:  # noqa: BLE001 - 收尾阶段尽力而为
                        logger.debug("强制注销热键 %s 失败", hotkey_id, exc_info=True)

        with self._lock:
            if self._thread is thread:
                self._thread = None
                self._thread_id = None
                self._registered = {}

    # -- 内部实现 ---------------------------------------------------------
    def _build_plans(self) -> Tuple[List[_Plan], List[str]]:
        """在线程启动前完成 spec 解析与重复组合自检，返回 (计划列表, 失败说明)。"""
        plans: List[_Plan] = []
        failures: List[str] = []
        seen: Dict[Tuple[int, int], str] = {}
        next_id = 0

        for action, spec in self._bindings.items():
            action_name = str(action)
            try:
                modifiers, virtual_key = parse_spec(spec)  # type: ignore[arg-type]
            except ValueError as exc:
                failures.append(f"{action_name}：{exc}")
                continue

            key = (modifiers, virtual_key)
            if key in seen:
                failures.append(
                    f"{format_spec(spec)} 重复绑定：动作 {action_name} 与 {seen[key]} 使用了同一组合"
                )
                continue
            seen[key] = action_name

            next_id += 1
            plans.append(
                _Plan(
                    action=action_name,
                    spec=format_spec(spec),
                    modifiers=modifiers,
                    virtual_key=virtual_key,
                    hotkey_id=next_id,
                )
            )
        return plans, failures

    def _run(self, plans: List[_Plan]) -> None:
        """热键线程主体：注册 -> 消息循环 -> 注销。"""
        thread_id = int(_kernel32.GetCurrentThreadId())
        self._thread_id = thread_id
        registered_ids: List[int] = []
        id_to_action: Dict[int, str] = {}

        try:
            # 先创建线程消息队列，保证 stop() 的 PostThreadMessageW 一定能找到目标队列
            peek_msg = wintypes.MSG()
            _user32.PeekMessageW(ctypes.byref(peek_msg), None, 0, 0, PM_NOREMOVE)

            failures = list(self._failures)
            for plan in plans:
                success = _user32.RegisterHotKey(None, plan.hotkey_id, plan.modifiers, plan.virtual_key)
                if success:
                    registered_ids.append(plan.hotkey_id)
                    id_to_action[plan.hotkey_id] = plan.action
                    logger.info("已注册热键 %s -> 动作 %s（id=%s）", plan.spec, plan.action, plan.hotkey_id)
                else:
                    error_code = int(ctypes.get_last_error())
                    if error_code == ERROR_HOTKEY_ALREADY_REGISTERED:
                        failures.append(f"{plan.spec} 已被其他程序占用")
                    else:
                        failures.append(f"{plan.spec} 注册失败（Windows 错误码 {error_code}）")
                    logger.warning("热键 %s 注册失败，错误码 %s", plan.spec, error_code)

            self._registered = {action: hotkey_id for hotkey_id, action in id_to_action.items()}
            self._failures = failures
            self._ready.set()

            self._message_loop(id_to_action)
        except BaseException:  # noqa: BLE001 - 线程不能把异常泄露到主流程
            logger.exception("热键线程异常退出")
            self._ready.set()
        finally:
            for hotkey_id in registered_ids:
                try:
                    _user32.UnregisterHotKey(None, hotkey_id)
                except Exception:  # noqa: BLE001
                    logger.debug("注销热键 %s 失败", hotkey_id, exc_info=True)
            self._ready.set()  # 兜底：避免卡在 wait() 的调用方永久阻塞

    def _message_loop(self, id_to_action: Dict[int, str]) -> None:
        """GetMessageW 消息循环，只处理 WM_HOTKEY；收到 WM_QUIT 返回。"""
        msg = wintypes.MSG()
        while True:
            result = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if result == 0:  # WM_QUIT
                break
            if result == -1:  # 出错
                logger.error("GetMessageW 失败，错误码 %s，热键消息循环退出", ctypes.get_last_error())
                break
            if msg.message != WM_HOTKEY:
                continue

            action = id_to_action.get(int(msg.wParam))
            if action is None:
                continue
            try:
                self._on_action(action)
            except BaseException:  # noqa: BLE001 - 用户回调异常绝不能杀死消息循环
                logger.exception("热键动作 %r 的回调抛出异常（已忽略，消息循环继续）", action)

    def _post_quit(self) -> None:
        """向热键线程投递 WM_QUIT。"""
        thread_id = self._thread_id
        if not thread_id:
            return
        if not _user32.PostThreadMessageW(int(thread_id), WM_QUIT, 0, 0):
            logger.warning("PostThreadMessageW(WM_QUIT) 失败，错误码 %s", ctypes.get_last_error())
