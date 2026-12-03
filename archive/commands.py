"""Telegram command vocabulary and archive navigation for the connected chat."""
import os
from datetime import date, timedelta
from urllib.parse import urlencode, urlsplit

from archive.credentials import unseal
from archive.consent_files import source_metadata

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


def send_text(send, chat, text, *, button=None, url=None):
    markup = {}
    if button and url:
        markup["reply_markup"] = {"@type":"replyMarkupInlineKeyboard","rows":[[
            {"@type":"inlineKeyboardButton","text":button,"type":{"@type":"inlineKeyboardButtonTypeUrl","url":url}}
        ]]}
    send("sendMessage", chat_id=chat, **markup, input_message_content={
        "@type":"inputMessageText","text":{"@type":"formattedText","text":text}
    })


def worker_online(db):
    return db.execute("""SELECT 1 FROM pg_locks WHERE locktype='advisory' AND granted AND classid=0
        AND objid=897668 AND objsubid=1 AND database=(SELECT oid FROM pg_database WHERE datname=current_database())""").fetchone()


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
    def link(label,path,**query):
        url = web_link(db,path,**query)
        send_text(send,chat,label if url else "웹 주소를 확인할 수 없습니다. 관리자에게 문의하세요.",button=label,url=url)
    if name=="help":
        send_text(send,chat,"\n".join(f"/{key} · /{ALIASES[key]} — {value}" for key,value in COMMANDS.items()),
                  button="전체 사용법",url=web_link(db,"/telegram-guide"))
    elif name=="ask":
        if msg.get("reply_to") and not (source_metadata(msg) or {}).get("reply_id"):
            send_text(send,chat,"연결된 대화에 있는 원문에 답장하세요.")
            return True
        if arg:
            return False
        send_text(send,chat,"/질문 뒤에 질문을 입력하세요. 자료 하나를 지정하려면 그 메시지에 답장하세요.")
    elif name=="search":
        if arg:
            link("검색 결과 열기","/timeline",q=arg[:500])
        else:
            send_text(send,chat,"예: /검색 견적서")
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
                send_text(send,chat,"예: /브리핑 어제 또는 /digest 2026-12-03")
                return True
        if name=="digest" and db.execute("""SELECT 1 FROM discussion WHERE day=%s UNION ALL
                SELECT 1 FROM classification JOIN message USING(chat,id) WHERE NOT deleted
                AND summary IS NOT NULL AND sent_at::date=%s LIMIT 1""",(day,day)).fetchone():
            link(f"{day} 요약 열기","/timeline/summaries",date=day)
        else:
            link(f"{day} 전체 채팅 열기","/timeline",start=day,end=day)
    elif name=="status":
        if db.execute("SELECT 1 FROM member WHERE id=%s AND admin",(actor,)).fetchone():
            link("관리자 운영 상태 열기","/admin")
        else:
            send_text(send,chat,"아카이브 관리자 전용 명령입니다.")
    elif name in ("source","summary"):
        mid=(source_metadata(msg) or {}).get("reply_id")
        row=db.execute("""SELECT m.version,c.summary FROM message m LEFT JOIN classification c USING(chat,id)
            WHERE m.chat=%s AND m.id=%s AND NOT m.deleted""",(chat,mid)).fetchone() if mid else None
        if not mid:
            send_text(send,chat,"대상 메시지에 답장으로 명령을 보내세요.")
        elif not row:
            send_text(send,chat,"이 메시지의 보관본을 찾을 수 없습니다.")
        elif name=="source":
            link("원문 열기",f"/source/{mid}")
        elif worker_online(db):
            db.execute("SELECT pg_notify('telegram_question',%s)",
                       (f"summary/{chat}/{actor}/{mid}/{row['version']}",))
        elif row["summary"]:
            link("보관된 요약 열기",f"/source/{mid}")
        else:
            send_text(send,chat,"저장된 요약이 없고 Telegram AI 연결이 꺼져 있습니다.",
                      button="원문 열기",url=web_link(db,f"/source/{mid}"))
    return True
