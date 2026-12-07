"""Import one connected conversation from Telegram Desktop's JSON export."""
import hashlib
import json
import re
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile, is_zipfile

from werkzeug.exceptions import BadRequest

from archive.credentials import telegram_settings
from archive.local_pii import DetectorUnavailable
from archive.reconnect import message_offset
from archive.lifecycle import FILES, LOCK, apply
from archive.privacy import Excluded, Filter, read_policy
from archive.transfer import source_chat, transfer_start


MAX_JSON_BYTES = 128 * 1024**2
MAX_MEDIA_BYTES = 2 * 1024**3


def matches(db, chat, record):
    peer, kind = record.get("id"), record.get("type")
    if type(peer) is not int or peer <= 0:
        return False
    if chat < 0:
        return ((kind == "private_group" and chat == -peer)
                or (kind == "private_supergroup" and chat == -1000000000000-peer))
    settings = telegram_settings(db)
    return (settings and kind == "bot_chat" and settings["owner"] == chat
            and str(peer) == settings["token"].partition(":")[0]
            and any(row.get("from_id") == f"user{chat}" for row in record["messages"]))


def file_members(stream, stack):
    if not is_zipfile(stream):
        stream.seek(0)
        return stream, None, ""
    archive = stack.enter_context(ZipFile(stream))
    names = archive.namelist()
    manifests = [name for name in names if PurePosixPath(name).name == "result.json"]
    if len(manifests) != 1 or len(set(names)) != len(names):
        raise BadRequest("ZIP에 result.json 한 개와 해당 미디어 폴더를 넣으세요.")
    name = manifests[0]
    return stack.enter_context(archive.open(name)), archive, name[:-len("result.json")]


def body_text(value):
    if isinstance(value, str):
        return value
    return "".join(part if isinstance(part,str) else part["text"] for part in value)


def stage_protected_export(db, stream, output, policy):
    """Write only the selected conversation's protected JSON to the job volume."""
    chat = source_chat(db)
    with ExitStack() as stack:
        manifest, _, _ = file_members(stream,stack)
        raw = manifest.read(MAX_JSON_BYTES+1)
        if len(raw)>MAX_JSON_BYTES:
            raise BadRequest("가져오기 JSON 크기를 확인하세요.")
        data=json.loads(raw)
    records=data["chats"]["list"] if "chats" in data else [data]
    selected=[r for r in records if matches(db,chat,r)]
    if len(selected)!=1:
        raise BadRequest("연결된 대화를 확인하세요.")
    record=selected[0]
    kept=[]
    for row in record["messages"]:
        guard=Filter(policy,"store")
        try:
            clean={k:v for k,v in row.items() if k in ("id","date_unixtime","type","from_id","actor_id",
                "from","actor","media_type","location_information","contact_information","poll","action")}
            clean["text"]=body_text(row.get("text",""))
            path=row.get("photo") or row.get("file")
            if path:
                guard.text(path)
                clean["photo" if row.get("photo") else "file"]="(첨부 제외)"
            kept.append(guard.tree(clean))
        except Excluded:
            # Retain non-content identifiers used to verify a personal export.
            kept.append({k:row[k] for k in ("id","date_unixtime","from_id") if k in row}
                        | {"type":"excluded","text":""})
            continue
    clean_record={"id":record["id"],"type":record["type"],"messages":kept}
    for part in json.JSONEncoder(ensure_ascii=False,separators=(",",":")).iterencode(clean_record):
        output.write(part.encode("utf-8"))


