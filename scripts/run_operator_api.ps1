$env:APP_ROLE = "operator"
$env:API_PORT = "8100"
Set-Location $PSScriptRoot\..
.\.venv\Scripts\python.exe app.py
