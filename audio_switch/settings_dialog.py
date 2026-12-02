"""热键自定义 + 开机自启设置窗口。

独立 ``tkinter.Toplevel``：**不 import app**，只通过构造时传入的 ``controller``
调用契约里的方法（``docs/CONTRACT-v2.md`` 第 3 节）：

    controller.apply_hotkeys(bindings) -> list[str]   # 失败项说明列表，[] 表示成功
    controller.get_autostart() -> bool
    controller.set_autostart(enabled) -> list[str]
    controller.open_settings()                        # 其他窗口用，这里不用

界面要点：
- 四个分组「输出设备 / 输入设备 / 切换与窗口 / 程序」，共 22 个动作（与
  ``config.DEFAULT_BINDINGS`` 一一对应）；
- 每行 = 动作说明 + 当前热键按钮（点击进入录制态「按下组合键…」）+「清除」；
- 录制修饰键用 ``GetAsyncKeyState`` 读物理键状态（Tk ``event.state`` 位在不同版本
  不一致，不依赖它），主键用 ``event.keysym`` 映射成小写 spec，再用
  ``hotkeys.parse_spec()`` 校验；纯修饰键不落定；
- 重复 / 非法组合：行内红字 + 底部红色汇总 +「保存并应用」禁用；
- 保存失败（``apply_hotkeys`` 返回非空列表）时红字展示失败项且**不关闭**窗口；
- 关闭窗口 / Esc = 取消（不保存）；录制中按 Esc 只取消录制；
- 模块顶层无副作用，import 不会建窗口。
"""

from __future__ import annotations

import ctypes
import re
import tkinter
from tkinter import font as tkfont
from typing import Any, Callable, Iterable

from . import gui as _gui
from . import hotkeys as _hotkeys
from .config import DEFAULT_BINDINGS

__all__ = [
    "HotkeySettingsDialog",
    "ACTION_GROUPS",
    "ACTION_COUNT",
    "DIALOG_TITLE",
    "ROW_HEIGHT",
]

# --------------------------------------------------------------------- 色板
# 复用主窗口的深色主题（只读取 gui 里的常量，不反向依赖、不 import app）。
BG = _gui.BG
SURFACE = _gui.SURFACE
SURFACE_HOVER = _gui.SURFACE_HOVER
SURFACE_BORDER = _gui.SURFACE_BORDER
TEXT = _gui.TEXT
TEXT_MUTED = _gui.TEXT_MUTED
TEXT_FAINT = _gui.TEXT_FAINT
ACCENT = _gui.ACCENT
ACCENT_HOVER = _gui.ACCENT_HOVER
ACCENT_SOFT = _gui.ACCENT_SOFT
ACCENT_TEXT = _gui.ACCENT_TEXT
DANGER_BG = _gui.DANGER_BG
DANGER_BORDER = _gui.DANGER_BORDER
DANGER_TEXT = _gui.DANGER_TEXT
WHITE = _gui.WHITE
FONT_FAMILY = _gui.FONT_FAMILY

# --------------------------------------------------------------------- 尺寸
DIALOG_TITLE = "设置 · AudioSwitch"
DIALOG_SIZE = (560, 640)
MIN_DIALOG_WIDTH = 480
MIN_DIALOG_HEIGHT = 520
ROW_HEIGHT = 30
_BUTTON_WIDTH_CHARS = 20
_RECORDING_TEXT = "按下组合键…"

# --------------------------------------------------------------------- 动作表
#: 分组定义：(分组标题, 分组说明, ((action_id, 中文说明), ...))
#: 顺序与 ``config.DEFAULT_BINDINGS`` 保持一致，合计 22 个动作。
ACTION_GROUPS: tuple[
    tuple[str, str, tuple[tuple[str, str], ...]], ...
] = (
    (
        "输出设备",
        "绑定到第 N 个输出设备",
        tuple((f"output_{index}", f"切换到输出设备 {index}") for index in range(1, 10)),
    ),
    (
        "输入设备",
        "绑定到第 N 个输入设备",
        tuple((f"input_{index}", f"切换到输入设备 {index}") for index in range(1, 10)),
    ),
    (
        "切换与窗口",
        "循环切换与窗口显隐",
        (
            ("toggle_show", "显示 / 隐藏主窗口"),
            ("cycle_output", "循环切换输出设备"),
            ("cycle_input", "循环切换输入设备"),
        ),
    ),
    (
        "程序",
        "退出与开机启动",
        (("quit", "退出程序"),),
    ),
)

#: 动作总数（应为 22：9 输出 + 9 输入 + 3 切换 + 1 程序）
ACTION_COUNT = sum(len(actions) for _title, _hint, actions in ACTION_GROUPS)

