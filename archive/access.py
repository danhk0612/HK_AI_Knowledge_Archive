import os
from threading import local

import requests
from archive.credentials import unseal
from werkzeug.exceptions import Conflict, Forbidden, NotFound, ServiceUnavailable


_membership_http = local()


def eligible(db, user_id):
    return db.execute(
        """SELECT chat, member.admin FROM message JOIN connection USING(chat)
        LEFT JOIN member ON member.id=message.author
        WHERE author=%s AND NOT deleted AND NOT desktop AND NOT bot_source LIMIT 1""",
        (user_id,),
    ).fetchone()


class ConsentRequired(Forbidden):
    pass


def verify_membership(db, chat, user_id):
    setup = db.execute("SELECT chat_mode,selected_chat,installer_id,telegram_credentials FROM installation WHERE complete").fetchone()
    if setup and setup["chat_mode"] == "personal":
        if not user_id == setup["installer_id"] == setup["selected_chat"] == chat:
            raise Forbidden()
        return
    token = (unseal(setup["telegram_credentials"])["token"] if setup and setup["telegram_credentials"]
             else os.getenv("TELEGRAM_BOT_TOKEN"))
    if not token:
        raise ServiceUnavailable("그룹 가입 상태를 확인할 수 없습니다.")
    try:
        if not hasattr(_membership_http, "session"):
            _membership_http.session = requests.Session()
        client = _membership_http.session
        client.cookies.clear()
        response = client.post(
            f"https://api.telegram.org/bot{token}/getChatMember",
            json={"chat_id": chat, "user_id": user_id},
            timeout=(3, 5),
            allow_redirects=False,
        )
        data = response.json() if response.status_code == 200 else {}
    except (requests.RequestException, ValueError):
        data = {}
    member = data.get("result", {}) if data.get("ok") is True else {}
    if member.get("user", {}).get("id") != user_id:
        raise ServiceUnavailable("그룹 가입 상태를 확인할 수 없습니다.")
    status = member.get("status")
    if status in ("left", "kicked") or (status == "restricted" and not member.get("is_member")):
        raise Forbidden("그룹을 탈퇴했거나 그룹에서 제외되었습니다.")
    if status not in ("creator", "administrator", "member", "restricted"):
        raise ServiceUnavailable("그룹 가입 상태를 확인할 수 없습니다.")


def require_current_member(db, user_id):
    source = eligible(db, user_id)
    if not source:
        raise Forbidden()
    verify_membership(db, source["chat"], user_id)
    if not db.execute("SELECT 1 FROM service_consent WHERE chat=%s AND author=%s AND terms_version=1 AND group_accepted IS NOT NULL",
                      (source["chat"],user_id)).fetchone():
        raise ConsentRequired()
    return bool(source["admin"])


def admit(db, user_id):
    db.execute("SELECT pg_advisory_xact_lock(897664)")
    if not eligible(db, user_id):
        raise Forbidden()
    db.execute(
        """INSERT INTO member(id,admin) SELECT %s, NOT EXISTS(SELECT 1 FROM member)
        ON CONFLICT(id) DO NOTHING""",
        (user_id,),
    )


def set_admin(db, actor, target, value):
    db.execute("SELECT pg_advisory_xact_lock(897664)")
    if not db.execute(
        "SELECT 1 FROM member WHERE id=%s AND admin", (actor,)
    ).fetchone():
        raise Forbidden()
    if (
        not value
        and not db.execute(
            "SELECT 1 FROM member WHERE id<>%s AND admin", (target,)
        ).fetchone()
    ):
        raise Conflict("마지막 관리자입니다.")
    if not db.execute(
        "UPDATE member SET admin=%s WHERE id=%s", (value, target)
    ).rowcount:
        raise NotFound()


def room_access(db, room_id, actor):
    room = db.execute(
        """SELECT * FROM room WHERE id=%s AND (owner=%s OR
        (shared AND EXISTS(SELECT 1 FROM invitation WHERE room=room.id AND member=%s)))""",
        (room_id, actor, actor),
    ).fetchone()
    if not room:
        raise NotFound()
    return room
