import contextlib
import json
import unittest
from datetime import UTC, datetime, timedelta
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

from test_archive import ArchiveFixture
from archive.lifecycle import apply
from archive.web import app


class Transfer(ArchiveFixture, unittest.TestCase):
    def test_retention_boundary(self):
        from archive.transfer import export_zip, import_zip
        cutoff = self.db.execute("SELECT now() - interval '1 day' AS ts").fetchone()["ts"]
        self.db.execute("INSERT INTO attachment_consent VALUES(-7,7,1)")
        for mid, ts in ((2, cutoff - timedelta(microseconds=1)), (3, cutoff), (4, None)):
            apply(self.db, -7, mid, 1, author=7, sent_at=ts, kind="document",
                  files=[("sample", BytesIO(b"sample"))], root=self.root)
        with export_zip(self.db, None, None, True, self.root) as previous:
            self.db.execute("UPDATE retention SET days=1")
            with export_zip(self.db, None, None, True, self.root) as current, ZipFile(current) as z:
                self.assertEqual([r["id"] for r in json.loads(z.read("archive.json"))["messages"]], [3])
                self.assertEqual(len(z.namelist()), 2)
            self.db.execute("DELETE FROM message")
            files_before = set(self.root.glob("*.blob"))
            self.assertEqual(import_zip(self.db, previous, None, None, True, self.root), (1, 2))
            self.assertEqual(self.db.execute("SELECT id FROM message").fetchall(), [{"id":3}])
            self.assertEqual(len(set(self.root.glob("*.blob")) - files_before), 1)

    def test_filtered_roundtrip(self):
        with (app.test_client() as client,
              patch("archive.views.connect", lambda: contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member", return_value=True)):
            with client.session_transaction() as session:
                session.update(uid=7, csrf="fixture")
            self.db.execute("INSERT INTO member VALUES(7,true)")
            self.db.execute("INSERT INTO attachment_consent VALUES(-7,7,1)")
            for mid, day in ((11,1),(12,2)):
                apply(self.db,-7,mid,1,author=7,sent_at=datetime(2026,12,day,12,tzinfo=UTC),
                      kind="document",body="원문",files=[("sample.txt",BytesIO(b"sample"))],root=self.root)
            from archive.transfer import export_zip, import_zip
            form = {"csrf":"fixture","action":"export","attachments":"yes","start":"2026-12-02","end":"2026-12-02"}
            with patch("archive.views.export_zip",lambda *args: export_zip(*args,root=self.root)):
                result=client.post("/admin",data=form)
                payload=result.data
                result.close()
            with ZipFile(BytesIO(payload)) as z:
                self.assertEqual([r["id"] for r in json.loads(z.read("archive.json"))["messages"]],[12])
            self.db.execute("DELETE FROM attachment WHERE id=12")
            self.db.execute("DELETE FROM message WHERE id=12")
            self.assertEqual(import_zip(self.db,BytesIO(payload),None,None,False,self.root),(1,0))
            self.assertIsNone(self.db.execute("SELECT 1 FROM attachment WHERE id=12").fetchone())
            self.assertEqual(self.db.execute("SELECT file_status FROM message WHERE id=12").fetchone()["file_status"],
                             "unavailable")
            self.db.execute("UPDATE message SET body='최신 본문' WHERE id=12")
            self.assertEqual(import_zip(self.db,BytesIO(payload),None,None,True,self.root),(0,1))
            self.db.execute("UPDATE message SET body='원문' WHERE id=12")
            form["action"]="import"
            with patch("archive.views.import_zip",lambda *args: import_zip(*args,root=self.root)):
                for _ in range(2):
                    response=client.post("/admin",data={**form,"archive":(BytesIO(payload),"data.zip")})
                    self.assertEqual(response.status_code,302)
            rows=self.db.execute("SELECT object_key FROM attachment WHERE id=12").fetchall()
            self.assertEqual(len(rows),1)
            self.assertEqual((self.root / f"{rows[0]['object_key']}.blob").read_bytes(),b"sample")
            apply(self.db,-7,12,1,deleted=True,root=self.root)
            self.assertEqual(import_zip(self.db,BytesIO(payload),None,None,True,self.root),(0,1))
