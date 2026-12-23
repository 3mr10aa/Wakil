#Requires -Version 5.1
<#
.SYNOPSIS
  وكيلي على ويندوز: تطبيق واحد، EXE واحد، نافذة واحدة. مفيش بايثون على الجهاز،
  ومفيش مجلد سكربتات، ومفيش تاب في المتصفح.
.DESCRIPTION
  الأمر الواحد ده بيعمل كل حاجة، من الصفر:

    1. بايثون خاص بالبناء: حزمة embed الرسمية من python.org، تتك على مجلد
       البناء، مع get-pip.py. مفيش مثبّت، مفيش MSI، مفيش ريجستري، مفيش
       صلاحيات مدير، ومش بيتأثر بأي بايثون مثبّت على الجهاز. لو pip مشتغلش
       عليها، بيجرّب حزمة nuget الرسمية الكاملة تلقائياً.
    2. يثبّت الاعتماديات + PyInstaller من البايثون ده.
    3. يبني Wakil.exe واحد: بايثون والكود والكتالوج جوّه الملف.
    4. يثبّت التطبيق في مجلد واحد، ويعمل اختصارين، ويضيفه في «إضافة أو إزالة
       البرامج».
    5. يشغّل التطبيق يشوف نفسه (--window-check): نافذة + خادم بيرد على HTTP،
       ويكتب أي محرك نافذة اشتغل على الجهاز ده.
    6. يمسح أدوات البناء، فيفضل تطبيق واحد بس.

  كل خطوة بتتكتب في install-log.txt جوّه الحزمة: الأمر اللي اشتغل، كوده،
  وآخر رسائله. لو وقف حاجة، ابعت الملف ده — مش محتاج تصوّر الشاشة.
.PARAMETER InstallDir
  مكان التطبيق. الافتراضي %LOCALAPPDATA%\Programs\Wakil (من غير صلاحيات مدير).
.PARAMETER SkipShortcut
  متعملش الاختصارات.
.PARAMETER NoLaunch
  متشغّلش التطبيق في الآخر.
.PARAMETER KeepBuildTools
  سيب مجلد .build لو عايز تبني تاني بسرعة.
.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\build\Build-Wakil.ps1
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\Wakil'),
    [switch]$SkipShortcut,
    [switch]$NoLaunch,
    [switch]$KeepBuildTools,
    [switch]$SkipEngine,
    [switch]$SkipTunnel,
    [string]$EngineZip = '',
    [string]$PythonVersion = '3.12.8'
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
try {
    [Net.ServicePointManager]::SecurityProtocol =
        [Net.SecurityProtocolType]::Tls12 -bor [Net.SecurityProtocolType]::Tls11
} catch { }

$Root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'Wakil.Install.ps1')

$LogFile = Join-Path $Root 'install-log.txt'
Initialize-InstallLog -Path $LogFile

$Build = Join-Path $Root '.build'
$Runtime = Join-Path $Build 'python'
$Work = Join-Path $Build 'work'
$Dist = Join-Path $Build 'dist'
$Exe = Join-Path $InstallDir 'Wakil.exe'

