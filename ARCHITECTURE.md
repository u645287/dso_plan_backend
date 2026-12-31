# 調度處計劃組業務系統架構規則

本文件是本系統的架構單一真相。後續開發（含 AI）必須遵守。骨架階段涵蓋登入、權限、專用庫、Timescale 示範、Celery 與兩課導覽殼。電源課已開放「機組管理」與「大修排程」兩項業務；資料課發電資料與電源課燃料計劃仍另開階段。

## 1. 系統定位

- 服務對象：台電調度處計劃組。
- 第一期業務範圍：
  - **資料課**：統籌全台發電電源實際發電資料（時序為主）。
  - **電源課**：燃料計劃、機組大修排程。目前已實作機組管理（管理單位、虛擬機組、實體機組、燃料、技術類別與多段生效期間）與大修排程（年度甘特圖與類 git 版本控制）。主燃料與次燃料記在虛擬機組（次燃料可空），實體機組沿用所屬虛擬機組的燃料，不另填。虛擬機組不設生效期間。本系統是管理單位／虛擬機組／實體機組／燃料主檔。GDIS 只作查詢來源，機組與對應皆手動建立。本期主檔收台電自有機組。管理單位種類有電廠、總管理處、購電整合：風力、光電、地熱歸再生能源處；水力歸管理電廠；儲能歸供電處。
- 本系統使用專用 PostgreSQL 資料庫 `dso_plan`，時序資料以 TimescaleDB hypertable 存放。
- 參考專案 `tpc_poc` 只沿用技術棧與後端資料夾分工；不搬業者、SSO、TOTP、公開站。

## 2. 倉庫配置

```
dso_plan/
  ARCHITECTURE.md
  .cursor/rules/architecture.mdc
  dso_plan_backend/
  dso_plan_frontend/
```

| 目錄 | 職責 |
|------|------|
| `dso_plan_backend` | FastAPI、Celery、遷移、SQL |
| `dso_plan_frontend` | React + TypeScript 網頁 |

## 3. 執行程序

本機 Windows 全自裝，不使用 Docker。同一套後端程式以 `APP_ROLE` 決定行程角色。

| 程序 | 角色 | 預設埠 | 認證 |
|------|------|--------|------|
| 前端 Vite | — | 3000 | 瀏覽器 |
| Web API | `APP_ROLE=web` | 8000 | 只收 Bearer JWT |
| Operator API | `APP_ROLE=operator` | 8100 | 只收 `X-API-KEY` |
| Celery Worker | — | — | — |
| Celery Beat | 全站只跑一份 | — | — |

規則：

- 未設或無效的 `APP_ROLE` 必須拒絕啟動。
- `APP_ROLE` 以行程環境變數注入，避免兩支 API 讀同一份 `.env` 搶角色。
- Web 行程收到 `X-API-KEY` 必須拒絕（`AUTH_METHOD_DENIED`）。
- Operator 行程不接受 JWT。
- API 行程不內嵌 Worker／Beat。
- Windows 上 FastAPI 使用 Selector event loop；Celery Worker 使用 `--pool=threads`。

## 4. 後端目錄職責

根目錄分層，禁止另起 `models/` ORM 或 `services/` 取代下列分工。

| 路徑 | 職責 |
|------|------|
| `app.py` | FastAPI 入口、CORS、例外、依 `APP_ROLE` 掛路由 |
| `config.py` | pydantic-settings 讀 `.env` |
| `api_response.py` | 統一信封與 `ApiError` |
| `security.py` | 密碼雜湊、JWT |
| `celery_instance.py` | Celery app |
| `database/manager.py` | SQLAlchemy Engine + raw SQL |
| `database/migrations/` | 編號遷移、manifest、`schema_migrations` |
| `repository/` | SQL 與業務邏輯 |
| `routers/` | HTTP 路由，不含 SQL |
| `schemas/` | Pydantic 請求／回應，`extra=forbid` |
| `dependencies/` | FastAPI Depends（認證授權） |
| `tasks/` | Celery 任務 |
| `schedulers/` | Beat 自 DB 重載排程 |
| `middleware/` | 限流、併發 |
| `logsetting/` | 日誌 |
| `assistant/` | 首頁助理：Ollama client、工具註冊表、編排器、提示詞、操作說明 |

