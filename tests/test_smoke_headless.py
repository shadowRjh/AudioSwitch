"""无头冒烟测试：CI（无声卡、无桌面）与本地开发机都能跑。

这个脚本只检查**纯逻辑与仓库结构**，不枚举音频设备、不注册热键、不创建窗口、
不写注册表；需要真实声卡/桌面的测试见同目录其余 ``test_*.py``。

覆盖内容
--------
1. 全仓库 ``.py`` / ``.pyw`` 语法可编译（内存里 compile，不产生 pyc 文件）；
2. 全部模块可 import，且 import 无副作用：
   不创建 tkinter 根窗口、不新增后台线程、不改注册表；
3. ``audio_switch.__version__`` 为 ``1.1.0`` 且与 CHANGELOG 第一个版本号一致；
4. ``config`` 默认值完整；临时 APPDATA 下 ``load_config`` / ``save_config`` 往返；
   旧版/损坏配置能容错补齐默认值；
5. ``DEFAULT_BINDINGS`` 恰好 22 项，全部能被 ``parse_spec`` 解析且两两不重复，
   ``format_spec`` 往返一致；
6. ``core_audio.AudioDevice`` 字段、frozen 语义与 ``index`` 类型；
7. ``autostart.target_command()`` 指向 pythonw.exe + AudioSwitch.pyw，路径真实存在；
8. 仓库必备文件齐全，README 中英互链且截图路径写对。

用法::

    python tests\\test_smoke_headless.py

退出码 0 = 全部通过，1 = 有失败（会打印失败详情）。
"""

from __future__ import annotations

import importlib
import json
import os
import re
import shutil
import sys
import threading
import traceback
import uuid
from pathlib import Path

# 控制台默认 GBK：先把标准输出切到 UTF-8，避免中文乱码/编码异常。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except (AttributeError, ValueError):
        pass

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

VERSION = "1.1.0"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE = "AudioSwitch"

#: 必须能 import 的全部包内模块（§6 要求包含 tray / autostart / settings_dialog）。
MODULES = (
    "audio_switch",
    "audio_switch.__main__",
    "audio_switch.app",
    "audio_switch.autostart",
    "audio_switch.config",
    "audio_switch.core_audio",
    "audio_switch.gui",
    "audio_switch.hotkeys",
    "audio_switch.settings_dialog",
    "audio_switch.toast",
    "audio_switch.tray",
)

#: 仓库对外发布必须有的文件（相对项目根）。
REQUIRED_FILES = (
    "README.md",
    "README.en.md",
    "LICENSE",
    "CHANGELOG.md",
    "requirements.txt",
    "requirements-dev.txt",
    ".gitignore",
    ".gitattributes",
    ".github/workflows/ci.yml",
    ".github/ISSUE_TEMPLATE/bug_report.yml",
    ".github/ISSUE_TEMPLATE/feature_request.yml",
    "docs/PUBLISH.md",
    "AudioSwitch.pyw",
    "Create-DesktopShortcut.ps1",
    "audio_switch/__init__.py",
)

_passed = 0
_failures: list[tuple[str, str]] = []


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------


def _read_run_value():
    """读 HKCU\\...\\Run 下的 AudioSwitch 值；不存在/不可读返回 None。"""
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
            try:
                value, _value_type = winreg.QueryValueEx(key, AUTOSTART_VALUE)
            except FileNotFoundError:
                return None
            return value
    except OSError:
        return None


def _running_audio_threads() -> list[str]:
    """包内模块可能创建的线程名（托盘/热键/工作线程），import 阶段应一个都没有。"""
    names = []
    for thread in threading.enumerate():
        if thread is threading.main_thread():
            continue
        name = thread.name or ""
        if "audioswitch" in name.lower() or "audio_switch" in name.lower():
            names.append(name)
    return names


