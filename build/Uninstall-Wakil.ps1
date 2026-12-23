#Requires -Version 5.1
<#
.SYNOPSIS
  إلغاء تثبيت وكيلي.
.DESCRIPTION
  بيقفل التطبيق، يشيل الاختصارات وسطر "إضافة أو إزالة البرامج"، ويمسح مجلد
  التطبيق. البيانات (data\ وworkspace\) بتتمسح معاه — لو عايز تحتفظ بيها
  استخدم -KeepData.
.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Programs\Wakil\Uninstall-Wakil.ps1"
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Split-Path -Parent $PSScriptRoot),
    [switch]$KeepData
)

$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

Write-Host '=== إلغاء تثبيت وكيلي ===' -ForegroundColor Cyan
Write-Host "المجلد: $InstallDir"

Get-Process -Name 'Wakil' -ErrorAction SilentlyContinue | ForEach-Object {
    try { $_.CloseMainWindow() | Out-Null } catch { }
}
Start-Sleep -Milliseconds 800
Get-Process -Name 'Wakil' -ErrorAction SilentlyContinue | ForEach-Object {
    try { $_.Kill() } catch { }
}

$desktop = [Environment]::GetFolderPath('Desktop')
foreach ($lnk in @((Join-Path $desktop 'Wakil.lnk'),
                   (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Wakil.lnk'))) {
    if (Test-Path -LiteralPath $lnk) {
        Remove-Item -LiteralPath $lnk -Force -ErrorAction SilentlyContinue
        Write-Host "  ✓ اتشال الاختصار: $lnk"
    }
}

Remove-Item -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Wakil' `
    -Recurse -Force -ErrorAction SilentlyContinue

if ($KeepData) {
    foreach ($name in @('data', 'workspace', 'logs')) {
        $path = Join-Path $InstallDir $name
        if (Test-Path -LiteralPath $path) {
            $keep = Join-Path ([Environment]::GetFolderPath('MyDocuments')) "Wakil-$name"
            Copy-Item -LiteralPath $path -Destination $keep -Recurse -Force
            Write-Host "  ✓ اتحفظ في: $keep"
        }
    }
}

if (Test-Path -LiteralPath $InstallDir) {
    Remove-Item -LiteralPath $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
}
if (Test-Path -LiteralPath $InstallDir) {
    Write-Host "  ! المجلد لسه موجود — اقفله وامسحه يدوياً: $InstallDir" -ForegroundColor Yellow
} else {
    Write-Host '  ✓ اتشال التطبيق كله' -ForegroundColor Green
}
Write-Host 'خلص.'
