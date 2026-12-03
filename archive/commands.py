"""Telegram command vocabulary and archive navigation for the connected chat."""
import json
import os
from datetime import date, timedelta
from urllib.parse import urlencode, urlsplit

from archive.credentials import unseal
from archive.search import SearchSyntax, parse_search, search_condition
from archive.consent_files import forum_topic_id, source_metadata

ALIASES = {"help":"도움말", "search":"검색", "source":"원문", "today":"오늘", "ask":"질문",
           "summary":"요약", "digest":"브리핑", "status":"상태", "connect":"연결",
           "consent":"동의", "consent_files":"첨부동의"}
COMMANDS = {
    "help":"사용법과 명령 목록", "search":"검색어로 채팅·문서 본문 찾기",
    "source":"답장한 메시지의 보관본 열기", "today":"오늘 보관된 채팅 열기",
    "ask":"전체 승인 자료 또는 답장한 원문에 질문", "summary":"답장한 원문 요약",
    "digest":"오늘·어제·지정일의 정리 보기", "status":"관리자용 수신·처리 상태",
}


def parse_command(text):
    parts = text.strip().split(maxsplit=1)
    if not parts or not parts[0].startswith("/"):
        return "", "", ""
    token, _, mention = parts[0][1:].partition("@")
    for name, alias in ALIASES.items():
        if token.lower() in (name,alias):
            return name, mention.lower(), parts[1].strip() if len(parts)>1 else ""
    return "", "", ""


def web_link(db,path,**query):
    row = db.execute("SELECT oidc_credentials FROM installation").fetchone()
    uri = unseal(row["oidc_credentials"])["redirect_uri"] if row["oidc_credentials"] else os.getenv("OIDC_REDIRECT_URI","")
    site = urlsplit(uri)
    if site.scheme!="https" or not site.hostname:
        return None
    return f"https://{site.netloc}{path}" + ("?"+urlencode(query) if query else "")


def send_text(send, msg, text, *, button=None, url=None):
    markup = {}
    if button and url:
        markup["reply_markup"] = {"@type":"replyMarkupInlineKeyboard","rows":[[
            {"@type":"inlineKeyboardButton","text":button,"type":{"@type":"inlineKeyboardButtonTypeUrl","url":url}}
        ]]}
    if forum_topic_id(msg):
        markup["topic_id"] = msg["topic_id"]
    send("sendMessage", chat_id=msg["chat_id"], **markup, input_message_content={
        "@type":"inputMessageText","text":{"@type":"formattedText","text":text}
    })


def worker_online(db):
    return db.execute("""SELECT 1 FROM pg_locks WHERE locktype='advisory' AND granted AND classid=0
        AND objid=897668 AND objsubid=1 AND database=(SELECT oid FROM pg_database WHERE datname=current_database())""").fetchone()


def notify_question(db, msg, payload):
    topic = forum_topic_id(msg)
    if topic:
        payload = f"topic/{topic}/{payload}"
    db.execute("SELECT pg_notify('telegram_question',%s)", (payload,))


def request_overview(db,msg,name,value):
    if worker_online(db):
        payload=json.dumps([name,msg["chat_id"],msg["sender_id"]["user_id"],msg["date"],value],ensure_ascii=False)
        notify_question(db,msg,payload)


def excerpt(text, limit):
    line = " ".join((text or "").split())
    return line if len(line)<=limit else line[:limit-1]+"…"


def preview_line(row, limit):
    if row["kind"] in ("contact","location"):
        content = "연락처 공유" if row["kind"]=="contact" else "위치 공유"
    else:
        content = " · ".join(part for part in (row["body"],row["filename"]) if part) or "첨부 자료"
    stamp = row["sent_at"].strftime("%m/%d %H:%M") if row["sent_at"] else ""
    return " ".join(part for part in (stamp,excerpt(content,limit)) if part)


def list_preview(db,chat,*,term=None,day=None):
    condition = "m.sent_at::date=%s"
    params = [chat,day]
    if term is not None:
        condition,values = search_condition(parse_search(term))
        params = [chat,*values]
    rows=db.execute(f"""SELECT m.body,m.kind,m.sent_at,
        (SELECT min(filename) FROM attachment WHERE (chat,id)=(m.chat,m.id)) filename
        FROM message m WHERE m.chat=%s AND same_telegram_group(m.origin_chat,m.chat) AND NOT m.deleted AND NOT m.desktop AND {condition}
        ORDER BY coalesce(m.sent_at,'-infinity'::timestamptz) DESC,m.id DESC LIMIT 4""",params).fetchall()
    if not rows:
        return "채팅에 표시할 실시간 수집 자료가 없습니다."
    lines = ["• "+preview_line(row,90) for row in rows[:3]]
    if len(rows)>3:
        lines.append("추가 결과는 웹에서 확인하세요.")
    return "\n".join(lines)


