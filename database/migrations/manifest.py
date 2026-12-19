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
)
