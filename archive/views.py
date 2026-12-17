import hashlib
import os
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit
import secrets
from io import BytesIO
from decimal import Decimal, InvalidOperation
from functools import lru_cache, wraps
from itertools import groupby

from psycopg import Error as DatabaseError
from authlib.integrations.flask_client import OAuth
from flask import (
    abort,
    g,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

from archive.access import ConsentRequired, admit, eligible, require_current_member, room_access, set_admin, verify_membership
from archive.ai import GATEWAYS, Unavailable, answer, configure_gateway, environment_gateway, gateway_settings, has_key, openai_models, refresh_analysis, request_backlog
from archive.consent_files import collection_limits
from archive.context import request_reanalysis
from archive.import_job import BACKGROUND_THRESHOLD, WORK_LOCK, enqueue
from archive.search import SearchSyntax, parse_search, search_condition
from archive.branding import LIMIT as BRAND_LIMIT, VERSIONS as BRAND_VERSIONS, read_brand
from archive.desktop import MAX_JSON_BYTES, MAX_MEDIA_BYTES, desktop_import
from archive.reconnect import reconnect
from archive.commands import ALIASES, COMMANDS
from archive.db import ANALYSIS_LOCK, connect
from archive.credentials import unseal
from archive.setup import pair_chat, bot_form, digest, oidc_form, telegram
from archive.lifecycle import FILES, LOCK, invalidate_sources, withdraw
from archive import privacy
from psycopg.types.json import Jsonb
from archive.topics import change_topic
from archive.transfer import export_zip, import_zip, date_range


FILE_EXTENSION = "coalesce(lower(substring(a.filename from '[.]([^.]+)$')), '')"
PREVIEW_TYPES = {
    "jpg":"image/jpeg","jpeg":"image/jpeg","png":"image/png","webp":"image/webp","gif":"image/gif",
    "mp4":"video/mp4","webm":"video/webm","mov":"video/quicktime","mp3":"audio/mpeg",
    "ogg":"audio/ogg","oga":"audio/ogg","opus":"audio/ogg","m4a":"audio/mp4","wav":"audio/wav",
    "pdf":"application/pdf","txt":"text/plain","md":"text/plain","csv":"text/plain","json":"text/plain",
}


MODEL_ROLES = {
    "embedding": ("의미 검색", "원문을 검색용 벡터로 변환합니다. 임베딩 모델을 선택하세요."),
    "summary": ("자료 요약", "원문을 요약하고 주제별로 정리합니다. 텍스트 생성 모델을 선택하세요."),
    "web_chat": ("웹 질의응답", "웹에서 아카이브 자료를 근거로 질문에 답합니다."),
    "telegram_chat": ("텔레그램 질의응답", "텔레그램에서 질문에 답하고 검색 결과와 브리핑을 정리합니다."),
    "vision": ("이미지 분석", "첨부 이미지에서 내용을 읽습니다. 이미지 입력을 지원하는 모델을 선택하세요."),
}


def parse_extensions(value):
    extensions = set()
    for token in re.split(r"[,\s]+", value.strip()):
        if not token:
            continue
        if not re.fullmatch(r"\.?[a-zA-Z0-9][a-zA-Z0-9_+-]{0,31}", token):
            abort(400, "확장자를 쉼표나 공백으로 구분해 입력하세요. 예: pdf, jpg, txt")
        extensions.add(token.lstrip(".").lower())
    return sorted(extensions)


def listing_page():
    page = request.args.get("page", 1, type=int)
    if not 1 <= page <= 2**31 - 1:
        abort(400)
    return page


def web_search_condition(text):
    try:
        return search_condition(parse_search(text))
    except SearchSyntax as error:
        abort(400, str(error))


ADMIN_SECTIONS = {
    "telegram": "Telegram 연결·수집",
    "members": "회원·초대",
    "data": "자료 이전·보존·비우기",
    "ai": "AI 연결·모델·처리",
    "brand": "사이트 이름·로고·파비콘",
    "privacy": "민감정보 보호",
    "reset": "초기화",
}


def register(app):
    @app.errorhandler(privacy.local_pii.DetectorUnavailable)
    def privacy_unavailable(error):
        return render_template("error.html",code=503,title="민감정보 검사 보류",detail=str(error)),503

    @app.context_processor
    def site_identity():
        if not hasattr(g, "site_name"):
            try:
                with connect() as db:
                    state = db.execute("SELECT site_name,"+BRAND_VERSIONS+" FROM installation").fetchone()
                g.site_name = state["site_name"]
                g.brand = state["brand"] or {}
            except DatabaseError:
                g.site_name = None
        return {"site_name": g.site_name or "HK AI 아카이브"}

    @app.template_global()
    def brand_url(kind):
        versions = getattr(g, "brand", None)
        if versions is not None and kind not in versions:
            return url_for("static", filename=kind+".png", v="hk-ai-2")
        return url_for("brand_image", kind=kind, v=(versions or {}).get(kind))

    @app.get("/favicon.ico", defaults={"kind":"favicon"})
    @app.get("/branding/<any(logo,favicon):kind>.png")
    def brand_image(kind):
        with connect() as db:
            row = db.execute("SELECT png,revision FROM site_brand WHERE kind=%s", (kind,)).fetchone()
        if row is None:
            return app.send_static_file(kind+".png")
        return send_file(BytesIO(row["png"]), mimetype="image/png", etag=row["revision"], conditional=True)

    @lru_cache(maxsize=1)
    def client(client_id, client_secret):
        return OAuth(app).register(
            "telegram",
            client_id=client_id,
            client_secret=client_secret,
            server_metadata_url="https://oauth.telegram.org/.well-known/openid-configuration",
            client_kwargs={"scope": "openid profile", "code_challenge_method": "S256"},
        )

    @app.before_request
    def check_session_generation():
        if request.endpoint not in ("index","join","callback","first_source") or not session:
            return
        with connect() as db:
            generation = db.execute("SELECT generation FROM installation").fetchone()["generation"]
        if session.get("generation",0) != generation:
            session.clear()

    def login_settings(setup):
        with connect() as db:
            state = db.execute("SELECT * FROM installation").fetchone()
        if setup:
            identity = session.get("setup_identity")
            if (state["complete"] or not state["oidc_credentials"] or not state["session_hash"]
                    or digest(session.get("setup_token","")) != state["session_hash"]
                    or identity != [state["installer_id"],state["selected_chat"],hashlib.sha256(state["oidc_credentials"]).hexdigest()]):
                abort(403)
        if state["oidc_credentials"] and (state["complete"] or setup):
            return unseal(state["oidc_credentials"])
        settings = {k:os.getenv("OIDC_"+k.upper()) for k in ("client_id","client_secret","redirect_uri")}
        if state["generation"] or not all(settings.values()):
            abort(503)
        return settings

    def grant_collection(db, chat, actor):
        for table in ("collection_consent", "attachment_consent"):
            db.execute(f"INSERT INTO {table} (chat,author,command_id) VALUES(%s,%s,0) ON CONFLICT DO NOTHING",
                       (chat,actor))

    def save_display_name(db, actor, name):
        try:
            name=privacy.Filter(privacy.read_policy(db),"store").text(name,"person")
        except privacy.Excluded:
            db.execute("DELETE FROM member_profile WHERE id=%s",(actor,))
            return
        if name:
            db.execute("""INSERT INTO member_profile VALUES (%s,%s) ON CONFLICT(id)
                          DO UPDATE SET name=excluded.name""", (actor, name))

    @app.post("/logout")
    def logout():
        if not secrets.compare_digest(session.get("csrf","!"),request.form.get("csrf","")):
            abort(403)
        session.clear()
        return redirect(url_for("index"))

    @app.get("/login")
    def login():
        with connect() as db:
            session["generation"] = db.execute("SELECT generation FROM installation").fetchone()["generation"]
        session.pop("oidc_update",None)
        session["setup_login"] = request.args.get("purpose") == "setup"
        settings = login_settings(session["setup_login"])
        session["recovery_login"] = request.args.get("purpose") == "recovery"
        session["withdraw_login"] = request.args.get("purpose") == "withdraw"
        return client(settings["client_id"],settings["client_secret"]).authorize_redirect(
            settings["redirect_uri"], nonce=secrets.token_urlsafe(32)
        )

    @app.get("/callback")
    def callback():
        setup = session.pop("setup_login", False)
        updating = session.pop("oidc_update", None)
        if updating:
            with connect() as db:
                pending = db.execute("SELECT pending_oidc FROM installation").fetchone()["pending_oidc"]
            if not pending or digest(bytes(pending).hex()) != updating:
                abort(409, "로그인 설정이 바뀌었습니다. 다시 연결하세요.")
            settings = unseal(pending)
        else:
            settings = login_settings(setup)
        token = client(settings["client_id"], settings["client_secret"]).authorize_access_token()
        claims = token.get("userinfo", {})
        user_id = str(claims.get("id", ""))
        if (
            not user_id.isascii()
            or not user_id.isdigit()
            or not 0 < int(user_id) < 2**63
        ):
            abort(403)
        if updating:
            if int(user_id) != session.get("uid"):
                abort(403,"변경을 시작한 관리자 계정으로 로그인하세요.")
            with connect() as db:
                if not require_current_member(db,int(user_id)):
                    abort(403)
                changed = db.execute("""UPDATE installation SET oidc_credentials=pending_oidc,pending_oidc=NULL
                    WHERE complete AND pending_oidc=%s AND EXISTS(SELECT 1 FROM member WHERE id=%s AND admin)""",
                    (pending,int(user_id))).rowcount
                if not changed:
                    abort(409)
            return redirect(url_for("admin",section="telegram"))
        recovery_login = session.pop("recovery_login",False)
        withdraw_only = session.pop("withdraw_login", False)
        name = str(claims.get("name") or claims.get("given_name") or "").strip()[:128]
        if setup:
            actor, chat, fingerprint = session["setup_identity"]
            if int(user_id) != actor:
                abort(403, "연결 명령을 보낸 Telegram 계정으로 로그인하세요.")
            with connect() as db:
                row = db.execute("""SELECT oidc_credentials FROM installation WHERE NOT complete
                      AND installer_id=%s AND selected_chat=%s AND session_hash=%s FOR UPDATE""",
                      (actor,chat,digest(session["setup_token"]))).fetchone()
                if not row or hashlib.sha256(row["oidc_credentials"]).hexdigest() != fingerprint:
                    abort(403)
                if db.execute("SELECT 1 FROM connection UNION ALL SELECT 1 FROM member LIMIT 1").fetchone():
                    abort(409)
                db.execute("INSERT INTO connection VALUES(true,%s)", (chat,))
                db.execute("INSERT INTO member VALUES(%s,true)", (actor,))
                db.execute("INSERT INTO service_consent(chat,author,terms_version) VALUES(%s,%s,1)", (chat,actor))
                grant_collection(db, chat, actor)
                save_display_name(db, actor, name)
                db.execute("UPDATE installation SET complete=true,session_hash=NULL,code_hash=NULL,challenge=NULL")
        generation = session.get("generation",0)
        destination = session.get("archive_destination")
        session.clear()
        session["generation"] = generation
        session["csrf"] = secrets.token_urlsafe(32)
        if recovery_login:
            session["recovery_uid"]=int(user_id)
            return redirect(url_for("recover_connection"))
        if withdraw_only:
            session["withdraw_uid"] = int(user_id)
            return redirect(url_for("withdraw_consent"))
        if not setup:
            if destination:
                session["archive_destination"] = destination
            session["join_name"] = name
            session["join_uid"] = int(user_id)
            return redirect(url_for("join"))
        session["uid"] = int(user_id)
        if setup:
            return redirect(url_for("first_source"))
        return redirect(url_for("library"))

    @app.route("/recover-connection",methods=["GET","POST"])
    def recover_connection():
        actor=session.get("uid") or session.get("join_uid") or session.get("recovery_uid")
        if not actor:
            return redirect(url_for("login",purpose="recovery"))
        with connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(897669)")
            state=db.execute("SELECT * FROM installation").fetchone()
            if session.get("generation",0)!=state["generation"]:
                session.clear()
                return redirect(url_for("login",purpose="recovery"))
            if not state["complete"] or not db.execute("SELECT 1 FROM member WHERE id=%s AND admin",(actor,)).fetchone():
                abort(403,"기존 아카이브 관리자 계정으로 로그인하세요.")
            if request.method=="POST":
                if not secrets.compare_digest(session.get("csrf","!"),request.form.get("csrf","")):
                    abort(403)
                action=request.form.get("action","recover")
                if action=="move_cancel":
                    session.pop("group_move",None)
                    return redirect(url_for("recover_connection"))
                if action.startswith("move_"):
                    if state["chat_mode"]!="group" or not state["telegram_credentials"]:
                        abort(400,"마법사에서 연결한 그룹이 필요합니다.")
                    now=int(datetime.now(timezone.utc).timestamp())
                    if action=="move_start":
                        session["group_move"]={"actor":actor,"revision":state["receiver_revision"],
                                               "expires":now+600,"code":secrets.token_urlsafe(18)}
                        return redirect(url_for("recover_connection"))
                    move=session.get("group_move",{})
                    if (move.get("actor")!=actor or move.get("revision")!=state["receiver_revision"]
                            or now>=move.get("expires",0)):
                        abort(400,"이전 코드가 만료되었습니다. 새 코드를 발급하세요.")
                    if action=="move_check":
                        chat,sender=pair_chat({**state,"challenge":move["code"]})
                        if sender!=actor or chat==state["selected_chat"]:
                            abort(400,"새 그룹에서 로그인한 관리자 본인이 연결 명령을 보내세요.")
                        info=telegram(unseal(state["telegram_credentials"])["token"],"getChat",chat_id=chat)
                        session["group_move"]={**move,"target":chat,"title":info.get("title") or str(chat)}
                        return redirect(url_for("recover_connection"))
                    if action!="move_confirm" or not move.get("target") or request.form.get("confirm")!="yes":
                        abort(400,"대상 그룹과 이전 범위를 확인하세요.")
                    reconnect(db,actor,destination=move["target"],revision=move["revision"])
                    session.pop("group_move",None)
                    session.pop("recovery_uid",None)
                    session["join_uid"]=actor
                    return redirect(url_for("join"))
                replacement=None
                if any(request.form.get(k) for k in ("token","api_id","api_hash")):
                    _,replacement=bot_form()
                reconnect(db,actor,credentials=replacement)
                session.pop("recovery_uid",None)
                session["join_uid"]=actor
                return redirect(url_for("join"))
        return render_template("recover_connection.html",group=state["chat_mode"]=="group",current=state["selected_chat"],move=session.get("group_move"))

    @app.route("/setup/first-source",methods=["GET","POST"])
    def first_source():
        actor = session.get("uid")
        if not actor:
            abort(401)
        with connect() as db:
            install = db.execute("""SELECT i.bot_username,i.chat_mode,i.selected_chat,
                EXISTS(SELECT 1 FROM collection_consent WHERE chat=i.selected_chat AND author=i.installer_id) AS text_ok,
                EXISTS(SELECT 1 FROM attachment_consent WHERE chat=i.selected_chat AND author=i.installer_id) AS files_ok,
                EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND granted AND classid=0 AND objid=897670
                    AND objsubid=1 AND database=(SELECT oid FROM pg_database WHERE datname=current_database())) AS ready
                FROM installation i JOIN service_consent c ON c.chat=i.selected_chat AND c.author=i.installer_id
                WHERE i.complete AND i.installer_id=%s""",(actor,)).fetchone()
            if not install:
                abort(403)
            first = db.execute("""SELECT id FROM message WHERE chat=%s AND author=%s AND NOT deleted AND NOT desktop
                                  ORDER BY id LIMIT 1""",(install["selected_chat"],actor)).fetchone()
            if first:
                return redirect(url_for("timeline"))
            if request.method == "POST":
                if not secrets.compare_digest(session.get("csrf","!"),request.form.get("csrf","")):
                    abort(403)
                db.execute("UPDATE installation SET first_sync_requested=true WHERE installer_id=%s",(actor,))
        return render_template("first_source.html",install=install,checking=request.method=="POST")

    def authenticated(fn):
        @wraps(fn)
        def view(*args, **kwargs):
            actor = session.get("uid")
            withdrawal = request.endpoint == "withdraw_consent"
            if withdrawal and not actor:
                actor = session.get("withdraw_uid") or session.get("join_uid")
            if not actor:
                if request.method=="GET" and request.endpoint in ("source","timeline","summaries","admin","privacy_settings","telegram_guide"):
                    query={k:request.args[k][:500] for k in ("q","date","start","end") if k in request.args}
                    session["archive_destination"]=url_for(request.endpoint,**kwargs,**query)
                abort(401)
            if request.method == "POST" and not secrets.compare_digest(
                session.get("csrf", "!"), request.form.get("csrf", "")
            ):
                abort(403)
            with connect() as db:
                resetting = request.endpoint == "admin" and request.form.get("action") == "factory_reset"
                lock = "pg_advisory_xact_lock" if resetting else "pg_advisory_xact_lock_shared"
                db.execute(f"SELECT {lock}(897669)")
                if session.get("generation",0) != db.execute("SELECT generation FROM installation").fetchone()["generation"]:
                    session.clear()
                    abort(401)
                if withdrawal:
                    if not db.execute("""SELECT 1 FROM connection c WHERE
                        EXISTS (SELECT 1 FROM collection_consent WHERE chat=c.chat AND author=%s)
                        OR EXISTS (SELECT 1 FROM attachment_consent WHERE chat=c.chat AND author=%s)
                        OR EXISTS (SELECT 1 FROM message WHERE chat=c.chat AND author=%s AND NOT deleted)
                        OR EXISTS (SELECT 1 FROM service_consent WHERE chat=c.chat AND author=%s)""",
                        (actor, actor, actor, actor)).fetchone():
                        abort(403)
                else:
                    if db.execute("""SELECT 1 FROM installation i JOIN service_consent c
                            ON c.author=i.installer_id AND c.chat=i.selected_chat WHERE i.complete AND i.installer_id=%s
                            AND NOT EXISTS(SELECT 1 FROM message WHERE chat=i.selected_chat AND author=i.installer_id
                                           AND NOT deleted AND NOT desktop)""",(actor,)).fetchone():
                        return redirect(url_for("first_source"))
                    try:
                        g.is_admin = require_current_member(db, actor)
                    except ConsentRequired:
                        session["join_uid"] = session.pop("uid")
                        return redirect(url_for("join"))
                g.db = db
                settings = db.execute("""SELECT chat_mode,site_name,privacy_policy,
                    EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND granted
                        AND classid=0 AND objid=897670 AND objsubid=1
                        AND database=(SELECT oid FROM pg_database WHERE datname=current_database())) AS telegram_ready,
                    (SELECT jsonb_object_agg(gateway,jsonb_build_object('gateway',gateway,'enabled',enabled,
                        'key_source',key_source)) FROM ai_gateway) AS gateways,"""+BRAND_VERSIONS+" FROM installation").fetchone()
                gateways = settings["gateways"] or {}
                connections = [gateways.get(name) or environment_gateway(name) for name in GATEWAYS]
                policy = settings["privacy_policy"] or {}
                g.privacy_model_installed = privacy.local_pii.installed()
                uses_model, g.privacy_model_label = privacy.model_status(policy, g.privacy_model_installed)
                g.connection_status = {
                    "telegram": settings["telegram_ready"],
                    "ai": any(conn["enabled"] and has_key(conn) for conn in connections),
                    "privacy": uses_model,
                }
                g.personal = settings["chat_mode"] == "personal"
                g.site_name = settings["site_name"]
                g.brand = settings["brand"] or {}
                g.actor = actor
                response = make_response(fn(*args, **kwargs))
                response.cache_control.no_store = True
                return response

        return view

    @app.get("/telegram-guide")
    @authenticated
    def telegram_guide():
        return render_template("telegram_guide.html", commands=COMMANDS,aliases=ALIASES)

    @app.route("/join", methods=["GET","POST"])
    def join():
        actor = session.get("join_uid")
        if not actor:
            return redirect(url_for("library" if session.get("uid") else "login"))
        with connect() as db:
            db.execute("SELECT pg_advisory_xact_lock_shared(897669)")
            connection = db.execute("SELECT chat FROM connection").fetchone()
            if not connection:
                abort(503, "아직 Telegram 대화가 연결되지 않았습니다.")
            chat = connection["chat"]
            verify_membership(db,chat,actor)
            if request.method == "POST":
                if request.form.get("csrf") != session.get("csrf") or request.form.get("consent") != "yes":
                    abort(403)
                db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            if db.execute("SELECT 1 FROM withdrawn_author WHERE chat=%s AND author=%s",(chat,actor)).fetchone():
                abort(403, "수집 동의를 철회한 계정입니다.")
            if request.method == "POST":
                db.execute("""INSERT INTO service_consent(chat,author,terms_version) VALUES(%s,%s,1)
                              ON CONFLICT(chat,author) DO UPDATE SET group_accepted=coalesce(service_consent.group_accepted,now())""",(chat,actor))
                grant_collection(db, chat, actor)
            agreed = db.execute("SELECT 1 FROM service_consent WHERE chat=%s AND author=%s AND terms_version=1 AND group_accepted IS NOT NULL",
                                (chat,actor)).fetchone()
            if agreed and eligible(db,actor):
                admit(db,actor)
                save_display_name(db, actor, session.pop("join_name", ""))
                session.pop("join_uid")
                session["uid"] = actor
                return redirect(session.pop("archive_destination",None) or url_for("library"))
            days = db.execute("SELECT days FROM retention").fetchone()["days"]
            return render_template("join.html", agreed=agreed, days=days)

    @app.route("/consent/withdraw", methods=["GET", "POST"])
    @authenticated
    def withdraw_consent():
        if request.method == "GET":
            return render_template("withdraw.html")
        if request.form.get("confirm") != "withdraw":
            abort(400)
        withdraw(g.db, g.actor)
        session.clear()
        return render_template("withdraw.html", complete=True)

    @app.route("/ask", methods=["GET", "POST"])
    @authenticated
    def ask():
        result, sources, unavailable = "", [], None
        if request.method == "POST":
            question = request.form["q"].strip()
            if not 0 < len(question) <= 4000:
                abort(400)
            try:
                result, sources = answer(g.db, question)
            except Unavailable as error:
                unavailable = str(error)
        return render_template("ask.html", answer=result, sources=sources, error=unavailable)

    @app.get("/invite/<token>")
    def service_invite(token):
        with connect() as db:
            invite = db.execute("""SELECT group_url FROM service_invite,installation
                WHERE token_hash=%s AND expires_at>now() AND chat_mode IS DISTINCT FROM 'personal'""",
                (digest(token),)).fetchone()
        if not invite:
            abort(404, "만료되었거나 해제된 초대입니다.")
        response = make_response(render_template("invite.html", group_url=invite["group_url"]))
        response.headers["Referrer-Policy"] = "no-referrer"
        response.cache_control.no_store = True
        return response

    @app.get("/admin/openai-models")
    @authenticated
    def admin_openai_models():
        if not g.is_admin:
            abort(403)
        try:
            return {"models": openai_models(g.db)}
        except Unavailable as error:
            return {"error": str(error)}, 503

    @app.route("/admin/privacy", methods=["GET","POST"])
    @authenticated
    def privacy_settings():
        if not g.db.execute("SELECT 1 FROM member WHERE id=%s AND admin",(g.actor,)).fetchone():
            abort(403)
        policy = privacy.read_policy(g.db)
        results = None
        sample = ""
        if request.method=="POST":
            try:
                policy = privacy.from_form(request.form)
            except ValueError as error:
                abort(400,str(error))
            if policy["engine"]=="local" and policy["level"]!="off":
                if not privacy.local_pii.installed():
                    abort(400,"로컬 모델 확장을 먼저 설치하세요.")
                privacy.local_pii.spans("로컬 모델 점검")
            if request.form.get("action")=="save":
                if policy["level"]=="off" or policy["engine"]=="rules":
                    privacy.local_pii.stop()
                g.db.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
                g.db.execute("UPDATE installation SET privacy_policy=%s",(Jsonb(policy),))
                return redirect(url_for("privacy_settings",saved="1"))
            if request.form.get("action")!="preview":
                abort(400)
            sample=request.form.get("sample","")
            if len(sample)>4000:
                abort(400,"미리보기 문구는 4000자 이내로 입력하세요.")
            results=[]
            value=sample
            for stage in ("store","ai"):
                guard=privacy.Filter(policy,stage)
                try:
                    value=guard.text(value) if value is not None else None
                except privacy.Excluded:
                    value=None
                results.append((value,sorted(guard.matched)))
            if request.accept_mimetypes.best == "application/json":
                return {"results":results}
        response=make_response(render_template("privacy.html",section="privacy",admin_sections=ADMIN_SECTIONS,policy=policy,results=results,sample=sample,
            installed=g.privacy_model_installed,actions=privacy.ACTIONS,levels=privacy.LEVELS,types=privacy.RULES,
            presets={level:privacy.preset(level)["rules"] for level in ("off","standard","strong")}))
        response.cache_control.no_store=True
        return response

    @app.route("/admin/<any(telegram,members,data,ai,brand,reset):section>", methods=["GET","POST"])
    @app.route("/admin", methods=["GET", "POST"])
    @authenticated
    def admin(section=None):
        if not g.db.execute(
            "SELECT 1 FROM member WHERE id=%s AND admin", (g.actor,)
        ).fetchone():
            abort(403)
        if request.method == "POST":
            form = request.form
            if form.get("action") == "site_name":
                name = form.get("site_name","").strip()
                if len(name)>80 or any(not ch.isprintable() for ch in name):
                    abort(400,"사이트 이름은 한 줄로 80자 이내로 입력하세요.")
                g.db.execute("UPDATE installation SET site_name=%s",(name or None,))
                return redirect(url_for("admin",section="brand"))
            if form.get("action") in ("bot_source_add","bot_source_policy","bot_source_remove"):
                action = form["action"]
                author = form.get("author",type=int)
                state = g.db.execute("SELECT telegram_credentials FROM installation FOR UPDATE").fetchone()
                current = g.db.execute("SELECT chat FROM connection").fetchone()
                if not current or current["chat"]>=0 or not author or not 0<author<2**53:
                    abort(400,"그룹에 참여한 봇의 숫자 ID를 입력하세요.")
                chat = current["chat"] if action=="bot_source_add" else form.get("chat",type=int)
                ai = form.get("allow_ai")=="on"
                memo = form.get("memo")
                if memo is not None:
                    memo = memo.strip()
                    if len(memo)>500:
                        abort(400,"봇 메모는 500자까지 입력할 수 있습니다.")
                if action=="bot_source_add":
                    token = (unseal(state["telegram_credentials"])["token"] if state["telegram_credentials"]
                             else os.getenv("TELEGRAM_BOT_TOKEN",""))
                    if not token or str(author)==token.partition(":")[0]:
                        abort(400,"다른 봇의 숫자 ID와 아카이브 봇 연결 상태를 확인하세요.")
                    member = telegram(token,"getChatMember",chat_id=chat,user_id=author)
                    user = member.get("user",{})
                    if (user.get("id")!=author or user.get("is_bot") is not True or not
                        (member.get("status") in ("member","administrator") or
                         (member.get("status")=="restricted" and member.get("is_member") is True))):
                        abort(400,"연결된 그룹에 참여 중인 봇만 등록할 수 있습니다.")
                    name = user.get("username") or user.get("first_name") or str(author)
                    if not g.db.execute("""INSERT INTO bot_source(chat,author,name,allow_ai,memo) VALUES(%s,%s,%s,%s,%s)
                                          ON CONFLICT DO NOTHING""",(chat,author,name,ai,memo or "")).rowcount:
                        abort(409,"이미 등록된 봇입니다.")
                else:
                    g.db.execute("SELECT pg_advisory_xact_lock(%s)",(ANALYSIS_LOCK,))
                    g.db.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
                    old = g.db.execute("SELECT allow_ai FROM bot_source WHERE chat=%s AND author=%s",(chat,author)).fetchone()
                    if not old:
                        abort(404)
                    if action=="bot_source_remove":
                        g.db.execute("DELETE FROM bot_source WHERE chat=%s AND author=%s",(chat,author))
                    else:
                        g.db.execute("UPDATE bot_source SET allow_ai=%s,memo=coalesce(%s,memo) WHERE chat=%s AND author=%s",(ai,memo,chat,author))
                    if old["allow_ai"] and (not ai or action=="bot_source_remove"):
                        ids = [r["id"] for r in g.db.execute("""SELECT id FROM message WHERE chat=%s AND origin_chat=%s
                            AND bot_source AND author=%s AND NOT deleted""",(current["chat"],chat,author))]
                        if ids:
                            invalidate_sources(g.db,current["chat"],ids,False)
                            g.db.execute("""DELETE FROM vision_result v USING attachment a WHERE v.object_key=a.object_key
                                            AND a.chat=%s AND a.id=ANY(%s)""",(current["chat"],ids))
                return redirect(url_for("admin",section="telegram",_anchor="bot-sources"))
            if form.get("action") == "cleanup_extensions":
                g.db.execute("UPDATE installation SET cleanup_extensions=%s",(parse_extensions(form["extensions"]),))
                return redirect(url_for("admin",section="data",_anchor="data-cleanup"))
            if form.get("action") == "collection_limits":
                sizes = []
                for field in ("text_kib", "file_mib"):
                    raw = form[field].strip()
                    if raw and (not re.fullmatch(r"[0-9]{1,10}", raw) or not 1 <= int(raw) <= 2147483647):
                        abort(400, "용량은 양의 정수로 입력하세요.")
                    sizes.append(int(raw) if raw else None)
                extensions = parse_extensions(form["extensions"])
                g.db.execute("UPDATE installation SET text_kib=%s,file_mib=%s,extensions=%s",
                             (*sizes, sorted(extensions)))
                return redirect(url_for("admin",section="telegram",_anchor="collection-limits"))
            if form.get("action") == "question_limit":
                value = form.get("input_limit","").strip()
                if value and (not value.isascii() or not value.isdigit() or len(value)>10 or not 1<=int(value)<=2147483647):
                    abort(400,"질문 입력 한도는 양의 정수로 입력하세요.")
                g.db.execute("UPDATE analysis_control SET question_input_limit=%s",(int(value) if value else None,))
                return redirect(url_for("admin",section="ai",_anchor="question-budget"))
            if form.get("action") == "factory_reset":
                if form.get("confirm") != "아카이브 초기화":
                    abort(400,"확인 문구를 정확히 입력하세요.")
                g.db.execute("SELECT pg_advisory_xact_lock(%s)",(ANALYSIS_LOCK,))
                g.db.execute("SELECT 1 FROM installation FOR UPDATE")
                for key in (LOCK,897664,897665):
                    g.db.execute("SELECT pg_advisory_xact_lock(%s)",(key,))
                if not g.db.execute("SELECT 1 FROM member WHERE id=%s AND admin",(g.actor,)).fetchone():
                    abort(403)
                for table in ("site_brand","bot_source","desktop_import_job","telegram_group_history","room","member","service_invite","topic","message","service_consent",
                              "question_step_usage","ingestion_cursor","connection","ai_policy","ai_limit","ai_usage","ai_gateway"):
                    g.db.execute(f"DELETE FROM {table}")
                g.db.execute("""INSERT INTO ai_gateway(gateway,enabled,key_source)
                             VALUES('openai',false,'none'),('openrouter',false,'none')""")
                g.db.execute("""UPDATE analysis_control SET ready=false,auto_resume=false,question_input_limit=NULL,
                    interval_minutes=NULL,next_run_at=NULL,skip_text_chars=0,context_enabled=DEFAULT,
                    context_minutes=DEFAULT,context_count=DEFAULT,context_chars=DEFAULT,reply_depth=DEFAULT,
                    context_similar=DEFAULT,context_same_thread=DEFAULT""")
                g.db.execute("""UPDATE topic_review SET requested=false, last_run=NULL, created=0,
                    updated=0, assigned=0, failed=false, cycle=0, finished=true""")
                g.db.execute("UPDATE retention SET days=NULL")
                setup_token = secrets.token_urlsafe(32)
                state = g.db.execute("""UPDATE installation SET complete=false,site_name=NULL,chat_mode=NULL,installer_id=NULL,
                    selected_chat=NULL,telegram_credentials=NULL,oidc_credentials=NULL,pending_oidc=NULL,privacy_policy=NULL,
                    text_kib=NULL,file_mib=NULL,extensions=DEFAULT,cleanup_extensions=DEFAULT,
                    last_received=NULL,previous_group=NULL,code_hash=NULL,session_hash=%s,challenge=NULL,challenge_until=NULL,bot_username=NULL,
                    generation=generation+1,receiver_revision=receiver_revision+1,session_revision=session_revision+1
                    RETURNING generation""",(digest(setup_token),)).fetchone()
                session.clear()
                session.update(generation=state["generation"],setup_token=setup_token,csrf=secrets.token_urlsafe(32))
                return redirect(url_for("setup"))
            if form.get("action") == "oidc_update":
                pending = oidc_form()
                g.db.execute("UPDATE installation SET pending_oidc=%s",(pending,))
                settings = unseal(pending)
                session["oidc_update"] = digest(pending.hex())
                return client(settings["client_id"],settings["client_secret"]).authorize_redirect(
                    settings["redirect_uri"],nonce=secrets.token_urlsafe(32))
            if form.get("action") == "bot_update":
                bot, encrypted = bot_form()
                token = unseal(encrypted)["token"]
                chat = g.db.execute("SELECT chat FROM connection").fetchone()["chat"]
                info = telegram(token,"getChat",chat_id=chat)
                if info.get("id") != chat:
                    abort(400,"기존 대화에 새 봇을 먼저 연결하세요.")
                if g.personal:
                    if info.get("type") != "private" or chat != g.actor:
                        abort(403)
                elif (info.get("type") not in ("group","supergroup") or info.get("username")
                      or info.get("active_usernames") or telegram(token,"getChatMember",chat_id=chat,
                      user_id=bot["id"]).get("status") != "administrator"):
                    abort(400,"연결된 비공개 그룹의 관리자로 봇을 지정하세요.")
                previous = g.db.execute("SELECT telegram_credentials FROM installation FOR UPDATE").fetchone()
                previous_token = (unseal(previous["telegram_credentials"])["token"] if previous["telegram_credentials"]
                                  else os.getenv("TELEGRAM_BOT_TOKEN",""))
                changed_bot = previous_token.partition(":")[0] != str(bot["id"])
                g.db.execute("""UPDATE installation SET telegram_credentials=%s,bot_username=%s,
                    selected_chat=%s,chat_mode=coalesce(chat_mode,'group'),receiver_revision=receiver_revision+1,
                    session_revision=session_revision+%s""",(encrypted,bot["username"],chat,int(changed_bot)))
                return redirect(url_for("admin",section="telegram"))
            if form.get("action") == "context_options":
                values = []
                for key,label,low,high in (("context_minutes","참고 시간",1,120),
                                            ("context_count","메시지 수",1,30),
                                            ("context_chars","문맥 글자 수",100,8000),
                                            ("reply_depth","답장 추적 단계",0,5)):
                    value = form.get(key,"").strip()
                    if not re.fullmatch(r"[0-9]{1,4}",value) or not low<=int(value)<=high:
                        abort(400,f"{label} 항목에 {low}~{high} 사이의 정수를 입력하세요.")
                    values.append(int(value))
                g.db.execute("""UPDATE analysis_control SET context_minutes=%s,context_count=%s,
                    context_chars=%s,reply_depth=%s,context_enabled=%s,context_similar=%s,context_same_thread=%s""",
                    (*values,form.get("context_enabled")=="on",form.get("context_similar")=="on",
                     form.get("context_same_thread")=="on"))
                return redirect(url_for("admin",section="ai",_anchor="analysis-context"))
            if form.get("action") == "reanalyze":
                start,end = date_range(form)
                if not start or not end or form.get("confirm_reanalysis")!="on":
                    abort(400,"시작일과 종료일을 지정하고 재분석 비용을 확인하세요.")
                if not g.db.execute("SELECT ready FROM analysis_control").fetchone()["ready"]:
                    abort(400,"요약과 임베딩 연결을 먼저 설정하세요.")
                session["reanalysis_count"] = request_reanalysis(g.db,start.date(),end.date()-timedelta(days=1))
                return redirect(url_for("admin",section="ai",_anchor="reanalyze"))
            if form.get("action") == "reindex":
                if not g.db.execute("SELECT ready FROM analysis_control").fetchone()["ready"]:
                    abort(400,"AI 연결과 모델을 먼저 설정하세요.")
                g.db.execute("""UPDATE classification c SET reindex_requested=true FROM outdated_embedding o
                    WHERE (c.chat,c.id)=(o.chat,o.id) AND NOT c.reindex_requested""")
                return redirect(url_for("admin",section="ai"))
            if form.get("action") in ("backlog_options","backlog_run"):
                control = g.db.execute("SELECT * FROM analysis_control FOR UPDATE").fetchone()
                if form["action"] == "backlog_options":
                    if "skip_text_chars" in form:
                        value = form["skip_text_chars"].strip() or "0"
                        if not re.fullmatch(r"[0-9]{1,10}",value) or int(value)>2147483647:
                            abort(400,"글자 수는 0~2147483647 사이의 정수로 입력하세요.")
                        g.db.execute("UPDATE analysis_control SET skip_text_chars=%s",(int(value),))
                    g.db.execute("UPDATE analysis_control SET auto_resume=%s",(form.get("auto_resume")=="on",))
                    if "interval_minutes" in form:
                        value = form["interval_minutes"].strip()
                        if value and (not re.fullmatch(r"[0-9]{1,10}",value) or int(value)>2147483647):
                            abort(400,"처리 간격은 0~2147483647분 사이의 정수로 입력하세요.")
                        minutes = int(value) if value else None
                        g.db.execute("""UPDATE analysis_control SET interval_minutes=%s,
                            next_run_at=now()+make_interval(mins=>%s)
                            WHERE interval_minutes IS DISTINCT FROM %s::integer""",(minutes,minutes,minutes))
                        g.db.execute("NOTIFY archive_analysis")
                elif control["ready"]:
                    request_backlog(g.db,include_review=True)
                else:
                    abort(400,"요약과 임베딩 연결을 먼저 설정하세요.")
                return redirect(url_for("admin",section="ai"))
            if form.get("action") == "ai_gateway":
                gateway = form.get("gateway")
                if gateway not in GATEWAYS:
                    abort(400)
                try:
                    configure_gateway(g.db, gateway, form.get("enabled") == "on",
                                      form.get("key_action"), form.get("key", "").strip())
                    refresh_analysis(g.db)
                except ValueError as error:
                    abort(400, str(error))
                return redirect(url_for("admin",section="ai"))
            if form.get("action") in ("service_invite", "revoke_invite"):
                if g.personal:
                    abort(403)
                if form["action"] == "revoke_invite":
                    g.db.execute("DELETE FROM service_invite")
                    session.pop("service_link", None)
                    return redirect(url_for("admin",section="members"))
                expires = datetime.now(timezone.utc) + timedelta(days=1)
                group_url = form.get("group_url", "").strip()
                if not group_url:
                    state = g.db.execute("SELECT telegram_credentials FROM installation").fetchone()
                    token = (unseal(state["telegram_credentials"])["token"] if state["telegram_credentials"]
                             else os.getenv("TELEGRAM_BOT_TOKEN"))
                    if not token:
                        abort(400, "Telegram 그룹의 초대 주소를 입력하세요.")
                    chat = g.db.execute("SELECT chat FROM connection").fetchone()["chat"]
                    group_url = telegram(token, "createChatInviteLink", chat_id=chat,
                                         expire_date=int(expires.timestamp()))["invite_link"]
                if not re.fullmatch(r"https://t\.me/(?:\+|joinchat/)[A-Za-z0-9_-]+",group_url):
                    abort(400, "Telegram 그룹의 비공개 초대 주소를 입력하세요.")
                key = secrets.token_urlsafe(32)
                origin = urlsplit(login_settings(False)["redirect_uri"])
                g.db.execute("""INSERT INTO service_invite VALUES(true,%s,%s,%s) ON CONFLICT(singleton)
                    DO UPDATE SET token_hash=excluded.token_hash, group_url=excluded.group_url,
                    expires_at=excluded.expires_at""",(digest(key),group_url,expires))
                session["service_link"] = f"{origin.scheme}://{origin.netloc}" + url_for("service_invite", token=key)
                return redirect(url_for("admin",section="members"))
            if form.get("action") in ("desktop_preview", "desktop_import"):
                start,end = date_range(form)
                files = form.get("attachments") == "yes"
                upload = request.files.get("archive")
                if not upload:
                    abort(400,"내보낸 JSON 또는 ZIP을 선택하세요.")
                fingerprint = hashlib.file_digest(upload.stream,"sha256").hexdigest()
                upload.stream.seek(0)
                identity = [fingerprint,form.get("start",""),form.get("end",""),files,g.actor]
                saving = form["action"] == "desktop_import"
                if saving and (form.get("confirmed") != "yes" or session.get("desktop_preview") != identity):
                    abort(400,"같은 파일과 옵션으로 미리본 뒤 경고를 확인하세요.")
                selected = session.get("desktop_selected",0)
                if saving and selected >= BACKGROUND_THRESHOLD:
                    enqueue(g.db,upload.stream,start,end,files,g.actor,selected)
                    session.pop("desktop_preview",None)
                    target=url_for("admin",section="data",_anchor="desktop-job")
                    return {"next":target} if request.headers.get("Accept")=="application/json" else redirect(target)
                result = desktop_import(g.db,upload.stream,start,end,files,save=saving)
                if saving:
                    session.pop("desktop_preview",None)
                    session["desktop_result"] = result
                    target=url_for("admin",section="data",_anchor="desktop-job")
                    return {"next":target} if request.headers.get("Accept")=="application/json" else redirect(target)
                session["desktop_selected"] = result["selected"]
                session["desktop_preview"] = identity
                return result
            if form.get("action") in ("export", "import"):
                start, end = date_range(form)
                files = form.get("attachments") == "yes"
                if form["action"] == "export":
                    stream = export_zip(g.db, start, end, files)
                    return send_file(stream, as_attachment=True, download_name="archive.zip",
                                     mimetype="application/zip", conditional=False)
                upload = request.files.get("archive")
                if not upload:
                    abort(400)
                added, skipped = import_zip(g.db, upload.stream, start, end, files)
                session["transfer_result"] = {"added": added, "skipped": skipped}
                return redirect(url_for("admin",section="data"))
            if form.get("action") == "retention":
                days = form.get("days", "").strip()
                if days and (not days.isdigit() or not 1 <= int(days) <= 365000):
                    abort(400)
                g.db.execute(
                    "UPDATE retention SET days=%s", (int(days) if days else None,)
                )
                return redirect(url_for("admin",section="data"))
            if form["role"] not in MODEL_ROLES:
                abort(400)
            gateway = form.get("gateway", "openrouter")
            provider = (
                "OpenAI" if gateway == "openai" else form.get("provider", "").strip()
            )
            model = form.get("model","").strip()
            if gateway not in GATEWAYS or not provider or not model:
                abort(400,"AI 연결과 모델 정보를 확인하세요.")
            try:
                total, monthly, bound = (Decimal(value) if value else None for value in
                                         (form.get(k,"").strip() for k in ("total","monthly","bound")))
            except InvalidOperation:
                abort(400,"예산은 USD 금액으로 입력하세요.")
            limits = [n for n in (total,monthly,bound) if n is not None]
            if (any(not n.is_finite() or n.adjusted() >= 131072 or n.as_tuple().exponent < -16383 or n<0 for n in limits)
                    or bound==0):
                abort(400,"월 한도는 0 이상, 호출 예약액은 0보다 큰 유한한 금액이어야 합니다.")
            g.db.execute("SELECT pg_advisory_xact_lock(897665)")
            g.db.execute(
                "INSERT INTO ai_limit VALUES(true,%s) ON CONFLICT(singleton) DO UPDATE SET monthly_usd=excluded.monthly_usd",
                (total,),
            )
            g.db.execute(
                """INSERT INTO ai_policy(role,model,provider,monthly_usd,request_usd,gateway) VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(role) DO UPDATE SET
                gateway=excluded.gateway,model=excluded.model,provider=excluded.provider,monthly_usd=excluded.monthly_usd,request_usd=excluded.request_usd""",
                (
                    form["role"],
                    model,
                    provider,
                    monthly,
                    bound,
                    gateway,
                ),
            )
            refresh_analysis(g.db)
            return redirect(url_for("admin",section="ai"))
        context = {}
        if section == "telegram":
            context = dict(
                bot_sources=g.db.execute("SELECT b.*,c.chat AS current_chat FROM bot_source b CROSS JOIN connection c ORDER BY b.name,b.chat").fetchall(),
                collection_limits=collection_limits(g.db),
                receiver_status=g.db.execute("""SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory'
                    AND granted AND classid=0 AND objid=897670 AND objsubid=1
                    AND database=(SELECT oid FROM pg_database WHERE datname=current_database())) ready,
                    (SELECT last_received FROM installation) last_received,
                    (SELECT count(*) FROM attachment WHERE search_text IS NULL OR refresh_text) pending_files""").fetchone(),
            )
        elif section == "members":
            context = dict(
                service_link=session.pop("service_link", None),
                users=g.db.execute("SELECT m.id,m.admin,p.name FROM member m LEFT JOIN member_profile p USING(id) ORDER BY p.name,m.id").fetchall(),
            )
        elif section == "data":
            context = dict(
                desktop_job=g.db.execute("""SELECT selected,result,error,EXISTS(SELECT 1 FROM pg_locks
                    WHERE locktype='advisory' AND classid=0 AND objid=%s AND granted
                    AND database=(SELECT oid FROM pg_database WHERE datname=current_database())) AS running
                    FROM desktop_import_job""",(WORK_LOCK,)).fetchone(),
                desktop_json_mib=MAX_JSON_BYTES // 1024**2,
                desktop_media_gib=MAX_MEDIA_BYTES // 1024**3,
                cleanup_extensions=g.db.execute("SELECT cleanup_extensions FROM installation").fetchone()["cleanup_extensions"],
                file_types=[r["ext"] for r in g.db.execute(
                    "SELECT DISTINCT "+FILE_EXTENSION+" ext FROM attachment a JOIN connection USING(chat) ORDER BY ext")],
                transfer_result=session.pop("transfer_result", None),
            )
        elif section == "ai":
            context = dict(
                model_roles=MODEL_ROLES,
                reanalysis_count=session.pop("reanalysis_count",None),
                analysis_control=g.db.execute("SELECT * FROM analysis_control").fetchone(),
                outdated=g.db.execute("SELECT count(*) n,count(*) FILTER(WHERE reindex_requested) queued FROM outdated_embedding").fetchone(),
                source_counts=g.db.execute("""SELECT count(*) total,count(*) FILTER(WHERE s.id IS NULL) excluded
                    FROM message m JOIN connection USING(chat) LEFT JOIN ai_source s ON (s.chat,s.id)=(m.chat,m.id)
                    WHERE NOT m.deleted""").fetchone(),
                backlog=g.db.execute("""SELECT count(*) FILTER (WHERE analysis_queue='held') AS held,
                           count(*) FILTER (WHERE analysis_queue='review') AS review,
                           count(*) FILTER (WHERE analysis_queue='requested') AS requested FROM pending_analysis""").fetchone(),
                gateways=[{"name":state["gateway"], "enabled":state["enabled"], "has_key":has_key(state),
                           "source":state["key_source"]} for state in (gateway_settings(g.db,n) for n in GATEWAYS)],
                question_steps=g.db.execute("""WITH recent AS (
                    SELECT asked,max(id) AS last FROM question_step_usage GROUP BY asked ORDER BY last DESC LIMIT 10)
                    SELECT q.*,count(*) FILTER(WHERE status IN ('호출','호출 실패')) OVER w AS calls,
                    coalesce(sum(estimated) FILTER(WHERE status IN ('호출','호출 실패')) OVER w,0) AS total_estimate
                    FROM question_step_usage q JOIN recent USING(asked) WINDOW w AS (PARTITION BY asked)
                    ORDER BY last DESC,q.id""").fetchall(),
                images=g.db.execute("SELECT count(*) n,coalesce(sum(reuse_count),0) reused FROM vision_result").fetchone(),
                policies=g.db.execute("SELECT * FROM ai_policy ORDER BY role").fetchall(),
                total=g.db.execute("SELECT monthly_usd FROM ai_limit").fetchone(),
                usage=g.db.execute(
                    """SELECT period,role,gateway,model,sum(amount) amount,settled,sum(total_tokens) tokens,count(*) requests,
                           max(requested_at) AT TIME ZONE 'Asia/Seoul' AS latest_kst
                       FROM ai_usage GROUP BY period,role,gateway,model,settled,(amount IS NULL)
                       ORDER BY period DESC,role,gateway,model,settled"""
                ).fetchall(),
            )
        return render_template("admin.html", section=section, admin_sections=ADMIN_SECTIONS, **context)

    def timeline_query(filters):
        filters = dict(filters)
        where = ["NOT m.deleted"]
        params = []
        for key in ("start","end"):
            if key in filters:
                value = filters[key]
                if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",value):
                    value += "T00:00" if key=="start" else "T23:59"
                if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}",value):
                    abort(400,"날짜와 시각을 확인하세요.")
                try:
                    bound = datetime.fromisoformat(value)
                    filters[key] = value
                    params.append(bound if key=="start" else bound+timedelta(minutes=1))
                except (ValueError,OverflowError):
                    abort(400,"날짜와 시각을 확인하세요.")
                boundary = ">= %s::timestamptz" if key=="start" else "< %s::timestamptz"
                where.append("m.sent_at IS NOT NULL AND coalesce(m.sent_at,'-infinity'::timestamptz) "+boundary)
        if "start" in filters and "end" in filters and params[0]>=params[1]:
            abort(400,"시작일시가 종료일시보다 늦습니다.")
        if "q" in filters:
            condition,values = web_search_condition(filters["q"])
            where.append(condition)
            params.extend(values)
        for key,column in (("kind","m.kind"),("author","m.author")):
            if key in filters:
                where.append(column+"=%s")
                if key=="author" and (not re.fullmatch(r"[0-9]{1,19}",filters[key]) or int(filters[key])>=2**63):
                    abort(400,"작성자 번호를 확인하세요.")
                params.append(filters[key] if key!="author" else int(filters[key]))
        source = " FROM message m JOIN connection USING(chat) LEFT JOIN member_profile p ON p.id=m.author WHERE "+" AND ".join(where)
        return source,params,filters

    @app.get("/timeline")
    @authenticated
    def timeline():
        page = listing_page()
        keys = ("q","kind","author","start","end","sort","size")
        filters = {key:request.args[key] for key in keys if request.args.get(key)}
        # A time range excludes NULL dates. Scan the range index backwards for chronological order.
        oldest_null = "-infinity" if "start" in filters or "end" in filters else "infinity"
        order = {"new":"coalesce(m.sent_at,'-infinity'::timestamptz) DESC,m.id DESC",
                 "old":f"coalesce(m.sent_at,'{oldest_null}'::timestamptz) ASC,m.id ASC",
                 "author":"p.name ASC NULLS LAST,m.author ASC NULLS LAST,m.id DESC"}
        sort = filters.get("sort","new")
        size = filters.get("size","50")
        if sort not in order or size not in ("25","50","100","200"):
            abort(400,"정렬 또는 표시 개수를 확인하세요.")
        size = int(size)
        source,params,filters = timeline_query(filters)
        count = g.db.execute("SELECT count(*) n"+source,params).fetchone()["n"]
        pages = max(1,(count+size-1)//size)
        requested_page = page
        page = min(page,pages)
        offset = (page-1)*size
        page_order = order[sort]
        backwards = "before" in request.args
        cursor = request.args.get("before" if backwards else "after",type=int)
        if requested_page==page and cursor is not None and -(2**63)<=cursor<2**63 and sort in ("new","old"):
            anchor = g.db.execute("SELECT sent_at FROM message WHERE chat=(SELECT chat FROM connection) AND id=%s AND NOT deleted",(cursor,)).fetchone()
            if anchor:
                descending = sort=="new"
                extreme = "'-infinity'::timestamptz" if descending else f"'{oldest_null}'::timestamptz"
                op = "<" if descending != backwards else ">"
                source += f" AND (coalesce(m.sent_at,{extreme}),m.id) {op} (coalesce(%s,{extreme}),%s)"
                params.extend((anchor["sent_at"],cursor))
                offset = 0
                if backwards:
                    page_order = page_order.replace("DESC","ASC") if descending else page_order.replace("ASC","DESC")
        selected = "SELECT m.chat,m.id"+source+" ORDER BY "+page_order+" LIMIT %s OFFSET %s"
        rows = g.db.execute("WITH page_keys AS MATERIALIZED ("+selected+") "+"""SELECT m.id,m.sent_at,m.kind,m.author,m.body,m.file_status,
            coalesce(p.name,m.metadata->>'sender') name,
            coalesce((SELECT CASE
                WHEN d.version=s.version THEN CASE WHEN c.summary IS NOT NULL THEN '분석 완료' ELSE '분석할 내용 없음' END
                WHEN EXISTS (SELECT 1 FROM short_analysis_text x WHERE (x.chat,x.id)=(s.chat,s.id)) THEN '개별 분석 생략 · 짧은 본문'
                WHEN coalesce(s.body,'')='' AND s.file_status IS DISTINCT FROM 'ready' THEN '분석할 내용 없음'
                WHEN m.analysis_queue='review' THEN '검토 필요'
                WHEN m.analysis_queue='requested' THEN '처리 요청됨'
                WHEN m.analysis_queue='held' THEN '분석 대상 · 보류'
                ELSE '분석 대상 · 정기 처리 대기' END
                FROM ai_source s LEFT JOIN daily_result d USING(chat,id)
                LEFT JOIN classification c USING(chat,id) WHERE (s.chat,s.id)=(m.chat,m.id)),
                CASE WHEN m.bot_source THEN '대상 제외 · 봇 설정' ELSE '대상 제외 · 동의 범위 밖' END) analysis_status,
            ARRAY(SELECT filename FROM attachment a WHERE (a.chat,a.id)=(m.chat,m.id) ORDER BY filename) files"""
            +" FROM page_keys k JOIN message m USING(chat,id) LEFT JOIN member_profile p ON p.id=m.author ORDER BY "+order[sort],
            [*params,size,offset]).fetchall()
        # Jump to each distinct indexed value. The archive has one connected chat.
        authors = g.db.execute("""WITH RECURSIVE authors(author) AS (
            SELECT min(author) FROM message WHERE NOT deleted
            UNION ALL SELECT (SELECT min(m.author) FROM message m WHERE NOT deleted AND m.author>a.author)
            FROM authors a WHERE a.author IS NOT NULL)
            SELECT a.author,coalesce(p.name,(SELECT m.metadata->>'sender' FROM message m
                WHERE NOT m.deleted AND m.author=a.author AND m.metadata->>'sender' IS NOT NULL
                ORDER BY m.id DESC LIMIT 1)) name
            FROM authors a LEFT JOIN member_profile p ON p.id=a.author
            WHERE a.author IS NOT NULL ORDER BY name,a.author""").fetchall()
        kinds = g.db.execute("""WITH RECURSIVE kinds(kind) AS (
            SELECT min(kind) FROM message WHERE NOT deleted
            UNION ALL SELECT (SELECT min(m.kind) FROM message m WHERE NOT deleted AND m.kind>k.kind)
            FROM kinds k WHERE k.kind IS NOT NULL)
            SELECT kind FROM kinds WHERE kind IS NOT NULL ORDER BY kind""").fetchall()
        for row in rows:
            if row["sent_at"]:
                minute = row["sent_at"].replace(tzinfo=None,second=0,microsecond=0)
                row["around_start"] = (minute-timedelta(minutes=30)).isoformat(timespec="minutes")
                row["around_end"] = (minute+timedelta(minutes=30)).isoformat(timespec="minutes")
        return render_template("timeline.html",rows=rows,authors=authors,kinds=kinds,page=page,pages=pages,
                               size=size,sort=sort,count=count,more=page<pages,filters=filters,next_filters=(dict(filters,after=rows[-1]["id"]) if rows and sort in ("new","old") else filters),
                               prev_filters=(dict(filters,before=rows[0]["id"]) if rows and sort in ("new","old") else filters))

    @app.post("/archive/delete")
    @authenticated
    def delete_sources():
        form = request.form
        mode = form.get("mode")
        period = mode in ("period_chats", "period_files")
        files = mode == "period_files"
        g.db.execute("SELECT pg_advisory_xact_lock(897664)")
        admin = bool(g.db.execute("SELECT 1 FROM member WHERE id=%s AND admin",(g.actor,)).fetchone())
        if period and not admin:
            abort(403)
        g.db.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
        if period:
            start,end = date_range(form)
            if not start or not end:
                abort(400,"시작일과 종료일을 모두 선택하세요.")
            source = " FROM message m JOIN connection USING(chat) WHERE NOT m.deleted AND m.sent_at >= %s AND m.sent_at < %s"
            params = [start,end]
        else:
            source,params,_ = timeline_query(request.args)
            if not admin:
                source += " AND m.author=%s"
                params.append(g.actor)
        if mode == "selected":
            ids = form.getlist("mid")
            if not ids or len(ids)>200 or any(not re.fullmatch(r"[0-9]{1,19}",v) or int(v)>=2**63 for v in ids):
                abort(400,"삭제할 채팅을 선택하세요.")
            source += " AND m.id=ANY(%s)"
            params.append([int(v) for v in ids])
        elif not period and mode != "filtered":
            abort(400)
        if files:
            types = form.getlist("ext")
            if not types:
                abort(400,"자료 형식을 하나 이상 선택하세요.")
            source = source.replace(" WHERE ", " JOIN attachment a ON (a.chat,a.id)=(m.chat,m.id) WHERE ",1)
            source += " AND "+FILE_EXTENSION+"=ANY(%s)"
            params.append(types)
        fields = "m.chat,m.id,m.version" + (",a.object_key" if files else "")
        rows = g.db.execute("SELECT "+fields+source+" ORDER BY "+fields,params).fetchall()
        if mode == "selected" and len(rows) != len(set(ids)):
            abort(403,"삭제할 수 없는 채팅이 포함되어 있습니다.")
        back = url_for("admin",section="data",_anchor="data-cleanup") if period else url_for("timeline",**request.args)
        label = "첨부 파일" if files else "채팅"
        digest = hashlib.sha256(str((g.actor,mode,rows)).encode()).hexdigest()
        if form.get("stage") != "delete":
            session["delete_preview"] = digest
            return render_template("delete_confirm.html",count=len(rows),label=label,files=files,
                                   back=back,params=[(k,v) for k,v in form.items(multi=True) if k not in ("stage","csrf")])
        if session.pop("delete_preview",None) != digest:
            abort(409,"삭제 대상이 바뀌었습니다. 대상을 다시 확인하세요.")
        if rows:
            chat = rows[0]["chat"]  # The installation has one active connection.
            ids = sorted({r["id"] for r in rows})
            invalidate_sources(g.db,chat,ids,deleted=not files)
            if files:
                g.db.execute("DELETE FROM attachment WHERE object_key=ANY(%s)",([r["object_key"] for r in rows],))
                g.db.execute("""UPDATE message m SET version=version+1,file_status=CASE WHEN EXISTS(
                    SELECT 1 FROM attachment a WHERE (a.chat,a.id)=(m.chat,m.id)) THEN 'ready' END
                    WHERE chat=%s AND id=ANY(%s)""",(chat,ids))
            else:
                g.db.execute("DELETE FROM attachment WHERE chat=%s AND id=ANY(%s)",(chat,ids))
                g.db.execute("""UPDATE message SET deleted=true,author=NULL,sent_at=NULL,kind=NULL,
                    body=NULL,metadata=NULL,file_status=NULL WHERE chat=%s AND id=ANY(%s)""",(chat,ids))
        session["delete_result"] = f"{label} {len(rows)}건을 삭제했습니다."
        return redirect(back)

    @app.get("/timeline/summaries")
    @authenticated
    def summaries():
        page = listing_page()
        selected = request.args.get("date")
        if selected:
            try:
                selected = date.fromisoformat(selected)
            except ValueError:
                abort(400,"날짜를 확인하세요.")
        rows = g.db.execute("""SELECT m.*,coalesce(t.name,'미분류') topic,c.summary,
            coalesce(to_char(m.sent_at,'YYYY-MM-DD'),'날짜 미상') AS day FROM message m
            LEFT JOIN classification c USING(chat,id) LEFT JOIN topic t ON t.id=c.topic
            WHERE NOT deleted AND (%s::date IS NULL OR m.sent_at::date=%s) ORDER BY m.sent_at DESC NULLS LAST,m.id DESC LIMIT 201 OFFSET %s""",
            (selected,selected,(page - 1) * 200)).fetchall()
        days = [
            (day, list(items)) for day, items in groupby(rows[:200], key=lambda r: r["day"])
        ]
        discussions = g.db.execute(
            "SELECT d.day,t.name,d.summary,ARRAY(SELECT id FROM discussion_source WHERE discussion=d.id ORDER BY id) sources FROM discussion d JOIN topic t ON t.id=d.topic WHERE (%s::date IS NULL OR d.day=%s) ORDER BY d.day DESC,d.id DESC LIMIT 101 OFFSET %s",
            (selected,selected,(page - 1) * 100),
        ).fetchall()
        return render_template(
            "summaries.html", days=days, discussions=discussions[:100], page=page,
            more=len(rows) > 200 or len(discussions) > 100, filters={"date":selected} if selected else {},
        )

    @app.get("/library")
    @authenticated
    def library():
        page = listing_page()
        if request.args.get("date"):
            try:
                date.fromisoformat(request.args["date"])
            except ValueError:
                abort(400,"검색 날짜를 확인하세요.")
        filters = {k: request.args[k] for k in ("q", "kind", "topic", "date", "tag") if request.args.get(k)}
        condition,values = web_search_condition(filters["q"]) if "q" in filters else ("",[])
        search_filter = " AND "+condition if condition else ""
        rows = g.db.execute(
            """WITH page_keys AS MATERIALIZED (SELECT m.chat,m.id,t.name topic FROM message m
            LEFT JOIN classification c USING(chat,id) LEFT JOIN topic t ON t.id=c.topic
            WHERE NOT m.deleted"""+search_filter+"""
            AND (%s='' OR kind=%s) AND (%s='' OR t.name=%s)
            AND (nullif(%s,'')::date IS NULL OR m.sent_at::date=nullif(%s,'')::date)
            AND (%s='' OR %s=ANY(t.tags)) ORDER BY coalesce(m.sent_at,'-infinity'::timestamptz) DESC,m.id DESC LIMIT 101 OFFSET %s)
            SELECT m.*,k.topic,(SELECT string_agg(filename,E'\n' ORDER BY filename) FROM attachment a
                WHERE (a.chat,a.id)=(m.chat,m.id)) filenames FROM page_keys k JOIN message m USING(chat,id)
            ORDER BY coalesce(m.sent_at,'-infinity'::timestamptz) DESC,m.id DESC""",
            (
                *values,
                *(
                    v
                    for key in ("kind", "topic", "date", "tag")
                    for v in [request.args.get(key, "")] * 2
                ),
                (page - 1) * 100,
            ),
        ).fetchall()
        rooms = g.db.execute(
            """SELECT * FROM room WHERE owner=%s OR
            (shared AND EXISTS(SELECT 1 FROM invitation WHERE room=room.id AND member=%s))
            ORDER BY id""",
            (g.actor, g.actor),
        ).fetchall()
        topics = g.db.execute("SELECT id,name,tags FROM topic ORDER BY name,id").fetchall()
        kinds = g.db.execute("SELECT DISTINCT kind FROM message WHERE NOT deleted AND kind IS NOT NULL ORDER BY kind").fetchall()
        return render_template("library.html", rows=rows[:100], rooms=rooms, topics=topics, kinds=kinds,
                               tags=sorted({tag for topic in topics for tag in topic["tags"]}),
                               page=page, more=len(rows) > 100, filters=filters)

    @app.get("/source/<int:mid>")
    @authenticated
    def source(mid):
        row = g.db.execute(
            """SELECT m.*,coalesce(p.name,m.metadata->>'sender') author_name,t.name topic,t.tags,c.summary FROM message m
               LEFT JOIN member_profile p ON p.id=m.author LEFT JOIN classification c ON (m.chat,m.id)=(c.chat,c.id)
               LEFT JOIN topic t ON t.id=c.topic WHERE m.id=%s AND NOT m.deleted""", (mid,)
        ).fetchone()
        if not row:
            abort(404)
        files = g.db.execute(
            """SELECT object_key,filename,left(search_text,8000) AS excerpt,
                      length(search_text)>8000 AS truncated FROM attachment
               WHERE chat=%s AND id=%s ORDER BY filename,object_key""", (row["chat"],mid)
        ).fetchall()
        for file in files:
            file["preview"] = PREVIEW_TYPES.get(file["filename"].rpartition(".")[2].lower()) if "." in file["filename"] else None
        return render_template("source.html", row=row, files=files)

    @app.get("/file/<uuid:key>")
    @authenticated
    def attachment(key):
        row = g.db.execute(
            "SELECT filename FROM attachment JOIN message USING(chat,id) WHERE object_key=%s AND NOT deleted",
            (key,),
        ).fetchone()
        if not row:
            abort(404)
        filename = row["filename"]
        mime = PREVIEW_TYPES.get(filename.rpartition(".")[2].lower()) if "." in filename else None
        inline = request.args.get("preview") == "1" and bool(mime)
        response = send_file(FILES / f"{key}.blob", download_name=filename,
                             as_attachment=not inline, mimetype=mime if inline else None)
        if inline:
            response.headers["Content-Security-Policy"] = "sandbox; default-src 'none'; frame-ancestors 'self'"
        return response

    @app.post("/rooms")
    @authenticated
    def create_room():
        name = request.form["name"].strip()
        if g.personal and request.form.get("shared") == "on":
            abort(403)
        if not name:
            abort(400)
        rid = g.db.execute(
            "INSERT INTO room(owner,name,shared) VALUES(%s,%s,%s) RETURNING id",
            (g.actor, name, request.form.get("shared") == "on"),
        ).fetchone()["id"]
        return redirect(url_for("room", rid=rid))

    @app.route("/rooms/<int:rid>", methods=["GET", "POST"])
    @authenticated
    def room(rid):
        item = room_access(g.db, rid, g.actor)
        if request.method == "POST":
            action = request.form["action"]
            if action in ("ask","post"):
                try:
                    stored_body=privacy.Filter(privacy.read_policy(g.db),"store").text(request.form["body"])
                except privacy.Excluded:
                    abort(400,"민감정보 보호 설정으로 대화방 입력을 제외했습니다.")
            if action == "ask":
                question = stored_body.strip()
                if not 0 < len(question) <= 4000:
                    abort(400)
                # Only user-authored entries in this room can be used as context.
                history = g.db.execute(
                    """SELECT e.body FROM chat_entry e JOIN service_consent c ON c.author=e.author
                       JOIN connection USING(chat) WHERE room=%s AND NOT generated AND c.terms_version=1
                       AND e.created_at>=c.accepted_at ORDER BY e.id DESC LIMIT 6""",
                    (rid,),
                ).fetchall()
                try:
                    response, ids = answer(
                        g.db,
                        question,
                        history=[r["body"][:500] for r in reversed(history)],
                    )
                except Unavailable as error:
                    return render_template("room.html", item=item, entries=room_entries(rid),
                                           members=room_members(item,rid), error=str(error), draft=question), 503
                g.db.execute("SELECT pg_advisory_xact_lock(897663)")
                room_access(g.db, rid, g.actor)
                try:
                    protected_response=privacy.Filter(privacy.read_policy(g.db),"store").text(response)
                except privacy.Excluded:
                    abort(400,"민감정보 보호 설정으로 대화방 답변을 제외했습니다.")
                g.db.execute(
                    "INSERT INTO chat_entry(room,author,body) VALUES (%s,%s,%s)",
                    (rid, g.actor, question),
                )
                entry = g.db.execute(
                    "INSERT INTO chat_entry(room,author,body,generated) VALUES (%s,%s,%s,true) RETURNING id",
                    (rid, g.actor, protected_response),
                ).fetchone()["id"]
                for mid in ids:
                    g.db.execute(
                        "INSERT INTO citation SELECT %s,chat,id,version FROM message WHERE id=%s AND NOT deleted",
                        (entry, mid),
                    )
            elif action == "post":
                g.db.execute(
                    "INSERT INTO chat_entry(room,author,body) VALUES (%s,%s,%s)",
                    (rid, g.actor, stored_body),
                )
            elif item["owner"] != g.actor:
                abort(403)
            elif action == "rename":
                g.db.execute(
                    "UPDATE room SET name=%s WHERE id=%s", (request.form["name"], rid)
                )
            elif item["shared"] and action in ("invite", "remove"):
                if g.personal:
                    abort(403)
                target = request.form.get("member", type=int)
                if not g.db.execute(
                    """SELECT 1 FROM member WHERE id=%s AND id<>%s AND
                       NOT EXISTS (SELECT 1 FROM withdrawn_author JOIN connection USING(chat) WHERE author=member.id)""", (target,g.actor)
                ).fetchone():
                    abort(404)
                if action == "invite":
                    g.db.execute(
                        "INSERT INTO invitation VALUES (%s,%s) ON CONFLICT DO NOTHING",
                        (rid, target),
                    )
                else:
                    g.db.execute(
                        "DELETE FROM invitation WHERE room=%s AND member=%s",
                        (rid, target),
                    )
            else:
                abort(400)
            return redirect(url_for("room", rid=rid))
        return render_template("room.html",item=item,entries=room_entries(rid),members=room_members(item,rid))

    def room_entries(rid):
        return g.db.execute("""SELECT e.author,p.name author_name,e.body,e.generated,
            ARRAY(SELECT c.id FROM citation c WHERE c.entry=e.id) sources FROM chat_entry e
            LEFT JOIN member_profile p ON p.id=e.author WHERE room=%s ORDER BY e.id""",(rid,)).fetchall()

    def room_members(item,rid):
        if not item["shared"] or item["owner"] != g.actor or g.personal:
            return []
        return g.db.execute("""SELECT m.id,p.name, i.member IS NOT NULL AS joined
            FROM member m LEFT JOIN member_profile p USING(id)
            LEFT JOIN invitation i ON i.member=m.id AND i.room=%s
            WHERE m.id<>%s AND NOT EXISTS (SELECT 1 FROM withdrawn_author JOIN connection USING(chat)
            WHERE author=m.id) ORDER BY p.name,m.id""",(rid,g.actor)).fetchall()

    @app.route("/topics", methods=["GET", "POST"])
    @authenticated
    def topics():
        if request.method == "POST":
            if request.form.get("action") == "review_topics":
                if not g.is_admin:
                    abort(403)
                if not g.db.execute("SELECT ready FROM analysis_control").fetchone()["ready"]:
                    abort(400, "요약과 임베딩 연결을 먼저 설정하세요.")
                queued = g.db.execute("""UPDATE topic_review SET requested=true
                    WHERE NOT requested AND finished""")
                if queued.rowcount:
                    g.db.execute("NOTIFY archive_analysis")
            else:
                change_topic(g.db, request.form)
            return redirect(url_for("topics"))
        review = None
        if g.is_admin:
            review = g.db.execute("""SELECT r.*, a.ready,
                (SELECT count(*) FROM ai_source s JOIN daily_result d USING(chat,id,version)
                    JOIN classification c USING(chat,id)
                    WHERE c.topic IS NULL AND NOT c.manual AND c.summary IS NOT NULL
                      AND c.embedding IS NOT NULL) AS unclassified
                FROM topic_review r CROSS JOIN analysis_control a""").fetchone()
        return render_template(
            "topics.html", review=review,
            topics=g.db.execute("SELECT * FROM topic ORDER BY name,id").fetchall(),
        )

    @app.post("/admin/role")
    @authenticated
    def role():
        if request.form["role"] not in ("ADMIN", "MEMBER"):
            abort(400)
        set_admin(
            g.db,
            g.actor,
            request.form.get("user", type=int),
            request.form["role"] == "ADMIN",
        )
        return redirect(url_for("admin",section="members") if g.actor != request.form.get("user",type=int) or request.form["role"] == "ADMIN" else url_for("library"))

    @app.before_request
    def limit_brand_upload():
        if request.endpoint == "update_brand":
            request.max_content_length = BRAND_LIMIT + 64 * 1024

    @app.post("/admin/branding/<any(logo,favicon):kind>")
    @authenticated
    def update_brand(kind):
        if not g.is_admin:
            abort(403)
        action = request.form.get("action")
        if action == "restore":
            g.db.execute("DELETE FROM site_brand WHERE kind=%s", (kind,))
        elif action == "upload":
            png = read_brand(request.files.get("image"), kind)
            g.db.execute("""INSERT INTO site_brand(kind,png,revision) VALUES(%s,%s,%s)
                ON CONFLICT(kind) DO UPDATE SET png=excluded.png,revision=excluded.revision""",
                (kind,png,hashlib.sha256(png).hexdigest()))
        else:
            abort(400)
        return redirect(url_for("admin",section="brand"))

    @app.after_request
    def prevent_cache(response):
        response.headers["Cache-Control"] = "public, no-cache" if request.endpoint == "brand_image" else "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