try {
    Write-Host '=== وكيلي: تطبيق واحد، EXE واحد ===' -ForegroundColor Cyan
    Write-Host "الحزمة: $Root"
    Write-Host "التطبيق هيتثبّت في: $InstallDir"
    Write-Log "root=$Root install=$InstallDir"

    if (-not (Test-Path -LiteralPath (Join-Path $Root 'agent'))) {
        Fail "المجلد ده مش حزمة وكيلي (مفيش agent\): $Root"
    }
    if (-not [Environment]::Is64BitOperatingSystem) {
        Fail 'النسخة دي 64-bit بس (معالج ويندوز 64-bit مطلوب).'
    }

    Write-Step 'تجهيز بايثون خاص بالبناء (من غير مثبّت ومن غير ريجستري)'
    New-Item -ItemType Directory -Force -Path $Build | Out-Null
    $py = Get-PythonRuntime -Runtime $Runtime -Version $PythonVersion -Cache $Build

    Write-Step 'تثبيت الاعتماديات وأدوات البناء'
    Install-Packages -RuntimePython $py -Requirements (Join-Path $Root 'requirements.txt') `
        -Extra @('pyinstaller>=6.0,<7')
    Write-Ok 'الاعتماديات جاهزة'

    Write-Step 'بناء Wakil.exe واحد'
    $built = Build-WakilExe -RuntimePython $py -Root $Root -Dist $Dist -Work $Work
    $size = [math]::Round((Get-Item -LiteralPath $built).Length / 1MB, 1)
    Write-Ok "اتبنى Wakil.exe ($size ميجا) — بايثون والكود جوّه الملف"

    Write-Step "تثبيت التطبيق في $InstallDir"
    Install-AppFiles -Root $Root -InstallDir $InstallDir -BuiltExe $built
    Write-Ok 'الملفات في مكانها'
    Import-PreviousData -InstallDir $InstallDir -PackageRoot $Root | Out-Null

    if (-not $SkipShortcut) {
        $count = New-AppShortcuts -InstallDir $InstallDir -Exe $Exe
        Write-Ok "اختصارات: $count"
    }
    try {
        Register-Uninstall -InstallDir $InstallDir -Exe $Exe -Version '0.0.1'
    } catch {
        Write-Warn2 "سطر إلغاء التثبيت في الريجستري ما اتكتبش: $($_.Exception.Message)"
    }

    Write-Step 'التطبيق يشوف نفسه: نافذة + خادم + أي محرك اشتغل'
    $check = Test-AppWindow -Exe $Exe -InstallDir $InstallDir
    if ($check.health -eq 'ok') {
        Write-Ok "الخادم رد على HTTP، ومحرك النافذة: $($check.engine)"
        if ($check.engine -eq 'browser') {
            Write-Warn2 'مفيش نافذة مدمجة على الجهاز ده، فالتطبيق فتح تاب في المتصفح.'
            Write-Host '  ده الاحتياطي الأخير: Edge بييجي مع ويندوز 10/11، فلو ظهر ده يبقى مش موجود.'
        } elseif ($check.engine -eq 'webview') {
            Write-Ok 'نافذة مدمجة (WebView2) — من غير متصفح حوالينها.'
        } else {
            Write-Ok "نافذة تطبيق من غير تابات ولا شريط عنوان (محرك: $($check.engine))."
        }
    } else {
        Write-Warn2 'التطبيق ما كتبش نتيجة الفحص — آخر سطور logs\app.log:'
        Write-Host $check.log
        Write-Log ("window-check log:`r`n" + $check.log)
    }

    Write-Step 'تنظيف أدوات البناء'
    if ($KeepBuildTools) {
        Write-Warn2 "سايبين مجلد البناء بطلبك: $Build"
    } elseif (Clear-BuildTools -Build $Build) {
        Write-Ok 'اتمسح مجلد البناء — فاضل تطبيق واحد بس على الجهاز'
    }

    if (-not $NoLaunch) {
        Write-Host ''
        Write-Host 'بنفتح وكيلي...' -ForegroundColor Cyan
        Start-Process -FilePath $Exe -WorkingDirectory $InstallDir
    }

    Write-Host ''
    Write-Host '=== خلص ✓ ===' -ForegroundColor Green
    Write-Host "  التطبيق: $Exe"
    Write-Host '  التشغيل: اختصار Wakil على سطح المكتب أو من قائمة ابدأ.'
    Write-Host "  بياناته: $(Join-Path $InstallDir 'data')  (النسخة الاحتياطية = انسخ المجلد ده)"
    Write-Host "  لوج التثبيت: $LogFile"
    Write-Host '  إلغاء التثبيت: من «إضافة أو إزالة البرامج»، أو Uninstall-Wakil.ps1.'
    Write-Log 'DONE'
    exit 0
} catch {
    $message = $_.Exception.Message
    $line = ''
    try { $line = $_.InvocationInfo.ScriptLineNumber } catch { }
    Write-Log ("ABORTED: " + $message)
    if ($line) { Write-Log ("  at line " + $line) }
    Write-Host ''
    Write-Host '=== التثبيت وقف ===' -ForegroundColor Red
    Write-Host $message -ForegroundColor Red
    Write-Host ''
    Write-Host "اللوج الكامل: $LogFile"
    Write-Host 'ابعته زي ما هو — فيه الأمر اللي اشتغل وكوده ورسالته.'
    Write-Host 'بعد ما تصلّح السبب، شغّل نفس الأمر تاني: اللي خلص مش هيتعاد من الصفر.'
    exit 1
}
