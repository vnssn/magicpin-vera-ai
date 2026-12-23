[CmdletBinding()]
param([string]$Profile = "vera")
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
Set-Location $root
$infoPath = Join-Path $PSScriptRoot "deployment.json"
if (-not (Test-Path -LiteralPath $infoPath)) { throw "deployment.json not found" }
$info = Get-Content -LiteralPath $infoPath -Raw | ConvertFrom-Json
if (-not (Test-Path -LiteralPath ".env")) { throw "Create .env with GROQ_API_KEY first (run .\\set-groq-key.ps1)" }
$keyLine = Get-Content -LiteralPath ".env" | Where-Object { $_ -match '^\s*GROQ_API_KEY\s*=\s*\S+' }
if (-not $keyLine) { throw ".env does not contain GROQ_API_KEY" }

$tempDir = Join-Path $env:TEMP ("vera-redeploy-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $tempDir -Force | Out-Null
$archive = Join-Path $tempDir "vera.tar.gz"
Push-Location $root
try {
    & tar.exe -czf $archive --exclude=.tools --exclude=.git --exclude=__pycache__ --exclude=.pytest_cache --exclude=.env --exclude=submission-a.jsonl --exclude=submission-b.jsonl --exclude=deploy/aws/vera-ec2-key.pem --exclude=deploy/aws/deployment.json .
} finally {
    Pop-Location
}

Write-Host "Uploading updated code to $($info.public_ip)..."
& scp.exe -i $info.key_path -o StrictHostKeyChecking=no $archive "ec2-user@$($info.public_ip):/home/ec2-user/vera.tar.gz"
if ($LASTEXITCODE -ne 0) { throw "SCP failed" }

Write-Host "Updating Groq env on EC2..."
Get-Content -LiteralPath ".env" -Raw | & ssh.exe -i $info.key_path -o StrictHostKeyChecking=no "ec2-user@$($info.public_ip)" "grep -vE '^(GROQ_|VERA_USE_LLM|VERA_MODEL)' /home/ec2-user/vera.env > /tmp/vera.env; cat >> /tmp/vera.env; mv /tmp/vera.env /home/ec2-user/vera.env"
if ($LASTEXITCODE -ne 0) { throw "Could not update EC2 env" }

Write-Host "Rebuilding and restarting Vera..."
$remote = @"
set -e
rm -rf /home/ec2-user/vera
mkdir -p /home/ec2-user/vera
tar -xzf /home/ec2-user/vera.tar.gz -C /home/ec2-user/vera
cd /home/ec2-user/vera
sudo docker build -t vera:latest .
sudo docker rm -f vera || true
sudo docker run -d --name vera --restart unless-stopped -p 8080:8080 --env-file /home/ec2-user/vera.env vera:latest
sudo docker ps --filter name=vera
"@
$remote | & ssh.exe -i $info.key_path -o StrictHostKeyChecking=no "ec2-user@$($info.public_ip)" "bash -s"
if ($LASTEXITCODE -ne 0) { throw "Remote rebuild failed" }

Start-Sleep -Seconds 5
$healthUrl = "$($info.url)/v1/healthz"
$ok = $false
for ($i = 0; $i -lt 30; $i++) {
    try {
        $r = Invoke-WebRequest -UseBasicParsing $healthUrl -TimeoutSec 8
        if ($r.StatusCode -eq 200) { $ok = $true; break }
    } catch { Start-Sleep -Seconds 3 }
}
if (-not $ok) { throw "Health check failed after redeploy" }
Write-Host "Redeploy complete. URL unchanged: $($info.url)" -ForegroundColor Green
Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction SilentlyContinue
