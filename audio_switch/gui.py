"""音频快捷切换 —— 深色主题主窗口。

只负责界面与交互：所有真实操作都通过构造时传入的 ``controller`` 完成
（``GuiController`` 协议见 ``docs/CONTRACT.md`` 第 4 节、v1.1 契约第 4 节），
本模块**绝不** import ``app`` / ``core_audio``。设备对象只按鸭子类型读取
``.id .name .kind .iface .is_default .index``。

设计要点：
- 全部用 tkinter 原生 ``Canvas`` / ``Frame`` / ``Label`` 自绘，不用 ttk 默认皮肤；
  每行设备卡片是一个 Canvas，圆角背景 + 序号圆徽标 + 「当前」胶囊全部手绘；
  每个分区标题下方还有一条同样自绘的扁平滑块（轨道 + 圆点 + 百分比）用于调音量。
- 自己不开线程、不轮询：设备快照由 ``app.py`` 推给 ``refresh()``，
  音量由 ``app.py`` 推给 ``set_volume_level()``。
- ``refresh()`` 按设备 id 做增量同步：列表没变就一个像素都不动（不闪烁），
  变了也只更新/增删对应的行。
- 所有可能被后台线程调用的方法（refresh / set_status / set_hotkey_help /
  notify_error / toggle_show）都会先判断线程，非 GUI 线程用 ``after(0, ...)``
  转回 GUI 线程执行。

模块顶层无副作用，import 不会创建窗口。
"""

from __future__ import annotations

import re
import threading
import time
import tkinter
from tkinter import font as tkfont
from typing import Any, Callable

__all__ = ["MainWindow"]

# ------------------------------------------------------------------ 主题调色板
BG = "#1e1f24"            # 窗口背景
SURFACE = "#2a2c33"       # 设备行卡片
SURFACE_HOVER = "#333742" # 行悬停
SURFACE_DEFAULT = "#2b303c"       # 当前默认设备的行（轻微强调色倾向）
SURFACE_DEFAULT_HOVER = "#353b49"
SURFACE_BORDER = "#32353d"
DEFAULT_BORDER = "#3a4256"
SWITCH_BG = "#2b3a58"     # 「切换中…」行背景
SWITCH_HOVER = "#354a70"
TEXT = "#e8e9ed"          # 主文字
TEXT_MUTED = "#8b8f9a"    # 次要文字
TEXT_FAINT = "#6e727d"    # 更弱的提示文字
ACCENT = "#4c8dff"        # 强调色
ACCENT_HOVER = "#6ba1ff"
ACCENT_SOFT = "#24334f"   # 「当前」胶囊底色
ACCENT_TEXT = "#8ab4ff"
BADGE_BG = "#3a3d46"      # 非默认设备序号徽标
DANGER_BG = "#3a2528"     # 错误横幅
DANGER_BORDER = "#7a3b40"
DANGER_TEXT = "#ffc9cc"
WHITE = "#ffffff"

# ---- 音量条（自绘扁平滑块）----
VOLUME_TRACK = "#333742"  # 轨道底色
VOLUME_FILL = ACCENT      # 已填充部分
VOLUME_KNOB = "#f2f5ff"   # 圆点
VOLUME_KNOB_RING = ACCENT # 圆点描边
VOLUME_BAR_HEIGHT = 24    # 控件高度（含 音量 标签与百分比文字）

FONT_FAMILY = "Microsoft YaHei UI"
WINDOW_TITLE = "音频快捷切换 · AudioSwitch"
MIN_WIDTH = 480
MIN_HEIGHT = 560
DEFAULT_GEOMETRY = "560x668+120+120"

#: 底部热键说明区展示的动作（动作 id -> 中文名）
_HELP_ACTIONS: tuple[tuple[str, str], ...] = (
    ("toggle_show", "显示/隐藏"),
    ("cycle_output", "循环输出"),
    ("quit", "退出程序"),
    ("cycle_input", "循环输入"),
)

#: 控制器调用失败时的中文描述
_CONTROLLER_ACTION_NAMES = {
    "switch_device": "切换设备",
    "cycle": "循环切换",
    "hide_window": "隐藏窗口",
    "quit_app": "退出程序",
    "reload_devices": "刷新设备",
    "set_volume": "调节音量",
    "open_settings": "打开设置",
}

_GEOMETRY_RE = re.compile(r"^\d+x\d+([+-]\d+[+-]\d+)?$")

#: 键名 -> 展示用写法（与 hotkeys.format_spec 的输出保持一致）
_KEY_DISPLAY = {
    "ctrl": "Ctrl", "control": "Ctrl",
    "alt": "Alt",
    "shift": "Shift",
    "win": "Win", "windows": "Win", "super": "Win",
    "space": "Space",
    "tab": "Tab",
    "esc": "Esc", "escape": "Esc",
    "enter": "Enter", "return": "Enter",
    "comma": "Comma",
    "minus": "Minus",
    "plus": "Plus",
    "left": "Left", "right": "Right", "up": "Up", "down": "Down",
    "home": "Home", "end": "End",
    "pageup": "PgUp", "pagedown": "PgDn",
    "backspace": "Backspace",
    "delete": "Del", "del": "Del",
    "insert": "Ins", "ins": "Ins",
    "media_play_pause": "Media Play/Pause",
    "media_next": "Media Next",
    "media_prev": "Media Prev",
    "media_stop": "Media Stop",
    "volume_up": "Volume Up",
    "volume_down": "Volume Down",
    "volume_mute": "Volume Mute",
}


