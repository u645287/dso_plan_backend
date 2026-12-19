import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402


def main() -> None:
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS outage_repo (
            repo_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            plan_year   INTEGER NOT NULL UNIQUE,
            title       VARCHAR(128) NOT NULL,
            created_by  VARCHAR(64) NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS outage_commit (
            commit_id   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            repo_id     UUID NOT NULL REFERENCES outage_repo(repo_id) ON DELETE CASCADE,
            parents     UUID[] NOT NULL DEFAULT '{}',
            snapshot    JSONB NOT NULL,
            message     TEXT NOT NULL,
            author      VARCHAR(64) NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        )
        """
    )
    db_manager.execute(
        "CREATE INDEX IF NOT EXISTS ix_outage_commit_repo ON outage_commit(repo_id, created_at)"
    )
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS outage_ref (
            repo_id     UUID NOT NULL REFERENCES outage_repo(repo_id) ON DELETE CASCADE,
            ref_type    VARCHAR(8) NOT NULL CHECK (ref_type IN ('branch', 'tag')),
            name        VARCHAR(64) NOT NULL,
            commit_id   UUID NOT NULL REFERENCES outage_commit(commit_id),
            updated_by  VARCHAR(64) NOT NULL,
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (repo_id, ref_type, name)
        )
        """
    )
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS outage_reflog (
            reflog_id   BIGSERIAL PRIMARY KEY,
            repo_id     UUID NOT NULL REFERENCES outage_repo(repo_id) ON DELETE CASCADE,
            ref_name    VARCHAR(64) NOT NULL,
            old_commit  UUID,
            new_commit  UUID,
            action      VARCHAR(32) NOT NULL,
            actor       VARCHAR(64) NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
        )
        """
    )
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS outage_workspace (
            repo_id         UUID NOT NULL REFERENCES outage_repo(repo_id) ON DELETE CASCADE,
            user_id         UUID NOT NULL REFERENCES "user"(user_id) ON DELETE CASCADE,
            branch_name     VARCHAR(64),
            base_commit_id  UUID NOT NULL REFERENCES outage_commit(commit_id),
            blocks          JSONB NOT NULL DEFAULT '[]',
            merge_head_id   UUID REFERENCES outage_commit(commit_id),
            merge_label     VARCHAR(64),
            conflicts       JSONB NOT NULL DEFAULT '[]',
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (repo_id, user_id)
        )
        """
    )
    print("outage vcs ready")


if __name__ == "__main__":
    main()
