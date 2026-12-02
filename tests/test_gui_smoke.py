"""主窗口 GUI 冒烟测试（真实创建 tkinter 窗口 + 真实截屏）。

运行方式：
    "C:\\Program Files\\Python312\\python.exe" tests\\test_gui_smoke.py

覆盖内容（对应 docs/CONTRACT.md 第 4 节）：
1. 用假 controller / 假设备快照真实构造 MainWindow，update() 数轮后：
   - 两个分区行数正确、序号徽标 == index、默认设备有「当前」标记（且仅默认有）；
   - 点击第 2 行 -> controller.switch_device("output", <id2>)，该行短暂显示「切换中…」，
     下一次 refresh 定案后恢复；
   - 同样的快照重复 refresh 不重建行（不闪烁）；
   - 换成「2 输出 1 输入」模拟插拔，列表正确更新、消失的行被移除；
   - set_hotkey_help / set_status / toggle_show（隐藏再显示、含跨线程调用）/
     force_show=True / notify_error 全部生效且无异常；
2. 用 PowerShell（System.Drawing CopyFromScreen）截取**窗口客户区**保存 PNG，
   并检查 PNG 尺寸与像素内容（确认真的拍到了窗口，不是黑屏/桌面）；
   另截一张行悬停状态。
3. 控制台中文输出正常，退出码 0。
"""

from __future__ import annotations

import ctypes
import inspect
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import tkinter  # noqa: E402

from audio_switch.config import DEFAULT_BINDINGS  # noqa: E402
from audio_switch.gui import MainWindow  # noqa: E402

PREVIEW = os.path.join(ROOT, "tests", "gui_preview.png")
PREVIEW_HOVER = os.path.join(ROOT, "tests", "gui_preview_hover.png")

# 主题色（用于校验截屏内容确实是我们的窗口）
BG_RGB = (30, 31, 36)        # #1e1f24
CARD_RGB = (42, 44, 51)      # #2a2c33
HOVER_RGB = (51, 55, 66)     # #333742
ACCENT_RGB = (76, 141, 255)  # #4c8dff


# --------------------------------------------------------------------- 工具
class FakeController:
    """记录所有调用的假控制器（实现 GuiController 协议的 5 个方法）。"""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def switch_device(self, kind: str, device_id: str) -> None:
        self.calls.append(("switch_device", kind, device_id))

    def cycle(self, kind: str) -> None:
        self.calls.append(("cycle", kind))

    def hide_window(self) -> None:
        self.calls.append(("hide_window",))

    def quit_app(self) -> None:
        self.calls.append(("quit_app",))

    def reload_devices(self) -> None:
        self.calls.append(("reload_devices",))


def make_device(kind: str, index: int, name: str, iface: str, is_default: bool = False):
    """鸭子类型的假设备对象（只带 core_audio.AudioDevice 的字段）。"""
    return SimpleNamespace(
        id=f"{{{kind}-endpoint-{index}}}",
        name=name,
        kind=kind,
        iface=iface,
        is_default=is_default,
        index=index,
    )


def outputs_v1() -> list:
    return [
        make_device("output", 1, "1 - Mi Monitor", "AMD High Definition Audio Device"),
        make_device("output", 2, "Redmi 显示器音频", "USB", is_default=True),
        make_device("output", 3, "Misiom-Alpha Pro", "USB"),
    ]


def inputs_v1() -> list:
    return [
        make_device("input", 1, "麦克风 (Misiom-Alpha Pro)", "USB", is_default=True),
        make_device("input", 2, "Microphone (Redmi 显示器音频)", "HDAUDIO"),
    ]


def outputs_v2() -> list:
    """模拟插拔后的快照：Misiom-Alpha Pro 拔掉，默认设备变成第 1 个。"""
    return [
        make_device("output", 1, "1 - Mi Monitor", "AMD High Definition Audio Device", is_default=True),
        make_device("output", 2, "Redmi 显示器音频", "USB"),
    ]


def inputs_v2() -> list:
    return [
        make_device("input", 1, "麦克风 (Misiom-Alpha Pro)", "USB", is_default=True),
    ]


def build_config(topmost: bool = True) -> dict:
    return {
        "window": {"geometry": "560x700+200+80", "topmost": topmost},
        "hotkeys": dict(DEFAULT_BINDINGS),
    }


def pump(window: tkinter.Tk, rounds: int = 5) -> None:
    """跑几轮 GUI 事件循环，让 after/重绘落地。"""
    for _ in range(rounds):
        window.update()
        time.sleep(0.015)


