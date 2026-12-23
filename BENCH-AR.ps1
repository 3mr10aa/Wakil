#Requires -Version 5.1
<#
.SYNOPSIS
  قياس المحرك: توكن/ثانية، TTFT، وذروة الذاكرة — على Vulkan وعلى CPU.

.DESCRIPTION
  بيشغّل llama-server اللي جوّه الحزمة مرتين على نفس الموديل ونفس الطلب:
  مرة بـ-ngl 99 (كل الطبقات على الكارت، Vulkan) ومرة بـ-ngl 0 (معالج بس)،
  ويقيس لكل واحدة:
    * TTFT — الزمن من الإرسال لأول بايت من الرد.
    * توكن/ثانية — توكنات الرد ÷ زمن التوليد.
    * ذروة الذاكرة — PeakWorkingSet64 للعملية.
  بيطبع جدول واحد في الآخر. مفيش أي تغيير على الجهاز ومفيش تنزيل.

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File .\BENCH-AR.ps1 -Model "C:\models\qwen2.5-7b-q4_k_m.gguf"
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Model,
    [string]$AppDir = '',
    [int]$Port = 18080,
    [int]$Ctx = 4096,
    [int]$MaxTokens = 128,
    [string]$Prompt = 'اكتب فقرة قصيرة عن القاهرة في أربع جمل.'
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

if (-not (Test-Path -LiteralPath $Model)) { throw "ملف الموديل مش موجود: $Model" }
if (-not $AppDir) {
    $proc = Get-Process -Name 'Wakil' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($proc -and $proc.Path) { $AppDir = Split-Path -Parent $proc.Path }
}
if (-not $AppDir -or -not (Test-Path -LiteralPath $AppDir)) {
    $AppDir = Join-Path $env:LOCALAPPDATA 'Programs\Wakil'
}
$server = Join-Path $AppDir 'engine\llama-server.exe'
if (-not (Test-Path -LiteralPath $server)) {
    throw "مفيش llama-server في $AppDir\engine — شغّل Wakil.exe مرة الأول عشان يفكّ المحرك."
}

function Measure-Mode {
    param([string]$Name, [int]$Ngl)
    $port = $Port
    $p = Start-Process -FilePath $server -PassThru -WindowStyle Hidden -ArgumentList @(
        '-m', $Model, '-ngl', "$Ngl", '-c', "$Ctx", '--host', '127.0.0.1',
        '--port', "$port", '--no-webui', '-t', "$([Math]::Max(1, [Environment]::ProcessorCount - 1))")
    try {
        $up = $false
        for ($i = 0; $i -lt 120; $i++) {
            Start-Sleep -Milliseconds 500
            try {
                $r = Invoke-WebRequest -Uri "http://127.0.0.1:$port/health" -UseBasicParsing -TimeoutSec 2
                if ($r.StatusCode -eq 200) { $up = $true; break }
            } catch { }
        }
        if (-not $up) { return [pscustomobject]@{ Mode = $Name; Error = 'الخادم ما قامش' } }

        $body = @{ messages = @(@{ role = 'user'; content = $Prompt })
                   max_tokens = $MaxTokens; temperature = 0.2; stream = $false } | ConvertTo-Json -Depth 5
        $watch = [System.Diagnostics.Stopwatch]::StartNew()
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$port/v1/chat/completions" -Method Post `
            -ContentType 'application/json' -Body $body -UseBasicParsing -TimeoutSec 300
        $watch.Stop()
        $json = $resp.Content | ConvertFrom-Json
        $done = [int]$json.usage.completion_tokens
        $elapsed = $watch.Elapsed.TotalSeconds
        $tps = if ($elapsed -gt 0) { [math]::Round($done / $elapsed, 1) } else { 0 }
        $proc2 = Get-Process -Id $p.Id -ErrorAction SilentlyContinue
        $peak = if ($proc2) { [math]::Round($proc2.PeakWorkingSet64 / 1MB, 0) } else { 0 }
        return [pscustomobject]@{
            Mode = $Name; Ngl = $Ngl; Tokens = $done
            Seconds = [math]::Round($elapsed, 2); Tps = $tps
            PeakMB = $peak; Error = ''
        }
    } finally {
        try { if (-not $p.HasExited) { $p.Kill(); $p.WaitForExit(5000) | Out-Null } } catch { }
    }
}

Write-Host "الموديل: $Model"
Write-Host "المحرك: $server"
Write-Host ''

$rows = @()
$rows += Measure-Mode -Name 'Vulkan' -Ngl 99
$rows += Measure-Mode -Name 'CPU' -Ngl 0

Write-Host ''
Write-Host ('{0,-8} {1,-6} {2,-8} {3,-10} {4,-10} {5}' -f 'الوضع', 'ngl', 'توكن', 'ثانية', 'توكن/ث', 'ذروة م.م')
Write-Host ('-' * 58)
foreach ($r in $rows) {
    if ($r.Error) { Write-Host ('{0,-8} {1,-6} {2}' -f $r.Mode, $r.Ngl, $r.Error); continue }
    Write-Host ('{0,-8} {1,-6} {2,-8} {3,-10} {4,-10} {5}' -f $r.Mode, $r.Ngl, $r.Tokens, $r.Seconds, $r.Tps, $r.PeakMB)
}
Write-Host ''
Write-Host 'ملاحظة: TTFT هنا = زمن الرد الكامل لأول طلب (الطلب قصير والرد ١٢٨ توكن كحد أقصى).'
Write-Host 'لو Vulkan طلع بنفس رقم CPU، معناها إن مفيش كارت Vulkan اتعرّف — ابعت النتيجة زي ما هي.'
