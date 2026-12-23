<#
  clean-ollama.ps1 — يوقف أولاما ويمسح كل حاجة ليها علاقة بيها.

  الافتراضي: يعرض كل مسار وحجمه، ويستنى تأكيد قبل أي مسح.
  -WhatIf : عرض بس، ميمسحش حاجة.
  -Yes    : مسح بلا سؤال.

  الخطوات: يوقف العمليات، يشيل خدمة ويندوز لو موجودة، يمسح المجلدات،
  وينضّف مسار PATH، ويشيل اختصارات بدء التشغيل.
#>

param(
    [switch]$WhatIf,
    [switch]$Yes
)

$ErrorActionPreference = "Continue"

function Format-Size {
    param([long]$Bytes)
    if ($Bytes -ge 1GB) { return ("{0:N2} GB" -f ($Bytes / 1GB)) }
    if ($Bytes -ge 1MB) { return ("{0:N2} MB" -f ($Bytes / 1MB)) }
    if ($Bytes -ge 1KB) { return ("{0:N1} KB" -f ($Bytes / 1KB)) }
    return ("$Bytes B")
}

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

# ── ١) المسارات ────────────────────────────────────────────────────
$targets = New-Object System.Collections.Generic.List[object]

$candidates = @(
    @{ P = (Join-Path $env:LOCALAPPDATA "Programs\Ollama"); K = "برنامج أولاما" },
    @{ P = (Join-Path $env:USERPROFILE ".ollama");           K = "موديلات وإعدادات أولاما" },
    @{ P = (Join-Path $env:LOCALAPPDATA "Ollama");           K = "بيانات أولاما" },
    @{ P = (Join-Path $env:APPDATA "Ollama");                K = "بيانات أولاما (Roaming)" },
    @{ P = "C:\Program Files\Ollama";                        K = "تثبيت أولاما (Program Files)" },
    @{ P = "C:\Program Files (x86)\Ollama";                  K = "تثبيت أولاما (Program Files x86)" },
    @{ P = "D:\Wakil\engine";                                K = "محرك وكيلي (فيه ollama.exe)" },
    @{ P = "D:\Ollama";                                      K = "أولاما على D" },
    @{ P = (Join-Path $env:TEMP "ollama");                   K = "مؤقت أولاما" }
)

foreach ($c in $candidates) {
    if ($c.P -and (Test-Path -LiteralPath $c.P)) {
        $targets.Add([pscustomobject]@{ Path = $c.P; Kind = $c.K })
    }
}

# أي ollama.exe في مسار PATH
$pathDirs = ($env:Path -split ";") | Where-Object { $_ -and (Test-Path -LiteralPath $_ -ErrorAction SilentlyContinue) }
foreach ($d in $pathDirs) {
    $exe = Join-Path $d "ollama.exe"
    if (Test-Path -LiteralPath $exe) {
        $already = $false
        foreach ($t in $targets) { if ($exe.StartsWith($t.Path)) { $already = $true } }
        if (-not $already) {
            $targets.Add([pscustomobject]@{ Path = $exe; Kind = "ollama.exe في PATH" })
        }
    }
}

