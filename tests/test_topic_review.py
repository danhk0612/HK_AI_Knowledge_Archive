import json
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from werkzeug.datastructures import MultiDict

from archive.daily import analysis_step
from archive.lifecycle import apply
from archive.topic_review import review_step
from archive.topics import change_topic
from archive.web import app
from test_archive import ArchiveFixture


class TopicReview(ArchiveFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.db.execute("INSERT INTO service_consent VALUES(-7,71,1,to_timestamp(0))")
        self.db.execute("UPDATE analysis_control SET ready=true,skip_text_chars=2,interval_minutes=60,next_run_at=now()+interval '1 hour'")
        self.add(1,1)
        self.add(2,2)

    def add(self,mid,day):
        apply(self.db,-7,mid,1,author=71,body="배포 점검",sent_at=f"2026-12-{day:02d} 10:00Z")
        self.db.execute("""INSERT INTO classification(chat,id,summary,embedding,model)
            VALUES(-7,%s,'배포 점검','[1,0]','fixture')""",(mid,))
        self.db.execute("INSERT INTO daily_result VALUES(-7,%s,1)",(mid,))

    def response(self,topic=None):
        answer=dict(ids=[1,2],name="배포 절차",tags=["배포"],topic=topic)
        return "fixture",{"choices":[{"message":{"content":json.dumps(answer)}}]}

    def test_create_short_context_and_delete(self):
        for mid,author,body in [(3,71,"승인"),(4,72,"비밀")]:
            apply(self.db,-7,mid,1,author=author,body=body,sent_at="2026-12-02 10:01Z")
        def invoke(role,payload):
            self.assertEqual(role,"summary")
            data=payload["messages"][1]["content"]
            self.assertIn("승인",data)
            self.assertNotIn("비밀",data)
            return self.response()
        self.assertTrue(review_step(self.db,invoke))
        self.assertTrue(review_step(self.db,invoke))
        self.assertFalse(review_step(self.db,invoke))
        self.assertFalse(review_step(self.db,invoke))
        state=self.db.execute("SELECT created,assigned,finished FROM topic_review").fetchone()
        self.assertEqual(state,dict(created=1,assigned=2,finished=True))
        self.assertEqual(self.db.execute("SELECT count(*) n FROM topic_source").fetchone()["n"],3)
        apply(self.db,-7,3,2,deleted=True)
        self.assertIsNone(self.db.execute("SELECT 1 FROM topic").fetchone())

    def test_auto_update_manual_protection(self):
        tid=self.db.execute("INSERT INTO topic(name,source_chat,source_id) VALUES('이전',-7,1) RETURNING id").fetchone()["id"]
        self.db.execute("UPDATE classification SET topic=%s WHERE id=1",(tid,))
        self.assertTrue(review_step(self.db,lambda *_:self.response(tid)))
        self.assertTrue(review_step(self.db,lambda *_:self.response(tid)))
        self.assertEqual(self.db.execute("SELECT name,tags FROM topic").fetchone(),dict(name="배포 절차",tags=["배포"]))
        change_topic(self.db,MultiDict(dict(action="rename",topic=tid,name="직접 편집")))
        self.add(3,3)
        self.assertTrue(review_step(self.db,lambda *_:self.response(tid)))
        self.assertEqual(self.db.execute("SELECT name FROM topic").fetchone()["name"],"직접 편집")
        self.assertIsNone(self.db.execute("SELECT 1 FROM topic_source").fetchone())

    def test_stale_result(self):
        def invoke(*args):
            apply(self.db,-7,1,2,deleted=True)
            return self.response()
        self.assertTrue(review_step(self.db,invoke))
        self.assertTrue(review_step(self.db,invoke))
        self.assertIsNone(self.db.execute("SELECT 1 FROM topic").fetchone())

    def test_request_and_retry(self):
        self.db.execute("INSERT INTO member VALUES(71,true)")
        with (app.test_client() as browser,patch("archive.views.connect",lambda:nullcontext(self.db)),
              patch("archive.views.require_current_member") as check):
            with browser.session_transaction() as session:
                session.update(uid=71,csrf="test")
            form=dict(action="review_topics",csrf="test")
            check.return_value=False
            self.assertEqual(browser.post("/topics",data=form).status_code,403)
            check.return_value=True
            self.assertEqual(browser.post("/topics",data=form).status_code,302)
            self.assertIn("실행 대기",browser.get("/topics").get_data(as_text=True))
            with patch("archive.daily.review_step",side_effect=lambda db:review_step(db,lambda *_:self.response())):
                self.assertEqual(analysis_step(self.db),0)
                analysis_step(self.db)
                analysis_step(self.db)
            self.assertIn("자료 배정 2건",browser.get("/topics").get_data(as_text=True))

    def test_ambiguous_group_waits_for_manual_retry(self):
        self.assertTrue(review_step(self.db))
        def empty(*args):
            return "fixture",{"choices":[{"message":{"content":'{"ids":[]}'}}]}
        self.assertTrue(review_step(self.db,empty))
        self.assertFalse(review_step(self.db))
        self.assertFalse(review_step(self.db))
        self.db.execute("UPDATE topic_review SET requested=true")
        self.assertTrue(review_step(self.db))
        self.assertTrue(review_step(self.db,lambda *_: self.response()))
        self.assertEqual(self.db.execute("SELECT assigned FROM topic_review").fetchone()["assigned"],2)

    def test_automatic_schedule_and_invalid_response(self):
        self.db.execute("UPDATE analysis_control SET next_run_at=now()-interval '1 minute'")
        self.assertEqual(analysis_step(self.db),0)
        self.assertFalse(review_step(self.db,lambda *_: self.response(500)))
        self.assertTrue(self.db.execute("SELECT failed FROM topic_review").fetchone()["failed"])
        self.assertFalse(review_step(self.db))
        self.assertIsNone(self.db.execute("SELECT 1 FROM topic").fetchone())
