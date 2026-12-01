import contextlib
import json
import unittest
from unittest.mock import patch

import test_archive
from werkzeug.datastructures import MultiDict

from archive.access import admit
from archive.ai import Unavailable, answer, reserve
from archive.daily import process_one
from archive.topics import change_topic
from archive.web import app


class Features(test_archive.ArchiveFixture, unittest.TestCase):
    def test_ai(self):
        self.event(1, body="합성 문서")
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
            patch("archive.views.connect", lambda: contextlib.nullcontext(self.db)),
        ):
            self.assertEqual(client.get("/library").status_code, 401)
            with client.session_transaction() as session:
                session.update(uid=77, csrf="fixture")
            self.assertIn(
                "가나다", client.get("/library?q=가나").get_data(as_text=True)
            )
            self.assertEqual(client.get("/timeline").status_code, 200)
            self.assertEqual(client.get("/admin").status_code, 200)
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