# --------------------------------------------------------------------- 键名映射
#: ``event.keysym``（小写）-> ``hotkeys.parse_spec`` 认识的主键名
_KEYSYM_ALIASES: dict[str, str] = {
    "space": "space",
    "tab": "tab",
    "escape": "esc",
    "esc": "esc",
    "return": "enter",
    "enter": "enter",
    "backspace": "backspace",
    "delete": "delete",
    "del": "delete",
    "insert": "insert",
    "comma": "comma",
    "period": "period",
    "dot": "period",
    "minus": "minus",
    "equal": "plus",   # = 与 + 在 RegisterHotKey 里是同一个 OEM 键
    "plus": "plus",
    "slash": "slash",
    "backslash": "backslash",
    "semicolon": "semicolon",
    "apostrophe": "apostrophe",
    "quote": "apostrophe",
    "grave": "backquote",
    "backquote": "backquote",
    "bracketleft": "bracketleft",
    "bracketright": "bracketright",
    "left": "left",
    "right": "right",
    "up": "up",
    "down": "down",
    "home": "home",
    "end": "end",
    "prior": "pageup",
    "pageup": "pageup",
    "next": "pagedown",
    "pagedown": "pagedown",
    "print": "printscreen",
    "printscreen": "printscreen",
    "pause": "pause",
    "caps_lock": "capslock",
    "num_lock": "numlock",
    "scroll_lock": "scrolllock",
    "arrowleft": "left",
    "arrowright": "right",
    "arrowup": "up",
    "arrowdown": "down",
}

#: 纯修饰键的 keysym：按下时不落定，继续等待主键
_MODIFIER_KEYSYMS = frozenset(
    {
        "control_l", "control_r",
        "alt_l", "alt_r",
        "shift_l", "shift_r",
        "super_l", "super_r",
        "win_l", "win_r",
        "meta_l", "meta_r",
        "caps_lock",  # 单独按下 CapsLock 也当成修饰键处理，避免误录
    }
)

#: 虚拟键码 -> ("ctrl"/"alt"/"shift"/"win")
_MODIFIER_VK: tuple[tuple[int, str], ...] = (
    (0x11, "ctrl"),   # VK_CONTROL
    (0x12, "alt"),    # VK_MENU
    (0x10, "shift"),  # VK_SHIFT
    (0x5B, "win"),    # VK_LWIN
    (0x5C, "win"),    # VK_RWIN
)

_MODIFIER_BITS: dict[str, int] = {
    "ctrl": int(_hotkeys.MOD_CONTROL),
    "alt": int(_hotkeys.MOD_ALT),
    "shift": int(_hotkeys.MOD_SHIFT),
    "win": int(_hotkeys.MOD_WIN),
}

#: 展示顺序固定 Ctrl、Alt、Shift、Win（与 hotkeys.format_spec 一致）
_MODIFIER_ORDER: tuple[str, ...] = ("ctrl", "alt", "shift", "win")

_FUNCTION_KEY_RE = re.compile(r"^f(\d{1,2})$")
_GEOMETRY_RE = re.compile(r"^\d+x\d+([+-]\d+[+-]\d+)?$")


def _keysym_to_spec_key(keysym: Any) -> str:
    """把 Tk 的 ``event.keysym`` 转成 ``parse_spec`` 认识的小写主键名。

    无法识别（或本身就是纯修饰键）时返回空字符串。
    """
    if not isinstance(keysym, str):
        return ""
    text = keysym.strip()
    if not text:
        return ""
    low = text.lower()
    if low in _MODIFIER_KEYSYMS:
        return ""
    if low in _KEYSYM_ALIASES:
        return _KEYSYM_ALIASES[low]
    if len(low) == 1 and low.isascii() and low.isalnum():
        return low
    match = _FUNCTION_KEY_RE.match(low)
    if match and 1 <= int(match.group(1)) <= 24:
        return low
    if low.startswith("kp_") and low[3:].isdigit():  # 数字小键盘
        return low[3:]
    return ""


def compose_spec(keysym: Any, modifiers: int) -> str:
    """根据 keysym 与修饰键位掩码拼出小写 spec，并用 ``parse_spec`` 校验。

    非法按键 / 纯修饰键抛 :class:`ValueError`（消息可直接展示给用户）。
    """
    key_name = _keysym_to_spec_key(keysym)
    if not key_name:
        raise ValueError(f"不支持的按键：{str(keysym or '').strip() or '（空）'}")
    parts = [
        name
        for name in _MODIFIER_ORDER
        if int(modifiers or 0) & _MODIFIER_BITS[name]
    ]
    parts.append(key_name)
    spec = "+".join(parts).lower()
    _hotkeys.parse_spec(spec)  # 不支持（如 media 键名缺口）时抛 ValueError
    return spec


