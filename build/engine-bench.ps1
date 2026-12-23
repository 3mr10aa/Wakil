#Requires -Version 5.1
<#
  قياس المحرك: tokens/ثانية لكل إعداد، على الموديل اللي البرنامج نزّله بنفسه.

  بيستخدم llama-bench.exe اللي جوّه الحزمة (نفس نسخة llama.cpp بتاعة المحرك)،
  فالأرقام من نفس المحرك اللي بيشتغل في التطبيق مش من أداة تانية.

  كل صف بيغيّر حاجة واحدة بس عن الأساس، عشان الأثر يبقى منسوب للتغيير.

  ملاحظة أمانة: رَنة جيت هاب ملهاش كارت شاشة، فـ`-ngl 99` هنا بيقع على
  المعالج برضه. أرقام الكارت الحقيقية محتاجة جهاز بكارت — مش هتخمّنها.

  الأمر:
    powershell -NoProfile -ExecutionPolicy Bypass -File .\build\engine-bench.ps1
#>
[CmdletBinding()]
param(
    [string]$ModelsDir = '',
    [int]$PromptTokens = 64,
    [int]$GenTokens = 32,
    [int]$Reps = 2
)

$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

$Root = Split-Path -Parent $PSScriptRoot
if (-not $ModelsDir) { $ModelsDir = Join-Path $Root 'dist\engine\models' }
$Bench = Join-Path $Root 'dist\engine\llama-bench.exe'

if (-not (Test-Path -LiteralPath $Bench)) { Write-Host "bench_missing: $Bench"; exit 1 }
$models = @(Get-ChildItem -LiteralPath $ModelsDir -Filter *.gguf -ErrorAction SilentlyContinue)
Write-Host ("models_found: " + $models.Count)
foreach ($m in $models) { Write-Host ("  model: " + $m.Name + "  bytes: " + $m.Length) }
if ($models.Count -eq 0) { Write-Host 'no model to bench'; exit 1 }

$cores = 0
try {
    $cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
    $cores = [int]$cpu.NumberOfCores
    Write-Host ("cpu: " + $cpu.Name.Trim() + "  physical_cores: " + $cores +
                "  logical: " + $cpu.NumberOfLogicalProcessors)
} catch { }
if ($cores -le 0) { $cores = [Environment]::ProcessorCount }

$ram = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB, 1)
Write-Host ("ram_gb: " + $ram)
$gpu = @(Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue |
         Select-Object -ExpandProperty Name)
Write-Host ("gpu: " + ($(if ($gpu) { $gpu -join ' | ' } else { 'none' })))

function Run-Bench([string]$label, [string[]]$extra) {
    $args = @('-m', $script:model, '-p', $PromptTokens, '-n', $GenTokens,
              '-r', $Reps, '-o', 'md') + $extra
    Write-Host ''
    Write-Host ("=== " + $label + " ===  flags: " + ($extra -join ' '))
    $out = & $Bench @args 2>&1 | Out-String
    $code = $LASTEXITCODE
    # بنطبع سطور الجدول بس (اللي فيها |) + سطر الخطأ لو فشل
    foreach ($line in ($out -split "`n")) {
        if ($line -match '\|') { Write-Host ("  " + $line.Trim()) }
    }
    if ($code -ne 0) {
        Write-Host ("  bench_exit: " + $code)
        foreach ($line in ($out -split "`n" | Select-Object -Last 6)) {
            Write-Host ("  err: " + $line.Trim())
        }
    }
    return $code
}

foreach ($m in $models) {
    $script:model = $m.FullName
    Write-Host ''
    Write-Host ("########## " + $m.Name + " ##########")

    # الأساس: CPU بس، f16 KV، بلا flash attention، خيوط = أنوية الأداء
    Run-Bench 'baseline: cpu, f16 kv, fa off, perf cores' @('-ngl', '0', '-t', $cores, '-fa', '0') | Out-Null
    Run-Bench 'flash attention on' @('-ngl', '0', '-t', $cores, '-fa', '1') | Out-Null
    # الكاش المكمّم بيرفض من غير flash attention (llama.cpp)، فالصف ده بـ-fa 1
    Run-Bench 'kv cache q8_0 + flash attention' @('-ngl', '0', '-t', $cores, '-fa', '1', '-ctk', 'q8_0', '-ctv', 'q8_0') | Out-Null
    Run-Bench 'threads = all logical cpus' @('-ngl', '0', '-t', [Environment]::ProcessorCount, '-fa', '0') | Out-Null
    Run-Bench 'threads = half the perf cores' @('-ngl', '0', '-t', [math]::Max(1, [int]($cores / 2)), '-fa', '0') | Out-Null
    Run-Bench 'no mmap' @('-ngl', '0', '-t', $cores, '-fa', '0', '-mmp', '0') | Out-Null
    Run-Bench 'ngl 99 (no GPU on this runner -> still CPU)' @('-ngl', '99', '-t', $cores, '-fa', '1') | Out-Null
}

Write-Host ''
Write-Host 'bench done'
exit 0
