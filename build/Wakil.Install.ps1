#Requires -Version 5.1
<#
  دوال التثبيت — منفصلة عن السكربت الرئيسي عشان تتختبر لوحدها (Test-Install.ps1)
  من غير ما تشغّل التثبيت كله. السكربت الرئيسي بيعمل dot-source للملف ده.

  قاعدتان في كل دالة هنا:
  - أي أمر خارجي بيتطبع بأمره وكود خروجه، وبيتكتب في install-log.txt.
  - أي فشل بيرمي استثناء برسالة تقول: إيه اللي فشل، الأمر، كود الخروج، وآخر
    الرسائل. المستخدم يبعت اللوج بدل ما يصوّر الشاشة.
#>

$script:LogPath = $null
$script:Step = 0
$script:TotalSteps = 6

function Initialize-InstallLog {
    param([string]$Path)
    $script:LogPath = $Path
    $header = @(
        '=== Wakil install log ===',
        ("started: " + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')),
        ("powershell: " + $PSVersionTable.PSVersion.ToString()),
        ("os: " + [Environment]::OSVersion.VersionString),
        ("64bit: " + [Environment]::Is64BitOperatingSystem),
        ''
    )
    Set-Content -LiteralPath $script:LogPath -Value $header -Encoding UTF8
}

function Write-Log {
    param([string]$Text)
    if (-not $script:LogPath) { return }
    try {
        Add-Content -LiteralPath $script:LogPath -Value ("{0}  {1}" -f (Get-Date -Format 'HH:mm:ss'), $Text) -Encoding UTF8
    } catch { }
}

function Write-Step {
    param([string]$Text)
    $script:Step++
    Write-Host ''
    Write-Host ("[{0}/{1}] {2}" -f $script:Step, $script:TotalSteps, $Text) -ForegroundColor Cyan
    Write-Log ("STEP {0}/{1}: {2}" -f $script:Step, $script:TotalSteps, $Text)
}

function Write-Ok { param([string]$Text) Write-Host "  ✓ $Text" -ForegroundColor Green; Write-Log "  OK: $Text" }
function Write-Warn2 { param([string]$Text) Write-Host "  ! $Text" -ForegroundColor Yellow; Write-Log "  WARN: $Text" }

function Fail {
    param([string]$Text)
    Write-Log ("FAIL: " + $Text)
    throw $Text
}

function Invoke-Exe {
    <# أمر خارجي: بيتطبع، بيتكتب في اللوج، وكوده بيتفحص. #>
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @(),
        [string]$What = ''
    )
    $shown = $FilePath
    if ($Arguments.Count -gt 0) { $shown = $shown + ' ' + ($Arguments -join ' ') }
    $label = if ($What) { $What } else { 'الأمر' }
    Write-Host "  > $shown" -ForegroundColor DarkGray
    Write-Log "RUN: $shown"
    $output = & $FilePath @Arguments 2>&1
    $code = $LASTEXITCODE
    if ($null -eq $code) { $code = 0 }
    foreach ($line in @($output)) { Write-Log ("  | " + [string]$line) }
    if ($code -ne 0) {
        $tail = (@($output) | Select-Object -Last 8 | ForEach-Object { '    ' + [string]$_ }) -join "`r`n"
        if (-not $tail) { $tail = '    (مفيش رسائل من الأمر)' }
        Fail ("$label فشل.`r`n  الأمر: $shown`r`n  كود الخروج: $code`r`n  آخر الرسائل:`r`n$tail")
    }
    return @($output)
}

function Invoke-Download {
    param(
        [Parameter(Mandatory = $true)][string]$Uri,
        [Parameter(Mandatory = $true)][string]$OutFile,
        [string]$What = 'التنزيل'
    )
    Write-Host "  > GET $Uri" -ForegroundColor DarkGray
    Write-Log "GET: $Uri -> $OutFile"
    try {
        Invoke-WebRequest -Uri $Uri -OutFile $OutFile -UseBasicParsing -ErrorAction Stop
    } catch {
        Fail ("$What فشل.`r`n  العنوان: $Uri`r`n  السبب: $($_.Exception.Message)`r`n  اتأكد من النت (أو البروكسي) وجرب تاني.")
    }
    if (-not (Test-Path -LiteralPath $OutFile)) { Fail "${What}: الملف ما نزلش: $OutFile" }
    $size = [math]::Round((Get-Item -LiteralPath $OutFile).Length / 1MB, 1)
    Write-Log "  downloaded $size MB"
    return $OutFile
}

