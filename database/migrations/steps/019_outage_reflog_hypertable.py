import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def _is_hypertable() -> bool:
    rows = db_manager.query(
        """
        SELECT 1
        FROM timescaledb_information.hypertables
        WHERE hypertable_schema = 'public' AND hypertable_name = 'outage_reflog'
        """
    )
    return bool(rows)


def _primary_key_cols() -> list[str]:
    rows = db_manager.query(
        """
        SELECT a.attname
        FROM pg_index i
        JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey)
        WHERE i.indrelid = 'outage_reflog'::regclass AND i.indisprimary
        ORDER BY a.attnum
        """
    )
    return [r["attname"] for r in rows]


def _compression_enabled() -> bool:
    rows = db_manager.query(
        """
        SELECT compression_enabled
        FROM timescaledb_information.hypertables
        WHERE hypertable_schema = 'public' AND hypertable_name = 'outage_reflog'
        """
    )
    return bool(rows and rows[0]["compression_enabled"])


def _has_job(proc_name: str) -> bool:
    rows = db_manager.query(
        """
        SELECT 1
        FROM timescaledb_information.jobs
        WHERE hypertable_schema = 'public'
          AND hypertable_name = 'outage_reflog'
          AND proc_name = :proc
        """,
        {"proc": proc_name},
    )
    return bool(rows)


def main() -> None:
    rows = db_manager.query(
        "SELECT EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'timescaledb') AS ok"
    )
    if not rows or not rows[0]["ok"]:
        raise SystemExit("尚未安裝 TimescaleDB extension，請先完成基礎設施安裝")
    db_manager.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")

    if not _is_hypertable():
        pk = _primary_key_cols()
        if pk == ["reflog_id"]:
            db_manager.execute("ALTER TABLE outage_reflog DROP CONSTRAINT outage_reflog_pkey")
            pk = []
        if not pk:
            db_manager.execute(
                "ALTER TABLE outage_reflog ADD CONSTRAINT outage_reflog_pkey PRIMARY KEY (reflog_id, created_at)"
            )
        elif set(pk) != {"reflog_id", "created_at"}:
            raise SystemExit(f"outage_reflog 主鍵不符：{pk}")
        db_manager.execute(
            """
            SELECT create_hypertable(
                'outage_reflog',
                'created_at',
                chunk_time_interval => INTERVAL '7 days',
                if_not_exists => TRUE,
                migrate_data => TRUE
            )
            """
        )

    db_manager.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_outage_reflog_repo
        ON outage_reflog (repo_id, reflog_id DESC)
        """
    )

    if not _compression_enabled():
        db_manager.execute(
            """
            ALTER TABLE outage_reflog SET (
                timescaledb.compress,
                timescaledb.compress_segmentby = 'repo_id',
                timescaledb.compress_orderby = 'created_at DESC, reflog_id DESC'
            )
            """
        )

    if not _has_job("policy_compression"):
        db_manager.execute(
            "SELECT add_compression_policy('outage_reflog', INTERVAL '7 days', if_not_exists => TRUE)"
        )
    if _has_job("policy_retention"):
        raise SystemExit("outage_reflog 不可設定自動刪除")
    print("outage_reflog hypertable ready")


if __name__ == "__main__":
    main()
