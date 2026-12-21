param(
    [ValidateSet("debug", "release")]
    [string]$BuildType = "debug",
    [switch]$FullData,
    [switch]$StageOnly,
    [switch]$Offline,
    [switch]$UseSystemProxy
)

$ErrorActionPreference = "Stop"

$AndroidRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $AndroidRoot
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = "python"
}

Write-Host "[1/3] Staging clean Python kernel & PP-OCRv5 ONNX assets..."
$stageArgs = @("-X", "utf8", "-B", (Join-Path $RepoRoot "tools\prepare_android_bundle.py"), "--repo-root", $RepoRoot)
if ($FullData) { $stageArgs += "--full-data" }
& $PythonExe @stageArgs
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

if ($StageOnly) {
    Write-Host "[OK] Staging complete (--StageOnly)."
    exit 0
}

function Read-LocalProperty([string]$Key) {
    $lp = Join-Path $AndroidRoot "local.properties"
    if (-not (Test-Path $lp)) { return $null }
    foreach ($line in Get-Content -Path $lp -Encoding UTF8) {
        if ($line -match "^\s*$([regex]::Escape($Key))\s*=\s*(.+)$") {
            return ($Matches[1].Trim() -replace '\\\\', '\' -replace '\\:', ':')
        }
    }
    return $null
}

$buildVolumes = @([System.IO.DriveInfo]::GetDrives() | Where-Object {
    $_.DriveType -eq [System.IO.DriveType]::Fixed -and $_.IsReady
} | ForEach-Object { $_.RootDirectory.FullName } | Sort-Object)
$preferredVolumes = @($buildVolumes | Sort-Object -Descending)

function Find-Jdk17 {
    $candidates = New-Object System.Collections.Generic.List[string]
    if ($env:JAVA_HOME) { $candidates.Add($env:JAVA_HOME) }
    $programs = [Environment]::GetFolderPath("ProgramFiles")
    foreach ($vendor in @("Eclipse Adoptium", "Java", "Microsoft")) {
        $base = Join-Path $programs $vendor
        if (Test-Path $base) {
            Get-ChildItem -Path $base -Directory -ErrorAction SilentlyContinue | ForEach-Object { $candidates.Add($_.FullName) }
        }
    }
    # Reuse HBuilderX bundled Amazon Corretto JDK 17 if installed
    foreach ($drive in $buildVolumes) {
        foreach ($sub in @("HBuilderX", "Software\HBuilderX*")) {
            $matches = Get-ChildItem -Path (Join-Path $drive $sub) -Directory -ErrorAction SilentlyContinue
            foreach ($m in $matches) {
                $p1 = Join-Path $m.FullName "plugins\amazon-corretto"
                $p2 = Join-Path $m.FullName "HBuilderX\plugins\amazon-corretto"
                if (Test-Path $p1) { $candidates.Add($p1) }
                if (Test-Path $p2) { $candidates.Add($p2) }
            }
        }
    }
    foreach ($dir in $candidates) {
        $javaBin = Join-Path $dir "bin\java.exe"
        if (-not (Test-Path $javaBin)) { continue }
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $ver = (& $javaBin -version 2>&1 | Out-String)
        } finally {
            $ErrorActionPreference = $prevEap
        }
        if ($ver -match 'version "(17|18|19|20|21)\.') {
            return $dir
        }
    }
    return $null
}

function Find-AndroidSdk {
    $candidates = New-Object System.Collections.Generic.List[string]
    foreach ($c in @($env:ANDROID_HOME, $env:ANDROID_SDK_ROOT, (Read-LocalProperty "sdk.dir"), (Join-Path $env:LOCALAPPDATA "Android\Sdk"))) {
        if ($c) { $candidates.Add($c) }
    }
    foreach ($drive in $preferredVolumes) {
        $portable = Join-Path $drive "Software\AndroidBuild\sdk"
        if (Test-Path $portable) { $candidates.Add($portable) }
    }
    foreach ($cand in $candidates) {
        if ($cand -and (Test-Path $cand)) {
            return $cand
        }
    }
    return $null
}

function Find-GradleCmd {
    $gradlew = Join-Path $AndroidRoot "gradlew.bat"
    if (Test-Path $gradlew) { return $gradlew }
    $g = Get-Command gradle -ErrorAction SilentlyContinue
    if ($g) { return $g.Source }
    foreach ($drive in $preferredVolumes) {
        $gRoot = Join-Path $drive "Software\AndroidBuild\gradle"
        if (Test-Path $gRoot) {
            $bat = Get-ChildItem -Path $gRoot -Filter "gradle.bat" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($bat) { return $bat.FullName }
        }
    }
    return $null
}