# اختصارات بدء التشغيل
$startupDirs = @(
    (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup"),
    (Join-Path $env:ProgramData "Microsoft\Windows\Start Menu\Programs\Startup")
)
foreach ($sd in $startupDirs) {
    if (Test-Path -LiteralPath $sd) {
        foreach ($lnk in (Get-ChildItem -LiteralPath $sd -Filter "*ollama*" -ErrorAction SilentlyContinue)) {
            $targets.Add([pscustomobject]@{ Path = $lnk.FullName; Kind = "اختصار بدء تشغيل" })
        }
    }
}

# ── ٢) العرض ───────────────────────────────────────────────────────
Write-Host ""
Write-Host "=== أولاما: اللي هيتوقف ويتشال ===" -ForegroundColor Cyan
Write-Host ""

$procs = Get-Process -Name "ollama","ollama_llama_server","llama-server","llama" -ErrorAction SilentlyContinue
if ($procs) {
    Write-Host "  عمليات شغالة:" -ForegroundColor Yellow
    foreach ($p in $procs) { Write-Host ("      " + $p.ProcessName + "  (PID " + $p.Id + ")") -ForegroundColor DarkGray }
} else {
    Write-Host "  مفيش عمليات أولاما شغالة." -ForegroundColor DarkGray
}

$svc = Get-Service -Name "Ollama" -ErrorAction SilentlyContinue
if ($svc) {
    Write-Host ("  خدمة ويندوز: Ollama — الحالة " + $svc.Status) -ForegroundColor Yellow
}

Write-Host ""

$existing = @()
$totalBytes = 0
$totalFiles = 0
foreach ($t in $targets) {
    # حماية: المسار لازم يكون فيه ollama، أو يكون مجلد محرك وكيلي بالظبط
    $isWakilEngine = ($t.Path -eq "D:\Wakil\engine")
    if (($t.Path -notmatch "ollama") -and (-not $isWakilEngine)) {
        Write-Host ("  [متخطى] " + $t.Path + "  (مش مسار أولاما)") -ForegroundColor DarkYellow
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
if ($existing.Count -eq 0 -and -not $procs -and -not $svc) {
    Write-Host "مفيش أي حاجة لأولاما على الجهاز." -ForegroundColor Green
    return
}

Write-Host ("الإجمالي: " + (Format-Size $totalBytes) + " في " + $totalFiles + " ملف، في " + $existing.Count + " مسار.") -ForegroundColor Yellow

if ($WhatIf) {
    Write-Host ""
    Write-Host "ده عرض بس (-WhatIf). مفيش حاجة اتمسحت." -ForegroundColor Yellow
    return
}

if (-not $Yes) {
    Write-Host ""
    $answer = Read-Host "اكتب كلمة مسح عشان تأكد، أو أي حاجة تانية للإلغاء"
    if ($answer -ne "مسح" -and $answer -ne "امسح") {
        Write-Host "اتلغى. مفيش حاجة اتمسحت." -ForegroundColor Yellow
        return
    }
}

# ── ٣) وقف العمليات ────────────────────────────────────────────────
Write-Host ""
Write-Host "=== بوقف العمليات ===" -ForegroundColor Cyan
foreach ($name in @("ollama","ollama_llama_server","llama-server","llama")) {
    $plist = Get-Process -Name $name -ErrorAction SilentlyContinue
    foreach ($p in $plist) {
        try {
            $p.Kill()
            $p.WaitForExit(5000) | Out-Null
            Write-Host ("  ✓ وقفت " + $name + " (PID " + $p.Id + ")") -ForegroundColor Green
        } catch {
            Write-Host ("  ✗ " + $name + " — " + $_.Exception.Message) -ForegroundColor Red
        }
    }
}
Start-Sleep -Seconds 2

# ── ٤) خدمة ويندوز ────────────────────────────────────────────────
if ($svc) {
    Write-Host ""
    Write-Host "=== بشيل خدمة أولاما ===" -ForegroundColor Cyan
    try {
        Stop-Service -Name "Ollama" -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 1
    } catch { }
    $sc = Join-Path $env:SystemRoot "System32\sc.exe"
    if (Test-Path -LiteralPath $sc) {
        & $sc stop Ollama | Out-Null
        & $sc delete Ollama | Out-Null
        Write-Host "  ✓ الخدمة اتشالت" -ForegroundColor Green
    }
}

# ── ٥) المسح ──────────────────────────────────────────────────────
Write-Host ""
Write-Host "=== بمسح ===" -ForegroundColor Cyan
$failed = @()
$deleted = @()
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

# ── ٦) تنضيف PATH ─────────────────────────────────────────────────
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($userPath -and ($userPath -match "ollama")) {
    $newPath = (($userPath -split ";") | Where-Object { $_ -and ($_ -notmatch "ollama") }) -join ";"
    [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
    Write-Host ""
    Write-Host "  ✓ اتشال مسار أولاما من PATH بتاع المستخدم" -ForegroundColor Green
}

Write-Host ""
Write-Host ("خلص: " + $deleted.Count + " مسار اتمسح، " + $failed.Count + " فشل.") -ForegroundColor Cyan
if ($failed.Count -gt 0) {
    Write-Host "اللي فشل (غالبًا ملف مفتوح — اقفل كل حاجة وارجع شغّل السكربت):" -ForegroundColor Yellow
    foreach ($f in $failed) { Write-Host ("  - " + $f) }
    Write-Host ""
    Write-Host "لو لسه: افتح Task Manager واقفل أي عملية اسمها ollama، وبعدين شغّل السكربت تاني." -ForegroundColor Yellow
}
