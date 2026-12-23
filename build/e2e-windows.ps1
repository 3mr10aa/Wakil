#Requires -Version 5.1
<#
  التشغيل الحقيقي على ويندوز: البرنامج يفتح، ينزّل الموديل من جوه نفسه،
  المحرك يقوم، ورسالة تتبعت ويرد عليها — كله بأرقام مقاسة.

  مفيش mock ومفيش "الكود موجود": كل خطوة بتتنفّذ على الـEXE المبني فعلًا، في
  مجلد نضيف مفيش فيه أي إعداد قديم.

  الأمر:
    powershell -NoProfile -ExecutionPolicy Bypass -File .\build\e2e-windows.ps1
#>
[CmdletBinding()]
param(
    [string]$ModelKey = 'qwen2.5-7b-instruct-abliterated-q4_k_m',
    [int]$DownloadMinutes = 35,
    [int]$ChatTimeoutSec = 900
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$Root = Split-Path -Parent $PSScriptRoot
$Dist = Join-Path $Root 'dist'
$Exe = Join-Path $Dist 'Wakil.exe'
$Base = 'http://127.0.0.1:8765'
$PairFile = Join-Path $Dist 'logs\pair.txt'

function Stop-App {
    Get-Process -Name 'Wakil' -ErrorAction SilentlyContinue | ForEach-Object {
        try { $_.Kill() } catch { }
    }
    Start-Sleep -Seconds 2
}

function Wait-Http([int]$Seconds = 120) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 2
        try {
            $r = Invoke-WebRequest -Uri "$Base/" -UseBasicParsing -TimeoutSec 5
            if ($r.StatusCode -eq 200) { return $true }
        } catch { }
    }
    return $false
}

Write-Host '=== E2E: فتح → تنزيل → محرك → رد ===' -ForegroundColor Cyan
if (-not (Test-Path -LiteralPath $Exe)) { Write-Host 'E2E FAILED: مفيش Wakil.exe'; exit 1 }

# ── ١) فتح بالضغط المزدوج، بلا أي وسائط، في مجلد نضيف ────────────────────
$models = Join-Path $Dist 'engine\models'
if (Test-Path -LiteralPath $models) { Remove-Item -LiteralPath $models -Recurse -Force }
$dataDir = Join-Path $Dist 'data'
if (Test-Path -LiteralPath $dataDir) { Remove-Item -LiteralPath $dataDir -Recurse -Force }
Remove-Item -LiteralPath $PairFile -Force -ErrorAction SilentlyContinue
Stop-App

$sw = [Diagnostics.Stopwatch]::StartNew()
$p = Start-Process -FilePath $Exe -PassThru -WorkingDirectory $Dist
$up = Wait-Http 150
$sw.Stop()
Write-Host ("step1_double_click_http200: " + $up + "  seconds: " + [math]::Round($sw.Elapsed.TotalSeconds, 1))
if (-not $up) {
    Write-Host 'E2E FAILED: البرنامج ما فتحش (مفيش رد HTTP)'
    $log = Join-Path $Dist 'logs\app.log'
    if (Test-Path -LiteralPath $log) { Get-Content -LiteralPath $log -Tail 30 }
    exit 1
}
Stop-App

# ── ٢) كود الاقتران من --pair، والاقتران نفسه ────────────────────────────
$p = Start-Process -FilePath $Exe -ArgumentList '--pair' -PassThru -WorkingDirectory $Dist
$deadline = (Get-Date).AddSeconds(150)
while ((Get-Date) -lt $deadline -and -not (Test-Path -LiteralPath $PairFile)) { Start-Sleep -Seconds 3 }
if (-not (Test-Path -LiteralPath $PairFile)) {
    Write-Host 'E2E FAILED: logs\pair.txt مش اتكتب'
    Get-Content -LiteralPath (Join-Path $Dist 'logs\app.log') -Tail 30
    exit 1
}
$code = (Get-Content -LiteralPath $PairFile)[0].Trim()
Write-Host ("step2_pair_code_digits: " + $code.Length)

