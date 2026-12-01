import unittest
from unittest.mock import patch

import test_archive

from archive.telegram import group_question


class Questions(test_archive.ArchiveFixture, unittest.TestCase):
    def test_explicit_only(self):
        msg = {"chat": {"id": -7}, "from": {"id": 2, "is_bot": False}, "text": "안녕"}
        self.assertIsNone(group_question(self.db, msg, "bot", {2}))
        msg["text"] = "/ask@bot 합성"
        with patch("archive.telegram.answer", return_value=("결과", [3])) as call:
            self.assertIsNone(group_question(self.db, msg, "bot", set()))
            self.assertIsNone(
                group_question(self.db, {**msg, "chat": {"id": -8}}, "bot", {2})
            )
            self.assertEqual(
                group_question(self.db, msg, "bot", {2}),
                {"chat_id": -7, "text": "결과\n출처 #3"},
            )
            self.assertEqual(call.call_args.kwargs["role"], "telegram_chat")
