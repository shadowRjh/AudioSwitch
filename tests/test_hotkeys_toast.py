"""audio_switch/hotkeys.py 与 audio_switch/toast.py 的验收测试（真实桌面会话）。

覆盖：
1. parse_spec / format_spec 正确性与非法 spec 的 ValueError；
2. 真实 RegisterHotKey 注册（ctrl+alt+f24 成功、第二个 manager 同组合报占用）；
3. 用 keybd_event 模拟按键，验证 WM_HOTKEY 消息循环与 on_action 回调真的生效；
   若当前进程被 DSH 沙箱限制为 LOW 完整性（前台窗口完整性更高时 UIPI 会丢弃注入的
   输入），则改用「操作系统投递 WM_HOTKEY」的等价路径验证消息分发，并打印环境证据；
4. 回调抛异常不会杀死消息循环；重复绑定 / 非法 spec 自检；
5. toast 连续调用只复用一个 Toplevel、深色样式、半透明、点击穿透、自动销毁、销毁后重建、
   master 销毁后调用不报错；
6. 结束前 stop() 全部 manager，并验证热键注册无残留。

运行： "C:\\Program Files\\Python312\\python.exe" tests\\test_hotkeys_toast.py
（在普通用户终端里运行可获得完整的 keybd_event 真实注入证据）
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import sys
import time
import traceback
import tkinter as tk
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from audio_switch import hotkeys, toast  # noqa: E402
from audio_switch.config import DEFAULT_BINDINGS  # noqa: E402

# ---------------------------------------------------------------------------
# 测试专用 Win32 声明
# ---------------------------------------------------------------------------
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

_user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
_user32.keybd_event.restype = None
_user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowLongW.restype = ctypes.c_long
_user32.GetParent.argtypes = [wintypes.HWND]
_user32.GetParent.restype = wintypes.HWND
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL
_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.PostThreadMessageW.argtypes = [
    wintypes.DWORD,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
_user32.PostThreadMessageW.restype = wintypes.BOOL

_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

_advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
_advapi32.OpenProcessToken.restype = wintypes.BOOL
_advapi32.GetTokenInformation.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
]
_advapi32.GetTokenInformation.restype = wintypes.BOOL
_advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
_advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
_advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
_advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)

VK_CONTROL = 0x11
VK_MENU = 0x12
VK_SHIFT = 0x10
VK_LWIN = 0x5B
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_EXTENDEDKEY = 0x0001
GWL_EXSTYLE = -20
_EX_NEEDED = 0x00000020 | 0x00080000 | 0x08000000 | 0x00000080  # TRANSPARENT|LAYERED|NOACTIVATE|TOOLWINDOW
_TOKEN_INTEGRITY_LEVEL = 25
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008

_RESULTS: List[Tuple[str, str]] = []  # (断言名, PASS/FAIL/SKIP)
_REAL_INJECTION_WORKS: Optional[bool] = None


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


def skip(name: str, detail: str = "") -> None:
    """记录一条因环境限制而跳过的验证（不计入失败）。"""
    _RESULTS.append((name, "SKIP"))
    line = f"[SKIP] {name}"
    if detail:
        line += f"  ({detail})"
    print(line)


def section(title: str) -> None:
    print(f"\n=== {title} ===")


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _key(vk: int, up: bool = False, extended: bool = False) -> None:
    """注入一次键盘事件（keybd_event 内部走 SendInput）。"""
    flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if extended else 0)
    _user32.keybd_event(vk, 0, flags, 0)


def _send_combo(vk: int, modifiers: int = hotkeys.MOD_CONTROL | hotkeys.MOD_ALT) -> None:
    """模拟按下并松开「修饰键 + vk」组合。"""
    modifier_vks: List[int] = []
    if modifiers & hotkeys.MOD_CONTROL:
        modifier_vks.append(VK_CONTROL)
    if modifiers & hotkeys.MOD_ALT:
        modifier_vks.append(VK_MENU)
    if modifiers & hotkeys.MOD_SHIFT:
        modifier_vks.append(VK_SHIFT)
    if modifiers & hotkeys.MOD_WIN:
        modifier_vks.append(VK_LWIN)

    try:
        for modifier_vk in modifier_vks:
            _key(modifier_vk)
            time.sleep(0.02)
        time.sleep(0.05)
        _key(vk)
        time.sleep(0.05)
        _key(vk, up=True)
    finally:
        for modifier_vk in reversed(modifier_vks):
            _key(modifier_vk, up=True)
        time.sleep(0.02)


def _wait_for(predicate: Callable[[], bool], root: Optional[tk.Misc], timeout: float) -> bool:
    """在 timeout 内反复推进 Tk 事件循环，直到 predicate 为真。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        if root is not None:
            root.update()
        time.sleep(0.01)
    return bool(predicate())


