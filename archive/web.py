import os

from flask import Flask, redirect, render_template, session, url_for

from archive.db import RECEIVER_LOCK, connect
from archive.views import register
from archive.setup import register_setup

app = Flask(__name__)
app.secret_key = os.environ["SESSION_KEY"]
app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)


@app.errorhandler(400)
@app.errorhandler(401)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(409)
@app.errorhandler(503)
def web_error(error):
    titles = {400:"입력 내용을 확인하세요",401:"로그인이 필요합니다",403:"접근 권한이 없습니다",
              404:"요청한 자료를 찾을 수 없습니다",409:"변경 사항을 적용할 수 없습니다",
              503:"연결을 확인할 수 없습니다"}
    detail = error.description if error.description != type(error).description else ""
    response = error.get_response()
    response.set_data(render_template("error.html", title=titles[error.code], detail=detail, code=error.code))
    return response


@app.get("/health")
def health():
    with connect() as db:
        db.execute("SELECT id FROM message LIMIT 0")
        running = db.execute(
            """SELECT EXISTS (
                SELECT 1 FROM pg_locks WHERE locktype='advisory' AND granted
                AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
                AND classid=0 AND objid=%s AND objsubid=1
            ) AS running""", (RECEIVER_LOCK,),
        ).fetchone()["running"]
    return {"database": "ready", "telegram": "receiver_running" if running else "offline"}


@app.get("/")
def index():
    if session.get("uid"):
        return redirect(url_for("library"))
    with connect() as db:
        if db.execute("SELECT 1 FROM installation WHERE NOT complete AND (code_hash IS NOT NULL OR session_hash IS NOT NULL)").fetchone():
            return redirect(url_for("setup"))
        configured = db.execute("SELECT complete AND oidc_credentials IS NOT NULL AS ready FROM installation").fetchone()["ready"]
    return render_template(
        "index.html",
        oidc=configured or all(
            os.getenv(k)
            for k in ("OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET", "OIDC_REDIRECT_URI")
        ),
    )


register(app)
register_setup(app)
