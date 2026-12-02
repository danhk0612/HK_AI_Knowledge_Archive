import base64
import json
import os

from cryptography.fernet import Fernet
from werkzeug.exceptions import ServiceUnavailable


def cipher():
    try:
        key = bytes.fromhex(os.environ.get("ARCHIVE_SETTINGS_KEY", ""))
        if len(key) != 32:
            raise ValueError
    except ValueError:
        raise ServiceUnavailable("서버의 설정 암호화 키를 확인하세요.") from None
    return Fernet(base64.urlsafe_b64encode(key))


def seal(values):
    return cipher().encrypt(json.dumps(values).encode())


def unseal(blob):
    return json.loads(cipher().decrypt(bytes(blob)))


def telegram_settings(db):
    row = db.execute("""SELECT generation,complete,chat_mode,selected_chat,installer_id,telegram_credentials
                        FROM installation""").fetchone()
    if row["telegram_credentials"]:
        if not row["complete"]:
            return None
        return {**unseal(row["telegram_credentials"]), "chat":row["selected_chat"],
                "mode":row["chat_mode"], "owner":row["installer_id"]}
    if row["generation"]:
        return None
    if not all(os.getenv(k) for k in ("TELEGRAM_CHAT_ID","TELEGRAM_BOT_TOKEN","TELEGRAM_API_ID","TELEGRAM_API_HASH")):
        return None
    return {"chat":int(os.environ["TELEGRAM_CHAT_ID"]), "token":os.environ["TELEGRAM_BOT_TOKEN"],
            "api_id":int(os.environ["TELEGRAM_API_ID"]), "api_hash":os.environ["TELEGRAM_API_HASH"],
            "mode":"group", "owner":None}