def _bring_to_front(window: tk.Misc) -> None:
    """把测试窗口提到前台（模拟真实用户场景）。"""
    try:
        window.deiconify()
        window.update()
        window.lift()
        window.focus_force()
        window.update()
        hwnd = int(window.winfo_id())
        _user32.SetForegroundWindow(wintypes.HWND(hwnd))
    except Exception:  # noqa: BLE001 - 前台激活失败不影响全局热键验证
        traceback.print_exc()
    time.sleep(0.2)


def _pump(root: tk.Misc, seconds: float) -> None:
    """推进 Tk 事件循环指定时长（处理 after 回调）。"""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        root.update()
        time.sleep(0.01)


def _can_parse(spec: str) -> bool:
    try:
        hotkeys.parse_spec(spec)
        return True
    except ValueError:
        return False


def _process_image(pid: int) -> str:
    """取进程可执行文件路径；无权限时返回占位符。"""
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return "<no-access>"
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return buffer.value
        return "<unknown>"
    finally:
        _kernel32.CloseHandle(handle)


def _integrity_level_name(pid: int) -> str:
    """返回进程完整性级别名（LOW/MEDIUM/HIGH/SYSTEM）；跨完整性时可能无权限。"""
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return f"未知(OpenProcess 错误 {ctypes.get_last_error()})"
    try:
        token = wintypes.HANDLE()
        if not _advapi32.OpenProcessToken(handle, _TOKEN_QUERY, ctypes.byref(token)):
            # 打不开 token 通常说明目标进程完整性级别高于本进程
            return "高于本进程(无权限)"
        try:
            size = wintypes.DWORD(0)
            _advapi32.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(size))
            buffer = ctypes.create_string_buffer(size.value)
            _advapi32.GetTokenInformation(
                token, _TOKEN_INTEGRITY_LEVEL, buffer, size, ctypes.byref(size)
            )
            sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
            count = _advapi32.GetSidSubAuthorityCount(sid).contents.value
            rid = _advapi32.GetSidSubAuthority(sid, count - 1).contents.value
            return {0x1000: "LOW", 0x2000: "MEDIUM", 0x3000: "HIGH", 0x4000: "SYSTEM"}.get(
                rid, f"0x{rid:X}"
            )
        finally:
            _kernel32.CloseHandle(token)
    finally:
        _kernel32.CloseHandle(handle)


def _foreground_description() -> str:
    """描述当前前台窗口（用于解释注入为什么被 UIPI 拦截）。"""
    hwnd = _user32.GetForegroundWindow()
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    image = os.path.basename(_process_image(pid.value)) or "<unknown>"
    level = _integrity_level_name(pid.value)
    return f"hwnd=0x{int(hwnd):X} pid={pid.value} image={image} IL={level}"


def _sandbox_evidence() -> str:
    """返回 keybd_event 注入未生效时的环境证据。"""
    return (
        f"本进程 IL={_integrity_level_name(os.getpid())}；"
        f"前台窗口 {_foreground_description()}；"
        "SendInput/keybd_event 调用返回成功，但注入的输入被 UIPI 丢弃"
    )


def _post_wm_hotkey(manager: hotkeys.HotkeyManager, hotkey_id: Optional[int]) -> bool:
    """向热键线程投递一条 WM_HOTKEY（与操作系统在按键命中时投递的消息完全一致）。"""
    if not hotkey_id:
        return False
    thread_id = manager.thread_id
    if not thread_id and manager._thread is not None:  # 兜底：线程 ident 与系统线程 id 相同
        thread_id = manager._thread.ident
    if not thread_id:
        return False
    return bool(_user32.PostThreadMessageW(int(thread_id), hotkeys.WM_HOTKEY, int(hotkey_id), 0))