$session = $null
$pair = Invoke-RestMethod -Uri "$Base/api/pair" -Method Post `
    -ContentType 'application/json' `
    -Body (@{ code = $code; web = $true; name = 'ci-e2e' } | ConvertTo-Json) `
    -SessionVariable session -TimeoutSec 30
Write-Host ("step2_pair_ok: " + $pair.ok + " role: " + $pair.role)
if (-not $pair.ok) { Write-Host 'E2E FAILED: الاقتران رفض'; exit 1 }

# ── ٣) تنزيل الموديل من جوه البرنامج ─────────────────────────────────────
$start = Invoke-RestMethod -Uri "$Base/api/engine/model/download" -Method Post `
    -ContentType 'application/json' `
    -Body (@{ key = $ModelKey } | ConvertTo-Json) -WebSession $session -TimeoutSec 60
Write-Host ("step3_download_started: " + $start.ok + " key: " + $start.progress.key)

$t0 = Get-Date
$lastPct = -1
$final = $null
while (((Get-Date) - $t0).TotalMinutes -lt $DownloadMinutes) {
    Start-Sleep -Seconds 15
    $st = (Invoke-RestMethod -Uri "$Base/api/engine/model/progress" -WebSession $session -TimeoutSec 30).progress
    $pct = if ($st.total -gt 0) { [int](100 * $st.done / $st.total) } else { 0 }
    if ($pct -ne $lastPct -and ($pct % 5 -eq 0)) {
        Write-Host ("  download: " + $pct + "% (" + $st.done + " / " + $st.total + ") " + $st.text)
        $lastPct = $pct
    }
    if ($st.state -eq 'done') { $final = $st; break }
    if ($st.state -eq 'error') { $final = $st; break }
}
$dlSeconds = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
if ($null -eq $final) { Write-Host 'E2E FAILED: التنزيل ما خلصش في الوقت'; exit 1 }
Write-Host ("step3_download_state: " + $final.state + "  seconds: " + $dlSeconds)
Write-Host ("step3_download_path: " + $final.path)
if ($final.state -ne 'done') { Write-Host ("step3_error: " + $final.error); Write-Host 'E2E FAILED: التنزيل فشل'; exit 1 }

$gguf = Get-ChildItem -LiteralPath $models -Filter *.gguf -ErrorAction SilentlyContinue |
        Select-Object -First 1
if (-not $gguf) { Write-Host 'E2E FAILED: مفيش ملف gguf بعد التنزيل'; exit 1 }
Write-Host ("step3_file_bytes: " + $gguf.Length + "  name: " + $gguf.Name)

# ── ٣ب) الموديل الأصغر كمان: للمقارنة في القياس (3B/4B مقابل 7B) ─────────
$smallKey = 'huihui-qwen3.5-4b-abliterated-q4_k_m'
try {
    Invoke-RestMethod -Uri "$Base/api/engine/model/download" -Method Post `
        -ContentType 'application/json' -Body (@{ key = $smallKey } | ConvertTo-Json) `
        -WebSession $session -TimeoutSec 60 | Out-Null
    $t1 = Get-Date
    while (((Get-Date) - $t1).TotalMinutes -lt $DownloadMinutes) {
        Start-Sleep -Seconds 15
        $s2 = (Invoke-RestMethod -Uri "$Base/api/engine/model/progress" -WebSession $session -TimeoutSec 30).progress
        if ($s2.state -eq 'done') {
            Write-Host ("step3b_small_model: done  seconds: " + [math]::Round(((Get-Date) - $t1).TotalSeconds, 1))
            break
        }
        if ($s2.state -eq 'error') { Write-Host ("step3b_small_model_error: " + $s2.error); break }
    }
} catch { Write-Host ("step3b_small_model_skipped: " + $_.Exception.Message) }

# ── ٤) رسالة واحدة ورد، بزمن حقيقي (أول رسالة بتشغّل المحرك) ─────────────
function Ask([string]$text) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    # UTF-8 صريح: Invoke-RestMethod في PowerShell 5.1 بيبعت الـbody بترميز
    # Latin-1، فالنص العربي كان يوصل للموديل «؟؟؟؟» والرد يبقى بلا معنى.
    $json = @{ message = $text } | ConvertTo-Json -Compress
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
    $r = Invoke-RestMethod -Uri "$Base/api/chat" -Method Post `
        -ContentType 'application/json; charset=utf-8' `
        -Body $bytes -WebSession $session -TimeoutSec $ChatTimeoutSec
    $sw.Stop()
    return @{ reply = $r.reply; seconds = [math]::Round($sw.Elapsed.TotalSeconds, 1); raw = $r }
}

# رسالة تحية عادية: لازم ترد كلام، ومن غير أي نداء أداة.
$cold = Ask 'مرحبا'
Write-Host ("step4_cold_raw: " + (($cold.raw | ConvertTo-Json -Depth 4 -Compress) -replace "`n", ' '))
Write-Host ("step4_cold_reply: " + $cold.reply)
Write-Host ("step4_cold_seconds: " + $cold.seconds)
Write-Host ("step4_cold_provider: " + $cold.raw.provider)
Write-Host ("step4_cold_route: " + ($cold.raw.route | ConvertTo-Json -Compress))
$toolCalls = @($cold.raw.trace).Count
Write-Host ("step4_tool_calls: " + $toolCalls)
Write-Host ("step4_no_tools_on_greeting: " + ($toolCalls -eq 0))
$warm = Ask 'اكتب كلمة واحدة بس: تمام'
Write-Host ("step4_warm_reply: " + $warm.reply)
Write-Host ("step4_warm_seconds: " + $warm.seconds)
Write-Host ("step4_warm_provider: " + $warm.raw.provider)

