<#
  clean-wakil.ps1 — يمسح كل ملفات وكيلي (Wakil) من جهاز ويندوز.

  الافتراضي: يعرض كل مسار وحجمه وعدد ملفاته، ويستنى تأكيد قبل أي مسح.
  -WhatIf : يعرض بس، وميمسحش حاجة.
  -Yes    : يمسح بلا سؤال (للاستخدام غير التفاعلي).
  -ExeDir : مجلد Wakil.exe لو مش في مكان معروف.

  قواعد الأمان:
  - ميمسحش أي مسار إلا لو اسمه فيه "wakil" (حماية من مسار غلط).
  - ميتفشلش لو مسار مش موجود.
  - ميمسحش حاجة بره المسارات اللي تحت.
#>

# ملاحظة: مفيش [CmdletBinding()] عن قصد — بتضيف -WhatIf تلقائيًا وبيتعارض
# مع الـswitch بتاعنا بنفس الاسم، والسكربت كان هيفشل عند التحميل.
param(
    [switch]$WhatIf,
    [switch]$Yes,
    [string]$ExeDir = ""
)

$ErrorActionPreference = "Continue"
$deleted = @()
$totalBytes = 0
$totalFiles = 0

function Get-SizeOf {
    param([string]$Path)
    $bytes = 0
    $count = 0
    if (Test-Path -LiteralPath $Path -PathType Container) {
        $items = Get-ChildItem -LiteralPath $Path -Recurse -Force -ErrorAction SilentlyContinue
        foreach ($i in $items) {
            if (-not $i.PSIsContainer) { $bytes += $i.Length; $count++ }
        }
    } elseif (Test-Path -LiteralPath $Path -PathType Leaf) {
        $f = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
        if ($f) { $bytes = $f.Length; $count = 1 }
    }
    return @{ Bytes = $bytes; Files = $count }
}

function Format-Size {
    param([long]$Bytes)
    if ($Bytes -ge 1GB) { return ("{0:N2} GB" -f ($Bytes / 1GB)) }
    if ($Bytes -ge 1MB) { return ("{0:N2} MB" -f ($Bytes / 1MB)) }
    if ($Bytes -ge 1KB) { return ("{0:N1} KB" -f ($Bytes / 1KB)) }
    return ("$Bytes B")
}

# ── ١) نجمع المسارات ──────────────────────────────────────────────────
$roots = New-Object System.Collections.Generic.List[string]

if ($ExeDir -and (Test-Path -LiteralPath $ExeDir)) {
    $roots.Add((Resolve-Path -LiteralPath $ExeDir).Path)
}

# العملية الشغالة دلوقتي، لو فيه
foreach ($p in (Get-Process -Name "Wakil" -ErrorAction SilentlyContinue)) {
    try {
        $dir = Split-Path -Parent $p.Path
        if ($dir -and -not $roots.Contains($dir)) { $roots.Add($dir) }
    } catch { }
}

# أماكن شائعة
$common = @(
    (Join-Path $env:USERPROFILE "Desktop\Wakil"),
    (Join-Path $env:USERPROFILE "Downloads\Wakil"),
    (Join-Path $env:USERPROFILE "Downloads"),
    (Join-Path $env:LOCALAPPDATA "Programs\Wakil"),
    (Join-Path $env:LOCALAPPDATA "Wakil"),
    (Join-Path $env:APPDATA "Wakil"),
    "C:\Wakil",
    "D:\Wakil"
)
foreach ($c in $common) {
    if ($c -and (Test-Path -LiteralPath $c)) {
        # مجلد فيه Wakil.exe مباشرة
        if (Test-Path -LiteralPath (Join-Path $c "Wakil.exe")) {
            if (-not $roots.Contains($c)) { $roots.Add($c) }
        }
        # أو مجلد جواه Wakil.exe في مستوى واحد تحت
        foreach ($sub in (Get-ChildItem -LiteralPath $c -Directory -ErrorAction SilentlyContinue)) {
            if (Test-Path -LiteralPath (Join-Path $sub.FullName "Wakil.exe")) {
                if (-not $roots.Contains($sub.FullName)) { $roots.Add($sub.FullName) }
            }
        }
    }
}

# ── ٢) نبني قايمة اللي هيتحذف ────────────────────────────────────────
$targets = New-Object System.Collections.Generic.List[object]

foreach ($root in $roots) {
    $targets.Add([pscustomobject]@{ Path = (Join-Path $root "Wakil.exe");  Kind = "البرنامج نفسه" })
    $targets.Add([pscustomobject]@{ Path = (Join-Path $root "data");       Kind = "قواعد البيانات (محادثات، ذاكرة، تقويم، موافقات)" })
    $targets.Add([pscustomobject]@{ Path = (Join-Path $root "logs");       Kind = "السجلات" })
    $targets.Add([pscustomobject]@{ Path = (Join-Path $root "workspace");  Kind = "ملفات العمل" })
    $targets.Add([pscustomobject]@{ Path = (Join-Path $root "engine");     Kind = "المحرك + الموديلات" })
    $targets.Add([pscustomobject]@{ Path = (Join-Path $root "skills");     Kind = "المهارات" })
    $targets.Add([pscustomobject]@{ Path = (Join-Path $root "config.toml"); Kind = "الإعدادات" })
    $targets.Add([pscustomobject]@{ Path = (Join-Path $root "voice");      Kind = "ملفات الصوت" })
}

