# Start a free Cloudflare Quick Tunnel for http://localhost:8080.
# Keep this window open while the judge is using the public URL.
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
Set-Location $root

$tools = Join-Path $root ".tools"
$exe = Join-Path $tools "cloudflared.exe"
if (-not (Test-Path -LiteralPath $exe)) {
    New-Item -ItemType Directory -Path $tools -Force | Out-Null
    Write-Host "Downloading cloudflared..."
    Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe" -OutFile $exe
}

Write-Host "Starting public tunnel to http://localhost:8080 ..."
Write-Host "Copy the https://....trycloudflare.com URL printed below."
& $exe tunnel --url http://localhost:8080 --no-autoupdate
