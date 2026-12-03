import contextlib
import unittest
from unittest.mock import patch
from io import BytesIO

from archive.credentials import seal
from archive.lifecycle import apply
from archive.reconnect import UPGRADED_MESSAGES, upgraded_event
from archive.web import app
from test_archive import ArchiveFixture


class Recovery(ArchiveFixture,unittest.TestCase):
    def test_locked_out_admin_and_verified_successor(self):
        db=self.db
        new=-1000000000008
        with patch.dict("os.environ",ARCHIVE_SETTINGS_KEY="a1"*32):
            secret=seal({"token":"42:fixture","api_id":1,"api_hash":"fixture"})
            db.execute("UPDATE installation SET complete=true,chat_mode='group',selected_chat=-7,telegram_credentials=%s",(secret,))
            db.execute("INSERT INTO member VALUES (7,true),(8,false)")
            db.execute("INSERT INTO collection_consent VALUES(-7,7,0)")
            db.execute("INSERT INTO service_consent VALUES(-7,7,1,to_timestamp(1))")
            apply(db,-7,1048576,1,author=7,body="기존 자료",files=[("doc",BytesIO(b"original"))],root=self.root)
            db.execute("INSERT INTO classification(chat,id,summary) VALUES(-7,1048576,'요약')")
            def api(token,method,**params):
                if method=="getMe":
                    return {"result":{"id":42,"username":"fixture","is_bot":True}}
                if params["chat_id"]==-7:
                    return {"ok":False,"parameters":{"migrate_to_chat_id":new}}
                self.assertEqual(params["chat_id"],new)
                if method=="getChat":
                    return {"result":{"id":new,"type":"supergroup"}}
                return {"result":{"user":{"id":params["user_id"]},"status":"administrator"}}
            from archive.reconnect import reconnect
            with (app.test_client() as browser,patch("archive.views.connect",lambda:contextlib.nullcontext(db)),
                  patch("archive.views.reconnect",lambda *a,**kw:reconnect(*a,**kw,api=api))):
                path="/recover-connection"
                self.assertIn("purpose=recovery",browser.get(path).location)
                with browser.session_transaction() as s:
                    s.update(join_uid=8,csrf="ok")
                self.assertEqual(browser.get(path).status_code,403)
                with browser.session_transaction() as s:
                    s["join_uid"]=7
                self.assertEqual(browser.get(path).status_code,200)
                self.assertEqual(browser.post(path,data={"csrf":"bad"}).status_code,403)
                self.assertEqual(browser.post(path,data={"csrf":"ok"}).status_code,302)
                self.assertEqual(browser.post(path,data={"csrf":"ok"}).status_code,302)
            for table in ("connection","message","attachment","classification","collection_consent","service_consent"):
                self.assertEqual(db.execute(f"SELECT chat FROM {table}").fetchall(),[{"chat":new}])
            raw={"@type":"updateDeleteMessages","chat_id":new,"message_ids":[1048576]}
            mid=upgraded_event(raw,new)["message_ids"][0]
            self.assertEqual(mid,UPGRADED_MESSAGES+1048576)
            apply(db,new,mid,2,deleted=True)
            self.assertEqual(db.execute("SELECT body FROM message WHERE NOT deleted").fetchone()["body"],"기존 자료")
