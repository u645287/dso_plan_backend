"""統一執行 database/migrations/steps 內遷移，並記錄 schema_migrations。

於 backend 目錄（需 .env）：

    python database/migrations/run.py --list
    python database/migrations/run.py --all
    python database/migrations/run.py --only 008
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from database.manager import db_manager  # noqa: E402
from database.migrations.manifest import MIGRATIONS, MigrationStep  # noqa: E402


def _safe_print(msg: str) -> None:
    try:
        print(msg)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        print(msg.encode(enc, errors="replace").decode(enc, errors="replace"))


def _ensure_history_table() -> None:
    db_manager.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            id          VARCHAR(16) PRIMARY KEY,
            filename    VARCHAR(255) NOT NULL,
            summary     TEXT,
            applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )


def _applied_ids() -> set[str]:
    _ensure_history_table()
    rows = db_manager.query("SELECT id FROM schema_migrations")
    return {str(r["id"]) for r in rows}


def _mark_applied(step: MigrationStep) -> None:
    db_manager.execute(
        """
        INSERT INTO schema_migrations (id, filename, summary)
        VALUES (:id, :filename, :summary)
        ON CONFLICT (id) DO NOTHING
        """,
        {"id": step.id, "filename": step.filename, "summary": step.summary},
    )


def _run_step(step: MigrationStep, *, dry_run: bool, applied: set[str]) -> None:
    label = f"[{step.id}] {step.filename}"
    if step.id in applied:
        _safe_print(f"{label} — 已套用，略過")
        return
    if not step.path.is_file():
        raise SystemExit(f"找不到遷移腳本：{step.path}")
    _safe_print(f"{label} — {step.summary}")
    if dry_run:
        return
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    subprocess.check_call([sys.executable, str(step.path)], cwd=str(ROOT), env=env)
    _mark_applied(step)


def _list_steps(applied: set[str]) -> None:
    print("id   applied  summary")
    print("-" * 72)
    for m in MIGRATIONS:
        flag = "Y" if m.id in applied else ""
        print(f"{m.id:<4} {flag:<8} {m.summary}")


def main() -> None:
    parser = argparse.ArgumentParser(description="執行 dso_plan 資料庫遷移")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--only", nargs="+", metavar="ID")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    applied = _applied_ids()
    if args.list:
        _list_steps(applied)
        return

    if args.only:
        by_id = {m.id: m for m in MIGRATIONS}
        missing = [x for x in args.only if x not in by_id]
        if missing:
            raise SystemExit(f"未知遷移 id：{', '.join(missing)}")
        steps = [by_id[x] for x in args.only]
    elif args.all:
        steps = list(MIGRATIONS)
    else:
        raise SystemExit("請指定 --all、--only 或 --list")

    _safe_print(f"將執行 {len(steps)} 支遷移…")
    for step in steps:
        _run_step(step, dry_run=args.dry_run, applied=applied)
        applied.add(step.id)
    _safe_print("完成。")


if __name__ == "__main__":
    main()
