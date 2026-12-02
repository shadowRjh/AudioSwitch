# 音频快捷切换 · AudioSwitch

**[English](README.en.md)** ｜ 中文

<p align="center"><img src="assets/audioswitch.png" width="128" alt="AudioSwitch 图标"></p>

[![License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/shadowRjh/AudioSwitch?label=Release)](https://github.com/shadowRjh/AudioSwitch/releases)
[![Stars](https://img.shields.io/github/stars/shadowRjh/AudioSwitch?style=social)](https://github.com/shadowRjh/AudioSwitch/stargazers)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D4.svg)
![Python](https://img.shields.io/badge/Python-3.12-3776AB.svg)
![Runtime dependency](https://img.shields.io/badge/Runtime%20dependency-comtypes-4C8DFF.svg)

> 一个常驻系统托盘的 Windows 小工具：用**全局热键**或**鼠标点两下**，随时切换默认播放 / 录音设备，
> 不用再翻「设置 → 系统 → 声音」。

> **仓库**：[github.com/shadowRjh/AudioSwitch](https://github.com/shadowRjh/AudioSwitch)
> ｜ 下载：[Releases](https://github.com/shadowRjh/AudioSwitch/releases) ｜ 觉得好用点个 ⭐

![主界面](docs/images/main.png)

插拔耳机、显示器、USB 麦克风之后列表会自动刷新；切换成功会在屏幕角落弹出提示，
告诉你现在用的是哪个设备。程序只有一个实例，点 × 只是隐藏，热键随时能把它叫回来。

---

## 特性

- **22 个默认全局热键**：`Ctrl+Alt+1`…`9` 直切输出设备，`Ctrl+Alt+Shift+1`…`9` 直切输入设备，
  另有一键循环切换、显示/隐藏窗口、退出程序。
- **系统托盘常驻**：左键单击图标显示/隐藏窗口；右键菜单里直接点设备名切换、打开设置、
  开关开机自启、退出。资源管理器重启后托盘图标会自动恢复。
- **开机自启**：托盘菜单或设置窗口一键开关，只写当前用户注册表，不需要管理员权限。
- **热键自定义**：设置窗口里点一下热键按钮，直接按下新组合即可；自动检测重复组合，
  组合被其他程序占用时会明确告诉你哪一组失败，且不会丢掉原来的绑定。
- **音量控制**：主界面「输出设备」「输入设备」分区各有一条音量条，直接拖动即可调整
  当前默认设备的主音量。
- **深色界面 + 实时刷新**：约每 1.2 秒检测一次设备变化，插拔或切换后界面立即同步；
  列表没变化时不会重绘，不闪屏。
- **切换提示**：屏幕右下角半透明、置顶、点击穿过的提示卡片，确认当前设备。
- **单实例**：重复双击图标不会开第二份，只会把已有窗口唤到前台。
- **轻量**：运行时只依赖 `comtypes`（调用 Windows Core Audio 的 COM 接口），
  界面用 Python 自带的 `tkinter`，不需要安装任何 GUI 框架。

---

## 快速开始

已安装 Python 3.12 的 Windows 10/11，在解压后的项目目录执行：

```powershell
cd AudioSwitch
python -m pip install -r requirements.txt
pythonw AudioSwitch.pyw
```

三行即可运行。`pythonw` 启动不会出现黑色控制台窗口；想边看日志边运行可以改用
`python AudioSwitch.pyw` 或 `python -m audio_switch`。

启动后窗口出现，程序常驻；点右上角 × 只是**隐藏**（托盘图标和热键仍然有效）。

---

## 环境要求

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows 10 / 11（x64） |
| Python | 3.12（官方安装包，自带 `tkinter`） |
| 运行时依赖 | [`comtypes`](https://pypi.org/project/comtypes/) ≥ 1.4.0（`pip install -r requirements.txt`） |
| 权限 | 普通用户即可；切换默认设备、全局热键、开机自启（HKCU）都不需要管理员 |

> 本项目直接调用 Windows Core Audio 的 COM 接口，仅支持 Windows；
> 没有预先打包的 exe，需要本机安装 Python。

---

## 安装

### 方式零：下载 Release（最省事）

到 [Releases](https://github.com/shadowRjh/AudioSwitch/releases) 下载最新 `AudioSwitch-v1.1.0.zip`，
解压到任意目录即可；或直接用 git 拉取源码：

```powershell
git clone https://github.com/shadowRjh/AudioSwitch.git
cd AudioSwitch
python -m pip install -r requirements.txt
```

### 方式一：桌面快捷方式（推荐）

项目根目录自带脚本，会创建一个指向 `pythonw.exe + AudioSwitch.pyw` 的快捷方式
（无控制台窗口，使用程序自带图标）：

```powershell
powershell -ExecutionPolicy Bypass -File .\Create-DesktopShortcut.ps1
# 同时创建开始菜单项：加上 -StartMenu
```

之后双击桌面上的「音频快捷切换」即可启动；也可以在托盘菜单里勾选「开机自启」，
以后登录 Windows 自动运行。

### 方式二：命令行

```powershell
python AudioSwitch.pyw      # 无控制台窗口
python -m audio_switch      # 带控制台，方便查看日志
```

把项目目录整体拷贝到别的机器 / 其他路径都能用；移动后重新运行一次快捷方式脚本，
并在设置里重新开关一次「开机自启」即可（注册表里记录的是绝对路径）。

---

## 使用方法

### 主界面

![主界面](docs/images/main.png)

- **输出设备 / 输入设备** 两个分区列出当前所有**启用中的**音频端点，带蓝色「当前」标记的是系统默认设备；
  左侧圆形数字就是它的序号（同类设备按名称排序）。
- **点击任意一行**即可把该设备设为默认；输出、输入都是如此，并且会同时设置
  `eConsole / eMultimedia / eCommunications` 三个角色，效果与系统「声音设置」里手动选择一致。
- 每个分区标题下方有一条**音量条**，显示/调整当前默认设备的主音量；拿不到音量时显示 `—`。
- 右上角「刷新」立即重新扫描；底部按钮依次为「刷新 / 设置 / 隐藏窗口 / 退出」；
  状态栏显示在线设备数量与热键注册情况。
- 设备热插拔后列表自动更新；设备较多时列表可滚动。

### 系统托盘

程序启动后会常驻通知区域：

- **左键单击 / 双击图标**：显示或隐藏主窗口（等同于 `Ctrl+Alt+S`）。
- **右键单击图标**：弹出菜单。

```
显示主窗口
打开设置…
─────────────
输出设备 ▸      当前默认项前有 ●，每项后附对应热键
输入设备 ▸
─────────────
循环切换输出      Ctrl+Alt+O
循环切换输入      Ctrl+Alt+I
─────────────
[✓] 开机自启
─────────────
退出
```

托盘图标悬浮提示会显示当前的默认输出 / 输入设备名。资源管理器（explorer.exe）重启后，
程序会监听 `TaskbarCreated` 消息自动把图标加回去。

> 如果托盘不可用（个别精简系统 / 安全软件限制），程序仍会正常运行，只是没有托盘图标；
> 可在 `config.json` 里把 `tray.enabled` 设为 `false` 关闭托盘。

### 全局热键（22 个默认组合）

在任何程序前台都有效（热键注册的是系统级组合键，不装键盘钩子）：

| 热键 | 作用 |
| --- | --- |
| `Ctrl + Alt + 1` … `Ctrl + Alt + 9` | 切到第 **N** 个**输出**设备 |
| `Ctrl + Alt + Shift + 1` … `Ctrl + Alt + Shift + 9` | 切到第 **N** 个**输入**设备 |
| `Ctrl + Alt + O` | **输出**设备循环切到下一个 |
| `Ctrl + Alt + I` | **输入**设备循环切到下一个 |
| `Ctrl + Alt + S` | 显示 / 隐藏主窗口 |
| `Ctrl + Alt + Q` | 退出程序 |

- 数字就是界面上设备左侧的序号，同类设备按名称排序；热插拔后编号可能变化，以界面显示为准。
- 直接热键覆盖前 9 个输出与前 9 个输入；更多设备可以在主界面或托盘菜单里点击切换。
- 组合要不要用 `Ctrl+Alt+N` 还是别的键都可以在「设置」里改；被其他程序占用时，
  状态栏 / 设置窗口会提示具体是哪一组失败。

### 开机自启

有两种等价的方式：

1. 托盘右键菜单里勾选 **「开机自启」**；
2. 主界面「设置」→「程序」分组里勾选 **「开机自动启动（仅当前用户）」**。

实现上只写当前用户的一个注册表值（不需要管理员权限）：

```
HKCU\Software\Microsoft\Windows\CurrentVersion\Run
    值名：AudioSwitch
    数据："<Python 安装目录>\pythonw.exe" "<项目目录>\AudioSwitch.pyw"
```

如果之后移动了项目目录，注册表里的旧路径会失效。程序能检测到这种不一致，
重新关闭再打开一次「开机自启」即可更新为当前路径。

### 热键自定义

![设置窗口](docs/images/settings.png)

打开方式：主界面底部「设置」按钮，或托盘菜单「打开设置…」。

- 窗口按「输出设备（9）/ 输入设备（9）/ 切换与窗口（3）/ 程序（1）」分组列出全部 22 个动作，
  每行右侧显示当前组合。
- 点击组合按钮进入录制状态（显示「按下组合键…」），直接按下新组合即可；
  只按修饰键（Ctrl/Alt/Shift/Win）不会落定，按 `Esc` 取消本次录制。
- 同一组合被两行使用时会标红并禁用「保存并应用」；非法组合也有行内提示。
- 点「清除」可解除某个动作的绑定；「恢复默认」把 22 个组合恢复为默认值。
- 点「保存并应用」才会真正生效：程序会先尝试注册新热键，
  **全部成功**才写入 `config.json` 并立即替换旧热键；若有组合被占用，
  失败项会显示在窗口内，窗口保持打开，原来的热键继续可用。
- 关闭窗口 / 按 `Esc` 等同于「取消」，不会保存。

热键也可以直接改 `%APPDATA%\AudioSwitch\config.json` 里的 `hotkeys` 字段（改完重启程序生效）。

### 音量控制

- 主界面两个分区标题下方各有一条音量条，作用于该类型**当前默认设备**的主音量。
- 拖动圆点即可调节（0–100%），松手后以系统实际值为准；外部（例如音量键）改了音量，
  界面会在下一次刷新时同步；正在拖动时不会被后台刷新打断。
- 读取不到音量（设备不支持、驱动异常）时显示 `—`。
- 不想用这个功能可在 `config.json` 里把 `"volume": {"enabled": false}` 关闭。

---

## 配置文件与日志

程序把数据都放在当前用户的 `%APPDATA%\AudioSwitch\` 下（在资源管理器地址栏粘贴该路径即可打开）：

| 文件 | 内容 |
| --- | --- |
| `config.json` | 热键绑定、窗口位置、托盘/音量开关、轮询与提示时长 |
| `audioswitch.log` | 运行日志（`pythonw` 启动时没有控制台，出问题先看这里） |

默认配置等价于：

```json
{
  "hotkeys": {
    "toggle_show": "ctrl+alt+s",
    "cycle_output": "ctrl+alt+o",
    "cycle_input": "ctrl+alt+i",
    "quit": "ctrl+alt+q",
    "output_1": "ctrl+alt+1",
    "input_1": "ctrl+alt+shift+1"
  },
  "window": { "geometry": "560x668+120+120", "topmost": false },
  "tray": { "enabled": true },
  "volume": { "enabled": true },
  "poll_interval_ms": 1200,
  "toast_ms": 1600
}
```

（上面只示例了部分热键，实际文件里 22 项齐全。）配置缺项或 JSON 损坏时会自动回退/补齐默认值，
不会因为配置文件坏了而无法启动。

---

## 常见问题（FAQ）

**热键没反应 / 提示被占用？**
组合被其他程序抢占了（输入法、录屏、OEM 工具都可能）。看主窗口状态栏或设置窗口里的失败项，
在「设置」里换一个组合即可。若所有热键都注册失败，界面点击切换仍然可用。

**前台是管理员权限的窗口时热键无效？**
Windows 的 UIPI 限制：普通权限进程注册的全局热键在高完整性（管理员）窗口前台时收不到。
需要在这种窗口中用热键，就以管理员身份运行本工具；否则切回普通窗口再按。

**窗口不见了 / 找不到？**
按 `Ctrl+Alt+S` 唤回，或左键单击托盘图标。也可以再双击一次桌面图标 ——
程序是单实例的，第二次启动只会把已有窗口叫出来，不会再开一份。

**托盘图标不见了？**
先检查任务栏右下角的折叠区；资源管理器重启后程序会自动恢复图标。仍然没有的话，
退出程序重新启动，并确认 `config.json` 里 `tray.enabled` 不是 `false`。

**点了设备但声音没变 / 设备不在列表里？**
列表只显示**启用中**的音频端点。被禁用的设备请先在「声音设置 → 更多声音设置」里启用；
USB / HDMI 设备可能需要在插入后稍等一两秒，点「刷新」或等自动刷新。
切换失败时界面会弹出错误提示，详细信息在 `%APPDATA%\AudioSwitch\audioswitch.log`。

**怎么退出程序？**
`Ctrl+Alt+Q`、主界面「退出」按钮，或托盘菜单「退出」。右上角 × 只是隐藏窗口。

**开机自启无效？**
① 项目目录移动过 → 在托盘/设置里关掉再打开一次「开机自启」；
② 任务管理器「启动」页里可能被手动禁用 → 重新启用；
③ 查看注册表值 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\AudioSwitch` 是否存在。
自启运行时没有控制台，日志同样在 `%APPDATA%\AudioSwitch\audioswitch.log`。

**需要管理员权限吗？**
正常使用不需要。切换默认设备、注册热键、写 HKCU 自启项都是当前用户级操作。
只有「希望热键在管理员窗口前台也生效」时才需要以管理员身份运行。

**支持哪些系统？**
Windows 10 / 11 x64 + Python 3.12，界面用 Tk，建议中文系统（字体为 Microsoft YaHei UI）。

---

## 目录结构

```
AudioSwitch.pyw                无控制台入口（快捷方式指向它）
Create-DesktopShortcut.ps1     创建桌面 / 开始菜单快捷方式
audio_switch/                  程序包
  __init__.py                  版本号、应用名
  __main__.py                  python -m audio_switch 入口
  app.py                       装配层：工作线程 + 热键 + 托盘 + 界面 + 单实例
  core_audio.py                Core Audio：枚举设备、设默认设备（IPolicyConfig）、音量
  hotkeys.py                   全局热键（RegisterHotKey + 消息循环，不装键盘钩子）
  gui.py                       深色主题主窗口 + 音量条
  settings_dialog.py           热键自定义 / 开机自启设置窗口
  tray.py                      系统托盘图标与右键菜单（Shell_NotifyIconW）
  autostart.py                 开机自启（HKCU Run）
  toast.py                     屏幕提示 OSD（置顶、半透明、点击穿透）
  config.py                    配置读写（JSON，容错并自动补默认值）
assets/                        图标（.ico / .png）
docs/                          发布手册、界面截图
tests/                         无头冒烟测试 + 真实桌面/声卡测试
tools/                         开发辅助脚本（图标生成、窗口截图、枚举探针等）
.github/                       GitHub Actions CI 与 Issue 模板
requirements.txt               运行时依赖（只有 comtypes）
requirements-dev.txt           开发依赖（额外 Pillow，用于图标/截图脚本）
LICENSE / README.md / README.en.md / CHANGELOG.md
```

---

## 工作原理

- **枚举设备**：通过 `comtypes` 声明并调用 Windows Core Audio 的
  `IMMDeviceEnumerator::EnumAudioEndpoints`（仅 `DEVICE_STATE_ACTIVE`），
  用 `IPropertyStore` 读取 `PKEY_Device_FriendlyName` /
  `PKEY_DeviceInterface_FriendlyName`，用 `GetDefaultAudioEndpoint`（eConsole 角色）
  判断当前默认项；同类设备按名称排序、从 1 开始编号。
- **切换默认设备**：调用未文档化的 `IPolicyConfig::SetDefaultEndpoint`，
  一次设置 `eConsole / eMultimedia / eCommunications` 三个角色；
  每个角色设置后**读回校验**，任何一个失败就回滚到切换前的设备并报错。
- **音量**：在默认端点上激活 `IAudioEndpointVolume`，读写
  `Get/SetMasterVolumeLevelScalar`（0.0–1.0 的标量）。
- **全局热键**：`user32.RegisterHotKey` + 一条专用的 `GetMessageW` 消息循环线程，
  收到 `WM_HOTKEY` 后回调动作名。**不使用** `SetWindowsHookEx` 低级键盘钩子，
  对安全软件更友好。
- **托盘**：`RegisterClassExW` + 隐藏的 `WS_POPUP` 窗口 + `Shell_NotifyIconW` 添加图标；
  右键用 `CreatePopupMenu` / `TrackPopupMenu` 弹出菜单；监听 `TaskbarCreated`
  以便资源管理器重启后重新添加图标。
- **线程模型**：GUI 主线程只跑 tkinter；所有 COM 调用集中在单个 `AudioWorker`
  工作线程（定时枚举设备、执行切换、读写音量），结果通过 `queue.Queue` 回到主线程；
  热键和托盘各有一条只跑消息循环的线程，只把动作名投递到队列，**绝不**直接碰
  tkinter / COM。界面因此不会被音频 API 阻塞。
- **单实例**：命名互斥体 + 命名事件；第二个进程只负责通知已有实例显示窗口后退出。

---

## 开发与测试

### 无头冒烟测试（CI 同款，不需要声卡 / 桌面）

```powershell
python tests\test_smoke_headless.py
```

检查全仓库语法、全模块可导入且无副作用、版本号与 CHANGELOG 一致、
配置读写往返、22 个默认热键可解析且无重复、开机自启命令正确、README/发布文件齐全等。
退出码 0 即通过。

### 真实桌面 / 声卡测试

以下脚本需要真实 Windows 桌面和音频设备（会短暂切换默认设备、注册热键、
创建托盘图标与窗口，结束后自动恢复；请勿在通话 / 录音时运行）：

```powershell
python tests\test_core_audio.py        # 枚举、真实切换与回滚、异常、并发
python tests\test_hotkeys_toast.py     # 热键解析/注册/消息循环、OSD 提示
python tests\test_gui_smoke.py         # 主窗口渲染、点击切换、刷新
python tests\test_app_integration.py   # 全链路：热键动作 → 切换设备 → 界面/提示 → 退出
python tests\test_tray_autostart.py    # 托盘图标/菜单/回调、开机自启开→关→恢复
```

`test_tray_autostart.py` 会临时修改当前用户的 `Run` 注册表值，测试结束会恢复初始状态。

### 持续集成（CI）

`.github/workflows/ci.yml` 在 GitHub Actions 的 `windows-latest` 上运行，只做不依赖
声卡与桌面的检查：

1. `actions/setup-python@v5` 安装 Python 3.12；
2. `pip install -r requirements.txt`；
3. 对全仓库 `.py` / `.pyw` 执行 `python -m py_compile`；
4. `python tests/test_smoke_headless.py`。

真实设备、托盘、GUI 相关的测试无法在 CI 里可靠运行，保留在本机手动执行。

---

## 版本与更新日志

当前版本 **1.1.0**（2026-10-20）：新增系统托盘常驻、开机自启、热键自定义设置窗口、
主界面音量控制，并整理为可公开分享的仓库。

完整变更见 [CHANGELOG.md](CHANGELOG.md)。

## 许可证

本项目使用 [MIT License](LICENSE) 发布。

Copyright (c) 2026 AudioSwitch contributors