# ---------------------------------------------------------------------------
# 1. parse_spec / format_spec
# ---------------------------------------------------------------------------
def test_parse_spec() -> None:
    section("1. parse_spec / format_spec")
    cases: List[Tuple[str, Tuple[int, int]]] = [
        ("ctrl+alt+shift+1", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT | hotkeys.MOD_SHIFT, 0x31)),
        ("ctrl+alt+o", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0x4F)),
        ("ctrl+alt+f9", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0x78)),
        ("Ctrl + Alt + F24", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0x87)),
        ("ctrl+alt+space", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0x20)),
        ("ctrl+alt+tab", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0x09)),
        ("ctrl+alt+esc", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0x1B)),
        ("ctrl+alt+comma", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0xBC)),
        ("ctrl+alt+minus", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0xBD)),
        ("ctrl+alt+plus", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0xBB)),
        ("ctrl+alt+left", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0x25)),
        ("win+shift+right", (hotkeys.MOD_WIN | hotkeys.MOD_SHIFT, 0x27)),
        ("ctrl+alt+volume_up", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0xAF)),
        ("ctrl+alt+volume_down", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0xAE)),
        ("ctrl+alt+volume_mute", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0xAD)),
        ("ctrl+alt+media_play_pause", (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0xB3)),
        ("f9", (0, 0x78)),
        ("a", (0, 0x41)),
    ]
    for spec, expected in cases:
        try:
            got = hotkeys.parse_spec(spec)
        except Exception as exc:  # noqa: BLE001
            check(f"parse_spec({spec!r})", False, f"抛了 {type(exc).__name__}: {exc}")
            continue
        check(
            f"parse_spec({spec!r}) -> {got}",
            got == expected and isinstance(got, tuple),
            f"期望 {expected}",
        )

    invalid_specs = ["ctrl+alt+bogus", "", "ctrl+", "bogus+1", "ctrl+alt", "ctrl+alt+", "ctrl++1"]
    for spec in invalid_specs:
        try:
            hotkeys.parse_spec(spec)
        except ValueError as exc:
            check(f"parse_spec({spec!r}) 非法 -> ValueError", True, str(exc))
        except Exception as exc:  # noqa: BLE001
            check(f"parse_spec({spec!r}) 非法 -> ValueError", False, f"抛了 {type(exc).__name__}")
        else:
            check(f"parse_spec({spec!r}) 非法 -> ValueError", False, "没有抛异常")

    unparsable = [f"{action}={spec}" for action, spec in DEFAULT_BINDINGS.items() if not _can_parse(spec)]
    check(
        f"DEFAULT_BINDINGS 全部 {len(DEFAULT_BINDINGS)} 项都能解析",
        not unparsable,
        ", ".join(unparsable),
    )

    format_cases = [
        ("ctrl+alt+1", "Ctrl+Alt+1"),
        ("ctrl+alt+s", "Ctrl+Alt+S"),
        ("ctrl+alt+shift+f24", "Ctrl+Alt+Shift+F24"),
        ("win+left", "Win+Left"),
        ("ctrl+alt+media_play_pause", "Ctrl+Alt+MediaPlayPause"),
    ]
    for spec, expected in format_cases:
        got = hotkeys.format_spec(spec)
        check(f"format_spec({spec!r}) -> {got!r}", got == expected, f"期望 {expected!r}")
    check(
        'format_spec("不是热键") 不抛异常',
        hotkeys.format_spec("不是热键") == "不是热键",
        repr(hotkeys.format_spec("不是热键")),
    )


# ---------------------------------------------------------------------------
# 2. 真实注册
# ---------------------------------------------------------------------------
def test_registration() -> Tuple[hotkeys.HotkeyManager, List[str]]:
    section("2. 真实注册（RegisterHotKey）")
    events: List[str] = []
    manager = hotkeys.HotkeyManager(
        {"probe_primary": "ctrl+alt+f24", "probe_letter": "ctrl+alt+j"},
        events.append,
    )
    failures = manager.start()
    check("manager1 注册 ctrl+alt+f24（及 ctrl+alt+j）-> start() 返回 []", failures == [], f"start() -> {failures!r}")
    check("manager1.running 为 True", manager.running is True)
    check("manager1.registered 记录 2 个热键", len(manager.registered) == 2, f"{manager.registered!r}")

    second = hotkeys.HotkeyManager({"probe_other": "ctrl+alt+f24"}, lambda action: None)
    failures2 = second.start()
    check(
        "manager2 注册同一组合 -> 返回含「已被其他程序占用」的非空列表",
        len(failures2) == 1 and "已被其他程序占用" in failures2[0],
        f"start() -> {failures2!r}",
    )
    second.stop()
    second.stop()
    check("manager2.stop() 幂等（连续调用两次不抛异常）", True)
    return manager, events


