[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$LabRoot,
    [Parameter(Mandatory)][string]$DeliveryManifest,
    [Parameter(Mandatory)][string]$ProbeBuild,
    [string]$EventProbeBuild
)

$ErrorActionPreference = 'Stop'
$pin = '23d64a6a8f639f35eb7702becba25c8db8062afb'
$delivery = Get-Content -LiteralPath $DeliveryManifest -Raw | ConvertFrom-Json
if ($delivery.commit -cne $pin -or [IO.Path]::GetFileName($delivery.archive) -cne $delivery.archive) {
    throw 'Expected the release delivery for the supported AL component pin.'
}
$archive = Join-Path (Split-Path -Parent $DeliveryManifest) $delivery.archive
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ine $delivery.sha256) {
    throw 'The delivered archive does not match its SHA-256.'
}

$labPath = (Resolve-Path -LiteralPath $LabRoot).Path
$runRoot = (New-Item -ItemType Directory -Path (Join-Path $labPath ('session-trial-' + [Guid]::NewGuid().ToString('N')))).FullName
$work = (New-Item -ItemType Directory -Path (Join-Path $runRoot 'work')).FullName
$report = (New-Item -ItemType Directory -Path (Join-Path $runRoot 'report')).FullName
$env:TEMP = (New-Item -ItemType Directory -Path (Join-Path $work 'tmp')).FullName
$env:TMP = $env:TEMP
$env:LOCALAPPDATA = (New-Item -ItemType Directory -Path (Join-Path $work 'local')).FullName
$env:APPDATA = (New-Item -ItemType Directory -Path (Join-Path $work 'roaming')).FullName
$env:USERPROFILE = (New-Item -ItemType Directory -Path (Join-Path $work 'profile')).FullName
Remove-Item Env:AL_KEEP_TEST_TEMP -ErrorAction SilentlyContinue
Remove-Item Env:AL_ENABLE_EXPERIMENTAL_EXTENSIONS -ErrorAction SilentlyContinue

function Install-LabProbe([string]$App, [string]$Build) {
    Get-ChildItem -LiteralPath $Build -File | Copy-Item -Destination $App
    $pinsPath = Join-Path $App 'session.images'
    $pins = Get-Content -LiteralPath $pinsPath | Where-Object { $_ -notmatch ' AL\.SessionProbe\.(exe|dll)$' }
    foreach ($name in @('AL.SessionProbe.exe', 'AL.SessionProbe.dll')) {
        $digest = (Get-FileHash -LiteralPath (Join-Path $App $name) -Algorithm SHA256).Hash
        $pins += "$digest $name"
    }
    Set-Content -LiteralPath $pinsPath -Encoding ascii -Value $pins
}

function Invoke-LabProbe([string]$App, [string]$Scenario) {
    $env:AL_SESSION_INSTANCE = [Guid]::NewGuid().ToString()
    $start = [Diagnostics.ProcessStartInfo]::new((Join-Path $App 'AL.SessionProbe.exe'))
    $start.WorkingDirectory = $App
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.ArgumentList.Add($Scenario)
    if ($Scenario -eq 'event') {
        $start.ArgumentList.Add((Join-Path $report 'synthetic-event.json'))
    }
    $process = [Diagnostics.Process]::Start($start)
    try {
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (!$process.WaitForExit(120000)) {
            $process.Kill()
            $process.WaitForExit()
            throw "$Scenario probe timed out"
        }
        Set-Content -LiteralPath (Join-Path $report "$Scenario.stdout.txt") -Value $stdout.GetAwaiter().GetResult()
        Set-Content -LiteralPath (Join-Path $report "$Scenario.stderr.txt") -Value $stderr.GetAwaiter().GetResult()
        if ($process.ExitCode -ne 0) { throw "$Scenario probe exited with $($process.ExitCode)" }
        Write-Output "PASS $Scenario"
    }
    finally {
        $process.Dispose()
    }
}

function Stop-LabHosts([string]$App) {
    $executable = [IO.Path]::GetFullPath((Join-Path $App 'AL.SessionHost.exe'))
    foreach ($process in Get-Process -Name 'AL.SessionHost' -ErrorAction SilentlyContinue) {
        try {
            if ($process.Path -ieq $executable -and !$process.WaitForExit(8000)) {
                # This private copy is exclusive to the trial, with a new pipe instance for every probe.
                $process.Kill()
                if (!$process.WaitForExit(8000)) { throw 'Private trial host did not exit.' }
            }
        }
        finally {
            $process.Dispose()
        }
    }
}

$stage = Join-Path $work 'package'
$app = Join-Path $stage 'app'
try {
    [IO.Compression.ZipFile]::ExtractToDirectory($archive, $stage)
    Copy-Item -LiteralPath $DeliveryManifest -Destination (Join-Path $report 'delivery.json')
    Install-LabProbe $app $ProbeBuild
    foreach ($scenario in @('ownership', 'continuity')) {
        Invoke-LabProbe $app $scenario
        Stop-LabHosts $app
    }
    if ($EventProbeBuild) {
        Install-LabProbe $app $EventProbeBuild
        Invoke-LabProbe $app 'event'
        Stop-LabHosts $app
    }
    $checked = (Resolve-Path -LiteralPath $work).Path
    if ((Split-Path -Parent $checked) -ine $runRoot -or (Split-Path -Leaf $checked) -cne 'work') {
        throw 'Trial working directory is outside this run.'
    }
    Remove-Item -LiteralPath $checked -Recurse -Force
    Write-Output "Results: $report"
}
catch {
    Stop-LabHosts $app
    Write-Output "Private trial retained after failure: $runRoot"
    throw
}