def format_hotkey(spec: Any) -> str:
    """把 ``"ctrl+alt+1"`` 之类热键写法格式化成 ``"Ctrl+Alt+1"``。

    对已经格式化过的文本（``"Ctrl+Alt+1"``）同样幂等；空值返回空字符串。
    这里刻意不复用 ``hotkeys.py``：gui 不依赖其他队友的模块，保证单独可导入。
    """
    if not isinstance(spec, str):
        return ""
    text = spec.strip()
    if not text or text.lower() in ("none", "disabled", "off"):
        return ""
    parts: list[str] = []
    for raw in text.replace(" ", "").split("+"):
        token = raw.strip()
        if not token:
            continue
        low = token.lower()
        if low in _KEY_DISPLAY:
            parts.append(_KEY_DISPLAY[low])
        elif len(low) >= 2 and low[0] == "f" and low[1:].isdigit():
            parts.append("F" + low[1:])
        elif len(low) == 1:
            parts.append(low.upper())
        else:
            parts.append(token[:1].upper() + token[1:])
    return "+".join(parts)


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
    """在 canvas 上画一个圆角矩形（用平滑多边形近似，圆角足够细腻）。"""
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


def _ellipsize(text: str, max_px: float, font: tkfont.Font) -> str:
    """按像素宽度截断文本并补 ``…``，避免长设备名挤坏右侧热键/胶囊。"""
    if not text:
        return ""
    try:
        if font.measure(text) <= max_px:
            return text
    except Exception:
        return text
    ellipsis = "…"
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        try:
            fits = font.measure(text[:mid] + ellipsis) <= max_px
        except Exception:
            return text[:mid] + ellipsis
        if fits:
            low = mid
        else:
            high = mid - 1
    return (text[:low] + ellipsis) if low > 0 else ellipsis


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """安全读取鸭子类型设备对象的属性（属性抛异常也不炸）。"""
    try:
        value = getattr(obj, name, default)
    except Exception:
        return default
    return default if value is None else value


