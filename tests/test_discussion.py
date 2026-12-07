import unittest

import test_archive

from archive.db import RECEIVER_LOCK, connect
from archive.discussion import summarize_group
from archive.lifecycle import apply


class Discussion(test_archive.ArchiveFixture, unittest.TestCase):
    def test_short_replies_remain_evidence(self):
        from archive.ai import reply_evidence
        from archive.daily import process_one
        db=self.db
        db.execute("UPDATE analysis_control SET skip_text_chars=2,ready=true")
        db.execute("INSERT INTO service_consent VALUES(-7,71,1,to_timestamp(0))")
        def add(mid,body,author=71,kind="text",metadata=None):
            apply(db,-7,mid,1,author=author,body=body,kind=kind,metadata=metadata,sent_at="2026-12-01 08:00Z")
        add(1,"배포를 진행할까요?")
        tid=db.execute("INSERT INTO topic(name) VALUES('배포') RETURNING id").fetchone()["id"]
        db.execute("INSERT INTO classification(chat,id,topic,summary) VALUES(-7,1,%s,'배포 여부 질문')",(tid,))
        db.execute("INSERT INTO daily_result VALUES(-7,1,1)")
        add(2," 보류 ",metadata={"reply_id":1})
        add(3,"취소",72,metadata={"reply_id":1})
        add(4,"네")
        self.assertFalse(process_one(db,lambda *_:self.fail("짧은 본문의 개별 AI 호출")))
        self.assertEqual([r["id"] for r in reply_evidence(db,[1],None)],[2])
        self.assertFalse(reply_evidence(db,[1],["1/1","2/2"]))
        self.assertEqual([r["id"] for r in reply_evidence(db,[2],["1/1","2/1"])],[1])
        def provider(role,payload):
            self.assertIn("보류",payload["messages"][-1]["content"])
            self.assertNotIn("취소",payload["messages"][-1]["content"])
            return "fixture",{"choices":[{"message":{"content":"배포 보류"}}]}
        self.assertTrue(summarize_group(db,provider))
        self.assertEqual({r["id"] for r in db.execute("SELECT id FROM discussion_source")},{1,2})
        add(5,"연기",metadata={"reply_id":1})
        self.assertTrue(summarize_group(db,provider))
        apply(db,-7,2,2,deleted=True)
        self.assertIsNone(db.execute("SELECT 1 FROM discussion").fetchone())
        add(6,"abc")
        add(7,"네",kind="photo")
        self.assertEqual({r["id"] for r in db.execute("SELECT id FROM pending_analysis")},{6,7})
        db.execute("UPDATE analysis_control SET skip_text_chars=0")
        self.assertIn(4,{r["id"] for r in db.execute("SELECT id FROM pending_analysis")})

    def test_summary_invalidation(self):
        receiver = connect()
        self.addCleanup(receiver.close)
        receiver.execute("SELECT pg_advisory_lock(%s)", (RECEIVER_LOCK,))
        tid = self.db.execute(
            "INSERT INTO topic(name) VALUES('주제') RETURNING id"
        ).fetchone()["id"]
        self.db.execute("INSERT INTO service_consent VALUES(-7,71,1,'2026-11-01')")
        for mid in (1, 2):
            apply(self.db, -7, mid, 1, author=71, body="합성", sent_at="2026-12-01 08:00Z")
            self.db.execute(
                "INSERT INTO classification(chat,id,topic,summary) VALUES(-7,%s,%s,'근거')",
                (mid, tid),
            )

        def provider(role, payload):
            return "fixture", {"choices": [{"message": {"content": "두 자료의 결론"}}]}

        self.assertTrue(summarize_group(self.db, provider))
        self.assertFalse(summarize_group(self.db, provider))
        self.assertEqual(
            len(self.db.execute("SELECT * FROM discussion_source").fetchall()), 2
        )
        apply(self.db, -7, 1, 2, deleted=True)
        self.assertIsNone(self.db.execute("SELECT * FROM discussion").fetchone())
