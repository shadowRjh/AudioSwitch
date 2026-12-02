<#
.SYNOPSIS
    截取指定进程主窗口（或整个屏幕）保存为 PNG，用于验收 GUI。

.DESCRIPTION
    优先用 PrintWindow(PW_RENDERFULLCONTENT) 直接抓窗口内容，窗口被遮挡也能拍到；
    失败时回退到屏幕区域拷贝。

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\tools\capture-window.ps1 -ProcessName pythonw -Out shot.png
    powershell -ExecutionPolicy Bypass -File .\tools\capture-window.ps1 -TitleLike '音频快捷切换' -Out shot.png
    powershell -ExecutionPolicy Bypass -File .\tools\capture-window.ps1 -Screen -Out full.png
#>
[CmdletBinding()]
param(
    [string]$ProcessName = 'pythonw',
    [string]$TitleLike = '',
    [string]$Out = 'capture.png',
    [switch]$Screen,
    [int]$DelayMs = 400
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms

Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public class Win32Cap {
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr hWnd, IntPtr hdcBlt, uint nFlags);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowTextW(IntPtr hWnd, StringBuilder text, int count);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
    [StructLayout(LayoutKind.Sequential)]
    public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
}
"@

function Get-WindowHandles {
    $list = New-Object System.Collections.Generic.List[object]
    $callback = [Win32Cap+EnumWindowsProc]{
        param($hWnd, $lParam)
        if (-not [Win32Cap]::IsWindowVisible($hWnd)) { return $true }
        $sb = New-Object System.Text.StringBuilder 512
        [void][Win32Cap]::GetWindowTextW($hWnd, $sb, 512)
        $title = $sb.ToString()
        if ([string]::IsNullOrWhiteSpace($title)) { return $true }
        $rect = New-Object Win32Cap+RECT
        if (-not [Win32Cap]::GetWindowRect($hWnd, [ref]$rect)) { return $true }
        $w = $rect.Right - $rect.Left
        $h = $rect.Bottom - $rect.Top
        if ($w -lt 100 -or $h -lt 100) { return $true }
        $ownerPid = 0
        [void][Win32Cap]::GetWindowThreadProcessId($hWnd, [ref]$ownerPid)
        $list.Add([pscustomobject]@{ Handle = $hWnd; Title = $title; Rect = $rect; Width = $w; Height = $h; Pid = $ownerPid })
        return $true
    }
    [void][Win32Cap]::EnumWindows($callback, [IntPtr]::Zero)
    return $list
}

if ($Screen) {
    $bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
    $bmp = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.CopyFromScreen($bounds.X, $bounds.Y, 0, 0, $bmp.Size)
    $g.Dispose()
    $bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
    $bmp.Dispose()
    Write-Host "已保存整屏: $Out"
    return
}

# 目标进程 PID 集合
$processIds = @()
if ($ProcessName) {
    $processIds = @(Get-Process -Name $ProcessName -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
}

$windows = @(Get-WindowHandles)
$candidates = @($windows | Where-Object {
        $matchTitle = $TitleLike -and ($_.Title -like "*$TitleLike*")
        $matchPid = $processIds -contains $_.Pid
        if ($TitleLike) { $matchTitle -and ($processIds.Count -eq 0 -or $matchPid) }
        else { $matchPid }
    })

if ($candidates.Count -eq 0) {
    throw "没有找到可见窗口（ProcessName=$ProcessName TitleLike=$TitleLike）。当前可见窗口: " +
        (($windows | ForEach-Object { "[$($_.Pid)] $($_.Title)" }) -join ' | ')
}

$win = $candidates | Sort-Object -Property @{ Expression = { $_.Width * $_.Height } } -Descending | Select-Object -First 1
[void][Win32Cap]::ShowWindow($win.Handle, 9)
[void][Win32Cap]::SetForegroundWindow($win.Handle)
Start-Sleep -Milliseconds $DelayMs

$rect = New-Object Win32Cap+RECT
[void][Win32Cap]::GetWindowRect($win.Handle, [ref]$rect)
$w = $rect.Right - $rect.Left
$h = $rect.Bottom - $rect.Top
if ($w -le 0 -or $h -le 0) { throw "窗口尺寸无效: ${w}x${h}" }

$bmp = New-Object System.Drawing.Bitmap $w, $h
$g = [System.Drawing.Graphics]::FromImage($bmp)
$hdc = $g.GetHdc()
$printed = [Win32Cap]::PrintWindow($win.Handle, $hdc, 2)   # PW_RENDERFULLCONTENT
$g.ReleaseHdc($hdc)
if (-not $printed) {
    # 回退：直接从屏幕拷贝窗口区域
    $g.CopyFromScreen($rect.Left, $rect.Top, 0, 0, (New-Object System.Drawing.Size $w, $h))
}
$g.Dispose()
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$bmp.Dispose()

Write-Host ("已保存窗口截图: {0}  [{1}] {2}x{3}  hwnd=0x{4:X}  PrintWindow={5}" -f $Out, $win.Title, $w, $h, [int64]$win.Handle, $printed)
