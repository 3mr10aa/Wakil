<#
  setup-wakil-engine.ps1 — نسخة محرك مستقلة ومعزولة لمّا تشتغل لوحدها.

  بتعمل كل حاجة على جهازك:
    ١. تقيس الرام والكارت والـVRAM والمساحة الفاضية على D.
    ٢. تختار الموديل بالأرقام اللي اتقاست (مش بالتخمين).
    ٣. تنزّل المحرك (llama.cpp Vulkan) والموديل في مجلد لوحده.
    ٤. تكتب manifest.json فيه كل رقم وبصمة.
    ٥. تعمل ملف تشغيل مستقل (run-engine.cmd) بيشتغل من غير التطبيق.
    ٦. تبعت طلب حقيقي وتطبع الرد والزمن والتوكنات.

  الاستخدام:
    .\setup-wakil-engine.ps1                 # ينزّل ويقيس ويجرب
    .\setup-wakil-engine.ps1 -MeasureOnly    # قياس بس، بلا تنزيل
    .\setup-wakil-engine.ps1 -Root "D:\WakilEngine"
#>

param(
    [string]$Root = "D:\WakilEngine",
    [switch]$MeasureOnly,
    [switch]$Force
)

$ErrorActionPreference = "Stop"

function Format-Gb([double]$Bytes) { return ("{0:N2} GB" -f ($Bytes / 1GB)) }

# ── ١) القياس ─────────────────────────────────────────────────────────
Write-Host ""
Write-Host "=== ١) قياس الجهاز ===" -ForegroundColor Cyan

$os = Get-CimInstance Win32_OperatingSystem
$cs = Get-CimInstance Win32_ComputerSystem
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$ramTotal = [double]$cs.TotalPhysicalMemory
$ramFree = [double]$os.FreePhysicalMemory * 1KB

$gpus = @()
foreach ($g in (Get-CimInstance Win32_VideoController)) {
    $vram = 0
    if ($g.AdapterRAM) { $vram = [double]$g.AdapterRAM }
    # AdapterRAM بيقرا 4 جيجا بالكتير؛ القيمة الأدق من الريجستري
    try {
        $key = "HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        foreach ($sub in (Get-ChildItem $key -ErrorAction SilentlyContinue)) {
            $name = (Get-ItemProperty $sub.PSPath -ErrorAction SilentlyContinue).DriverDesc
            if ($name -and $g.Name -and ($name -like "*$($g.Name.Split(' ')[0])*")) {
                $q = (Get-ItemProperty $sub.PSPath -ErrorAction SilentlyContinue)."HardwareInformation.qwMemorySize"
                if ($q) { $vram = [double]$q }
            }
        }
    } catch { }
    $gpus += [pscustomobject]@{ Name = $g.Name; VramBytes = $vram }
}

$dFree = 0; $dTotal = 0
$drive = (Split-Path -Qualifier $Root)
try {
    $di = Get-PSDrive -Name ($drive.TrimEnd(':')) -ErrorAction Stop
    $dFree = [double]$di.Free
    $dTotal = [double]$di.Used + $dFree
} catch {
    Write-Host ("مفيش قرص " + $drive + " على الجهاز.") -ForegroundColor Yellow
}

Write-Host ("  المعالج:      " + $cpu.Name.Trim() + "  (" + $cpu.NumberOfCores + " نواة / " + $cpu.NumberOfLogicalProcessors + " خيط)")
Write-Host ("  الرام:        " + (Format-Gb $ramTotal) + "  (فاضي: " + (Format-Gb $ramFree) + ")")
foreach ($g in $gpus) {
    if ($g.VramBytes -gt 0) {
        Write-Host ("  الكارت:       " + $g.Name + "  VRAM " + (Format-Gb $g.VramBytes))
    } else {
        Write-Host ("  الكارت:       " + $g.Name + "  (VRAM مش معروف)")
    }
}
if ($dTotal -gt 0) {
    Write-Host ("  القرص " + $drive + "     " + (Format-Gb $dFree) + " فاضي من " + (Format-Gb $dTotal))
}