class _VolumeBar(tkinter.Canvas):
    """分区标题下方的扁平音量条：``音量`` 标签 + 自绘轨道/圆点 + 百分比。

    - 拖动（按下 / 拖动 / 松开）时通过 ``on_change(kind, value)`` 通知控制器
      调音量；拖动过程中做 60ms 节流，松手时必定再发一次最终值。
    - ``set_level()`` 可随时被外部刷新调用；**用户正在拖动时直接忽略**，
      等松手后再接受外部推送的新值，避免滑块位置和用户手指打架。
    - ``None`` 表示拿不到音量：轨道保留、不画圆点、百分比显示 ``—``。
    """

    HEIGHT = VOLUME_BAR_HEIGHT
    _TRACK_HEIGHT = 5.0
    _KNOB_RADIUS = 5.0
    _EMIT_INTERVAL = 0.06

    def __init__(
        self,
        master: tkinter.Misc,
        fonts: dict[str, tkfont.Font],
        kind: str,
        on_change: Callable[[str, float], None] | None = None,
    ) -> None:
        super().__init__(
            master,
            height=self.HEIGHT,
            bg=BG,
            highlightthickness=0,
            bd=0,
            takefocus=0,
            cursor="hand2",
        )
        self.kind = kind
        self._fonts = fonts
        self._on_change = on_change
        self._value: float | None = None
        self._dragging = False
        self._width = 0
        self._last_emit = 0.0

        self.bind("<Configure>", self._on_configure)
        self.bind("<Button-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_motion)
        self.bind("<ButtonRelease-1>", self._on_release)
        self._redraw()

    # ------------------------------------------------------------- 只读状态
    @property
    def value(self) -> float | None:
        """当前显示的归一化音量（0.0-1.0），拿不到时为 ``None``。"""
        return self._value

    @property
    def dragging(self) -> bool:
        """用户是否正按住滑块。"""
        return self._dragging

    def display_text(self) -> str:
        """百分比文字（``64%`` / ``—``），供测试与无障碍检查读取。"""
        if self._value is None:
            return "—"
        return f"{int(round(self._value * 100))}%"

    # ------------------------------------------------------------- 外部更新
    def set_level(self, value: Any) -> None:
        """外部刷新音量显示；拖动中调用会被忽略（松手后再同步）。"""
        if self._dragging:
            return
        normalized = self._normalize(value)
        if normalized != self._value:
            self._value = normalized
            self._redraw()

    @staticmethod
    def _normalize(value: Any) -> float | None:
        if value is None:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if number != number:  # NaN
            return None
        return min(1.0, max(0.0, number))

    # ------------------------------------------------------------- 事件处理
    def _on_configure(self, event: Any) -> None:
        width = int(event.width)
        if width != self._width:
            self._width = width
            self._redraw()

    def _on_press(self, event: Any) -> None:
        self._dragging = True
        self._value = self._value_from_x(event.x)
        self._redraw()

    def _on_motion(self, event: Any) -> None:
        if not self._dragging:
            return
        self._value = self._value_from_x(event.x)
        self._redraw()
        now = time.monotonic()
        if now - self._last_emit >= self._EMIT_INTERVAL:
            self._emit()

    def _on_release(self, event: Any) -> None:
        if not self._dragging:
            return
        self._value = self._value_from_x(event.x)
        self._dragging = False
        self._redraw()
        self._emit()

    def _emit(self) -> None:
        self._last_emit = time.monotonic()
        if self._on_change is None or self._value is None:
            return
        try:
            self._on_change(self.kind, float(self._value))
        except Exception:  # 控制器异常不能打穿 Canvas 事件回调
            pass

    # ------------------------------------------------------------- 自绘
    def track_span(self) -> tuple[float, float]:
        """返回轨道左右端点的 x 坐标（测试与命中计算用）。"""
        width = self._width if self._width >= 120 else max(self.winfo_width(), 260)
        label_width = self._text_width("音量") + 8
        percent_width = max(self._text_width("100%") + 8, 34)
        x1 = float(label_width)
        x2 = float(max(x1 + 40.0, width - percent_width - 4))
        return x1, x2

    def _text_width(self, text: str) -> float:
        try:
            return float(self._fonts["help"].measure(text))
        except Exception:
            return 24.0

    def _value_from_x(self, x: float) -> float:
        x1, x2 = self.track_span()
        if x2 <= x1:
            return 0.0
        return min(1.0, max(0.0, (float(x) - x1) / (x2 - x1)))

    def _redraw(self) -> None:
        width = self._width if self._width >= 120 else max(self.winfo_width(), 260)
        height = self.HEIGHT
        center_y = height / 2.0
        x1, x2 = self.track_span()
        self.delete("all")

        self.create_text(0, center_y, text="音量", anchor="w",
                         font=self._fonts["help"], fill=TEXT_MUTED)
        _round_rect(
            self, x1, center_y - self._TRACK_HEIGHT / 2,
            x2, center_y + self._TRACK_HEIGHT / 2,
            self._TRACK_HEIGHT / 2, fill=VOLUME_TRACK,
        )

        if self._value is None:
            self.create_text(width - 2, center_y, text="—", anchor="e",
                             font=self._fonts["help_key"], fill=TEXT_FAINT)
            return

        knob_x = x1 + (x2 - x1) * self._value
        if knob_x - x1 > 1.0:
            _round_rect(
                self, x1, center_y - self._TRACK_HEIGHT / 2,
                max(x1 + 1.0, knob_x), center_y + self._TRACK_HEIGHT / 2,
                self._TRACK_HEIGHT / 2, fill=VOLUME_FILL,
            )
        radius = self._KNOB_RADIUS
        self.create_oval(
            knob_x - radius, center_y - radius, knob_x + radius, center_y + radius,
            fill=VOLUME_KNOB, outline=VOLUME_KNOB_RING, width=1,
        )
        self.create_text(width - 2, center_y, text=self.display_text(), anchor="e",
                         font=self._fonts["help_key"], fill=TEXT)


class _DeviceRow(tkinter.Canvas):
    """一行设备卡片：圆角背景 + 序号徽标 + 名称/iface + 热键提示 + 「当前」胶囊。

    整行（Canvas 全部区域）都可点击、可悬停。行高固定，避免刷新时跳动。
    """

    HEIGHT = 60

    def __init__(
        self,
        master: tkinter.Misc,
        fonts: dict[str, tkfont.Font],
        snapshot: tuple[str, str, int, str, str, bool],
        hotkey_text: str,
        on_click: Callable[["_DeviceRow"], None],
    ) -> None:
        super().__init__(
            master,
            height=self.HEIGHT,
            bg=BG,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
            takefocus=0,
        )
        self._fonts = fonts
        self._on_click = on_click
        self._snapshot = snapshot
        self.hotkey_text = hotkey_text or ""
        self.switching = False
        self._hovered = False
        self._width = 0

        self.bind("<Configure>", self._on_configure)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_press)
        self._redraw()

    # ------------------------------------------------------------- 只读属性
    @property
    def device_id(self) -> str:
        return self._snapshot[0]

    @property
    def kind(self) -> str:
        return self._snapshot[1]

    @property
    def index(self) -> int:
        return self._snapshot[2]

    @property
    def name(self) -> str:
        return self._snapshot[3]

    @property
    def iface(self) -> str:
        return self._snapshot[4]

    @property
    def is_default(self) -> bool:
        return self._snapshot[5]

    def snapshot(self) -> tuple[str, str, int, str, str, bool]:
        """当前展示的数据快照，供 refresh 判断是否需要重绘。"""
        return self._snapshot

    # ------------------------------------------------------------- 外部更新
    def update_snapshot(self, snapshot: tuple[str, str, int, str, str, bool]) -> None:
        if snapshot != self._snapshot:
            self._snapshot = snapshot
            self._redraw()

    def set_hotkey_text(self, text: str) -> None:
        text = text or ""
        if text != self.hotkey_text:
            self.hotkey_text = text
            self._redraw()

    def set_switching(self, flag: bool) -> None:
        flag = bool(flag)
        if flag != self.switching:
            self.switching = flag
            self._redraw()

    def visible_texts(self) -> list[str]:
        """当前画在卡片上的文字（测试用：可断言「当前」「切换中…」等）。"""
        result: list[str] = []
        for item in self.find_all():
            if self.type(item) == "text":
                result.append(self.itemcget(item, "text"))
        return result

    # ------------------------------------------------------------- 事件处理
    def _on_configure(self, event: Any) -> None:
        if abs(int(event.width) - self._width) >= 1:
            self._width = int(event.width)
            self._redraw()

    def _on_enter(self, _event: Any = None) -> None:
        if not self._hovered:
            self._hovered = True
            self._redraw()

    def _on_leave(self, _event: Any = None) -> None:
        if self._hovered:
            self._hovered = False
            self._redraw()

    def _on_press(self, _event: Any = None) -> None:
        if self.switching:
            return
        self.set_switching(True)
        self._on_click(self)

    # ------------------------------------------------------------- 自绘
    def _row_bg(self) -> str:
        if self.switching:
            return SWITCH_HOVER if self._hovered else SWITCH_BG
        if self.is_default:
            return SURFACE_DEFAULT_HOVER if self._hovered else SURFACE_DEFAULT
        return SURFACE_HOVER if self._hovered else SURFACE

    def _border_color(self) -> str:
        if self.switching:
            return "#3f5a8c"
        if self._hovered:
            return "#3d414c"
        return DEFAULT_BORDER if self.is_default else SURFACE_BORDER

    def _redraw(self) -> None:
        width = max(self._width or 200, 120)
        height = self.HEIGHT
        bg = self._row_bg()
        self.configure(bg=bg)
        self.delete("all")

        _round_rect(self, 1, 1, width - 1, height - 1, 10, fill=bg,
                    outline=self._border_color(), width=1)

        # 序号圆徽标：默认设备用强调色实心
        center_x, center_y = 32, height // 2
        if self.is_default:
            badge_fill = ACCENT
            badge_text_fill = WHITE
        else:
            badge_fill = BADGE_BG
            badge_text_fill = "#c2c6d0" if self._hovered else TEXT_MUTED
        self.create_oval(center_x - 15, center_y - 15, center_x + 15, center_y + 15,
                         fill=badge_fill, outline="")
        self.create_text(center_x, center_y - 1, text=str(self.index),
                         font=self._fonts["badge"], fill=badge_text_fill)

        # 右侧：热键提示 + 「当前」胶囊。先给右侧留出固定宽度，
        # 保证「切换中…」和正常热键提示切换时设备名不会被挤动、也不会重叠。
        text_x = 58
        right = width - 14
        if self.switching:
            hotkey_display = "切换中…"
            hotkey_fill = ACCENT
        elif self.hotkey_text:
            hotkey_display = self.hotkey_text
            hotkey_fill = TEXT_MUTED
        else:
            hotkey_display = "未绑定"
            hotkey_fill = TEXT_FAINT
        hotkey_font = self._fonts["hotkey"]
        reserved_hotkey_width = max(
            hotkey_font.measure(self.hotkey_text or "未绑定"),
            hotkey_font.measure("切换中…"),
        )
        pill_width, pill_height = 46, 21
        pill_zone = (pill_width + 10) if self.is_default else 0
        hotkey_anchor_x = right - pill_zone
        max_text_px = max(70, hotkey_anchor_x - reserved_hotkey_width - 10 - text_x)

        name_text = _ellipsize(self.name, max_text_px, self._fonts["name"])
        iface_text = _ellipsize(self.iface, max_text_px, self._fonts["iface"])
        self.create_text(text_x, 24, text=name_text, anchor="w",
                         font=self._fonts["name"], fill=TEXT)
        if iface_text:
            self.create_text(text_x, 44, text=iface_text, anchor="w",
                             font=self._fonts["iface"], fill=TEXT_MUTED)

        self.create_text(hotkey_anchor_x, center_y, text=hotkey_display, anchor="e",
                         font=hotkey_font, fill=hotkey_fill)

        if self.is_default:
            pill_x1 = right - pill_width
            pill_y1 = center_y - pill_height / 2
            pill_y2 = center_y + pill_height / 2
            _round_rect(self, pill_x1, pill_y1, right, pill_y2, 9,
                        fill=ACCENT_SOFT, outline="#32507e", width=1)
            self.create_text((pill_x1 + right) / 2, center_y, text="当前",
                             font=self._fonts["pill"], fill=ACCENT_TEXT)


