# 更新日志 · Changelog

本项目的所有重要变更都记录在此文件。

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [Unreleased]

（暂无）

## [1.1.0] - 2026-10-20

### Added

- **系统托盘常驻**：左键单击图标显示/隐藏主窗口；右键菜单可直接切换输出/输入设备、
  打开设置、循环切换、开关开机自启与退出；资源管理器重启（`TaskbarCreated`）后自动恢复图标。
- **开机自启**：在托盘菜单或设置窗口中一键开关，只写当前用户的
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`，不需要管理员权限；
  提供 `matches_current` 状态以识别"程序目录被移动、注册表路径已过期"的情况。
- **热键自定义设置窗口**：按「输出设备 / 输入设备 / 切换与窗口 / 程序」分组列出全部 22 个动作，
  点击按钮后直接按下新组合即可录制；重复组合行内红字提示并禁用保存；
  注册失败（组合被其他程序占用）时在对话框内显示原因且不关闭窗口；支持「恢复默认」。
- **主界面音量控制**：输出、输入分区各显示当前默认设备的主音量条（0–100%），
  拖动即可直接调整；读取不到音量时显示 `—`。
- **仓库整理**：新增 MIT `LICENSE`、中文/英文双语 README、`CHANGELOG.md`、
  `requirements.txt` / `requirements-dev.txt`、`.gitignore` / `.gitattributes`、
  GitHub Actions CI、Issue 表单与 `docs/PUBLISH.md` 发布手册。
- **无头冒烟测试**：`tests/test_smoke_headless.py`，在不依赖真实声卡与桌面的 CI 环境中
  校验全模块导入、版本号、配置读写、22 个默认热键可解析等。

### Changed

- 主窗口底部按钮区新增「设置」，原来的「刷新 / 隐藏窗口 / 退出」布局相应调整。
- 配置新增 `tray.enabled`、`volume.enabled` 两个开关；旧版 `config.json` 缺失的键在
  加载时自动补齐，无需手动迁移。
- 设置、托盘与热键共用同一份热键配置：在设置窗口「保存并应用」后立即重新注册，无需重启程序。

## [1.0.0] - 2026-10-20

### Added

- **设备枚举**：通过 Windows Core Audio（`IMMDeviceEnumerator`）列出全部处于 ACTIVE 状态的
  输入/输出设备，读取友好名与接口名，按名称排序并编号。
- **默认设备切换**：使用未文档化的 `IPolicyConfig::SetDefaultEndpoint` 一次设置
  `eConsole` / `eMultimedia` / `eCommunications` 三个角色，切换后读回校验，失败自动回滚。
- **全局热键**：`Ctrl+Alt+1`…`9` 切输出、`Ctrl+Alt+Shift+1`…`9` 切输入、
  `Ctrl+Alt+O/I` 循环切换、`Ctrl+Alt+S` 显示/隐藏、`Ctrl+Alt+Q` 退出；
  基于 `RegisterHotKey` + 独立消息循环线程，不安装键盘钩子。
- **深色主题主窗口**：设备行显示序号、名称、接口与「当前」标记，点击整行即切换；
  约 1.2 秒轮询一次设备快照，插拔设备后自动刷新。
- **切换提示**：屏幕右下角半透明、置顶、点击穿过的 OSD，提示当前切到了哪个设备。
- **单实例运行**：命名互斥体 + 命名事件，重复启动会唤出已有窗口而不是再开一份。
- **日志与配置**：日志写入 `%APPDATA%\AudioSwitch\audioswitch.log`，
  配置写入 `%APPDATA%\AudioSwitch\config.json`。
- **桌面快捷方式脚本**：`Create-DesktopShortcut.ps1` 生成指向 `pythonw.exe + AudioSwitch.pyw` 的
  无控制台快捷方式（可选 `-StartMenu`）。
