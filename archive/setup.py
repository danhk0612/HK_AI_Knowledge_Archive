"""One-time access for the installation wizard."""
import hashlib
import secrets

from flask import abort, redirect, render_template, request, session, url_for

from archive.db import connect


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
                    session.update(setup_token=token, csrf=secrets.token_urlsafe(32))
                else:
                    if request.form.get("csrf") != session.get("csrf"):
                        abort(403)
                    mode = request.form.get("mode")
                    if mode not in ("group", "personal"):
                        abort(400)
                    if not db.execute("""UPDATE installation SET chat_mode=%s
                            WHERE NOT complete AND session_hash=%s""",
                            (mode, state["session_hash"])).rowcount:
                        abort(403)
                return redirect(url_for("setup"))
            return render_template("setup.html", owner=owner, mode=state["chat_mode"])


if __name__ == "__main__":
    with connect() as db:
        code = issue_code(db)
    print(f"일회용 설치 코드: {code}" if code else "이미 연결된 설치입니다.")