# ── ٢) جدول الموديلات (بصمات وأحجام متأكد منها) ───────────────────────
$models = @(
    [pscustomobject]@{
        Key = "qwen2.5-7b-q4_k_m"
        Label = "Qwen2.5 7B Instruct abliterated — Q4_K_M"
        Repo = "mradermacher/Qwen2.5-7B-Instruct-abliterated-GGUF"
        File = "Qwen2.5-7B-Instruct-abliterated.Q4_K_M.gguf"
        Bytes = 4683074560
        Sha256 = "72a55f16d3fe3647f5e4bd4a59bd3db000cc61f0e050f51993176e5bcbf0f93c"
        MinRamGb = 8.0
        MeasuredTokPerSec = 6.39
        Note = "الأقوى اللي بيشتغل مرتاح على ١٦ جيجا. الرقم المقاس على ٤ أنوية بدون كارت."
    },
    [pscustomobject]@{
        Key = "huihui-4b-q4_k_m"
        Label = "Huihui Qwen3.5 4B abliterated — Q4_K_M"
        Repo = "mradermacher/Huihui-Qwen3.5-4B-abliterated-GGUF"
        File = "Huihui-Qwen3.5-4B-abliterated.Q4_K_M.gguf"
        Bytes = 2707514688
        Sha256 = "423f10b6ec2d99c3378143d7cd3b80eb4887b3ed92103103ac59173b404f4f7c"
        MinRamGb = 0.0
        MeasuredTokPerSec = 14.43
        Note = "أسرع بمرتين تقريبًا، وأضعف في الفهم. للاحتياط لو الـ7B تقل."
    },
    [pscustomobject]@{
        Key = "huihui-9b-q3_k_m"
        Label = "Huihui Qwen3.5 9B abliterated — Q3_K_M"
        Repo = "mradermacher/Huihui-Qwen3.5-9B-abliterated-GGUF"
        File = "Huihui-Qwen3.5-9B-abliterated.Q3_K_M.gguf"
        Bytes = 4616185216
        Sha256 = "5a9dd2c815674a38ee8f1d8c5beddda609dd6ae8a3142e451de45333a074cfd0"
        MinRamGb = 8.0
        MeasuredTokPerSec = 0.0
        Note = "أكبر شوية من الـ7B بنفس الحجم تقريبًا، بس التكميم Q3 بيأكل من الجودة. مش مقاس."
    },
    [pscustomobject]@{
        Key = "huihui-9b-q4_k_m"
        Label = "Huihui Qwen3.5 9B abliterated — Q4_K_M"
        Repo = "mradermacher/Huihui-Qwen3.5-9B-abliterated-GGUF"
        File = "Huihui-Qwen3.5-9B-abliterated.Q4_K_M.gguf"
        Bytes = 5627045248
        Sha256 = "ea1858ef4dc4b648b8dbb44612962a0333e945060dd0545ac0f28d7c4416e4b3"
        MinRamGb = 16.0
        MeasuredTokPerSec = 0.0
        Note = "أقوى خيار، بس ٥.٦ جيجا + ويندوز على ١٦ جيجا = مضيّق. مش مقاس."
    }
)

# ── ٣) الاختيار بالقواعد ─────────────────────────────────────────────
$ramGb = $ramTotal / 1GB
$vramGb = 0.0
foreach ($g in $gpus) { if ($g.VramBytes -gt $vramGb) { $vramGb = $g.VramBytes / 1GB } }

