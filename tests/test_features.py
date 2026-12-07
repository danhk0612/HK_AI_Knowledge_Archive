import contextlib
import json
import re
from html import unescape
from io import BytesIO
import unittest
from unittest.mock import patch

import test_archive
from flask import Flask
from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import Forbidden

from archive.access import admit
from archive.ai import Unavailable, answer, reserve
from archive.daily import process_one
from archive.lifecycle import apply, reconcile
from archive.topics import change_topic
from archive.web import app
from archive.views import register


class Features(test_archive.ArchiveFixture, unittest.TestCase):
    def test_site_branding(self):
        from PIL import Image
        user=71
        self.event(1,author=user,body="등록")
        admit(self.db,user)
        def upload():
            image=BytesIO()
            Image.new("RGB",(160,80),"red").save(image,"JPEG")
            image.seek(0)
            return dict(action="upload",csrf="test",image=(image,"sample.jpg"))
        with (app.test_client() as client,patch("archive.views.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.web.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member",return_value=False) as access):
            with client.session_transaction() as state:
                state.update(uid=user,csrf="test")
            self.assertEqual(client.post("/admin/branding/logo",data=upload()).status_code,403)
            access.return_value=True
            self.assertEqual(client.post("/admin/branding/logo",data={"action":"restore"}).status_code,403)
            for kind in ("logo","favicon"):
                self.assertEqual(client.post("/admin/branding/"+kind,data=upload()).status_code,302)
            self.assertEqual(client.post("/admin/branding/logo",data=dict(csrf="test",action="upload",
                image=(BytesIO(b"bad"),"bad.png"))).status_code,400)
            guest=app.test_client()
            login=guest.get("/").get_data(as_text=True)
            self.assertIn("/branding/logo.png?v=",login)
            self.assertIn("/favicon.ico?v=",login)
            for path,size in (("/branding/logo.png",(160,80)),("/favicon.ico",(64,64))):
                res=guest.get(path)
                self.assertEqual(res.mimetype,"image/png")
                self.assertEqual(Image.open(BytesIO(res.data)).size,size)
                self.assertEqual(guest.get(path,headers={"If-None-Match":res.headers["ETag"]}).status_code,304)
            self.assertEqual(client.post("/admin/branding/logo",data=dict(csrf="test",action="restore")).status_code,302)
            login=guest.get("/").get_data(as_text=True)
            self.assertIn("/static/logo.png",login)
            self.assertIn("/favicon.ico?v=",login)
            form=dict(csrf="test",action="site_name",site_name="  현장 <기록>  ")
            self.assertEqual(client.post("/admin",data=form).status_code,302)
            for view,path in ((guest,"/"),(client,"/telegram-guide"),(guest,"/timeline")):
                html=view.get(path).get_data(as_text=True)
                self.assertIn("현장 &lt;기록&gt;</title>",html)
                self.assertIn("named-brand",html)
            self.assertEqual(client.post("/admin",data=dict(form,site_name="가"*81)).status_code,400)
            self.db.execute("UPDATE member SET admin=false WHERE id=%s",(user,))
            self.assertEqual(client.post("/admin",data=dict(form,site_name="")).status_code,403)
            self.db.execute("UPDATE member SET admin=true WHERE id=%s",(user,))
            self.assertEqual(client.post("/admin",data=dict(form,site_name=" ")).status_code,302)
            self.assertIn("<title>HK AI 아카이브</title>",guest.get("/").get_data(as_text=True))

    def test_withdraw_without_archived_message(self):
        self.db.execute("INSERT INTO attachment_consent(chat,author,command_id) VALUES(-7,77,1)")
        isolated = Flask("archive.web")
        isolated.secret_key = "fixture"
        isolated.add_url_rule("/", "index", lambda: "")
        with (patch.dict("os.environ", OIDC_CLIENT_ID="test", OIDC_CLIENT_SECRET="test",
                         OIDC_REDIRECT_URI="https://example.test/callback"),
              patch("archive.views.OAuth") as oauth,
              patch("archive.views.connect", lambda: contextlib.nullcontext(self.db))):
            oidc = oauth.return_value.register.return_value
            oidc.authorize_redirect.return_value = "redirect"
            oidc.authorize_access_token.return_value = {"userinfo":{"id":77}}
            register(isolated)
            client = isolated.test_client()
            client.get("/login?purpose=withdraw")
            self.assertEqual(client.get("/callback").location, "/consent/withdraw")
            self.assertEqual(client.get("/library").status_code, 401)
            self.assertEqual(client.get("/consent/withdraw").status_code, 200)
            with client.session_transaction() as current:
                csrf = current["csrf"]
            self.assertEqual(client.post("/consent/withdraw",
                data={"confirm":"withdraw", "csrf":csrf}).status_code, 200)
            self.assertIsNone(self.db.execute("SELECT 1 FROM member").fetchone())
            self.assertIsNone(self.db.execute("SELECT 1 FROM attachment_consent").fetchone())
            self.assertEqual(self.db.execute("SELECT author FROM withdrawn_author").fetchone()["author"], 77)

    def test_library_attachment_names(self):
        self.event(1, author=71, kind="document",
                   files=[("회의.TXT", BytesIO(b"first")), ("자료.txt", BytesIO(b"second"))])
        admit(self.db, 71)
        with (app.test_client() as client,
              patch("archive.views.connect", lambda: contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member"),
              patch("archive.views.FILES", self.root)):
            with client.session_transaction() as session:
                session["uid"] = 71
            def search(name):
                response = client.get("/library", query_string={"q": name, "kind": "document"})
                self.assertEqual(response.status_code, 200)
                return response.get_data(as_text=True)
            self.assertEqual(search(".txt").count('href="/source/1"'), 1)
            self.assertIn("회의.TXT", search("회의"))
            detail = client.get("/source/1").get_data(as_text=True)
            link = re.search(r'href="(/file/[^"]+)">자료.txt 다운로드', detail)[1]
            with client.get(link) as response:
                self.assertEqual(response.data, b"second")
            self.event(2, author=71, kind="document", files=[("교체.txt", BytesIO(b"new"))])
            self.assertNotIn('href="/source/1"', search("회의"))
            self.assertIn("교체.txt", search("교체"))
            self.assertEqual(client.get(link).status_code, 404)

    def test_older_library_and_timeline_pages(self):
        self.db.execute("""INSERT INTO message(chat,id,version,author,body,deleted)
            SELECT -7,n,1,71,CASE WHEN n<=201 THEN 'fixture' ELSE 'other' END,false
            FROM generate_series(1,202) n""")
        admit(self.db, 71)
        with (app.test_client() as client,
              patch("archive.views.connect", lambda: contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member")):
            with client.session_transaction() as session:
                session["uid"] = 71
            for path, last_page in (("/library?q=fixture", 3), ("/timeline?size=200", 2)):
                for page in range(1, last_page + 1):
                    response = client.get(path)
                    self.assertEqual(response.status_code, 200)
                    html = response.get_data(as_text=True)
                    next_link = re.search(r'rel="next" href="([^"]+)"', html)
                    if page < last_page:
                        self.assertNotIn('href="/source/1"', html)
                        path = unescape(next_link[1])
                        if path.startswith("/library"):
                            self.assertIn("q=fixture", path)
                    else:
                        self.assertIn('href="/source/1"', html)
                        self.assertIn('rel="prev"', html)
                        self.assertIsNone(next_link)

    def test_literal_search_and_tied_cursor(self):
        self.db.execute("""INSERT INTO message(chat,id,version,author,body,sent_at,deleted)
            SELECT -7,n,1,71,CASE WHEN n=3 THEN '현장 A_%!' ELSE '현장' END,to_timestamp(1),false
            FROM generate_series(1,60)n""")
        with (app.test_client() as client,patch("archive.views.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member")):
            with client.session_transaction() as session:
                session.update(uid=71,csrf="test")
            for term in ("_%!", "_%", "%"):
                html=client.get("/timeline",query_string={"q":term}).get_data(as_text=True)
                self.assertIn("검색 결과 1건",html)
            for sort in ("old","new"):
                one=client.get("/timeline",query_string={"size":25,"sort":sort,"q":"현장"}).get_data(as_text=True)
                next_url=unescape(re.search(r'rel="next" href="([^"]+)',one)[1])
                self.assertIn("after=",next_url)
                two=client.get(next_url).get_data(as_text=True)
                ids=lambda h:re.findall(r'href="/source/(\d+)"',h)
                self.assertEqual(len(ids(two)),25)
                self.assertFalse(set(ids(one)) & set(ids(two)))
                prev_url=unescape(re.search(r'rel="prev" href="([^"]+)',two)[1])
                self.assertEqual(ids(client.get(prev_url).get_data(as_text=True)),ids(one))

    def test_archive_deletion_and_preview(self):
        from io import BytesIO
        self.db.execute("INSERT INTO member VALUES(71,true),(72,false)")
        for mid,author in ((1,71),(2,72),(3,72)):
            apply(self.db,-7,mid,1,author=author,body="자료",sent_at="2026-12-03T14:00:00Z",
                  kind="document",files=[("pic.png",BytesIO(b"image")),("memo.txt",BytesIO(b"text"))],root=self.root)
        owner,user = app.test_client(),app.test_client()
        for client,uid in ((owner,71),(user,72)):
            with client.session_transaction() as session:
                session.update(uid=uid,csrf="test")
        with (patch("archive.views.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member",side_effect=lambda db,uid:uid==71),
              patch("archive.views.FILES",self.root)):
            self.assertIn('class="source-preview"',user.get("/source/2").get_data(as_text=True))
            key = self.db.execute("SELECT object_key FROM attachment WHERE filename='pic.png' LIMIT 1").fetchone()["object_key"]
            response=user.get(f"/file/{key}?preview=1")
            self.assertEqual(response.mimetype,"image/png")
            self.assertTrue(response.headers["Content-Disposition"].startswith("inline"))
            response.close()
            def post(client,mode,**fields):
                return client.post("/archive/delete",data=dict(csrf="test",mode=mode,**fields))
            self.assertEqual(post(user,"selected",mid=["1","2"]).status_code,403)
            period=dict(start="2026-12-03",end="2026-12-03",ext=["png"])
            self.assertEqual(post(user,"period_files",**period).status_code,403)
            self.assertEqual(post(owner,"period_files",stage="delete",**period).status_code,409)
            self.assertIn("첨부 파일 3건",post(owner,"period_files",**period).get_data(as_text=True))
            self.assertEqual(post(owner,"period_files",stage="delete",**period).status_code,302)
            self.assertEqual(user.get(f"/file/{key}?preview=1").status_code,404)
            self.assertEqual(self.db.execute("SELECT count(*) n FROM attachment WHERE filename='memo.txt'").fetchone()["n"],3)
            self.assertIn("채팅 2건",post(user,"filtered").get_data(as_text=True))
            self.assertEqual(post(user,"filtered",stage="delete").status_code,302)
            self.assertEqual(user.get("/source/2").status_code,404)
            self.assertIn("채팅 1건",post(owner,"period_chats",**period).get_data(as_text=True))
            self.assertEqual(post(owner,"period_chats",stage="delete",**period).status_code,302)
            self.assertEqual(self.db.execute("SELECT count(*) n FROM message WHERE NOT deleted").fetchone()["n"],0)

    def test_delete_filtered_across_pages(self):
        self.db.execute("INSERT INTO member VALUES(71,true)")
        self.db.execute("""INSERT INTO message(chat,id,author,version,body,deleted)
                         SELECT -7,n,71,1,'selected',false FROM generate_series(1,251) n""")
        client=app.test_client()
        with client.session_transaction() as session:
            session.update(uid=71,csrf="test")
        path="/archive/delete?q=selected"
        form=dict(csrf="test",mode="filtered")
        with (patch("archive.views.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member",return_value=True)):
            self.assertIn("채팅 251건",client.post(path,data=form).get_data(as_text=True))
            self.db.execute("UPDATE message SET body='keep',version=2 WHERE id=1")
            self.assertEqual(client.post(path,data=dict(form,stage="delete")).status_code,409)
            self.assertIn("채팅 250건",client.post(path,data=form).get_data(as_text=True))
            self.assertEqual(client.post(path,data=dict(form,stage="delete")).status_code,302)
            self.assertEqual(self.db.execute("SELECT id FROM message WHERE NOT deleted").fetchall(),[{"id":1}])

    def test_live_collection_settings(self):
        self.db.execute("INSERT INTO member VALUES(71,true)")
        client = app.test_client()
        with client.session_transaction() as session:
            session.update(uid=71,csrf="test")
        form = dict(csrf="test",action="collection_limits",text_kib="2",file_mib="4",extensions=".PDF, jpg PDF")
        with (patch("archive.views.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member")):
            self.assertEqual(client.post("/admin",data=form).status_code,302)
            self.assertIn('value="jpg, pdf"',client.get("/admin/telegram").get_data(as_text=True))
            for change in (dict(extensions="*.jpg"),dict(file_mib="-1")):
                self.assertEqual(client.post("/admin",data=dict(form,**change)).status_code,400)
            self.assertEqual(client.post("/admin",data=dict(form,text_kib="",file_mib="",extensions="")).status_code,302)
            self.assertEqual(self.db.execute("SELECT text_kib,file_mib,extensions FROM installation").fetchone(),
                             dict(text_kib=None,file_mib=None,extensions=[]))

    def test_cleanup_choices_and_error_page(self):
        self.db.execute("INSERT INTO member VALUES(71,true)")
        client=app.test_client()
        with client.session_transaction() as session:
            session.update(uid=71,csrf="test")
        with (patch("archive.views.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member")):
            form=dict(csrf="test",action="cleanup_extensions",extensions=".DWG, ai dwg")
            self.assertEqual(client.post("/admin",data=form).status_code,302)
            page=client.get("/admin/data").get_data(as_text=True)
            self.assertIn('name="ext" value="dwg"',page)
            self.assertNotIn('name="ext" value="pdf"',page)
            self.assertEqual(client.post("/admin",data=dict(form,extensions="*.dwg")).status_code,400)
        response=client.put("/admin")
        self.assertEqual(response.status_code,405)
        self.assertIn("GET",response.headers["Allow"])
        self.assertIn("오류 코드 405",response.get_data(as_text=True))

    def test_group_service_invite(self):
        self.db.execute("INSERT INTO member VALUES(71,true),(72,false)")
        owner, guest = app.test_client(), app.test_client()
        for client, uid in ((owner,71),(guest,72)):
            with client.session_transaction() as session:
                session.update(uid=uid,csrf="test")
        form = {"csrf":"test","action":"service_invite","group_url":"https://t.me/+fixture"}
        with (patch("archive.views.connect", lambda: contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member"),
              patch.dict("os.environ",OIDC_REDIRECT_URI="https://archive.test/callback",
                         OIDC_CLIENT_ID="mock",OIDC_CLIENT_SECRET="mock")):
            self.assertEqual(guest.post("/admin",data=form).status_code,403)
            self.assertEqual(owner.post("/admin",data=form).status_code,302)
            with owner.session_transaction() as session:
                path = session["service_link"].removeprefix("https://archive.test")
            visitor = app.test_client()
            self.assertIn(form["group_url"], visitor.get(path).get_data(as_text=True))
            self.assertEqual(visitor.get("/library").status_code,401)
            self.assertEqual(owner.post("/admin",data=dict(form,action="revoke_invite")).status_code,302)
            self.assertEqual(visitor.get(path).status_code,404)
            self.db.execute("UPDATE installation SET chat_mode='personal'")
            self.assertEqual(owner.post("/admin",data=form).status_code,403)
            self.assertEqual(owner.post("/rooms",data={"name":"x","csrf":"test","shared":"on"}).status_code,403)

    def test_room_history_after_invite_and_removal(self):
        self.event(1, author=71)
        self.db.execute("INSERT INTO message(chat,id,version,author,deleted) VALUES(-7,2,1,72,false)")
        for uid in (71, 72):
            admit(self.db, uid)
        owner, guest = app.test_client(), app.test_client()
        for client, uid in ((owner, 71), (guest, 72)):
            with client.session_transaction() as session:
                session.update(uid=uid, csrf="fixture")
        with (
            patch("archive.views.connect", lambda: contextlib.nullcontext(self.db)),
            patch("archive.views.require_current_member"),
        ):
            path = owner.post("/rooms", data={"name": "공유방", "shared": "on", "csrf": "fixture"}).location
            def post(client, action, **fields):
                return client.post(path, data={"action": action, "csrf": "fixture", **fields})

            self.db.execute("INSERT INTO member_profile VALUES(72,'테스트 회원')")
            self.assertIn("테스트 회원", owner.get(path).get_data(as_text=True))
            self.assertEqual(post(owner, "post", body="초대 전 기록").status_code, 302)
            self.assertEqual(post(owner, "invite", member=72).status_code, 302)
            self.assertIn("초대 전 기록", guest.get(path).get_data(as_text=True))
            self.assertEqual(post(owner, "remove", member=72).status_code, 302)
            self.assertEqual(guest.get(path).status_code, 404)
            self.assertEqual(post(guest, "post", body="차단된 글").status_code, 404)
            self.assertNotIn("차단된 글", owner.get(path).get_data(as_text=True))

    def test_departed_member_session(self):
        uid = 77
        self.db.execute("INSERT INTO service_consent(chat,author,terms_version) VALUES(-7,77,1)")
        self.event(1, author=uid, body="가입 기록")
        admit(self.db, uid)
        with (
            app.test_client() as client,
            patch("archive.views.connect", lambda: contextlib.nullcontext(self.db)),
            patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "fixture"}),
            patch("archive.access.requests.Session.post", autospec=True) as lookup,
        ):
            with client.session_transaction() as session:
                session["uid"] = uid
            lookup.return_value.status_code = 200
            for status, expected in (("member", 200), ("left", 403), ("kicked", 403)):
                lookup.return_value.json.return_value = {
                    "ok": True, "result": {"user": {"id": uid}, "status": status}
                }
                response = client.get("/library")
                self.assertEqual(response.status_code, expected)
                if expected == 200:
                    self.assertTrue(response.cache_control.no_store)
                else:
                    self.assertEqual(client.get("/file/00000000-0000-0000-0000-000000000001").status_code, 403)
            lookup.return_value.status_code = 503
            self.assertEqual(client.get("/admin").status_code, 503)
            self.assertEqual(lookup.call_count, 6)
            self.assertEqual(len({id(call.args[0]) for call in lookup.call_args_list}), 1)

    def test_member_withdrawal(self):
        self.event(1, author=77, body="철회할 원문", files=[("test.txt", BytesIO(b"test"))])
        apply(self.db, -7, 2, 1, author=78, body="남겨둘 원문")
        self.db.execute("INSERT INTO classification(chat,id,summary) VALUES(-7,1,'시험 요약')")
        with (
            app.test_client() as client,
            patch("archive.views.connect", lambda: contextlib.nullcontext(self.db)),
            patch("archive.views.require_current_member"),
        ):
            with client.session_transaction() as session:
                session.update(uid=77, csrf="fixture")
            path = "/consent/withdraw"
            self.assertEqual(client.post(path, data={"confirm":"withdraw"}).status_code, 403)
            self.assertEqual(client.post(path, data={"csrf":"fixture"}).status_code, 400)
            result = client.post(path, data={"csrf":"fixture", "confirm":"withdraw", "author":"78"})
            self.assertIn("철회가 완료", result.get_data(as_text=True))
            self.assertEqual(client.get("/library").status_code, 401)
        with self.assertRaises(Forbidden):
            admit(self.db, 77)
        reconcile(self.db, self.root)
        self.assertFalse(list(self.root.iterdir()))
        self.assertIsNone(self.db.execute("SELECT 1 FROM classification").fetchone())
        self.assertFalse(apply(self.db, -7, 3, 2, author=77, body="재수집"))
        self.assertEqual(self.db.execute("SELECT body FROM message WHERE NOT deleted").fetchone()["body"], "남겨둘 원문")

    def test_ai(self):
        self.db.execute("INSERT INTO service_consent VALUES(-7,71,1,'2026-11-01')")
        self.db.execute("UPDATE analysis_control SET ready=true")
        apply(self.db,-7,2,1,author=71,sent_at="2026-10-30",body="동의 전 문서")
        apply(self.db,-7,3,1,author=72,sent_at="2026-11-02",body="미동의 문서")
        self.event(1, author=71, sent_at="2026-11-02", body="합성 문서")
        with self.assertRaises(Unavailable):
            reserve(self.db, "embedding")
        self.db.execute("INSERT INTO ai_limit VALUES(true,1)")
        self.db.execute(
            "INSERT INTO ai_policy VALUES('embedding','fixture','fixture',1,0.6)"
        )
        reserve(self.db, "embedding")
        with self.assertRaises(Unavailable):
            reserve(self.db, "embedding")

        def fixture(role, payload):
            if role == "embedding":
                return "fixture", {"data": [{"embedding": [0.1, 0.9]}]}
            if role=="web_chat":
                context=json.loads(payload["messages"][-1]["content"])
                if context.get("stage")=="assess_evidence":
                    value=json.dumps({"queries":[]})
                elif "sources" not in context:
                    value=json.dumps({"need":"요청 내용 확인","queries":[{"terms":["문서"],"scope":"all","author":""}],"start":None,"end":None})
                elif "draft" in context:
                    value=json.dumps({"answer":"답변","sources":[1]})
                else:
                    value="초안"
                return "fixture", {"choices":[{"message":{"content":value}}]}
            value = (
                json.dumps({"summary": "요약", "topic": None})
                if role == "summary"
                else "답변"
            )
            return "fixture", {"choices": [{"message": {"content": value}}]}

        self.assertTrue(process_one(self.db, fixture))
        self.assertFalse(process_one(self.db, fixture))
        self.assertEqual(answer(self.db, "문서", fixture), ("답변", [1]))
        self.event(2, deleted=True)
        self.assertEqual(answer(self.db, "문서", fixture)[1], [])

    def test_library_bulk_topics_and_logout(self):
        for mid in (1,2):
            apply(self.db,-7,mid,1,author=71,body=f"문서 {mid}")
        admit(self.db,71)
        with (app.test_client() as client,
              patch("archive.views.connect",lambda: contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member")):
            with client.session_transaction() as session:
                session.update(uid=71,csrf="fixture")
            page=client.get("/library").get_data(as_text=True)
            self.assertEqual(page.count('form="organize" name="messages"'),2)
            response=client.post("/topics",data={"csrf":"fixture","action":"split","name":"회의록","messages":["1","2"]})
            self.assertEqual(response.status_code,302)
            self.assertIn("회의록 편집",client.get("/topics").get_data(as_text=True))
            self.assertIn("회의록",client.get("/source/2").get_data(as_text=True))
            self.assertEqual(self.db.execute("SELECT count(*) n FROM classification WHERE manual").fetchone()["n"],2)
            self.assertEqual(client.post("/logout",data={"csrf":"wrong"}).status_code,403)
            self.assertEqual(client.post("/logout",data={"csrf":"fixture"}).status_code,302)
            self.assertEqual(client.get("/library").status_code,401)

    def test_admin_bot_registration(self):
        self.db.execute("INSERT INTO member VALUES(71,true)")
        client=app.test_client()
        with client.session_transaction() as session:
            session.update(uid=71,csrf="test")
        form=dict(csrf="test",action="bot_source_add",author="42",memo="현장 알림")
        with (patch("archive.views.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member",return_value=True),
              patch.dict("os.environ",TELEGRAM_BOT_TOKEN="11:fixture"),patch("archive.views.telegram") as api):
            user={"id":42,"is_bot":False,"username":"notice"}
            api.return_value={"status":"member","user":user}
            self.assertEqual(client.post("/admin",data=form).status_code,400)
            user["is_bot"]=True
            self.assertEqual(client.post("/admin",data=form).status_code,302)
            self.assertFalse(self.db.execute("SELECT allow_ai FROM bot_source").fetchone()["allow_ai"])
            self.assertIn("현장 알림",client.get("/admin/telegram").get_data(as_text=True))
            self.assertEqual(client.post("/admin",data=dict(form,action="bot_source_policy",chat=-7,allow_ai="on",memo="야간 알림")).status_code,302)
            self.assertEqual(self.db.execute("SELECT allow_ai,memo FROM bot_source").fetchone(),{"allow_ai":True,"memo":"야간 알림"})
            self.assertEqual(client.post("/admin",data=dict(form,action="bot_source_policy",chat=-7,memo="")).status_code,302)
            self.assertEqual(self.db.execute("SELECT memo FROM bot_source").fetchone()["memo"],"")
            self.assertEqual(client.post("/admin",data=dict(form,action="bot_source_remove",chat=-7)).status_code,302)
            self.assertIsNone(self.db.execute("SELECT 1 FROM bot_source").fetchone())

    def test_all_chats_list(self):
        for mid,kind in ((1,"text"),(2,"document"),(3,"text")):
            apply(self.db,-7,mid,1,author=71,body="회의록",kind=kind,sent_at=f"2026-11-0{mid}")
        admit(self.db,71)
        with (app.test_client() as client,patch("archive.views.connect",lambda: contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member")):
            with client.session_transaction() as session:
                session.update(uid=71,csrf="test")
            doc=client.get("/timeline?q=회의&kind=document&author=71&start=2026-11-01&end=2026-11-02")
            self.assertIn("검색 결과 1건",doc.get_data(as_text=True))
            self.assertIn('href="/source/2"',doc.get_data(as_text=True))
            oldest=client.get("/timeline?sort=old").get_data(as_text=True)
            self.assertLess(oldest.index('href="/source/1"'),oldest.index('href="/source/3"'))
            self.assertEqual(client.get("/timeline?sort=bad").status_code,400)

    def test_search_operators(self):
        from archive.commands import list_preview
        for mid,body in enumerate(("구글 서울 현장","구글 현장","네이버 점검","구글 현장 광고","구글 문서"),1):
            apply(self.db,-7,mid,1,author=71,kind="text",body=body,sent_at="2026-11-01")
        self.db.execute("""INSERT INTO attachment(chat,id,object_key,filename,digest,search_text)
            VALUES(-7,5,gen_random_uuid(),'공정표.pdf','test','현장 점검')""")
        admit(self.db,71)
        with (app.test_client() as client,patch("archive.views.connect",lambda: contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member")):
            with client.session_transaction() as session:
                session.update(uid=71,csrf="test")
            for path in ("/timeline","/library"):
                for query,expected in (("구글 현장 -광고",{1,2,5}),('"구글 현장" -광고 OR 네이버 점검',{2,3}),
                                       ('-"구글 현장"',{1,3,5})):
                    res=client.get(path,query_string={"q":query,"kind":"text"})
                    self.assertEqual(res.status_code,200)
                    self.assertEqual(set(map(int,re.findall(r'href="/source/(\d+)"',res.get_data(as_text=True)))),expected)
                self.assertEqual(client.get(path,query_string={"q":"구글 OR"}).status_code,400)
                self.assertEqual(client.get(path,query_string={"q":'"현장'}).status_code,400)
        preview=list_preview(self.db,-7,term='"구글 현장" -광고 OR 네이버 점검')
        self.assertEqual(preview.count("•"),2)
        self.assertIn("네이버 점검",preview)
        self.assertNotIn("광고",preview)

    def test_timeline_author_link_and_analysis(self):
        for mid,author in ((1,71),(2,71),(3,72)):
            apply(self.db,-7,mid,1,author=author,body="meeting",sent_at="2026-11-01")
        self.db.execute("INSERT INTO service_consent VALUES(-7,71,1,to_timestamp(1))")
        self.db.execute("INSERT INTO classification(chat,id,summary) VALUES(-7,1,'summary')")
        self.db.execute("INSERT INTO daily_result VALUES(-7,1,1)")
        with (app.test_client() as client,patch("archive.views.connect",lambda: contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member")):
            with client.session_transaction() as session:
                session.update(uid=71,csrf="test")
            html=client.get("/timeline?q=meeting&page=2").get_data(as_text=True)
            self.assertIn("대상 제외 · 동의 범위 밖",html)
            link=unescape(re.search(r'href="([^"]*author=71[^"]*)">71</a>',html)[1])
            self.assertNotIn("page=",link)
            self.assertIn("q=meeting",link)
            page=client.get(link).get_data(as_text=True)
            self.assertIn("검색 결과 2건",page)
            self.assertIn("분석 완료",page)
            self.assertIn("분석 대상 · 보류",page)
            self.assertNotIn('href="/source/3"',page)

    def test_timeline_surrounding_minutes(self):
        self.db.execute("SET LOCAL TIME ZONE 'Asia/Seoul'")
        for mid,stamp in enumerate(("23:28:59","23:29:00","23:59:18","00:29:59","00:30:00"),1):
            day = "2026-12-04" if mid<=3 else "2026-12-05"
            apply(self.db,-7,mid,1,author=70+mid,body="anchor" if mid==3 else "context",sent_at=day+" "+stamp)
        with (app.test_client() as client,patch("archive.views.connect",lambda:contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member")):
            with client.session_transaction() as state:
                state.update(uid=73,csrf="test")
            html=client.get("/timeline?q=anchor&author=73").get_data(as_text=True)
            link=unescape(re.search(r'href="([^"]+)" title="앞뒤 30분 대화 보기"',html)[1])
            nearby=client.get(link).get_data(as_text=True)
            self.assertEqual(re.findall(r'href="/source/(\d+)"',nearby),["2","3","4"])
            legacy=client.get("/timeline?start=2026-12-04&end=2026-12-04").get_data(as_text=True)
            self.assertIn('value="2026-12-04T23:59"',legacy)
            self.assertIn("검색 결과 3건",legacy)
            self.assertEqual(client.get("/timeline?start=2026-12-04T23:59&end=2026-12-04T23:58").status_code,400)

    def test_admin_factory_reset(self):
        self.event(1,author=71,body="fixture")
        self.db.execute("INSERT INTO member VALUES(71,true),(72,false)")
        self.db.execute("UPDATE installation SET complete=true")
        clients=[app.test_client(),app.test_client()]
        for uid,c in zip((71,72),clients):
            with c.session_transaction() as session:
                session.update(uid=uid,csrf="test")
        form={"action":"factory_reset","csrf":"test","confirm":"아카이브 초기화"}
        with (patch("archive.views.connect",lambda: contextlib.nullcontext(self.db)),
              patch("archive.setup.connect",lambda: contextlib.nullcontext(self.db)),
              patch("archive.views.require_current_member")):
            self.assertEqual(clients[1].post("/admin",data=form).status_code,403)
            self.assertEqual(clients[0].post("/admin",data=dict(form,confirm="")).status_code,400)
            self.assertEqual(clients[0].post("/admin",data=form).location,"/setup")
            self.assertEqual(clients[1].get("/library").status_code,401)
            self.assertIn("수집할 Telegram 채팅",clients[0].get("/setup").get_data(as_text=True))
            for table in ("connection","member","message"):
                self.assertIsNone(self.db.execute(f"SELECT 1 FROM {table}").fetchone())
            self.assertEqual(self.db.execute("SELECT generation,receiver_revision,session_revision FROM installation").fetchone(),
                             {"generation":1,"receiver_revision":1,"session_revision":1})
            from archive.credentials import telegram_settings
            with patch.dict("os.environ",TELEGRAM_CHAT_ID="-7",TELEGRAM_BOT_TOKEN="old",TELEGRAM_API_ID="1",TELEGRAM_API_HASH="old"):
                self.assertIsNone(telegram_settings(self.db))

    def test_topics(self):
        self.event(1, body="합성")
        change_topic(
            self.db, MultiDict({"action": "split", "name": "분리", "messages": "1"})
        )
        self.event(2, body="수정")
        self.assertTrue(
            self.db.execute("SELECT manual FROM classification").fetchone()["manual"]
        )

    def test_http(self):
        self.event(1, author=77, body="가나다")
        admit(self.db, 77)
        with (
            app.test_client() as client,
            patch("archive.views.require_current_member"),
            patch("archive.views.connect", lambda: contextlib.nullcontext(self.db)),
        ):
            self.assertEqual(client.get("/library").status_code, 401)
            with client.session_transaction() as session:
                session.update(uid=77, csrf="fixture")
            self.assertIn(
                "가나다", client.get("/library?q=가나").get_data(as_text=True)
            )
            self.assertEqual(client.get("/timeline").status_code, 200)
            overview = client.get("/admin").get_data(as_text=True)
            controls = {"telegram": "collection_limits", "members": "service_invite",
                        "data": "cleanup_extensions", "ai": "backlog_options",
                        "brand": "site_name", "privacy": "preview", "reset": "factory_reset"}
            for section, action in controls.items():
                url = "/admin/" + section
                self.assertIn(f'href="{url}"', overview)
                self.assertNotIn(f'value="{action}"', overview)
                page = client.get(url)
                self.assertEqual(page.status_code, 200)
                html = page.get_data(as_text=True)
                self.assertIn(f'href="{url}" aria-current="page"', html)
                self.assertIn(f'value="{action}"', html)
                for other in set(controls.values()) - {action}:
                    self.assertNotIn(f'value="{other}"', html)
            self.assertEqual(client.post("/admin/ai",data={"action":"question_limit","input_limit":"500",
                "csrf":"fixture"}).location,"/admin/ai#question-budget")
            self.assertEqual(
                client.post("/rooms", data={"name": "방"}).status_code, 403
            )
            room = client.post("/rooms", data={"name": "방", "csrf": "fixture"})
            self.assertEqual(room.status_code, 302)
            self.assertEqual(client.get(room.location).status_code, 200)
            self.assertEqual(
                client.post("/ask", data={"q": "질문", "csrf": "fixture"}).status_code,
                200,
            )
