import time

from archive.db import connect
from archive.import_job import process_job
from archive.ingest import expire
from archive.documents import index_documents
from archive.lifecycle import FILES, reconcile


def maintain():
    process_job()
    with connect() as db:
        expire(db, FILES)
    # Remove unreferenced bytes only after source changes are durably committed.
    with connect() as db:
        reconcile(db, FILES)
    with connect() as db:
        index_documents(db)


if __name__ == "__main__":
    while True:
        maintain()
        time.sleep(60)
