# 資料庫遷移

入口：

```bash
python database/migrations/run.py --list
python database/migrations/run.py --all
python database/migrations/run.py --only 008
```

- `manifest.py` 是順序單一真相。
- 已套用步驟寫入 `schema_migrations`，預設略過。
- 只新增編號腳本，不改已發布步驟。
- 禁止整庫 `DROP SCHEMA` 重建。