# مسارات مشتركة في ويندوز
$targets.Add([pscustomobject]@{ Path = (Join-Path $env:TEMP "wakili-preimages"); Kind = "نسخ قبل التعديل (مؤقت)" })
$targets.Add([pscustomobject]@{ Path = (Join-Path $env:LOCALAPPDATA "Wakil");    Kind = "بيانات بديلة (LocalAppData)" })
$targets.Add([pscustomobject]@{ Path = (Join-Path $env:APPDATA "Wakil");         Kind = "بيانات بديلة (Roaming)" })
$targets.Add([pscustomobject]@{ Path = (Join-Path $env:LOCALAPPDATA "Wakili");   Kind = "بقايا الاسم القديم" })
$targets.Add([pscustomobject]@{ Path = (Join-Path $env:APPDATA "Wakili");        Kind = "بقايا الاسم القديم" })

# مجلدات فك الضغط المؤقتة بتاعة PyInstaller (بتفضل لو التطبيق اتقفل بقوة)
foreach ($mei in (Get-ChildItem -LiteralPath $env:TEMP -Directory -Filter "_MEI*" -ErrorAction SilentlyContinue)) {
    $targets.Add([pscustomobject]@{ Path = $mei.FullName; Kind = "فك ضغط مؤقت (PyInstaller)" })
}

# ── ٣) نعرض قبل أي مسح ───────────────────────────────────────────────
Write-Host ""
Write-Host "=== وكيلي: المسارات اللي هتتمسح ===" -ForegroundColor Cyan
Write-Host ""

$existing = @()
foreach ($t in $targets) {
    if (-not (Test-Path -LiteralPath $t.Path)) { continue }
    # حماية: أي مسار مش فيه "wakil" بيتخطى — ما عدا مجلدات فك الضغط المؤقت _MEI
    $isMei = ($t.Kind -like "*PyInstaller*") -and ($t.Path -match "_MEI")
    if (($t.Path -notmatch "wakil") -and (-not $isMei)) {
        Write-Host ("  [متخطى] " + $t.Path + "  (مش مسار وكيلي)") -ForegroundColor DarkYellow
        continue
    }
    $size = Get-SizeOf -Path $t.Path
    $existing += $t
    $totalBytes += $size.Bytes
    $totalFiles += $size.Files
    Write-Host ("  " + $t.Path)
    Write-Host ("      " + $t.Kind + " — " + (Format-Size $size.Bytes) + " — " + $size.Files + " ملف") -ForegroundColor DarkGray
}

Write-Host ""
if ($existing.Count -eq 0) {
    Write-Host "مفيش أي ملفات وكيلي على الجهاز. مفيش حاجة تتمسح." -ForegroundColor Green
    return
}

Write-Host ("الإجمالي: " + (Format-Size $totalBytes) + " في " + $totalFiles + " ملف، في " + $existing.Count + " مسار.") -ForegroundColor Yellow

if ($WhatIf) {
    Write-Host ""
    Write-Host "ده عرض بس (-WhatIf). مفيش حاجة اتمسحت." -ForegroundColor Yellow
    return
}

# ── ٤) تأكيد ─────────────────────────────────────────────────────────
if (-not $Yes) {
    Write-Host ""
    $answer = Read-Host "اكتب «امسح» عشان تأكد المسح، أو أي حاجة تانية للإلغاء"
    if ($answer -ne "امسح") {
        Write-Host "اتلغى. مفيش حاجة اتمسحت." -ForegroundColor Yellow
        return
    }
}

# ── ٥) نقفل البرنامج لو شغال ────────────────────────────────────────
$procs = Get-Process -Name "Wakil" -ErrorAction SilentlyContinue
if ($procs) {
    Write-Host ""
    Write-Host "بوقف وكيلي الأول..." -ForegroundColor Cyan
    foreach ($p in $procs) { try { $p.Kill(); $p.WaitForExit(5000) } catch { } }
    Start-Sleep -Seconds 2
}

# ── ٦) المسح ────────────────────────────────────────────────────────
Write-Host ""
Write-Host "=== بمسح ===" -ForegroundColor Cyan
$failed = @()
foreach ($t in $existing) {
    try {
        Remove-Item -LiteralPath $t.Path -Recurse -Force -ErrorAction Stop
        $deleted += $t.Path
        Write-Host ("  ✓ " + $t.Path) -ForegroundColor Green
    } catch {
        $failed += ($t.Path + " — " + $_.Exception.Message)
        Write-Host ("  ✗ " + $t.Path + " — " + $_.Exception.Message) -ForegroundColor Red
    }
}

Write-Host ""
Write-Host ("خلص: " + $deleted.Count + " مسار اتمسح، " + $failed.Count + " فشل.") -ForegroundColor Cyan
if ($failed.Count -gt 0) {
    Write-Host "اللي فشل (غالبًا ملف مفتوح — اقفل كل حاجة وارجع شغّل السكربت):" -ForegroundColor Yellow
    foreach ($f in $failed) { Write-Host ("  - " + $f) }
}
