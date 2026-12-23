#Requires -Version 5.1
<#
.SYNOPSIS
  اختبار دوال التثبيت من غير ما تشغّل التثبيت كله.
.DESCRIPTION
  بيختبر الحاجات اللي مالهاش علاقة بويندوز: فك حزمة بايثون وفتح
  site-packages، وتقرير الفشل (الأمر + كود الخروج + الرسالة)، وكتابة اللوج،
  وإعادة التشغيل بعد فشل.

  اللي مش بيتختبر هنا (ومحتاج ويندوز): تشغيل python.exe وget-pip.py،
  وpip install، وPyInstaller، والاختصارات، والريجستري، وفحص النافذة.
.EXAMPLE
  pwsh -NoProfile -File .\build\Test-Install.ps1
  pwsh -NoProfile -File .\build\Test-Install.ps1 -EmbedZip C:\path\python-3.12.8-embed-amd64.zip
#>
[CmdletBinding()]
param(
    [string]$EmbedZip = ''
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'Wakil.Install.ps1')

$script:Pass = 0
$script:Fail = 0
function Check([string]$Name, [scriptblock]$Body) {
    try {
        & $Body
        $script:Pass++
        Write-Host "  PASS  $Name" -ForegroundColor Green
    } catch {
        $script:Fail++
        Write-Host "  FAIL  $Name" -ForegroundColor Red
        Write-Host "        $($_.Exception.Message)" -ForegroundColor Red
    }
}

