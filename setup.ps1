# One-command setup for a fresh PowerShell session.
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
Set-Location $root

$pyRoot = "C:\Users\Vansh\AppData\Local\Programs\Python\Python312"
$py = Join-Path $pyRoot "python.exe"
$scripts = Join-Path $pyRoot "Scripts"
if (Test-Path -LiteralPath $py) {
    $env:Path = "$pyRoot;$scripts;$env:Path"
} else {
    $py = "python"
}

Write-Host "Python: $(& $py --version)"
Write-Host "Installing requirements ..."
& $py -m pip install -r requirements.txt

Write-Host "Generating expanded dataset ..."
& $py dataset/generate_dataset.py --seed-dir dataset --out .generated/expanded

Write-Host "Building submission.jsonl ..."
& $py scripts/build_submission.py

Write-Host "Running tests ..."
& $py -m pytest -q

Write-Host ""
Write-Host "Setup complete. Start the service with: .\run.ps1"
