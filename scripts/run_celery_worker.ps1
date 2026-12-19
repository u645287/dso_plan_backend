$env:APP_ROLE = "worker"
$env:DB_POOL_MAX = "2"
$env:DB_POOL_OVERFLOW = "1"
Set-Location $PSScriptRoot\..
.\.venv\Scripts\python.exe -m celery -A celery_instance.celery_app worker --loglevel=info --pool=threads --concurrency=4
