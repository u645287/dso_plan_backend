"""遷移清單（單一真相）。run.py 依此順序執行 steps/ 內腳本。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

STEPS_DIR = Path(__file__).resolve().parent / "steps"


@dataclass(frozen=True)
class MigrationStep:
    id: str
    filename: str
    summary: str = ""

    @property
    def path(self) -> Path:
        return STEPS_DIR / self.filename


MIGRATIONS: tuple[MigrationStep, ...] = (
    MigrationStep("001", "001_schema_migrations.py", "schema_migrations 紀錄表"),
    MigrationStep("002", "002_auth_rbac.py", "帳號、角色、權限"),
    MigrationStep("003", "003_menu.py", "選單"),
    MigrationStep("004", "004_refresh_token.py", "refresh token"),
    MigrationStep("005", "005_api_key.py", "API KEY"),
    MigrationStep("006", "006_cron_jobs.py", "cron_jobs 與示範排程"),
    MigrationStep("007", "007_audit_logs.py", "audit_logs"),
    MigrationStep("008", "008_timescale_demo.py", "Timescale 示範 hypertable"),
    MigrationStep("009", "009_seed.py", "種子角色、權限、選單、帳號"),
    MigrationStep("010", "010_rbac_manage.py", "角色與權限管理欄位"),
    MigrationStep("011", "011_menu_tree.py", "選單改為父子樹，系統管理為父項"),
    MigrationStep("012", "012_power_units.py", "燃料管理、電廠、機組與生效期間"),
    MigrationStep("013", "013_outage_vcs.py", "大修排程版本庫、commit、ref、reflog、工作區"),
    MigrationStep("014", "014_power_menu.py", "電源課選單與大修排程權限"),
    MigrationStep("015", "015_fuel_outage_exempt.py", "燃料加上不排大修旗標（風力、光電、儲能）"),
    MigrationStep("016", "016_unit_secondary_fuel.py", "機組燃料改為主燃料加次燃料，移除 unit_fuel"),
    MigrationStep("017", "017_power_menu_group.py", "電源課選單改為三層：大修排程（排程作業、版本管控）、電廠機組管理"),
    MigrationStep("018", "018_audit_logs_hypertable.py", "audit_logs 改為 hypertable，7 天壓縮、保留 90 天"),
    MigrationStep("019", "019_outage_reflog_hypertable.py", "outage_reflog 改為 hypertable，7 天壓縮、不自動刪除"),
    MigrationStep("020", "020_assistant.py", "首頁助理對話與訊息表"),
    MigrationStep("021", "021_assistant_permission.py", "assistant.use 權限與清除過期對話排程"),
    MigrationStep("022", "022_assistant_proposal.py", "助理訊息加上變更預覽（proposals）"),
    MigrationStep("023", "023_gdis_registration.py", "機組所有權、運轉型式、待確認與 GDIS 對照"),
    MigrationStep("024", "024_gdis_factory_map_plant.py", "GDIS 電廠歸戶允許同一 FactoryID 對到多座實體電廠"),
    MigrationStep("025", "025_drop_unit_operating_type.py", "機組主檔移除運轉型式"),
    MigrationStep("026", "026_manager_plant_regroup.py", "風力光電地熱歸再生能源處，水力歸管理電廠"),
    MigrationStep("027", "027_dongxing_to_east.py", "東興水力改掛東部發電廠"),
    MigrationStep("028", "028_unit_meter.py", "機組電號一對多"),
    MigrationStep("029", "029_unit_meter_elec_id.py", "unit_meter 電號欄位改名 elec_id"),
    MigrationStep("030", "030_period_fuel.py", "主次燃料改記在機組生效期間"),
    MigrationStep("031", "031_storage_to_dps.py", "儲能機組改掛供電處"),
    MigrationStep("032", "032_unit_code_unit_number.py", "機組代碼改為 GDIS UNIT_NUMBER"),
    MigrationStep("033", "033_gdis_unit_number_unique.py", "GDIS 對照 UNIT_NUMBER 全域唯一"),
    MigrationStep("034", "034_unit_review_note.py", "機組待確認理由"),
    MigrationStep("035", "035_outage_reserve.py", "大修備轉容量情境、負載風光、門檻與可調整項"),
    MigrationStep("036", "036_drop_reserve_threshold.py", "移除備轉容量門檻期間覆寫"),
    MigrationStep("037", "037_adjust_blocks.py", "調整項改存工作區與 commit 快照"),
    MigrationStep("038", "038_assistant_sql_views.py", "助理唯讀檢視，供受控 Text-to-SQL"),
    MigrationStep("039", "039_virtual_physical_units.py", "虛擬機組與實體機組、技術類別，GDIS 只留手動對照"),
    MigrationStep("040", "040_assistant_sql_views.py", "助理唯讀檢視改為虛擬機組與實體機組"),
    MigrationStep("041", "041_drop_virtual_unit_period.py", "虛擬機組移除生效期間，助理檢視改由實體機組帶出"),
    MigrationStep("042", "042_plant_county_region.py", "電廠新增縣市、區域與區域修正原因"),
    MigrationStep("043", "043_region_county.py", "建立區域與縣市主檔"),
    MigrationStep("044", "044_region_scenarios.py", "建立區域情境與電廠引接縣市"),
    MigrationStep("045", "045_county_rename_cascade.py", "縣市改名同步更新電廠"),
    MigrationStep("046", "046_default_region_scenario.py", "國發會區域設為不可刪除的預設情境"),
    MigrationStep("047", "047_capacity_three_decimals.py", "實體機組裝置容量保存至小數點後三位"),
    MigrationStep("048", "048_capacity_five_decimals.py", "實體機組裝置容量保存至小數點後五位"),
    MigrationStep("049", "049_capacity_six_decimals.py", "實體機組裝置容量保存至小數點後六位"),
    MigrationStep("050", "050_virtual_unit_counties.py", "虛擬機組新增廠址縣市與引接縣市"),
    MigrationStep("051", "051_county_rename_deferred.py", "縣市改名時同步更新電廠與機組"),
    MigrationStep("052", "052_drop_virtual_unit_ownership.py", "移除虛擬機組權屬欄位"),
    MigrationStep("053", "053_store_virtual_unit_counties.py", "虛擬機組直接保存縣市並移除覆寫標記"),
    MigrationStep("054", "054_grid_connection.py", "電廠與虛擬機組新增電網並聯分類"),
    MigrationStep("055", "055_unit_plant_index.py", "機組新增所屬電廠索引"),
    MigrationStep("056", "056_cogen_tech_wind_site.py", "汽電共生改為技術類別，風力機組新增陸域或離岸"),
    MigrationStep("057", "057_tech_type_other.py", "新增技術類別 Other"),
    MigrationStep("058", "058_biomass_waste_biogas_tech.py", "技術類別改為生質能、廢棄物、沼氣"),
    MigrationStep("059", "059_split_biomass_fuels.py", "燃料拆成生質能、廢棄物、垃圾、沼氣"),
    MigrationStep("060", "060_drop_biogas_tech_type.py", "移除技術類別垃圾、沼氣"),
    MigrationStep("061", "061_undated_physical_period.py", "實體機組起日可空，空白代表從電廠起日開始"),
    MigrationStep("062", "062_unit_search_trgm.py", "機組搜尋加上 trigram 索引"),
    MigrationStep("063", "063_perf_indexes.py", "補上 JSONB 方塊引用與稽核查詢索引"),
    MigrationStep("064", "064_heartbeat_cron.py", "示範心跳改為每 15 分鐘一次"),
    MigrationStep("065", "065_plant_site_kind.py", "電廠新增 site_kind，購電整合不算電廠"),
    MigrationStep("066", "066_management_unit.py", "電廠主檔改成管理單位，並刪除管理單位生效期間"),
    MigrationStep("067", "067_unit_fuel.py", "燃料改記在虛擬機組，實體機組沿用"),
    MigrationStep("068", "068_period_zero_capacity.py", "實體機組期間允許容量 0 與空白燃料"),
    MigrationStep("069", "069_gdis_purchase_sync.py", "購電整合 GDIS 同步確認清單與每日排程"),
    MigrationStep("070", "070_gdis_sync_workbench.py", "GDIS 同步工作台擴充確認清單類型與批次摘要"),
    MigrationStep("071", "071_gdis_unit_number_name.py", "GDIS 對照號碼與名稱改為 gdis_unit_number、gdis_unit_name"),
)