呼叫方向：`routers` → `repository` → `database.manager`；助理為 `routers` → `assistant` → `repository`。Router 與 `assistant/` 都不得直接寫 SQL。

## 5. API 約定

- 前綴：`/api/v1`。
- 成功與失敗都回傳：

```json
{ "success": true, "message": "操作成功", "data": {}, "error_code": null }
```

- 唯一例外：`POST /assistant/conversations/{id}/messages` 回 `text/event-stream`。串流開始前的錯誤（權限、找不到對話、模型離線）仍回上述信封。
- 業務錯誤丟 `ApiError(status, message, error_code)`。
- JSON 欄位使用 `snake_case`。
- 健康檢查：`GET /health`（存活）、`GET /health/deps`（postgres／rabbitmq／timescaledb；失敗 503）。健康檢查不走 `/api/v1`。

## 6. 資料庫

- 引擎：PostgreSQL + TimescaleDB。
- 應用連線使用專用帳號 `dso_plan`，不用 `postgres` 超級使用者跑 API／Worker。
- 存取方式：SQLAlchemy 2 只負責連線池；SQL 一律 raw SQL，參數綁 `:name`。
- 同步 API：`query`／`execute`／`execute_returning`／`transaction`。
- 非同步 API：`aquery`／`aexecute`／`aexecute_returning`／`atransaction`。async engine 延遲建立。
- 連線時區：`Asia/Taipei`。
- 禁止引入 Declarative ORM Model。

### 6.1 TimescaleDB

- 只有連續時間軸上的量測或事件才建 hypertable。
- 帳號、角色、選單、API KEY、排程等關聯資料用一般表。
- 骨架階段只建示範表 `ts_demo_sample`，用來驗證寫入、查詢與 Operator API。
- 資料課正式發電表於業務階段再設計，不得把示範表當正式業務表擴充。
- `audit_logs` 是依時間追加的事件表，做成 hypertable：chunk 7 天，滿 7 天的 chunk 自動壓縮，超過 90 天的資料自動刪除。
- `outage_reflog` 是分支指標移動的追加事件，做成 hypertable：chunk 7 天，滿 7 天的 chunk 自動壓縮；不設保存期限，歷史不刪。

### 6.2 Migration

- 不用 Alembic。
- 入口：`python database/migrations/run.py`。
- `manifest.py` 是順序單一真相；腳本放 `steps/`，編號遞增，只新增不改已發布步驟。
- 每步成功後寫入 `schema_migrations`。已套用的 id 預設略過。
- 禁止 `DROP SCHEMA` 或整庫重建當升級手段。
- 資料表主鍵用從 1 起的 `BIGINT` 流水號。Refresh token 的 `jti` 仍用 UUID，避免被猜到。
- 新步驟必須可重跑（`IF NOT EXISTS` 或先檢查 `schema_migrations`）。

## 7. 認證與權限

### 7.1 JWT（Web）

- Access token 由前端放記憶體，請求帶 `Authorization: Bearer`。
- Refresh token 放 HttpOnly Cookie（名稱 `dso_plan_refresh_token`）。
- 密碼一律 Argon2id。
- 種子管理員首次登入 `must_change_password=true`，完成改密前只能打 `/auth/me`、`/auth/change-password`、`/auth/logout`。
- 連續失敗達上限則鎖定一段時間。

### 7.2 API KEY（Operator）

- Header：`X-API-KEY`。
- 資料庫只存 SHA-256，明文只在建立當下回傳一次。
- 可設生效區間、撤銷、IP 白名單。
- 權限來自該金鑰的 scopes。

