"""Process TDLib group text after the sender's explicit collection consent."""
from datetime import UTC, datetime
import os

import requests

from archive.lifecycle import LOCK, apply
from archive.commands import handle_command, notify_question, parse_command, send_text, worker_online
from archive.consent_files import collection_limits, text_allowed, queue_file, finish_file, eligible_source, source_metadata


def telegram_human_member(chat, author):
    if chat > 0:
        return chat == author
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/getChatMember",
            json={"chat_id": chat, "user_id": author}, timeout=(3, 5),
            allow_redirects=False,
        )
        if response.status_code != 200:
            return False
        member = response.json().get("result", {})
    except (requests.RequestException, ValueError):
        return False
    user = member.get("user", {})
    return (user.get("id") == author and user.get("is_bot") is False
            and (member.get("status") in ("creator", "administrator", "member")
                 or (member.get("status") == "restricted" and member.get("is_member") is True)))


def consented_source(db, msg):
    if msg.get("archive_bot_name"):
        return True
    return db.execute("""SELECT 1 FROM service_consent WHERE chat=%s AND author=%s
                         AND group_accepted IS NOT NULL AND terms_version=1 AND greatest(accepted_at,group_accepted)<=to_timestamp(%s)""",
                      (msg["chat_id"],msg["sender_id"].get("user_id"),msg["date"])).fetchone()


def group_text(db, msg, *, new, human_member=telegram_human_member):
    chat, mid = msg["chat_id"], msg["id"]
    author = msg["sender_id"].get("user_id")
    content = msg["content"]
    if not eligible_source(msg) or content["@type"] != "messageText":
        return False
    if not consented_source(db,msg):
        return False
    body = content["text"]["text"]
    command,mention,arg = parse_command(body)
    bot = bool(msg.get("archive_bot_name"))
    if not bot and command in ("consent","consent_files"):
        if arg:
            return False
        if mention:
            username = db.execute("SELECT bot_username FROM installation").fetchone()["bot_username"]
            if not username or mention != username.lower():
                return False
        if not new or msg.get("edit_date") or not human_member(chat, author):
            return False
        db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        table = "attachment_consent" if command == "consent_files" else "collection_consent"
        db.execute(
            f"""INSERT INTO {table}(chat,author,command_id)
               SELECT %s,%s,%s WHERE NOT EXISTS (
                   SELECT 1 FROM withdrawn_author WHERE chat=%s AND author=%s)
               ON CONFLICT DO NOTHING""", (chat, author, mid, chat, author)
        )
        return False
    db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
    if not bot and not db.execute(
        "SELECT 1 FROM collection_consent WHERE chat=%s AND author=%s AND command_id<%s",
        (chat, author, mid),
    ).fetchone():
        return False
    if not text_allowed(collection_limits(db), body):
        if not new:
            remove_group_message(db, chat, mid)
        return False
    version = max(msg["date"], msg.get("edit_date", 0))
    metadata = source_metadata(msg)
    if not new:
        row = db.execute("SELECT version,body,metadata FROM message WHERE chat=%s AND id=%s AND NOT deleted",
                         (chat, mid)).fetchone()
        if not row or (row["body"] == body and row["metadata"] == metadata):
            return False
        version = max(version, row["version"] + 1)
    return apply(db, chat, mid, version,
                 author=author, sent_at=datetime.fromtimestamp(msg["date"], UTC), body=body, metadata=metadata, bot_source=bot)


def remove_group_message(db, chat, mid):
    db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
    row = db.execute("SELECT version FROM message WHERE chat=%s AND id=%s AND NOT deleted",
                     (chat, mid)).fetchone()
    if row:
        apply(db, chat, mid, row["version"], deleted=True)


def structured(db,msg,new):
    content = msg["content"]
    kind = {"messageLocation":"location","messageContact":"contact"}.get(content["@type"])
    if not kind or not eligible_source(msg) or not consented_source(db,msg):
        return False
    chat, mid = msg["chat_id"],msg["id"]
    values = content[kind]
    fields = ("latitude","longitude") if kind == "location" else ("first_name","last_name","phone_number")
    metadata = source_metadata(msg) or {}
    metadata[kind] = {field:values[field] for field in fields if field in values}
    version = max(msg["date"],msg.get("edit_date",0))
    if not new:
        db.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
        old = db.execute("SELECT version,kind,metadata FROM message WHERE chat=%s AND id=%s AND NOT deleted",
                         (chat,mid)).fetchone()
        if not old or (old["kind"] == kind and old["metadata"] == metadata):
            return False
        version = max(version,old["version"]+1)
    return apply(db,chat,mid,version,author=msg["sender_id"]["user_id"],
                 sent_at=datetime.fromtimestamp(msg["date"],UTC),kind=kind,
                 body="위치 공유" if kind=="location" else "연락처 공유",metadata=metadata,bot_source=bool(msg.get("archive_bot_name")))


