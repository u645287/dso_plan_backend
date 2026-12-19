$env:APP_ROLE = "web"
$env:API_PORT = "8000"
Set-Location $PSScriptRoot\..
.\.venv\Scripts\python.exe app.py
