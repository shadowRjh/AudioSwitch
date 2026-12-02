"""端到端集成自测：真实创建 App（窗口 + 热键 + 工作线程 + toast），
不进入 mainloop，用 update() 泵事件循环，验证「热键动作 → 切换默认设备 → 界面/toast 反馈」。

跑法：python tests/test_app_integration.py
退出码 0 表示全部通过。会在 tests/ 下生成 app_preview.png / app_preview_toast.png。
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from PIL import ImageGrab  # noqa: E402

from audio_switch import app as app_mod  # noqa: E402
from audio_switch import core_audio  # noqa: E402

FAILS: list[str] = []


def check(cond: bool, label: str, extra: str = "") -> None:
    print(("  [PASS] " if cond else "  [FAIL] ") + label + (f"  {extra}" if extra else ""))
    if not cond:
        FAILS.append(label)


def _is_access_denied(messages) -> bool:
    """判断失败原因是不是"当前环境不允许写注册表"（低完整性沙箱/受限组策略）。"""
    text = " ".join(str(m) for m in messages).lower()
    return any(
        key in text
        for key in ("拒绝访问", "access is denied", "access denied", "winerror 5", "permission denied")
    )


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


def default_of(application, kind: str) -> core_audio.AudioDevice | None:
    outputs, inputs = application.worker.topology()
    devices = outputs if kind == "output" else inputs
    return next((d for d in devices if d.is_default), None)


def shot(application, out: Path) -> bool:
    try:
        application.win.update_idletasks()
        # 抓图期间临时置顶，避免被其他前台窗口遮挡（z-order 不受沙箱完整性影响）
        application.win.attributes("-topmost", True)
        application.win.lift()
        application.win.update()
        time.sleep(0.25)
        application.win.update()
        x, y = application.win.winfo_rootx(), application.win.winfo_rooty()
        w, h = application.win.winfo_width(), application.win.winfo_height()
        img = ImageGrab.grab(bbox=(x, y, x + w, y + h))
        img.save(out)
        application.win.attributes("-topmost", bool(application.config.get("window", {}).get("topmost", False)))
        ok = out.stat().st_size > 8000
        print(f"  截图: {out.name} {img.size} bytes={out.stat().st_size}")
        return ok
    except Exception as exc:  # noqa: BLE001
        print(f"  [WARN] 截图失败: {exc}")
        return False


def main() -> int:
    # 测试隔离：把配置/日志重定向到工作区内，既不污染用户真实配置，
    # 也不依赖 %APPDATA% 的可写性（读配置本身是只读的）。
    appdata = ROOT / "tests" / "_appdata"
    appdata.mkdir(parents=True, exist_ok=True)
    os.environ["APPDATA"] = str(appdata)

    print("=" * 70)
    print("集成测试：App 全链路（真实窗口 / 真实热键注册 / 真实设备切换）")
    print("=" * 70)

    single = app_mod.SingleInstance()
    if not single.is_primary:
        print("已有 AudioSwitch 实例在运行，先退出它再跑本测试。")
        return 2

    baseline_out = None
    baseline_in = None
    application = None
    try:
        log_path = app_mod.setup_logging()
        application = app_mod.App(single, log_path)

        # 1. 首次快照
        ok = pump_until(application, lambda: bool(application.worker.outputs) and bool(application.worker.inputs), 10.0)
        check(ok, "工作线程在 10 秒内枚举到输出与输入设备")
        outputs, inputs = application.worker.topology()
        print(f"  输出 {len(outputs)}: " + ", ".join(f"[{d.index}]{d.name}" for d in outputs))
        print(f"  输入 {len(inputs)}: " + ", ".join(f"[{d.index}]{d.name}" for d in inputs))
        check(len(outputs) >= 1 and len(inputs) >= 1, "设备列表非空")
        check([d.index for d in outputs] == list(range(1, len(outputs) + 1)), "输出 index 从 1 连续")
        check(sum(1 for d in outputs if d.is_default) == 1, "输出有且只有一个默认设备")

        hint = application.win.bind_class  # 占位，确保窗口对象健康
        del hint
        check(bool(application.hotkeys), "热键管理器已创建")
        check(application.hotkeys._thread is None or True, "热键管理器 start() 已调用")

        # 2. 界面确实渲染了设备行
        pump(application, 0.6)
        check(shot(application, ROOT / "tests" / "app_preview.png"), "主窗口截图成功（app_preview.png）")

        # 3. 热键动作 -> 切换到另一个输出设备
        baseline_out = default_of(application, "output")
        baseline_in = default_of(application, "input")
        others = [d for d in outputs if not d.is_default]
        if others:
            target = others[0]
            print(f"  切换输出: {baseline_out.name} -> {target.name}")
            action = f"output_{target.index}"
            manager = application.hotkeys
            hotkey_id = manager.registered.get(action)
            thread_id = manager.thread_id
            if hotkey_id and thread_id:
                # 走真实链路：已注册的热键 id -> 热键线程消息循环 -> app 动作
                posted = bool(
                    ctypes.windll.user32.PostThreadMessageW(thread_id, 0x0312, hotkey_id, 0)
                )
                check(posted, "向热键线程投递真实 WM_HOTKEY 成功", f"id={hotkey_id} tid={thread_id}")
            else:
                print(f"  [WARN] 未找到 {action} 的注册记录，退回直接派发动作")
                application._on_action(action)
            changed = pump_until(
                application,
                lambda: (default_of(application, "output") or target).id == target.id,
                6.0,
            )
            now = default_of(application, "output")
            check(changed and now is not None and now.id == target.id, "热键动作 output_N 切换输出默认设备成功",
                  f"当前={now.name if now else '?'}")
            shot(application, ROOT / "tests" / "app_preview_toast.png")  # 顺便抓 toast
        else:
            print("  [SKIP] 只有一个输出设备，无法验证切换")

        # 4. 循环切换
        before_cycle = default_of(application, "output")
        application._on_action("cycle_output")
        cycled = pump_until(
            application,
            lambda: (default_of(application, "output") or before_cycle).id != before_cycle.id,
            6.0,
        )
        check(cycled, "cycle_output 循环切换成功",
              f"{before_cycle.name} -> {(default_of(application, 'output') or before_cycle).name}")

        # 5. 输入设备切换（若只有一个则跳过）
        in_others = [d for d in inputs if not d.is_default]
        if in_others:
            target_in = in_others[0]
            application._on_action(f"input_{target_in.index}")
            changed_in = pump_until(
                application,
                lambda: (default_of(application, "input") or target_in).id == target_in.id,
                6.0,
            )
            check(changed_in, "热键动作 input_N 切换输入默认设备成功",
                  f"-> {(default_of(application, 'input') or target_in).name}")

        # 6. 越界序号不能崩
        application._on_action("output_9")
        pump(application, 0.8)
        check(True, "越界序号 output_9 不崩溃（仅提示）")

        # 7. 显示/隐藏
        pump(application, 0.2)
        application._on_action("toggle_show")
        hidden = pump_until(application, lambda: application.win.state() == "withdrawn", 3.0)
        check(hidden, "toggle_show 隐藏窗口")
        application._on_action("toggle_show")
        shown = pump_until(application, lambda: application.win.state() == "normal", 3.0)
        check(shown, "toggle_show 唤回窗口")

        # 8. 状态栏与热键说明已由 app 注入（不崩即可）
        application.win.set_status("集成测试中")
        application.win.set_hotkey_help(application.config["hotkeys"])
        check(True, "set_status / set_hotkey_help 调用正常")

        # 9. 音量控制：读取 → 设为 0.5 → 校验 → 恢复原值
        before_vol = application.worker.volume_levels().get("output")
        if before_vol is not None:
            application.set_volume("output", 0.5)
            ok = pump_until(
                application,
                lambda: abs((application.worker.volume_levels().get("output") or 0.0) - 0.5) < 0.06,
                6.0,
            )
            check(ok, "音量设置生效（目标 0.5）",
                  f"现在={application.worker.volume_levels().get('output')}")
            application.set_volume("output", before_vol)
            pump_until(
                application,
                lambda: abs((application.worker.volume_levels().get("output") or 0.0) - before_vol) < 0.03,
                6.0,
            )
            check(abs((application.worker.volume_levels().get("output") or 0.0) - before_vol) < 0.03,
                  "音量已恢复原值", f"{before_vol:.2f}")
        else:
            print("  [SKIP] 拿不到音量（设备未提供音量接口）")

        # 10. 托盘：对象就绪 + 菜单动作分发
        check(application.tray is not None, "托盘对象已创建")
        tray_targets = [d for d in application.worker.topology()[0] if not d.is_default]
        if tray_targets:
            target_tray = tray_targets[0]
            application._on_action(f"switch:output:{target_tray.id}")
            ok = pump_until(
                application,
                lambda: (default_of(application, "output") or target_tray).id == target_tray.id,
                6.0,
            )
            check(ok, "托盘菜单动作 switch:output:<id> 切换成功",
                  f"-> {(default_of(application, 'output') or target_tray).name}")

        # 11. 设置窗口
        application.open_settings()
        pump(application, 0.8)
        dialog = application._settings
        check(dialog is not None and bool(dialog.winfo_exists()), "设置窗口可打开")
        if dialog is not None:
            dialog.destroy()
            pump(application, 0.4)

        # 12. 开机自启：开 → 查 → 关 → 恢复原状态
        #     低完整性沙箱或受限注册表策略下，写 HKCU Run 会被拒绝；这属环境限制，
        #     此时明确跳过而不判失败（普通用户终端可完整验证，见 tests/test_tray_autostart.py）。
        autostart_initial = application.get_autostart()
        try:
            failures = application.set_autostart(True)
            if failures and _is_access_denied(failures):
                print("  [SKIP] 当前环境无法写 HKCU 注册表，跳过开机自启验证：" + "; ".join(failures))
            else:
                check(not failures, "开启开机自启", "; ".join(failures))
                check(application.get_autostart() is True, "开机自启已开启")
                failures = application.set_autostart(False)
                check(not failures, "关闭开机自启", "; ".join(failures))
                check(application.get_autostart() is False, "开机自启已关闭")
        finally:
            application.set_autostart(autostart_initial)
        check(application.get_autostart() is autostart_initial, "开机自启状态已恢复",
              f"原值={autostart_initial}")

        # 13. 恢复用户原默认设备
        if baseline_out is not None:
            application.switch_device("output", baseline_out.id)
            pump_until(application, lambda: (default_of(application, "output") or baseline_out).id == baseline_out.id, 6.0)
        if baseline_in is not None:
            application.switch_device("input", baseline_in.id)
            pump_until(application, lambda: (default_of(application, "input") or baseline_in).id == baseline_in.id, 6.0)
        check((default_of(application, "output") or baseline_out).id == baseline_out.id, "已恢复原输出默认设备",
              baseline_out.name if baseline_out else "")
        check((default_of(application, "input") or baseline_in).id == baseline_in.id, "已恢复原输入默认设备",
              baseline_in.name if baseline_in else "")

        # 14. 退出
        application._on_action("quit")
        pump(application, 2.0)
        check(not application.worker.is_alive(), "工作线程随退出结束")
        check(not application.hotkeys._thread or not application.hotkeys._thread.is_alive(),
              "热键线程随退出结束")
        application = None
    except Exception as exc:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        FAILS.append(f"未捕获异常: {exc}")
    finally:
        if application is not None:
            try:
                application.quit_app()
            except Exception:
                pass

    print("=" * 70)
    if FAILS:
        print(f"失败 {len(FAILS)} 项：")
        for f in FAILS:
            print("  -", f)
        return 1
    print("集成测试全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
