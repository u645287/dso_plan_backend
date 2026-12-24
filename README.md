# 計劃組後端

架構規則見本倉庫 [`ARCHITECTURE.md`](ARCHITECTURE.md)。從內網來源機帶來的資料庫傾印，還原步驟見 [`RESTORE_HANDOFF.md`](RESTORE_HANDOFF.md)。傾印檔本身不進 git。

## 啟動

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python database/migrations/run.py --all
.\scripts\run_web_api.ps1
.\scripts\run_operator_api.ps1
.\scripts\run_celery_worker.ps1
.\scripts\run_celery_beat.ps1
```

種子帳號：`admin`／`data01`／`power01`，初始密碼 `Admin@ChangeMe1`，首次登入須改密。

## 測試

```powershell
$env:APP_ROLE="web"
.\.venv\Scripts\pytest.exe -q
```
