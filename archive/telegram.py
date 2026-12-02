"""Evaluate explicit questions for the selected group without opening a Telegram connection."""

from archive.ai import answer, call
from archive.consent_files import eligible_source


def group_question(db, message, bot_username, approved_authors, invoke=call):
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
    body, ids = answer(db, parts[1][:4000], invoke, role="telegram_chat")
    if ids:
        body += "\n출처 " + ", ".join(f"#{mid}" for mid in ids)
    return {"chat_id": chat, "text": body}
