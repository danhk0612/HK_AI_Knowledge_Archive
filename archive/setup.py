"""One-time access for the installation wizard."""
import hashlib
import re
import secrets
from urllib.parse import urlsplit

import requests

from flask import abort, redirect, render_template, request, session, url_for

from archive.commands import parse_command
from archive.db import connect
from archive.credentials import seal, unseal


def telegram(token, method, **params):
    try:
        response = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=params,
                                 timeout=(3, 8), allow_redirects=False)
        data = response.json() if response.status_code == 200 else {}
        if data.get("ok") is True:
            return data["result"]
    except (requests.RequestException, ValueError):
        pass
    abort(400, "Telegram에서 확인하지 못했습니다. 봇 토큰·권한·연결 상태를 확인하세요.")


def pair_chat(state):
    token = unseal(state["telegram_credentials"])["token"]
    for update in telegram(token, "getUpdates", timeout=0):
        msg = update.get("message", {})
        chat, sender = msg.get("chat", {}), msg.get("from", {})
        command,mention,arg = parse_command(msg.get("text",""))
        if (not state["challenge"] or command!="connect" or arg!=state["challenge"]
                or (mention and mention!=state["bot_username"].lower())
                or sender.get("is_bot", True) or msg.get("sender_chat") or msg.get("forward_origin")):
            continue
        if state["chat_mode"] == "personal":
            if chat.get("type") == "private" and chat["id"] == sender["id"]:
                return chat["id"], sender["id"]
        elif chat.get("type") in ("group", "supergroup"):
            info = telegram(token, "getChat", chat_id=chat["id"])
            if info.get("username") or info.get("active_usernames"):
                continue
            member = telegram(token, "getChatMember", chat_id=chat["id"], user_id=sender["id"])
            if member.get("status") in ("administrator", "creator"):
                return chat["id"], sender["id"]
    abort(400, "연결 메시지를 찾지 못했습니다. 선택한 대화에 표시된 명령을 직접 보낸 뒤 다시 확인하세요.")


def oidc_form():
    client_id = request.form.get("client_id", "").strip()
    secret = request.form.get("client_secret", "").strip()
    uri = request.form.get("redirect_uri", "").strip()
    url = urlsplit(uri)
    if (not client_id or not secret or url.scheme != "https" or not url.hostname
            or url.username or url.password or url.path != "/callback" or url.query or url.fragment):
        abort(400, "로그인 정보와 HTTPS 콜백 주소를 확인하세요.")
    return seal({"client_id":client_id,"client_secret":secret,"redirect_uri":uri})


def bot_form():
    token = request.form.get("token", "").strip()
    api_id = request.form.get("api_id", type=int)
    api_hash = request.form.get("api_hash", "").strip()
    if (not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token)
            or not api_id or not 0 < api_id < 2**31 or not re.fullmatch(r"[0-9a-fA-F]{32}", api_hash)):
        abort(400, "봇 토큰과 Telegram API ID·해시를 확인하세요.")
    bot = telegram(token, "getMe")
    if not bot.get("is_bot") or not bot.get("username") or str(bot.get("id")) != token.split(":")[0]:
        abort(400)
    encrypted = seal({"token":token, "api_id":api_id, "api_hash":api_hash})
    return bot, encrypted


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def issue_code(db):
    code = secrets.token_urlsafe(24)
    changed = db.execute("""UPDATE installation SET code_hash=%s,session_hash=NULL
        WHERE NOT complete AND NOT EXISTS(SELECT 1 FROM connection)
        AND NOT EXISTS(SELECT 1 FROM member)""", (digest(code),)).rowcount
    return code if changed else None


def register_setup(app):
    @app.route("/setup", methods=["GET", "POST"])
    def setup():
        with connect() as db:
            state = db.execute("SELECT * FROM installation WHERE NOT complete").fetchone()
            if not state:
                abort(404)
            owner = state["session_hash"] and secrets.compare_digest(
                digest(session.get("setup_token", "")), state["session_hash"])
            if request.method == "POST":
                if not owner:
                    token = secrets.token_urlsafe(32)
                    if not db.execute("""UPDATE installation SET session_hash=%s,code_hash=NULL
                            WHERE NOT complete AND code_hash=%s""",
                            (digest(token), digest(request.form.get("code", "")))).rowcount:
                        abort(403)
                    session.clear()
                    session.update(setup_token=token, generation=state["generation"], csrf=secrets.token_urlsafe(32))
                else:
                    if request.form.get("csrf") != session.get("csrf"):
                        abort(403)
                    action = request.form.get("action", "mode")
                    if action == "identity" and state["selected_chat"]:
                        if request.form.get("consent") != "yes":
                            abort(400,"서비스 이용 동의가 필요합니다.")
                        encrypted = oidc_form()
                        if not db.execute("""UPDATE installation SET oidc_credentials=%s WHERE NOT complete
                                AND session_hash=%s AND installer_id=%s AND selected_chat=%s""",
                                (encrypted,state["session_hash"],state["installer_id"],state["selected_chat"])).rowcount:
                            abort(403)
                        session["setup_identity"] = [state["installer_id"],state["selected_chat"], hashlib.sha256(encrypted).hexdigest()]
                        return redirect(url_for("login", purpose="setup"))
                    if action == "bot":
                        if not state["chat_mode"]:
                            abort(400)
                        bot, encrypted = bot_form()
                        if not db.execute("""UPDATE installation SET telegram_credentials=%s,bot_username=%s,
                                selected_chat=NULL, installer_id=NULL,challenge=NULL WHERE NOT complete AND session_hash=%s""",
                                (encrypted, bot["username"], state["session_hash"])).rowcount:
                            abort(403)
                        return redirect(url_for("setup"))
                    if action == "challenge" and state["bot_username"]:
                        db.execute("""UPDATE installation SET challenge=%s,challenge_until=now()+interval '10 minutes'
                                   WHERE NOT complete AND session_hash=%s""",
                                   (secrets.token_urlsafe(16), state["session_hash"]))
                        return redirect(url_for("setup"))
                    if action == "pair" and state["telegram_credentials"]:
                        chat, installer = pair_chat(state)
                        if not db.execute("""UPDATE installation SET selected_chat=%s,installer_id=%s,challenge=NULL
                               WHERE NOT complete AND session_hash=%s AND challenge=%s AND challenge_until>clock_timestamp()
                               AND chat_mode=%s AND bot_username=%s""",
                               (chat, installer, state["session_hash"], state["challenge"], state["chat_mode"], state["bot_username"])).rowcount:
                            abort(400, "연결 코드가 만료되었습니다. 새 코드를 발급하세요.")
                        return redirect(url_for("setup"))
                    mode = request.form.get("mode")
                    if mode not in ("group", "personal"):
                        abort(400)
                    if not db.execute("""UPDATE installation SET chat_mode=%s,
                            selected_chat=NULL,installer_id=NULL,challenge=NULL
                            WHERE NOT complete AND session_hash=%s""",
                            (mode, state["session_hash"])).rowcount:
                        abort(403)
                return redirect(url_for("setup"))
            return render_template("setup.html", owner=owner, mode=state["chat_mode"], state=state)


if __name__ == "__main__":
    with connect() as db:
        code = issue_code(db)
    print(f"일회용 설치 코드: {code}" if code else "이미 연결된 설치입니다.")
