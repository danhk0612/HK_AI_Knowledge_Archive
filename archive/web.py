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
