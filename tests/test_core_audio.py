"""core_audio 模块验收测试。

运行方式（PowerShell）：
    cd E:\\deepseek\\work
    python tests\\test_core_audio.py

注意：本测试会**真实切换**默认输出/输入设备各一次，并在结尾（含异常路径）
把默认设备恢复到开始时的基线。请勿在录音/通话/会议进行时运行。
"""

from __future__ import annotations

import ctypes
import sys
import threading
import traceback
from pathlib import Path

# 控制台默认 GBK，先切 UTF-8 避免中文乱码
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from audio_switch import core_audio as ca

FAILURES: list[str] = []
ROLES = (0, 1, 2)
ROLE_LABELS = {0: "eConsole", 1: "eMultimedia", 2: "eCommunications"}
FAKE_DEVICE_ID = "{0.0.0.00000000}.{00000000-0000-0000-0000-000000000000}"


def check(cond: bool, msg: str) -> None:
    """记录一条断言结果并打印。"""
    if cond:
        print("  [PASS] " + msg)
    else:
        print("  [FAIL] " + msg)
        FAILURES.append(msg)


def default_of(devices) -> "ca.AudioDevice | None":
    return next((d for d in devices if d.is_default), None)


def dump(kind_label: str, devices) -> None:
    print("\n== %s：%d 个 ACTIVE 设备" % (kind_label, len(devices)))
    for d in devices:
        print("  [%d] %s" % (d.index, d.name))
        print("      iface      = %s" % d.iface)
        print("      id         = %s" % d.id)
        print("      kind       = %s" % d.kind)
        print("      is_default = %s" % d.is_default)


def get_devices(kind: str):
    outputs, inputs = ca.list_topology()
    return outputs if kind == "output" else inputs


def test_listing():
    """验收 1：枚举结构、排序、index 连续、每类默认唯一。"""
    print("\n" + "-" * 70)
    print("1) 枚举设备与结构断言")
    print("-" * 70)
    outputs, inputs = ca.list_topology()
    dump("输出设备", outputs)
    dump("输入设备", inputs)

    for label, devices, kind in (("输出", outputs, "output"), ("输入", inputs, "input")):
        print("\n  %s设备断言：" % label)
        check(len(devices) > 0, "%s设备非空（%d 个）" % (label, len(devices)))
        check(
            [d.index for d in devices] == list(range(1, len(devices) + 1)),
            "%s设备 index 从 1 连续：%s" % (label, [d.index for d in devices]),
        )
        check(all(d.kind == kind for d in devices), "%s设备 kind 字段全部为 %r" % (label, kind))
        ordered = sorted(devices, key=lambda d: (d.name.casefold(), d.id))
        check(
            [d.id for d in devices] == [d.id for d in ordered],
            "%s设备按 (name.casefold(), id) 排序" % label,
        )
        n_default = sum(1 for d in devices if d.is_default)
        check(n_default == 1, "%s设备默认唯一（is_default=True 数量 = %d）" % (label, n_default))
        check(all(bool(d.id) for d in devices), "%s设备 id 全部非空" % label)
        check(all(bool(d.name) for d in devices), "%s设备 name 全部非空" % label)
    return outputs, inputs


def switch_round(kind: str, label: str) -> None:
    """验收 2：真实切换一次再切回，验证 list_topology 三个角色全部立即生效。"""
    print("\n" + "-" * 70)
    print("2) 真实切换默认%s设备（切到另一台，确认后切回）" % label)
    print("-" * 70)
    devices = get_devices(kind)
    original = default_of(devices)
    if original is None:
        check(False, "%s设备没有默认项，无法测试切换" % label)
        return
    others = [d for d in devices if d.id != original.id]
    if not others:
        print("  [SKIP] 只有一台%s设备，无法测试切换" % label)
        return
    target = others[0]

    print("  切换前默认：%s" % original.name)
    print("              %s" % original.id)
    print("  目标设备  ：%s" % target.name)
    print("              %s" % target.id)

    ca.set_default(kind, target.id)
    now_devices = get_devices(kind)
    now = default_of(now_devices)
    print("  切换后默认：%s" % (now.name if now else "无"))
    print("              %s" % (now.id if now else "无"))
    check(now is not None and now.id == target.id, "%s：list_topology 立即反映新默认设备" % label)
    check(now is not None and now.name == target.name, "%s：新默认设备名与目标一致" % label)
    check(
        sum(1 for d in now_devices if d.is_default) == 1,
        "%s：切换后仍然只有一个默认设备" % label,
    )
    for role in ROLES:
        actual = ca._default_endpoint_id(kind, role)
        check(
            actual == target.id,
            "%s：角色 %s 已指向目标设备（%s）"
            % (label, ROLE_LABELS[role], (actual or "无")),
        )

    # 切回原设备
    ca.set_default(kind, original.id)
    restored_devices = get_devices(kind)
    restored = default_of(restored_devices)
    print("  恢复后默认：%s" % (restored.name if restored else "无"))
    print("              %s" % (restored.id if restored else "无"))
    check(restored is not None and restored.id == original.id, "%s：已切回原默认设备" % label)
    for role in ROLES:
        actual = ca._default_endpoint_id(kind, role)
        check(
            actual == original.id,
            "%s：角色 %s 已恢复原设备（%s）"
            % (label, ROLE_LABELS[role], (actual or "无")),
        )


