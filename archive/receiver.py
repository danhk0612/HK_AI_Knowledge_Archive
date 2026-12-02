"""Run the opt-in TDLib collector for one configured private group."""
import base64
import json
import os
import signal
import time
from pathlib import Path

import requests
import tdjson

from archive.consent import receive_event
from archive.db import RECEIVER_LOCK, connect
from archive.credentials import telegram_settings


def run():
    while True:
        with connect() as db:
            settings = telegram_settings(db)
        if settings:
            break
        time.sleep(5)
    chat, token = settings["chat"], settings["token"]
    os.environ["TELEGRAM_BOT_TOKEN"] = token
    response = requests.post(
        f"https://api.telegram.org/bot{token}/getChat",
        json={"chat_id": chat}, timeout=(4, 10), allow_redirects=False,
    )
    info = response.json().get("result", {}) if response.ok else {}
    if settings["mode"] == "personal":
        valid = info.get("type") == "private" and chat == settings["owner"]
    else:
        valid = (info.get("type") in ("group","supergroup") and not info.get("username")
                 and not info.get("active_usernames"))
    if not valid or info.get("id") != chat:
        raise RuntimeError("설치 시 승인한 Telegram 대화를 확인할 수 없습니다.")

    with connect() as guard:
        guard.autocommit = True
        if not guard.execute("SELECT pg_try_advisory_lock(%s) AS acquired", (RECEIVER_LOCK,)).fetchone()["acquired"]:
            raise RuntimeError("다른 수신기가 실행 중입니다.")
        with connect() as db:
            db.execute("INSERT INTO connection VALUES(true,%s) ON CONFLICT DO NOTHING", (chat,))
            if db.execute("SELECT chat FROM connection").fetchone()["chat"] != chat:
                raise RuntimeError("설정된 그룹이 기존 연결과 다릅니다.")
        listen(chat, token, settings["api_id"], settings["api_hash"])


def listen(chat, token, api_id, api_hash):
    os.umask(0o077)
    key_path = Path("/key/database-key")
    if not key_path.exists():
        if Path("/state/db").exists():
            raise RuntimeError("기존 수신 상태에 대응하는 암호화 키가 필요합니다.")
        with key_path.open("xb") as out:
            out.write(os.urandom(32))
            out.flush()
            os.fsync(out.fileno())
    key = key_path.read_bytes()
    if len(key) != 32:
        raise RuntimeError("수신 상태 암호화 키를 확인하세요.")
    tdjson.td_execute(b'{"@type":"setLogVerbosityLevel","new_verbosity_level":0}')
    client = tdjson.td_create_client_id()

    def send(method, **params):
        request = {"@type": method, "@extra": method, **params}
        tdjson.td_send(client, json.dumps(request).encode())

    def close(*_):
        send("close")

    signal.signal(signal.SIGTERM, close)
    signal.signal(signal.SIGINT, close)
    send("getOption", name="version")
    ready = False
    pending = []
    while True:
        raw = tdjson.td_receive(1.0)
        if not raw:
            continue
        event = json.loads(raw)
        kind = event["@type"]
        extra = event.get("@extra")
        if kind == "updateAuthorizationState":
            state = event["authorization_state"]["@type"]
            if state == "authorizationStateWaitTdlibParameters":
                send("setTdlibParameters", database_directory="/state/db", files_directory="/state/files",
                     database_encryption_key=base64.b64encode(key).decode(), api_id=api_id, api_hash=api_hash,
                     use_message_database=True, use_chat_info_database=True, use_secret_chats=False,
                     system_language_code="ko", device_model="Archive", system_version="Linux",
                     application_version="1")
            elif state == "authorizationStateWaitPhoneNumber":
                send("checkAuthenticationBotToken", token=token)
            elif state == "authorizationStateReady":
                send("getMe")
            elif state == "authorizationStateClosed":
                return
        elif kind == "error" and isinstance(extra, str) and extra in (
            "getMe", "getChat", "setTdlibParameters", "checkAuthenticationBotToken"
        ):
            raise RuntimeError(f"Telegram 요청 실패: {extra} ({event['code']})")
        elif kind == "user" and extra == "getMe":
            if event["type"]["@type"] != "userTypeBot" or str(event["id"]) != token.split(":")[0]:
                raise RuntimeError("저장된 세션과 설정한 봇 계정이 다릅니다.")
            send("getChat", chat_id=chat)
        elif kind == "chat" and extra == "getChat" and event["id"] == chat:
            with connect() as db:
                for update in pending:
                    receive_event(db, update, chat, send)
                for row in db.execute(
                    "SELECT id FROM message WHERE chat=%s AND NOT deleted AND file_status='unavailable'", (chat,)
                ):
                    send("getMessage", chat_id=chat, message_id=row["id"])
            pending.clear()
            ready = True
            print("Telegram receiver ready", flush=True)
        elif (kind in ("updateNewMessage", "updateMessageContent", "message", "updateDeleteMessages", "file")
              or (kind == "ok" and isinstance(extra, dict) and extra.get("retry_file_chat") == chat)):
            if ready:
                with connect() as db:
                    receive_event(db, event, chat, send)
            elif event.get("chat_id", event.get("message", {}).get("chat_id")) == chat:
                pending.append(event)


if __name__ == "__main__":
    try:
        run()
    except requests.RequestException:
        raise SystemExit("Telegram 네트워크 연결을 확인하세요.") from None