### 7.3 RBAC

- 一帳一角色。種子角色為 `admin`、`data`、`power`，可再新增角色。
- 帳號綁角色，角色綁權限。選單與 API 依該帳號角色帶出的權限決定。
- 種子角色預設：`admin` 系統管理與兩課、`data` 只看資料課、`power` 只看電源課。
- 權限字串由角色帶出，路由用 `require_permission(...)`。
- 帳號、角色、權限的管理 API 需 `admin.users`；API KEY 管理需 `admin.api_keys`。

權限字串：

| 權限 | 說明 |
|------|------|
| `admin.users` | 帳號與角色 |
| `admin.api_keys` | API KEY |
| `data.view` | 資料課 |
| `power.view` | 電源課 |
| `demo.timeseries` | 示範時序（管理員與 Operator 金鑰） |
| `power.unit.manage` | 機組管理（管理單位、虛擬機組、實體機組、燃料、技術類別） |
| `power.outage.view` | 檢視大修排程作業與版本管控 |
| `power.outage.edit` | 編輯工作區、commit、在非 main 分支上建立分支與合併 |
| `power.outage.approve` | 建立年度、合併到 main、reset、tag、刪除分支 |
| `assistant.use` | 使用首頁助理 |

### 7.4 大修排程版本控制

- 每個年度是一個版本庫。commit 存完整快照（`snapshot JSONB`：大修方塊與備轉調整項），父節點以 `parents BIGINT[]` 記錄，合併 commit 有兩個父節點。舊版快照沒有調整項時視為沒有調整項。
- 分支與 tag 存在 `outage_ref`；分支指標每次移動都寫入 `outage_reflog`。reset 不刪除 commit。`outage_reflog` 為 hypertable，壓縮規則見 §6.1。
- 每位使用者在每個年度各有一份工作區（`outage_workspace`），自動存檔；commit 時帶 `expected_head`，分支已前進就回 `BRANCH_MOVED`。存檔與 commit 也帶工作區版本 `expected_version`，同一帳號另一個視窗已改過就回 `WORKSPACE_STALE`。
- 合併以共同祖先做逐方塊、逐調整項三方比對；兩邊改成不同結果，或合併後同機組／同一調整項名稱重疊都算衝突。
- 大修方塊掛實體機組。方塊的每一天都必須落在該實體機組的測試或商轉生效期間內；違規方塊存在時不能 commit 或 merge。
- 方塊可填檢修容量 `outage_mw` 與備註；容量留空代表整台實體機組停機，有值時不得超過方塊期間內的最小實體機組容量。
- 大修排程只安排自有且為電廠的機組。風力、光電、儲能不排大修，其餘自有電廠機組（含水力、抽蓄）都要排。依該段生效期間主燃料的 `fuel.outage_exempt` 判斷；該年生效期間的主燃料都不排大修的實體機組不出現在待排區，方塊也不能落在不排大修的期間。購電整合與民營電廠不進大修排程。
- 排程作業與版本管控的 `GET /power/outage/repos/{year}/units` 只回該年可排實體機組，以及目前工作區或該年任一版本方塊有引用到的實體機組。方塊驗證只載入方塊上的機組期間；備轉計算先排除待確認與全年免排機組。期間與方塊日期只解析一次，再依機組把容量掃進全年日期；名稱只載備轉用到的機組。機組資料沒變時重用已載入的期間與名稱。畫面可用網址或上次年度先載工作區；後端啟動時預載備轉用的機組期間與該年可排機組。同一年度、同一使用者在機組、版本或工作區沒變時重用可排機組清單。排程作業只抓分支清單，不先抓完整 log。
- `unit.review_pending=true` 的待確認虛擬機組，其下實體機組不進大修待排，也不能建立方塊。待確認理由記在 `unit.review_note`。
- 備轉容量率依年度需求情境計算。情境只保存負載、光電、風力與預設門檻，不跟 commit 綁在一起；複製情境只複製這些假設。調整項是工作區方塊，跟大修方塊一起存檔與 commit。公式為（供電能力 − 尖峰負載）÷ 尖峰負載，日尖峰與夜尖峰各算一次。供電能力＝當天可排大修實體機組的可用容量（`capacity_mw` 扣掉停機方塊）＋情境輸入的光電、風力出力＋當天涵蓋的調整項（日／夜 MW 可為負）。同一名稱的調整項不可重疊。風力、光電、儲能的裝置容量不計入；待確認虛擬機組底下的實體機組不計入。負載缺資料的日子不算備轉率。門檻預設 10%，低於門檻只警示，不擋存檔或 commit。

