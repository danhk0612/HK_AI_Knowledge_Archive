import os

from flask import Flask, g, redirect, render_template, session, url_for
from archive.branding import VERSIONS as BRAND_VERSIONS

from werkzeug.exceptions import HTTPException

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


@app.errorhandler(HTTPException)
def web_error(error):
    titles = {400:"입력 내용을 확인하세요",401:"로그인이 필요합니다",403:"접근 권한이 없습니다",
              404:"요청한 자료를 찾을 수 없습니다",405:"이 방식으로 요청할 수 없습니다",
              409:"변경 사항을 적용할 수 없습니다",413:"업로드 용량이 너무 큽니다",
              429:"요청이 너무 많습니다",500:"요청을 처리하지 못했습니다",
              502:"서버에 연결하지 못했습니다",503:"연결을 확인할 수 없습니다",
              504:"서버 응답 대기 시간이 지났습니다"}
    detail = error.description if error.code < 500 and error.description != type(error).description else ""
    if error.code == 503 and error.description != type(error).description:
        detail = error.description
    response = error.get_response()
    response.set_data(render_template("error.html", title=titles.get(error.code,"요청을 완료하지 못했습니다"), detail=detail, code=error.code))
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
        state = db.execute("SELECT complete AND oidc_credentials IS NOT NULL AS ready,site_name,"+BRAND_VERSIONS+" FROM installation").fetchone()
        configured = state["ready"]
        g.site_name = state["site_name"]
        g.brand = state["brand"] or {}
    return render_template(
        "index.html",
        oidc=configured or all(
            os.getenv(k)
            for k in ("OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET", "OIDC_REDIRECT_URI")
        ),
    )


register(app)
register_setup(app)