def handle_command(db,msg,send):
    name,mention,arg = parse_command(msg["content"]["text"]["text"])
    if not name:
        return False
    if mention:
        username = db.execute("SELECT bot_username FROM installation").fetchone()["bot_username"]
        if not username or mention!=username.lower():
            return True
    if name in ("consent","consent_files"):
        return False
    chat = msg["chat_id"]
    actor = msg["sender_id"]["user_id"]
    def link(label,path,*,preview=None,**query):
        url = web_link(db,path,**query)
        send_text(send,msg,preview or (label if url else "웹 주소를 확인할 수 없습니다."),button=label,url=url)
    if name=="help":
        send_text(send,msg,"\n".join(f"/{key} · /{ALIASES[key]} — {value}" for key,value in COMMANDS.items()),
                  button="전체 사용법",url=web_link(db,"/telegram-guide"))
    elif name=="ask":
        if msg.get("reply_to") and not (source_metadata(msg) or {}).get("reply_id"):
            send_text(send,msg,"연결된 대화에 있는 원문에 답장하세요.")
            return True
        if arg:
            return False
        send_text(send,msg,"/질문 뒤에 질문을 입력하세요. 자료 하나를 지정하려면 그 메시지에 답장하세요.")
    elif name=="search":
        if arg:
            term=arg
            if len(term)>500:
                send_text(send,msg,"검색어는 500자 이내로 입력하세요.")
                return True
            try:
                preview=list_preview(db,chat,term=term)
            except SearchSyntax as error:
                send_text(send,msg,str(error))
                return True
            link("전체 검색 결과","/timeline",preview="검색 결과\n"+preview,q=term)
            request_overview(db,msg,name,term)
        else:
            send_text(send,msg,"예: /검색 견적서")
    elif name in ("today","digest"):
        today = db.execute("SELECT CURRENT_DATE AS day").fetchone()["day"]
        if name=="today" or arg in ("","오늘","today"):
            day=today
        elif arg in ("어제","yesterday"):
            day=today-timedelta(days=1)
        else:
            try:
                day=date.fromisoformat(arg)
            except ValueError:
                send_text(send,msg,"예: /브리핑 어제 또는 /digest 2026-12-03")
                return True
        preview=list_preview(db,chat,day=day)
        if name=="digest" and db.execute("""SELECT 1 FROM discussion WHERE day=%s UNION ALL
                SELECT 1 FROM classification JOIN message USING(chat,id) WHERE NOT deleted
                AND summary IS NOT NULL AND sent_at::date=%s LIMIT 1""",(day,day)).fetchone():
            link("날짜별 요약과 출처","/timeline/summaries",preview=f"{day} · 저장된 요약이 있습니다.\n최근 자료\n{preview}",date=day)
        else:
            heading = "일일 요약 생성 전 · 최근 자료" if name=="digest" else "최근 자료"
            link("해당 날짜 전체 채팅","/timeline",preview=f"{day} · {heading}\n{preview}",start=day,end=day)
        if name=="digest":
            request_overview(db,msg,name,day.isoformat())
    elif name=="status":
        if db.execute("SELECT 1 FROM member WHERE id=%s AND admin",(actor,)).fetchone():
            ai=db.execute("SELECT ready FROM analysis_control").fetchone()["ready"]
            link("관리자 운영 상태","/admin",preview="Telegram 수신 중 · AI 자동 처리 "+("준비됨" if ai else "대기 중"))
        else:
            send_text(send,msg,"아카이브 관리자 전용 명령입니다.")
    elif name in ("source","summary"):
        mid=(source_metadata(msg) or {}).get("reply_id")
        row=db.execute("""SELECT m.version,c.summary,m.desktop,m.body,m.kind,m.sent_at,
            (SELECT min(filename) FROM attachment WHERE (chat,id)=(m.chat,m.id)) filename
            FROM message m LEFT JOIN classification c USING(chat,id)
            WHERE m.chat=%s AND m.id=%s AND NOT m.deleted""",(chat,mid)).fetchone() if mid else None
        if not mid:
            send_text(send,msg,"대상 메시지에 답장으로 명령을 보내세요.")
        elif not row:
            send_text(send,msg,"이 메시지의 보관본을 찾을 수 없습니다.")
        elif name=="source":
            preview="가져온 자료입니다. 웹에서 원문을 확인하세요." if row["desktop"] else preview_line(row,300)
            link("원문 열기",f"/source/{mid}",preview=preview)
        elif worker_online(db):
            notify_question(db,msg,f"summary/{chat}/{actor}/{mid}/{row['version']}")
        elif row["summary"]:
            link("보관된 요약 열기",f"/source/{mid}",preview="이 원문에는 저장된 AI 요약이 있습니다. 회원 화면에서 확인하세요.")
        else:
            notice="저장된 요약이 없고 Telegram AI 연결이 꺼져 있습니다."
            if not row["desktop"]:
                notice+="\n원문 일부 · "+preview_line(row,180)
            send_text(send,msg,notice,
                      button="원문 열기",url=web_link(db,f"/source/{mid}"))
    return True