### 7.4.1 管理單位／虛擬機組／實體機組／燃料主檔與 GDIS 查詢

- 燃料維持 12 種；大修豁免與顏色看虛擬機組的主燃料。主燃料、次燃料記在虛擬機組。實體機組期間仍保存同一組燃料，供大修讀取，畫面不開放填寫。權屬由管理單位維護。虛擬機組記 `unit.review_pending`、`unit.review_note`、技術類別。人工勾選待確認時可自行填寫理由。取消待確認時清空理由。
- 原機組改稱虛擬機組，表仍為 `unit`。虛擬機組底下掛實體機組 `physical_unit`。大部分一對一；複循環一對多，實體機組就是 GT／ST。
- 虛擬機組填代碼、名稱、待確認、技術類別、主燃料與次燃料。虛擬機組不設生效期間、狀態與容量；容量由實體機組加總，狀態由底下實體機組的生效期間帶出。實體機組填代碼、名稱、期間、狀態、技術類別、容量，不填燃料。實體機組起日可空，空白代表從最早開始生效；迄日可空，空白代表持續。期間不可重疊。沒有期間紀錄就是未上線。管理單位不設生效期間。
- `unit.unit_code` 只當顯示碼。GDIS `UnitID`、`UnitNumber`、`UnitName` 與角色留在 `gdis_unit_link`，掛虛擬機組。`gdis_unit_id` 是主鍵；非空的 `gdis_unit_number` 全域唯一。刪除虛擬機組時對照列 `unit_id` 設為空，不刪對照。購電整合相同電號合併時，若兩筆 GDIS 的 `UnitNumber` 相同，留下那一側保留號碼，另一側仍掛 `UnitID`，對照號碼空白。
- 之後接實際數值時，來源鍵可能是 `UnitID`、`UnitNumber` 或電號。對應一律查 `gdis_unit_link` 或 `unit_meter.elec_id`，回推同一部虛擬機組。對不到任何鍵時進未對應清單，不猜、不自動建機組。
- 電號記在 `unit_meter.elec_id`，掛虛擬機組，一部可有多筆，一筆電號只屬於一部虛擬機組。
- 管理單位主檔不採 GDIS FACTORY。火力、核能、離島柴油仍一座實體廠一筆。風力、光電、地熱歸再生能源處。水力、抽蓄歸桂山、石門、卓蘭、大甲溪、萬大、明潭、大觀、高屏、蘭陽、東部發電廠。東興歸東部發電廠。儲能歸供電處。再生能源處與供電處是總管理處。
- GDIS 對照只留 `gdis_unit_link`。畫面可人工新增、修改、刪除對照；角色由 GDIS 自動判定，畫面只顯示、不可改。代碼與顯示為 `B` 發電、`L` 用電、`K` 轉直供、`C` 複循環組件、`T` 暫定。判定順序：第一層「其他」為暫定；抽蓄負載或電池負載為用電；第一層轉供或直供為轉直供；第三層複循環為複循環組件；其餘為發電。權限 `power.unit.manage`，寫入 `audit_logs`。不再上傳 JOIN 匯入，也不保留 `gdis_import_batch`、`gdis_path`、`gdis_unit_type`、`gdis_factory_map`。
- GDIS 同步工作台每日或按「立即同步」唯讀查 GDIS SQL Server，把對齊事項寫入 `gdis_sync_batch`／`gdis_sync_item`，確認前不改主檔。連線只放 `.env`；未設定或連不上時回明確狀態，不擋機組管理。`gdis_query.py` 只保留連線與讀取。舊的未註冊清單、IPP 草案與電廠差異端點回 410。
- 工作台一次掃描全部範圍。民營燃煤／燃氣與自有火力、水力、核能、抽蓄、離島柴油走電廠；風力、光電、地熱走再生能源處；自有儲能走供電處；其餘非電廠走購電整合。電廠只列出未對應與「GDIS 已無此對照」，不建檔、不改差異、不刪除。再生能源處、供電處、購電整合可確認新增、掛對照、差異與合併。對到多部或對不到可掛機組列為待人工。本系統有對照但 GDIS 找不到該 `UnitID` 只列出，不自動刪機組。
- 掛對照原則上只對電號。供電處自有儲能先對電號，沒有電號再以名稱去掉結尾「發電」「用電」對回。同電號合成一部。主檔候選留正式號，排除暫定與用電；發電、複循環組件、轉直供一起依留下規則競爭。一停一啟取啟用側；兩側都啟用取 CreateDate 較新的一側；其餘取較晚生效側。轉直供勝出時，差異與合併確認後可覆寫代碼、名稱、容量、期間。掛對照確認只加對照與必要電號，不改主檔。總管理處只要代碼還不是留下那一側的 `UnitNumber` 就列差異；確認差異、新增或合併後，代碼改成該 GDIS 號碼。購電儲能用電號進工作台並對電號掛回發電端。抽蓄負載屬電廠，只列未對應。
- 清單走伺服器分頁與搜尋，預設每頁 20 筆。同步當下把本系統與 GDIS 對照寫進 `current_payload`／`proposed_payload`，展開對照卡只讀這份明細，期間列出各段起迄與狀態。確認時只重讀這次項目牽涉的 GDIS 機組與電號，再依定案邏輯建檔、掛對照、覆寫或合併。差異確認會把縣市改成留下那一側的 GDIS 縣市，未知就空白。大修排程只安排自有且為電廠的機組，總管理處與購電整合的變更不影響大修排程。
- 第一層「其他」是上線前暫存號，對照角色為暫定。總管理處與購電整合進工作台；電廠只列未對應。尚未有正式號時仍先建檔並掛上暫存 `UnitID` 與 `UnitNumber`。正式號出現後，相同電號優先併回；沒有電號時，名稱結尾 `w` 與 `W` 視為相同再併回。主檔留下正式號，暫定號只保留對照。
- 機組管理清單走伺服器分頁。`GET /power/units` 與 `GET /power/management` 也只回分頁，不再一次吐出整表。搜尋用 trigram 索引。`GET /power/options/units` 只回搜尋後的少量選項，畫面用關鍵字挑選所屬機組。助理查機組先篩 id，再載需要的明細。`GET /power/pages/gdis-sync` 回同步清單分頁。
- 管理單位表為 `management`，主鍵 `management_id`。以 `management_kind` 區分：`plant` 電廠、`office` 總管理處、`purchase` 購電整合。電廠可國營或民營；總管理處只能國營；購電整合只能民營。問電廠只算 `plant`；問管理單位才三種都算；購電整合要點名才列入。
- 電廠仍手動建檔。總管理處與購電整合由 GDIS 同步工作台產生確認清單，確認後才寫入。GDIS 電號相同的案場合併成一部虛擬機組與一台實體機組；名稱、代碼、容量與期間取留下那一側。留下那一側不含暫定號。一停一啟取啟用側；兩側都啟用則取 CreateDate 較新的一側；其餘有商轉日用商轉日、否則用併聯日，空白視為較早。兩側都啟用且留下那一側沒有併聯日與商轉日時，起日寫入該筆 GDIS CreateDate。只有併聯日一律當商轉。`UnitInstall` 與 `UnitLimit` 都沒有大於 0 的值時容量寫 0。停用且沒有除役日時，迄日寫入該筆 GDIS 更新日期；停用且沒有起日時起日空白。縣市未知則縣市空白。汽電共生對不到燃料則主燃料空白。實體機組期間允許容量 0 與空白主燃料。

