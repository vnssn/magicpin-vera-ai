[CmdletBinding()]
param(
    [string]$Region = "ap-southeast-2",
    [string]$Profile = "vera",
    [string]$InstanceType = "t3.micro",
    [string]$TeamName = "",
    [string]$TeamMembers = "",
    [string]$ContactEmail = "",
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
Set-Location $ProjectRoot

if (-not (Get-Command aws -ErrorAction SilentlyContinue)) {
    throw "AWS CLI is not on PATH. Open a new PowerShell window after installing it."
}

$env:AWS_PROFILE = $Profile
$env:AWS_PAGER = ""

Write-Host "Checking AWS credentials for profile '$Profile'..." -ForegroundColor Cyan
$identity = & aws sts get-caller-identity --region $Region --output json 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "AWS credentials are not configured. Run: aws configure --profile $Profile"
}
Write-Host $identity

if (-not $TeamName) { $TeamName = Read-Host "Team name" }
if (-not $TeamMembers) { $TeamMembers = Read-Host "Team members (comma-separated)" }
if (-not $ContactEmail) { $ContactEmail = Read-Host "Contact email" }
$TeamName = $TeamName -replace "[\r\n]", " "
$TeamMembers = $TeamMembers -replace "[\r\n]", " "
$ContactEmail = $ContactEmail -replace "[\r\n]", " "

Write-Host ""
Write-Host "This will create:" -ForegroundColor Yellow
Write-Host "  - One t3.micro EC2 instance in $Region"
Write-Host "  - One 8 GB EBS volume"
Write-Host "  - One security group with ports 22 and 8080"
Write-Host "  - One SSH key pair"
Write-Host ""
Write-Host "AWS Free Tier is time-limited and can still create charges (public IPv4, storage, data transfer)." -ForegroundColor Yellow
Write-Host "Set an AWS Budget alert before continuing." -ForegroundColor Yellow
Write-Host ""
if (-not $Force) {
    $answer = Read-Host "Type DEPLOY to continue"
    if ($answer -ne "DEPLOY") { throw "Cancelled." }
}

$myIp = (Invoke-WebRequest -UseBasicParsing "https://checkip.amazonaws.com").Content.Trim()
Write-Host "Current public IP for SSH: $myIp"

$vpcId = & aws ec2 describe-vpcs --filters "Name=is-default,Values=true" --query "Vpcs[0].VpcId" --output text --region $Region
if (-not $vpcId -or $vpcId -eq "None") { throw "No default VPC found in $Region. Create a default VPC or use another region." }
$subnetId = & aws ec2 describe-subnets --filters "Name=vpc-id,Values=$vpcId" "Name=default-for-az,Values=true" --query "Subnets[0].SubnetId" --output text --region $Region
if (-not $subnetId -or $subnetId -eq "None") { throw "No default subnet found in the default VPC." }

$sgId = & aws ec2 describe-security-groups --filters "Name=group-name,Values=vera-ec2-sg" "Name=vpc-id,Values=$vpcId" --query "SecurityGroups[0].GroupId" --output text --region $Region
if (-not $sgId -or $sgId -eq "None") {
    $sgId = & aws ec2 create-security-group --group-name "vera-ec2-sg" --description "Vera judge API" --vpc-id $vpcId --query "GroupId" --output text --region $Region
}

function Add-IngressRule([int]$Port, [string]$Cidr) {
    $output = & aws ec2 authorize-security-group-ingress --group-id $sgId --protocol tcp --port $Port --cidr $Cidr --region $Region 2>&1
    if ($LASTEXITCODE -ne 0 -and ($output -notmatch "InvalidPermission.Duplicate")) {
        Write-Warning "Could not add port $Port rule: $output"
    }
}
Add-IngressRule 22 "$myIp/32"
Add-IngressRule 8080 "0.0.0.0/0"

$keyName = "vera-ec2-key"
$keyPath = Join-Path $PSScriptRoot "vera-ec2-key.pem"
$existingKey = & aws ec2 describe-key-pairs --key-names $keyName --query "KeyPairs[0].KeyName" --output text --region $Region 2>$null
if ((Test-Path -LiteralPath $keyPath) -and $existingKey -eq $keyName) {
    Write-Host "Using existing key: $keyPath"
} else {
    $keyName = "vera-ec2-key-" + (Get-Date -Format "yyyyMMddHHmmss")
    $material = & aws ec2 create-key-pair --key-name $keyName --query "KeyMaterial" --output text --region $Region
    $material | Set-Content -LiteralPath $keyPath -Encoding ascii
    icacls.exe $keyPath /inheritance:r | Out-Null
    icacls.exe $keyPath /grant:r "$($env:USERNAME):(R)" | Out-Null
    Write-Host "Created key pair: $keyName"
}

$amiId = & aws ec2 describe-images --owners amazon --filters "Name=name,Values=al2023-ami-2023.*-x86_64" "Name=state,Values=available" "Name=architecture,Values=x86_64" --query "sort_by(Images, &CreationDate)[-1].ImageId" --output text --region $Region
if (-not $amiId -or $amiId -eq "None") { throw "Could not find an Amazon Linux 2023 AMI in $Region." }

$userDataPath = Join-Path $PSScriptRoot "user-data.sh"
$userDataUri = "file://" + ($userDataPath -replace "\\", "/")

