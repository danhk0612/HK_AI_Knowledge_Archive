import contextlib
import unittest
from unittest.mock import patch

from test_archive import ArchiveFixture
from archive.setup import issue_code
from archive.web import app


class Setup(ArchiveFixture, unittest.TestCase):
    def test_install_owner_and_resume(self):
        self.assertIsNone(issue_code(self.db))
        self.db.execute("DELETE FROM connection")
        code = issue_code(self.db)
        with patch("archive.setup.connect", lambda: contextlib.nullcontext(self.db)):
            owner, visitor = app.test_client(), app.test_client()
            self.assertEqual(owner.post("/setup", data={"code":code}).status_code, 302)
            self.assertEqual(visitor.post("/setup", data={"code":code}).status_code, 403)
            with owner.session_transaction() as current:
                csrf = current["csrf"]
            self.assertEqual(owner.post("/setup", data={"mode":"personal"}).status_code, 403)
            self.assertEqual(owner.post("/setup", data={"mode":"personal","csrf":csrf}).status_code, 302)
            self.assertIn('value="personal" selected', owner.get("/setup").get_data(as_text=True))
            replacement = issue_code(self.db)
            self.assertEqual(owner.post("/setup", data={"mode":"group","csrf":csrf}).status_code, 403)
            self.assertEqual(visitor.post("/setup", data={"code":replacement}).status_code, 302)
            self.assertIn('value="personal" selected', visitor.get("/setup").get_data(as_text=True))
            self.db.execute("UPDATE installation SET complete=true")
            self.assertIsNone(issue_code(self.db))
            self.assertEqual(visitor.get("/setup").status_code, 404)
