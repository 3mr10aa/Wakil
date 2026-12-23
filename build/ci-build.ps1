#Requires -Version 5.1
<#
.SYNOPSIS
  بناء Wakil.exe على رَنة ويندوز في جيت هاب (GitHub Actions).

.DESCRIPTION
  ده مش مسار بناء تاني. بياخد نفس الدوال التلاتة من Wakil.Install.ps1 اللي
  Build-Wakil.ps1 بيستخدمها، وبنفس الترتيب:

    1. Get-PythonRuntime  — بايثون embed من python.org + get-pip
    2. Install-Packages   — requirements.txt + PyInstaller
    3. Build-WakilExe     — PyInstaller على build\Wakil.spec

  الفرق الوحيد إنه بيوقف هنا. خطوات Build-Wakil.ps1 اللي بعد البناء
  (التثبيت في LOCALAPPDATA، الاختصارات، الريجستري، تشغيل النافذة، مسح أدوات
  البناء) مالهاش معنى على رَنة بناء مفيش عليها مستخدم. الناتج:

    .build\dist\Wakil.exe

  الأمر:
    powershell -NoProfile -ExecutionPolicy Bypass -File .\build\ci-build.ps1
#>
[CmdletBinding()]
param(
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

try {
    Write-Host '=== وكيلي: بناء Wakil.exe على رَنة ويندوز ===' -ForegroundColor Cyan
    Write-Host "الحزمة: $Root"
    Write-Log "root=$Root ci-build"

    if (-not (Test-Path -LiteralPath (Join-Path $Root 'agent'))) {
        Fail "المجلد ده مش حزمة وكيلي (مفيش agent\): $Root"
    }

    Write-Step 'تجهيز بايثون خاص بالبناء (من غير مثبّت ومن غير ريجستري)'
    New-Item -ItemType Directory -Force -Path $Build | Out-Null
    # Get-PythonRuntime بترجّع مسار python.exe، بس Invoke-Download جوّاها
    # بترجّع مسار الملف اللي نزّلته كمان، فالبايبلاين بيطلع مصفوفة مش سترينج.
    # بناخد آخر عنصر اسمه python.exe، وإلا Install-Packages بترفض القيمة.
    $pyOut = @(Get-PythonRuntime -Runtime $Runtime -Version $PythonVersion -Cache $Build)
    $py = @($pyOut | Where-Object { "$_" -like '*python.exe' }) | Select-Object -Last 1
    if (-not $py) { Fail ("Get-PythonRuntime ما رجّعتش مسار python.exe. اللي رجع: " + ($pyOut -join ' | ')) }

    Write-Step 'تثبيت الاعتماديات وأدوات البناء'
    # setuptools + wheel الأول: pywebview بيسحب proxy_tools من sdist، والبناء
    # من المصدر محتاج build backend في البيئة نفسها.
    Invoke-Exe -FilePath $py -Arguments @('-m', 'pip', 'install',
        '--disable-pip-version-check', '--no-warn-script-location',
        'setuptools', 'wheel') -What 'أدوات البناء (setuptools + wheel)' | Out-Null
    Invoke-Exe -FilePath $py -Arguments @('-m', 'pip', 'install',
        '--disable-pip-version-check', '--no-warn-script-location',
        '--no-build-isolation', '-r', (Join-Path $Root 'requirements.txt'),
        'pyinstaller>=6.0,<7') -What 'تثبيت الاعتماديات' | Out-Null
    Invoke-Exe -FilePath $py -Arguments @('-m', 'PyInstaller', '--version') -What 'تشغيل PyInstaller' | Out-Null
    Write-Ok 'الاعتماديات جاهزة'

    Write-Step 'بناء Wakil.exe واحد'
    $built = Build-WakilExe -RuntimePython $py -Root $Root -Dist $Dist -Work $Work
    $size = [math]::Round((Get-Item -LiteralPath $built).Length / 1MB, 1)
    $hash = (Get-FileHash -LiteralPath $built -Algorithm SHA256).Hash.ToLower()
    Write-Ok "اتبنى Wakil.exe ($size ميجا) — بايثون والكود جوّه الملف"
    Write-Log "exe=$built size=$size sha256=$hash"
    Write-Host "  sha256: $hash"
    Write-Log 'DONE'
    exit 0
} catch {
    $message = $_.Exception.Message
    $line = ''
    try { $line = $_.InvocationInfo.ScriptLineNumber } catch { }
    Write-Log ("ABORTED: " + $message)
    if ($line) { Write-Log ("  at line " + $line) }
    Write-Host ''
    Write-Host '=== البناء وقف ===' -ForegroundColor Red
    Write-Host $message -ForegroundColor Red
    Write-Host "اللوج الكامل: $LogFile"
    exit 1
}
