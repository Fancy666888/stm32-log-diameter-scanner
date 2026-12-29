$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
& py -3.11 -m venv .venv
if ($LASTEXITCODE -ne 0) { throw 'Please install Python 3.11 x64 with the py launcher.' }
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed; check the network and retry.' }
& .\.venv\Scripts\python.exe -m pip check
if ($LASTEXITCODE -ne 0) { throw 'Dependency validation failed.' }
Write-Host 'Ready: .\.venv\Scripts\python.exe main.py --simulate'
