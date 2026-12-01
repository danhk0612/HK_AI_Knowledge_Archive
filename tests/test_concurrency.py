import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

from psycopg import sql
from werkzeug.exceptions import Conflict, Forbidden

from archive.access import admit, set_admin
from archive.db import connect


class ConcurrentAccess(unittest.TestCase):
    def test_first_login_and_last_admin(self):
        schema = sql.Identifier("race_" + uuid4().hex)
        scope = sql.SQL("SET search_path TO {},public").format(schema)
        with connect() as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
            db.execute(scope)
            for path in sorted(Path("archive/sql").glob("*.sql")):
                db.execute(path.read_text())
            db.execute("INSERT INTO connection VALUES(true,-7)")
            db.execute("""INSERT INTO message(chat,id,version,author,deleted)
                VALUES(-7,1,1,1,false),(-7,2,1,2,false)""")
        try:
            gate = Barrier(2)

            def login(uid):
                with connect() as db:
                    db.execute(scope)
                    gate.wait(timeout=5)
                    admit(db, uid)

            with ThreadPoolExecutor(2) as pool:
                list(pool.map(login, (1, 2)))
            with connect() as db:
                db.execute(scope)
                admins = db.execute("SELECT id FROM member WHERE admin").fetchall()
                self.assertEqual(len(admins), 1)
                set_admin(db, admins[0]["id"], 3 - admins[0]["id"], True)

            def demote(uid):
                with connect() as db:
                    db.execute(scope)
                    gate.wait(timeout=5)
                    try:
                        set_admin(db, uid, uid, False)
                    except (Conflict, Forbidden):
                        return False
                    return True

            with ThreadPoolExecutor(2) as pool:
                self.assertEqual(sorted(pool.map(demote, (1, 2))), [False, True])
        finally:
            with connect() as db:
                db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))
