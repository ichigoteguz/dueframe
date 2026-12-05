param(
    [Parameter(Mandatory)]
    [ValidatePattern('^ghcr\.io/ichigoteguz/dueframe@sha256:[a-f0-9]{64}$')]
    [string] $Image,
    [string] $OutputDirectory = (Join-Path $PSScriptRoot 'bin')
)

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (!(Test-Path -LiteralPath $compiler)) { throw 'The Windows .NET Framework compiler is required.' }
$out = New-Item -Path $OutputDirectory -ItemType Directory -Force
$imageFile = Join-Path $out.FullName 'image.txt'
$exe = Join-Path $out.FullName 'Dueframe-Setup.exe'
[System.IO.File]::WriteAllText($imageFile, $Image, [System.Text.Encoding]::ASCII)
try {
    & $compiler /nologo /warnaserror /optimize+ /target:winexe /platform:x64 /utf8output /codepage:65001 `
        /reference:System.Web.Extensions.dll /reference:Microsoft.CSharp.dll `
        "/out:$exe" "/resource:$imageFile,image.txt" `
        "/resource:$(Join-Path $root 'compose.managed.yaml'),compose.managed.yaml" `
        "/resource:$(Join-Path $root 'deploy/Caddyfile'),Caddyfile" `
        (Join-Path $PSScriptRoot 'SetupEngine.cs') (Join-Path $PSScriptRoot 'SetupWindow.cs')
    if ($LASTEXITCODE -ne 0) { throw 'Building Dueframe Setup failed.' }
    $check = Start-Process -FilePath $exe -ArgumentList '--self-test' -Wait -PassThru -WindowStyle Hidden
    if ($check.ExitCode -ne 0) { throw 'Dueframe Setup self-check failed.' }
    $hash = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLowerInvariant()
    [System.IO.File]::WriteAllText((Join-Path $out.FullName 'SHA256SUMS.txt'), "$hash  Dueframe-Setup.exe`n", [System.Text.Encoding]::ASCII)
    Write-Output $exe
}
finally {
    Remove-Item -LiteralPath $imageFile -ErrorAction SilentlyContinue
}
