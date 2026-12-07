import base64
import json
import unittest
from io import BytesIO

from PIL import Image

from archive.ai import Unavailable, answer, evidence_excerpt
from archive.lifecycle import apply, withdraw
from archive.media import searchable_text
from test_archive import ArchiveFixture


class AnalysisLimits(ArchiveFixture, unittest.TestCase):
    def test_budgeted_search_keeps_final_and_records_only_counts(self):
        db = self.db
        db.execute("UPDATE analysis_control SET question_input_limit=11000")
        db.execute("INSERT INTO service_consent VALUES(-7,2,1,to_timestamp(0))")
        for mid in range(1,9):
            apply(db,-7,mid,1,author=2,sent_at="2026-12-02",body="밸브 교체 "+("긴 원문 "*500))
        def invoke(role,payload):
            usage = {"prompt_tokens":100}
            if role=="embedding":
                return "fixture", {"data":[{"embedding":[0.2,0.8]}],"usage":usage}
            ctx = json.loads(payload["messages"][1]["content"])
            if "searches" not in ctx:
                content = json.dumps({"queries":[{"terms":["밸브"],"scope":"all","author":""}],
                                      "need":"점검 결과","start":None,"end":None})
            elif ctx.get("stage")=="assess_evidence":
                content = '{"queries":[]}'
            elif "최종 한국어 답변" in payload["messages"][0]["content"]:
                self.assertTrue(ctx["sources"])
                content = json.dumps({"answer":"밸브 교체","sources":[ctx["sources"][0]["number"]]})
            else:
                content = "교체 결정"
            return "fixture", {"choices":[{"message":{"content":content}}],"usage":usage}
        body,refs = answer(db,"밸브 점검 결과를 알려줘",invoke)
        self.assertEqual(body,"밸브 교체")
        self.assertEqual(len(refs),1)
        stats = db.execute("SELECT * FROM question_step_usage ORDER BY id").fetchall()
        self.assertEqual(len({r["asked"] for r in stats}),1)
        self.assertLessEqual(sum(r["estimated"] for r in stats),11000)
        self.assertEqual(stats[-1]["stage"],"최종 검토")
        self.assertEqual(stats[-1]["reported"],100)
        self.assertIn("근거 축소",[r["status"] for r in stats])
        db.execute("UPDATE analysis_control SET question_input_limit=1")
        with self.assertRaises(Unavailable):
            answer(db,"이 요청은 실행되면 안 됨",lambda *args:self.fail("limit bypass"))
        self.assertEqual(db.execute("SELECT status FROM question_step_usage ORDER BY id DESC LIMIT 1").fetchone()["status"],"한도 차단")

    def test_admin_limit_and_stage_display(self):
        from contextlib import nullcontext
        from unittest.mock import patch
        from archive.web import app
        self.db.execute("INSERT INTO member VALUES(2,true),(3,false)")
        self.db.execute("""INSERT INTO question_step_usage(asked,stage,estimated,reported,status)
            VALUES('00000000-0000-0000-0000-000000000002','최종 검토',150,99,'호출')""")
        form = {"csrf":"test","action":"question_limit","input_limit":"12000"}
        with (app.test_client() as browser,patch("archive.views.connect",lambda:nullcontext(self.db)),
              patch("archive.views.require_current_member",return_value=True)):
            with browser.session_transaction() as cookie:
                cookie.update(uid=3,csrf="test")
            self.assertEqual(browser.post("/admin",data=form).status_code,403)
            with browser.session_transaction() as cookie:
                cookie.update(uid=2)
            self.assertEqual(browser.post("/admin",data=form).status_code,302)
            self.assertEqual(self.db.execute("SELECT question_input_limit FROM analysis_control").fetchone()["question_input_limit"],12000)
            page = browser.get("/admin/ai").get_data(as_text=True)
            self.assertIn("최종 검토",page)
            self.assertIn("12000",page)
            self.assertEqual(browser.post("/admin",data={**form,"input_limit":"-1"}).status_code,400)

    def test_long_document_uses_distant_passages(self):
        body = "[파일: 점검.pdf]\n[PDF 1쪽]\n구글 현장 점검\n"+("반복 단락\n"*1000)+"[PDF 8쪽]\n결론: 밸브 교체"
        excerpt = evidence_excerpt(body,["구글 현장","결론"],"현장 결론은?")
        self.assertIn("점검.pdf",excerpt)
        self.assertIn("1쪽",excerpt)
        self.assertIn("8쪽",excerpt)
        self.assertIn("밸브 교체",excerpt)
        self.assertLess(len(excerpt),2200)

    def test_vision_resize_cache_model_and_withdrawal(self):
        db = self.db
        db.execute("INSERT INTO service_consent VALUES(-7,2,1,to_timestamp(0))")
        db.execute("INSERT INTO ai_policy VALUES('vision','fixture','test',1,0.1)")
        original = BytesIO()
        Image.new("RGB",(3000,1500)).save(original,"PNG")
        for mid in (1,2):
            apply(db,-7,mid,1,author=2,sent_at="2026-12-02",kind="photo",files=[("photo.png",BytesIO(original.getvalue()))],root=self.root)
        calls = []
        def invoke(role,data):
            url = data["messages"][0]["content"][1]["image_url"]["url"]
            with Image.open(BytesIO(base64.b64decode(url.partition(",")[2]))) as image:
                self.assertEqual(image.size,(1280,640))
            model = db.execute("SELECT model FROM ai_policy WHERE role='vision'").fetchone()["model"]
            calls.append(model)
            return model, {"choices":[{"message":{"content":"현장 사진"}}]}
        def read(mid):
            row = db.execute("SELECT * FROM ai_source WHERE id=%s",(mid,)).fetchone()
            return searchable_text(db,row,invoke,self.root)
        self.assertEqual(read(1),"현장 사진")
        read(1)
        read(2)
        self.assertEqual(calls,["fixture"])
        db.execute("UPDATE ai_policy SET model='changed'")
        read(2)
        self.assertEqual(calls,["fixture","changed"])
        apply(db,-7,1,2,deleted=True)
        self.assertEqual(db.execute("SELECT count(*) n FROM vision_result").fetchone()["n"],1)
        withdraw(db,2)
        self.assertFalse(db.execute("SELECT 1 FROM vision_result").fetchone())