function Invoke-DownloadResumable {
    <#
      تنزيل كبير قابل للاستكمال (محرك الموديلات ١.٨ جيجا).

      بيستخدم curl.exe الموجود في ويندوز 10/11 بـ`-C -` (استكمال من مكانه)
      و`--retry`: لو النت قطع، إعادة التشغيل بتكمّل من اللي اتنزّل بدل ما
      تبدأ من الصفر. لو curl مش موجود، بيرجع لـInvoke-WebRequest وبقول إنه
      مش قابل للاستكمال.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Uri,
        [Parameter(Mandatory = $true)][string]$OutFile,
        [string]$What = 'التنزيل'
    )
    if (Test-Path -LiteralPath $OutFile) {
        $size = [math]::Round((Get-Item -LiteralPath $OutFile).Length / 1MB, 1)
        Write-Log "  already downloaded: $OutFile ($size MB)"
        return $OutFile
    }
    $part = "$OutFile.part"
    $curl = $null
    foreach ($candidate in @((Join-Path $env:SystemRoot 'System32\curl.exe'), 'curl.exe')) {
        try {
            if ($candidate -eq 'curl.exe' -or (Test-Path -LiteralPath $candidate)) {
                $curl = $candidate
                break
            }
        } catch { }
    }
    if ($curl) {
        $have = 0
        if (Test-Path -LiteralPath $part) { $have = (Get-Item -LiteralPath $part).Length }
        if ($have -gt 0) {
            Write-Warn2 ("بنكمّل من " + [math]::Round($have / 1MB, 1) + " ميجا اتنزّلت قبل كده")
        }
        $args = @('-L', '-C', '-', '--retry', '5', '--retry-delay', '3',
                  '--retry-all-errors', '--fail', '-o', $part, $Uri)
        $shown = "$curl " + ($args -join ' ')
        Write-Host "  > $shown" -ForegroundColor DarkGray
        Write-Log "RUN: $shown"
        & $curl @args 2>&1 | ForEach-Object { Write-Log ("  | " + [string]$_) }
        $code = $LASTEXITCODE
        if ($code -ne 0 -or -not (Test-Path -LiteralPath $part)) {
            Fail ("$What فشل.`r`n  الأمر: $shown`r`n  كود الخروج: $code`r`n" +
                  "  الملف الناقص محفوظ، فأول إعادة تشغيل بتكمّل من مكانه: $part")
        }
        Move-Item -LiteralPath $part -Destination $OutFile -Force
        $size = [math]::Round((Get-Item -LiteralPath $OutFile).Length / 1MB, 1)
        Write-Ok "$What خلص ($size ميجا)"
        return $OutFile
    }
    Write-Warn2 'curl.exe مش موجود — التنزيل مش هيكون قابل للاستكمال.'
    return (Invoke-Download -Uri $Uri -OutFile $OutFile -What $What)
}

function Test-PipWorks {
    param([string]$RuntimePython)
    try {
        $out = & $RuntimePython -m pip --version 2>&1
        if ($LASTEXITCODE -eq 0) { Write-Log ("  pip: " + [string]$out); return $true }
        Write-Log ("  pip failed: " + [string]$out)
    } catch {
        Write-Log ("  pip failed: " + $_.Exception.Message)
    }
    return $false
}

