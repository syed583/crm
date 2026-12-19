# Builds tools\primexm\bin\PxmReader.exe from PxmReader.cs with the .NET Framework compiler that comes with Windows (no SDK needed).
# The PrimeXM SDK is not in git: unzip Pxm.Api.CSharp.2.62.09.zip into vendor\primexm\download first (its bin\Release folder is copied next to the exe).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot | Split-Path -Parent
$sdk = Join-Path $root "vendor\primexm\download\Pxm.Api.CSharp.2.62.09\Pxm.Api.CSharp\bin\Release"
if (-not (Test-Path (Join-Path $sdk "Pxm.Api.dll"))) { throw "The PrimeXM SDK is not unzipped in vendor\primexm\download (Pxm.Api.dll not found)." }
$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$out = Join-Path $PSScriptRoot "bin"
New-Item -ItemType Directory -Force $out | Out-Null
Copy-Item (Join-Path $sdk "*.dll") $out -Force
Copy-Item (Join-Path $sdk "Pxm.Api.dll.config") (Join-Path $out "PxmReader.exe.config") -Force
$refs = "Pxm.Api.dll", "Google.Protobuf.dll" | ForEach-Object { "/r:" + (Join-Path $out $_) }
$exe = Join-Path $out "PxmReader.exe"
$src = Join-Path $PSScriptRoot "PxmReader.cs"
& $csc /nologo /target:exe /platform:x64 "/out:$exe" $refs $src
if ($LASTEXITCODE -ne 0) { throw "The compiler failed." }
Write-Host "Built $out\PxmReader.exe"
