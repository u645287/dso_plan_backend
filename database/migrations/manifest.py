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
)
