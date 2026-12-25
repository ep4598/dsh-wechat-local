param([Parameter(Mandatory=$true)][long]$Hwnd)
# 微信「图片和视频」查看器：AI 处理 -> 提取文字 -> 读文本区 Ctrl+A/C -> 把 OCR 文本打到 stdout。
# 前提：微信已登录、查看器窗口已打开（hwnd 用 cua.getWindows / GetWindowRect 找）。
# 用法：powershell -NoProfile -ExecutionPolicy Bypass -File wechat-extract-text.ps1 -Hwnd <查看器 hwnd>
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class WxExtractText {
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, int d, UIntPtr e);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
}
"@
function ClickAt([int]$x, [int]$y) {
  [void][WxExtractText]::SetCursorPos($x, $y)
  Start-Sleep -Milliseconds 150
  [WxExtractText]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
  Start-Sleep -Milliseconds 60
  [WxExtractText]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
}
$r = New-Object WxExtractText+RECT
[void][WxExtractText]::GetWindowRect([IntPtr]$Hwnd, [ref]$r)
$w = $r.Right - $r.Left; $h = $r.Bottom - $r.Top
if ($w -lt 100 -or $h -lt 100) { Write-Error "viewer window not valid: ${w}x${h}"; exit 1 }
# 1) AI 处理 (顶部 ~0.539 x, 0.017 y)
ClickAt ($r.Left + [int]($w * 0.539)) ($r.Top + [int]($h * 0.017))
Start-Sleep -Milliseconds 800
# 2) 菜单里的「提取文字」
ClickAt ($r.Left + [int]($w * 0.531)) ($r.Top + [int]($h * 0.0545))
Start-Sleep -Milliseconds 1800
# 3) 右侧文本区
ClickAt ($r.Left + [int]($w * 0.85)) ($r.Top + [int]($h * 0.45))
Start-Sleep -Milliseconds 300
[System.Windows.Forms.SendKeys]::SendWait('^a')
Start-Sleep -Milliseconds 200
[System.Windows.Forms.SendKeys]::SendWait('^c')
Start-Sleep -Milliseconds 400
$t = Get-Clipboard -Raw -ErrorAction SilentlyContinue
Write-Output $t