def _check(name: str, func) -> None:
    global _passed
    try:
        func()
    except AssertionError as exc:
        message = str(exc).strip() or "断言失败（无说明）"
        _failures.append((name, message))
        print(f"[FAIL] {name}: {message}")
    except Exception as exc:  # noqa: BLE001 - 任何异常都算失败，继续跑其余检查
        detail = f"{type(exc).__name__}: {exc}"
        _failures.append((name, detail))
        print(f"[FAIL] {name}: {detail}")
        traceback.print_exc()
    else:
        _passed += 1
        print(f"[PASS] {name}")


# ---------------------------------------------------------------------------
# 各项检查
# ---------------------------------------------------------------------------


def check_syntax() -> None:
    """全仓库 .py / .pyw 能在内存里编译通过（不写 pyc）。"""
    files = [
        path
        for path in ROOT.rglob("*")
        if path.is_file()
        and path.suffix in (".py", ".pyw")
        and "__pycache__" not in path.parts
    ]
    assert files, "仓库里没有找到任何 .py / .pyw 源文件"
    errors: list[str] = []
    for path in files:
        try:
            compile(path.read_bytes(), str(path), "exec")
        except SyntaxError as exc:
            errors.append(f"{path.relative_to(ROOT)}: {exc}")
    assert not errors, "存在语法错误：\n" + "\n".join(errors)


def check_imports_no_side_effects(registry_before, threads_before: int, root_before) -> None:
    """全部模块 import 成功，且没有任何顶层副作用。"""
    state_before = _read_run_value()
    assert state_before == registry_before, (
        "import audio_switch.* 过程中改写了注册表（autostart 模块顶层不应有任何写入）："
        f"{registry_before!r} -> {state_before!r}"
    )
    assert threading.active_count() == threads_before, (
        "import audio_switch.* 过程中启动了后台线程："
        f"{threads_before} -> {threading.active_count()}"
    )
    assert not _running_audio_threads(), f"import 后存在 AudioSwitch 线程：{_running_audio_threads()}"

    tkinter = importlib.import_module("tkinter")
    assert root_before is None, "测试开始前 tkinter 已有默认根窗口，环境不干净"
    assert tkinter._default_root is None, (
        "import audio_switch.* 后出现 tkinter 默认根窗口：模块顶层有创建窗口的副作用"
    )
    print(f"       已 import {len(MODULES)} 个模块，无窗口/线程/注册表副作用")


def check_version_and_changelog() -> None:
    """__version__ 为 1.1.0，且与 CHANGELOG 第一个版本号一致。"""
    audio_switch = importlib.import_module("audio_switch")
    assert audio_switch.__version__ == VERSION, (
        f"audio_switch.__version__ = {audio_switch.__version__!r}，期望 {VERSION!r}"
    )
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    versions = re.findall(r"^##\s*\[(\d+\.\d+\.\d+)\]", changelog, re.MULTILINE)
    assert versions, "CHANGELOG.md 里没有找到 `## [x.y.z]` 形式的版本标题"
    assert versions[0] == audio_switch.__version__, (
        f"CHANGELOG 第一个版本号 {versions[0]} 与 __version__ {audio_switch.__version__} 不一致"
    )
    assert "1.0.0" in versions, "CHANGELOG 缺少 1.0.0 历史版本记录，版本链不完整"


