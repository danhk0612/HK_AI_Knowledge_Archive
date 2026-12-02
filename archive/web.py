import os

from flask import Flask, render_template

from archive.db import RECEIVER_LOCK, connect
from archive.views import register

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
    return render_template(
        "index.html",
        oidc=all(
            os.getenv(k)
            for k in ("OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET", "OIDC_REDIRECT_URI")
        ),
    )


register(app)
