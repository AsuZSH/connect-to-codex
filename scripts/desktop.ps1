# desktop.ps1 - control the ChatGPT/Codex desktop app on Windows (PowerShell 5.1 compatible).
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File desktop.ps1 <action> [args]
# Actions: status | launch | focus | screenshot [path] | quit | open-workspace <dir> | paths
param(
  [Parameter(Position = 0)][string]$Action = 'status',
  [Parameter(Position = 1)][string]$Arg1
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Get-CodexPackage {
  Get-AppxPackage -Name 'OpenAI.Codex' -ErrorAction SilentlyContinue | Select-Object -First 1
}
function Get-Aumid {
  $app = Get-StartApps | Where-Object { $_.AppID -like 'OpenAI.Codex_*!App' } | Select-Object -First 1
  if ($app) { return $app.AppID }
  $pkg = Get-CodexPackage
  if ($pkg) { return ($pkg.PackageFamilyName + '!App') }
  return $null
}
function Get-MainProcess {
  Get-Process -Name 'ChatGPT' -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -like '*OpenAI.Codex_*' -and $_.MainWindowHandle -ne 0 } | Select-Object -First 1
}

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class Win32Codex {
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
}
'@

switch ($Action) {
  'status' {
    $pkg = Get-CodexPackage
    $main = Get-MainProcess
    $procs = Get-Process -Name 'ChatGPT', 'codex' -ErrorAction SilentlyContinue
    [pscustomobject]@{
      installed     = [bool]$pkg
      version       = if ($pkg) { [string]$pkg.Version } else { $null }
      aumid         = Get-Aumid
      running       = [bool]$main
      mainPid       = if ($main) { $main.Id } else { $null }
      windowTitle   = if ($main) { $main.MainWindowTitle } else { $null }
      minimized     = if ($main) { [Win32Codex]::IsIconic($main.MainWindowHandle) } else { $null }
      processCount  = @($procs).Count
      codexHome     = Join-Path $env:USERPROFILE '.codex'
    } | ConvertTo-Json
  }
  'paths' {
    $pkg = Get-CodexPackage
    [pscustomobject]@{
      installLocation = if ($pkg) { $pkg.InstallLocation } else { $null }
      codexHome       = Join-Path $env:USERPROFILE '.codex'
      sessions        = Join-Path $env:USERPROFILE '.codex\sessions'
      automations     = Join-Path $env:USERPROFILE '.codex\automations'
      config          = Join-Path $env:USERPROFILE '.codex\config.toml'
    } | ConvertTo-Json
  }
  'launch' {
    $aumid = Get-Aumid
    if (-not $aumid) { throw 'ChatGPT/Codex desktop app is not installed (package OpenAI.Codex not found).' }
    Start-Process ('shell:AppsFolder\' + $aumid)
    $main = $null
    for ($i = 0; $i -lt 30 -and -not $main; $i++) { Start-Sleep -Milliseconds 500; $main = Get-MainProcess }
    [pscustomobject]@{ launched = [bool]$main; mainPid = if ($main) { $main.Id } else { $null } } | ConvertTo-Json
  }
  'open-workspace' {
    if (-not $Arg1 -or -not (Test-Path -LiteralPath $Arg1 -PathType Container)) { throw 'open-workspace needs an existing directory path.' }
    & codex app (Resolve-Path -LiteralPath $Arg1).Path
  }
  'focus' {
    $main = Get-MainProcess
    if (-not $main) { throw 'Desktop app is not running; use launch first.' }
    if ([Win32Codex]::IsIconic($main.MainWindowHandle)) { [void][Win32Codex]::ShowWindow($main.MainWindowHandle, 9) }
    $ok = [Win32Codex]::SetForegroundWindow($main.MainWindowHandle)
    [pscustomobject]@{ focused = $ok } | ConvertTo-Json
  }
  'screenshot' {
    $main = Get-MainProcess
    if (-not $main) { throw 'Desktop app is not running.' }
    if ([Win32Codex]::IsIconic($main.MainWindowHandle)) { [void][Win32Codex]::ShowWindow($main.MainWindowHandle, 9); Start-Sleep -Milliseconds 400 }
    [void][Win32Codex]::SetForegroundWindow($main.MainWindowHandle)
    Start-Sleep -Milliseconds 400
    Add-Type -AssemblyName System.Drawing
    $r = New-Object Win32Codex+RECT
    [void][Win32Codex]::GetWindowRect($main.MainWindowHandle, [ref]$r)
    $w = $r.Right - $r.Left; $h = $r.Bottom - $r.Top
    if ($w -le 0 -or $h -le 0) { throw 'Window has no visible area.' }
    $path = if ($Arg1) { $Arg1 } else { Join-Path $env:TEMP ('codex_desktop_' + (Get-Date -Format 'yyyyMMdd_HHmmss') + '.png') }
    $bmp = New-Object System.Drawing.Bitmap $w, $h
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.CopyFromScreen($r.Left, $r.Top, 0, 0, (New-Object System.Drawing.Size $w, $h))
    $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
    $g.Dispose(); $bmp.Dispose()
    [pscustomobject]@{ screenshot = $path; width = $w; height = $h } | ConvertTo-Json
  }
  'quit' {
    $main = Get-MainProcess
    if (-not $main) { [pscustomobject]@{ closed = $false; reason = 'not running' } | ConvertTo-Json; break }
    $closed = $main.CloseMainWindow()
    [pscustomobject]@{ closed = $closed; note = 'requested graceful close; running turns may continue in the background' } | ConvertTo-Json
  }
  default { throw "Unknown action '$Action'. Use: status | paths | launch | open-workspace | focus | screenshot | quit" }
}