class _Section:
    """一个设备分区：分区标题 + 数量小标记 + 循环热键提示 + 音量条 + 行容器。"""

    def __init__(
        self,
        master: tkinter.Misc,
        fonts: dict[str, tkfont.Font],
        kind: str,
        title: str,
        empty_text: str,
        on_volume: Callable[[str, float], None] | None = None,
    ) -> None:
        self.kind = kind
        self.rows: dict[str, _DeviceRow] = {}
        self._count = -1
        self._fonts = fonts

        self.root = tkinter.Frame(master, bg=BG)
        self.title_row = tkinter.Frame(self.root, bg=BG)
        self.title_row.pack(fill="x", pady=(8, 2))

        self.title_label = tkinter.Label(
            self.title_row, text=title, font=fonts["section"],
            fg=TEXT, bg=BG, anchor="w",
        )
        self.title_label.pack(side="left")

        self.count_canvas = tkinter.Canvas(
            self.title_row, width=30, height=18, bg=BG,
            highlightthickness=0, bd=0,
        )
        self.count_canvas.pack(side="left", padx=(8, 0))
        self._draw_count(0)

        self.cycle_label = tkinter.Label(
            self.title_row, text="", font=fonts["help"],
            fg=TEXT_FAINT, bg=BG, anchor="e",
        )
        self.cycle_label.pack(side="right")

        # 分区标题下面的音量条（拖动 -> controller.set_volume）
        self.volume_bar = _VolumeBar(self.root, fonts, kind, on_volume)
        self.volume_bar.pack(fill="x", pady=(0, 2))

        self.rows_frame = tkinter.Frame(self.root, bg=BG)
        self.rows_frame.pack(fill="x")

        self.empty_label = tkinter.Label(
            self.root, text=empty_text, font=fonts["iface"],
            fg=TEXT_FAINT, bg=BG, anchor="w",
        )
        self._empty_visible = False

    # ------------------------------------------------------------------
    def set_count(self, count: int) -> None:
        if count != self._count:
            self._count = count
            self._draw_count(count)

    def set_empty(self, empty: bool) -> None:
        empty = bool(empty)
        if empty == self._empty_visible:
            return
        self._empty_visible = empty
        if empty:
            self.empty_label.pack(fill="x", pady=(6, 8))
        else:
            self.empty_label.pack_forget()

    def set_cycle_hint(self, text: str) -> None:
        if text != self.cycle_label.cget("text"):
            self.cycle_label.configure(text=text)

    def bind_wheel(self, handler: Callable[[Any], None]) -> None:
        for widget in (self.title_label, self.count_canvas, self.volume_bar,
                       self.cycle_label, self.empty_label, self.rows_frame):
            widget.bind("<MouseWheel>", handler)

    def _draw_count(self, count: int) -> None:
        self.count_canvas.delete("all")
        _round_rect(self.count_canvas, 1, 1, 29, 17, 8,
                    fill="#30333b", outline="")
        self.count_canvas.create_text(
            15, 9, text=str(count),
            font=self._fonts["count"], fill=TEXT_MUTED,
        )


