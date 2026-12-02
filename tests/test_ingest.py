import unittest
from io import BytesIO

import test_archive

from archive.consent import group_text
from archive.lifecycle import withdraw
from archive.ingest import expire, receive
from archive.lifecycle import reconcile


class Ingest(test_archive.ArchiveFixture, unittest.TestCase):
    def test_personal_consent_boundary(self):
        def deliver(mid, body, author=7, new=True):
            msg = {"chat_id": -7, "id": mid, "date": 1700000000,
                   "sender_id": {"user_id": author},
                   "content": {"@type": "messageText", "text": {"text": body}}}
            return group_text(self.db, msg, new=new, human_member=lambda chat, uid: uid == 7)

        self.assertFalse(deliver(1, "동의 전"))
        self.assertFalse(deliver(2, "/consent", new=False))
        self.assertFalse(deliver(3, "아직 동의 전"))
        deliver(4, "/consent")
        self.assertFalse(deliver(1, "동의 전 글의 수정", new=False))
        self.assertFalse(deliver(5, "다른 작성자", author=8))
        self.assertTrue(deliver(6, "동의 후"))
        self.assertEqual(self.db.execute("SELECT count(*) n FROM message").fetchone()["n"], 1)
        withdraw(self.db, 7)
        deliver(4, "/consent")
        self.assertFalse(deliver(7, "철회 후"))

    def test_large_file_and_expiry(self):
        msg = {
            "chat": {"id": -7},
            "message_id": 10,
            "date": 1700000000,
            "from": {"id": 7, "is_bot": False},
            "document": {"file_name": "../../example"},
            "caption": "시험",
        }
        update = {"update_id": 100, "message": msg}
        self.assertFalse(receive(self.db, update, set(), root=self.root))
        payload = bytes(21 * 1024 * 1024)
        self.assertTrue(
            receive(
                self.db,
                update,
                {7},
                root=self.root,
                files=[("../../example", BytesIO(payload))],
            )
        )
        self.assertEqual(next(self.root.iterdir()).stat().st_size, len(payload))
        self.assertFalse(receive(self.db, update, {7}, root=self.root))
        self.db.execute("UPDATE retention SET days=1")
        self.assertEqual(expire(self.db, self.root), 1)
        reconcile(self.db, self.root)
        self.assertEqual(list(self.root.iterdir()), [])
        row = self.db.execute(
            "SELECT metadata,body,author FROM message WHERE deleted"
        ).fetchone()
        self.assertTrue(all(v is None for v in row.values()))

    def test_excluded_and_unavailable(self):
        msg = {
            "chat": {"id": -7},
            "message_id": 10,
            "date": 1700000000,
            "from": {"id": 7, "is_bot": False},
            "photo": [],
        }
        for field, value in (
            ("forward_origin", {}),
            ("sender_chat", {}),
            ("has_protected_content", True),
        ):
            self.assertFalse(
                receive(
                    self.db,
                    {"update_id": 99, "message": {**msg, field: value}},
                    {7},
                    root=self.root,
                )
            )
        self.assertTrue(
            receive(self.db, {"update_id": 100, "message": msg}, {7}, root=self.root)
        )
        self.assertEqual(
            self.db.execute("SELECT file_status FROM message").fetchone()[
                "file_status"
            ],
            "unavailable",
        )