def test_bad_device() -> None:
    """验收 3：不存在的设备 id / 非法 kind 抛 AudioError，进程不崩。"""
    print("\n" + "-" * 70)
    print("3) 异常处理：不存在 id / 非法 kind")
    print("-" * 70)
    try:
        ca.set_default("output", FAKE_DEVICE_ID)
        check(False, "不存在的 id 应抛出 AudioError")
    except ca.AudioError as exc:
        check(True, "不存在的 id 抛出 AudioError：%s" % exc)
    except Exception as exc:  # noqa: BLE001 - 这里就是要确认没有别的异常类型
        check(False, "不存在的 id 抛出了非 AudioError：%s: %s" % (type(exc).__name__, exc))

    try:
        ca.set_default("speaker", FAKE_DEVICE_ID)
        check(False, "非法 kind 应抛出 AudioError")
    except ca.AudioError as exc:
        check(True, "非法 kind 抛出 AudioError：%s" % exc)
    except Exception as exc:  # noqa: BLE001
        check(False, "非法 kind 抛出了非 AudioError：%s: %s" % (type(exc).__name__, exc))

    # 异常之后本进程仍能正常枚举 —— 证明没有崩溃
    outputs, inputs = ca.list_topology()
    check(len(outputs) > 0, "发生异常后进程存活，仍能枚举输出设备（%d 个）" % len(outputs))
    print("  进程未崩溃（能走到这里即为证明）")


def test_concurrency() -> None:
    """验收 4：两个线程各并发 list_topology() 20 次，无异常。"""
    print("\n" + "-" * 70)
    print("4) 两线程并发 list_topology() 各 20 次")
    print("-" * 70)
    errors: list[str] = []
    completed: list[tuple[str, int, int]] = []
    barrier = threading.Barrier(2)

    def worker(name: str) -> None:
        try:
            barrier.wait(timeout=15)  # 保证两个线程真正同时在跑
            for _ in range(20):
                outs, ins = ca.list_topology()
                if [d.index for d in outs] != list(range(1, len(outs) + 1)):
                    raise AssertionError("输出设备 index 不连续")
                if [d.index for d in ins] != list(range(1, len(ins) + 1)):
                    raise AssertionError("输入设备 index 不连续")
                completed.append((name, len(outs), len(ins)))
        except Exception:
            errors.append("%s:\n%s" % (name, traceback.format_exc()))

    threads = [
        threading.Thread(target=worker, args=("thread-%d" % i,), daemon=True)
        for i in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=180)

    check(not any(t.is_alive() for t in threads), "两个并发线程都在超时内结束")
    check(not errors, "并发枚举无异常（失败 %d 次）" % len(errors))
    if errors:
        print(errors[0])
    check(len(completed) == 40, "两线程合计完成 40 次调用（实际 %d 次）" % len(completed))
    if completed:
        sample = completed[0]
        print("  示例：%s 看到 输出 %d 个 / 输入 %d 个" % sample)


def test_mta_thread() -> None:
    """验收 4b：线程已被别的库初始化成 MTA 时（CoInitializeEx 返回 RPC_E_CHANGED_MODE），

    list_topology() 仍能工作 —— 证明模块忽略 RPC_E_CHANGED_MODE 而不是把异常抛给调用方。
    """
    print("\n" + "-" * 70)
    print("4b) MTA 线程里调用 list_topology()（忽略 RPC_E_CHANGED_MODE）")
    print("-" * 70)
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    ole32.CoInitializeEx.restype = ctypes.c_long
    result: dict = {}

    def worker() -> None:
        result["hr"] = ole32.CoInitializeEx(None, 0)  # 本线程先成为 MTA
        try:
            outputs, inputs = ca.list_topology()
            result["counts"] = (len(outputs), len(inputs))
        except Exception as exc:  # noqa: BLE001
            result["error"] = repr(exc)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    thread.join(timeout=60)

    check(not thread.is_alive(), "MTA 线程在超时内结束")
    check(result.get("hr") == 0, "MTA 线程自身 CoInitializeEx 成功（hr=%r）" % result.get("hr"))
    check(
        "error" not in result,
        "MTA 线程调用 list_topology 无异常（%s）" % result.get("error", ""),
    )
    check(
        "counts" in result,
        "MTA 线程成功枚举设备（输出 %s 个 / 输入 %s 个）"
        % (result.get("counts", ("?", "?"))[0], result.get("counts", ("?", "?"))[1]),
    )