function Expand-EmbeddablePython {
    <#
      فك حزمة embed وافتح site-packages فيها.

      حزمة embed بتقفل site.main() وبتشيل site-packages من المسار، والاتنين
      لازم يتفتحوا عشان pip يشتغل: سطر المسار + import site. من غيرهم
      get-pip.py بيفشل برسالة "No module named pip" ومش بيقول السبب.
      الدالة دي مالهاش أي حاجة خاصة بويندوز، فبتتختبر على أي جهاز.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Zip,
        [Parameter(Mandatory = $true)][string]$Runtime
    )
    if (-not (Test-Path -LiteralPath $Zip)) { Fail "حزمة بايثون مش موجودة: $Zip" }
    New-Item -ItemType Directory -Force -Path $Runtime | Out-Null
    Write-Log "EXTRACT: $Zip -> $Runtime"
    try {
        Expand-Archive -LiteralPath $Zip -DestinationPath $Runtime -Force -ErrorAction Stop
    } catch {
        Fail ("فك حزمة بايثون فشل.`r`n  الملف: $Zip`r`n  السبب: $($_.Exception.Message)")
    }
    $pth = @(Get-ChildItem -LiteralPath $Runtime -Filter 'python*._pth' -ErrorAction SilentlyContinue)
    if ($pth.Count -eq 0) {
        Fail ("حزمة بايثون مش فيها ملف ._pth — الحزمة نفسها مش سليمة.`r`n  الملف: $Zip")
    }
    $pthPath = $pth[0].FullName
    $lines = @(Get-Content -LiteralPath $pthPath)
    $newLines = New-Object System.Collections.Generic.List[string]
    foreach ($line in $lines) {
        if ($line -match '^\s*#') { continue }   # تعليقات الحزمة
        if ($line -match '^\s*$') { continue }
        $newLines.Add($line.Trim())
    }
    if (-not ($newLines | Where-Object { $_ -match 'site-packages' })) {
        $newLines.Add('Lib\site-packages')
    }
    $newLines.Add('import site')
    Set-Content -LiteralPath $pthPath -Value $newLines -Encoding ASCII
    Write-Log ("PATCH: " + $pthPath + " => " + ($newLines -join ' | '))
    return $pthPath
}