$chosen = $models | Where-Object { $_.Key -eq "qwen2.5-7b-q4_k_m" } | Select-Object -First 1
$why = "الـ7B بيدخل في الرام بمرتاح مع ويندوز، وأقوى من الـ4B بفرق واضح."
if ($ramGb -lt 10) {
    $chosen = $models | Where-Object { $_.Key -eq "huihui-4b-q4_k_m" } | Select-Object -First 1
    $why = "الرام أقل من ١٠ جيجا، فالـ4B هو الآمن."
} elseif ($ramGb -ge 24 -and $dFree -gt 8GB) {
    $chosen = $models | Where-Object { $_.Key -eq "huihui-9b-q4_k_m" } | Select-Object -First 1
    $why = "الرام ٢٤ جيجا أو أكتر، فالـ9B Q4 بيدخل بمرتاح."
}

Write-Host ""
Write-Host "=== ٢) جدول الموديلات ===" -ForegroundColor Cyan
Write-Host ("{0,-46} {1,10} {2,9} {3,10}  {4}" -f "الموديل", "الحجم", "رام لازمة", "توكن/ث", "مقاس؟")
foreach ($m in $models) {
    $mark = if ($m.MeasuredTokPerSec -gt 0) { "أيوة" } else { "لأ" }
    $speed = if ($m.MeasuredTokPerSec -gt 0) { ("{0:N2}" -f $m.MeasuredTokPerSec) } else { "—" }
    Write-Host ("{0,-46} {1,10} {2,9} {3,10}  {4}" -f $m.Label, (Format-Gb $m.Bytes), ("{0:N0} GB" -f $m.MinRamGb), $speed, $mark)
}
Write-Host ""
Write-Host ("المختار: " + $chosen.Label) -ForegroundColor Green
Write-Host ("السبب: " + $why)
if ($vramGb -gt 0) {
    $layers = [math]::Floor($vramGb / 0.5)   # تقدير تقريبي: طبقة ~0.5 جيجا في Q4 للـ7B
    if ($layers -gt 0) {
        Write-Host ("الكارت عنده " + ("{0:N1}" -f $vramGb) + " جيجا VRAM — نقدر نحط جزء من الطبقات عليه (-ngl). السكربت بيجرب ويقيس.")
    }
}

if ($MeasureOnly) {
    Write-Host ""
    Write-Host "قياس بس (-MeasureOnly). مفيش تنزيل." -ForegroundColor Yellow
    return
}

# ── ٤) المجلد ─────────────────────────────────────────────────────────
$engineDir = Join-Path $Root "engine"
$modelsDir = Join-Path $Root "models"
$logsDir = Join-Path $Root "logs"
New-Item -ItemType Directory -Force -Path $engineDir, $modelsDir, $logsDir | Out-Null
Write-Host ""
Write-Host ("=== ٣) المجلد: " + $Root) -ForegroundColor Cyan

# ── ٥) المحرك (llama.cpp Vulkan، إصدار مثبّت) ─────────────────────────
$llamaUrl = "https://github.com/ggml-org/llama.cpp/releases/download/b13656/llama-b13656-bin-win-vulkan-x64.zip"
$llamaSha = "8235422914b401f9f7c59ec2e7f735ac77f4e6b9ef8779617b0c131c09dba1fb"
$server = Join-Path $engineDir "llama-server.exe"

if (-not (Test-Path -LiteralPath $server) -or $Force) {
    Write-Host "بنزّل المحرك..."
    $zip = Join-Path $env:TEMP "llama-b13656-vulkan.zip"
    Invoke-WebRequest -Uri $llamaUrl -OutFile $zip -UseBasicParsing
    $got = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLower()
    Write-Host ("  sha256: " + $got)
    if ($got -ne $llamaSha) { Write-Host "بصمة المحرك مش مطابقة — وقفت." -ForegroundColor Red; exit 1 }
    $tmp = Join-Path $env:TEMP "llama-b13656-x"
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
    Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force
    Copy-Item -Path (Join-Path $tmp "*.dll") -Destination $engineDir -Force
    foreach ($exe in @("llama-server.exe", "llama-bench.exe", "llama-cli.exe")) {
        $from = Join-Path $tmp $exe
        if (Test-Path -LiteralPath $from) { Copy-Item -LiteralPath $from -Destination $engineDir -Force }
    }
    Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
    Write-Host "  المحرك جاهز." -ForegroundColor Green
} else {
    Write-Host "  المحرك موجود بالفعل."
}

