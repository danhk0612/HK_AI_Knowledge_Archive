from werkzeug.exceptions import Conflict, Forbidden, NotFound


def eligible(db, user_id):
    return db.execute(
        """SELECT 1 FROM message JOIN connection USING(chat)
        WHERE author=%s AND NOT deleted LIMIT 1""",
        (user_id,),
    ).fetchone()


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
