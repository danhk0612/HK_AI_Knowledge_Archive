"""Answer explicit questions from the selected Telegram group."""

import os

import requests

from archive.ai import Unavailable, answer, call
from archive.consent_files import eligible_source
from archive.consent import telegram_human_member
from archive.credentials import unseal
from archive.db import connect


def group_question(db, message, bot_username, approved_authors, invoke=call, *, source_versions=None):
    if "@type" in message:
        if message["@type"] != "updateNewMessage":
            return None
        source = message["message"]
        if (not eligible_source(source) or source.get("edit_date")
                or source["content"]["@type"] != "messageText"):
            return None
        author = source["sender_id"]["user_id"]
        chat = source["chat_id"]
        text = source["content"]["text"]["text"]
    else:
        sender = message.get("from", {})
        if sender.get("is_bot", True):
            return None
        author = sender.get("id")
        chat = message["chat"]["id"]
        text = message.get("text", "")
    if author not in approved_authors:
        return None
    parts = text.split(maxsplit=1)
    if (
        len(parts) != 2
        or parts[0].lower() not in ("/ask", f"/ask@{bot_username}".lower())
        or not db.execute("SELECT 1 FROM connection WHERE chat=%s", (chat,)).fetchone()
    ):
        return None
    try:
        body, ids = answer(db, parts[1][:4000], invoke, role="telegram_chat", source_versions=source_versions)
    except Unavailable as error:
        return {"chat_id":chat,"text":str(error)}
    if ids:
        body += "\n출처 " + ", ".join(f"#{mid}" for mid in ids)
    return {"chat_id": chat, "text": body}


def dispatch(db, payload, chat, username, authors, sources, post, invoke=call):
    source_chat, mid, version = map(int, payload.split("/"))
    if source_chat != chat or not sources:
        return
    query = """SELECT m.author,m.body FROM ai_source m JOIN connection USING(chat)
               JOIN collection_consent c USING(chat,author)
               WHERE m.chat=%s AND m.id=%s AND m.version=%s AND NOT m.deleted AND m.id>c.command_id"""
    key = (chat, mid, version)
    row = db.execute(query, key).fetchone()
    if not row or row["author"] not in authors or not telegram_human_member(chat, row["author"]):
        return
    message = {"chat":{"id":chat}, "from":{"id":row["author"],"is_bot":False}, "text":row["body"]}
    reply = group_question(db, message, username, authors, invoke, source_versions=sources)
    if reply and db.execute(query, key).fetchone():
        post(reply)


def question_destination(db):
    state = db.execute("""SELECT complete,generation,chat_mode,selected_chat,installer_id,telegram_credentials
                          FROM installation""").fetchone()
    if state["generation"] and not state["complete"]:
        return None
    if state["complete"] and state["telegram_credentials"]:
        return state["selected_chat"], unseal(state["telegram_credentials"])["token"], state["installer_id"] if state["chat_mode"] == "personal" else None
    return int(os.environ["TELEGRAM_CHAT_ID"]), os.environ["TELEGRAM_BOT_TOKEN"], None


def publication_allowed(info, chat, owner):
    if info.get("id") != chat:
        return False
    if owner is not None:
        return info.get("type") == "private" and chat == owner
    return (info.get("type") in ("group", "supergroup") and not info.get("username")
            and not info.get("active_usernames"))


def run():
    authors = {int(value) for value in os.environ["TELEGRAM_ASK_AUTHORS"].split(",") if value.strip()}
    sources = os.environ["TELEGRAM_ASK_SOURCES"].split()
    if not authors or not sources:
        raise SystemExit("질문 작성자와 외부 전송을 승인한 원문 버전을 설정하세요.")
    current_token = None
    def request(method, data):
        response = requests.post(f"{api}/{method}", json=data, timeout=(3, 8), allow_redirects=False)
        if response.status_code != 200 or not response.json().get("ok"):
            raise Unavailable("Telegram 요청을 완료하지 못했습니다.")
        return response.json()["result"]
    def publish(reply):
        info = request("getChat", {"chat_id":chat})
        if publication_allowed(info,chat,owner):
            request("sendMessage", reply)

    with connect() as listener:
        listener.autocommit = True
        if not listener.execute("SELECT pg_try_advisory_lock(897668) AS ok").fetchone()["ok"]:
            raise SystemExit("Telegram 질문 처리기가 이미 실행 중입니다.")
        listener.execute("LISTEN telegram_question")
        for notice in listener.notifies():
            try:
                with connect() as db:
                    db.execute("SELECT pg_advisory_xact_lock_shared(897669)")
                    destination = question_destination(db)
                    if not destination:
                        continue
                    chat,token,owner = destination
                    if token != current_token:
                        os.environ["TELEGRAM_BOT_TOKEN"] = token
                        api = "https://api.telegram.org/bot" + token
                        username = request("getMe", {})["username"]
                        current_token = token
                    dispatch(db, notice.payload, chat, username, authors, sources, publish)
            except (Unavailable, requests.RequestException):
                print("Telegram 질문 처리를 완료하지 못했습니다.", flush=True)


if __name__ == "__main__":
    try:
        run()
    except requests.RequestException:
        raise SystemExit("Telegram 연결을 확인하세요.") from None