Write-Host "Launching $InstanceType instance..." -ForegroundColor Cyan
$instanceId = & aws ec2 run-instances --image-id $amiId --instance-type $InstanceType --key-name $keyName --security-group-ids $sgId --subnet-id $subnetId --associate-public-ip-address --user-data $userDataUri --tag-specifications 'ResourceType=instance,Tags=[{Key=Name,Value=Vera}]' --query "Instances[0].InstanceId" --output text --region $Region
if (-not $instanceId -or $instanceId -eq "None") { throw "EC2 launch failed." }
Write-Host "Instance: $instanceId"

& aws ec2 wait instance-running --instance-ids $instanceId --region $Region
& aws ec2 wait instance-status-ok --instance-ids $instanceId --region $Region
$publicIp = & aws ec2 describe-instances --instance-ids $instanceId --query "Reservations[0].Instances[0].PublicIpAddress" --output text --region $Region
if (-not $publicIp -or $publicIp -eq "None") { throw "Instance has no public IP." }
Write-Host "Public IP: $publicIp"

Write-Host "Waiting for SSH..." -ForegroundColor Cyan
$sshReady = $false
$deadline = (Get-Date).AddMinutes(5)
while ((Get-Date) -lt $deadline) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $client.Connect($publicIp, 22)
        $sshReady = $true
        $client.Close()
        break
    } catch {
        Start-Sleep -Seconds 5
    } finally {
        $client.Dispose()
    }
}
if (-not $sshReady) { throw "SSH did not become reachable. Check the security group and instance status." }

$tempDir = Join-Path $env:TEMP ("vera-deploy-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $tempDir -Force | Out-Null
$archive = Join-Path $tempDir "vera.tar.gz"
Write-Host "Packaging project..." -ForegroundColor Cyan
Push-Location $ProjectRoot
try {
    & tar.exe -czf $archive --exclude=.tools --exclude=.git --exclude=__pycache__ --exclude=.pytest_cache --exclude=.env --exclude=submission-a.jsonl --exclude=submission-b.jsonl --exclude=deploy/aws/vera-ec2-key.pem --exclude=deploy/aws/deployment.json .
} finally {
    Pop-Location
}
if (-not (Test-Path -LiteralPath $archive)) { throw "Could not create deployment archive." }

Write-Host "Copying project to EC2..." -ForegroundColor Cyan
& scp.exe -i $keyPath -o StrictHostKeyChecking=no $archive "ec2-user@${publicIp}:/home/ec2-user/vera.tar.gz"
if ($LASTEXITCODE -ne 0) { throw "SCP failed." }

$envText = @(
    "TEAM_NAME=$TeamName",
    "TEAM_MEMBERS=$TeamMembers",
    "CONTACT_EMAIL=$ContactEmail",
    "VERA_MODEL=rule-based-context-composer",
    "VERA_VERSION=1.0.0",
    "SUBMITTED_AT=$((Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'))"
) -join "`n"
$envText += "`n"
$envText | & ssh.exe -i $keyPath -o StrictHostKeyChecking=no "ec2-user@$publicIp" "cat > /home/ec2-user/vera.env"
if ($LASTEXITCODE -ne 0) { throw "Could not write environment file on EC2." }

$remoteScript = @"
set -e
for i in `$(seq 1 60); do
  if command -v docker >/dev/null 2>&1 && sudo systemctl is-active --quiet docker; then break; fi
  sleep 5
done
command -v docker >/dev/null 2>&1 || { echo "Docker did not install"; exit 1; }
rm -rf /home/ec2-user/vera
mkdir -p /home/ec2-user/vera
tar -xzf /home/ec2-user/vera.tar.gz -C /home/ec2-user/vera
cd /home/ec2-user/vera
sudo docker build -t vera .
sudo docker rm -f vera || true
sudo docker run -d --name vera --restart unless-stopped -p 8080:8080 --env-file /home/ec2-user/vera.env vera
sudo docker ps --filter name=vera
"@
Write-Host "Building and starting Vera on EC2..." -ForegroundColor Cyan
$remoteScript | & ssh.exe -i $keyPath -o StrictHostKeyChecking=no "ec2-user@$publicIp" "bash -s"
if ($LASTEXITCODE -ne 0) { throw "Remote Docker build/run failed. Check: ssh -i `"$keyPath`" ec2-user@$publicIp `"sudo docker logs vera`"" }

$url = "http://$publicIp:8080"
Write-Host "Waiting for Vera to answer..." -ForegroundColor Cyan
$healthy = $false
for ($i = 0; $i -lt 60; $i++) {
    try {
        $response = Invoke-WebRequest -UseBasicParsing "$url/v1/healthz" -TimeoutSec 5
        if ($response.StatusCode -eq 200) { $healthy = $true; break }
    } catch {
        Start-Sleep -Seconds 5
    }
}
if (-not $healthy) { throw "Vera did not become healthy. Check: ssh -i `"$keyPath`" ec2-user@$publicIp `"sudo docker logs vera`"" }

$deployment = [ordered]@{
    region = $Region
    instance_id = $instanceId
    public_ip = $publicIp
    key_name = $keyName
    key_path = $keyPath
    security_group_id = $sgId
    url = $url
    created_at = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
}
$deployment | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $PSScriptRoot "deployment.json") -Encoding utf8

Remove-Item -LiteralPath $tempDir -Recurse -Force -ErrorAction SilentlyContinue

Write-Host ""
Write-Host "Vera is live." -ForegroundColor Green
Write-Host "Health:   $url/v1/healthz"
Write-Host "Metadata: $url/v1/metadata"
Write-Host "Chat:     $url/chat"
Write-Host "Docs:     $url/docs"
Write-Host ""
Write-Host "Save this URL for submission. To destroy the instance later:" -ForegroundColor Yellow
Write-Host "  .\deploy\aws\destroy-ec2.ps1 -Profile $Profile"
