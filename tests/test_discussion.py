import unittest

import test_archive

from archive.db import RECEIVER_LOCK, connect
from archive.discussion import summarize_group
from archive.lifecycle import apply


class Discussion(test_archive.ArchiveFixture, unittest.TestCase):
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