function Find-BuildPython310 {
    foreach ($c in @($env:MA9_BUILD_PYTHON, (Read-LocalProperty "ma9.buildPython"))) {
        if ($c -and (Test-Path $c)) { return $c }
    }
    foreach ($drive in $preferredVolumes) {
        $portable = Join-Path $drive "Software\AndroidBuild\python310\python.exe"
        if (Test-Path $portable) { return $portable }
    }
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $exe = (& py -3.10 -c "import sys; print(sys.executable)" 2>$null | Out-String).Trim()
        } finally {
            $ErrorActionPreference = $prevEap
        }
        if ($exe -and (Test-Path $exe)) { return $exe }
    }
    return $null
}

function Get-OptionalSystemProxy {
    $inet = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' -ErrorAction SilentlyContinue
    if ($inet -and $inet.ProxyEnable -eq 1 -and $inet.ProxyServer) {
        $raw = [string]$inet.ProxyServer
        if ($raw -match '^([^:]+):(\d+)$') {
            return @{ Host = $Matches[1]; Port = $Matches[2] }
        }
    }
    return $null
}

Write-Host "[2/3] Checking JDK 17+, Android SDK, Gradle, and Chaquopy Python 3.10..."
$jdk17 = Find-Jdk17
if (-not $jdk17) {
    Write-Host "[ERROR] JDK 17+ not found. Install Temurin/Corretto 17 or point JAVA_HOME to HBuilderX's plugins/amazon-corretto." -ForegroundColor Red
    exit 2
}
$env:JAVA_HOME = $jdk17
$env:PATH = (Join-Path $jdk17 "bin") + ";" + $env:PATH
Write-Host "  JAVA_HOME        = $jdk17"

$sdk = Find-AndroidSdk
if (-not $sdk) {
    Write-Host "[ERROR] Android SDK not found (ANDROID_HOME unset). Install Android Studio or Android SDK Command-Line Tools (compileSdk 34), then re-run." -ForegroundColor Red
    exit 3
}
$env:ANDROID_HOME = $sdk
$env:ANDROID_SDK_ROOT = $sdk
Write-Host "  ANDROID_HOME     = $sdk"

$gradleCmd = Find-GradleCmd
if (-not $gradleCmd) {
    Write-Host "[ERROR] Neither android/gradlew.bat nor Gradle 8.7+ found. Open android/ in Android Studio once or place portable Gradle under Software\AndroidBuild\gradle." -ForegroundColor Red
    exit 4
}
Write-Host "  GRADLE           = $gradleCmd"

if (-not $env:GRADLE_USER_HOME) {
    foreach ($drive in $preferredVolumes) {
        $gh = Join-Path $drive "Software\AndroidBuild\gradle-home"
        if (Test-Path $gh) {
            $env:GRADLE_USER_HOME = $gh
            break
        }
    }
}
if ($env:GRADLE_USER_HOME) {
    Write-Host "  GRADLE_USER_HOME = $env:GRADLE_USER_HOME"
}

$buildPy = Find-BuildPython310
if ($buildPy) {
    $env:MA9_BUILD_PYTHON = $buildPy
    Write-Host "  MA9_BUILD_PYTHON = $buildPy"
}

$gradleArgs = @()
if ($Offline) {
    $gradleArgs += "--offline"
    $env:PIP_NO_INDEX = "1"
}
if ($UseSystemProxy) {
    $px = Get-OptionalSystemProxy
    if ($px) {
        $gradleArgs += "-Dhttp.proxyHost=$($px.Host)"
        $gradleArgs += "-Dhttp.proxyPort=$($px.Port)"
        $gradleArgs += "-Dhttps.proxyHost=$($px.Host)"
        $gradleArgs += "-Dhttps.proxyPort=$($px.Port)"
        $proxyUrl = "http://$($px.Host):$($px.Port)"
        $env:HTTP_PROXY = $proxyUrl
        $env:HTTPS_PROXY = $proxyUrl
        Write-Host "  PROXY            = $($px.Host):$($px.Port) (explicit -UseSystemProxy)"
    }
}

$task = if ($BuildType -eq "release") { ":app:assembleRelease" } else { ":app:assembleDebug" }
$gradleArgs += $task
Write-Host "[3/3] Running $gradleCmd $($gradleArgs -join ' ') ..."
Push-Location $AndroidRoot
try {
    & $gradleCmd @gradleArgs
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