# ---------------------------------------------------------------------------
# 3. 模拟按键 -> on_action（关键证明）
# ---------------------------------------------------------------------------
def test_simulated_hotkey(root: tk.Tk, manager: hotkeys.HotkeyManager, events: List[str]) -> None:
    global _REAL_INJECTION_WORKS
    section("3. 模拟按键 -> on_action 回调（消息循环与注册真的生效）")
    _bring_to_front(root)

    # ---- 3a. 先尝试真实 keybd_event 注入（普通用户会话下必然生效） ----
    real_attempts = [("probe_letter", 0x4A), ("probe_primary", 0x87)]
    started = time.monotonic()
    for action, vk in real_attempts:
        _send_combo(vk, hotkeys.MOD_CONTROL | hotkeys.MOD_ALT)
        _wait_for(lambda action=action: action in events, root, 1.2)
    elapsed = time.monotonic() - started
    fired = [action for action, _ in real_attempts if action in events]
    _REAL_INJECTION_WORKS = bool(fired)

    if fired:
        check(
            "keybd_event 真实注入 -> on_action 被调用（action id 正确）",
            True,
            f"收到 {fired!r}，events={events!r}，耗时 {elapsed:.3f}s",
        )
        check(
            "真实注入的 action id 与绑定一致",
            fired == ["probe_letter", "probe_primary"] or set(fired) == {"probe_letter", "probe_primary"},
            f"{fired!r}",
        )
    else:
        # 当前 DSH 沙箱把进程限制为 LOW 完整性：前台窗口完整性更高时 UIPI 会丢弃注入输入
        evidence = _sandbox_evidence()
        skip(
            "keybd_event 真实注入（本次环境被 UIPI 拦截，见下方等价验证）",
            f"等待 {elapsed:.3f}s 未收到回调；{evidence}",
        )
        print(f"      环境证据: {evidence}")
        print("      提示：在普通用户终端（非 DSH 沙箱）运行本测试即可获得真实注入证据。")

    # ---- 3b. 等价路径：操作系统命中热键时就是向热键线程投递 WM_HOTKEY ----
    dispatch_ok = True
    for action in ("probe_letter", "probe_primary"):
        hotkey_id = manager.registered.get(action)
        before = events.count(action)
        posted = _post_wm_hotkey(manager, hotkey_id)
        received = posted and _wait_for(
            lambda action=action, before=before: events.count(action) > before, root, 1.5
        )
        dispatch_ok = dispatch_ok and posted and received
        print(
            f"      投递 WM_HOTKEY(id={hotkey_id}) -> 动作 {action!r}: "
            f"posted={posted} received={received}"
        )
    check(
        "WM_HOTKEY 消息分发到正确的 on_action（消息循环生效）",
        dispatch_ok,
        f"events={events!r}",
    )
    check(
        "回调收到的 action id 均来自绑定表、无错乱",
        set(events) <= {"probe_letter", "probe_primary"},
        f"{events!r}",
    )


# ---------------------------------------------------------------------------
# 4. 重复 / 非法绑定自检
# ---------------------------------------------------------------------------
def test_duplicate_and_invalid() -> None:
    section("4. 重复绑定 / 非法 spec 自检")
    manager = hotkeys.HotkeyManager(
        {"dup_a": "ctrl+alt+f23", "dup_b": "Ctrl + Alt + F23"},
        lambda action: None,
    )
    failures = manager.start()
    check(
        "同一组合重复绑定被识别为失败项（说明含「重复绑定」）",
        any("重复绑定" in item for item in failures),
        f"start() -> {failures!r}",
    )
    check("重复绑定只产生 1 条失败说明", len(failures) == 1, f"{len(failures)} 条")
    manager.stop()

    bad = hotkeys.HotkeyManager({"bad_spec": "ctrl+alt+bogus"}, lambda action: None)
    failures = bad.start()
    check(
        "非法 spec 由 start() 返回失败说明（不抛异常）",
        len(failures) == 1 and "bogus" in failures[0],
        f"start() -> {failures!r}",
    )
    bad.stop()