def check_config_defaults() -> None:
    """config 默认值完整（热键 22 项、tray/volume 开关、窗口几何、轮询/提示时长）。"""
    config = importlib.import_module("audio_switch.config")
    bindings = config.DEFAULT_BINDINGS
    assert isinstance(bindings, dict) and len(bindings) == 22, (
        f"DEFAULT_BINDINGS 应为 22 项，实际 {len(bindings)} 项"
    )
    expected_actions = (
        {"toggle_show", "cycle_output", "cycle_input", "quit"}
        | {f"output_{i}" for i in range(1, 10)}
        | {f"input_{i}" for i in range(1, 10)}
    )
    assert set(bindings) == expected_actions, (
        f"DEFAULT_BINDINGS 动作集合不完整，缺少 {sorted(expected_actions - set(bindings))}，"
        f"多出 {sorted(set(bindings) - expected_actions)}"
    )

    defaults = config.DEFAULT_CONFIG
    assert defaults["hotkeys"] == bindings, "DEFAULT_CONFIG['hotkeys'] 与 DEFAULT_BINDINGS 不一致"
    assert defaults["tray"]["enabled"] is True, "DEFAULT_CONFIG 缺少 tray.enabled=True"
    assert defaults["volume"]["enabled"] is True, "DEFAULT_CONFIG 缺少 volume.enabled=True"

    geometry = defaults["window"]["geometry"]
    assert isinstance(geometry, str) and re.fullmatch(r"\d+x\d+([+-]\d+[+-]\d+)?", geometry), (
        f"window.geometry 不是合法几何字符串：{geometry!r}"
    )
    for key in ("poll_interval_ms", "toast_ms"):
        value = defaults[key]
        assert isinstance(value, int) and not isinstance(value, bool) and value > 0, (
            f"{key} 应为正整数毫秒，实际 {value!r}"
        )

    active = config.bindings_for_hotkeys(defaults)
    assert len(active) == 22, f"bindings_for_hotkeys() 应返回 22 项，实际 {len(active)} 项"


def _make_temp_appdata() -> Path:
    """在 ``tests/_appdata`` 下建一个临时 APPDATA 目录（已被 .gitignore 忽略）。

    刻意不用 ``tempfile``：它的 ``mkdtemp`` 以 0700 权限建目录，在受限沙箱里
    会得到"能建目录、不能往里写"的 ACL；这里用默认权限创建，CI 与本地都能用。
    """
    base = ROOT / "tests" / "_appdata"
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"smoke-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    path.mkdir()
    return path


def check_config_roundtrip() -> None:
    """临时 APPDATA 下配置 load/save 往返；损坏或旧版配置回退默认值。"""
    config = importlib.import_module("audio_switch.config")
    old_appdata = os.environ.get("APPDATA")
    temp_root = _make_temp_appdata()
    os.environ["APPDATA"] = str(temp_root)
    try:
        assert config.config_dir() == temp_root / "AudioSwitch", (
            f"config_dir() 未跟随 APPDATA：{config.config_dir()}"
        )
        assert config.config_path().name == "config.json"

        cfg = config.load_config()
        assert len(cfg["hotkeys"]) == 22, "首次 load_config() 返回的热键不是 22 项"

        cfg["hotkeys"]["cycle_output"] = "ctrl+alt+f9"
        cfg["window"]["topmost"] = True
        assert config.save_config(cfg) is True, "save_config() 保存失败（返回 False）"
        path = config.config_path()
        assert path.is_file(), f"save_config() 后文件不存在：{path}"
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["hotkeys"]["cycle_output"] == "ctrl+alt+f9"

        reloaded = config.load_config()
        assert reloaded["hotkeys"]["cycle_output"] == "ctrl+alt+f9", "配置热键往返丢失"
        assert reloaded["window"]["topmost"] is True, "配置窗口选项往返丢失"

        # 旧版配置：只有 hotkeys 一个键，缺失的 tray/volume/窗口等必须自动补齐
        path.write_text(
            json.dumps({"hotkeys": {"cycle_output": "ctrl+alt+f9"}}), encoding="utf-8"
        )
        legacy = config.load_config()
        assert legacy["tray"]["enabled"] is True, "旧版配置未补齐 tray.enabled"
        assert legacy["volume"]["enabled"] is True, "旧版配置未补齐 volume.enabled"
        assert len(legacy["hotkeys"]) == 22, "旧版配置未补齐缺失的默认热键"
        assert legacy["hotkeys"]["quit"] == "ctrl+alt+q", "旧版配置未补齐默认热键值"

        # 损坏的 JSON：静默回退默认值，不能抛异常
        path.write_text("{ this is not valid json", encoding="utf-8")
        broken = config.load_config()
        assert broken["hotkeys"] == config.DEFAULT_BINDINGS, "损坏配置未回退到默认热键"
    finally:
        if old_appdata is None:
            os.environ.pop("APPDATA", None)
        else:
            os.environ["APPDATA"] = old_appdata
        shutil.rmtree(temp_root, ignore_errors=True)
        try:
            (ROOT / "tests" / "_appdata").rmdir()
        except OSError:
            pass