### 7.5 首頁助理

- 首頁 `/` 是對話式助理，串本機 Ollama（`OLLAMA_*` 設定）。只在 `APP_ROLE=web` 提供。對話只在首頁進行；離開首頁後請回首頁繼續問。換頁只由使用者按「前往」觸發。對話編號存在 `sessionStorage`，以分頁為單位，不存登入憑證。
- 模型只能呼叫 `assistant/tools.py` 白名單工具。送給模型的工具依使用者權限過濾，並依問題只送相關工具；執行前再檢查一次權限。每次提問可附目前畫面的 path、year、branch、unit_id，只當參考。`search_help` 啟動時預熱說明向量，查詢走非同步嵌入。
- 助理依工具與說明臨場回答。模型負責理解問法、選擇工具與組織文句；數字、名稱、日期與操作步驟只能來自這次工具結果，或 `search_help` 命中的說明。禁止為特定問句、特定機組、特定年度或評測題原文寫死回覆。使用者換說法、換對象或換日期時，仍走同一套工具與當下資料。
- 擴充查詢能力時，優先新增可帶參數的具名工具；具名工具答不到的交叉問題，才新增對應的助理唯讀檢視。操作步驟寫進 `assistant/help/*.md`，由 `search_help` 檢索。不要在提示詞、編排器或路由裡為單一業務問題寫固定答案。
- 新增或修改使用者可進入的功能模組時，同一批變更必須同步更新助理，不可只做頁面與 API。助理至少要能：依說明講清楚該功能的進入路徑、按鈕與步驟；依權限查詢該功能資料；對可開表單的新增或修改產生預設表單草稿。草稿只帶使用者已說出的欄位，其餘留空，請使用者按「前往填寫」後到表單補齊並儲存。草稿不可直接寫入。
- 操作說明的路徑、頁名、按鈕名稱必須與畫面原文一致，並標註所需權限。功能尚未開放時，說明與提示詞都寫明目前查不到，禁止模型自行補步驟或資料。不能代做的操作仍查說明，請使用者到該頁完成。
- 同步更新 `assistant/prompts.py` 的可查與可預覽範圍、`assistant/help/assistant.md`，以及 `eval/assistant_cases.yaml` 的問步驟、查資料、權限與預設表單題。
- `assistant/prompts.py` 與 `assistant/orchestrator.py` 只規範行為與補救。編排器可用句型判斷提醒模型呼叫工具，不可依問句直接產生最終回答。工具尚未查完、或該輪文字會被重查清掉時，不要把模型草稿送到畫面；只在確定採用該輪回答後才串流給使用者。
- `eval/assistant_cases.yaml` 只用於評測工具選擇、權限邊界與是否依工具結果回答。評測題不是答案庫；同一意圖應能接受不同問法。評測通過不代表可以把該題原文寫進程式。
- 允許受控 Text-to-SQL：模型只能對依權限開放的助理唯讀檢視寫單句 `SELECT`／`WITH`。不讓模型直接查實體表。SQL 由 `assistant/sql_guard.py` 檢查後，經 `repository/assistant_sql.py` 以唯讀交易執行。常見問題仍走具名查詢工具；複雜 JOIN 才走 `describe_schema` 與 `run_readonly_sql`。
- 支援思考的模型走 Ollama 原生 `/api/chat` 頂層 `think`，不放進 `options`。`qwen3.5`、`gemma4` 未指定時預設會思考；助理對簡單題送 `think=false` 秒回，交叉彙總或已呼叫 `describe_schema`／`run_readonly_sql` 時送 `think=true`。思考內容留在 `message.thinking`，不送到畫面；後續工具輪要把該欄位帶回。`OLLAMA_THINK=true` 時全程開啟思考。
- 正式環境資料不出機房：模型、嵌入、SQL、對話與評測都只在內網。開發用 Claude Code 也只打本機或內網模型。
- 工具結果截斷到 `ASSISTANT_MAX_ROWS` 筆，並強制移除密碼雜湊、金鑰雜湊、token 等欄位。送給模型的 JSON 再去掉畫面連結與空值；畫面表格仍用完整列。`list_units` 若先抽樣，仍回報真正總筆數與 truncated。SQL 查詢另強制 `LIMIT`、逾時與列數上限，禁止寫入、DDL、多語句與系統目錄。
- Ollama 若因工具 XML 解析失敗回 500，且該輪尚未送出任何文字，客戶端會重送一次。`qwen3.5` 這類錯誤實測是 `think=false` 觸發，重試時改開思考；只把 temperature 從 0.1 調到 0.3 不夠。上下文預設 `OLLAMA_NUM_CTX=16384`，避免工具結果把第二輪提示撐爆。啟動與 `/assistant/status` 預熱時必須帶同一個 `num_ctx`，否則第一次提問會因 runner 選項改變而重載模型。
- 工具不得有副作用；例如 `outage_vcs.aworkspace()` 會建立工作區，助理改用 `repository/assistant_queries.py` 的唯讀查詢。`propose_*` 也只驗證並產生預覽。
- 對話存 `assistant_conversation`／`assistant_message`（含 `proposals`），只有本人可讀寫；`assistant_purge` 排程刪除超過保存天數的對話。每次提問寫一筆 `audit_logs`（`assistant_ask`）。預覽確認、失敗或取消寫 `assistant_proposal`。
- 寫入只走使用者本人 JWT 呼叫既有 REST API。可確認的預覽：模型產生預覽 → 使用者確認。可開表單的功能：模型產生預設表單草稿，不追問細目；使用者按「前往填寫」後到表單補齊並儲存，草稿不可直接確認寫入。之後新增可開表單的寫入功能必須準備預設表單草稿。目前開放：管理單位／機組／燃料的新增與修改（不含刪除），以及大修工作區方塊的新增、移動、刪除（不自動 commit）。預覽卡可「到表單修改」。目前會產生預設表單草稿的是管理單位與機組新增。
- 確認預覽只接受使用者已說出的必要欄位；缺欄、範例字、對話未出現的猜測值一律失敗。表單草稿可把範例字清成空白。工具失敗回同一結構：原因、缺欄、可選項、下一步（`ask_user`／`lookup`／`search_help`／`open_page`）。不在預覽白名單的寫入先查操作說明。