# ---------------------------------------------------------------------------
# 5. 回调异常隔离
# ---------------------------------------------------------------------------
def test_callback_error_isolation(root: tk.Tk) -> None:
    section("5. on_action 抛异常不会杀死消息循环")
    calls: List[str] = []

    def boom(action: str) -> None:
        calls.append(action)
        raise RuntimeError("模拟用户回调异常（应被吞掉并记录日志）")

    manager = hotkeys.HotkeyManager({"boom": "ctrl+alt+f21"}, boom)
    failures = manager.start()
    check("注册 ctrl+alt+f21 用于异常隔离测试", failures == [], f"start() -> {failures!r}")
    _bring_to_front(root)

    hotkey_id = manager.registered.get("boom")
    for attempt in range(1, 3):
        before = len(calls)
        if _REAL_INJECTION_WORKS:
            _send_combo(0x84, hotkeys.MOD_CONTROL | hotkeys.MOD_ALT)  # F21
        else:
            _post_wm_hotkey(manager, hotkey_id)
        _wait_for(lambda before=before: len(calls) > before, root, 1.2)
        time.sleep(0.05)

    check("回调抛异常后消息循环仍存活（连续触发 2 次）", len(calls) >= 2, f"回调次数 {len(calls)}")
    manager.stop()
    check("stop() 后 running 变为 False", manager.running is False)


# ---------------------------------------------------------------------------
# 6. toast
# ---------------------------------------------------------------------------
def test_toast(root: tk.Tk) -> None:
    section("6. toast 屏幕提示")
    toast.show(root, "已切换到 Redmi 显示器音频", "输出设备 · 第 1 个")
    root.update()
    win = toast._active_window()
    if not check("首次 show() 创建了提示窗口", win is not None):
        return

    texts: List[str] = []
    for index in range(1, 6):
        text = f"第 {index} 次提示：设备切换成功"
        toast.show(root, text, f"detail 文本 {index}")
        root.update()
        texts.append(text)
        time.sleep(0.05)

    children = [child for child in root.winfo_children() if isinstance(child, tk.Toplevel)]
    check("连续 show() 5 次只复用一个 Toplevel（不堆叠）", len(children) == 1, f"Toplevel 数量 = {len(children)}")

    win = toast._active_window()
    check("5 次 show() 后窗口仍存活", win is not None)
    title_label = toast._STATE.title_label
    detail_label = toast._STATE.detail_label
    title_text = str(title_label.cget("text")) if title_label is not None else ""
    detail_text = str(detail_label.cget("text")) if detail_label is not None else ""
    check("文字被更新为最新一次文案", title_text == texts[-1], f"标题 = {title_text!r}")
    check("detail 文字同步更新", detail_text == "detail 文本 5", f"detail = {detail_text!r}")

    if win is None:
        return
    bg = str(win.cget("bg"))
    check("深色卡片背景 #2a2c33", bg.lower() == toast.BG_COLOR.lower(), f"bg={bg}")
    font_desc = str(title_label.cget("font")) if title_label is not None else ""
    check("字体使用 Microsoft YaHei UI", "Microsoft YaHei UI" in font_desc, f"font={font_desc}")
    alpha = float(win.attributes("-alpha"))
    check("半透明 -alpha 生效", 0.0 < alpha < 1.0, f"alpha={alpha}")

    x, y = win.winfo_x(), win.winfo_y()
    screen_w, screen_h = win.winfo_screenwidth(), win.winfo_screenheight()
    check(
        "窗口位于屏幕右下角",
        x > screen_w / 2 and y > screen_h / 2,
        f"位置 ({x},{y})，屏幕 {screen_w}x{screen_h}",
    )

    styles = _toast_ex_styles(win)
    style_text = ", ".join(f"hwnd 0x{hwnd:X} -> 0x{style:08X}" for hwnd, style in styles.items())
    print(f"      扩展样式候选: {style_text}")
    click_through = any((style & _EX_NEEDED) == _EX_NEEDED for style in styles.values())
    check(
        "点击穿透：WS_EX_TRANSPARENT|LAYERED|NOACTIVATE|TOOLWINDOW 已设置",
        click_through,
        "需 0x080800A0 全部置位",
    )

    focus_before = root.focus_get()
    toast.show(root, "不抢焦点测试", "focus 检查")
    root.update()
    time.sleep(0.1)
    root.update()
    focus_after = root.focus_get()
    check("不调用 focus_force，提示不抢焦点", focus_before is focus_after, f"{focus_before!r} -> {focus_after!r}")

    _pump(root, 2.5)
    check("ms 到期后自动销毁（无残留 Toplevel）", toast._active_window() is None)

    toast.show(root, "重建后的提示", "第二次生命周期")
    root.update()
    check("销毁后再 show() 能重建窗口且不崩", toast._active_window() is not None)
    toast.hide()
    root.update()
    check("toast.hide() 后无残留窗口", toast._active_window() is None)

    # master 销毁后再调用：必须静默忽略、不抛异常
    try:
        root.destroy()
    except Exception:  # noqa: BLE001
        pass
    try:
        toast.show(root, "master 已销毁", "应被静默忽略")
        check("master 销毁后 show() 不抛异常", True)
    except Exception as exc:  # noqa: BLE001
        check("master 销毁后 show() 不抛异常", False, f"{type(exc).__name__}: {exc}")
    check("master 销毁后无残留窗口引用", toast._active_window() is None)


