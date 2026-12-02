# AudioSwitch

**[中文](README.md)** ｜ **English**

<p align="center"><img src="assets/audioswitch.png" width="128" alt="AudioSwitch icon"></p>

[![License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/shadowRjh/AudioSwitch?label=Release)](https://github.com/shadowRjh/AudioSwitch/releases)
[![Stars](https://img.shields.io/github/stars/shadowRjh/AudioSwitch?style=social)](https://github.com/shadowRjh/AudioSwitch/stargazers)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D4.svg)
![Python](https://img.shields.io/badge/Python-3.12-3776AB.svg)
![Runtime dependency](https://img.shields.io/badge/Runtime%20dependency-comtypes-4C8DFF.svg)

> A small always-on-tray Windows utility that switches the default playback and recording
> device from anywhere — with global hotkeys or two mouse clicks — instead of digging through
> *Settings → System → Sound*.

> **Repository**: [github.com/shadowRjh/AudioSwitch](https://github.com/shadowRjh/AudioSwitch)
> ｜ [Releases](https://github.com/shadowRjh/AudioSwitch/releases) ｜ a ⭐ is appreciated

![Main window](docs/images/main.png)

The device list refreshes itself when you plug in headphones, a monitor or a USB microphone,
and a toast in the corner confirms which device you just switched to. Only one instance runs;
the window close button merely hides it, and a hotkey always brings it back.

---

## Features

- **22 default global hotkeys**: `Ctrl+Alt+1`…`9` jump straight to an output device,
  `Ctrl+Alt+Shift+1`…`9` to an input device, plus cycle, show/hide and quit shortcuts.
- **Tray resident**: left-click the icon to show/hide the window; the context menu switches
  devices directly, opens settings, toggles autostart and quits. The icon re-adds itself
  after Explorer restarts.
- **Start with Windows**: one click from the tray menu or the settings dialog. It writes a
  per-user registry value, so no administrator rights are needed.
- **Custom hotkeys**: click a hotkey button in settings and press the new combination.
  Duplicate combinations are caught immediately; if another program already owns a combo,
  the dialog tells you exactly which one failed and your previous bindings stay in effect.
- **Volume control**: each section has a volume bar for the current default device —
  drag to adjust the master volume.
- **Dark UI with live refresh**: the device list is polled about every 1.2 s, so plugging or
  switching is reflected immediately. Nothing is redrawn when the list has not changed.
- **Switch toast**: a translucent, always-on-top, click-through OSD in the bottom-right corner.
- **Single instance**: launching it again just brings the existing window to the front.
- **Lightweight**: the only runtime dependency is `comtypes` (to call the Windows Core Audio
  COM interfaces). The UI uses Python's built-in `tkinter`; no GUI framework to install.

---

## Quick start

On Windows 10/11 with Python 3.12 installed, run this from the project directory:

```powershell
cd AudioSwitch
python -m pip install -r requirements.txt
pythonw AudioSwitch.pyw
```

That is all it takes. `pythonw` starts the app without a console window; use
`python AudioSwitch.pyw` or `python -m audio_switch` if you want to watch the log in a terminal.

The window appears and the app stays resident. Clicking the × only **hides** it — the tray icon
and global hotkeys keep working.

---

## Requirements

| Item | Requirement |
| --- | --- |
| OS | Windows 10 / 11 (x64) |
| Python | 3.12 (the official installer ships `tkinter`) |
| Runtime dependency | [`comtypes`](https://pypi.org/project/comtypes/) ≥ 1.4.0 (`pip install -r requirements.txt`) |
| Privileges | A normal user account is enough; switching devices, global hotkeys and HKCU autostart need no admin rights |

> AudioSwitch talks to Windows Core Audio COM interfaces directly, so it is Windows-only.
> No prebuilt `.exe` is provided — install Python locally.

---

## Installation

### Option 0: download a release (easiest)

Grab the latest `AudioSwitch-v1.1.0.zip` from
[Releases](https://github.com/shadowRjh/AudioSwitch/releases) and unzip it anywhere.
Or clone the source:

```powershell
git clone https://github.com/shadowRjh/AudioSwitch.git
cd AudioSwitch
python -m pip install -r requirements.txt
```

### Option 1: desktop shortcut (recommended)

The repository ships a script that creates a shortcut to `pythonw.exe + AudioSwitch.pyw`
(no console window, uses the bundled icon):

```powershell
powershell -ExecutionPolicy Bypass -File .\Create-DesktopShortcut.ps1
# add -StartMenu to create a Start-menu entry as well
```

Then double-click **AudioSwitch** on the desktop. You can also tick **Start with Windows**
in the tray menu so it launches automatically at login.

### Option 2: command line

```powershell
python AudioSwitch.pyw      # no console window
python -m audio_switch      # with console, useful for logs
```

The whole directory is portable: copy it anywhere. After moving it, re-run the shortcut script
and toggle **Start with Windows** off and on again (the registry value stores absolute paths).

---

## Usage

### Main window

![Main window](docs/images/main.png)

- **Output devices / Input devices** list every **active** audio endpoint. The blue *Current*
  badge marks the system default; the round number on the left is its index (devices are sorted
  by name).
- **Click any row** to make that device the default. This applies to outputs and inputs alike,
  and it sets the `eConsole / eMultimedia / eCommunications` roles at once — the same result as
  picking it manually in Windows sound settings.
- A **volume bar** under each section title shows and adjusts the master volume of the current
  default device; it shows `—` when the volume cannot be read.
- **Refresh** rescans immediately. Bottom buttons are *Refresh / Settings / Hide window / Quit*,
  and the status bar shows device counts and hotkey registration problems.
- The list updates automatically on hot-plug and scrolls when there are many devices.

### System tray

The app stays in the notification area:

- **Left-click or double-click the icon**: show or hide the main window (same as `Ctrl+Alt+S`).
- **Right-click the icon**: open the context menu.

```
Show main window
Open settings…
─────────────
Output devices ▸    ● marks the current default; each item shows its hotkey
Input devices ▸
─────────────
Cycle output        Ctrl+Alt+O
Cycle input         Ctrl+Alt+I
─────────────
[✓] Start with Windows
─────────────
Quit
```

The tooltip shows the current default output and input device. When Explorer restarts,
AudioSwitch listens for the `TaskbarCreated` message and re-adds its icon automatically.

> If the tray is unavailable (unusual on stripped-down systems or blocked by security
> software), the app still works — just without a tray icon. Set `tray.enabled` to `false`
> in `config.json` to disable it explicitly.

### Global hotkeys (22 defaults)

They work while any application is in the foreground. AudioSwitch registers system-wide hotkeys;
it does **not** install a low-level keyboard hook.

| Hotkey | Action |
| --- | --- |
| `Ctrl + Alt + 1` … `Ctrl + Alt + 9` | Switch to the **N**-th **output** device |
| `Ctrl + Alt + Shift + 1` … `Ctrl + Alt + Shift + 9` | Switch to the **N**-th **input** device |
| `Ctrl + Alt + O` | Cycle to the next **output** device |
| `Ctrl + Alt + I` | Cycle to the next **input** device |
| `Ctrl + Alt + S` | Show / hide the main window |
| `Ctrl + Alt + Q` | Quit |

- The number matches the badge in the UI; devices are sorted by name, so indices can change
  after plugging/unplugging — trust what the window shows.
- Direct hotkeys cover the first 9 outputs and first 9 inputs; any further devices are a click
  away in the main window or tray menu.
- Prefer different combinations? Change them in **Settings**. If a combination is already taken,
  the status bar / settings dialog points out exactly which one failed.

### Start with Windows

Two equivalent ways:

1. Tick **Start with Windows** in the tray context menu.
2. Open **Settings → Program** and tick **Start automatically at login (current user only)**.

Only one per-user registry value is written — no administrator rights required:

```
HKCU\Software\Microsoft\Windows\CurrentVersion\Run
    value name: AudioSwitch
    value data: "<Python install dir>\pythonw.exe" "<project dir>\AudioSwitch.pyw"
```

If you move the project directory afterwards, the stored path becomes stale. The app detects
the mismatch; toggle **Start with Windows** off and on once to refresh the path.

### Custom hotkeys

![Settings dialog](docs/images/settings.png)

Open it from the **Settings** button in the main window or **Open settings…** in the tray menu.

- All 22 actions are grouped as *Output devices (9) / Input devices (9) / Switching & window (3) /
  Program (1)*, each row showing its current combination.
- Click a hotkey button to start recording (it shows "Press a key combination…"), then press the
  new combination. Modifier-only presses do not commit; `Esc` cancels recording.
- If two rows use the same combination, both are marked red and *Save & apply* is disabled;
  invalid combinations are flagged inline too.
- **Clear** unbinds an action; **Restore defaults** resets all 22 combinations.
- *Save & apply* is what actually takes effect: AudioSwitch first tries to register the new
  hotkeys. Only if **everything succeeds** does it write `config.json` and replace the old
  bindings. If some combination is occupied, the failures are shown inside the dialog, the
  dialog stays open, and the old hotkeys keep working.
- Closing the window or pressing `Esc` is *Cancel* — nothing is saved.

You can also edit the `hotkeys` object in `%APPDATA%\AudioSwitch\config.json` directly
(restart the app afterwards).

### Volume control

- The two volume bars below the section titles control the master volume of that kind's
  **current default device**.
- Drag the knob (0–100%). After release the displayed value follows the system; external changes
  (e.g. keyboard volume keys) are picked up on the next refresh, and a background update never
  interrupts an active drag.
- If the volume cannot be read (unsupported endpoint, driver issue), the bar shows `—`.
- To turn the feature off, set `"volume": {"enabled": false}` in `config.json`.

---

## Configuration and logs

Everything lives under `%APPDATA%\AudioSwitch\` for the current user (paste that path into the
Explorer address bar):

| File | Contents |
| --- | --- |
| `config.json` | Hotkey bindings, window geometry, tray/volume switches, polling and toast timings |
| `audioswitch.log` | Runtime log — the first place to look when started with `pythonw`, which has no console |

The default configuration is equivalent to:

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

(Only a subset of hotkeys is shown; the real file contains all 22.) Missing keys are filled in
and broken JSON falls back to defaults, so a damaged config never prevents startup.

---

## FAQ / Troubleshooting

**A hotkey does nothing / it says the combination is taken.**
Another program grabbed it (input methods, screen recorders and OEM utilities are common
culprits). Check the failure list in the status bar or the settings dialog and pick another
combination. If every hotkey fails to register, clicking devices still works.

**Hotkeys do not work while an elevated window is in the foreground.**
That is Windows UIPI: global hotkeys registered by a normal-integrity process are not delivered
while a high-integrity (administrator) window has focus. Run AudioSwitch as administrator if you
need hotkeys there, or switch back to a normal window first.

**The window is gone.**
Press `Ctrl+Alt+S` or left-click the tray icon. You can also double-click the desktop shortcut —
the app is single-instance, so relaunching just brings the existing window back.

**The tray icon disappeared.**
Check the overflow area first; the app re-adds its icon after Explorer restarts. If it is still
missing, restart the app and make sure `tray.enabled` is not `false` in `config.json`.

**I clicked a device but the sound did not change / the device is not listed.**
Only **active** endpoints are listed. Enable disabled devices in *Sound settings → More sound
settings* first. USB/HDMI devices may need a second after plugging in — press **Refresh** or wait
for the automatic poll. Failed switches show an error toast; details go to
`%APPDATA%\AudioSwitch\audioswitch.log`.

**How do I quit?**
`Ctrl+Alt+Q`, the **Quit** button in the main window, or **Quit** in the tray menu. The × only
hides the window.

**Start with Windows does not work.**
① The project directory was moved — toggle **Start with Windows** off and on again.
② The entry may be disabled on the *Startup* tab of Task Manager — re-enable it.
③ Check that `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\AudioSwitch` exists.
Autostart launches without a console; the log is still at `%APPDATA%\AudioSwitch\audioswitch.log`.

**Do I need administrator rights?**
Normally no. Switching devices, registering global hotkeys and writing the HKCU autostart value
are all per-user operations. Administrator rights are only needed if you want hotkeys to work
while an elevated window is focused.

**Which systems are supported?**
Windows 10 / 11 x64 with Python 3.12. The UI uses Tk and expects the Microsoft YaHei UI font.

---

## Project layout

```
AudioSwitch.pyw                Console-free entry point (the shortcut targets it)
Create-DesktopShortcut.ps1     Creates the desktop / Start-menu shortcut
audio_switch/                  Application package
  __init__.py                  Version and app names
  __main__.py                  `python -m audio_switch` entry point
  app.py                       Assembly layer: worker + hotkeys + tray + UI + single instance
  core_audio.py                Core Audio: enumerate devices, set default (IPolicyConfig), volume
  hotkeys.py                   Global hotkeys (RegisterHotKey + message loop, no keyboard hook)
  gui.py                       Dark-themed main window + volume bars
  settings_dialog.py           Hotkey customization / autostart settings dialog
  tray.py                      Tray icon and context menu (Shell_NotifyIconW)
  autostart.py                 Start with Windows (HKCU Run)
  toast.py                     On-screen toast (topmost, translucent, click-through)
  config.py                    Config load/save (JSON, tolerant with defaults)
assets/                        Icons (.ico / .png)
docs/                          Publishing guide, screenshots
tests/                         Headless smoke test + real desktop/audio tests
tools/                         Developer helpers (icon generation, window capture, enumeration probe, …)
.github/                       GitHub Actions CI and issue templates
requirements.txt               Runtime dependencies (comtypes only)
requirements-dev.txt           Dev dependencies (Pillow, for icon/screenshot scripts)
LICENSE / README.md / README.en.md / CHANGELOG.md
```

---

## How it works

- **Enumeration**: declares and calls Windows Core Audio's
  `IMMDeviceEnumerator::EnumAudioEndpoints` through `comtypes` (only `DEVICE_STATE_ACTIVE`),
  reads `PKEY_Device_FriendlyName` / `PKEY_DeviceInterface_FriendlyName` via `IPropertyStore`,
  and determines the current default with `GetDefaultAudioEndpoint` (eConsole role).
  Devices are sorted by name and numbered from 1.
- **Switching the default device**: calls the undocumented
  `IPolicyConfig::SetDefaultEndpoint` for `eConsole / eMultimedia / eCommunications` at once.
  Every role is read back and verified; if any role fails, the previous devices are restored
  and an error is raised.
- **Volume**: activates `IAudioEndpointVolume` on the default endpoint and reads/writes
  `Get/SetMasterVolumeLevelScalar` (a 0.0–1.0 scalar).
- **Global hotkeys**: `user32.RegisterHotKey` plus a dedicated `GetMessageW` message-loop thread;
  `WM_HOTKEY` is turned into an action name. No `SetWindowsHookEx` keyboard hook — friendlier
  to security software.
- **Tray**: `RegisterClassExW` + a hidden `WS_POPUP` window + `Shell_NotifyIconW`. The context
  menu is built with `CreatePopupMenu` / `TrackPopupMenu`; the app listens for `TaskbarCreated`
  so the icon is re-added after an Explorer restart.
- **Threading model**: the tkinter main thread only does UI. All COM calls run on a single
  `AudioWorker` thread (periodic enumeration, switching, volume), which pushes results back
  through a `queue.Queue`. Hotkeys and the tray have their own message-loop threads and only
  enqueue action names — they never touch tkinter or COM. The UI therefore never blocks on the
  audio APIs.
- **Single instance**: a named mutex plus a named event; a second process just signals the
  existing one to show its window and exits.

---

## Development and testing

### Headless smoke test (same as CI; no sound card or desktop needed)

```powershell
python tests\test_smoke_headless.py
```

It checks that the whole repository compiles, every module imports without side effects, the
version matches the CHANGELOG, config load/save round-trips, all 22 default hotkeys parse and are
unique, the autostart command is correct, and the publishing files (READMEs, license, CI, …)
are present. Exit code 0 means everything passed.

### Real desktop / audio tests

These scripts require a real Windows desktop and audio devices. They briefly switch default
devices, register hotkeys and create tray icons/windows, and restore the original state
afterwards. Do not run them during a call or recording:

```powershell
python tests\test_core_audio.py        # enumeration, real switching/rollback, errors, concurrency
python tests\test_hotkeys_toast.py     # hotkey parsing/registration/message loop, toast OSD
python tests\test_gui_smoke.py         # main window rendering, click-to-switch, refresh
python tests\test_app_integration.py   # end-to-end: hotkey action → switch → UI/toast → quit
python tests\test_tray_autostart.py    # tray icon/menu/callbacks, autostart on→off→restore
```

`test_tray_autostart.py` temporarily modifies the current user's `Run` registry value and
restores the initial state when done.

### CI

`.github/workflows/ci.yml` runs on GitHub Actions `windows-latest` and covers only checks that
do not need a sound card or a desktop:

1. `actions/setup-python@v5` installs Python 3.12;
2. `pip install -r requirements.txt`;
3. `python -m py_compile` over every `.py` / `.pyw` file in the repository;
4. `python tests/test_smoke_headless.py`.

Tests that need real devices, the tray or a visible desktop are kept local and run manually.

---

## Version and changelog

Current version **1.1.0** (2026-10-20): tray residency, start with Windows, a hotkey
customization dialog, main-window volume control, and packaging as a shareable repository.

See [CHANGELOG.md](CHANGELOG.md) for the full list.

## License

Released under the [MIT License](LICENSE).

Copyright (c) 2026 AudioSwitch contributors
