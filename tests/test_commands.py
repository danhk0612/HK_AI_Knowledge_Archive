import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs,urlsplit

from test_archive import ArchiveFixture
from archive.commands import ALIASES, parse_command
from archive.consent import receive_event
from archive.telegram import dispatch


class Commands(ArchiveFixture,unittest.TestCase):
    def test_navigation(self):
        for name,alias in ALIASES.items():
            self.assertEqual(parse_command(f"/{alias}@BoT 값"),(name,"bot","값"))
        self.db.execute("UPDATE installation SET bot_username='ExampleBot'")
        self.db.execute("INSERT INTO member VALUES(7,true)")
        self.db.execute("INSERT INTO service_consent VALUES(-7,7,1,to_timestamp(0))")
        self.db.execute("INSERT INTO message(chat,id,version,body,kind,deleted) VALUES(-7,31,1,'본문','text',false)")
        send=Mock()
        def receive(text,reply=False,topic=None):
            msg={"id":51,"chat_id":-7,"date":10,"sender_id":{"user_id":7},
                 "content":{"@type":"messageText","text":{"text":text}}}
            if topic is not None:
                msg["topic_id"] = {"@type":"messageTopicForum","forum_topic_id":topic}
            if reply:
                msg["reply_to"]={"@type":"messageReplyToMessage","chat_id":-7,"message_id":31}
            send.reset_mock()
            receive_event(self.db,{"@type":"updateNewMessage","message":msg},-7,send)
        def url():
            return urlsplit(send.call_args.kwargs["reply_markup"]["rows"][0][0]["type"]["url"])
        with patch.dict("os.environ",OIDC_REDIRECT_URI="https://example.org/callback"):
            receive("/검색@examplebot 설계 & 계획")
            self.assertEqual(parse_qs(url().query),{"q":["설계 & 계획"]})
            receive("/원문",True)
            self.assertEqual(url().path,"/source/31")
            self.assertIn("본문",send.call_args.kwargs["input_message_content"]["text"]["text"])
            receive("/오늘",topic=47)
            self.assertEqual(send.call_args.kwargs["topic_id"],{"@type":"messageTopicForum","forum_topic_id":47})
            receive("/오늘",topic=1)
            self.assertNotIn("topic_id",send.call_args.kwargs)
            receive("/오늘")
            self.assertNotIn("topic_id",send.call_args.kwargs)
            self.assertEqual(parse_qs(url().query)["start"],parse_qs(url().query)["end"])
            receive("/브리핑 2026-12-03")
            self.assertEqual(parse_qs(url().query)["start"],["2026-12-03"])
            self.db.execute("UPDATE message SET sent_at='2026-12-03 12:00:00' WHERE id=31")
            self.db.execute("INSERT INTO classification(chat,id,summary) VALUES(-7,31,'저장된 요약')")
            receive("/digest 2026-12-03")
            self.assertEqual(url().path,"/timeline/summaries")
            self.assertEqual(parse_qs(url().query),{"date":["2026-12-03"]})
            receive("/상태")
            self.assertEqual(url().path,"/admin")
            self.db.execute("UPDATE member SET admin=false")
            receive("/status")
            self.assertNotIn("reply_markup",send.call_args.kwargs)
            receive("/요약",True)
            self.assertEqual(url().path,"/source/31")
            receive("/검색@다른봇 단어")
            send.assert_not_called()
        self.assertIsNone(self.db.execute("SELECT 1 FROM message WHERE id=51").fetchone())

    def test_limited_chat_preview(self):
        from archive.commands import list_preview
        for i in range(1,7):
            self.db.execute("""INSERT INTO message(chat,id,version,body,kind,desktop,deleted)
                VALUES(-7,%s,1,%s,%s,%s,%s)""",(i,"term "+str(i)+"x"*130,
                    "contact" if i==4 else "text",i==6,i==5))
        preview=list_preview(self.db,-7,term="term")
        self.assertEqual(preview.count("•"),3)
        self.assertIn("추가 결과",preview)
        self.assertIn("연락처 공유",preview)
        self.assertIn("term 3",preview)
        for value in ("term 4","term 5","term 6","x"*100):
            self.assertNotIn(value,preview)

    def test_targeted_ai(self):
        db=self.db
        db.execute("UPDATE connection SET chat=7")
        db.execute("INSERT INTO service_consent VALUES(7,7,1,to_timestamp(0))")
        db.execute("INSERT INTO collection_consent VALUES(7,7,0)")
        db.execute("""INSERT INTO message(chat,id,version,body,author,kind,sent_at,deleted,metadata) VALUES
            (7,31,2,'승인 문서',7,'text',to_timestamp(1),false,NULL),
            (7,32,2,'다른 문서',7,'text',to_timestamp(1),false,NULL),
            (7,45,3,'/질문 마감일?',7,'text',to_timestamp(2),false,'{"reply_id":31}')""")
        model=Mock(return_value=("fixture",{"choices":[{"message":{"content":"합성 결과"}}]}))
        replies=[]
        def deliver(payload,allowed):
            dispatch(db,payload,7,"bot",{7},allowed,replies.append,model)
        deliver("7/45/3",["32/2"])
        model.assert_not_called()
        deliver("7/45/3",["31/2","32/2"])
        role,payload=model.call_args.args
        self.assertEqual(role,"telegram_chat")
        self.assertEqual(json.loads(payload["messages"][1]["content"]),{"source":"승인 문서","question":"마감일?"})
        deliver("summary/7/7/31/2",["31/2"])
        self.assertEqual(model.call_args.args[0],"summary")
        deliver("summary/7/7/31/2",["31/2"])
        self.assertEqual(model.call_count,2)
        self.assertIn("합성 결과",replies[-1]["text"])

    def test_overview_scope_and_change_during_generation(self):
        db=self.db
        db.execute("UPDATE connection SET chat=7")
        db.execute("INSERT INTO service_consent VALUES(7,7,1,to_timestamp(0))")
        for i in range(1,6):
            db.execute("""INSERT INTO message(chat,id,version,author,sent_at,kind,body,desktop,deleted)
                VALUES(7,%s,1,7,'2026-12-03 12:00','text',%s,%s,false)""",
                       (i,"견적 "+str(i) if i!=5 else "회의",i==3))
        allowed=["1/1","2/1","3/1","4/2","5/1"]
        model=Mock(return_value=("fixture",{"choices":[{"message":{"content":"승인 자료 정리"}}]}))
        replies=[]
        def run(name,value,versions):
            dispatch(db,json.dumps([name,7,7,100,value]),7,"bot",{7},versions,replies.append,model)
        run("search","견적",["1/1"])
        model.assert_not_called()
        run("search",'"견적 1" OR 견적 -"견적 1" -회의',allowed)
        sources=json.loads(model.call_args.args[1]["messages"][1]["content"])["sources"]
        self.assertEqual([s["id"] for s in sources],[2,1])
        self.assertIn("검색 결과 비교",replies[-1]["text"])
        run("digest","2026-12-02",allowed)
        self.assertEqual(model.call_count,1)
        db.execute("""INSERT INTO message(chat,id,version,author,sent_at,kind,body,deleted)
            SELECT 7,i,1,7,'2026-12-03 13:00','text','감사합니다',false FROM generate_series(6,15) i""")
        allowed.extend(f"{i}/1" for i in range(6,16))
        db.execute("""UPDATE message SET body='보류',metadata='{"reply_id":1}' WHERE id=5""")
        run("digest","2026-12-03",allowed)
        self.assertIn("일일 브리핑",replies[-1]["text"])
        digest={s["id"]:s["text"] for s in json.loads(model.call_args.args[1]["messages"][1]["content"])["sources"]}
        self.assertIn(1,digest)
        self.assertIn("원문 #1에 대한 답장",digest[5])
        def change(*args):
            db.execute("UPDATE message SET version=2 WHERE id=2")
            return model.return_value
        model.side_effect=change
        run("search","견적",allowed)
        self.assertEqual(len(replies),2)
