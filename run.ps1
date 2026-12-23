# Run the Vera FastAPI service.
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
Set-Location $root
$py = "C:\Users\Vansh\AppData\Local\Programs\Python\Python312\python.exe"
if (-not (Test-Path -LiteralPath $py)) { $py = "python" }
Write-Host "Starting Vera on http://0.0.0.0:8080 ..."
& $py -m uvicorn bot:app --host 0.0.0.0 --port 8080
