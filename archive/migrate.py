from pathlib import Path

from archive.ai import refresh_analysis
from archive.db import connect
from archive.lifecycle import reconcile


def migrate():
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(897662)")
        if db.execute("SELECT to_regclass('archive_restore_hold') AS held").fetchone()[
            "held"
        ]:
            raise RuntimeError(
                "복원 격리 중입니다. 최신 삭제 및 권한 대조가 필요합니다."
            )
        db.execute("CREATE TABLE IF NOT EXISTS migrations (name text PRIMARY KEY)")
        for path in sorted(Path(__file__).with_name("sql").glob("*.sql")):
            if not db.execute(
                "SELECT 1 FROM migrations WHERE name=%s", (path.name,)
            ).fetchone():
                db.execute(path.read_text(encoding="utf-8"))
                db.execute("INSERT INTO migrations VALUES (%s)", (path.name,))
        refresh_analysis(db)
        reconcile(db)


if __name__ == "__main__":
    migrate()
