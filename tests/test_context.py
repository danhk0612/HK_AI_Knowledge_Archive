import json
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from psycopg.types.json import Jsonb

from archive.context import previous
from archive.daily import process_one
from archive.lifecycle import apply, withdraw
from archive.privacy import preset
from archive.web import app
from test_archive import ArchiveFixture


class ContextTests(ArchiveFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.db.execute("INSERT INTO service_consent VALUES(-7,71,1,to_timestamp(0)),(-7,72,1,to_timestamp(0))")
        self.db.execute("UPDATE analysis_control SET ready=true,skip_text_chars=2")
        self.calls=[]

    def add(self,mid,text,minute,author=71,thread=5,parent=None,day=2):
        meta={"message_thread_id":thread}
        if parent:
            meta["reply_id"]=parent
        apply(self.db,-7,mid,1,body=text,author=author,metadata=meta,
              sent_at=f"2026-12-{day:02d} 10:{minute:02d}Z")

    def invoke(self,role,payload):
        self.calls.append((role,payload))
        if role=="embedding":
            return "mock",{"data":[{"embedding":[1,0]}]}
        answer={"summary":"서버 설치 금요일","new_topic":"현장"}
        return "mock",{"choices":[{"message":{"content":json.dumps(answer)}}]}

    def test_reply_context_and_withdrawal(self):
        self.add(1,"서버",1,72,day=1)
        self.add(2,"설치",2,72,parent=1)
        self.add(3,"제외",3,thread=6)
        self.add(4,"거절",4,73)
        self.add(5,"금요일로 확정",5,parent=2)
        self.add(6,"이후",6)
        self.assertTrue(process_one(self.db,self.invoke))
        self.assertEqual([r for r,_ in self.calls],["summary","embedding"])
        data=json.loads(self.calls[0][1]["messages"][1]["content"])
        self.assertEqual([i["text"] for i in data["context"]],["설치","서버"])
        self.assertNotEqual(data["author"],data["context"][0]["author"])
        self.assertIn("서버 설치 금요일",self.calls[1][1]["input"])
        self.assertIn("금요일로 확정",self.calls[1][1]["input"])
        withdraw(self.db,72)
        self.assertIsNone(self.db.execute("SELECT 1 FROM topic").fetchone())
        self.assertIsNone(self.db.execute("SELECT 1 FROM classification").fetchone())
        self.assertEqual(self.db.execute("SELECT id FROM pending_analysis").fetchone()["id"],5)

    def test_stale_context_and_manual_assignment(self):
        self.add(1,"네",1,72)
        self.add(2,"준비하세요",2)
        def edit(role,payload):
            apply(self.db,-7,1,2,body="아니",author=72,sent_at="2026-12-02 10:01Z",metadata={"message_thread_id":5})
            return self.invoke(role,payload)
        process_one(self.db,edit)
        self.assertIsNone(self.db.execute("SELECT 1 FROM daily_result").fetchone())
        self.db.execute("INSERT INTO topic(name) VALUES('수동')")
        self.db.execute("INSERT INTO classification(chat,id,manual,topic) SELECT -7,2,true,id FROM topic")
        process_one(self.db,self.invoke)
        apply(self.db,-7,1,3,deleted=True)
        self.assertEqual(self.db.execute("SELECT t.name,c.summary FROM classification c JOIN topic t ON t.id=c.topic").fetchone(),
                         dict(name="수동",summary=None))

    def test_optional_similarity_limits_privacy_and_off(self):
        self.add(1,"fixture@example.org",1,day=1)
        self.add(2,"x"*150,2,day=1)
        self.add(3,"당일 질문",3)
        self.db.execute("UPDATE installation SET privacy_policy=%s",(Jsonb(preset("strong")),))
        self.db.execute("INSERT INTO classification(chat,id,embedding,model) VALUES(-7,1,'[1,0]','mock'),(-7,2,'[1,0]','mock')")
        row=self.db.execute("SELECT * FROM ai_source WHERE id=3").fetchone()
        options=self.db.execute("SELECT * FROM analysis_control").fetchone()
        self.assertFalse(previous(self.db,row,options))
        options.update(context_similar=True,context_chars=100)
        items=previous(self.db,row,options,"[1,0]","mock")
        self.assertTrue(items)
        self.assertEqual(sum(len(i["text"]) for i in items),100)
        self.assertNotIn("fixture@example.org",str(items))
        options.update(context_enabled=False)
        self.assertFalse(previous(self.db,row,options,"[1,0]","mock"))

    def test_admin_reanalysis(self):
        self.add(1,"첫 자료",1,day=1)
        self.add(2,"둘째 자료",2)
        for _ in range(2):
            process_one(self.db,self.invoke)
        self.db.execute("INSERT INTO member VALUES(71,true)")
        with (app.test_client() as client,patch("archive.views.connect",lambda:nullcontext(self.db)),
              patch("archive.views.require_current_member",return_value=True) as auth):
            with client.session_transaction() as session:
                session.update(uid=71,csrf="test")
            def post(**data):
                return client.post("/admin/ai",data=dict(csrf="test",**data)).status_code
            cfg=dict(action="context_options",context_minutes=18,context_count=5,context_chars=1000,reply_depth=1)
            self.assertEqual(post(**cfg),302)
            self.assertEqual(self.db.execute("SELECT context_enabled,context_count FROM analysis_control").fetchone(),
                             dict(context_enabled=False,context_count=5))
            self.assertEqual(post(**{**cfg,"reply_depth":9}),400)
            args=dict(action="reanalyze",start="2026-12-02",end="2026-12-02")
            self.assertEqual(post(**args),400)
            args.update(confirm_reanalysis="on")
            self.db.execute("UPDATE member SET admin=false WHERE id=71")
            auth.return_value=False
            self.assertEqual(post(**args),403)
            self.db.execute("UPDATE member SET admin=true WHERE id=71")
            auth.return_value=True
            self.assertEqual(post(**args),302)
            self.assertIn("재분석 요청 1건",client.get("/admin/ai").get_data(as_text=True))
            self.assertEqual(post(**args),302)
            self.assertIn("재분석 요청 0건",client.get("/admin/ai").get_data(as_text=True))
            self.assertEqual(self.db.execute("SELECT id FROM pending_analysis").fetchall(),[{"id":2}])
            self.assertTrue(process_one(self.db,self.invoke,queue="requested"))
            self.assertIsNone(self.db.execute("SELECT 1 FROM pending_analysis").fetchone())
