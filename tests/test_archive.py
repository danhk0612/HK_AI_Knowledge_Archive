import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from werkzeug.exceptions import Conflict, Forbidden, NotFound

from archive.access import admit, room_access, set_admin
from archive.db import connect
from archive.lifecycle import apply, reconcile


class ArchiveFixture:
    def setUp(self):
        self.db = connect()
        self.addCleanup(self.db.close)
        schema = "test_" + uuid4().hex
        self.db.execute(f"CREATE SCHEMA {schema}")
        self.db.execute(f"SET LOCAL search_path TO {schema},public")
        for path in sorted(Path("archive/sql").glob("*.sql")):
            self.db.execute(path.read_text())
        self.db.execute("INSERT INTO connection VALUES (true,-7)")
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def event(self, version, **fields):
        return apply(self.db, -7, 1, version, root=self.root, **fields)


class ArchiveTest(ArchiveFixture, unittest.TestCase):
    def test_replay_edit_delete(self):
        self.assertFalse(apply(self.db, -8, 1, 1))
        self.assertTrue(
            self.event(1, author=91, body="이전", files=[("../doc", BytesIO(b"abc"))])
        )
        self.assertFalse(self.event(1, body="중복"))
        self.db.execute(
            "INSERT INTO classification(chat,id,summary) VALUES(-7,1,'이전')"
        )
        self.assertTrue(self.event(3, author=91, body="최신"))
        self.assertFalse(self.event(2, body="지연"))
        self.assertIsNone(self.db.execute("SELECT * FROM classification").fetchone())
        reconcile(self.db, self.root)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(
            self.db.execute("SELECT body FROM message").fetchone()["body"], "최신"
        )
        self.assertTrue(self.event(4, deleted=True))
        self.assertFalse(self.event(5, body="재전송"))
        self.assertIsNone(
            self.db.execute("SELECT * FROM message WHERE NOT deleted").fetchone()
        )

    def test_access(self):
        with self.assertRaises(Forbidden):
            admit(self.db, 1)
        for uid in (1, 2, 3):
            apply(self.db, -7, uid, 1, author=uid)
            admit(self.db, uid)
        with self.assertRaises(Conflict):
            set_admin(self.db, 1, 1, False)
        with self.assertRaises(Forbidden):
            set_admin(self.db, 2, 2, True)
        set_admin(self.db, 1, 2, True)
        set_admin(self.db, 2, 1, False)
        for shared in (True, False):
            rid = self.db.execute(
                "INSERT INTO room(owner,name,shared) VALUES (1,'시험',%s) RETURNING id",
                (shared,),
            ).fetchone()["id"]
            self.assertTrue(room_access(self.db, rid, 1))
            with self.assertRaises(NotFound):
                room_access(self.db, rid, 2)
            if shared:
                self.db.execute("INSERT INTO invitation VALUES (%s,3)", (rid,))
                self.assertTrue(room_access(self.db, rid, 3))
