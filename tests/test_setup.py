import contextlib
import unittest
from unittest.mock import patch

from test_archive import ArchiveFixture
from archive.setup import issue_code
from archive.credentials import telegram_settings, unseal
from archive.access import require_current_member
from archive.consent import group_text, receive_event
from werkzeug.exceptions import Forbidden
from archive.web import app
from flask import Flask
from archive.views import register
from archive.credentials import seal
from archive.setup import digest
import hashlib


class Setup(ArchiveFixture, unittest.TestCase):
    def test_signup_before_first_source(self):
        browser = app.test_client()
        with browser.session_transaction() as s:
            s.update(join_uid=9, csrf="fixture")
        with (patch("archive.views.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.views.verify_membership") as membership):
            self.assertEqual(browser.get("/library").status_code,401)
            self.assertEqual(browser.post("/join",data={"csrf":"fixture"}).status_code,403)
            self.assertEqual(browser.post("/join",data={"csrf":"fixture","consent":"yes"}).status_code,200)
            self.assertIsNone(self.db.execute("SELECT 1 FROM member").fetchone())
            ts = self.db.execute("SELECT ceil(extract(epoch FROM clock_timestamp()))::bigint AS ts").fetchone()["ts"]
            msg = {"id":1,"chat_id":-7,"sender_id":{"user_id":9},"date":ts,
                   "content":{"@type":"messageText","text":{"text":"첫 원문"}}}
            self.assertTrue(group_text(self.db,msg,new=True))
            self.assertIsNotNone(self.db.execute("SELECT 1 FROM attachment_consent WHERE author=9").fetchone())
            membership.side_effect = Forbidden()
            self.assertEqual(browser.get("/join").status_code,403)
            membership.side_effect = None
            self.assertEqual(browser.get("/join").location,"/library")
            self.assertIsNotNone(self.db.execute("SELECT 1 FROM member WHERE id=9").fetchone())

    def test_personal_settings_first_source_and_isolation(self):
        self.db.execute("UPDATE connection SET chat=42")
        with patch.dict("os.environ", ARCHIVE_SETTINGS_KEY="12"*32):
            encrypted = seal({"token":"42:fixture","api_id":7,"api_hash":"ab"*16})
            self.db.execute("""UPDATE installation SET chat_mode='personal',selected_chat=42,
                            installer_id=42,telegram_credentials=%s""", (encrypted,))
            self.assertIsNone(telegram_settings(self.db))
            self.db.execute("UPDATE installation SET complete=true")
            self.assertEqual(telegram_settings(self.db)["chat"],42)
            self.assertEqual(telegram_settings(self.db)["token"],"42:fixture")
            msg = {"id":10,"chat_id":42,"date":1700000000,"sender_id":{"user_id":42},
                   "content":{"@type":"messageText","text":{"text":"/consent"}}}
            group_text(self.db,msg,new=True)
            self.assertIsNone(self.db.execute("SELECT 1 FROM collection_consent").fetchone())
            self.db.execute("INSERT INTO service_consent(chat,author,terms_version) VALUES(42,42,1)")
            self.db.execute("INSERT INTO member VALUES(42,true)")
            now = self.db.execute("SELECT ceil(extract(epoch FROM clock_timestamp()))::bigint AS ts").fetchone()["ts"]
            group_text(self.db,dict(msg,date=now),new=True)
            msg.update(id=11,content={"@type":"messageText","text":{"text":"첫 원문"}})
            receive_event(self.db,{"@type":"updateNewMessage","message":msg},42,None)
            self.assertIsNone(self.db.execute("SELECT 1 FROM message").fetchone())
            msg["date"] = now
            receive_event(self.db,{"@type":"updateNewMessage","message":msg},42,None)
            self.assertTrue(require_current_member(self.db,42))
            self.db.execute("INSERT INTO message(chat,id,author,version,deleted) VALUES(42,12,99,1,false)")
            with self.assertRaises(Forbidden):
                require_current_member(self.db,99)

    def test_installer_first_source_wait_and_entry(self):
        self.db.execute("UPDATE installation SET complete=true,chat_mode='group',selected_chat=-7,installer_id=71")
        self.db.execute("INSERT INTO member VALUES(71,true)")
        self.db.execute("INSERT INTO service_consent VALUES(-7,71,1,to_timestamp(1))")
        with (app.test_client() as browser,patch("archive.views.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.access.verify_membership")):
            with browser.session_transaction() as account:
                account.update(uid=71,csrf="fixture")
            self.assertEqual(browser.get("/timeline").location,"/setup/first-source")
            self.assertEqual(browser.post("/setup/first-source",data={"csrf":"wrong"}).status_code,403)
            self.assertIn("다시 확인",browser.post("/setup/first-source",data={"csrf":"fixture"}).get_data(as_text=True))
            self.assertTrue(self.db.execute("SELECT first_sync_requested FROM installation").fetchone()["first_sync_requested"])
            self.event(1,author=71,body="첫 원문")
            self.assertEqual(browser.get("/setup/first-source").location,"/timeline")
            self.assertEqual(browser.get("/timeline").status_code,200)

    def test_install_callback_requires_pairing_identity(self):
        self.db.execute("DELETE FROM connection")
        with (patch.dict("os.environ", ARCHIVE_SETTINGS_KEY="12"*32),
              patch("archive.views.connect", lambda: contextlib.nullcontext(self.db)),
              patch("archive.views.OAuth") as oauth):
            encrypted = seal({"client_id":"123","client_secret":"secret","redirect_uri":"https://example.test/callback"})
            self.db.execute("""UPDATE installation SET oidc_credentials=%s,installer_id=9,
                selected_chat=-7,session_hash=%s""", (encrypted,digest("fixture")))
            isolated = Flask("archive.web")
            isolated.secret_key = "fixture"
            register(isolated)
            browser = isolated.test_client()
            with browser.session_transaction() as s:
                s.update(setup_token="fixture",setup_identity=[9,-7,hashlib.sha256(encrypted).hexdigest()])
            provider = oauth.return_value.register.return_value
            provider.authorize_redirect.return_value = "redirect"
            for uid,status in ((8,403),(9,302)):
                self.assertEqual(browser.get("/login?purpose=setup").status_code,200)
                provider.authorize_access_token.return_value = {"userinfo":{"id":uid}}
                response = browser.get("/callback")
                self.assertEqual(response.status_code,status)
                if uid == 8:
                    self.assertIsNone(self.db.execute("SELECT 1 FROM member").fetchone())
            self.assertEqual(response.location,"/setup/first-source")
            self.assertEqual(self.db.execute("SELECT * FROM member").fetchall(),[{"id":9,"admin":True}])
            self.assertEqual(self.db.execute("SELECT author FROM service_consent").fetchone()["author"],9)
            self.assertEqual(browser.get("/login?purpose=setup").status_code,403)

    def test_reconnect_without_erasing_sources(self):
        self.event(1,author=9,body="기존 자료")
        self.db.execute("INSERT INTO member VALUES(9,true)")
        self.db.execute("UPDATE installation SET complete=true")
        isolated=Flask("archive.web")
        isolated.secret_key="fixture"
        register(isolated)
        browser=isolated.test_client()
        with browser.session_transaction() as session:
            session.update(uid=9,csrf="fixture")
        form={"action":"bot_update","csrf":"fixture","token":"123:new","api_id":"42","api_hash":"ab"*16}
        def api(token,method,**params):
            return {"getMe":{"is_bot":True,"id":123,"username":"new_bot"},
                    "getChat":{"type":"group","id":-7},"getChatMember":{"status":"administrator"}}[method]
        with (patch.dict("os.environ",ARCHIVE_SETTINGS_KEY="ab"*32),
              patch("archive.views.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member",return_value=True),
              patch("archive.setup.telegram",api),patch("archive.views.telegram",api),
              patch("archive.views.OAuth") as oauth):
            oauth_client=oauth.return_value.register.return_value
            oauth_client.authorize_redirect.return_value="login"
            self.assertEqual(browser.post("/admin",data=form).status_code,302)
            state=self.db.execute("SELECT * FROM installation").fetchone()
            self.assertEqual(unseal(state["telegram_credentials"])["token"],"123:new")
            self.assertEqual(state["selected_chat"],-7)
            form={"action":"oidc_update","csrf":"fixture","client_id":"123","client_secret":"new",
                  "redirect_uri":"https://example.test/callback"}
            for who,status in ((8,403),(9,302)):
                self.assertEqual(browser.post("/admin",data=form).status_code,200)
                self.assertIsNone(self.db.execute("SELECT oidc_credentials FROM installation").fetchone()["oidc_credentials"])
                oauth_client.authorize_access_token.return_value={"userinfo":{"id":who}}
                self.assertEqual(browser.get("/callback").status_code,status)
            self.assertEqual(unseal(self.db.execute("SELECT oidc_credentials FROM installation").fetchone()["oidc_credentials"])["client_secret"],"new")
            self.assertEqual(self.db.execute("SELECT body FROM message").fetchone()["body"],"기존 자료")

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