## 8. Celery

- Broker：RabbitMQ（設定鍵名沿用 `RABIT_CONN`）。
- Result backend：同一套 PostgreSQL。
- Beat 以 `cron_jobs` 表為準，定期重載；表空時才用程式內建 `beat_schedule`。
- 長任務需防重入。
- Worker／Beat 使用小連線池，不得沿用 Web 池大小。

## 9. 前端

- React + Vite + TypeScript + Tailwind + 必要的 shadcn 元件。
- 視覺採新粗野主義：墨黑粗框、硬陰影、警示黃主色、零圓角。
- 本機 `VITE_API_BASE_URL=/api/v1`，Vite 將 `/api` proxy 到 `http://127.0.0.1:8000`，以便帶 refresh Cookie。
- Access token 不寫入 localStorage／sessionStorage。
- 路由至少包含：登入、強制改密、殼層、資料課佔位、電源課的大修排程（排程作業／版本管控）與管理單位與機組、帳號權限、API KEY 管理。
- 區域情境存在 `region_scenario`，每個情境有自己的 `region`。所有情境共用 `county` 縣市主檔，`scenario_county` 記錄各情境中縣市所屬區域；沒有對應記錄代表未分配。初始情境「國發會區域」依國家發展委員會《都市及區域發展統計彙編》建立。情境可複製或從空白建立，至少保留一個。預設情境以 `region_scenario.is_default` 標記，無法刪除；「縣市」分頁只顯示預設情境的區域歸屬。
- 管理單位記錄廠址縣市 `county` 與引接縣市 `grid_county`，並以外鍵參照縣市主檔。引接縣市預設與廠址縣市相同，不同時必須保存 `grid_county_reason`。廠址區域與引接區域依各情境推算。
- 管理單位與機組顯示虛擬機組待確認。點虛擬機組列可展開或收合底下實體機組，同時只展開一列；點實體機組列不展開收合。列上的編輯、刪除只執行該動作。展開後可在實體機組旁編輯或刪除；沒有實體機組時，以及最後一台實體機組下方，可按「新增實體機組」。實體機組視窗立即儲存，視窗內不提供刪除。虛擬機組視窗只維護基本資料、電號與 GDIS 對應，不設生效期間。新增虛擬機組不會自動建立實體機組，儲存後該列展開。容量顯示已儲存實體機組加總；清單狀態由底下實體機組帶出。實體機組仍維護生效期間、狀態與容量，燃料沿用虛擬機組。刪除虛擬機組會一併刪除未被大修使用的實體機組。另有技術類別與「GDIS同步」。同步只讀 GDIS 並產生待確認清單；確認寫入仍一次寫入虛擬機組與實體機組。電廠未對應與待人工只列出並可前往機組。待確認機組的編輯彈跳視窗右側以便利貼顯示待確認理由，便利貼不佔用彈跳視窗內部空間。管理單位清單可依種類、所屬、廠址縣市與電網並聯篩選。機組清單可依狀態、種類、所屬、技術類別、主燃料、廠址縣市、電網並聯、風力場址、管理單位與待確認篩選。搜尋可比對任一 `UnitID`、`UnitNumber`、電號、`unit_code` 與名稱。
- 側欄選單為 `menu.parent_key` 父子樹，可多層（例如電源課 › 大修排程 › 排程作業）；父項沒有 `path`，可展開收合，沒有可見子項的父項不顯示。整個側欄可收合，狀態存在瀏覽器 localStorage。
- 殼層頂部 header 右側放登入者資訊、「重設密碼」（呼叫 `/auth/change-password`，需輸入目前密碼）與「登出」。
- 甘特圖與版本樹狀圖用 React 加 SVG 自繪，顏色一律取自燃料管理表 `fuel`。
- 選單依 `/auth/me` 的角色與權限渲染；前端隱藏不能取代後端授權。

## 10. 稽核

`audit_logs` 至少記錄：登入成功／失敗、登出、改密、帳號異動、角色指派、API KEY 建立／撤銷、助理提問。此表為 Timescale hypertable，壓縮與 90 天保存期限見 §6.1。

## 11. 設定與機密

- 機密只放 `.env`，提交 `.env.example`。
- 不把密碼、JWT secret、API KEY 明文寫進程式或文件。
- 本機 `.env` 使用縮小連線池。

## 12. 測試

後端 pytest 至少覆蓋：健康檢查、登入／鎖定／強制改密、課別權限、遷移清單與 `schema_migrations`、API KEY、示範時序。

## 13. 本階段不做

- 發電資料彙總、燃料計劃的真實資料模型與作業畫面
- 大修排程的匯出 Excel／PDF、送審簽核流程、跨機組限制規則
- SSO、TOTP
- Docker
- 正式 NSSM 部署稿
