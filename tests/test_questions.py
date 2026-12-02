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

    def test_tdlib_question(self):
        source = {"sender_id": {"user_id": 2}, "chat_id": -7,
                  "content": {"@type": "messageText", "text": {"text": "/ask@Bot\n합성"}}}
        with patch("archive.telegram.answer", return_value=("결과", [3])) as answer:
            for overrides in ({"chat_id": -8}, {"is_outgoing": True}, {"edit_date": 1},
                              {"forward_info": {"date": 1}}, {"has_protected_content": True}):
                event = {"@type": "updateNewMessage", "message": {**source, **overrides}}
                self.assertIsNone(group_question(self.db, event, "bot", {2}))
            self.assertIsNone(group_question(self.db, {"@type": "updateMessageContent"}, "bot", {2}))
            answer.assert_not_called()
            event = {"@type": "updateNewMessage", "message": source}
            self.assertEqual(group_question(self.db, event, "bot", {2}),
                             {"chat_id": -7, "text": "결과\n출처 #3"})
            self.assertEqual(answer.call_args.args[1], "합성")
