import time

from archive.db import connect
from archive.ingest import expire
from archive.lifecycle import FILES, reconcile


def maintain():
    with connect() as db:
        expire(db, FILES)
    # Remove unreferenced bytes only after source changes are durably committed.
    with connect() as db:
        reconcile(db, FILES)


if __name__ == "__main__":
    while True:
        maintain()
        time.sleep(60)
