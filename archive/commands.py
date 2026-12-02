COMMANDS = {"help": "Telegram 명령과 자료 보관 방법", "ask": "보관한 자료를 바탕으로 질문"}


def send_text(send, chat, text):
    send("sendMessage", chat_id=chat, input_message_content={
        "@type": "inputMessageText", "text": {"@type": "formattedText", "text": text}
    })


def show_help(db, msg, send):
    command = msg["content"]["text"]["text"].strip().lower()
    if command.split("@", 1)[0] != "/help":
        return False
    if not addressed_to_bot(db,command):
        return False
    send_text(send, msg["chat_id"], "\n".join(f"/{key} — {value}" for key,value in COMMANDS.items())
              + "\n웹에서 가입한 뒤 이 대화에 글이나 첨부를 보내세요. 질문 예시: /ask 지난 회의 결정은?")
    return True


def addressed_to_bot(db, command):
    if "@" not in command:
        return True
    name = db.execute("SELECT bot_username FROM installation").fetchone()["bot_username"]
    return name and command.partition("@")[2].lower() == name.lower()
