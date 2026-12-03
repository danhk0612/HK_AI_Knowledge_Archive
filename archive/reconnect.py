"""Recover only the existing Telegram chat or its Telegram-confirmed successor."""
import requests
from werkzeug.exceptions import BadRequest, Forbidden, ServiceUnavailable

from archive.credentials import unseal
from archive.lifecycle import LOCK

# Real TDLib server IDs fit below 2**52. Desktop-only IDs start at 2**62.
UPGRADED_MESSAGES = 1 << 61


def bot_request(token,method,**params):
    try:
        response=requests.post(f"https://api.telegram.org/bot{token}/{method}",json=params,
                               timeout=(3,8),allow_redirects=False)
        return response.json()
    except (requests.RequestException,ValueError):
        raise ServiceUnavailable("Telegram에 접속할 수 없습니다. 네트워크를 확인한 뒤 다시 시도하세요.") from None


def reconnect(db,actor,*,credentials=None,api=bot_request):
    db.execute("SELECT pg_advisory_xact_lock(897669)")
    state=db.execute("SELECT * FROM installation WHERE complete FOR UPDATE").fetchone()
    if not state or not db.execute("SELECT 1 FROM member WHERE id=%s AND admin",(actor,)).fetchone():
        raise Forbidden()
    if not state["telegram_credentials"]:
        raise BadRequest("마법사에서 연결한 봇 설정이 필요합니다.")
    old=state["selected_chat"]
    saved=unseal(state["telegram_credentials"])
    token=unseal(credentials)["token"] if credentials else saved["token"]
    me=api(token,"getMe").get("result") or {}
    if not me.get("is_bot") or not me.get("id"):
        raise BadRequest("봇 토큰을 확인하거나 새 자격 증명을 입력하세요.")
    chat=old
    if state["chat_mode"]=="group":
        result=api(token,"getChatMember",chat_id=old,user_id=actor)
        successor=(result.get("parameters") or {}).get("migrate_to_chat_id")
        if successor is not None:
            if type(successor) is not int or successor>=-1000000000000 or state["previous_group"] is not None:
                raise BadRequest("Telegram 그룹 전환 정보를 확인할 수 없습니다.")
            chat=successor
            result=api(token,"getChatMember",chat_id=chat,user_id=actor)
        owner=result.get("result") or {}
        if owner.get("user",{}).get("id")!=actor or owner.get("status") not in ("administrator","creator","member"):
            raise Forbidden("연결된 그룹에서 관리자 계정의 가입 상태를 확인하세요.")
        bot=api(token,"getChatMember",chat_id=chat,user_id=me["id"]).get("result") or {}
        if bot.get("user",{}).get("id")!=me["id"] or bot.get("status")!="administrator":
            raise BadRequest("기존 그룹에 봇을 추가하고 관리자로 지정한 뒤 다시 시도하세요.")
    elif not (state["chat_mode"]=="personal" and actor==old==state["installer_id"]):
        raise Forbidden()
    info=api(token,"getChat",chat_id=chat).get("result") or {}
    allowed=("private",) if state["chat_mode"]=="personal" else (("supergroup",) if chat!=old else ("group","supergroup"))
    if info.get("id")!=chat or info.get("type") not in allowed or (chat<0 and (info.get("username") or info.get("active_usernames"))):
        raise BadRequest("기존 비공개 대화와 봇 권한을 확인하세요.")
    db.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
    if chat!=old:
        if db.execute("UPDATE connection SET chat=%s WHERE chat=%s",(chat,old)).rowcount!=1:
            raise BadRequest("저장된 연결과 설치 정보가 일치하지 않습니다.")
        db.execute("UPDATE installation SET previous_group=%s",(old,))
    db.execute("""UPDATE installation SET selected_chat=%s,bot_username=%s,telegram_credentials=coalesce(%s,telegram_credentials),
        receiver_revision=receiver_revision+1,session_revision=session_revision+%s""",
        (chat,me["username"],credentials,int(token.partition(":")[0]!=saved["token"].partition(":")[0])))
    return chat!=old


def upgraded_event(event,chat):
    kind=event["@type"]
    msg=event.get("message") if kind=="updateNewMessage" else event
    if msg.get("chat_id")!=chat:
        return event
    if kind in ("message","updateNewMessage"):
        msg={**msg,"id":msg["id"]+UPGRADED_MESSAGES}
        reply=msg.get("reply_to") or {}
        if reply.get("chat_id")==chat and reply.get("message_id"):
            msg["reply_to"]={**reply,"message_id":reply["message_id"]+UPGRADED_MESSAGES}
        return {**event,"message":msg} if kind=="updateNewMessage" else msg
    if kind=="updateMessageContent":
        return {**event,"message_id":event["message_id"]+UPGRADED_MESSAGES}
    if kind=="updateDeleteMessages":
        return {**event,"message_ids":[mid+UPGRADED_MESSAGES for mid in event["message_ids"]]}
    return event
