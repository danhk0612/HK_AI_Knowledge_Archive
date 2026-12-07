"""TDLib attachment downloads gated by the author's separate consent."""
from datetime import UTC, datetime
from pathlib import Path
import os

import requests

from archive.lifecycle import FILES, LOCK, apply
from archive.privacy import Filter, read_policy


def eligible_source(msg):
    return (msg["sender_id"].get("user_id") and not msg.get("is_outgoing")
            and not msg.get("forward_info") and not msg.get("via_bot_user_id")
            and not msg.get("has_protected_content") and not msg.get("self_destruct_type")
            and not msg.get("auto_delete_in", 0))


def forum_topic_id(msg):
    topic = msg.get("topic_id") or {}
    number = topic.get("forum_topic_id")
    if topic.get("@type") == "messageTopicForum" and type(number) is int and number > 1:
        return number
    return None


def source_metadata(msg):
    metadata = {"sender":msg["archive_bot_name"]} if msg.get("archive_bot_name") else {}
    topic = forum_topic_id(msg)
    if topic:
        metadata["message_thread_id"] = topic
    if msg.get("edit_date"):
        metadata["edit_date"] = msg["edit_date"]
    if msg.get("media_album_id") not in (None, 0, "0"):
        metadata["media_group_id"] = str(msg["media_album_id"])
    reply = msg.get("reply_to") or {}
    if (reply.get("@type") == "messageReplyToMessage" and reply.get("chat_id") == msg["chat_id"]
            and reply.get("message_id")):
        metadata["reply_id"] = reply["message_id"]
    return metadata or None


def group_allows_files(chat):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    try:
        response = requests.post(f"https://api.telegram.org/bot{token}/getChat",
                                 json={"chat_id": chat}, timeout=(3, 5), allow_redirects=False)
        info = response.json().get("result") if response.status_code == 200 else None
    except (requests.RequestException, ValueError):
        return None
    if not isinstance(info, dict) or info.get("id") != chat:
        return None
    return not info.get("has_protected_content")


def media_file(content):
    kind = content["@type"]
    if kind == "messagePhoto":
        sizes = content["photo"]["sizes"]
        if sizes:
            largest = max(sizes, key=lambda s: s["width"] * s["height"])
            return "photo", "photo.jpg", largest["photo"]
    formats = {
        "messageDocument": ("document", "document", "document"),
        "messageVideo": ("video", "video", "video.mp4"),
        "messageAudio": ("audio", "audio", "audio"),
        "messageAnimation": ("animation", "animation", "animation"),
        "messageVoiceNote": ("voice_note", "voice", "voice.ogg"),
        "messageVideoNote": ("video_note", "video", "video.mp4"),
        "messageSticker": ("sticker", "sticker", "sticker"),
    }
    if kind in formats:
        key, field, fallback = formats[kind]
        item = content[key]
        return key, Path(item.get("file_name") or fallback).name, item[field]
    return None


def collection_limits(db):
    return db.execute("SELECT text_kib,file_mib,extensions FROM installation").fetchone()


def text_allowed(limits, body):
    maximum = limits["text_kib"]
    return maximum is None or len(body.encode("utf-8")) <= maximum * 1024


def file_allowed(limits, filename, size):
    extensions = limits["extensions"]
    maximum = limits["file_mib"]
    return ((not extensions or Path(filename).suffix[1:].lower() in extensions)
            and (maximum is None or size is not None and size <= maximum * 1024**2))


def queue_file(db, msg, send, *, new, check_group=group_allows_files):
    media = media_file(msg["content"])
    if not media or not eligible_source(msg):
        return False
    chat, mid = msg["chat_id"], msg["id"]
    author = msg["sender_id"]["user_id"]
    bot = bool(msg.get("archive_bot_name"))
    if not bot and not db.execute(
        "SELECT 1 FROM attachment_consent WHERE chat=%s AND author=%s AND command_id<%s",
        (chat, author, mid),
    ).fetchone():
        return False
    kind, filename, file = media
    limits = collection_limits(db)
    caption = msg["content"].get("caption", {}).get("text", "")
    # TDLib reports zero when the exact size is unknown.
    if not text_allowed(limits, caption) or not file_allowed(limits, filename, file.get("size") or None):
        return False
    allowed = check_group(chat)
    if allowed is False:
        return False
    db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
    row = db.execute("SELECT version,deleted FROM message WHERE chat=%s AND id=%s",
                     (chat, mid)).fetchone()
    if row and (new or row["deleted"]):
        return True
    version = max(msg["date"], msg.get("edit_date", 0), row["version"] + 1 if row else 0)
    guard = Filter(read_policy(db),"store")
    if not apply(db, chat, mid, version, author=author,
                 sent_at=datetime.fromtimestamp(msg["date"], UTC), kind=kind,
                 body=caption if allowed else "", bot_source=bot,
                 metadata=source_metadata(msg) if allowed else None,privacy=guard,
                 files=[(filename,None)] if guard.rules else ()):
        return False
    if guard.rules:
        return True
    db.execute("UPDATE message SET file_status='unavailable' WHERE chat=%s AND id=%s", (chat, mid))
    if allowed is None:
        send("setAlarm", seconds=60, **{"@extra": {"retry_file_chat": chat, "mid": mid, "version": version}})
        return True
    send("downloadFile", file_id=file["id"], priority=1, offset=0, limit=0, synchronous=True,
         **{"@extra": {"archive_chat":chat, "mid":mid, "version":version, "filename":filename}})
    return True


def finish_file(db, event, send, *, root=FILES):
    extra = event["@extra"]
    local = event["local"]
    if not local["is_downloading_completed"]:
        return False
    try:
        db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        chat, mid = extra["archive_chat"], extra["mid"]
        row = db.execute(
            """SELECT m.*,original.bot_source FROM receiver_source m JOIN message original USING(chat,id)
               WHERE m.chat=%s AND m.id=%s AND m.version=%s AND NOT m.deleted
               AND (original.bot_source OR EXISTS(SELECT 1 FROM attachment_consent c WHERE c.chat=m.chat
                   AND c.author=m.author AND m.id>c.command_id)) AND m.file_status='unavailable'""",
            (chat, mid, extra["version"]),
        ).fetchone()
        if not row:
            return False
        with open(local["path"], "rb") as stream:
            guard = Filter(read_policy(db),"store")
            limits = collection_limits(db)
            if (not file_allowed(limits, extra["filename"], os.fstat(stream.fileno()).st_size)
                    or not text_allowed(limits, row["body"] or "")):
                apply(db, chat, mid, row["version"], deleted=True, root=root)
                return False
            if not apply(db, chat, mid, row["version"] + 1, author=row["author"],
                         kind=row["kind"], sent_at=row["sent_at"], body=row["body"],
                         files=[(extra["filename"], stream)], bot_source=row["bot_source"], metadata=row["metadata"], root=root,privacy=guard):
                return False
        if guard.rules:
            return True
        db.execute("UPDATE message SET file_status='ready' WHERE chat=%s AND id=%s", (chat, mid))
        return True
    finally:
        send("deleteFile", file_id=event["id"])