$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("wakili-test-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
$logPath = Join-Path $tmp 'install-log.txt'
Initialize-InstallLog -Path $logPath

Write-Host '=== اختبار دوال التثبيت ===' -ForegroundColor Cyan
Write-Host "مجلد مؤقت: $tmp"

Check 'اللوج بيتكتب' {
    Write-Log 'سطر تجربة'
    if (-not (Test-Path -LiteralPath $logPath)) { throw 'ملف اللوج ما اتكتبش' }
    $text = Get-Content -LiteralPath $logPath -Raw
    if ($text -notmatch 'سطر تجربة') { throw 'السطر مش في اللوج' }
}

Check 'الفشل بيقول الأمر وكود الخروج والسبب' {
    $failed = $false
    try {
        Invoke-Exe -FilePath 'pwsh' -Arguments @('-NoProfile', '-Command', 'exit 1638') -What 'أمر تجربة' | Out-Null
    } catch {
        $failed = $true
        $m = $_.Exception.Message
        if ($m -notmatch 'أمر تجربة') { throw "الرسالة مش فيها اسم الخطوة: $m" }
        if ($m -notmatch '1638') { throw "الرسالة مش فيها كود الخروج: $m" }
        if ($m -notmatch 'كود الخروج') { throw "الرسالة مش فيها شرح: $m" }
    }
    if (-not $failed) { throw 'الأمر الفاشل ما رفعش استثناء' }
    $log = Get-Content -LiteralPath $logPath -Raw
    if ($log -notmatch 'exit 1638') { throw 'الأمر مش في اللوج' }
    if ($log -notmatch 'FAIL') { throw 'الفشل مش متسجل في اللوج' }
}

Check 'فشل الأمر بيسجل مخرجاته' {
    try {
        Invoke-Exe -FilePath 'pwsh' -Arguments @('-NoProfile', '-Command', 'Write-Output "سبب واضح جدا"; exit 3') -What 'أمر بمخرج' | Out-Null
    } catch { }
    $log = Get-Content -LiteralPath $logPath -Raw
    if ($log -notmatch 'سبب واضح جدا') { throw 'مخرجات الأمر مش في اللوج' }
}

Check 'حزمة بايثون مش موجودة بتقول المسار' {
    $failed = $false
    try { Expand-EmbeddablePython -Zip (Join-Path $tmp 'nope.zip') -Runtime (Join-Path $tmp 'rt0') | Out-Null }
    catch {
        $failed = $true
        if ($_.Exception.Message -notmatch 'nope.zip') { throw 'الرسالة مش فيها المسار' }
    }
    if (-not $failed) { throw 'ما رفعش استثناء' }
}

$zip = $EmbedZip
if (-not $zip) {
    $zip = Join-Path $tmp 'python-embed.zip'
    Write-Host '  (بينزّل حزمة embed الرسمية للاختبار — ١١ ميجا)' -ForegroundColor DarkGray
    try {
        Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip' `
            -OutFile $zip -UseBasicParsing -ErrorAction Stop
    } catch {
        Write-Host "  ! مش قادر ينزّل الحزمة، فاختبار الفك هيتخطى: $($_.Exception.Message)" -ForegroundColor Yellow
        $zip = ''
    }
}

if ($zip) {
    Check 'فك الحزمة بيفتح site-packages وsite' {
        $rt = Join-Path $tmp 'rt1'
        $pth = Expand-EmbeddablePython -Zip $zip -Runtime $rt
        $lines = @(Get-Content -LiteralPath $pth)
        if (-not ($lines -contains 'Lib\site-packages')) { throw "سطر site-packages مش موجود: $($lines -join ' | ')" }
        if (-not ($lines -contains 'import site')) { throw "import site مش موجود: $($lines -join ' | ')" }
        if ($lines -match '^\s*#') { throw "لسه فيه سطر متعلّق: $($lines -join ' | ')" }
        if (-not (Test-Path -LiteralPath (Join-Path $rt 'python.exe'))) { throw 'python.exe مش موجود بعد الفك' }
    }

    Check 'إعادة الفك على نفس المجلد آمنة' {
        $rt = Join-Path $tmp 'rt1'
        $pth = Expand-EmbeddablePython -Zip $zip -Runtime $rt
        $lines = @(Get-Content -LiteralPath $pth)
        if (-not ($lines -contains 'import site')) { throw 'الملف اتلخبط في المرة التانية' }
        if (($lines | Where-Object { $_ -eq 'import site' }).Count -ne 1) { throw 'السطر اتكرر' }
    }

    Check 'بقايا محاولة فاشلة بتتمسح قبل إعادة المحاولة' {
        $rt = Join-Path $tmp 'rt2'
        New-Item -ItemType Directory -Force -Path $rt | Out-Null
        Set-Content -LiteralPath (Join-Path $rt 'leftover.txt') -Value 'بقايا' -Encoding ASCII
        # Get-PythonRuntime بيمسح المجلد لما .ready مش موجود
        if (Test-Path -LiteralPath (Join-Path $rt '.ready')) { throw 'المفروض مفيش .ready' }
        Remove-Item -LiteralPath $rt -Recurse -Force
        Expand-EmbeddablePython -Zip $zip -Runtime $rt | Out-Null
        if (Test-Path -LiteralPath (Join-Path $rt 'leftover.txt')) { throw 'البقايا فضلت' }
    }
}


Check 'المحرك بيتفك جوّه مجلد التطبيق والموديلات بتتعمل' {
    $src = Join-Path $tmp 'enginesrc'
    New-Item -ItemType Directory -Force -Path (Join-Path $src 'lib') | Out-Null
    Set-Content -LiteralPath (Join-Path $src 'ollama.exe') -Value 'MZ' -Encoding ASCII
    Set-Content -LiteralPath (Join-Path $src 'lib\ggml.dll') -Value 'x' -Encoding ASCII
    $zipPath = Join-Path $tmp 'engine.zip'
    if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
    Compress-Archive -Path (Join-Path $src '*') -DestinationPath $zipPath -Force
    $app = Join-Path $tmp 'app1'
    New-Item -ItemType Directory -Force -Path $app | Out-Null
    $ok = Install-Engine -InstallDir $app -EngineZip $zipPath
    if (-not $ok) { throw 'المحرك ما اتفكش' }
    if (-not (Test-Path -LiteralPath (Join-Path $app 'engine\ollama.exe'))) { throw 'ollama.exe مش في engine\' }
    if (-not (Test-Path -LiteralPath (Join-Path $app 'engine\models'))) { throw 'مجلد الموديلات مش موجود' }
}

Check 'حزمة محرك بايظة بتقول وبتكمّل من غير ما توقع التثبيت' {
    $bad = Join-Path $tmp 'bad.zip'
    $src = Join-Path $tmp 'badsrc'
    New-Item -ItemType Directory -Force -Path $src | Out-Null
    Set-Content -LiteralPath (Join-Path $src 'readme.txt') -Value 'مفيش محرك' -Encoding ASCII
    if (Test-Path -LiteralPath $bad) { Remove-Item -LiteralPath $bad -Force }
    Compress-Archive -Path (Join-Path $src '*') -DestinationPath $bad -Force
    $app = Join-Path $tmp 'app2'
    New-Item -ItemType Directory -Force -Path $app | Out-Null
    $ok = Install-Engine -InstallDir $app -EngineZip $bad
    if ($ok) { throw 'ادّعى إن المحرك اتفك' }
}


Check 'ترحيل تثبيت قديم: البيانات والإعداد بيوصلوا والمكتوب ما بيتكتبش فوقه' {
    $old = Join-Path $tmp 'oldinstall'
    New-Item -ItemType Directory -Force -Path (Join-Path $old 'data') | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $old 'workspace') | Out-Null
    Set-Content -LiteralPath (Join-Path $old 'data\memory.db') -Value 'ذاكرة' -Encoding UTF8
    Set-Content -LiteralPath (Join-Path $old 'workspace\ملف.txt') -Value 'شغل' -Encoding UTF8
    Set-Content -LiteralPath (Join-Path $old 'config.toml') -Value "[agent]`nport = 9000`n" -Encoding UTF8
    $new = Join-Path $tmp 'newinstall'
    New-Item -ItemType Directory -Force -Path $new | Out-Null
    Set-Content -LiteralPath (Join-Path $new 'config.toml') -Value "[agent]`nport = 1111`n" -Encoding UTF8
    $count = Import-PreviousData -InstallDir $new -From @($old)
    if ($count -lt 2) { throw "اتنقل $count ملف بس" }
    if (-not (Test-Path -LiteralPath (Join-Path $new 'data\memory.db'))) { throw 'الذاكرة ما اتنقلتش' }
    if (-not (Test-Path -LiteralPath (Join-Path $new 'workspace\ملف.txt'))) { throw 'ملفات المساحة ما اتنقلتش' }
    $cfg = Get-Content -LiteralPath (Join-Path $new 'config.toml') -Raw
    if ($cfg -notmatch '1111') { throw 'الإعداد الموجود اتكتب فوقه — ده غلط' }
    if (-not (Test-Path -LiteralPath (Join-Path $new 'migration.txt'))) { throw 'مفيش سجل ترحيل' }
    # إعادة التشغيل ما بتزوّدش حاجة
    $again = Import-PreviousData -InstallDir $new -From @($old)
    if ($again -ne 0) { throw "إعادة الترحيل نقلت $again ملف تاني" }
}

Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
Write-Host ''
Write-Host ("النتيجة: {0} نجح، {1} فشل" -f $script:Pass, $script:Fail)
if ($script:Fail -gt 0) { exit 1 }
exit 0
