"""Administrator transfer of shared source records in a versioned, uncompressed ZIP."""
import json
import os
from contextlib import ExitStack
from datetime import date, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryFile
from zipfile import BadZipFile, ZIP_STORED, ZipFile
from zoneinfo import ZoneInfo

from archive.privacy import Excluded, Filter, read_policy
from werkzeug.exceptions import BadRequest

from archive.lifecycle import FILES, LOCK, apply


def date_range(form):
    tz = ZoneInfo(os.getenv("TZ", "UTC"))
    try:
        first = date.fromisoformat(form["start"]) if form.get("start") else None
        last = date.fromisoformat(form["end"]) if form.get("end") else None
        if first and last and first > last:
            raise ValueError
        start = datetime.combine(first, time.min, tz) if first else None
        end = datetime.combine(last + timedelta(days=1), time.min, tz) if last else None
    except (ValueError, OverflowError):
        raise BadRequest("날짜 범위를 확인하세요.") from None
    return start, end


def source_chat(db):
    row = db.execute("SELECT chat FROM connection").fetchone()
    if not row:
        raise BadRequest("연결된 그룹이 없습니다.")
    return row["chat"]


def transfer_start(db, start):
    cutoff = db.execute(
        "SELECT now() - make_interval(days=>days) AS cutoff FROM retention FOR SHARE"
    ).fetchone()["cutoff"]
    if cutoff is None:
        return start
    return max(start, cutoff) if start else cutoff


def export_zip(db, start, end, include_files, root=FILES):
    db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
    chat = source_chat(db)
    start = transfer_start(db, start)
    stream = TemporaryFile()
    try:
        with ZipFile(stream, "w") as output:
            records = []
            for row in db.execute(
                """SELECT origin_chat,id,version,author,sent_at,kind,body,metadata,file_status,desktop FROM message
                   WHERE chat=%s AND NOT deleted AND (%s::timestamptz IS NULL OR sent_at >= %s)
                   AND (%s::timestamptz IS NULL OR sent_at < %s) ORDER BY id""",
                (chat, start, start, end, end),
            ):
                row["sent_at"] = row["sent_at"].isoformat() if row["sent_at"] else None
                row["files"] = []
                if row["desktop"]:
                    row["origins"] = [r["fingerprint"] for r in db.execute(
                        "SELECT fingerprint FROM desktop_origin WHERE chat=%s AND id=%s",(chat,row["id"]))]
                if include_files:
                    for item in db.execute("SELECT object_key,filename,digest FROM attachment WHERE chat=%s AND id=%s",
                                           (chat, row["id"])):
                        name = f"files/{item['object_key']}.blob"
                        output.write(root / f"{item['object_key']}.blob", name)
                        row["files"].append({"path":name, "name":item["filename"], "sha256":item["digest"]})
                records.append(row)
            output.writestr("archive.json", json.dumps({"format":"hkarchive-source-v1","chat":chat,"messages":records},
                                                       ensure_ascii=False).encode())
        stream.seek(0)
        return stream
    except BaseException:
        stream.close()
        raise


def import_zip(db, stream, start, end, include_files, root=FILES):
    added = skipped = 0
    chat = source_chat(db)
    db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
    start = transfer_start(db, start)
    try:
        with ZipFile(stream) as archive:
            entries = archive.infolist()
            if len({i.filename for i in entries}) != len(entries) or any(i.compress_type != ZIP_STORED for i in entries):
                raise ValueError
            manifest = json.loads(archive.read("archive.json"))
            known={r["chat"] for r in db.execute("SELECT chat FROM telegram_group_history")} | {chat}
            same_archive=manifest["chat"] in known
            if manifest["format"] != "hkarchive-source-v1" or not same_archive or not isinstance(manifest["messages"], list):
                raise ValueError
            for row in manifest["messages"]:
                row.setdefault("origin_chat",manifest["chat"])
                if row["origin_chat"] not in known:
                    raise ValueError
                ts = datetime.fromisoformat(row["sent_at"]) if row["sent_at"] else None
                if ts and not ts.tzinfo:
                    raise ValueError
                if (start and (not ts or ts < start)) or (end and (not ts or ts >= end)):
                    skipped += 1
                    continue
                if add_record(db, archive, chat, row, ts, include_files, root):
                    added += 1
                else:
                    skipped += 1
    except (BadZipFile, KeyError, ValueError, TypeError, OverflowError, AttributeError, RuntimeError):
        raise BadRequest("이 그룹에서 내보낸 원본 ZIP 파일과 첨부 무결성을 확인하세요.") from None
    return added, skipped


