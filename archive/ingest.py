"""Offline adapter for normalized Telegram fixtures. No network credentials or polling."""

from datetime import UTC, datetime

from archive.privacy import Filter, read_policy

from archive.lifecycle import apply


def receive(db, update, approved_authors, *, root, files=()):
    msg = update.get("edited_message") or update.get("message")
    if not msg or "chat" not in msg:
        return False
    chat = msg["chat"]["id"]
    author = msg.get("from", {})
    if (
        author.get("id") not in approved_authors
        or author.get("is_bot", True)
        or "sender_chat" in msg
        or msg.get("has_protected_content")
        or "forward_origin" in msg
    ):
        return False
    kind = next(
        (
            k
            for k in (
                "text",
                "photo",
                "video",
                "voice",
                "audio",
                "document",
                "animation",
                "sticker",
                "location",
                "contact",
                "video_note",
                "poll",
                "venue",
                "dice",
            )
            if k in msg
        ),
        None,
    )
    if not kind:
        return False
    mid = msg["message_id"]
    position = update["update_id"]
    # Telegram update IDs can jump after idle periods. Use source time first.
    version = int(msg.get("edit_date", msg["date"])) * 2**32 + position
    metadata = {
        k: msg[k]
        for k in ("media_group_id", "message_thread_id", "entities", "caption_entities")
        if k in msg
    }
    if "reply_to_message" in msg:
        metadata["reply_id"] = msg["reply_to_message"].get("message_id")
    if kind != "text":
        metadata[kind] = msg[kind]
    guard = Filter(read_policy(db),"store")
    if not apply(
        db,
        chat,
        mid,
        version,
        author=author["id"],
        sent_at=datetime.fromtimestamp(msg["date"], UTC),
        kind=kind,
        body=msg.get("text", msg.get("caption", "")),
        files=files, metadata=metadata, privacy=guard,
        root=root,
    ):
        return False
    binary = kind in (
        "photo",
        "video",
        "voice",
        "audio",
        "document",
        "animation",
        "sticker",
        "video_note",
    )
    status = ("ready" if files else "unavailable") if binary and not guard.rules else None
    db.execute(
        "UPDATE message SET file_status=%s WHERE chat=%s AND id=%s",
        (status, chat, mid),
    )
    db.execute(
        """INSERT INTO ingestion_cursor VALUES(%s,%s) ON CONFLICT(chat) DO UPDATE SET
        position=greatest(ingestion_cursor.position,excluded.position)""",
        (chat, position),
    )
    return True


def expire(db, root):
    records = db.execute("""SELECT m.chat,m.id,m.version FROM message m CROSS JOIN retention r
        WHERE NOT deleted AND sent_at < now() - make_interval(days=>r.days)""").fetchall()
    for row in records:
        apply(db, row["chat"], row["id"], row["version"], deleted=True, root=root)

    return len(records)
