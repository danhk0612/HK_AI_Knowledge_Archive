import os
import unittest
from contextlib import contextmanager, nullcontext
from unittest.mock import patch

from test_archive import ArchiveFixture

from archive.ai import Unavailable, call, configure_gateway, refresh_analysis, request_backlog
from archive.daily import analysis_step, process_one
from archive.lifecycle import apply
from archive.web import app


class Gateways(ArchiveFixture, unittest.TestCase):
    def test_analysis_interval(self):
        self.db.execute("INSERT INTO member VALUES(2,true)")
        with (app.test_client() as client,patch("archive.views.connect",lambda:nullcontext(self.db)),
              patch("archive.views.require_current_member",return_value=True),
              patch("archive.daily.process_one",return_value=False) as process,
              patch("archive.daily.reindex_one",return_value=False),
              patch("archive.daily.summarize_group",return_value=False)):
            with client.session_transaction() as session:
                session.update(uid=2,csrf="test")
            def save(value):
                return client.post("/admin",data={"csrf":"test","action":"backlog_options","interval_minutes":value}).status_code
            self.assertEqual(save("-1"),400)
            options={"csrf":"test","action":"backlog_options","skip_text_chars":"2"}
            self.assertEqual(client.post("/admin",data=options).status_code,302)
            self.assertEqual(self.db.execute("SELECT skip_text_chars FROM analysis_control").fetchone()["skip_text_chars"],2)
            self.assertEqual(client.post("/admin",data={**options,"skip_text_chars":"-1"}).status_code,400)
            self.assertEqual(save("5"),302)
            self.db.execute("UPDATE analysis_control SET ready=true")
            self.assertGreater(analysis_step(self.db),0)
            process.assert_called_once_with(self.db,queue="requested")
            self.db.execute("UPDATE analysis_control SET next_run_at=now()-interval '1 minute'")
            analysis_step(self.db)
            process.assert_called_with(self.db)
            self.assertTrue(self.db.execute("SELECT next_run_at>now() AS scheduled FROM analysis_control").fetchone()["scheduled"])
            self.assertEqual(save("0"),302)
            process.side_effect=lambda db,queue="daily": queue=="daily"
            self.assertEqual(analysis_step(self.db),0)
            self.db.execute("UPDATE analysis_control SET ready=false")
            process.reset_mock()
            self.assertEqual(analysis_step(self.db),60)
            process.assert_not_called()
            self.assertEqual(save(""),302)
            self.assertIsNone(self.db.execute("SELECT interval_minutes FROM analysis_control").fetchone()["interval_minutes"])

    def setUp(self):
        super().setUp()
        self.db.execute("INSERT INTO ai_limit VALUES(true, 2)")
        self.db.execute("""INSERT INTO ai_policy VALUES
            ('summary','fixture','OpenAI',2,1,'openai'),
            ('embedding','fixture','OpenAI',2,1,'openai'),
            ('web_chat','fixture','OpenAI',2,1,DEFAULT)""")

        @contextmanager
        def connection():
            with self.db.transaction():
                yield self.db

        self.enterContext(patch("archive.ai.connect", connection))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "ENABLE_OPENAI": "1",
                    "OPENAI_API_KEY": "direct-fixture",
                    "ENABLE_OPENROUTER": "1",
                    "OPENROUTER_API_KEY": "router-fixture",
                },
            )
        )
        self.post = self.enterContext(patch("archive.ai.requests.post"))

    def test_web_key_lifecycle(self):
        self.db.execute("INSERT INTO member VALUES(71,true),(72,false)")
        owner, guest = app.test_client(), app.test_client()
        for client, uid in ((owner,71),(guest,72)):
            with client.session_transaction() as session:
                session.update(uid=uid,csrf="fixture")
        form = {"csrf":"fixture","action":"ai_gateway","gateway":"openai","enabled":"on",
                "key_action":"replace","key":"mock-web-secret"}
        with (patch("archive.views.connect",lambda: nullcontext(self.db)),
              patch("archive.views.require_current_member"),
              patch.dict(os.environ,ARCHIVE_SETTINGS_KEY="a1"*32)):
            self.assertEqual(guest.post("/admin",data=form).status_code,403)
            self.assertEqual(owner.post("/admin",data=form).status_code,302)
            page = owner.get("/admin/ai")
            self.assertEqual(page.status_code,200)
            self.assertNotIn(form["key"],page.get_data(as_text=True))
            self.assertNotIn(form["key"].encode(), self.db.execute("SELECT secret FROM ai_gateway").fetchone()["secret"])
            self.post.assert_not_called()
            self.post.return_value.json.return_value = {"choices":[{"message":{"content":"ok"}}]}
            call("summary",{})
            self.assertEqual(self.post.call_args.kwargs["headers"]["Authorization"],"Bearer mock-web-secret")
            page = owner.get("/admin/ai").get_data(as_text=True)
            self.assertIn('aria-label="AI 연결 · 사용 설정됨"',page)
            latest = self.db.execute("SELECT to_char(requested_at AT TIME ZONE 'Asia/Seoul','MM.DD HH24:MI:SS') AS stamp FROM ai_usage").fetchone()["stamp"]
            self.assertIn(latest,page)
            self.assertEqual(owner.post("/admin",data=dict(form,key_action="keep",enabled="",key="")).status_code,302)
            with self.assertRaises(Unavailable):
                call("summary",{})
            self.assertEqual(owner.post("/admin",data=dict(form,key_action="none",enabled="",key="")).status_code,302)
            self.assertIsNone(self.db.execute("SELECT secret FROM ai_gateway").fetchone()["secret"])
            self.assertEqual(self.post.call_count,1)

    def test_openai_catalog_uses_admin_key_only(self):
        with (app.test_client() as browser, patch("archive.views.connect", lambda: nullcontext(self.db)),
              patch("archive.views.require_current_member") as member, patch("archive.ai.requests.get") as get):
            with browser.session_transaction() as session:
                session.update(uid=71, csrf="fixture")
            path = "/admin/openai-models"
            member.return_value = False
            self.assertEqual(browser.get(path).status_code, 403)
            member.return_value = True
            configure_gateway(self.db, "openai", False, "environment", "")
            self.assertEqual(browser.get(path).status_code, 503)
            get.assert_not_called()
            configure_gateway(self.db, "openai", True, "environment", "")
            get.return_value.status_code = 200
            get.return_value.json.return_value = {"data": [{"id":"model-b"}, {"id":"model-a"}, {"id":"model-b"}]}
            self.assertEqual(browser.get(path).json, {"models":["model-a", "model-b"]})
            self.assertEqual(get.call_args.args, ("https://api.openai.com/v1/models",))
            self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer direct-fixture")
            get.return_value.status_code = 401
            self.assertIn("조회 권한", browser.get(path).json["error"])
            self.post.assert_not_called()

    def test_backlog_manual_and_automatic_resume(self):
        db = self.db
        db.execute("INSERT INTO service_consent VALUES(-7,71,1,'2026-10-01')")
        def event(mid, version=1):
            apply(db,-7,mid,version,author=71,sent_at="2026-11-01",body="합성")
        def queues():
            return {r["id"]:r["analysis_queue"] for r in db.execute("SELECT id,analysis_queue FROM pending_analysis")}
        def switch(enabled):
            configure_gateway(db,"openai",enabled,"environment","")
            refresh_analysis(db)
        def invoke(role, payload):
            if role=="embedding":
                return "mock", {"data":[{"embedding":[0.1,0.2]}]}
            return "mock", {"choices":[{"message":{"content":'{"summary":"합성","topic":null}'}}]}
        event(1)
        switch(True)
        event(2)
        self.assertEqual(queues(),{1:"held",2:"daily"})
        self.assertTrue(process_one(db,invoke))
        self.assertFalse(process_one(db,invoke))
        self.assertEqual(request_backlog(db),1)
        self.assertEqual(request_backlog(db),0)
        self.assertTrue(process_one(db,invoke,queue="requested"))
        self.assertFalse(process_one(db,invoke,queue="requested"))
        switch(False)
        event(1,2)
        event(3)
        apply(db,-7,3,2,deleted=True)
        db.execute("UPDATE analysis_control SET auto_resume=true")
        switch(True)
        self.assertEqual(queues(),{1:"requested"})
        self.assertTrue(process_one(db,invoke,queue="requested"))
        self.assertEqual(db.execute("SELECT version FROM daily_result WHERE id=1").fetchone()["version"],2)
        self.assertEqual(queues(),{})

    def test_failed_photo_does_not_block_text(self):
        db = self.db
        db.execute("INSERT INTO service_consent VALUES(-7,71,1,'2026-10-01')")
        db.execute("UPDATE analysis_control SET ready=true")
        for mid,kind in ((1,"photo"),(2,"text")):
            apply(db,-7,mid,1,author=71,sent_at="2026-11-02",kind=kind,body="합성")
        def read(db,row,invoke):
            if row["kind"]=="photo":
                raise Unavailable("비전 연결 꺼짐")
            return row["body"]
        def invoke(role,payload):
            return ("mock", {"data":[{"embedding":[0.2]}]} if role=="embedding" else
                    {"choices":[{"message":{"content":'{"summary":"합성"}'}}]})
        with patch("archive.daily.searchable_text",read):
            self.assertTrue(process_one(db,invoke))
            self.assertTrue(process_one(db,invoke))
            self.assertFalse(process_one(db,invoke))
        self.assertEqual(db.execute("SELECT id FROM daily_result").fetchone()["id"],2)
        self.assertEqual(request_backlog(db),0)
        self.assertEqual(request_backlog(db,include_review=True),1)

    def test_nonfinite_budget_is_rejected(self):
        self.db.execute("INSERT INTO member VALUES(71,true)")
        with (app.test_client() as client, patch("archive.views.connect",lambda: nullcontext(self.db)),
              patch("archive.views.require_current_member")):
            with client.session_transaction() as session:
                session.update(uid=71,csrf="fixture")
            form = {"role":"summary","csrf":"fixture","gateway":"openai","model":"fixture",
                    "total":"2","monthly":"2","bound":"1"}
            for field,value in (("total","Infinity"),("monthly","NaN"),("bound","-1")):
                self.assertEqual(client.post("/admin",data=dict(form,**{field:value})).status_code,400)
            self.db.execute("UPDATE ai_limit SET monthly_usd='Infinity'")
            with self.assertRaises(Unavailable):
                call("summary",{})
            self.post.assert_not_called()
            self.assertIsNone(self.db.execute("SELECT 1 FROM ai_usage").fetchone())

    def test_optional_budgets(self):
        from decimal import Decimal
        from itertools import product
        self.db.execute("INSERT INTO member VALUES(71,true)")
        self.post.return_value.json.return_value = {"choices":[{}],"usage":{"total_tokens":4}}
        with (app.test_client() as client, patch("archive.views.connect",lambda: nullcontext(self.db)),
              patch("archive.views.require_current_member")):
            with client.session_transaction() as session:
                session.update(uid=71,csrf="fixture")
            form=dict(role="summary",csrf="fixture",gateway="openai",model="fixture")
            for total,monthly,bound in product(("", "1"),("", "0.50"),("", "0.10")):
                with self.subTest(total=total,monthly=monthly,bound=bound):
                    res=client.post("/admin",data=dict(form,total=total,monthly=monthly,bound=bound))
                    self.assertEqual(res.status_code,302)
                    call("summary",{})
                    amount=self.db.execute("SELECT amount FROM ai_usage ORDER BY id DESC LIMIT 1").fetchone()["amount"]
                    self.assertEqual(amount,Decimal(bound) if bound else Decimal("0.01") if total or monthly else None)
            for key in ("total","monthly"):
                self.assertEqual(client.post("/admin",data=dict(form,**{key:"0"})).status_code,302)
                with self.assertRaises(Unavailable):
                    call("summary",{})
            self.assertEqual(self.post.call_count,8)

    def test_direct_chat_and_embedding(self):
        self.post.return_value.json.return_value = {
            "choices": [{"message": {"content": "ok"}}], "usage": {"total_tokens":19}
        }
        call("summary", {"messages": [], "max_tokens": 12})
        self.assertEqual(self.db.execute("SELECT gateway,model,total_tokens,settled FROM ai_usage").fetchone(),
                         {"gateway":"openai","model":"fixture","total_tokens":19,"settled":False})
        args, kwargs = self.post.call_args
        self.assertEqual(args[0], "https://api.openai.com/v1/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer direct-fixture")
        self.assertEqual(
            kwargs["json"],
            {
                "model": "fixture",
                "messages": [],
                "store": False,
                "max_completion_tokens": 12,
            },
        )
        self.post.return_value.json.return_value = {"data": [{"embedding": [0.1]}]}
        model, _ = call("embedding", {"input": "합성"})
        self.assertEqual(model, "openai-direct:fixture")
        self.assertEqual(
            self.post.call_args.args[0], "https://api.openai.com/v1/embeddings"
        )
        self.assertEqual(
            self.post.call_args.kwargs["json"], {"model": "fixture", "input": "합성"}
        )
        with self.assertRaises(Unavailable):
            call("summary", {})
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(
            self.db.execute(
                "SELECT sum(amount) amount FROM ai_usage WHERE NOT settled"
            ).fetchone()["amount"],
            2,
        )

    def test_router_default_and_disabled_direct(self):
        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": ""}),
            self.assertRaises(Unavailable),
        ):
            call("summary", {})
        self.post.assert_not_called()
        self.assertIsNone(self.db.execute("SELECT id FROM ai_usage").fetchone())
        self.post.return_value.json.return_value = {"usage": {"cost": "0.25", "total_tokens":23}}
        call("web_chat", {"messages": []})
        args, kwargs = self.post.call_args
        self.assertEqual(args[0], "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer router-fixture")
        self.assertTrue(kwargs["json"]["provider"]["zdr"])
        self.assertEqual(self.db.execute("SELECT total_tokens FROM ai_usage").fetchone()["total_tokens"],23)
        self.assertTrue(
            self.db.execute("SELECT settled FROM ai_usage").fetchone()["settled"]
        )
