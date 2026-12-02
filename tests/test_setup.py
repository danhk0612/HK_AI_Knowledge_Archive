import contextlib
import unittest
from unittest.mock import patch

from test_archive import ArchiveFixture
from archive.setup import issue_code
from archive.credentials import unseal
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
            with (patch.dict("os.environ", ARCHIVE_SETTINGS_KEY="12"*32),
                  patch("archive.setup.telegram") as telegram):
                telegram.return_value = {"id":123, "username":"fixture_bot", "is_bot":True}
                credentials = {"csrf":csrf, "action":"bot", "token":"123:fixture", "api_id":"42", "api_hash":"ab"*16}
                self.assertEqual(owner.post("/setup", data=credentials).status_code, 302)
                row = self.db.execute("SELECT telegram_credentials FROM installation").fetchone()
                self.assertNotIn(b"123:fixture", row["telegram_credentials"])
                self.assertEqual(unseal(row["telegram_credentials"])["token"], "123:fixture")
                self.assertEqual(owner.post("/setup", data={"csrf":csrf,"action":"challenge"}).status_code, 302)
                challenge = self.db.execute("SELECT challenge FROM installation").fetchone()["challenge"]
                message = {"text":f"/connect@fixture_bot {challenge}","chat":{"id":42,"type":"private"},
                           "from":{"id":42,"is_bot":False}}
                telegram.return_value = [{"message":message}]
                self.assertEqual(owner.post("/setup", data={"csrf":csrf,"action":"pair"}).status_code, 302)
                self.assertEqual(self.db.execute("SELECT selected_chat,installer_id FROM installation").fetchone(),
                                 {"selected_chat":42,"installer_id":42})
                self.assertEqual(owner.post("/setup", data={"csrf":csrf,"action":"pair"}).status_code, 400)
                self.assertEqual(owner.post("/setup", data={"csrf":csrf,"mode":"group"}).status_code, 302)
                owner.post("/setup", data={"csrf":csrf,"action":"challenge"})
                challenge = self.db.execute("SELECT challenge FROM installation").fetchone()["challenge"]
                message.update(text=f"/connect {challenge}", chat={"type":"group","id":-7})
                def group_api(token, method, **params):
                    return {"getUpdates":[{"message":message}], "getChat":{"id":-7},
                            "getChatMember":{"status":role}}[method]
                telegram.side_effect = group_api
                for role, status in (("member",400), ("administrator",302)):
                    self.assertEqual(owner.post("/setup", data={"csrf":csrf,"action":"pair"}).status_code, status)
                owner.post("/setup", data={"csrf":csrf,"mode":"personal"})
            replacement = issue_code(self.db)
            self.assertEqual(owner.post("/setup", data={"mode":"group","csrf":csrf}).status_code, 403)
            self.assertEqual(visitor.post("/setup", data={"code":replacement}).status_code, 302)
            self.assertIn('value="personal" selected', visitor.get("/setup").get_data(as_text=True))
            self.db.execute("UPDATE installation SET complete=true")
            self.assertIsNone(issue_code(self.db))
            self.assertEqual(visitor.get("/setup").status_code, 404)
