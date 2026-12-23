[CmdletBinding()]
param(
    [string]$Profile = "vera",
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
Set-Location $ProjectRoot
$infoPath = Join-Path $PSScriptRoot "deployment.json"
if (-not (Test-Path -LiteralPath $infoPath)) { throw "No deployment.json found. Nothing to destroy." }
$info = Get-Content -LiteralPath $infoPath -Raw | ConvertFrom-Json

if (-not (Get-Command aws -ErrorAction SilentlyContinue)) { throw "AWS CLI is not on PATH." }
$env:AWS_PROFILE = $Profile
$env:AWS_PAGER = ""

Write-Host "This will terminate:" -ForegroundColor Yellow
Write-Host "  Instance: $($info.instance_id) ($($info.public_ip))"
Write-Host "  Region:   $($info.region)"
Write-Host "  Group:    $($info.security_group_id)"
Write-Host ""
if (-not $Force) {
    $answer = Read-Host "Type DESTROY to terminate the EC2 instance"
    if ($answer -ne "DESTROY") { throw "Cancelled." }
}

& aws ec2 terminate-instances --instance-ids $info.instance_id --region $info.region | Out-Null
& aws ec2 wait instance-terminated --instance-ids $info.instance_id --region $info.region
Write-Host "Instance terminated."

$sgOutput = & aws ec2 delete-security-group --group-id $info.security_group_id --region $info.region 2>&1
if ($LASTEXITCODE -ne 0) { Write-Warning "Security group not deleted: $sgOutput" }

if ($info.key_name) {
    $keyOutput = & aws ec2 delete-key-pair --key-name $info.key_name --region $info.region 2>&1
    if ($LASTEXITCODE -ne 0) { Write-Warning "Key pair not deleted: $keyOutput" }
}

Write-Host "AWS resources for Vera have been removed." -ForegroundColor Green
Write-Host "The local key file was kept at: $($info.key_path)"
