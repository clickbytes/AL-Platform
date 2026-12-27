param(
    [Parameter(Mandatory)][string] $Sdk,
    [Parameter(Mandatory)][string] $OutDir,
    [string] $PrivateApiOrigin
)

$ErrorActionPreference = 'Stop'
$apiOrigin = 'http://127.0.0.1:38765'
if ($PSBoundParameters.ContainsKey('PrivateApiOrigin')) {
    # Only emit an HTTPS origin into Java source. Exclude credentials and path/query fragments.
    if ($PrivateApiOrigin -cnotmatch '\Ahttps://[a-zA-Z0-9.-]+(:[0-9]{1,5})?\z' -or
        ![Uri]::IsWellFormedUriString($PrivateApiOrigin, [UriKind]::Absolute)) {
        throw 'PrivateApiOrigin must be an HTTPS origin with a DNS name or IPv4 address and optional port.'
    }
    $origin = [Uri]$PrivateApiOrigin
    if ($origin.Port -lt 1 -or $origin.Port -gt 65535) {
        throw 'PrivateApiOrigin requires a valid port.'
    }
    $apiOrigin = $origin.GetLeftPart([UriPartial]::Authority)
}
$sdkRoot = (Resolve-Path -LiteralPath $Sdk).Path
$toolDir = Join-Path $sdkRoot 'build-tools/36.0.0'
$androidJar = Join-Path $sdkRoot 'platforms/android-36/android.jar'
$out = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutDir)
$checkout = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../../..')).Path
if ($out.TrimEnd('\') -eq $checkout -or
    $out.StartsWith($checkout.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Set -OutDir outside the source checkout.'
}

$javac = Get-Command javac.exe -CommandType Application | Select-Object -First 1
$jdkBin = Split-Path -Parent $javac.Source
$env:JAVA_HOME = Split-Path -Parent $jdkBin
$work = Join-Path $out ('apk-build-' + [guid]::NewGuid().ToString('N'))
$classes = Join-Path $work 'classes'
$temp = Join-Path $work 'tmp'
New-Item -ItemType Directory -Path $classes, $temp -Force | Out-Null
$env:TEMP = $env:TMP = $temp
$env:JAVA_TOOL_OPTIONS = '-Djava.io.tmpdir="' + $temp + '" -Duser.home="' + $temp + '"'

function Invoke-BuildTool([string] $Executable) {
    & rtk proxy $Executable @args
    if ($LASTEXITCODE -ne 0) {
        throw "$(Split-Path -Leaf $Executable) failed with code $LASTEXITCODE. Work files are in $work"
    }
}

$manifest = Join-Path $PSScriptRoot 'AndroidManifest.xml'
$bytecode = Join-Path $work 'bytecode.jar'
$unsigned = Join-Path $work 'unsigned.apk'
$aligned = Join-Path $work 'aligned.apk'
$signed = Join-Path $work 'signed.apk'
$apk = Join-Path $out 'al-mobile-lab.apk'
$key = Join-Path $out 'lab-signing.p12'
$originSource = Join-Path $work 'LabDeployment.java'
Set-Content -LiteralPath $originSource -Encoding utf8NoBOM -Value @"
package dev.al.lab;
final class LabDeployment {
    static final String API_ORIGIN = "$apiOrigin";
}
"@
$sources = @(
    $originSource,
    (Join-Path $PSScriptRoot 'LabApi.java'),
    (Join-Path $PSScriptRoot 'MainActivity.java'),
    (Join-Path $PSScriptRoot 'InboxActivity.java'),
    (Join-Path $PSScriptRoot 'InboxStore.java'),
    (Join-Path $PSScriptRoot 'VoiceActivity.java'),
    (Join-Path $PSScriptRoot 'HandoffActivity.java'),
    (Join-Path $PSScriptRoot 'JobLinkActivity.java')
)

Invoke-BuildTool (Join-Path $toolDir 'aapt2.exe') link -I $androidJar --manifest $manifest -o $unsigned
Invoke-BuildTool (Join-Path $jdkBin 'javac.exe') --release 17 -encoding UTF-8 -classpath $androidJar -d $classes @sources
$testClasses = Join-Path $work 'test-classes'
$testClasspath = "$classes;$androidJar"
Invoke-BuildTool (Join-Path $jdkBin 'javac.exe') --release 17 -classpath $testClasspath -d $testClasses (Join-Path $PSScriptRoot 'tests/DeploymentOriginTest.java')
Invoke-BuildTool (Join-Path $jdkBin 'java.exe') -classpath "$testClasses;$testClasspath" dev.al.lab.DeploymentOriginTest
Invoke-BuildTool (Join-Path $jdkBin 'jar.exe') --create --file $bytecode -C $classes .
Invoke-BuildTool (Join-Path $toolDir 'd8.bat') --min-api 36 --lib $androidJar --output $work $bytecode
Invoke-BuildTool (Join-Path $jdkBin 'jar.exe') --update --file $unsigned -C $work classes.dex
Invoke-BuildTool (Join-Path $toolDir 'zipalign.exe') -P 16 -f 4 $unsigned $aligned

if (!(Test-Path -LiteralPath $key -PathType Leaf)) {
    $keyArgs = @(
        '-genkeypair', '-keystore', $key, '-storetype', 'PKCS12',
        '-storepass', 'al-lab-test-key', '-keypass', 'al-lab-test-key',
        '-dname', 'CN=AL Lab Disposable Test Key', '-alias', 'al-lab',
        '-keyalg', 'RSA', '-keysize', '2048', '-validity', '365', '-noprompt'
    )
    Invoke-BuildTool (Join-Path $jdkBin 'keytool.exe') @keyArgs
}
$signArgs = @(
    'sign', '--ks', $key, '--ks-key-alias', 'al-lab',
    '--ks-pass', 'pass:al-lab-test-key', '--key-pass', 'pass:al-lab-test-key',
    '--v4-signing-enabled', 'false', '--out', $signed, $aligned
)
Invoke-BuildTool (Join-Path $toolDir 'apksigner.bat') @signArgs
Invoke-BuildTool (Join-Path $toolDir 'apksigner.bat') verify --verbose $signed
Invoke-BuildTool (Join-Path $toolDir 'zipalign.exe') -c -P 16 4 $signed
Move-Item -LiteralPath $signed -Destination $apk -Force
[pscustomobject]@{ Apk = $apk; Intermediates = $work }