def add_record(db, archive, chat, row, ts, include_files, root):
    mid, author, version = (row[k] for k in ("id","author","version"))
    desktop = row.get("desktop") is True
    if desktop and author is None:
        return False
    if any(type(n) is not int or not 0 < n < 2**63 for n in (mid, author, version)):
        raise ValueError
    if not isinstance(row["body"], str) or not isinstance(row["kind"], str) or not isinstance(row["files"], list):
        raise ValueError
    table = "collection_consent" if row["kind"] == "text" else "attachment_consent"
    if not db.execute(f"SELECT 1 FROM {table} WHERE chat=%s AND author=%s AND command_id<%s "
                      "AND (command_id>0 OR EXISTS (SELECT 1 FROM service_consent WHERE chat=%s AND author=%s "
                      "AND terms_version=1 AND accepted_at<=%s))",
                      (chat,author,mid,chat,author,ts)).fetchone():
        return False
    files = row["files"] if include_files else []
    guard = Filter(read_policy(db),"store")
    if guard.rules:
        try:
            for item in files:
                guard.text(item["name"])
        except Excluded:
            return False
        files = []
    origins = row.get("origins",[]) if desktop else []
    if desktop:
        if not origins or any(not isinstance(s,str) or len(s)!=64 for s in origins):
            raise ValueError
        mapped = db.execute("SELECT id FROM desktop_origin WHERE chat=%s AND fingerprint=ANY(%s) LIMIT 1",
                            (chat,origins)).fetchone()
        if mapped:
            mid = mapped["id"]
        elif mid >= 2**62:
            mid = db.execute("SELECT nextval('desktop_message_id') id").fetchone()["id"]
    existing = db.execute(
        """SELECT author,version,sent_at,kind,body,metadata,file_status,deleted,
                  EXISTS (SELECT 1 FROM attachment a WHERE a.chat=m.chat AND a.id=m.id) AS has_files
           FROM message m WHERE chat=%s AND id=%s""", (chat, mid),
    ).fetchone()
    if existing:
        if (not files or existing["deleted"] or existing["has_files"]
                or existing["file_status"] != "unavailable" or existing["sent_at"] != ts
                or any(existing[k] != row[k] for k in ("author", "version", "kind", "body", "metadata"))):
            return False
        # Filling missing bytes changes the input to summaries and embeddings.
        # Use the normal update path to invalidate any derived records.
        version += 1
    if files and row["kind"] == "text":
        raise ValueError
    with ExitStack() as opened:
        attachments = []
        for item in files:
            path, name = item["path"], item["name"]
            if not path.startswith("files/") or len(Path(path).parts) != 2 or Path(name).name != name or not name:
                raise ValueError
            attachments.append((name, opened.enter_context(archive.open(path))))
        if not apply(db,chat,mid,version,author=author,sent_at=ts,kind=row["kind"],
                     body=row["body"],metadata=row["metadata"],files=attachments,root=root,privacy=guard):
            return False
    digests = sorted((r["filename"], r["digest"]) for r in db.execute(
        "SELECT filename,digest FROM attachment WHERE chat=%s AND id=%s", (chat,mid)))
    if digests != sorted((f["name"], f["sha256"]) for f in files):
        raise ValueError
    status = None if guard.rules else "ready" if files else ("unavailable" if row["file_status"] or row["files"] else None)
    db.execute("UPDATE message SET file_status=%s,desktop=%s,origin_chat=%s WHERE chat=%s AND id=%s",
               (status,desktop,row.get("origin_chat",chat),chat,mid))
    for fingerprint in origins:
        db.execute("INSERT INTO desktop_origin VALUES(%s,%s,%s) ON CONFLICT DO NOTHING",(chat,fingerprint,mid))
    return True