def receive_event(db, event, chat, send, *, human_command=None):
    """Consume events for the selected group from the authenticated TDLib client."""
    kind = event["@type"]
    extra = event.get("@extra")
    msg = event.get("message") if kind == "updateNewMessage" else event if kind == "message" else None
    bot = None
    if msg and msg.get("chat_id")==chat and chat<0 and msg.get("sender_id",{}).get("user_id"):
        bot = db.execute("""SELECT name,since<=to_timestamp(%s) allowed FROM bot_source
                            WHERE chat=%s AND author=%s FOR SHARE""",
                         (msg["date"],chat,msg["sender_id"]["user_id"])).fetchone()
        if bot:
            if not bot["allowed"]:
                return
            msg = dict(msg,archive_bot_name=bot["name"])
            if kind == "message":
                event = msg
    if kind == "ok" and isinstance(extra, dict) and extra.get("retry_file_chat") == chat:
        if db.execute("""SELECT 1 FROM receiver_source WHERE chat=%s AND id=%s AND version=%s
                         AND NOT deleted AND file_status='unavailable'""",
                      (chat, extra["mid"], extra["version"])).fetchone():
            send("getMessage", chat_id=chat, message_id=extra["mid"])
    elif kind == "file" and isinstance(extra, dict) and extra.get("archive_chat") == chat:
        finish_file(db, event, send)
    elif kind == "updateNewMessage":
        if msg["chat_id"] == chat:
            db.execute("UPDATE installation SET last_received=clock_timestamp()")
            if msg["content"]["@type"] == "messageText":
                command = "" if bot else parse_command(msg["content"]["text"]["text"])[0]
                if command and (not eligible_source(msg) or msg.get("edit_date")):
                    return
                if command and human_command and not human_command(chat,msg["sender_id"]["user_id"]):
                    return
                if command and handle_command(db,msg,send):
                    return
                if group_text(db, msg, new=True) and not msg.get("edit_date"):
                    if command == "ask":
                        if not worker_online(db):
                            send_text(send,msg,"Telegram AI 질문 연결이 꺼져 있습니다. 전체 채팅에서 자료를 검색할 수 있습니다.")
                        notify_question(db,msg,f"{chat}/{msg['id']}/{msg['date']}")
            elif consented_source(db,msg):
                if not structured(db,msg,True):
                    queue_file(db, msg, send, new=True)
    elif kind == "updateMessageContent" and event["chat_id"] == chat:
        mid = event["message_id"]
        if db.execute("SELECT 1 FROM receiver_source WHERE chat=%s AND id=%s",(chat,mid)).fetchone():
            send("getMessage", chat_id=chat, message_id=mid)
        else:
            remove_group_message(db, chat, mid)
    elif kind == "message" and event.get("@extra") == "getMessage" and event["chat_id"] == chat:
        if not db.execute("SELECT 1 FROM receiver_source WHERE chat=%s AND id=%s",(chat,event["id"])).fetchone():
            return
        if not consented_source(db,event):
            remove_group_message(db, chat, event["id"])
        elif event["content"]["@type"] != "messageText":
            if event["content"]["@type"] in ("messageLocation","messageContact") and eligible_source(event):
                structured(db,event,False)
            elif not queue_file(db, event, send, new=False):
                remove_group_message(db, chat, event["id"])
        elif not eligible_source(event) or (not bot and parse_command(event["content"]["text"]["text"])[0] not in ("","ask")):
            remove_group_message(db, chat, event["id"])
        elif bot or db.execute(
            "SELECT 1 FROM collection_consent WHERE chat=%s AND author=%s AND command_id<%s",
            (chat, event["sender_id"].get("user_id"), event["id"]),
        ).fetchone():
            group_text(db, event, new=False)
        else:
            # A previously authorized one-off source has no consent for edited content.
            remove_group_message(db, chat, event["id"])
    elif (kind == "updateDeleteMessages" and event["chat_id"] == chat
          and event["is_permanent"] and not event["from_cache"]):
        for mid in event["message_ids"]:
            # A permanent deletion can precede the source during reconnect replay.
            # Keep only the message key so later delivery or ZIP import cannot revive it.
            apply(db, chat, mid, 0, deleted=True)