def wait_until(window: tkinter.Tk, predicate, timeout: float = 2.0) -> bool:
    """在 GUI 事件循环里等待某个条件成立（最多 timeout 秒）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        window.update()
        if predicate():
            return True
        time.sleep(0.02)
    window.update()
    return predicate()


def run_mainloop_until(window: tkinter.Tk, predicate, timeout: float = 2.0,
                       starter=None) -> bool:
    """临时跑真实 mainloop 直到条件成立（用于验证"别的线程里调用 Tk"）。

    真实程序里主线程一直在 mainloop 中，所以热键线程调用 ``after(0, ...)`` 是安全的；
    测试里必须也模拟"主线程正在 mainloop"这一前提，不能阻塞在 thread.join() 上。
    """
    started_at = time.time()

    def poll() -> None:
        if predicate() or time.time() - started_at > timeout:
            window.quit()
        else:
            window.after(20, poll)

    window.after(20, poll)
    if starter is not None:
        window.after(60, starter)
    window.mainloop()
    window.update()
    return predicate()


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"  [PASS] {message}")


# --------------------------------------------------------------- 截屏相关
def _capture_via_powershell(path: str, x: int, y: int, width: int, height: int) -> tuple[bool, str]:
    """用 PowerShell 5.1 + System.Drawing CopyFromScreen 截取屏幕区域。"""
    script = (
        "Add-Type -AssemblyName System.Drawing\n"
        f"$bmp = New-Object System.Drawing.Bitmap({width}, {height})\n"
        "$g = [System.Drawing.Graphics]::FromImage($bmp)\n"
        f"$g.CopyFromScreen({x}, {y}, 0, 0, $bmp.Size)\n"
        f"$bmp.Save('{path}', [System.Drawing.Imaging.ImageFormat]::Png)\n"
        "$g.Dispose()\n"
        "$bmp.Dispose()\n"
    )
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            return False, (result.stderr or result.stdout or "").strip()[:400]
    except Exception as exc:  # 启动失败等
        return False, f"{type(exc).__name__}: {exc}"
    if not (os.path.exists(path) and os.path.getsize(path) > 0):
        return False, "PowerShell 未生成 PNG"
    return True, ""


def _capture_via_pil(path: str, x: int, y: int, width: int, height: int) -> tuple[bool, str]:
    """兜底：PIL ImageGrab（同样是 GDI 截屏）。"""
    try:
        from PIL import ImageGrab

        ImageGrab.grab(bbox=(x, y, x + width, y + height)).save(path)
        return True, ""
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def capture_window(window: tkinter.Tk, path: str) -> tuple[int, int, int, int]:
    """把窗口客户区截屏保存到 path，返回窗口屏幕坐标与尺寸。"""
    window.update_idletasks()
    window.update()
    x, y = window.winfo_rootx(), window.winfo_rooty()
    width, height = window.winfo_width(), window.winfo_height()
    if width < 2 or height < 2:
        raise AssertionError(f"窗口尺寸异常：{width}x{height}")
    ok, reason = _capture_via_powershell(path, x, y, width, height)
    if not ok:
        print(f"  [WARN] PowerShell 截屏失败（{reason}），改用 PIL.ImageGrab 兜底")
        ok, reason = _capture_via_pil(path, x, y, width, height)
    if not ok:
        raise AssertionError(f"截屏失败：{reason}")
    return x, y, width, height


def validate_png(path: str, expected_size: tuple[int, int], title: str) -> dict:
    """检查 PNG 存在、尺寸合理，且像素内容确实是我们的深色窗口（不是黑屏/桌面）。"""
    from PIL import Image

    check(os.path.exists(path), f"{title} 已生成：{path}")
    check(os.path.getsize(path) > 4000, f"{title} 文件大小合理（{os.path.getsize(path)} 字节）")
    with Image.open(path) as image:
        width, height = image.size
        rgb = image.convert("RGB")
    check((width, height) == expected_size, f"{title} 尺寸 {width}x{height} == 窗口客户区尺寸")
    check(width > 400 and height > 500, f"{title} 尺寸 > 400x500")
    check(rgb.getpixel((2, 2)) == BG_RGB, f"{title} 左上角是窗口背景色 #1e1f24（不是黑屏/桌面）")
    palette = rgb.getcolors(maxcolors=width * height) or []
    counter = {color: count for count, color in palette}
    check(len(palette) > 300, f"{title} 颜色丰富（{len(palette)} 种，说明有文字/抗锯齿，不是纯色块）")
    check(counter.get(BG_RGB, 0) > 3000, f"{title} 包含窗口背景像素（{counter.get(BG_RGB, 0)} 个）")
    check(counter.get(CARD_RGB, 0) > 1500, f"{title} 包含设备卡片像素（{counter.get(CARD_RGB, 0)} 个）")
    check(counter.get(ACCENT_RGB, 0) > 200, f"{title} 包含强调色像素（{counter.get(ACCENT_RGB, 0)} 个）")
    return counter


# --------------------------------------------------------------------- 主流程
def main() -> int:
    print("=" * 68)
    print("AudioSwitch 主窗口 GUI 冒烟测试")
    print("=" * 68)

    # 0) 契约签名自检
    print("\n[0] 检查 MainWindow 签名与契约一致")
    init_params = list(inspect.signature(MainWindow.__init__).parameters)
    check(init_params == ["self", "controller", "config"], f"__init__ 签名 {init_params}")
    check(list(inspect.signature(MainWindow.refresh).parameters) == ["self", "outputs", "inputs"],
          "refresh(outputs, inputs) 签名正确")
    check(list(inspect.signature(MainWindow.set_hotkey_help).parameters) == ["self", "hotkeys"],
          "set_hotkey_help(hotkeys) 签名正确")
    check(list(inspect.signature(MainWindow.set_status).parameters) == ["self", "text"],
          "set_status(text) 签名正确")
    toggle_params = inspect.signature(MainWindow.toggle_show).parameters
    check(list(toggle_params) == ["self", "force_show"] and toggle_params["force_show"].default is False,
          "toggle_show(force_show=False) 签名正确")
    check(list(inspect.signature(MainWindow.notify_error).parameters) == ["self", "text"],
          "notify_error(text) 签名正确")
    check(getattr(MainWindow, "notify_error", None) is not None, "类本身可正常导入（无顶层副作用）")

    controller = FakeController()
    window = MainWindow(controller, build_config(topmost=True))
    try:
        pump(window, 8)
        check(window.title() == "音频快捷切换 · AudioSwitch", f"窗口标题正确：{window.title()}")
        check(window.winfo_width() == 560 and window.winfo_height() == 700,
              f"窗口尺寸 560x700（实际 {window.winfo_width()}x{window.winfo_height()}）")
        check(window.minsize() == (480, 560), f"最小尺寸 480x560（实际 {window.minsize()}）")
        resizable = window.resizable()
        check(all(int(value) for value in resizable), f"窗口允许缩放（resizable={resizable}）")

        # 1) 首次 refresh：行数 / 徽标 / 默认标记
        print("\n[1] refresh() 渲染设备列表（3 输出 + 2 输入）")
        window.refresh(outputs_v1(), inputs_v1())
        pump(window, 6)

        output_rows = window.sections["output"].rows
        input_rows = window.sections["input"].rows
        check(len(output_rows) == 3, f"输出分区渲染 3 行（实际 {len(output_rows)}）")
        check(len(input_rows) == 2, f"输入分区渲染 2 行（实际 {len(input_rows)}）")
        check(list(output_rows.keys()) == [d.id for d in outputs_v1()], "输出行顺序与快照一致")
        check(list(input_rows.keys()) == [d.id for d in inputs_v1()], "输入行顺序与快照一致")

        for row in list(output_rows.values()) + list(input_rows.values()):
            texts = row.visible_texts()
            check(any(text == row.name or row.name.startswith(text.rstrip("…"))
                      for text in texts), f"'{row.name}' 的设备名已绘制")
            check(str(row.index) in texts, f"行号徽标显示 index={row.index}")
            check(("当前" in texts) == row.is_default,
                  f"'{row.name}' 的「当前」标记正确（is_default={row.is_default}）")
            check(row.winfo_ismapped(), f"'{row.name}' 行已显示在窗口里")

        default_outputs = [row for row in output_rows.values() if row.is_default]
        default_inputs = [row for row in input_rows.values() if row.is_default]
        check(len(default_outputs) == 1 and default_outputs[0].index == 2, "输出默认项是第 2 个（Redmi）")
        check(len(default_inputs) == 1 and default_inputs[0].index == 1, "输入默认项是第 1 个（麦克风）")

        # 2) 点击第 2 行 -> switch_device("output", id2)
        print("\n[2] 点击设备行 -> controller.switch_device(kind, id)")
        second_row = list(output_rows.values())[1]
        second_id = second_row.device_id
        second_row.event_generate("<Button-1>", x=20, y=20)
        pump(window, 3)
        check(controller.calls and controller.calls[-1] == ("switch_device", "output", second_id),
              f"点击第 2 行调用 switch_device('output', {second_id})，实际 {controller.calls[-1] if controller.calls else None}")
        check(second_row.switching, "点击后该行进入「切换中」状态")
        check("切换中…" in second_row.visible_texts(), "该行绘制了「切换中…」视觉反馈")

        # 3) 同样的快照再 refresh：不重建行（不闪烁），并清除切换中状态
        print("\n[3] 相同快照重复 refresh：不重建行 + 切换中状态定案")
        before_rows = {key: id(row) for key, row in output_rows.items()}
        before_items = {key: len(row.find_all()) for key, row in output_rows.items()}
        window.refresh(outputs_v1(), inputs_v1())
        pump(window, 4)
        after_rows = {key: id(row) for key, row in window.sections["output"].rows.items()}
        after_items = {key: len(row.find_all()) for key, row in window.sections["output"].rows.items()}
        check(before_rows == after_rows, "列表未变化时不重建行控件（无闪烁）")
        check(before_items == after_items, "列表未变化时不重绘行内容（无闪烁）")
        check(not second_row.switching, "下一次 refresh 后「切换中」状态被清除")
        check("切换中…" not in second_row.visible_texts(), "「切换中…」文字已恢复为热键提示")

        # 4) 模拟插拔：2 输出 1 输入
        print("\n[4] 模拟设备插拔（2 输出 + 1 输入）")
        window.refresh(outputs_v2(), inputs_v2())
        pump(window, 6)
        new_output_rows = window.sections["output"].rows
        new_input_rows = window.sections["input"].rows
        check(len(new_output_rows) == 2, f"输出分区更新为 2 行（实际 {len(new_output_rows)}）")
        check(len(new_input_rows) == 1, f"输入分区更新为 1 行（实际 {len(new_input_rows)}）")
        check(list(new_output_rows.keys()) == [d.id for d in outputs_v2()], "输出行随快照更新")
        check(outputs_v1()[2].id not in new_output_rows, "被拔掉的设备行已移除")
        check(inputs_v1()[1].id not in new_input_rows, "被拔掉的输入设备行已移除")
        check(new_output_rows[outputs_v2()[0].id].is_default, "新的默认设备标记为「当前」")
        check("当前" in new_output_rows[outputs_v2()[0].id].visible_texts(), "新默认行绘制了「当前」胶囊")

        # 4b) 空列表（例如音频服务暂时不可用）
        print("\n[4b] 空设备列表与恢复")
        window.refresh([], [])
        pump(window, 4)
        check(len(window.sections["output"].rows) == 0, "空快照时输出分区无行")
        check(window.sections["output"].empty_label.winfo_manager() == "pack",
              "空快照时显示「未检测到输出设备」占位提示")
        check(window.sections["input"].empty_label.winfo_manager() == "pack",
              "空快照时显示「未检测到输入设备」占位提示")
        window.refresh(outputs_v2(), inputs_v2())
        pump(window, 4)
        check(len(window.sections["output"].rows) == 2, "恢复快照后列表重新出现")

        # 4c) 设备很多时可滚动；最小尺寸 480x560 下仍正常
        print("\n[4c] 大量设备滚动 + 最小尺寸缩放")
        many_outputs = [make_device("output", i, f"输出设备 {i}", "USB", is_default=(i == 1))
                        for i in range(1, 10)]
        many_inputs = [make_device("input", i, f"输入设备 {i}", "HDAUDIO", is_default=(i == 1))
                       for i in range(1, 10)]
        window.refresh(many_outputs, many_inputs)
        pump(window, 5)
        check(len(window.sections["output"].rows) == 9, "9 个输出设备全部渲染")
        canvas = window._body_canvas
        scroll_top = canvas.yview()
        check(scroll_top[1] - scroll_top[0] < 1.0, "设备多时内容超出可视区（可滚动）")
        canvas.event_generate("<MouseWheel>", delta=-120)
        pump(window, 3)
        check(canvas.yview()[0] > 0.0, "鼠标滚轮可以向下滚动设备列表")

        window.geometry("480x560")
        pump(window, 5)
        check(window.winfo_width() == 480 and window.winfo_height() == 560,
              f"可缩放到最小尺寸 480x560（实际 {window.winfo_width()}x{window.winfo_height()}）")
        check(len(window.sections["output"].rows) == 9, "缩小窗口后行控件仍完整")
        window.geometry("560x700")
        pump(window, 8)
        window.refresh(outputs_v2(), inputs_v2())
        pump(window, 5)
        check(len(window.sections["output"].rows) == 2, "恢复常规尺寸与常规设备列表")

        # 5) set_hotkey_help / set_status
        print("\n[5] set_hotkey_help() / set_status()")
        custom_hotkeys = {
            "toggle_show": "ctrl+alt+s",
            "cycle_output": "ctrl+alt+o",
            "cycle_input": "ctrl+alt+i",
            "quit": "ctrl+alt+q",
            "output_1": "ctrl+alt+f9",
            "input_1": "ctrl+alt+shift+2",
        }
        window.set_hotkey_help(custom_hotkeys)
        pump(window, 3)
        first_output_row = list(window.sections["output"].rows.values())[0]
        check(first_output_row.hotkey_text == "Ctrl+Alt+F9",
              f"行内热键提示已更新（实际 '{first_output_row.hotkey_text}'）")
        check("Ctrl+Alt+F9" in first_output_row.visible_texts(), "行内绘制了新的热键提示")
        check(window.help_labels["quit"].cget("text") == "Ctrl+Alt+Q",
              f"底部热键说明已更新（退出 = {window.help_labels['quit'].cget('text')}）")
        check("Ctrl+Alt+O" in window.sections["output"].cycle_label.cget("text"),
              "分区标题的循环热键提示已更新")

        window.set_status("已连接 2 个输出设备 · 1 个输入设备")
        pump(window, 2)
        check(window._status_label.cget("text") == "已连接 2 个输出设备 · 1 个输入设备",
              "状态栏文本已更新")

        # 5b) 底部按钮 / 顶部刷新 / 窗口关闭按钮
        print("\n[5b] 按钮回调与 WM_DELETE_WINDOW")
        window._refresh_top_button.invoke()
        check(controller.calls[-1] == ("reload_devices",), "顶部「刷新」按钮调用 reload_devices()")
        window._refresh_button.invoke()
        check(controller.calls[-1] == ("reload_devices",), "底部「刷新」按钮调用 reload_devices()")
        window._hide_button.invoke()
        check(controller.calls[-1] == ("hide_window",), "「隐藏窗口」按钮调用 hide_window()")
        window._quit_button.invoke()
        check(controller.calls[-1] == ("quit_app",), "「退出」按钮调用 quit_app()")
        close_handler = window.protocol("WM_DELETE_WINDOW")
        window.tk.call(close_handler)
        pump(window, 2)
        check(controller.calls[-1] == ("hide_window",), "WM_DELETE_WINDOW 走 hide_window（隐藏而非退出）")
        check(not window._destroyed, "点击窗口关闭按钮不会销毁窗口")

        # 6) toggle_show：隐藏 / 显示 / 强制显示 / 跨线程调用
        print("\n[6] toggle_show()：隐藏、显示、force_show、跨线程")
        window.toggle_show()
        pump(window, 3)
        check(window.state() == "withdrawn", f"toggle_show() 后窗口隐藏（state={window.state()}）")
        window.toggle_show()
        pump(window, 3)
        check(window.state() in ("normal", "zoomed"), f"再次 toggle_show() 后窗口显示（state={window.state()}）")
        window.toggle_show(force_show=True)
        pump(window, 3)
        check(window.state() in ("normal", "zoomed"), "已显示时 force_show=True 不会误隐藏")

        # 跨线程：模拟热键线程，主线程同时处于 mainloop（真实运行状态）
        thread_ready = threading.Event()

        def _thread_toggle() -> None:
            thread_ready.wait(2.0)
            window.toggle_show()

        worker = threading.Thread(target=_thread_toggle, daemon=True)
        worker.start()
        hidden_ok = run_mainloop_until(
            window, lambda: window.state() == "withdrawn", timeout=2.0,
            starter=thread_ready.set,
        )
        worker.join(timeout=2.0)
        check(hidden_ok, "非 GUI 线程调用 toggle_show() 经 after(0) 转回 GUI 线程并隐藏窗口")
        window.toggle_show(force_show=True)
        check(wait_until(window, lambda: window.state() in ("normal", "zoomed")),
              "force_show=True 强制唤出窗口")

        # 7) 准备截图：恢复完整列表 + 默认热键，窗口真正可见 1.5 秒
        print("\n[7] 截屏验收（窗口保持可见 1.5s，截取窗口客户区）")
        window.geometry("560x700+200+80")
        window.refresh(outputs_v1(), inputs_v1())
        window.set_hotkey_help(dict(DEFAULT_BINDINGS))
        window.set_status("已连接 3 个输出设备 · 2 个输入设备")
        window.deiconify()
        window.lift()
        window.attributes("-topmost", True)
        pump(window, 4)
        window._body_canvas.yview_moveto(0)
        window.update()
        deadline = time.time() + 1.5
        while time.time() < deadline:
            window.update()
            time.sleep(0.02)
        x, y, width, height = capture_window(window, PREVIEW)
        print(f"  窗口客户区：x={x} y={y} w={width} h={height} -> {PREVIEW}")
        validate_png(PREVIEW, (width, height), "gui_preview.png")
        print(f"  [OK] 截屏预览：{PREVIEW}")

        # 8) 可选的悬停态截屏（真实移动鼠标到第一个输出行上；失败则合成 Enter 事件）
        print("\n[8] 行悬停截屏（可选）")
        hover_ok = False
        try:

            class _Point(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

            old_point = _Point()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(old_point))
            first_row = list(window.sections["output"].rows.values())[0]
            target_x = first_row.winfo_rootx() + first_row.winfo_width() // 2
            target_y = first_row.winfo_rooty() + first_row.winfo_height() // 2
            print(f"  鼠标移到第一个输出行：({target_x}, {target_y})")
            ctypes.windll.user32.SetCursorPos(int(target_x), int(target_y))
            real_hover = wait_until(window, lambda: first_row._hovered, timeout=1.5)
            if not real_hover:
                # 真实鼠标事件可能受桌面环境影响：直接给行发 Enter 事件，保证预览图是悬停态
                first_row.event_generate("<Enter>")
                pump(window, 3)
                print("  [WARN] 真实鼠标悬停未触发，改用合成 <Enter> 事件生成悬停态预览")
            time.sleep(0.15)
            window.update()
            capture_window(window, PREVIEW_HOVER)
            counter = validate_png(PREVIEW_HOVER, (width, height), "gui_preview_hover.png")
            hover_ok = counter.get(HOVER_RGB, 0) > 500
            if hover_ok:
                print(f"  [OK] 悬停态截屏：{PREVIEW_HOVER}（悬停色像素 {counter.get(HOVER_RGB, 0)} 个）")
            else:
                print("  [WARN] 悬停态截屏已生成，但未检测到明显悬停色")
            first_row.event_generate("<Leave>")
            ctypes.windll.user32.SetCursorPos(int(old_point.x), int(old_point.y))
        except Exception as exc:  # 悬停截屏是加分项，失败不影响主验收
            print(f"  [WARN] 悬停态截屏跳过：{type(exc).__name__}: {exc}")

        # 9) notify_error：非模态、不阻塞
        print("\n[9] notify_error()：非模态错误提示")
        window.notify_error("测试错误：切换设备失败（这是一条非模态提示）")
        pump(window, 3)
        check(window._banner is not None and window._banner.winfo_manager() == "place",
              "错误横幅已显示（非模态，未阻塞）")
        check("测试错误" in window._banner_label.cget("text"), "错误横幅文本正确")
        window._dismiss_banner()
        pump(window, 2)
        check(window._banner.winfo_manager() == "", "错误横幅可关闭")

        # 10) 销毁后调用不抛异常
        print("\n[10] destroy() 与销毁后的健壮性")
        window.destroy()
        check(window._destroyed, "窗口已销毁")
        window.refresh(outputs_v1(), inputs_v1())  # 销毁后调用应是安全的空操作
        window.set_status("销毁后调用")
        window.notify_error("销毁后调用")
        print("  [PASS] 销毁后调用 refresh/set_status/notify_error 不抛异常")

        print("\n" + "=" * 68)
        print("GUI 冒烟测试全部通过 ✅")
        print(f"  预览图 1：{PREVIEW}")
        print(f"  预览图 2：{PREVIEW_HOVER if hover_ok else '（悬停图未通过内容校验）'}")
        print("=" * 68)
        return 0
    except Exception:
        try:
            window.destroy()
        except Exception:
            pass
        raise


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as error:
        print(f"\n[FAIL] 断言失败：{error}")
        sys.exit(1)
    except Exception as error:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        print(f"\n[FAIL] 未预期异常：{type(error).__name__}: {error}")
        sys.exit(1)