function Get-PythonRuntime {
    <#
      بايثون خاص بالبناء، من غير مثبّت ومن غير ريجستري ومن غير صلاحيات مدير.

      الأساسي: حزمة embed الرسمية من python.org + get-pip.py (زي ما اتطلب).
      لو pip مشتغلش عليها، بنجرّب حزمة nuget الرسمية (نفس بايثون كامل، برضه
      ملف مضغوط من غير مثبّت). اللوج بيقول أي واحدة اشتغلت.

      المفتاح .ready بيتكتب بعد نجاح pip بس، فأي تشغيل تاني بعد فشل بيمسح
      الناقص ويعيد من الأول — مش بيتراكم على بقايا.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$Runtime,
        [string]$Version = '3.12.8',
        [string]$Cache = '',
        [string]$EmbedZipPath = '',
        [string]$NupkgPath = ''
    )
    $python = Join-Path $Runtime 'python.exe'
    $marker = Join-Path $Runtime '.ready'
    if ((Test-Path -LiteralPath $marker) -and (Test-Path -LiteralPath $python)) {
        Write-Ok 'بايثون البناء جاهز من محاولة سابقة'
        return $python
    }
    if (Test-Path -LiteralPath $Runtime) {
        Write-Warn2 'باقي محاولة فاشلة — بنمسحه ونعيد'
        Remove-Item -LiteralPath $Runtime -Recurse -Force -ErrorAction SilentlyContinue
    }
    New-Item -ItemType Directory -Force -Path $Runtime | Out-Null
    if (-not $Cache) { $Cache = Split-Path -Parent $Runtime }

    # ---------------------------------------------------- 1) embed + get-pip
    $ok = $false
    try {
        $zip = $EmbedZipPath
        if (-not $zip) {
            $zip = Join-Path $Cache "python-$Version-embed-amd64.zip"
            # | Out-Null مقصود: Invoke-Download بترجّع مسار الملف، ولو رجع في
            # الـpipeline هنا بتتحوّل نتيجة الدالة كلها لمصفوفة، و$py في
            # Build-Wakil.ps1 بيبقى مصفوفة مش سترينج، وInstall-Packages بترفضها.
            Invoke-Download -Uri "https://www.python.org/ftp/python/$Version/python-$Version-embed-amd64.zip" `
                -OutFile $zip -What 'تنزيل بايثون (حزمة embed)' | Out-Null
        }
        Expand-EmbeddablePython -Zip $zip -Runtime $Runtime | Out-Null

        $getpip = Join-Path $Cache 'get-pip.py'
        if (-not (Test-Path -LiteralPath $getpip)) {
            Invoke-Download -Uri 'https://bootstrap.pypa.io/get-pip.py' -OutFile $getpip -What 'تنزيل get-pip.py' | Out-Null
        }
        # | Out-Null: Invoke-Exe بترجّع مخرجات الأمر، ولو رجعت هنا بتتحوّل
        # نتيجة Get-PythonRuntime لمصفوفة (ده اللي كان بيكسر Build-Wakil.ps1).
        Invoke-Exe -FilePath $python -Arguments @($getpip, '--no-warn-script-location') -What 'تثبيت pip' | Out-Null
        $ok = Test-PipWorks -RuntimePython $python
        if (-not $ok) { Write-Warn2 'pip ما اشتغلش على حزمة embed — بنجرّب حزمة nuget الرسمية' }
    } catch {
        Write-Warn2 ("حزمة embed ما كمّلتش: " + $_.Exception.Message)
        $ok = $false
    }

    # ------------------------------------------------ 2) الاحتياطي: nuget كامل
    if (-not $ok) {
        if (Test-Path -LiteralPath $Runtime) {
            Remove-Item -LiteralPath $Runtime -Recurse -Force -ErrorAction SilentlyContinue
        }
        New-Item -ItemType Directory -Force -Path $Runtime | Out-Null
        $nupkg = $NupkgPath
        if (-not $nupkg) {
            $nupkg = Join-Path $Cache "python-$Version-nuget.zip"
            Invoke-Download -Uri "https://www.nuget.org/api/v2/package/python/$Version" `
                -OutFile $nupkg -What 'تنزيل بايثون (حزمة nuget)' | Out-Null
        }
        $tmp = Join-Path $Cache 'nuget-extract'
        if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
        Write-Log "EXTRACT: $nupkg -> $tmp"
        Expand-Archive -LiteralPath $nupkg -DestinationPath $tmp -Force -ErrorAction Stop
        $tools = Join-Path $tmp 'tools'
        if (-not (Test-Path -LiteralPath (Join-Path $tools 'python.exe'))) {
            Fail "حزمة nuget مش فيها tools\python.exe — الحزمة نفسها مش سليمة: $nupkg"
        }
        Copy-Item -Path (Join-Path $tools '*') -Destination $Runtime -Recurse -Force
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
        Invoke-Exe -FilePath $python -Arguments @('-m', 'ensurepip', '--upgrade', '--default-pip') -What 'تثبيت pip (nuget)' | Out-Null
        if (-not (Test-PipWorks -RuntimePython $python)) {
            Fail ('pip مش شغال على بايثون البناء بأي من الطريقتين (embed وnuget).' +
                  "`r`n  بايثون: $python`r`n  جرّب: $python -m pip --version`r`n  وابعت install-log.txt.")
        }
        Write-Ok 'بايثون البناء جاهز (حزمة nuget الكاملة)'
    } else {
        Write-Ok 'بايثون البناء جاهز (حزمة embed + pip)'
    }

    Set-Content -LiteralPath $marker -Value (Get-Date -Format 'yyyy-MM-ddTHH:mm:ss') -Encoding ASCII
    return $python
}

function Install-Packages {
    param(
        [Parameter(Mandatory = $true)][string]$RuntimePython,
        [Parameter(Mandatory = $true)][string]$Requirements,
        [string[]]$Extra = @()
    )
    if (-not (Test-Path -LiteralPath $Requirements)) { Fail "ملف الاعتماديات مش موجود: $Requirements" }
    $args = @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-warn-script-location', '-r', $Requirements)
    foreach ($package in $Extra) { $args += $package }
    Invoke-Exe -FilePath $RuntimePython -Arguments $args -What 'تثبيت الاعتماديات' | Out-Null
    Invoke-Exe -FilePath $RuntimePython -Arguments @('-m', 'PyInstaller', '--version') -What 'تشغيل PyInstaller' | Out-Null
}