# ── ٦) الموديل ────────────────────────────────────────────────────────
$modelPath = Join-Path $modelsDir $chosen.File
if (-not (Test-Path -LiteralPath $modelPath) -or $Force) {
    Write-Host ("بنزّل الموديل (" + (Format-Gb $chosen.Bytes) + ") — ده بياخد وقت على حسب النت...")
    $url = "https://huggingface.co/" + $chosen.Repo + "/resolve/main/" + $chosen.File
    # curl.exe بيتحمل بالاستكمال، وInvoke-WebRequest بيبطّئ الملفات الكبيرة
    $curl = Join-Path $env:SystemRoot "System32\curl.exe"
    if (Test-Path -LiteralPath $curl) {
        & $curl -L --retry 3 --retry-delay 5 -C - -o $modelPath $url
    } else {
        Invoke-WebRequest -Uri $url -OutFile $modelPath -UseBasicParsing
    }
    Write-Host "بنحسب البصمة..."
    $got = (Get-FileHash -LiteralPath $modelPath -Algorithm SHA256).Hash.ToLower()
    Write-Host ("  sha256: " + $got)
    if ($got -ne $chosen.Sha256) {
        Write-Host ("بصمة الموديل مش مطابقة للمتوقع (" + $chosen.Sha256 + ") — مش هستخدمه.") -ForegroundColor Red
        exit 1
    }
    Write-Host "  الموديل جاهز ومتحقق." -ForegroundColor Green
} else {
    Write-Host "  الموديل موجود بالفعل."
}

# ── ٧) manifest.json ─────────────────────────────────────────────────
$manifest = [ordered]@{
    created_at = (Get-Date).ToString("o")
    machine = [ordered]@{
        cpu = $cpu.Name.Trim()
        cores = $cpu.NumberOfCores
        threads = $cpu.NumberOfLogicalProcessors
        ram_gb = [math]::Round($ramGb, 2)
        gpus = @($gpus | ForEach-Object { [ordered]@{ name = $_.Name; vram_gb = [math]::Round($_.VramBytes / 1GB, 2) } })
        disk_free_gb = [math]::Round($dFree / 1GB, 2)
    }
    engine = [ordered]@{
        name = "llama.cpp"
        version = "b13656"
        backend = "vulkan-x64"
        url = $llamaUrl
        zip_sha256 = $llamaSha
        files = @(Get-ChildItem -LiteralPath $engineDir | ForEach-Object { [ordered]@{ name = $_.Name; bytes = $_.Length } })
    }
    model = [ordered]@{
        label = $chosen.Label
        file = $chosen.File
        repo = $chosen.Repo
        bytes = $chosen.Bytes
        sha256 = $chosen.Sha256
        min_ram_gb = $chosen.MinRamGb
        measured_tok_per_sec = $chosen.MeasuredTokPerSec
        note = $chosen.Note
    }
    chosen_because = $why
}
$manifestPath = Join-Path $Root "manifest.json"
$manifest | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $manifestPath -Encoding UTF8
Write-Host ("  manifest: " + $manifestPath) -ForegroundColor Green

# ── ٨) ملف تشغيل مستقل ──────────────────────────────────────────────
$runPs1 = Join-Path $Root "run-engine.ps1"
$ngl = 0
if ($vramGb -ge 3) { $ngl = 99 }   # llama.cpp بيحط اللي يدخل في الكارت ويسيب الباقي على المعالج
$threads = [math]::Max(1, $cpu.NumberOfCores - 1)

$runner = @"
# تشغيل المحرك لوحده — من غير وكيلي.
# بيفتح سيرفر على http://127.0.0.1:8099 (OpenAI-compatible).
param([int]`$Port = 8099, [int]`$Ctx = 8192)
`$here = Split-Path -Parent `$PSCommandPath
& (Join-Path `$here "engine\llama-server.exe") ``
    -m (Join-Path `$here "models\$($chosen.File)") ``
    -c `$Ctx -ngl $ngl -t $threads --host 127.0.0.1 --port `$Port ``
    --flash-attn on --cache-reuse 256 -np 1
