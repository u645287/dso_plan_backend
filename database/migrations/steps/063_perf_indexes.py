"""補上 JSONB 方塊引用與稽核查詢索引。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402

INDEXES = (
    "CREATE INDEX IF NOT EXISTS ix_outage_commit_blocks_gin ON outage_commit USING gin ((snapshot->'blocks') jsonb_path_ops)",
    "CREATE INDEX IF NOT EXISTS ix_outage_workspace_blocks_gin ON outage_workspace USING gin (blocks jsonb_path_ops)",
    "CREATE INDEX IF NOT EXISTS ix_audit_action_created ON audit_logs (action, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_audit_actor_created ON audit_logs (actor, created_at DESC)",
)


def main() -> None:
    with db_manager.transaction() as tx:
        for sql in INDEXES:
            tx.execute(sql)


if __name__ == "__main__":
    main()