def query_modifier_bits() -> int:
    """用 ``GetAsyncKeyState`` 读物理修饰键状态，返回 ``RegisterHotKey`` 位掩码。

    Tk 的 ``event.state`` 在不同 Tcl/Tk 版本上位的含义不一致，因此这里直接读
    键盘物理状态（0x8000 位表示当前按下）。
    """
    bits = 0
    try:
        user32 = ctypes.windll.user32
    except Exception:  # 非 Windows / 受限制环境：退回无修饰键
        return 0
    for virtual_key, name in _MODIFIER_VK:
        try:
            if int(user32.GetAsyncKeyState(virtual_key)) & 0x8000:
                bits |= _MODIFIER_BITS[name]
        except Exception:
            continue
    return bits


# --------------------------------------------------------------------- 自绘工具
def _round_rect(
    canvas: tkinter.Canvas,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    radius: float,
    fill: str,
    outline: str = "",
    width: int = 1,
) -> int:
    """在 Canvas 上画圆角矩形（与 gui.py 同款实现，避免互相 import 私有函数）。"""
    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1
    r = max(0.0, min(radius, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    points = [
        x1 + r, y1, x2 - r, y1, x2, y1,
        x2, y1 + r, x2, y2 - r, x2, y2,
        x2 - r, y2, x1 + r, y2, x1, y2,
        x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return canvas.create_polygon(
        points, smooth=True, splinesteps=24, fill=fill, outline=outline, width=width
    )


# --------------------------------------------------------------------- 一行热键
class _HotkeyRow(tkinter.Frame):
    """一行设置项：动作说明 + 错误红字 + 热键按钮 +「清除」。"""

    def __init__(
        self,
        master: tkinter.Misc,
        fonts: dict[str, tkfont.Font],
        action: str,
        description: str,
        on_record: Callable[[str], None],
        on_clear: Callable[[str], None],
    ) -> None:
        super().__init__(master, bg=BG, height=ROW_HEIGHT)
        self.pack_propagate(False)
        self.action = action
        self.description = description
        self._on_record = on_record
        self._on_clear = on_clear
        self._fonts = fonts
        self._spec = ""
        self._recording = False

        self.desc_label = tkinter.Label(
            self, text=description, font=fonts["row"],
            fg=TEXT, bg=BG, anchor="w",
        )
        self.desc_label.pack(side="left", padx=(0, 8))

        self.clear_button = tkinter.Button(
            self, text="清除", command=lambda: self._on_clear(self.action),
            font=fonts["small"], bg=BG, fg=TEXT_FAINT,
            activebackground=BG, activeforeground=TEXT,
            relief="flat", bd=0, highlightthickness=0,
            padx=8, pady=1, cursor="hand2", takefocus=0,
        )
        self.clear_button.pack(side="right", padx=(6, 0))

        self.button = tkinter.Button(
            self, text="未绑定", command=lambda: self._on_record(self.action),
            font=fonts["hotkey"], bg=SURFACE, fg=TEXT,
            activebackground="#363a44", activeforeground=TEXT,
            relief="flat", bd=0, highlightthickness=1,
            highlightbackground=SURFACE_BORDER,
            width=_BUTTON_WIDTH_CHARS, padx=6, pady=1,
            cursor="hand2", takefocus=0,
        )
        self.button.pack(side="right")

        self.error_label = tkinter.Label(
            self, text="", font=fonts["error"], fg=DANGER_TEXT, bg=BG, anchor="e",
        )
        self.error_label.pack(side="right", padx=(6, 4))

        self._sync_visual()

    # ------------------------------------------------------------- 状态
    @property
    def spec(self) -> str:
        return self._spec

    @property
    def recording(self) -> bool:
        return self._recording

    def hotkey_text(self) -> str:
        """按钮上当前显示的文字（测试用）。"""
        try:
            return str(self.button.cget("text"))
        except tkinter.TclError:
            return ""

    # ------------------------------------------------------------- 更新
    def set_spec(self, spec: Any) -> None:
        text = "" if spec is None else str(spec).strip().lower()
        self._spec = text
        self._sync_visual()

    def set_recording(self, flag: bool) -> None:
        self._recording = bool(flag)
        self._sync_visual()

    def set_error(self, text: str) -> None:
        message = str(text or "")
        try:
            self.error_label.configure(text=message)
            self.button.configure(
                highlightbackground=DANGER_BORDER if message else SURFACE_BORDER,
                highlightcolor=DANGER_BORDER if message else SURFACE_BORDER,
            )
        except tkinter.TclError:
            pass

    def clear(self) -> None:
        self.set_spec("")
        self.set_error("")

    def _sync_visual(self) -> None:
        if self._recording:
            text = _RECORDING_TEXT
            background, foreground = ACCENT_SOFT, ACCENT_TEXT
            border = ACCENT
        elif self._spec:
            display = _hotkeys.format_spec(self._spec)
            text = display or self._spec
            background, foreground = SURFACE, TEXT
            border = SURFACE_BORDER
        else:
            text = "未绑定"
            background, foreground = BG, TEXT_FAINT
            border = SURFACE_BORDER
        try:
            self.button.configure(
                text=text, bg=background, fg=foreground,
                activebackground=SURFACE_HOVER if not self._recording else "#2f4870",
                highlightbackground=border, highlightcolor=border,
            )
            self.clear_button.configure(
                state="normal" if (self._spec or self._recording) else "disabled",
            )
        except tkinter.TclError:
            pass


# --------------------------------------------------------------------- 对话框
class HotkeySettingsDialog(tkinter.Toplevel):
    """热键自定义 + 开机自启设置窗口。

    典型用法（由 ``app.py`` 创建）::

        dialog = HotkeySettingsDialog(master=win, controller=app, config=app.config)
        dialog.wait_window()   # 或由 app 记录引用，避免被 GC

    参数
    ----
    master:
        父窗口（通常主窗口），对话框居中于它。
    controller:
        需提供 ``apply_hotkeys / get_autostart / set_autostart``；缺失时界面
        给出红字提示而不是崩溃。
    config:
        ``config.load_config()`` 返回的 dict，读取其中的 ``hotkeys`` 作为初始值；
        缺项用 ``config.DEFAULT_BINDINGS`` 补齐。
    """

    def __init__(
        self,
        master: tkinter.Misc,
        controller: Any,
        config: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(master)
        self.controller = controller
        self.config_data: dict[str, Any] = dict(config or {})
        self.rows: dict[str, _HotkeyRow] = {}
        self.volume_enabled_config: bool = bool(
            (self.config_data.get("volume") or {}).get("enabled", True)
        )

        self._fonts = self._build_fonts()
        self._recording_action: str | None = None
        self._conflict_messages: list[str] = []
        self._saved = False
        self._closed = False
        self._initial_specs = self._resolve_initial_specs()

        self._setup_window()
        self._build_ui()
        self._load_specs(self._initial_specs)
        self._center_on_master()

        self.bind("<KeyPress>", self._on_key_press)
        self.bind("<Escape>", self._on_escape)
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)
        self._enable_dark_titlebar()
        self.after(10, self._finish_init)

    # ================================================================ 初始化
    def _build_fonts(self) -> dict[str, tkfont.Font]:
        def make(size: int, weight: str = "normal") -> tkfont.Font:
            return tkfont.Font(self, family=FONT_FAMILY, size=size, weight=weight)

        return {
            "title": make(15, "bold"),
            "subtitle": make(9),
            "section": make(11, "bold"),
            "row": make(10),
            "small": make(9),
            "hotkey": make(9),
            "help": make(9),
            "error": make(9),
            "button": make(10),
            "button_bold": make(10, "bold"),
            "status": make(9),
        }

    def _resolve_initial_specs(self) -> dict[str, str]:
        """默认绑定打底，再用配置文件里的热键覆盖（非法/空值不覆盖）。"""
        specs: dict[str, str] = {}
        for _title, _hint, actions in ACTION_GROUPS:
            for action, _description in actions:
                specs[action] = str(DEFAULT_BINDINGS.get(action, "")).strip().lower()
        hotkeys = self.config_data.get("hotkeys")
        if isinstance(hotkeys, dict):
            for action, spec in hotkeys.items():
                if action in specs and isinstance(spec, str) and spec.strip():
                    specs[str(action)] = spec.strip().lower()
        return specs

    def _setup_window(self) -> None:
        self.title(DIALOG_TITLE)
        self.configure(bg=BG)
        self.resizable(True, True)
        self.minsize(MIN_DIALOG_WIDTH, MIN_DIALOG_HEIGHT)
        width, height = DIALOG_SIZE
        try:
            self.geometry(f"{width}x{height}")
        except tkinter.TclError:
            pass
        try:
            self.transient(self.master)
        except (tkinter.TclError, AttributeError):
            pass

    def _build_ui(self) -> None:
        # ------------------------------------------------------------ 顶部
        header = tkinter.Frame(self, bg=BG)
        header.pack(side="top", fill="x", padx=20, pady=(16, 6))

        title = tkinter.Label(
            header, text="设置", font=self._fonts["title"],
            fg=TEXT, bg=BG, anchor="w",
        )
        title.pack(side="left")
        subtitle = tkinter.Label(
            header, text="自定义全局热键 · 开机自动启动",
            font=self._fonts["subtitle"], fg=TEXT_MUTED, bg=BG, anchor="w",
        )
        subtitle.pack(side="left", padx=(12, 0), pady=(5, 0))
        esc_hint = tkinter.Label(
            header, text="Esc 取消", font=self._fonts["help"],
            fg=TEXT_FAINT, bg=BG, anchor="e",
        )
        esc_hint.pack(side="right", pady=(5, 0))

        # ------------------------------------------------------------ 底部
        # 先 pack 底部，再 pack 中部可滚动区域，保证按钮永远可见。
        footer = tkinter.Frame(self, bg=BG)
        footer.pack(side="bottom", fill="x", padx=20, pady=(6, 14))

        separator = tkinter.Frame(footer, bg=SURFACE_BORDER, height=1)
        separator.pack(fill="x", pady=(0, 8))

        self.error_label = tkinter.Label(
            footer, text="", font=self._fonts["error"],
            fg=TEXT_FAINT, bg=BG, anchor="w", justify="left",
            wraplength=DIALOG_SIZE[0] - 44,
        )
        self.error_label.pack(fill="x", pady=(0, 6))

        button_box = tkinter.Frame(footer, bg=BG)
        button_box.pack(fill="x")

        self.reset_button = self._make_button(
            button_box, "恢复默认", self._on_reset, "ghost"
        )
        self.reset_button.pack(side="left")
        self.save_button = self._make_button(
            button_box, "保存并应用", self._on_save, "accent"
        )
        self.save_button.pack(side="right")
        self.cancel_button = self._make_button(
            button_box, "取消", self._on_cancel, "ghost"
        )
        self.cancel_button.pack(side="right", padx=(0, 8))

        # ------------------------------------------------------------ 开机自启（常驻可见）
        autostart_band = tkinter.Frame(self, bg=BG)
        autostart_band.pack(side="top", fill="x", padx=20, pady=(0, 2))
        self._build_autostart_row(autostart_band)

        # ------------------------------------------------------------ 中部（可滚动）
        body_holder = tkinter.Frame(self, bg=BG)
        body_holder.pack(side="top", fill="both", expand=True, padx=(20, 8))

        self.body_canvas = tkinter.Canvas(
            body_holder, bg=BG, highlightthickness=0, bd=0, yscrollincrement=20,
        )
        self.body_scrollbar = tkinter.Scrollbar(
            body_holder, orient="vertical", command=self.body_canvas.yview,
            bg=SURFACE, activebackground="#3c414d", troughcolor=BG,
            bd=0, highlightthickness=0, relief="flat", width=10,
        )
        self.body_canvas.configure(yscrollcommand=self.body_scrollbar.set)
        self.body_canvas.pack(side="left", fill="both", expand=True)
        self.body_scrollbar.pack(side="right", fill="y", padx=(6, 8))

        self.body_inner = tkinter.Frame(self.body_canvas, bg=BG)
        self._body_window = self.body_canvas.create_window(
            (0, 0), window=self.body_inner, anchor="nw"
        )
        self.body_inner.bind("<Configure>", self._on_inner_configure)
        self.body_canvas.bind("<Configure>", self._on_canvas_configure)
        self.bind("<MouseWheel>", self._on_mousewheel)
        self.body_canvas.bind("<MouseWheel>", self._on_mousewheel)
        self.body_inner.bind("<MouseWheel>", self._on_mousewheel)

        for group_title, group_hint, actions in ACTION_GROUPS:
            self._build_group(self.body_inner, group_title, group_hint, actions)

        tkinter.Frame(self.body_inner, bg=BG, height=6).pack(fill="x")

        # 记住最初展示的绑定，用于「恢复默认」/取消
        self._autostart_initial = False
        self._sync_scrollregion()

    def _build_group(
        self,
        parent: tkinter.Misc,
        title: str,
        hint: str,
        actions: Iterable[tuple[str, str]],
    ) -> None:
        group_header = tkinter.Frame(parent, bg=BG)
        group_header.pack(fill="x", pady=(10, 2))
        label = tkinter.Label(
            group_header, text=title, font=self._fonts["section"],
            fg=TEXT, bg=BG, anchor="w",
        )
        label.pack(side="left")
        if hint:
            hint_label = tkinter.Label(
                group_header, text=hint, font=self._fonts["help"],
                fg=TEXT_FAINT, bg=BG, anchor="e",
            )
            hint_label.pack(side="right")

        for action, description in actions:
            row = _HotkeyRow(
                parent, self._fonts, action, description,
                self._begin_record, self._clear_action,
            )
            row.pack(fill="x", pady=1)
            self.rows[action] = row

    def _build_autostart_row(self, parent: tkinter.Misc) -> None:
        frame = tkinter.Frame(parent, bg=BG, height=ROW_HEIGHT)
        frame.pack_propagate(False)
        frame.pack(fill="x", pady=(0, 2))

        self.autostart_var = tkinter.BooleanVar(master=self, value=False)
        self.autostart_check = tkinter.Checkbutton(
            frame, text="开机自动启动（仅当前用户）",
            variable=self.autostart_var, command=self._on_autostart_toggle,
            font=self._fonts["row"], fg=TEXT, bg=BG,
            activebackground=BG, activeforeground=TEXT,
            selectcolor=SURFACE, bd=0, highlightthickness=0,
            anchor="w", padx=0, pady=0, cursor="hand2", takefocus=0,
        )
        self.autostart_check.pack(side="left")

        self.autostart_hint = tkinter.Label(
            frame, text="", font=self._fonts["help"],
            fg=TEXT_FAINT, bg=BG, anchor="e",
        )
        self.autostart_hint.pack(side="right")
        self.autostart_row = frame

        initial = self._query_autostart()
        self._autostart_initial = bool(initial)
        self.autostart_var.set(bool(initial))

    def _make_button(
        self,
        parent: tkinter.Misc,
        text: str,
        command: Callable[[], None],
        style: str = "ghost",
    ) -> tkinter.Button:
        """与主窗口同款扁平按钮（悬停变色）。"""
        styles = {
            "accent": {
                "bg": ACCENT, "fg": WHITE, "hover": ACCENT_HOVER,
                "active_bg": "#3a76e0", "active_fg": WHITE,
                "font": "button_bold", "padx": 18, "pady": 5,
            },
            "ghost": {
                "bg": SURFACE, "fg": TEXT, "hover": "#363a44",
                "active_bg": "#3c414d", "active_fg": TEXT,
                "font": "button", "padx": 13, "pady": 5,
            },
        }
        spec = styles.get(style, styles["ghost"])
        button = tkinter.Button(
            parent, text=text, command=command,
            font=self._fonts[spec["font"]],
            bg=spec["bg"], fg=spec["fg"],
            activebackground=spec["active_bg"],
            activeforeground=spec["active_fg"],
            relief="flat", bd=0, highlightthickness=0,
            padx=spec["padx"], pady=spec["pady"],
            cursor="hand2", takefocus=0, overrelief="flat",
        )
        button.bind(
            "<Enter>",
            lambda _event: self._safe_configure(button, bg=spec["hover"]),
        )
        button.bind(
            "<Leave>",
            lambda _event: self._safe_configure(button, bg=spec["bg"]),
        )
        return button

    @staticmethod
    def _safe_configure(widget: tkinter.Misc, **kwargs: Any) -> None:
        try:
            widget.configure(**kwargs)
        except tkinter.TclError:
            pass

    def _enable_dark_titlebar(self) -> None:
        """尽量把系统标题栏切成深色，失败静默忽略。"""
        try:
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()
            value = ctypes.c_int(1)
            for attribute in (20, 19):
                try:
                    result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                        hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)
                    )
                    if result == 0:
                        break
                except Exception:
                    continue
        except Exception:
            pass

    def _center_on_master(self) -> None:
        try:
            self.update_idletasks()
            master = self.master
            master_width = master.winfo_width()
            master_height = master.winfo_height()
            width, height = self.winfo_width(), self.winfo_height()
            if width < 100 or height < 100:
                width, height = DIALOG_SIZE
            x = master.winfo_rootx() + max(0, (master_width - width) // 2)
            y = master.winfo_rooty() + max(0, (master_height - height) // 2)
            self.geometry(f"{width}x{height}+{x}+{y}")
        except (tkinter.TclError, AttributeError):
            pass

    def _finish_init(self) -> None:
        """窗口显示后进行 grab / 焦点收尾（延迟到事件循环里更稳）。"""
        if self._closed:
            return
        try:
            self.grab_set()
        except tkinter.TclError:
            pass
        try:
            self.focus_force()
        except tkinter.TclError:
            pass

    # ================================================================ 滚动
    def _on_inner_configure(self, _event: Any = None) -> None:
        self._sync_scrollregion()

    def _sync_scrollregion(self) -> None:
        try:
            bbox = self.body_canvas.bbox("all")
            if bbox:
                self.body_canvas.configure(scrollregion=bbox)
        except tkinter.TclError:
            pass

    def _on_canvas_configure(self, event: Any) -> None:
        try:
            self.body_canvas.itemconfigure(
                self._body_window, width=max(1, int(event.width) - 2)
            )
        except tkinter.TclError:
            pass

    def _on_mousewheel(self, event: Any) -> None:
        try:
            bbox = self.body_canvas.bbox("all")
            if not bbox or bbox[3] - bbox[1] <= self.body_canvas.winfo_height():
                return None
            delta = int(getattr(event, "delta", 0) or 0)
            step = int(-delta / 120)
            if step == 0:
                step = -1 if delta > 0 else 1
            self.body_canvas.yview_scroll(step * 3, "units")
        except tkinter.TclError:
            pass
        return None

    # ================================================================ 录制
    @staticmethod
    def _modifier_bits() -> int:
        """实例方法形式的修饰键读取（测试可替换成固定掩码）。"""
        return query_modifier_bits()

    def _begin_record(self, action: str) -> None:
        """点击某行的热键按钮：进入录制态，等待用户按下组合键。"""
        row = self.rows.get(action)
        if row is None:
            return
        self._cancel_record()
        self._clear_row_errors()
        self._recording_action = action
        row.set_recording(True)
        self._set_message(f"正在录制「{row.description}」：请按下组合键（Esc 取消）")
        # 焦点放到对话框本身，避免空格/回车触发按钮的类绑定
        try:
            self.focus_set()
            self.focus_force()
        except tkinter.TclError:
            pass

    def _cancel_record(self, message: str = "") -> None:
        action = self._recording_action
        if action is None:
            if message:
                self._set_message(message)
            return
        self._recording_action = None
        row = self.rows.get(action)
        if row is not None:
            row.set_recording(False)
        if message:
            self._set_message(message)

    def _on_key_press(self, event: Any) -> str | None:
        """录制态下的按键处理；返回 ``"break"`` 阻止事件继续传播。"""
        if self._recording_action is None:
            return None
        action = self._recording_action
        keysym = str(getattr(event, "keysym", "") or "")
        if keysym.strip().lower() in ("escape", "esc"):
            self._cancel_record("已取消录制")
            return "break"
        if keysym.strip().lower() in _MODIFIER_KEYSYMS:
            # 纯修饰键不落定，继续等主键
            return "break"
        row = self.rows.get(action)
        try:
            modifiers = int(self._modifier_bits())
        except Exception:
            modifiers = 0
        try:
            spec = compose_spec(keysym, modifiers)
        except ValueError as exc:
            if row is not None:
                row.set_error("不支持")
                self._recording_action = action
            self._set_message(str(exc), danger=True)
            return "break"
        self._apply_recorded_spec(action, spec)
        return "break"

    def _apply_recorded_spec(self, action: str, spec: str) -> None:
        """把录制结果落到某一行，然后重新做冲突校验。"""
        row = self.rows.get(action)
        if row is None:
            return
        normalized = str(spec or "").strip().lower()
        try:
            _hotkeys.parse_spec(normalized)
        except ValueError as exc:
            row.set_error("无效")
            self._set_message(f"无效的热键：{exc}", danger=True)
            return
        self._recording_action = None
        row.set_recording(False)
        row.set_spec(normalized)
        self._validate_conflicts()
        if not self._conflict_messages:
            self._set_message(
                f"已录制 {_hotkeys.format_spec(normalized)}，点击「保存并应用」生效"
            )

    def _clear_action(self, action: str) -> None:
        row = self.rows.get(action)
        if row is None:
            return
        if self._recording_action == action:
            self._recording_action = None
        row.set_recording(False)
        row.clear()
        self._validate_conflicts()
        if not self._conflict_messages:
            self._set_message(f"已清除「{row.description}」的热键")
        else:
            self._set_message(self._conflict_text(), danger=True)

    # ================================================================ 校验
    def _validate_conflicts(self) -> list[str]:
        """重新计算重复/非法组合；返回问题说明列表，并同步保存按钮可用性。"""
        for row in self.rows.values():
            row.set_error("")
        seen: dict[tuple[int, int], str] = {}
        messages: list[str] = []
        for action, row in self.rows.items():
            spec = row.spec
            if not spec:
                continue
            try:
                modifiers, virtual_key = _hotkeys.parse_spec(spec)
            except ValueError as exc:
                row.set_error("无效")
                messages.append(f"{row.description}：{exc}")
                continue
            key = (int(modifiers), int(virtual_key))
            other = seen.get(key)
            if other is not None:
                other_row = self.rows.get(other)
                row.set_error("重复")
                if other_row is not None:
                    other_row.set_error("重复")
                    messages.append(
                        f"{_hotkeys.format_spec(spec)} 被「{other_row.description}」"
                        f"和「{row.description}」重复使用"
                    )
                else:
                    messages.append(f"{_hotkeys.format_spec(spec)} 重复使用")
            else:
                seen[key] = action
        self._conflict_messages = messages
        self._update_save_state()
        return messages

    def _conflict_text(self) -> str:
        if not self._conflict_messages:
            return ""
        shown = "；".join(self._conflict_messages[:2])
        extra = len(self._conflict_messages) - 2
        if extra > 0:
            shown += f"（另有 {extra} 项）"
        return "❌ " + shown

    def _update_save_state(self) -> None:
        state = "disabled" if self._conflict_messages else "normal"
        try:
            self.save_button.configure(state=state)
        except (tkinter.TclError, AttributeError):
            pass

    def _clear_row_errors(self) -> None:
        for row in self.rows.values():
            row.set_error("")

    def _set_message(self, text: str, danger: bool = False) -> None:
        """底部状态/错误文字（录制提示用灰色，错误/失败用红色）。"""
        message = str(text or "")
        try:
            self.error_label.configure(
                text=message,
                fg=DANGER_TEXT if danger else TEXT_FAINT,
            )
        except (tkinter.TclError, AttributeError):
            pass

    # ================================================================ 保存 / 重置 / 取消
    def collect_bindings(self) -> dict[str, str]:
        """返回要交给 ``controller.apply_hotkeys()`` 的绑定表。

        只包含非空项（未绑定的动作由 app 侧决定不注册），键顺序与界面一致。
        """
        return {
            action: row.spec
            for action, row in self.rows.items()
            if row.spec
        }

    def _on_save(self) -> None:
        if self._recording_action is not None:
            self._cancel_record()
        self._validate_conflicts()
        if self._conflict_messages:
            self._set_message(self._conflict_text() + "；请先修正", danger=True)
            return

        bindings = self.collect_bindings()
        apply_hotkeys = getattr(self.controller, "apply_hotkeys", None)
        if not callable(apply_hotkeys):
            self._set_message("当前控制器不支持 apply_hotkeys()，无法保存", danger=True)
            return
        try:
            failures = apply_hotkeys(bindings)
        except Exception as exc:  # noqa: BLE001 - 控制器异常不能打穿界面
            self._set_message(f"保存失败：{exc}", danger=True)
            return

        failure_list = [str(item) for item in (failures or [])]
        if failure_list:
            shown = "；".join(failure_list[:4])
            extra = len(failure_list) - 4
            if extra > 0:
                shown += f"（另有 {extra} 项）"
            self._set_message(f"⚠ 保存失败：{shown}", danger=True)
            self._update_save_state()
            return

        self._saved = True
        self._initial_specs = dict(bindings)
        self._on_cancel()

    def _on_reset(self) -> None:
        """热键恢复默认值（仍需点「保存并应用」才真正生效）。"""
        self._cancel_record()
        defaults = {
            action: str(DEFAULT_BINDINGS.get(action, "")).strip().lower()
            for action in self.rows
        }
        self._load_specs(defaults)
        self._set_message("已恢复默认热键，点击「保存并应用」生效")

    def _on_cancel(self) -> None:
        """关闭窗口 = 取消，不保存（关闭按钮与 Esc 都走这里）。"""
        self._closed = True
        self._recording_action = None
        try:
            self.destroy()
        except tkinter.TclError:
            pass

    def _on_escape(self, _event: Any = None) -> str:
        if self._recording_action is not None:
            self._cancel_record("已取消录制")
        else:
            self._on_cancel()
        return "break"

    def _load_specs(self, specs: dict[str, str]) -> None:
        self._recording_action = None
        for action, row in self.rows.items():
            row.set_recording(False)
            row.set_error("")
            row.set_spec(specs.get(action, ""))
        self._validate_conflicts()
        if not self._conflict_messages:
            self._update_save_state()

    # ================================================================ 开机自启
    def _query_autostart(self) -> bool:
        getter = getattr(self.controller, "get_autostart", None)
        if not callable(getter):
            self._set_message("当前控制器不支持开机自启设置")
            try:
                self.autostart_check.configure(state="disabled")
            except (tkinter.TclError, AttributeError):
                pass
            return False
        try:
            enabled = bool(getter())
        except Exception as exc:  # noqa: BLE001
            self._set_message(f"读取开机自启状态失败：{exc}", danger=True)
            return False
        try:
            self.autostart_hint.configure(
                text="已启用" if enabled else "未启用"
            )
        except (tkinter.TclError, AttributeError):
            pass
        return enabled

    def _on_autostart_toggle(self) -> None:
        want = bool(self.autostart_var.get())
        setter = getattr(self.controller, "set_autostart", None)
        if not callable(setter):
            self.autostart_var.set(not want)
            self._set_message("当前控制器不支持开机自启设置", danger=True)
            return
        try:
            failures = setter(want)
        except Exception as exc:  # noqa: BLE001
            failures = [str(exc)]
        failure_list = [str(item) for item in (failures or [])]
        if failure_list:
            # 失败回滚勾选状态，并红字提示
            self.autostart_var.set(not want)
            self._set_message(
                "设置开机自启失败：" + "；".join(failure_list[:3]), danger=True
            )
            return
        self._set_message("已开启开机自启" if want else "已关闭开机自启")
        try:
            self.autostart_hint.configure(text="已启用" if want else "未启用")
        except (tkinter.TclError, AttributeError):
            pass

    # ================================================================ 只读状态（测试/诊断）
    @property
    def recording_action(self) -> str | None:
        """当前正在录制的动作 id（没有录制时为 None）。"""
        return self._recording_action

    @property
    def saved(self) -> bool:
        return self._saved

    @property
    def conflict_messages(self) -> list[str]:
        return list(self._conflict_messages)

    def spec_of(self, action: str) -> str:
        row = self.rows.get(action)
        return row.spec if row is not None else ""

    def hotkey_text_of(self, action: str) -> str:
        row = self.rows.get(action)
        return row.hotkey_text() if row is not None else ""


# 供测试/静态检查确认 22 个动作与默认绑定完全对应（无副作用，只在 import 时算一次）。
ACTION_IDS: tuple[str, ...] = tuple(
    action for _title, _hint, actions in ACTION_GROUPS for action, _description in actions
)