function Build-WakilExe {
    param(
        [Parameter(Mandatory = $true)][string]$RuntimePython,
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$Dist,
        [Parameter(Mandatory = $true)][string]$Work
    )
    $spec = Join-Path $Root 'build\Wakil.spec'
    if (-not (Test-Path -LiteralPath $spec)) { Fail "ملف البناء مش موجود: $spec" }
    if (Test-Path -LiteralPath $Dist) { Remove-Item -LiteralPath $Dist -Recurse -Force -ErrorAction SilentlyContinue }
    Invoke-Exe -FilePath $RuntimePython -Arguments @('-m', 'PyInstaller', '--noconfirm', '--clean',
        '--distpath', $Dist, '--workpath', $Work, $spec) -What 'بناء Wakil.exe' | Out-Null
    $built = Join-Path $Dist 'Wakil.exe'
    if (-not (Test-Path -LiteralPath $built)) {
        Fail ("البناء خلص من غير Wakil.exe.`r`n  المتوقع: $built`r`n  شوف آخر رسائل PyInstaller في اللوج.")
    }
    return $built
}

function Install-Engine {
    <#
      محرك الموديلات جوّه مجلد التطبيق: engine\ollama.exe + engine\models.

      الحزمة الرسمية كبيرة (~١.٨ جيجا) لأنها فيها مكتبات كل كروت الشاشة.
      عشان كده:
      - الخطوة مش قاتلة: لو فشلت، التطبيق بيتثبّت وبقول إن المحرك ناقص.
      - لو عنده نسخة منزّلة، -EngineZip بيستخدمها بدل ما ينزّل تاني.
      - بعد الفك بنتأكد إن ollama.exe موجود فعلاً، مش بنفترض.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$InstallDir,
        [string]$Cache = '',
        [string]$EngineZip = '',
        [string]$Url = 'https://github.com/ollama/ollama/releases/latest/download/ollama-windows-amd64.zip'
    )
    $target = Join-Path $InstallDir 'engine'
    $exe = Join-Path $target 'ollama.exe'
    if (Test-Path -LiteralPath $exe) {
        Write-Ok 'المحرك موجود في مجلد التطبيق من تثبيت سابق'
        return $true
    }
    if (-not $Cache) { $Cache = $InstallDir }
    $zip = $EngineZip
    if (-not $zip) {
        $zip = Join-Path $Cache 'ollama-windows-amd64.zip'
        if (-not (Test-Path -LiteralPath $zip)) {
            Write-Warn2 'بننزّل محرك الموديلات (~١.٨ جيجا، مرة واحدة بس) — ممكن ياخد وقت'
            try {
                Invoke-DownloadResumable -Uri $Url -OutFile $zip -What 'تنزيل محرك الموديلات' | Out-Null
            } catch {
                Write-Warn2 ("المحرك ما اتنزّلش: " + $_.Exception.Message)
                Write-Warn2 'التطبيق هيتثبّت عادي، بس المحادثة المحلية مش هتشتغل لحد ما المحرك ينزل.'
                return $false
            }
        }
    }
    New-Item -ItemType Directory -Force -Path $target | Out-Null
    Write-Log "EXTRACT: $zip -> $target"
    try {
        Expand-Archive -LiteralPath $zip -DestinationPath $target -Force -ErrorAction Stop
    } catch {
        Write-Warn2 ("فك حزمة المحرك فشل: " + $_.Exception.Message)
        return $false
    }
    if (-not (Test-Path -LiteralPath $exe)) {
        # بعض الإصدارات بتحط الملفات في مجلد جوّه الحزمة
        $found = @(Get-ChildItem -LiteralPath $target -Filter 'ollama.exe' -Recurse -ErrorAction SilentlyContinue)
        if ($found.Count -gt 0) {
            $root = Split-Path -Parent $found[0].FullName
            if ($root -ne $target) {
                Copy-Item -Path (Join-Path $root '*') -Destination $target -Recurse -Force
            }
        }
    }
    if (-not (Test-Path -LiteralPath $exe)) {
        Write-Warn2 "المحرك اتفك بس ollama.exe مش موجود في $target — الحزمة شكلها مختلف."
        return $false
    }
    New-Item -ItemType Directory -Force -Path (Join-Path $target 'models') | Out-Null
    $size = [math]::Round((Get-Item -LiteralPath $exe).Length / 1MB, 1)
    Write-Ok "المحرك جوّه مجلد التطبيق: engine\ollama.exe ($size ميجا) والموديلات في engine\models"
    return $true
}

