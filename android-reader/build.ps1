param(
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)+$')][string]$ServerHost,
    [string]$SdkRoot = $env:ANDROID_HOME,
    [string]$BuildTools = '36.0.0'
)
$ErrorActionPreference = 'Stop'
if (-not $SdkRoot) { $SdkRoot = $env:ANDROID_SDK_ROOT }
if (-not $SdkRoot) { throw '请用 -SdkRoot 或 ANDROID_HOME 指定 Android SDK。' }
$root = Split-Path $PSScriptRoot -Parent
$tools = Join-Path $SdkRoot "build-tools\$BuildTools"
$platform = Join-Path $SdkRoot 'platforms\android-36\android.jar'
$output = Join-Path $root 'config\android-reader-build'
$classes = Join-Path $output 'classes'
$resources = Join-Path $output 'res\drawable'
New-Item -ItemType Directory -Force -Path $classes,$resources | Out-Null
Copy-Item (Join-Path $root 'ui-prototype\app-icon-192.png') (Join-Path $resources 'app_icon.png') -Force

function Invoke-BuildTool($Program, $Arguments) {
    # Stop on a failed SDK command before using its output.
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "构建命令失败：$Program" }
}

$address = Join-Path $output 'BuildAddress.java'
Set-Content -LiteralPath $address -Encoding ascii -Value @"
package org.wal.xujian.reader;
final class BuildAddress {
    static final String HOST = "$ServerHost";
}
"@
$flat = Join-Path $output 'resources.zip'
$unsigned = Join-Path $output 'unsigned.apk'
$aligned = Join-Path $output 'aligned.apk'
$apk = Join-Path $output 'xujian-reader.apk'
Invoke-BuildTool (Join-Path $tools 'aapt2.exe') @('compile','--dir',(Join-Path $output 'res'),'-o',$flat)
Invoke-BuildTool (Join-Path $tools 'aapt2.exe') @('link','-o',$unsigned,'--manifest',(Join-Path $PSScriptRoot 'AndroidManifest.xml'),'-I',$platform,$flat)
Invoke-BuildTool 'javac' @('--release','8','-encoding','UTF-8','-classpath',$platform,'-d',$classes,(Join-Path $PSScriptRoot 'ReaderActivity.java'),$address)
$classFiles = @(Get-ChildItem -LiteralPath $classes -Filter '*.class' -Recurse | ForEach-Object FullName)
Invoke-BuildTool (Join-Path $tools 'd8.bat') (@('--lib',$platform,'--min-api','30','--output',$output) + $classFiles)
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [IO.Compression.ZipFile]::Open($unsigned,'Update')
try {
    [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip,(Join-Path $output 'classes.dex'),'classes.dex') | Out-Null
} finally { $zip.Dispose() }
Invoke-BuildTool (Join-Path $tools 'zipalign.exe') @('-f','4',$unsigned,$aligned)
$keystore = Join-Path $output 'xujian-reader.p12'
$password = Join-Path $output 'signing-password.txt'
if (-not (Test-Path -LiteralPath $keystore)) {
    $bytes = New-Object byte[] 24
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $random.GetBytes($bytes) } finally { $random.Dispose() }
    [IO.File]::WriteAllText($password,[BitConverter]::ToString($bytes).Replace('-',''))
    Invoke-BuildTool 'keytool' @('-genkeypair','-storetype','PKCS12','-keystore',$keystore,'-storepass:file',$password,'-alias','xujian-reader','-keyalg','RSA','-keysize','3072','-validity','10000','-dname','CN=Xujian Reader')
}
Invoke-BuildTool (Join-Path $tools 'apksigner.bat') @('sign','--ks',$keystore,'--ks-pass',"file:$password",'--ks-key-alias','xujian-reader','--out',$apk,$aligned)
Invoke-BuildTool (Join-Path $tools 'apksigner.bat') @('verify',$apk)
Write-Output $apk
