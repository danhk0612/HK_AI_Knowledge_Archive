from pathlib import Path

from archive.db import connect
from archive.lifecycle import reconcile


def migrate():
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(897662)")
        db.execute("CREATE TABLE IF NOT EXISTS migrations (name text PRIMARY KEY)")
        for path in sorted(Path(__file__).with_name("sql").glob("*.sql")):
            if not db.execute("SELECT 1 FROM migrations WHERE name=%s", (path.name,)).fetchone():
                db.execute(path.read_text(encoding="utf-8"))
                db.execute("INSERT INTO migrations VALUES (%s)", (path.name,))
        reconcile(db)


if __name__ == "__main__":
    migrate()