# إثبات الكاش: نفس الرسالة بالحرف تاني. مقياس الكاش هو prompt_ms (معالجة
# البادئة) مش الزمن الكلي — الزمن الكلي بيحكمه طول الرد وتوليد التوكنات.
$again = Ask 'مرحبا'
$coldPrompt = $cold.raw.timings.prompt_ms
$againPrompt = $again.raw.timings.prompt_ms
Write-Host ("step4b_repeat_reply: " + $again.reply)
Write-Host ("step4b_repeat_seconds: " + $again.seconds)
Write-Host ("step4b_cold_prompt_ms: " + $coldPrompt)
Write-Host ("step4b_repeat_prompt_ms: " + $againPrompt)
if ($coldPrompt -and $againPrompt -and $coldPrompt -gt 0) {
    $ratio = [math]::Round(($againPrompt / $coldPrompt), 3)
    Write-Host ("step4b_cache_ratio: " + $ratio)
    Write-Host ("step4b_cache_works: " + ($ratio -lt 0.6))
} else {
    Write-Host "step4b_cache_ratio: unknown"
    Write-Host "step4b_cache_works: unknown"
}
Write-Host ("step4_usage: " + ($cold.raw.usage | ConvertTo-Json -Compress))

# ── ٥) ٢٠ طلب متتالي: صفر ردود فاضية، ومع كل طلب finish_reason وطول الرد ──
$empty = 0
for ($i = 1; $i -le 20; $i++) {
    $r = Ask ("قول كلمة واحدة بس رقم " + $i)
    $len = 0
    if ($r.reply) { $len = $r.reply.Trim().Length }
    $fallback = ($r.reply -like '*رد فاضي*')
    Write-Host ("step5_req_" + $i + ": finish=" + $r.raw.finish_reason + " len=" + $len + " secs=" + $r.seconds + " fallback=" + $fallback)
    if ($len -eq 0 -or $fallback) { $empty++ }
}
Write-Host ("step5_empty_count: " + $empty)
Write-Host ("step5_ok: " + ($empty -eq 0))
if ($empty -ne 0) { Write-Host "step5 FAILED: empty replies in 20 requests"; exit 1 }

# سجل المحرك: بيقول أي درجة توزيع فشلت وليه — من غير تخمين.
Get-ChildItem -LiteralPath (Join-Path $Dist 'logs') -Filter 'engine*.log' -ErrorAction SilentlyContinue |
    Select-Object -First 1 | ForEach-Object {
        Write-Host '--- engine log (last 40 lines) ---'
        Get-Content -LiteralPath $_.FullName -Tail 40
    }
$appLogPath = Join-Path $Dist 'logs\app.log'
if (Test-Path -LiteralPath $appLogPath) {
    Write-Host '--- app.log (last 20 lines) ---'
    Get-Content -LiteralPath $appLogPath -Tail 20
}

$engineAlive = $false
try {
    $kids = @(Get-CimInstance Win32_Process -Filter "Name = 'llama-server.exe'")
    $engineAlive = $kids.Count -gt 0
    Write-Host ("step4_llama_server_processes: " + $kids.Count)
} catch { }

# الرد لازم يكون رد فعلًا، مش رسالة فشل. الرسايل دي كلها اتشافت فعلًا
# قبل كده (المحرك مش شغال، مفيش موديل، مفيش مزود) — أي واحدة فيها = فشل.
$badPhrases = 'مش قادر|مقدرتش|مفيش موديل|مش متثبّت|مفيش مزود|كل المزودين فشلوا|مفيش أي مزود'
$isFailure = ($cold.reply -match $badPhrases)
$providerOk = ("$($cold.raw.provider)" -eq 'embedded')
$replyOk = ($cold.reply -and $cold.reply.Trim().Length -gt 0 -and (-not $isFailure) -and $providerOk -and ($toolCalls -eq 0))
Write-Host ("step4_reply_is_failure_phrase: " + $isFailure)
Write-Host ("step4_provider_is_embedded: " + $providerOk)
Write-Host ("step4_reply_ok: " + $replyOk)

Stop-App
Write-Host ''
if ($replyOk -and $engineAlive) {
    Write-Host 'E2E OK: فتح + تنزيل + محرك + رد — كله اتقاس' -ForegroundColor Green
    exit 0
}
Write-Host 'E2E FAILED: خطوة من الخطوات ما اتحققتش (شوف الأرقام فوق)' -ForegroundColor Red
exit 1