function Import-PreviousData {
    <#
      ترحيل بيانات تثبيت قديم لمجلد التطبيق الجديد.

      المصادر اللي بندوّر فيها، بالترتيب: مجلد التطبيق نفسه (ترقية فوق نسخة
      موجودة)، الاسم القديم Wakili، مجلد الحزمة المفكوكة (نسخة تطوير فيها
      data\ وconfig.toml)، وأي مسار بيتبعت في -From.

      القاعدة: ما بنكتبش فوق حاجة موجودة. الإعداد والذاكرة بتاعت المستخدم
      أهم من أي نسخة أحدث عنده في الحزمة.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$InstallDir,
        [string]$PackageRoot = '',
        [string[]]$From = @()
    )
    $candidates = New-Object System.Collections.Generic.List[string]
    foreach ($p in $From) { if ($p) { $candidates.Add($p) } }
    if ($env:LOCALAPPDATA) {
        $candidates.Add((Join-Path $env:LOCALAPPDATA 'Programs\Wakil'))
        $candidates.Add((Join-Path $env:LOCALAPPDATA 'Programs\Wakili'))
    }
    if ($PackageRoot) { $candidates.Add($PackageRoot) }

    $moved = New-Object System.Collections.Generic.List[string]
    $seen = @{}
    foreach ($source in $candidates) {
        if (-not $source) { continue }
        $full = [System.IO.Path]::GetFullPath($source)
        if ($seen.ContainsKey($full)) { continue }
        $seen[$full] = $true
        if (-not (Test-Path -LiteralPath $full)) { continue }
        if ([System.IO.Path]::GetFullPath($InstallDir) -eq $full) { continue }

        $srcData = Join-Path $full 'data'
        if (Test-Path -LiteralPath $srcData) {
            $dst = Join-Path $InstallDir 'data'
            New-Item -ItemType Directory -Force -Path $dst | Out-Null
            Get-ChildItem -LiteralPath $srcData -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object {
                $rel = $_.FullName.Substring($srcData.Length).TrimStart('\', '/')
                $target = Join-Path $dst $rel
                if (Test-Path -LiteralPath $target) { return }
                New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
                Copy-Item -LiteralPath $_.FullName -Destination $target -Force
                $moved.Add("data\$rel")
            }
        }
        $srcCfg = Join-Path $full 'config.toml'
        $dstCfg = Join-Path $InstallDir 'config.toml'
        if ((Test-Path -LiteralPath $srcCfg) -and -not (Test-Path -LiteralPath $dstCfg)) {
            Copy-Item -LiteralPath $srcCfg -Destination $dstCfg -Force
            $moved.Add('config.toml')
        }
        $srcWs = Join-Path $full 'workspace'
        if (Test-Path -LiteralPath $srcWs) {
            $dst = Join-Path $InstallDir 'workspace'
            New-Item -ItemType Directory -Force -Path $dst | Out-Null
            Get-ChildItem -LiteralPath $srcWs -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object {
                $rel = $_.FullName.Substring($srcWs.Length).TrimStart('\', '/')
                $target = Join-Path $dst $rel
                if (Test-Path -LiteralPath $target) { return }
                New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
                Copy-Item -LiteralPath $_.FullName -Destination $target -Force
                $moved.Add("workspace\$rel")
            }
        }
    }
    if ($moved.Count -gt 0) {
        $record = Join-Path $InstallDir 'migration.txt'
        Set-Content -LiteralPath $record -Value @(
            ('migrated: ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')),
            ("from: " + (($seen.Keys) -join '; ')),
            ("files: " + $moved.Count)
        ) -Encoding UTF8
        foreach ($line in $moved) { Write-Log "  migrated: $line" }
        Write-Ok "اتنقل $($moved.Count) ملف من تثبيت قديم (السجل: migration.txt)"
    } else {
        Write-Ok 'مفيش بيانات تثبيت قديم — بداية نضيفة'
    }
    return $moved.Count
}

