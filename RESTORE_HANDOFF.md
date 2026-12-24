# 內網開發機：backup 傾印交接

把下面整段交給這台開發機上的助理或操作者。資料庫傾印不在 git 裡，需另外從內網帶來。

```text
這台是 dso_plan 的內網開發機，可以連 GDIS。請依下列說明處理帶來的 backup，不要把傾印、.env、對話或資料庫內容交給任何需要連外的模型服務，也不要把 dump 加進 git。

【這些檔案是什麼】
來源機已把目前的專用庫 dso_plan 整庫匯出，格式是 PostgreSQL custom dump（pg_dump -Fc --no-owner --no-acl）。用途是讓這台開發機直接接上同一份資料，繼續做虛擬機組／實體機組與 GDIS 未註冊清單開發。這不是遷移腳本，也不是要你重跑種子資料。

程式碼在兩個倉庫：
- 後端 https://github.com/u645287/dso_plan_backend
- 前端 https://github.com/u645287/dso_plan_frontend
兩邊都要更新到含虛擬機組／實體機組的版本。架構說明見後端倉庫的 ARCHITECTURE.md。

請先找到這些 backup 檔案（不在 git，通常在來源機帶來的 backups 目錄）：
- dso_plan_20261224_141635.dump          資料庫傾印
- dso_plan_20261224_141635.dump.sha256   校驗碼
- dso_plan_20261224_141635.dump.log      匯出日誌（可有 Timescale continuous_agg 循環外鍵警告，屬正常）
- RESTORE.txt                            還原步驟（若有一併帶來）

傾印內容：
- PostgreSQL 18.6、TimescaleDB 2.32.0
- 遷移已套用到 040（schema_migrations 共 40 筆）
- 虛擬機組 unit = 226
- 實體機組 physical_unit = 194
- GDIS 對應 gdis_unit_link = 334
- hypertable：audit_logs、outage_reflog、ts_demo_sample
- 另含帳號、權限、大修版本、refresh token、助理對話

SHA256 必須等於：
1245e9421013e3f8f40467ddba68e4e143ebc165a14cba3eaa4790dda008fe9e

【你要做的事】
1. 確認這台已安裝 PostgreSQL 18，且已載入 TimescaleDB（建議 2.32）。
2. 用 SHA256 核對 dump，不符就停止，不要還原。
3. 建立專用角色與空白庫，名稱都是 dso_plan。應用程式之後只用 dso_plan 連線，不用 postgres 超級使用者跑 API。
4. 還原到空白庫。若這台已經跑過遷移或已有舊資料，先重建空庫再還原，不要疊在舊資料上。禁止用 DROP SCHEMA 當日常遷移手段；這次是整庫還原到空庫。
5. 還原必須走 Timescale 流程：
   - SELECT timescaledb_pre_restore('dso_plan');
   - pg_restore -h 127.0.0.1 -p 5432 -U dso_plan -d dso_plan --no-owner --no-acl --verbose <dump路徑>
   - SELECT timescaledb_post_restore('dso_plan');
   若 pg_restore 因 continuous_agg 循環外鍵失敗，再加 --disable-triggers 重跑。
6. 還原後核對：
   - schema_migrations 最大 id = 040，筆數 = 40
   - unit = 226
   - physical_unit = 194
   - gdis_unit_link = 334
   - hypertables 含 audit_logs、outage_reflog、ts_demo_sample
7. 不要再對已還原的庫重跑 001–040 遷移。還原後 schema 已是現行版本。
8. 在這台從 .env.example 新建 .env，填這台自己的 PLAN_HOST／PLAN_PORT／PLAN_DBNAME／PLAN_USER／PLAN_PASSWORD。不要複製來源機的 .env。
9. 這台能連 GDIS，所以在這台 .env 填 GDIS_HOST、GDIS_PORT、GDIS_DB、GDIS_USER、GDIS_PASSWORD。GDIS 只做唯讀查詢，不要做上傳匯入。帳密只放 .env。
10. 啟動後端與前端後，到「電廠機組管理 › 未註冊清單」按重查，確認能查 GDIS，且狀態是已設定、可連線。未設定或連不上時應顯示明確狀態，不擋機組管理。

【不要做的事】
- 不要把 dump 或正式資料貼進對話、雲端或 git。
- 不要用來源機 .env。
- 不要在還原完成前對空庫亂建資料。
- 不要把 GDIS 改回匯入流程。
- 待確認的大觀提案不要擅自確認。

做完請回報：SHA256 是否相符、還原是否成功、上述核對數字、.env 是否已在這台新建、GDIS 重查結果。
```
