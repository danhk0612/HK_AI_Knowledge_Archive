import unittest
import json
from unittest.mock import patch

import test_archive
from psycopg import sql

from archive.consent import receive_event
from archive.db import connect
from archive.telegram import group_question, dispatch, publication_allowed, question_destination
from archive.ai import Unavailable
from archive.credentials import seal


class Questions(test_archive.ArchiveFixture, unittest.TestCase):
    def test_publication_uses_approved_source_versions(self):
        self.db.execute("INSERT INTO collection_consent VALUES(-7,2,1)")
        self.db.execute("""INSERT INTO message(chat,id,version,author,kind,body,deleted) VALUES
            (-7,2,1,2,'text','자료 허용',false),(-7,3,2,2,'text','자료 수정',false)""")
        self.db.execute("INSERT INTO service_consent VALUES(-7,2,1,to_timestamp(0))")
        self.db.execute("UPDATE message SET sent_at=to_timestamp(1)")
        schema = sql.Identifier(self.db.execute("SELECT current_schema() AS name").fetchone()["name"])
        self.db.commit()
        def cleanup():
            self.db.rollback()
            self.db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))
            self.db.commit()
        self.addCleanup(cleanup)
        self.db.execute(sql.SQL("SET search_path TO {},public").format(schema))
        self.db.commit()
        event = {"@type":"updateNewMessage", "message":{"id":4, "chat_id":-7, "date":1,
                 "topic_id":{"@type":"messageTopicForum","forum_topic_id":47},
                 "sender_id":{"user_id":2}, "content":{"@type":"messageText","text":{"text":"/ask 자료"}}}}
        def invoke(role, data):
            if role == "embedding":
                return "fixture", {"data":[{"embedding":[0.1,0.2]}]}
            self.assertEqual(role, "telegram_chat")
            prompt = json.loads(data["messages"][-1]["content"])
            self.assertEqual(prompt["room_history"], [])
            if prompt.get("stage")=="assess_evidence":
                return "fixture", {"choices":[{"message":{"content":'{"queries":[]}'}}]}
            if "sources" not in prompt:
                content=json.dumps({"need":"요청 내용 확인","queries":[{"terms":["자료"],"scope":"all","author":""}],"start":None,"end":None})
            else:
                self.assertEqual([s["text"] for s in prompt["sources"]], ["자료 허용"])
                content=json.dumps({"answer":"합성 응답","sources":[1]}) if "draft" in prompt else "초안"
            return "fixture", {"choices":[{"message":{"content":content}}]}
        replies = []
        with connect() as listener, connect() as worker, patch("archive.telegram.telegram_human_member", return_value=True):
            listener.autocommit = True
            listener.execute("LISTEN telegram_question")
            worker.execute(sql.SQL("SET search_path TO {},public").format(schema))
            worker.execute("SELECT pg_advisory_lock(897668)")
            receive_event(self.db, event, -7, None)
            self.assertFalse(list(listener.notifies(timeout=0.1)))
            self.db.rollback()
            self.assertFalse(list(listener.notifies(timeout=0.1)))
            receive_event(self.db, event, -7, None)
            self.db.commit()
            notices = list(listener.notifies(timeout=1, stop_after=1))
            self.assertEqual([n.payload for n in notices], ["topic/47/-7/4/1"])
            receive_event(self.db, event, -7, None)
            self.db.commit()
            self.assertFalse(list(listener.notifies(timeout=0.1)))
            for payload in ("-8/4/1", "-7/4/2", notices[0].payload):
                dispatch(worker, payload, -7, "bot", {2}, ["2/1","3/1"], replies.append, invoke)
        self.assertEqual(replies, [{"chat_id":-7,"message_thread_id":47,"text":"합성 응답\n출처 #2"}])

    def test_indexed_evidence_scope_and_cleanup(self):
        from archive.ai import search_evidence
        from archive.lifecycle import apply, withdraw
        invoke=lambda *_:("fixture",{"data":[{"embedding":[1,0]}]})
        def evidence():
            return search_evidence(self.db,(["현장"],"attachments",""),None,None,None,invoke)
        db=self.db
        db.execute("INSERT INTO service_consent VALUES(-7,2,1,to_timestamp(1))")
        for mid,author in ((1,2),(2,3)):
            apply(db,-7,mid,1,author=author,kind="document",body="",sent_at="2025-01-01")
            db.execute("""INSERT INTO attachment(chat,id,object_key,filename,digest,search_text)
                VALUES(-7,%s,gen_random_uuid(),'일정.pdf','fixture',%s)""",(mid,"[PDF 3쪽]\n"+"일정 "*2500+"현장 방문"))
        rows=evidence()
        self.assertEqual([r["id"] for r in rows],[1])
        self.assertIn("현장 방문",rows[0]["body"])
        self.assertIn("[PDF 3쪽]",rows[0]["body"])
        self.assertTrue(rows[0]["partial"])
        db.execute("UPDATE attachment SET search_text='수정' WHERE id=1")
        self.assertFalse(evidence())
        db.execute("UPDATE attachment SET search_text='현장' WHERE id=1")
        self.assertFalse(search_evidence(db,(["현장"],"attachments",""),None,None,["1/2"],invoke))
        withdraw(db,2)
        self.assertFalse(evidence())
        self.assertFalse(db.execute("""SELECT 1 FROM attachment_passage p JOIN attachment a USING(object_key)
            WHERE a.id=1""").fetchone())
        db.execute("INSERT INTO bot_source VALUES(-7,42,'알림',to_timestamp(1),true)")
        apply(db,-7,42,1,author=42,kind="text",body="봇현장",bot_source=True,sent_at="2025-01-01")
        def bot():
            return search_evidence(db,(["현장"],"messages",""),None,None,None,invoke)
        self.assertEqual([r["id"] for r in bot()],[42])
        db.execute("UPDATE bot_source SET allow_ai=false")
        self.assertFalse(bot())

    def test_relative_day_plan_filters_before_drafting(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        from archive.ai import answer
        zone = ZoneInfo("Asia/Seoul")
        day = datetime.now(zone).date()-timedelta(days=2)
        db = self.db
        db.execute("INSERT INTO service_consent VALUES(-7,2,1,to_timestamp(0))")
        for mid, offset, clock in [(1,0,"00:00"),(2,0,"23:59"),(3,1,"00:00"),(4,-1,"23:59")]:
            sent = f"{day+timedelta(days=offset)} {clock}+09:00"
            db.execute("""INSERT INTO message(chat,id,version,author,sent_at,kind,body,deleted)
                VALUES(-7,%s,1,2,%s,'text',%s,false)""",(mid,sent,f"구글 현장 기록 {mid}"))
        stages = []
        def invoke(role,data):
            if role=="embedding":
                self.assertIn("구글 현장",data["input"])
                return "fixture", {"data":[{"embedding":[0.1,0.2]}]}
            ctx=json.loads(data["messages"][-1]["content"])
            if ctx.get("stage")=="assess_evidence":
                return "fixture", {"choices":[{"message":{"content":'{"queries":[]}'}}]}
            if "sources" not in ctx:
                stages.append("plan")
                target=ctx["two_days_ago"]
                content=json.dumps({"need":"요청 내용 확인","queries":[{"terms":["구글 현장"],"scope":"all","author":""}],"start":target,"end":target})
            else:
                self.assertEqual({r["text"] for r in ctx["sources"]},{"구글 현장 기록 1","구글 현장 기록 2"})
                stages.append("review" if "draft" in ctx else "draft")
                content=json.dumps({"answer":"검토된 요약","sources":[1]}) if "draft" in ctx else "초안"
            return "fixture", {"choices":[{"message":{"content":content}}]}
        with patch.dict("os.environ",PGTZ="Asia/Seoul"):
            self.assertEqual(answer(db,"그저께 구글 현장 이야기를 정리해 줘",invoke),("검토된 요약",[2]))
        self.assertEqual(stages,["plan","draft","review"])

    def test_question_follows_a_discovered_reference(self):
        from archive.ai import answer
        db=self.db
        db.execute("INSERT INTO service_consent VALUES(-7,2,1,to_timestamp(0))")
        db.execute("""INSERT INTO message(chat,id,version,author,sent_at,kind,body,deleted) VALUES
            (-7,1,1,2,now(),'text','현장 점검 결과는 문서 Q17에 기록',false),
            (-7,2,1,2,now(),'document','Q17 결론: 밸브 교체, 담당 김민수',false),
            (-7,3,1,2,now(),'text','Q17 미승인 내용',false)""")
        def query(term):
            return {"terms":[term],"scope":"all","author":""}
        def invoke(role,data):
            if role=="embedding":
                return "fixture", {"data":[{"embedding":[0.1,0.2]}]}
            ctx=json.loads(data["messages"][1]["content"])
            if "sources" not in ctx:
                result={"need":"점검 결론과 담당자 확인","queries":[query("현장 점검")],"start":None,"end":None}
            elif ctx.get("stage")=="assess_evidence":
                texts=[r["text"] for r in ctx["sources"]]
                self.assertFalse(any("미승인" in t for t in texts))
                result={"queries":[query("Q17")] if len(texts)==1 else []}
            elif "draft" not in ctx:
                self.assertEqual(len(ctx["searches"]),2)
                self.assertEqual(len(ctx["sources"]),2)
                result="교체 결정, 담당 김민수"
            else:
                result={"answer":"김민수가 밸브를 교체하기로 했습니다.","sources":[2]}
            text=result if isinstance(result,str) else json.dumps(result,ensure_ascii=False)
            return "fixture",{"choices":[{"message":{"content":text}}]}
        result=answer(db,"현장 점검 결과 뭘 하기로 했고 누가 맡았어?",invoke,source_versions=["1/1","2/1"])
        self.assertEqual(result,("김민수가 밸브를 교체하기로 했습니다.",[2]))

    def test_personal_offline_notice(self):
        db = self.db
        db.execute("UPDATE connection SET chat=77")
        with patch.dict("os.environ", ARCHIVE_SETTINGS_KEY="11"*32):
            db.execute("""UPDATE installation SET complete=true,chat_mode='personal',installer_id=77,
                          selected_chat=77,telegram_credentials=%s""",(seal({"token":"fixture"}),))
            self.assertEqual(question_destination(db),(77,"fixture",77))
        db.execute("INSERT INTO service_consent VALUES(77,77,1,to_timestamp(0))")
        db.execute("INSERT INTO collection_consent VALUES(77,77,1)")
        db.execute("""INSERT INTO message(chat,id,version,author,sent_at,body,deleted)
                      VALUES(77,2,1,77,to_timestamp(1),'/ask 시험',false)""")
        replies=[]
        def offline(role,payload):
            raise Unavailable("AI 연결이 꺼져 있습니다.")
        dispatch(db,"77/2/1",77,"bot",{77},["2/1"],replies.append,offline)
        self.assertEqual(replies,[{"chat_id":77,"text":"AI 연결이 꺼져 있습니다."}])
        self.assertTrue(publication_allowed({"id":77,"type":"private"},77,77))
        self.assertFalse(publication_allowed({"id":77,"type":"private"},77,78))
        self.assertFalse(publication_allowed({"id":77,"type":"private"},77,None))
        self.assertFalse(publication_allowed({"id":-7,"type":"supergroup","username":"public"},-7,None))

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