class MainWindow(tkinter.Tk):
    """主窗口。

    ``controller`` 只需提供 GuiController 协议的 5 个方法；
    ``config`` 为 ``config.load_config()`` 返回的 dict（用到 ``window.geometry``、
    ``window.topmost``、``hotkeys``）。
    """

    def __init__(self, controller: Any, config: dict[str, Any] | None = None) -> None:
        super().__init__()
        self.controller = controller
        self.config_data: dict[str, Any] = dict(config or {})
        self._destroyed = False

        win_cfg = self.config_data.get("window")
        if not isinstance(win_cfg, dict):
            win_cfg = {}
        self._topmost_config = bool(win_cfg.get("topmost", False))

        self._fonts = self._build_fonts()
        self._help_specs: dict[str, str] = {}
        self.help_labels: dict[str, tkinter.Label] = {}
        self.sections: dict[str, _Section] = {}
        self.volume_bars: dict[str, _VolumeBar] = {}
        self._banner: tkinter.Frame | None = None
        self._banner_label: tkinter.Label | None = None
        self._banner_after: str | None = None
        self._banner_seq = 0
        self._restore_topmost_after: str | None = None

        self._setup_window(win_cfg)
        self._build_ui()
        self._init_hotkey_help()
        self._enable_dark_titlebar()

    # ================================================================ 初始化
    def _build_fonts(self) -> dict[str, tkfont.Font]:
        def make(size: int, weight: str = "normal") -> tkfont.Font:
            return tkfont.Font(self, family=FONT_FAMILY, size=size, weight=weight)

        return {
            "title": make(17, "bold"),
            "subtitle": make(9),
            "section": make(11, "bold"),
            "count": make(9, "bold"),
            "badge": make(10, "bold"),
            "name": make(13, "bold"),
            "iface": make(10),
            "hotkey": make(9),
            "pill": make(9),
            "help": make(9),
            "help_key": make(9, "bold"),
            "status": make(9),
            "button": make(10),
            "button_bold": make(10, "bold"),
            "banner": make(10),
        }

    def _setup_window(self, win_cfg: dict[str, Any]) -> None:
        self.title(WINDOW_TITLE)
        self.configure(bg=BG)
        self.resizable(True, True)
        self.minsize(MIN_WIDTH, MIN_HEIGHT)

        geometry = DEFAULT_GEOMETRY
        candidate = win_cfg.get("geometry")
        if isinstance(candidate, str) and _GEOMETRY_RE.match(candidate.strip()):
            geometry = candidate.strip()
        try:
            self.geometry(geometry)
        except tkinter.TclError:
            self.geometry(DEFAULT_GEOMETRY)

        if self._topmost_config:
            try:
                self.attributes("-topmost", True)
            except tkinter.TclError:
                pass

        # 窗口关闭按钮 = 隐藏窗口（热键可再唤出），不是退出程序。
        # app.py 之后若重新绑定同行为也不冲突。
        self.protocol("WM_DELETE_WINDOW", self._on_close_requested)

    def _build_ui(self) -> None:
        # ------------------------------------------------------------ 顶部
        self._header = tkinter.Frame(self, bg=BG)
        self._header.pack(side="top", fill="x", padx=22, pady=(18, 8))

        title_block = tkinter.Frame(self._header, bg=BG)
        title_block.pack(side="left")
        self._title_label = tkinter.Label(
            title_block, text="音频快捷切换", font=self._fonts["title"],
            fg=TEXT, bg=BG, anchor="w",
        )
        self._title_label.pack(anchor="w")
        self._subtitle_label = tkinter.Label(
            title_block, text="AudioSwitch · 全局热键快速切换",
            font=self._fonts["subtitle"], fg=TEXT_MUTED, bg=BG, anchor="w",
        )
        self._subtitle_label.pack(anchor="w", pady=(1, 0))

        self._refresh_top_button = self._make_button(
            self._header, "刷新", self._on_refresh_clicked, "accent"
        )
        self._refresh_top_button.pack(side="right", pady=(6, 0))

        # ------------------------------------------------------------ 底部（先 pack 到底部）
        self._footer = tkinter.Frame(self, bg=BG)
        self._footer.pack(side="bottom", fill="x", padx=22, pady=(8, 14))

        separator = tkinter.Frame(self._footer, bg=SURFACE_BORDER, height=1)
        separator.pack(fill="x", pady=(0, 10))

        help_grid = tkinter.Frame(self._footer, bg=BG)
        help_grid.pack(fill="x")
        for column in range(2):
            help_grid.grid_columnconfigure(column, weight=1)

        self.help_labels = {}
        for position, (action, label_text) in enumerate(_HELP_ACTIONS):
            row_index, column_index = divmod(position, 2)
            cell = tkinter.Frame(help_grid, bg=BG)
            cell.grid(row=row_index, column=column_index, sticky="ew",
                      padx=(0, 18), pady=1)
            name_label = tkinter.Label(
                cell, text=label_text, font=self._fonts["help"],
                fg=TEXT_MUTED, bg=BG, anchor="w",
            )
            name_label.pack(side="left")
            value_label = tkinter.Label(
                cell, text="—", font=self._fonts["help_key"],
                fg=TEXT, bg=BG, anchor="e",
            )
            value_label.pack(side="right")
            self.help_labels[action] = value_label

        status_bar = tkinter.Frame(self._footer, bg=BG)
        status_bar.pack(fill="x", pady=(10, 0))
        status_bar.grid_columnconfigure(0, weight=1)

        self._status_label = tkinter.Label(
            status_bar, text="正在加载设备…", font=self._fonts["status"],
            fg=TEXT_MUTED, bg=BG, anchor="w",
        )
        self._status_label.grid(row=0, column=0, sticky="w")

        button_box = tkinter.Frame(status_bar, bg=BG)
        button_box.grid(row=0, column=1, sticky="e")
        self._refresh_button = self._make_button(
            button_box, "刷新", self._on_refresh_clicked, "ghost"
        )
        self._refresh_button.pack(side="left", padx=(0, 8))
        self._settings_button = self._make_button(
            button_box, "设置", self._on_settings_clicked, "ghost"
        )
        self._settings_button.pack(side="left", padx=(0, 8))
        self._hide_button = self._make_button(
            button_box, "隐藏窗口", self._on_hide_clicked, "ghost"
        )
        self._hide_button.pack(side="left", padx=(0, 8))
        self._quit_button = self._make_button(
            button_box, "退出", self._on_quit_clicked, "danger"
        )
        self._quit_button.pack(side="left")

        # ------------------------------------------------------------ 中部可滚动区域
        self._body_holder = tkinter.Frame(self, bg=BG)
        self._body_holder.pack(side="top", fill="both", expand=True, padx=22)

        self._body_canvas = tkinter.Canvas(
            self._body_holder, bg=BG, highlightthickness=0, bd=0,
            yscrollincrement=18,
        )
        self._body_canvas.pack(side="left", fill="both", expand=True)
        self._body_inner = tkinter.Frame(self._body_canvas, bg=BG)
        self._body_window = self._body_canvas.create_window(
            (0, 0), window=self._body_inner, anchor="nw"
        )
        self._body_inner.bind("<Configure>", self._on_body_inner_configure)
        self._body_canvas.bind("<Configure>", self._on_body_canvas_configure)
        self._body_canvas.bind("<MouseWheel>", self._on_mousewheel)
        self._body_inner.bind("<MouseWheel>", self._on_mousewheel)

        for kind, title, empty_text in (
            ("output", "输出设备", "未检测到输出设备"),
            ("input", "输入设备", "未检测到输入设备"),
        ):
            section = _Section(
                self._body_inner, self._fonts, kind, title, empty_text,
                on_volume=self._on_volume_changed,
            )
            section.root.pack(fill="x")
            section.bind_wheel(self._on_mousewheel)
            self.sections[kind] = section
            self.volume_bars[kind] = section.volume_bar

        tkinter.Frame(self._body_inner, bg=BG, height=4).pack(fill="x")

    def _make_button(
        self,
        parent: tkinter.Misc,
        text: str,
        command: Callable[[], None],
        style: str = "ghost",
    ) -> tkinter.Button:
        """扁平按钮：无边框、悬停变色，和深色主题一致。"""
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
            "danger": {
                "bg": SURFACE, "fg": "#ff9a9e", "hover": "#3d2b31",
                "active_bg": "#4a3037", "active_fg": "#ffb4b7",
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
        button.bind("<Enter>", lambda _e: self._safe_configure(button, bg=spec["hover"]))
        button.bind("<Leave>", lambda _e: self._safe_configure(button, bg=spec["bg"]))
        return button

    @staticmethod
    def _safe_configure(widget: tkinter.Misc, **kwargs: Any) -> None:
        try:
            widget.configure(**kwargs)
        except tkinter.TclError:
            pass

    def _enable_dark_titlebar(self) -> None:
        """尽量把系统标题栏也切成深色（Windows 10 1809+），失败静默忽略。"""
        try:
            import ctypes

            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id()) or self.winfo_id()
            value = ctypes.c_int(1)
            for attribute in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE，兼容旧版本号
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

    def _init_hotkey_help(self) -> None:
        hotkeys = self.config_data.get("hotkeys")
        self._help_specs = {}
        if isinstance(hotkeys, dict):
            for action, spec in hotkeys.items():
                if isinstance(spec, str) and spec.strip():
                    self._help_specs[str(action)] = spec.strip()
        self._refresh_help_widgets()

    # ================================================================ 滚动
    def _on_body_inner_configure(self, _event: Any = None) -> None:
        try:
            bbox = self._body_canvas.bbox("all")
            if bbox:
                self._body_canvas.configure(scrollregion=bbox)
                if bbox[3] - bbox[1] <= self._body_canvas.winfo_height():
                    self._body_canvas.yview_moveto(0)
        except tkinter.TclError:
            pass

    def _on_body_canvas_configure(self, event: Any) -> None:
        try:
            self._body_canvas.itemconfigure(self._body_window, width=max(1, int(event.width)))
        except tkinter.TclError:
            pass

    def _on_mousewheel(self, event: Any) -> None:
        try:
            bbox = self._body_canvas.bbox("all")
            if not bbox or bbox[3] - bbox[1] <= self._body_canvas.winfo_height():
                return
            step = int(-event.delta / 120)
            if step == 0:
                step = -1 if event.delta > 0 else 1
            self._body_canvas.yview_scroll(step * 3, "units")
        except tkinter.TclError:
            pass

    # ================================================================ 设备刷新
    @staticmethod
    def _snapshot_of(device: Any, kind: str, position: int) -> tuple[str, str, int, str, str, bool]:
        device_id = str(_field(device, "id", "") or f"{kind}-{position + 1}")
        index = _field(device, "index", position + 1)
        try:
            index = int(index)
        except (TypeError, ValueError):
            index = position + 1
        name = str(_field(device, "name", "") or "未知设备")
        iface = str(_field(device, "iface", "") or "")
        is_default = bool(_field(device, "is_default", False))
        return (device_id, kind, index, name, iface, is_default)

    def refresh(self, outputs: list[Any], inputs: list[Any]) -> None:
        """用最新设备快照重建两个分区列表（GUI 线程调用，列表没变化就不动）。"""
        if self._destroyed:
            return
        if not self._is_gui_thread():
            self._schedule(lambda: self.refresh(outputs, inputs))
            return
        try:
            self._sync_section("output", list(outputs or []))
            self._sync_section("input", list(inputs or []))
        except tkinter.TclError:
            pass

    def _sync_section(self, kind: str, devices: list[Any]) -> None:
        section = self.sections.get(kind)
        if section is None:
            return
        snapshots = [self._snapshot_of(device, kind, pos) for pos, device in enumerate(devices)]
        keys = [snapshot[0] for snapshot in snapshots]
        existing_keys = list(section.rows.keys())
        structural_change = keys != existing_keys

        if structural_change:
            for key in existing_keys:
                if key not in keys:
                    section.rows.pop(key).destroy()
            for snapshot in snapshots:
                key = snapshot[0]
                if key not in section.rows:
                    row = _DeviceRow(
                        section.rows_frame, self._fonts, snapshot,
                        self._hotkey_for(kind, snapshot[2]), self._handle_row_click,
                    )
                    row.bind("<MouseWheel>", self._on_mousewheel)
                    section.rows[key] = row
            # 统一重排（同一事件循环内完成，不会出现闪烁）
            for row in section.rows.values():
                row.pack_forget()
            for key in keys:
                section.rows[key].pack(fill="x", pady=2)

        for snapshot in snapshots:
            row = section.rows[snapshot[0]]
            if row.snapshot() != snapshot:
                row.update_snapshot(snapshot)
            hotkey_text = self._hotkey_for(kind, snapshot[2])
            if row.hotkey_text != hotkey_text:
                row.set_hotkey_text(hotkey_text)
            # 上一次 refresh 之前点过「切换中…」的行，由这次快照定案
            if row.switching:
                row.set_switching(False)

        section.set_count(len(snapshots))
        section.set_empty(not snapshots)

    # ================================================================ 音量
    def set_volume_level(self, kind: str, value: float | None) -> None:
        """更新某类设备「当前默认设备」的音量条。

        ``value`` 为 0.0-1.0；``None`` 表示拿不到音量，显示 ``—``。
        与用户拖动互不打架：滑块正在被拖时忽略外部刷新，松手后再同步
        （外部通常会在拖动结束后由 ``app.py`` 推送真实音量）。
        """
        if self._destroyed:
            return
        if not self._is_gui_thread():
            self._schedule(lambda: self.set_volume_level(kind, value))
            return
        bar = self.volume_bars.get(str(kind))
        if bar is None:
            return
        try:
            bar.set_level(value)
        except tkinter.TclError:
            pass

    def _on_volume_changed(self, kind: str, value: float) -> None:
        """滑块拖动回调：交给 controller 去设置系统音量（失败会弹错误横幅）。"""
        self._call_controller("set_volume", kind, float(value))

    # ================================================================ 热键说明
    def set_hotkey_help(self, hotkeys: dict[str, str]) -> None:
        """更新界面上展示的热键说明（底部说明区 + 每行右侧提示）。"""
        if self._destroyed:
            return
        if not self._is_gui_thread():
            self._schedule(lambda: self.set_hotkey_help(hotkeys))
            return
        specs: dict[str, str] = {}
        if isinstance(hotkeys, dict):
            for action, spec in hotkeys.items():
                if isinstance(spec, str) and spec.strip():
                    specs[str(action)] = spec.strip()
        self._help_specs = specs
        self._refresh_help_widgets()
        try:
            for kind, section in self.sections.items():
                for row in section.rows.values():
                    row.set_hotkey_text(self._hotkey_for(kind, row.index))
        except tkinter.TclError:
            pass

    def _hotkey_for(self, kind: str, index: int) -> str:
        return format_hotkey(self._help_specs.get(f"{kind}_{index}", ""))

    def _refresh_help_widgets(self) -> None:
        for action, label in self.help_labels.items():
            display = format_hotkey(self._help_specs.get(action, ""))
            try:
                label.configure(text=display or "—")
            except tkinter.TclError:
                return
        for kind, section in self.sections.items():
            display = format_hotkey(self._help_specs.get(f"cycle_{kind}", ""))
            section.set_cycle_hint(f"循环  {display}" if display else "循环  —")

    # ================================================================ 状态栏 / 错误提示
    def set_status(self, text: str) -> None:
        """左下角状态栏文本（如 "已连接 3 个输出设备"）。"""
        if self._destroyed:
            return
        if not self._is_gui_thread():
            self._schedule(lambda: self.set_status(text))
            return
        try:
            self._status_label.configure(text=str(text))
        except tkinter.TclError:
            pass

    def notify_error(self, text: str) -> None:
        """非模态错误提示：窗口内顶部滑出式横幅，4.5 秒后自动消失，点击可关闭。

        绝不使用 messagebox（会阻塞调用方 / 抢焦点）。
        """
        if self._destroyed:
            return
        if not self._is_gui_thread():
            self._schedule(lambda: self.notify_error(text))
            return
        message = str(text or "").strip() or "发生未知错误"
        try:
            if self._banner is None or self._banner_label is None:
                self._build_banner()
            if self._banner is None or self._banner_label is None:
                return
            self._banner_label.configure(text=f"⚠  {message}")
            self.update_idletasks()
            top = self._body_holder.winfo_y() + 4
            self._banner.place(relx=0.5, y=top, anchor="n", relwidth=0.92)
            self._banner.lift()
            self._banner_seq += 1
            sequence = self._banner_seq
            if self._banner_after is not None:
                try:
                    self.after_cancel(self._banner_after)
                except Exception:
                    pass
            self._banner_after = self.after(4500, lambda: self._hide_banner(sequence))
        except tkinter.TclError:
            pass

    def _build_banner(self) -> None:
        self._banner = tkinter.Frame(
            self, bg=DANGER_BG, bd=0,
            highlightthickness=1, highlightbackground=DANGER_BORDER,
        )
        self._banner_label = tkinter.Label(
            self._banner, text="", font=self._fonts["banner"],
            fg=DANGER_TEXT, bg=DANGER_BG, anchor="w", justify="left",
            wraplength=470,
        )
        self._banner_label.pack(fill="both", expand=True, padx=12, pady=8)
        for widget in (self._banner, self._banner_label):
            widget.configure(cursor="hand2")
            widget.bind("<Button-1>", lambda _e: self._dismiss_banner())

    def _hide_banner(self, sequence: int) -> None:
        if sequence != self._banner_seq or self._destroyed:
            return
        self._dismiss_banner()

    def _dismiss_banner(self) -> None:
        try:
            if self._banner is not None:
                self._banner.place_forget()
        except tkinter.TclError:
            pass
        if self._banner_after is not None:
            try:
                self.after_cancel(self._banner_after)
            except Exception:
                pass
            self._banner_after = None

    # ================================================================ 显隐
    def toggle_show(self, force_show: bool = False) -> None:
        """显示 / 隐藏主窗口（全局热键可能从别的线程调用）。

        ``force_show=True`` 时无论当前状态都强制显示并抬升（用于"程序又被
        启动一次，唤出已有窗口"）；为 False 时正常切换。
        """
        if self._destroyed:
            return
        if not self._is_gui_thread():
            self._schedule(lambda: self.toggle_show(force_show))
            return
        try:
            state = self.state()
        except tkinter.TclError:
            return
        hidden = state in ("withdrawn", "iconic")
        if force_show or hidden:
            try:
                self.deiconify()
                self.lift()
                self.attributes("-topmost", True)
                if not self._topmost_config:
                    # 只是"抬到最前"，随后恢复普通层级，避免永久置顶
                    if self._restore_topmost_after is not None:
                        try:
                            self.after_cancel(self._restore_topmost_after)
                        except Exception:
                            pass
                    self._restore_topmost_after = self.after(
                        150, self._restore_topmost
                    )
                try:
                    self.focus_force()
                except tkinter.TclError:
                    pass
            except tkinter.TclError:
                pass
        else:
            try:
                self.withdraw()
            except tkinter.TclError:
                pass

    def _restore_topmost(self) -> None:
        self._restore_topmost_after = None
        if self._destroyed:
            return
        try:
            self.attributes("-topmost", False)
        except tkinter.TclError:
            pass

    # ================================================================ 控制器回调用
    def _call_controller(self, method: str, *args: Any) -> bool:
        action = _CONTROLLER_ACTION_NAMES.get(method, method)
        function = getattr(self.controller, method, None)
        if not callable(function):
            self.notify_error(f"控制器不支持 {method}()")
            return False
        try:
            function(*args)
            return True
        except Exception as exc:  # 任何控制器异常都不能打穿 GUI 事件循环
            self.notify_error(f"{action}失败：{exc}")
            return False

    def _handle_row_click(self, row: _DeviceRow) -> None:
        if self._destroyed:
            return
        if not self._call_controller("switch_device", row.kind, row.device_id):
            row.set_switching(False)

    def _on_refresh_clicked(self) -> None:
        self._call_controller("reload_devices")

    def _on_hide_clicked(self) -> None:
        self._call_controller("hide_window")

    def _on_settings_clicked(self) -> None:
        # 对话框由 app.py 创建（gui 不 import settings_dialog，避免循环依赖）
        self._call_controller("open_settings")

    def _on_quit_clicked(self) -> None:
        self._call_controller("quit_app")

    def _on_close_requested(self) -> None:
        # 关闭按钮 = 隐藏，真正退出只由「退出」按钮 / 退出热键触发
        self._call_controller("hide_window")

    # ================================================================ 线程辅助
    @staticmethod
    def _is_gui_thread() -> bool:
        return threading.current_thread() is threading.main_thread()

    def _schedule(self, callback: Callable[[], None]) -> None:
        """把回调排到 GUI 事件循环（供非 GUI 线程使用）。"""
        if self._destroyed:
            return
        try:
            self.after(0, callback)
        except (tkinter.TclError, RuntimeError):
            pass

    # ================================================================ 生命周期
    def destroy(self) -> None:
        self._destroyed = True
        for attribute in ("_banner_after", "_restore_topmost_after"):
            after_id = getattr(self, attribute, None)
            if after_id is not None:
                try:
                    self.after_cancel(after_id)
                except Exception:
                    pass
                setattr(self, attribute, None)
        try:
            super().destroy()
        except tkinter.TclError:
            pass
