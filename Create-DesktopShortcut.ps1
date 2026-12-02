<#
.SYNOPSIS
    在桌面（可选开始菜单）创建「音频快捷切换」快捷方式。

.DESCRIPTION
    快捷方式直接指向 pythonw.exe + AudioSwitch.pyw，启动时不显示黑色控制台窗口，
    图标使用 assets\audioswitch.ico。重复运行会覆盖同名快捷方式。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\Create-DesktopShortcut.ps1
    powershell -ExecutionPolicy Bypass -File .\Create-DesktopShortcut.ps1 -StartMenu
#>
[CmdletBinding()]
param(
    [switch]$StartMenu,
    [string]$Name = '音频快捷切换'
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path

$entry = Join-Path $root 'AudioSwitch.pyw'
if (-not (Test-Path -LiteralPath $entry)) {
    throw "找不到入口文件：$entry"
}

$icon = Join-Path $root 'assets\audioswitch.ico'
if (-not (Test-Path -LiteralPath $icon)) { $icon = '' }

# 找 pythonw.exe（无控制台窗口的 Python 启动器）
$pythonw = $null
foreach ($candidate in @(
        'C:\Program Files\Python312\pythonw.exe',
        'C:\Program Files\Python312\python.exe'
    )) {
    if (Test-Path -LiteralPath $candidate) { $pythonw = $candidate; break }
}
if (-not $pythonw) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmd) { $pythonw = $cmd.Source }
}
if (-not $pythonw) { throw '找不到 pythonw.exe，请确认 Python 3.12 已安装。' }

$shell = New-Object -ComObject WScript.Shell

$targets = @()
$desktop = [Environment]::GetFolderPath('Desktop')
if ([string]::IsNullOrWhiteSpace($desktop)) {
    $desktop = Join-Path $env:USERPROFILE 'Desktop'
}
$targets += (Join-Path $desktop ($Name + '.lnk'))

if ($StartMenu) {
    $startDir = Join-Path ([Environment]::GetFolderPath('Programs')) $Name
    if (-not (Test-Path -LiteralPath $startDir)) {
        New-Item -ItemType Directory -Path $startDir -Force | Out-Null
    }
    $targets += (Join-Path $startDir ($Name + '.lnk'))
}

foreach ($lnkPath in $targets) {
    $lnk = $shell.CreateShortcut($lnkPath)
    $lnk.TargetPath = $pythonw
    $lnk.Arguments = '"' + $entry + '"'
    $lnk.WorkingDirectory = $root
    $lnk.Description = '音频快捷切换 —— 全局热键快速切换输入/输出音频设备'
    if ($icon) { $lnk.IconLocation = $icon + ',0' }
    $lnk.WindowStyle = 1
    $lnk.Save()
    Write-Host ("已创建快捷方式: " + $lnkPath)
}

Write-Host ("目标: " + $pythonw + " `"" + $entry + "`"")
Write-Host '完成。双击桌面图标即可启动；启动后窗口可用 Ctrl+Alt+S 隐藏/唤出。'