function Install-Tunnel {
    <#
      عميل النفق جوّه مجلد التطبيق: tunnel\cloudflared.exe.

      ملف واحد (~٧٠ ميجا)، من غير تعريف ولا صلاحيات مدير ولا فتح بورت على
      الراوتر — الاتصال بيطلع من الجهاز للخارج. الخطوة مش قاتلة: لو فشلت،
      التطبيق بيتثبّت وبيقول إن الوصول من بره مش متاح.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$InstallDir,
        [string]$Cache = '',
        [string]$TunnelExe = '',
        [string]$Url = 'https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe'
    )
    $target = Join-Path $InstallDir 'tunnel'
    $exe = Join-Path $target 'cloudflared.exe'
    if (Test-Path -LiteralPath $exe) {
        Write-Ok 'عميل النفق موجود من تثبيت سابق'
        return $true
    }
    New-Item -ItemType Directory -Force -Path $target | Out-Null
    if ($TunnelExe) {
        if (-not (Test-Path -LiteralPath $TunnelExe)) {
            Write-Warn2 "الملف اللي حددته مش موجود: $TunnelExe"
            return $false
        }
        Copy-Item -LiteralPath $TunnelExe -Destination $exe -Force
    } else {
        if (-not $Cache) { $Cache = $InstallDir }
        $tmp = Join-Path $Cache 'cloudflared-windows-amd64.exe'
        try {
            Invoke-Download -Uri $Url -OutFile $tmp -What 'تنزيل عميل النفق' | Out-Null
        } catch {
            Write-Warn2 ("عميل النفق ما اتنزّلش: " + $_.Exception.Message)
            Write-Warn2 'التطبيق هيتثبّت عادي، بس الوصول من بره مش هيتاح لحد ما ينزل.'
            return $false
        }
        Copy-Item -LiteralPath $tmp -Destination $exe -Force
    }
    $size = [math]::Round((Get-Item -LiteralPath $exe).Length / 1MB, 1)
    Write-Ok "عميل النفق جوّه مجلد التطبيق: tunnel\cloudflared.exe ($size ميجا)"
    return $true
}

function Install-AppFiles {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$InstallDir,
        [Parameter(Mandatory = $true)][string]$BuiltExe
    )
    Get-Process -Name 'Wakil' -ErrorAction SilentlyContinue | ForEach-Object {
        try { $_.CloseMainWindow() | Out-Null } catch { }
    }
    Start-Sleep -Milliseconds 700
    Get-Process -Name 'Wakil' -ErrorAction SilentlyContinue | ForEach-Object {
        try { $_.Kill() } catch { }
    }
    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
    Copy-Item -LiteralPath $BuiltExe -Destination (Join-Path $InstallDir 'Wakil.exe') -Force
    foreach ($name in @('assets', 'skills')) {
        $from = Join-Path $Root $name
        if (Test-Path -LiteralPath $from) {
            $to = Join-Path $InstallDir $name
            if (Test-Path -LiteralPath $to) { Remove-Item -LiteralPath $to -Recurse -Force }
            Copy-Item -LiteralPath $from -Destination $to -Recurse -Force
        }
    }
    $cfgFrom = Join-Path $Root 'config.toml'
    $cfgTo = Join-Path $InstallDir 'config.toml'
    if ((Test-Path -LiteralPath $cfgFrom) -and -not (Test-Path -LiteralPath $cfgTo)) {
        Copy-Item -LiteralPath $cfgFrom -Destination $cfgTo -Force
    }
    foreach ($name in @('data', 'workspace', 'logs')) {
        New-Item -ItemType Directory -Force -Path (Join-Path $InstallDir $name) | Out-Null
    }
    $uninstaller = Join-Path $Root 'build\Uninstall-Wakil.ps1'
    if (Test-Path -LiteralPath $uninstaller) {
        Copy-Item -LiteralPath $uninstaller -Destination (Join-Path $InstallDir 'Uninstall-Wakil.ps1') -Force
    }
}

