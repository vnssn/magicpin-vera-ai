# Securely save your Groq API key to .env (not committed, not printed).
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$secure = Read-Host "Paste your Groq API key" -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
if (-not $plain -or -not $plain.StartsWith("gsk_")) {
    throw "That does not look like a Groq key (expected gsk_...)."
}
@(
    "GROQ_API_KEY=$plain",
    "GROQ_MODEL=llama-3.1-8b-instant",
    "VERA_USE_LLM=1"
) | Set-Content -LiteralPath ".env" -Encoding utf8
Write-Host "Saved Groq key to .env. Do not commit this file."
