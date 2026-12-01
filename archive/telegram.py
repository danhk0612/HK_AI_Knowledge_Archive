"""Evaluate explicit questions for the selected group without opening a Telegram connection."""

from archive.ai import answer, call


def group_question(db, message, bot_username, approved_authors, invoke=call):
    author = message.get("from", {})
    if author.get("is_bot", True) or author.get("id") not in approved_authors:
        return None
    chat = message["chat"]["id"]
    if not db.execute("SELECT 1 FROM connection WHERE chat=%s", (chat,)).fetchone():
        return None
    command, _, question = message.get("text", "").partition(" ")
    if (
        command.lower() not in ("/ask", f"/ask@{bot_username}".lower())
        or not question.strip()
    ):
        return None
    body, ids = answer(db, question[:4000], invoke, role="telegram_chat")
    if ids:
        body += "\n출처 " + ", ".join(f"#{mid}" for mid in ids)
    return {"chat_id": chat, "text": body}