def desktop_import(db, stream, start, end, include_files, *, save=False, root=FILES):
    chat = source_chat(db)
    if save:
        db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
    start = transfer_start(db,start)
    policy = read_policy(db)
    counts = dict(selected=0,added=0,duplicate=0,missing=0,excluded=0,unsupported=0)
    try:
        with ExitStack() as stack:
            manifest, archive, prefix = file_members(stream,stack)
            raw = manifest.read(MAX_JSON_BYTES+1)
            if len(raw) > MAX_JSON_BYTES:
                raise BadRequest(f"JSON이 {MAX_JSON_BYTES // 1024**2} MiB를 초과합니다. Telegram Desktop에서 기간을 나누어 다시 내보내세요.")
            data = json.loads(raw)
            owner = data.get("personal_information",{}).get("user_id")
            if chat > 0 and owner is not None and owner != chat:
                raise BadRequest("연결된 개인 대화의 계정에서 내보낸 파일을 선택하세요.")
            records = data["chats"]["list"] if "chats" in data else [data]
            candidates = [record for record in records if matches(db,chat,record)]
            if len(candidates) != 1:
                raise BadRequest("현재 연결된 대화를 이 파일에서 식별할 수 없습니다.")
            record, = candidates
            try:
                counts["name"] = Filter(policy,"store").text(str(record.get("name") or chat)[:160])
            except Excluded:
                counts["name"] = "대화"
            offset=message_offset(db,chat)
            unknown = db.execute("""SELECT EXISTS(SELECT 1 FROM message WHERE chat=%s AND deleted
                AND deleted_fingerprint IS NULL) uncertain,min(accepted_at) since
                FROM service_consent WHERE chat=%s""",(chat,chat)).fetchone()
            for row in record["messages"]:
                ts = datetime.fromtimestamp(int(row["date_unixtime"]),UTC)
                if (start and ts < start) or (end and ts >= end):
                    counts["excluded"] += 1
                    continue
                rid = row["id"]
                supergroup = record["type"] == "private_supergroup"
                if (type(rid) is not int or not 0 < abs(rid) < 2**31 or (rid < 0 and not supergroup)
                        or row.get("type") not in ("message","service")):
                    counts["unsupported"] += 1
                    continue
                sender = row.get("from_id") or row.get("actor_id") or ""
                author = int(sender[4:]) if re.fullmatch(r"user[0-9]{1,18}",sender) else None
                body = body_text(row.get("text",""))
                original_body = body
                path = row.get("photo") or row.get("file")
                kind = ("photo" if row.get("photo") else row.get("media_type") or "document") if path else "text"
                kind = {"video_file":"video","audio_file":"audio","voice_message":"voice_note",
                        "video_message":"video_note"}.get(kind,kind)
                metadata = {"source":"Telegram Desktop","message_id":rid,"sender":row.get("from") or row.get("actor"),
                            "export":{k:v for k,v in row.items() if k not in ("text","id","date_unixtime")}}
                for field, category in (("location_information","location"),("contact_information","contact"),
                                        ("poll","poll"),("action","service")):
                    if field in row:
                        kind = category
                        metadata[category] = row[field]
                guard = Filter(policy,"store")
                original_kind = kind
                if guard.rules:
                    metadata.pop("export",None)
                    try:
                        body = guard.text(body)
                        kind = guard.text(kind)
                        guard.tree(metadata)
                        if path:
                            guard.text(path)
                    except Excluded:
                        counts["excluded"] += 1
                        continue
                    path = None
                # Negative Desktop IDs belong to pre-upgrade history, outside the current TDLib ID space.
                shared_ids = supergroup and rid > 0
                if shared_ids:
                    mid = (rid << 20) + offset
                key = hashlib.sha256(json.dumps(([chat] if offset else [])+[rid,sender,ts.isoformat()],ensure_ascii=False).encode()).hexdigest()
                counts["selected"] += 1
                available = False
                if path and include_files and archive:
                    part = PurePosixPath(path)
                    if not part.is_absolute() and ".." not in part.parts and "\\" not in path:
                        try:
                            info = archive.getinfo(prefix+path)
                            available = not info.is_dir() and info.file_size <= MAX_MEDIA_BYTES
                        except KeyError:
                            pass
                if include_files and path and not available:
                    counts["missing"] += 1
                if not save:
                    continue
                previous = db.execute("SELECT id FROM desktop_origin WHERE chat=%s AND fingerprint=%s",(chat,key)).fetchone()
                if previous:
                    mid = previous["id"]
                elif not shared_ids:
                    erased = db.execute("""SELECT id FROM message WHERE chat=%s AND origin_chat=chat AND deleted AND
                        deleted_fingerprint IN (source_fingerprint(%s,%s,%s,%s),source_fingerprint(%s,%s,%s,%s)) LIMIT 1""",
                        (chat,author,ts,kind,body,author,ts,kind,original_body)).fetchone()
                    if erased:
                        counts["excluded"] += 1
                        continue
                    live = db.execute("""SELECT id FROM message WHERE chat=%s AND origin_chat=chat AND NOT desktop AND NOT deleted AND author=%s
                        AND sent_at=%s AND body IN (%s,%s) AND kind=%s LIMIT 2""",
                        (chat,author,ts,body,original_body,kind)).fetchall()
                    if len(live)>1:
                        counts["unsupported"] += 1
                        continue
                    if not live and unknown["uncertain"] and (not unknown["since"] or ts>=unknown["since"]):
                        counts["uncertain"] = counts.get("uncertain",0)+1
                        continue
                    mid = live[0]["id"] if live else db.execute("SELECT nextval('desktop_message_id') id").fetchone()["id"]
                old = db.execute("SELECT deleted,desktop,file_status,version,body,kind FROM message WHERE chat=%s AND id=%s",
                                 (chat,mid)).fetchone()
                fill = (old and old["desktop"] and not old["deleted"] and available and old["file_status"]=="unavailable"
                        and old["kind"]==kind and old["body"]==body)
                if old and not fill:
                    db.execute("INSERT INTO desktop_origin VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",(chat,key,mid))
                    counts["duplicate"] += 1
                    continue
                with ExitStack() as opened:
                    files = [(PurePosixPath(path).name,opened.enter_context(archive.open(info)))] if available else []
                    # The protected body is also used for duplicate detection above.
                    accepted = apply(db,chat,mid,old["version"]+1 if fill else int(ts.timestamp()),author=author,
                                     sent_at=ts,kind=original_kind,body=original_body,metadata=metadata,files=files,root=root,privacy=guard)
                if accepted:
                    status = "ready" if available else "unavailable" if path else None
                    db.execute("UPDATE message SET desktop=true,file_status=%s WHERE chat=%s AND id=%s",(status,chat,mid))
                    db.execute("INSERT INTO desktop_origin VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",(chat,key,mid))
                    counts["added"] += 1
                else:
                    counts["excluded"] += 1
    except DetectorUnavailable:
        raise
    except (ValueError,TypeError,KeyError,AttributeError,BadZipFile,OverflowError,RuntimeError):
        raise BadRequest("Telegram Desktop에서 JSON 형식으로 다시 내보내세요. 미디어는 JSON과 함께 ZIP으로 압축하세요.") from None
    return counts