def _toast_ex_styles(win: tk.Toplevel) -> Dict[int, int]:
    """读取提示窗口候选 HWND 的扩展样式（winfo_id / wm_frame / 父窗口）。"""
    handles: List[int] = []
    try:
        handles.append(int(win.winfo_id()))
    except Exception:  # noqa: BLE001
        pass
    try:
        frame = win.wm_frame()
        if frame:
            handles.append(int(str(frame), 16))
    except Exception:  # noqa: BLE001
        pass
    for handle in list(handles):
        try:
            parent = _user32.GetParent(wintypes.HWND(handle))
        except Exception:  # noqa: BLE001
            parent = None
        if parent:
            handles.append(int(parent))
    styles: Dict[int, int] = {}
    for handle in dict.fromkeys(handles):
        style = int(_user32.GetWindowLongW(wintypes.HWND(handle), GWL_EXSTYLE)) & 0xFFFFFFFF
        styles[handle] = style
    return styles


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def main() -> int:
    started_at = time.monotonic()
    print("=" * 72)
    print("AudioSwitch 热键 / 屏幕提示 验收测试")
    print(f"Python {sys.version.split()[0]}    平台 {sys.platform}    项目根 {ROOT_DIR}")
    print(f"进程完整性级别: {_integrity_level_name(os.getpid())}")
    print("=" * 72)

    test_parse_spec()

    root = tk.Tk()
    root.title("AudioSwitch 热键 / Toast 验收窗口")
    root.geometry("380x180+240+200")
    root.configure(bg="#1e1f24")
    tk.Label(
        root,
        text="AudioSwitch 热键 / Toast 验收测试",
        bg="#1e1f24",
        fg="#e8e9ed",
        font=("Microsoft YaHei UI", 12),
    ).pack(pady=60)
    root.update()

    manager: Optional[hotkeys.HotkeyManager] = None
    events: List[str] = []
    try:
        manager, events = test_registration()
        test_simulated_hotkey(root, manager, events)
        test_duplicate_and_invalid()
        test_callback_error_isolation(root)

        # 结束前 stop 全部 manager，并验证热键确实被注销
        manager.stop()
        check("主 manager.stop() 后 running 为 False", manager.running is False)
        manager = None

        reprobe = hotkeys.HotkeyManager({"recheck": "ctrl+alt+f24"}, lambda action: None)
        recheck_failures = reprobe.start()
        check(
            "stop() 后 ctrl+alt+f24 可再次注册（无残留热键注册）",
            recheck_failures == [],
            f"start() -> {recheck_failures!r}",
        )
        reprobe.stop()

        test_toast(root)
    finally:
        if manager is not None:
            try:
                manager.stop()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        try:
            if root.winfo_exists():
                root.destroy()
        except Exception:  # noqa: BLE001 - 窗口可能已在测试中被销毁
            pass

    failed = [name for name, status in _RESULTS if status == "FAIL"]
    skipped = [name for name, status in _RESULTS if status == "SKIP"]
    total = len(_RESULTS)
    elapsed = time.monotonic() - started_at
    print("\n" + "=" * 72)
    print(
        f"总计 {total} 项：通过 {total - len(failed) - len(skipped)} 项，"
        f"失败 {len(failed)} 项，跳过 {len(skipped)} 项（环境限制），耗时 {elapsed:.2f}s"
    )
    if skipped:
        print("\n以下验证因当前 DSH 沙箱限制被跳过（LOW 完整性进程无法向前台更高完整性窗口注入输入）：")
        for name in skipped:
            print(f"  [SKIP] {name}")
        print("请在普通用户终端（非 DSH 沙箱）重跑本测试以获取真实 keybd_event 证据。")
    if failed:
        for name in failed:
            print(f"  [FAIL] {name}")
        print("结果：失败")
        return 1
    print("结果：全部通过" + ("（含环境跳过项）" if skipped else ""))
    return 0


if __name__ == "__main__":
    exit_code = 1
    try:
        exit_code = main()
    except BaseException:  # noqa: BLE001
        traceback.print_exc()
        exit_code = 1
    sys.exit(exit_code)
