# Run the full test suite.
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
Set-Location $root
$py = "C:\Users\Vansh\AppData\Local\Programs\Python\Python312\python.exe"
if (-not (Test-Path -LiteralPath $py)) { $py = "python" }
& $py -m pytest -q
