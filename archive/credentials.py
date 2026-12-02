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