function New-AppShortcuts {
    param([Parameter(Mandatory = $true)][string]$InstallDir, [Parameter(Mandatory = $true)][string]$Exe)
    $targets = @()
    $desktop = [Environment]::GetFolderPath('Desktop')
    if ($desktop) { $targets += (Join-Path $desktop 'Wakil.lnk') }
    $startMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
    if (Test-Path -LiteralPath $startMenu) { $targets += (Join-Path $startMenu 'Wakil.lnk') }
    $ico = Join-Path $InstallDir 'assets\wakili.ico'
    $shell = New-Object -ComObject WScript.Shell
    $made = 0
    foreach ($lnk in $targets) {
        try {
            $shortcut = $shell.CreateShortcut($lnk)
            $shortcut.TargetPath = $Exe
            $shortcut.WorkingDirectory = $InstallDir
            $shortcut.Description = 'Wakil'
            if (Test-Path -LiteralPath $ico) { $shortcut.IconLocation = "$ico,0" }
            $shortcut.Save()
            $made++
        } catch {
            Write-Warn2 "الاختصار فشل ($lnk): $($_.Exception.Message)"
        }
    }
    return $made
}

function Register-Uninstall {
    param(
        [Parameter(Mandatory = $true)][string]$InstallDir,
        [Parameter(Mandatory = $true)][string]$Exe,
        [string]$Version = '0.0.1'
    )
    $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Wakil'
    New-Item -Path $key -Force | Out-Null
    Set-ItemProperty -Path $key -Name 'DisplayName' -Value 'Wakil'
    Set-ItemProperty -Path $key -Name 'DisplayVersion' -Value $Version
    Set-ItemProperty -Path $key -Name 'Publisher' -Value 'Amr'
    Set-ItemProperty -Path $key -Name 'InstallLocation' -Value $InstallDir
    Set-ItemProperty -Path $key -Name 'DisplayIcon' -Value $Exe
    Set-ItemProperty -Path $key -Name 'NoModify' -Value 1 -Type DWord
    Set-ItemProperty -Path $key -Name 'NoRepair' -Value 1 -Type DWord
    $uninstall = Join-Path $InstallDir 'Uninstall-Wakil.ps1'
    Set-ItemProperty -Path $key -Name 'UninstallString' `
        -Value ('powershell -NoProfile -ExecutionPolicy Bypass -File "' + $uninstall + '"')
}

function Test-AppWindow {
    <# الفحص الوحيد اللي بيتأكد على الجهاز نفسه: نافذة + خادم + أي محرك. #>
    param([Parameter(Mandatory = $true)][string]$Exe, [Parameter(Mandatory = $true)][string]$InstallDir)
    $modeFile = Join-Path $InstallDir 'data\window-mode.json'
    $logFile = Join-Path $InstallDir 'logs\app.log'
    Remove-Item -LiteralPath $modeFile -Force -ErrorAction SilentlyContinue
    $proc = Start-Process -FilePath $Exe -ArgumentList 'app', '--window-check' -PassThru
    $done = $proc.WaitForExit(180000)
    if (-not $done) {
        try { $proc.Kill() } catch { }
        Write-Warn2 'فحص النافذة خد أكتر من ٣ دقايق واتوقف.'
    }
    Start-Sleep -Milliseconds 400
    $result = [pscustomobject]@{ engine = ''; health = ''; log = '' }
    if (Test-Path -LiteralPath $modeFile) {
        try {
            $mode = Get-Content -LiteralPath $modeFile -Raw | ConvertFrom-Json
            $result.engine = [string]$mode.engine
            $result.health = [string]$mode.health
        } catch { }
    }
    if (Test-Path -LiteralPath $logFile) {
        $result.log = (Get-Content -LiteralPath $logFile -Tail 12) -join "`r`n"
    }
    return $result
}

function Clear-BuildTools {
    param([Parameter(Mandatory = $true)][string]$Build)
    if (-not (Test-Path -LiteralPath $Build)) { return $true }
    try {
        Remove-Item -LiteralPath $Build -Recurse -Force -ErrorAction Stop
        return $true
    } catch {
        Write-Warn2 "مجلد البناء ما اتمسحش ($($_.Exception.Message)) — امسحه يدوياً: $Build"
        return $false
    }
}