def check_hotkeys() -> None:
    """22 个默认热键全部可解析、互不重复，format_spec 往返一致。"""
    config = importlib.import_module("audio_switch.config")
    hotkeys = importlib.import_module("audio_switch.hotkeys")

    assert len(config.DEFAULT_BINDINGS) == 22
    seen: dict[tuple[int, int], str] = {}
    for action, spec in config.DEFAULT_BINDINGS.items():
        try:
            modifiers, virtual_key = hotkeys.parse_spec(spec)
        except ValueError as exc:
            raise AssertionError(f"默认热键 {action}={spec!r} 无法解析：{exc}") from exc
        assert isinstance(modifiers, int) and isinstance(virtual_key, int)
        key = (modifiers, virtual_key)
        assert key not in seen, (
            f"默认热键重复：{action}={spec!r} 与 {seen.get(key)} 使用了同一组合"
        )
        seen[key] = action

        formatted = hotkeys.format_spec(spec)
        try:
            round_trip = hotkeys.parse_spec(formatted)
        except ValueError as exc:
            raise AssertionError(
                f"{spec!r} format_spec 后得到的 {formatted!r} 无法再解析：{exc}"
            ) from exc
        assert round_trip == (modifiers, virtual_key), (
            f"format_spec 往返不一致：{spec!r} -> {formatted!r} -> {round_trip}"
        )
        assert hotkeys.format_spec(formatted) == formatted, (
            f"format_spec 不幂等：{spec!r} -> {formatted!r} -> {hotkeys.format_spec(formatted)!r}"
        )

    assert hotkeys.format_spec("ctrl+alt+1") == "Ctrl+Alt+1"
    for bad in ("", "ctrl+alt", "ctrl+alt+nosuchkey", "hyper+1", "ctrl++1"):
        try:
            hotkeys.parse_spec(bad)
        except ValueError:
            continue
        raise AssertionError(f"非法热键描述 {bad!r} 应抛 ValueError，实际未抛")


def check_core_audio_model() -> None:
    """AudioDevice 字段、frozen 语义与 index 类型；不触碰任何 COM/声卡接口。"""
    dataclasses = importlib.import_module("dataclasses")
    core_audio = importlib.import_module("audio_switch.core_audio")

    assert issubclass(core_audio.AudioError, Exception), "AudioError 必须是 Exception 子类"
    for name in ("list_topology", "set_default", "get_volume", "set_volume"):
        assert callable(getattr(core_audio, name, None)), f"core_audio 缺少公开函数 {name}()"

    fields = [field.name for field in dataclasses.fields(core_audio.AudioDevice)]
    assert fields == ["id", "name", "kind", "iface", "is_default", "index"], (
        f"AudioDevice 字段不符：{fields}"
    )
    assert core_audio.AudioDevice.__dataclass_params__.frozen, "AudioDevice 必须是 frozen dataclass"
    index_type = core_audio.AudioDevice.__annotations__.get("index")
    assert index_type in ("int", int), f"AudioDevice.index 应为 int，实际注解 {index_type!r}"

    sample = core_audio.AudioDevice(
        id="{0.0.0.00000000}.{example}",
        name="扬声器 (示例设备)",
        kind="output",
        iface="USB",
        is_default=True,
        index=1,
    )
    assert sample.index == 1 and sample.is_default is True
    try:
        sample.index = 2  # type: ignore[misc]
    except dataclasses.FrozenInstanceError:
        pass
    else:
        raise AssertionError("AudioDevice 是 frozen dataclass，不应允许修改字段")


