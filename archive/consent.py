"""Process TDLib group text after the sender's explicit collection consent."""
from datetime import UTC, datetime
import os

import requests

from archive.lifecycle import LOCK, apply
from archive.consent_files import queue_file, finish_file, eligible_source, source_metadata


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


def group_text(db, msg, *, new, human_member=telegram_human_member):
    chat, mid = msg["chat_id"], msg["id"]
    author = msg["sender_id"].get("user_id")
    content = msg["content"]
    if not eligible_source(msg) or content["@type"] != "messageText":
        return False
    if not db.execute("SELECT 1 FROM connection WHERE chat=%s", (chat,)).fetchone():
        return False
    body = content["text"]["text"]
    if body in ("/consent", "/consent_files"):
        if not new or msg.get("edit_date") or not human_member(chat, author):
            return False
        db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        if db.execute("""SELECT 1 FROM installation WHERE complete AND installer_id IS NOT NULL
                      AND NOT EXISTS(SELECT 1 FROM service_consent WHERE chat=%s AND author=%s)""",
                      (chat,author)).fetchone():
            return False
        table = "attachment_consent" if body == "/consent_files" else "collection_consent"
        db.execute(
            f"""INSERT INTO {table}(chat,author,command_id)
               SELECT %s,%s,%s WHERE NOT EXISTS (
                   SELECT 1 FROM withdrawn_author WHERE chat=%s AND author=%s)
               ON CONFLICT DO NOTHING""", (chat, author, mid, chat, author)
        )
        return False
    db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
    if not db.execute(
        "SELECT 1 FROM collection_consent WHERE chat=%s AND author=%s AND command_id<%s",
        (chat, author, mid),
    ).fetchone():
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
                 author=author, sent_at=datetime.fromtimestamp(msg["date"], UTC), body=body, metadata=metadata)


def remove_group_message(db, chat, mid):
    db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
    row = db.execute("SELECT version FROM message WHERE chat=%s AND id=%s AND NOT deleted",
                     (chat, mid)).fetchone()
    if row:
        apply(db, chat, mid, row["version"], deleted=True)


def receive_event(db, event, chat, send):
    """Consume events for the selected group from the authenticated TDLib client."""
    kind = event["@type"]
    extra = event.get("@extra")
    if kind == "ok" and isinstance(extra, dict) and extra.get("retry_file_chat") == chat:
        if db.execute("""SELECT 1 FROM message WHERE chat=%s AND id=%s AND version=%s
                         AND NOT deleted AND file_status='unavailable'""",
                      (chat, extra["mid"], extra["version"])).fetchone():
            send("getMessage", chat_id=chat, message_id=extra["mid"])
    elif kind == "file" and isinstance(extra, dict) and extra.get("archive_chat") == chat:
        finish_file(db, event, send)
    elif kind == "updateNewMessage":
        msg = event["message"]
        if msg["chat_id"] == chat:
            author = msg["sender_id"].get("user_id")
            if db.execute("""SELECT 1 FROM installation WHERE complete AND NOT EXISTS
                          (SELECT 1 FROM service_consent WHERE chat=%s AND author=%s AND terms_version=1
                           AND accepted_at<=to_timestamp(%s))""", (chat,author,msg["date"])).fetchone():
                return
            if msg["content"]["@type"] == "messageText":
                if group_text(db, msg, new=True) and not msg.get("edit_date"):
                    command = msg["content"]["text"]["text"].split(maxsplit=1)
                    if len(command) == 2 and command[0].lower().split("@", 1)[0] == "/ask":
                        db.execute("SELECT pg_notify('telegram_question', %s)",
                                   (f"{chat}/{msg['id']}/{msg['date']}",))
            else:
                queue_file(db, msg, send, new=True)
    elif kind == "updateMessageContent" and event["chat_id"] == chat:
        mid = event["message_id"]
        if db.execute("SELECT 1 FROM message WHERE chat=%s AND id=%s AND NOT deleted",
                      (chat, mid)).fetchone():
            send("getMessage", chat_id=chat, message_id=mid)
    elif kind == "message" and event.get("@extra") == "getMessage" and event["chat_id"] == chat:
        if event["content"]["@type"] != "messageText":
            if not queue_file(db, event, send, new=False):
                remove_group_message(db, chat, event["id"])
        elif not eligible_source(event) or event["content"]["text"]["text"] in ("/consent", "/consent_files"):
            remove_group_message(db, chat, event["id"])
        elif db.execute(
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
