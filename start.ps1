param([int]$Port = 8765)
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
if (-not (Test-Path -LiteralPath '.venv/Scripts/python.exe')) {
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        uv sync --frozen
    } else {
        py -m uv sync --frozen
    }
}
Write-Host "Agent Workbench: http://127.0.0.1:$Port"
& '.venv/Scripts/python.exe' -m uvicorn workbench.app:app --host 127.0.0.1 --port $Port
