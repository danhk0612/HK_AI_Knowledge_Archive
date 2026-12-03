import unittest
from unittest.mock import Mock, patch
from io import BytesIO

import test_archive

from archive.consent import group_text, receive_event, remove_group_message
from archive.consent_files import queue_file, finish_file
from archive.lifecycle import apply, withdraw
from archive.ingest import expire, receive
from archive.lifecycle import reconcile


class Ingest(test_archive.ArchiveFixture, unittest.TestCase):
    def test_bot_source_lifecycle(self):
        from archive.access import eligible
        self.db.execute("INSERT INTO bot_source VALUES(-7,42,'notify',to_timestamp(10),false)")
        msg={"chat_id":-7,"id":4,"date":9,"sender_id":{"user_id":42},
             "content":{"@type":"messageText","text":{"text":"/help"}}}
        send=Mock()
        def deliver():
            receive_event(self.db,{"@type":"updateNewMessage","message":msg},-7,send)
        deliver()
        self.assertIsNone(self.db.execute("SELECT 1 FROM message").fetchone())
        msg["date"]=10
        deliver()
        send.assert_not_called()
        self.assertIsNone(eligible(self.db,42))
        self.assertIsNone(self.db.execute("SELECT 1 FROM ai_source").fetchone())
        self.assertEqual(self.db.execute("SELECT body,bot_source FROM message").fetchone(),dict(body="/help",bot_source=True))
        msg["content"]["text"]["text"]="/ask edited"
        receive_event(self.db,dict(msg,**{"@type":"message","@extra":"getMessage"}),-7,send)
        self.assertEqual(self.db.execute("SELECT body FROM message").fetchone()["body"],"/ask edited")
        msg.update(id=5,content={"@type":"messageDocument","document":{"file_name":"notice.txt","document":{"id":8}}})
        with patch("archive.consent_files.requests.post") as api,patch.dict("os.environ",TELEGRAM_BOT_TOKEN="fixture"):
            api.return_value.status_code=200
            api.return_value.json.return_value={"result":{"id":-7}}
            deliver()
        self.assertEqual(send.call_args.args,("downloadFile",))
        path=self.root/"notice"
        path.write_bytes(b"notice")
        self.assertTrue(finish_file(self.db,{"@extra":send.call_args.kwargs["@extra"],"id":8,
            "local":{"is_downloading_completed":True,"path":str(path)}},send,root=self.root))
        self.db.execute("UPDATE bot_source SET allow_ai=true")
        self.assertEqual(self.db.execute("SELECT count(*) n FROM ai_source").fetchone()["n"],2)
        receive_event(self.db,{"@type":"updateDeleteMessages","chat_id":-7,"message_ids":[4],
                               "is_permanent":True,"from_cache":False},-7,send)
        self.assertEqual(self.db.execute("SELECT id FROM ai_source").fetchall(),[{"id":5}])

    def test_live_collection_limits(self):
        self.db.execute("UPDATE installation SET text_kib=1, file_mib=1, extensions=ARRAY['pdf']")
        self.db.execute("INSERT INTO service_consent VALUES(-7,7,1,to_timestamp(1))")
        self.db.execute("INSERT INTO collection_consent VALUES(-7,7,1)")
        self.db.execute("INSERT INTO attachment_consent VALUES(-7,7,1)")
        msg = {"id":2,"chat_id":-7,"date":1700000000,"sender_id":{"user_id":7}}
        body = "한"*341 + "a"
        text = {"@type":"messageText","text":{"text":body}}
        self.assertTrue(group_text(self.db,dict(msg,content=text),new=True))
        text["text"]["text"] += "b"
        self.assertFalse(group_text(self.db,dict(msg,content=text),new=False))
        self.assertTrue(self.db.execute("SELECT deleted FROM message WHERE id=2").fetchone()["deleted"])
        send = Mock()
        def queue(name, size, caption=""):
            content = {"@type":"messageDocument","caption":{"text":caption},
                       "document":{"file_name":name,"document":{"id":9,"size":size}}}
            return queue_file(self.db,dict(msg,id=3,content=content),send,new=True,check_group=lambda _:True)
        for name,size,caption in (("a.PDF.exe",1,""),("a",1,""),("a.pdf",0,""),
                                  ("a.pdf",1048577,""),("a.pdf",1,body+"b")):
            self.assertFalse(queue(name,size,caption))
        send.assert_not_called()
        self.assertTrue(queue("a.PDF",1048576,body))
        self.assertEqual(send.call_args.args,("downloadFile",))
        path = self.root / "download"
        path.write_bytes(bytes(1048577))
        event = {"@extra":send.call_args.kwargs["@extra"],"id":9,
                 "local":{"is_downloading_completed":True,"path":str(path)}}
        self.assertFalse(finish_file(self.db,event,send,root=self.root))
        send.assert_called_with("deleteFile",file_id=9)
        self.assertIsNone(self.db.execute("SELECT 1 FROM attachment").fetchone())

    def test_retry_group_protection_check(self):
        self.db.execute("INSERT INTO service_consent VALUES(-7,7,1,to_timestamp(1))")
        self.db.execute("INSERT INTO attachment_consent(chat,author,command_id) VALUES(-7,7,1)")
        apply(self.db, -7, 2, 1, author=7, sent_at="2023-11-14 22:13:20Z", kind="document", body="이전 캡션",
              files=[("old.txt", BytesIO(b"old"))], root=self.root)
        msg = {"@type":"message", "@extra":"getMessage", "chat_id":-7, "id":2, "date":1700000000,
               "sender_id":{"user_id":7}, "content":{"@type":"messageDocument",
               "document":{"file_name":"test.txt","document":{"id":9}}, "caption":{"text":"현재 캡션"}}}
        send = Mock()
        with patch.dict("os.environ", TELEGRAM_BOT_TOKEN="fixture"), patch("archive.consent_files.requests.post") as check:
            check.return_value.status_code = 503
            receive_event(self.db, msg, -7, send)
            self.assertEqual(self.db.execute("SELECT body,deleted,file_status FROM message WHERE id=2").fetchone(),
                             {"body":"", "deleted":False, "file_status":"unavailable"})
            self.assertEqual(send.call_args.args, ("setAlarm",))
            self.assertIsNone(self.db.execute("SELECT 1 FROM attachment WHERE id=2").fetchone())
            alarm = {"@type":"ok", "@extra":send.call_args.kwargs["@extra"]}
            receive_event(self.db, alarm, -7, send)
            send.assert_called_with("getMessage", chat_id=-7, message_id=2)
            check.return_value.status_code = 200
            check.return_value.json.return_value = {"result":{"id":-7}}
            receive_event(self.db, msg, -7, send)
            self.assertEqual(send.call_args.args, ("downloadFile",))
            self.assertEqual(self.db.execute("SELECT body FROM message WHERE id=2").fetchone()["body"], "현재 캡션")
            send.reset_mock()
            receive_event(self.db, alarm, -7, send)
            send.assert_not_called()
            check.return_value.json.return_value["result"]["has_protected_content"] = True
            receive_event(self.db, msg, -7, send)
            self.assertTrue(self.db.execute("SELECT deleted FROM message WHERE id=2").fetchone()["deleted"])

    def test_delete_before_source_replay(self):
        self.db.execute("INSERT INTO service_consent VALUES(-7,7,1,to_timestamp(1))")
        self.db.execute("INSERT INTO collection_consent(chat,author,command_id) VALUES(-7,7,1)")
        deletion = {"@type": "updateDeleteMessages", "chat_id": -7, "message_ids": [12],
                    "is_permanent": True, "from_cache": False}
        def deliver(event):
            receive_event(self.db, event, -7, lambda *args, **kwargs: self.fail("unexpected TDLib request"))
        for ignored in ({"from_cache": True}, {"is_permanent": False}, {"chat_id": -8}):
            deliver({**deletion, **ignored})
        self.assertIsNone(self.db.execute("SELECT 1 FROM message").fetchone())
        deliver(deletion)
        deliver({"@type": "updateNewMessage", "message": {
            "chat_id": -7, "id": 12, "date": 1700000000, "sender_id": {"user_id": 7},
            "content": {"@type": "messageText", "text": {"text": "지연된 원문"}}}})
        deliver(deletion)
        self.assertEqual(self.db.execute("SELECT deleted,author,body,metadata FROM message").fetchall(),
                         [{"deleted": True, "author": None, "body": None, "metadata": None}])

    def test_personal_consent_boundary(self):
        self.db.execute("INSERT INTO service_consent VALUES(-7,7,1,to_timestamp(1))")
        def deliver(mid, body, author=7, new=True, **fields):
            msg = {"chat_id": -7, "id": mid, "date": 1700000000,
                   "sender_id": {"user_id": author},
                   "content": {"@type": "messageText", "text": {"text": body}}, **fields}
            return group_text(self.db, msg, new=new, human_member=lambda chat, uid: uid == 7)

        self.assertFalse(deliver(1, "동의 전"))
        self.assertFalse(deliver(2, "/consent", new=False))
        self.assertFalse(deliver(3, "아직 동의 전"))
        deliver(4, "/consent")
        self.assertFalse(deliver(1, "동의 전 글의 수정", new=False))
        self.assertFalse(deliver(5, "다른 작성자", author=8))
        self.assertTrue(deliver(6, "동의 후"))
        reply = {"@type": "messageReplyToMessage", "message_id": 2, "chat_id": -7, "quote": "인용"}
        self.assertTrue(deliver(6, "동의 후", new=False, edit_date=1700000001, reply_to=reply))
        self.assertEqual(self.db.execute("SELECT metadata FROM message").fetchone()["metadata"],
                         {"edit_date": 1700000001, "reply_id": 2})
        self.assertEqual(self.db.execute("SELECT count(*) n FROM message").fetchone()["n"], 1)
        withdraw(self.db, 7)
        deliver(4, "/consent")
        self.assertFalse(deliver(7, "철회 후"))

    def test_attachment_opt_in_and_late_download(self):
        self.db.execute("INSERT INTO service_consent VALUES(-7,7,1,to_timestamp(1))")
        msg = {"id": 1, "chat_id": -7, "date": 1700000000, "sender_id": {"user_id": 7}}
        def consent(mid, command):
            group_text(self.db, dict(msg, id=mid, content={"@type": "messageText", "text": {"text": command}}),
                       new=True, human_member=lambda *_: True)
        requests = []
        def send(method, **params):
            if method == "downloadFile":
                requests.append(params["@extra"])
        doc = {"@type":"messageDocument", "document":{"file_name":"sample.txt","document":{"id":9}}}
        def queue(mid):
            return queue_file(self.db, dict(msg,id=mid,content=doc,media_album_id="123",
                reply_to={"@type":"messageReplyToMessage","chat_id":-8,"message_id":99}),
                send, new=True, check_group=lambda _: True)
        path = self.root / "tdlib-sample"
        path.write_bytes(b"example")
        def finish(extra):
            return finish_file(self.db, {"@extra":extra,"id":9,"local":{"path":str(path),"is_downloading_completed":True}},
                               send, root=self.root)
        consent(1, "/consent")
        self.assertFalse(queue(2))
        self.assertFalse(requests)
        consent(3, "/consent_files")
        self.assertFalse(queue(2))
        self.assertTrue(queue(4))
        self.assertTrue(finish(requests[-1]))
        self.assertEqual(self.db.execute("SELECT metadata FROM message WHERE id=4").fetchone()["metadata"],
                         {"media_group_id":"123"})
        self.assertEqual(next(self.root.glob("*.blob")).read_bytes(), b"example")
        self.assertTrue(queue(5))
        remove_group_message(self.db, -7, 5)
        self.assertFalse(finish(requests[-1]))
        self.assertTrue(queue(6))
        withdraw(self.db, 7)
        self.assertFalse(finish(requests[-1]))
        self.assertFalse(queue(7))
        self.assertIsNone(self.db.execute("SELECT 1 FROM attachment").fetchone())

    def test_migrated_attachment_before_service_consent(self):
        self.db.execute("INSERT INTO attachment_consent VALUES(-7,7,1)")
        self.db.execute("INSERT INTO service_consent VALUES(-7,7,1,to_timestamp(200))")
        self.db.execute("""INSERT INTO message(chat,id,version,author,sent_at,kind,body,file_status,deleted)
            VALUES(-7,2,1,7,to_timestamp(100),'document','old','unavailable',false)""")
        send = Mock()
        retry = {"retry_file_chat":-7,"mid":2,"version":1}
        receive_event(self.db,{"@type":"ok","@extra":retry},-7,send)
        doc = {"@type":"message","@extra":"getMessage","chat_id":-7,"id":2,"date":100,
               "sender_id":{"user_id":7},"content":{"@type":"messageDocument"}}
        receive_event(self.db,doc,-7,send)
        send.assert_not_called()
        receive_event(self.db,{"@type":"file","@extra":{"archive_chat":-7,"mid":2,"version":1},
            "id":9,"local":{"is_downloading_completed":True,"path":"unused"}},-7,send)
        send.assert_called_once_with("deleteFile",file_id=9)
        receive_event(self.db,{"@type":"updateMessageContent","chat_id":-7,"message_id":2},-7,send)
        self.assertTrue(self.db.execute("SELECT deleted FROM message WHERE id=2").fetchone()["deleted"])
        self.assertIsNone(self.db.execute("SELECT 1 FROM attachment").fetchone())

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