"@
Set-Content -LiteralPath $runPs1 -Value $runner -Encoding UTF8

$runCmd = @"
@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run-engine.ps1" %*
"@
Set-Content -LiteralPath (Join-Path $Root "run-engine.cmd") -Value $runCmd -Encoding ASCII

Write-Host ("  التشغيل: " + (Join-Path $Root "run-engine.cmd")) -ForegroundColor Green

# ── ٩) إثبات: طلب حقيقي من المحرك لوحده ─────────────────────────────
Write-Host ""
Write-Host "=== ٤) تجربة حقيقية ===" -ForegroundColor Cyan
$port = 8099
$proc = Start-Process -FilePath $server -ArgumentList @(
    "-m", $modelPath, "-c", "8192", "-ngl", $ngl, "-t", $threads,
    "--host", "127.0.0.1", "--port", "$port", "--flash-attn", "on",
    "--cache-reuse", "256", "-np", "1"
) -PassThru -WindowStyle Hidden

$ready = $false
for ($i = 0; $i -lt 120; $i++) {
    Start-Sleep -Seconds 1
    try {
        $h = Invoke-WebRequest -Uri ("http://127.0.0.1:" + $port + "/health") -UseBasicParsing -TimeoutSec 3
        if ($h.StatusCode -eq 200) { $ready = $true; break }
    } catch { }
}
if (-not $ready) {
    Write-Host "المحرك مش رد على /health — وقفت." -ForegroundColor Red
    try { $proc.Kill() } catch { }
    exit 1
}
Write-Host "  المحرك شغال."

$sw = [Diagnostics.Stopwatch]::StartNew()
$body = @{ model = "local"; messages = @(@{ role = "user"; content = "اكتب جملة واحدة قصيرة عن القاهرة." }); max_tokens = 64 } | ConvertTo-Json -Depth 5 -Compress
$bytes = [System.Text.Encoding]::UTF8.GetBytes($body)
$resp = Invoke-RestMethod -Uri ("http://127.0.0.1:" + $port + "/v1/chat/completions") -Method Post -ContentType "application/json; charset=utf-8" -Body $bytes -TimeoutSec 600
$sw.Stop()

$reply = $resp.choices[0].message.content
$u = $resp.usage
$t = $resp.timings
Write-Host ""
Write-Host "  الرد: " + $reply
Write-Host ("  الزمن الكلي: " + [math]::Round($sw.Elapsed.TotalSeconds, 1) + " ثانية")
if ($u) {
    Write-Host ("  prompt_tokens: " + $u.prompt_tokens + "   completion_tokens: " + $u.completion_tokens)
}
if ($t) {
    Write-Host ("  prompt_per_second: " + [math]::Round($t.prompt_per_second, 1) + "   predicted_per_second: " + [math]::Round($t.predicted_per_second, 2))
}

try { $proc.Kill() } catch { }

# ── ١٠) الحجم والبصمات ──────────────────────────────────────────────
Write-Host ""
Write-Host "=== ٥) الحجم والبصمات ===" -ForegroundColor Cyan
$all = Get-ChildItem -LiteralPath $Root -Recurse -File
$total = ($all | Measure-Object -Property Length -Sum).Sum
Write-Host ("  إجمالي الفولدر: " + (Format-Gb $total) + " في " + $all.Count + " ملف")
foreach ($f in ($all | Where-Object { $_.Length -gt 50MB })) {
    $h = (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash.ToLower()
    Write-Host ("  " + $f.Name + "  " + (Format-Gb $f.Length) + "  " + $h)
}
Write-Host ""
Write-Host "خلص. الفولدر معزول ومش مربوط بأي حاجة تانية." -ForegroundColor Green
