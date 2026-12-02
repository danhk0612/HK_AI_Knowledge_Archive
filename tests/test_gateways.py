import os
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from test_archive import ArchiveFixture

from archive.ai import Unavailable, call


class Gateways(ArchiveFixture, unittest.TestCase):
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