def test_volume() -> None:
    """验收 5：读取当前默认设备主音量；set_volume 用"原值写回"验证不改变听感。"""
    print("\n" + "-" * 70)
    print("5) 音量读写（IAudioEndpointVolume）")
    print("-" * 70)
    for kind, label in (("output", "输出"), ("input", "输入")):
        vol = ca.get_volume(kind)
        print("  get_volume(%r) = %s" % (kind, vol))
        check(
            vol is None or (isinstance(vol, float) and 0.0 <= vol <= 1.0),
            "%s设备音量在 0.0-1.0 或 None（实际 %s）" % (label, vol),
        )

    # set_volume：把当前值原样写回，验证调用链路通且不改动用户音量
    for kind, label in (("output", "输出"), ("input", "输入")):
        before = ca.get_volume(kind)
        if before is None:
            print("  [SKIP] %s音量不可读，跳过 set_volume 写回验证" % label)
            continue
        ca.set_volume(kind, before)
        after = ca.get_volume(kind)
        print(
            "  set_volume(%r, %.4f) -> %.4f"
            % (kind, before, after if after is not None else float("nan"))
        )
        check(
            after is not None and abs(after - before) <= 0.03,
            "%s音量原值写回成功（%.4f -> %.4f）" % (label, before, after or 0.0),
        )

    # 非法音量值必须在改动系统音量之前就抛 AudioError
    for bad in (-0.1, 1.5, "abc"):
        try:
            ca.set_volume("output", bad)
            check(False, "非法音量 %r 应抛 AudioError" % (bad,))
        except ca.AudioError as exc:
            check(True, "非法音量 %r 抛出 AudioError：%s" % (bad, exc))
        except Exception as exc:  # noqa: BLE001
            check(False, "非法音量 %r 抛出了非 AudioError：%s: %s" % (bad, type(exc).__name__, exc))


def restore_baseline(baseline: dict) -> None:
    """把两类默认设备恢复到测试开始时的基线。"""
    print("\n" + "-" * 70)
    print("0) 恢复基线默认设备")
    print("-" * 70)
    for kind, label in (("output", "输出"), ("input", "输入")):
        base = baseline.get(kind)
        if base is None:
            print("  [WARN] 未记录到 %s 基线默认设备，跳过恢复" % label)
            continue
        try:
            current = default_of(get_devices(kind))
            if current is not None and current.id == base.id:
                print("  %s已是基线设备，无需恢复：%s" % (label, base.name))
                continue
            ca.set_default(kind, base.id)
            current = default_of(get_devices(kind))
            ok = current is not None and current.id == base.id
            print(
                "  %s恢复为：%s" % (label, current.name if current else "无")
            )
            check(ok, "%s已恢复为基线设备 %r" % (label, base.name))
        except Exception as exc:  # noqa: BLE001
            check(False, "恢复%s默认设备失败：%s" % (label, exc))


def main() -> int:
    print("=" * 70)
    print("core_audio 验收测试（会真实切换默认设备，结束时恢复基线）")
    print("=" * 70)

    baseline: dict = {}
    try:
        outputs, inputs = ca.list_topology()
        baseline = {
            "output": default_of(outputs),
            "input": default_of(inputs),
        }
        print("\n--- 基线默认设备")
        for kind in ("output", "input"):
            device = baseline[kind]
            print(
                "  %s: %s  (%s)"
                % (kind, device.name if device else "无", device.id if device else "-")
            )

        test_listing()
        switch_round("output", "输出")
        switch_round("input", "输入")
        test_bad_device()
        test_concurrency()
        test_mta_thread()
        test_volume()
    except Exception:  # noqa: BLE001
        print("\n[UNEXPECTED] 测试过程中出现未捕获异常：")
        traceback.print_exc()
        FAILURES.append("测试过程中出现未捕获异常")
    finally:
        restore_baseline(baseline)

    print("\n" + "=" * 70)
    if FAILURES:
        print("结果：FAIL（%d 项断言失败）" % len(FAILURES))
        for item in FAILURES:
            print("  - " + item)
        return 1
    print("结果：ALL PASS（所有断言通过，默认设备已恢复基线）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