def check_autostart_target() -> None:
    """target_command() 必须是 '"<pythonw.exe>" "<...\\AudioSwitch.pyw>"' 且路径存在。"""
    autostart = importlib.import_module("audio_switch.autostart")
    command = autostart.target_command()
    assert isinstance(command, str) and command.strip(), "target_command() 返回了空值"

    match = re.fullmatch(r'"([^"]+)" "([^"]+)"', command.strip())
    assert match, (
        'target_command() 格式应为 \'"<pythonw.exe>" "<项目根>\\AudioSwitch.pyw"\', '
        f"实际为 {command!r}"
    )
    executable, script = match.groups()
    assert Path(executable).name.lower() == "pythonw.exe" or "pythonw" in Path(executable).name.lower(), (
        f"target_command() 未使用 pythonw.exe：{executable!r}"
    )
    assert Path(script).name == "AudioSwitch.pyw", f"target_command() 未指向 AudioSwitch.pyw：{script!r}"
    assert Path(script).is_file(), f"target_command() 里的入口脚本不存在：{script}"
    assert Path(executable).is_file(), f"target_command() 里的 pythonw.exe 不存在：{executable}"

    status = autostart.status()
    assert set(status) == {"enabled", "command", "matches_current"}, (
        f"autostart.status() 键不符合契约：{sorted(status)}"
    )
    assert isinstance(status["enabled"], bool) and isinstance(status["matches_current"], bool)
    assert isinstance(status["command"], str)
    assert isinstance(autostart.is_enabled(), bool), "autostart.is_enabled() 应返回 bool"


def check_repo_packaging() -> None:
    """仓库必备文件齐全，README 双语互链、截图路径正确。"""
    missing = [name for name in REQUIRED_FILES if not (ROOT / name).is_file()]
    assert not missing, f"仓库缺少必备文件：{', '.join(missing)}"

    readme_zh = (ROOT / "README.md").read_text(encoding="utf-8")
    readme_en = (ROOT / "README.en.md").read_text(encoding="utf-8")
    assert "[English](README.en.md)" in readme_zh, "README.md 顶部缺少 [English](README.en.md) 切换链接"
    assert "[中文](README.md)" in readme_en, "README.en.md 顶部缺少 [中文](README.md) 切换链接"
    for image in ("docs/images/main.png", "docs/images/settings.png"):
        assert image in readme_zh, f"README.md 未引用截图 {image}"
        assert image in readme_en, f"README.en.md 未引用截图 {image}"

    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in license_text and "2026 AudioSwitch contributors" in license_text, (
        "LICENSE 必须是 MIT 且版权行为 2026 AudioSwitch contributors"
    )


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def main() -> int:
    print("AudioSwitch 无头冒烟测试")
    print(f"项目根目录: {ROOT}")
    print(f"Python: {sys.version.split()[0]}  ({sys.platform})")
    print("-" * 68)

    _check("全仓库语法编译", check_syntax)

    # 记录 import 前的状态，用于证明 import 无副作用
    tkinter = importlib.import_module("tkinter")
    registry_before = _read_run_value()
    threads_before = threading.active_count()
    root_before = tkinter._default_root
    assert root_before is None and threading.active_count() == 1, "测试启动时环境不干净"

    def _import_all() -> None:
        for name in MODULES:
            importlib.import_module(name)

    _check("全模块 import", _import_all)
    if not _failures:
        _check(
            "import 无副作用（窗口/线程/注册表）",
            lambda: check_imports_no_side_effects(registry_before, threads_before, root_before),
        )
    else:
        print("[SKIP] import 无副作用：上面的 import 已失败，跳过依赖它的检查")

    _check("版本号与 CHANGELOG 一致", check_version_and_changelog)
    _check("config 默认值完整", check_config_defaults)
    _check("config 临时 APPDATA 读写往返", check_config_roundtrip)
    _check("22 个默认热键解析与格式化", check_hotkeys)
    _check("core_audio 数据模型", check_core_audio_model)
    _check("开机自启启动命令", check_autostart_target)
    _check("仓库包装文件与 README", check_repo_packaging)

    print("-" * 68)
    if _failures:
        print(f"失败：{len(_failures)} 项（共 {_passed + len(_failures)} 项检查）")
        for name, message in _failures:
            print(f"  - {name}: {message}")
        return 1
    print(f"全部检查通过（{_passed} 项）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
