import os
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
from psycopg.types.json import Jsonb
from archive.privacy import Excluded, Filter, read_policy

LOCK = 897663
FILES = Path("/files")


def reconcile(db, root=FILES):
    """Run at startup or after commit. Writers share this lock with cleanup."""
    db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
    for path in root.glob("*.blob"):
        if not db.execute(
            "SELECT 1 FROM attachment WHERE object_key::text=%s", (path.stem,)
        ).fetchone():
            path.unlink(missing_ok=True)


def withdraw(db, author):
    db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
    db.execute(
        "INSERT INTO withdrawn_author SELECT chat,%s FROM connection ON CONFLICT DO NOTHING",
        (author,),
    )
    db.execute("DELETE FROM member_profile WHERE id=%s", (author,))
    db.execute("DELETE FROM attachment_consent WHERE author=%s AND chat IN (SELECT chat FROM connection)", (author,))
    db.execute("DELETE FROM collection_consent WHERE author=%s AND chat IN (SELECT chat FROM connection)", (author,))
    db.execute("DELETE FROM service_consent WHERE author=%s AND chat IN (SELECT chat FROM connection)", (author,))
    rows = db.execute(
        "SELECT chat,id,version FROM message JOIN connection USING(chat) WHERE author=%s AND NOT deleted",
        (author,),
    ).fetchall()
    for row in rows:
        apply(db, row["chat"], row["id"], row["version"], deleted=True)


def invalidate_sources(db, chat, ids, deleted):
    originals = ids
    # Context contains raw text only. Never cascade deletion to the dependent messages.
    dependents = db.execute("SELECT DISTINCT id FROM analysis_context WHERE chat=%s AND source_id=ANY(%s)",
                            (chat,ids)).fetchall()
    if dependents:
        ids = list(set(ids).union(r["id"] for r in dependents))
    params = (chat, ids)
    db.execute("DELETE FROM analysis_context WHERE chat=%s AND id=ANY(%s)",params)
    db.execute(
        "DELETE FROM discussion WHERE id IN (SELECT discussion FROM discussion_source WHERE chat=%s AND id=ANY(%s))",
        params,
    )
    db.execute(
        "DELETE FROM chat_entry WHERE id IN (SELECT entry FROM citation WHERE chat=%s AND id=ANY(%s))",
        params,
    )
    db.execute(
        """WITH affected AS (
            SELECT id FROM topic WHERE source_chat=%s AND source_id=ANY(%s)
            UNION SELECT topic FROM topic_source WHERE chat=%s AND id=ANY(%s)
        ), stale AS (
            DELETE FROM daily_result d USING classification c, affected a
            WHERE d.chat=c.chat AND d.id=c.id AND c.topic=a.id
        )
        DELETE FROM topic WHERE id IN (SELECT id FROM affected)""",
        params + params,
    )
    db.execute("DELETE FROM daily_result WHERE chat=%s AND id=ANY(%s)", params)
    if deleted:
        db.execute("DELETE FROM classification WHERE chat=%s AND id=ANY(%s)", (chat,originals))
    if not deleted or dependents:
        db.execute(
            "DELETE FROM classification WHERE chat=%s AND id=ANY(%s) AND NOT manual", params
        )
        db.execute(
            "UPDATE classification SET summary=NULL,embedding=NULL,model=NULL WHERE chat=%s AND id=ANY(%s)",
            params,
        )


def apply(
    db,
    chat,
    message_id,
    version,
    *,
    author=None,
    sent_at=None,
    kind="text",
    body="",
    metadata=None,
    deleted=False,
    bot_source=False,
    files=(),
    root=FILES,
    privacy=None,
):
    """Apply a normalized, ordered source event inside the caller's transaction."""
    db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
    if not db.execute("SELECT 1 FROM connection WHERE chat=%s", (chat,)).fetchone():
        return False
    if not deleted and db.execute(
        "SELECT 1 FROM withdrawn_author WHERE chat=%s AND author=%s", (chat, author)
    ).fetchone():
        return False
    key = (chat, message_id)
    old = db.execute(
        "SELECT version,deleted FROM message WHERE chat=%s AND id=%s", key
    ).fetchone()
    if old and (old["deleted"] or (not deleted and old["version"] >= version)):
        return False
    excluded = False
    if not deleted:
        guard = privacy if privacy is not None else Filter(read_policy(db),"store")
        if guard.rules:
            try:
                body = guard.text(body)
                kind = guard.text(kind)
                metadata = guard.tree(metadata)
                for filename,_ in files:
                    guard.text(filename)
                files = ()
            except Excluded:
                if not old:
                    return False
                deleted = excluded = True
    if deleted and old:
        version = max(version, old["version"])
    if old:
        invalidate_sources(db, chat, [message_id], deleted)
    db.execute("DELETE FROM attachment WHERE chat=%s AND id=%s", key)
    db.execute(
        """INSERT INTO message(chat,id,version,author,sent_at,kind,body,deleted,metadata,bot_source)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(chat,id) DO UPDATE SET
        version=excluded.version,author=excluded.author,sent_at=excluded.sent_at,
        kind=excluded.kind,body=excluded.body,deleted=excluded.deleted,metadata=excluded.metadata,bot_source=excluded.bot_source,file_status=NULL""",
        (
            *key,
            version,
            None if deleted else author,
            None if deleted else sent_at,
            None if deleted else kind,
            None if deleted else body,
            deleted,
            Jsonb(metadata) if metadata is not None and not deleted else None,
            bot_source and not deleted,
        ),
    )
    if not deleted:
        for filename, stream in files:
            object_key = uuid4()
            digest = sha256()
            with (root / f"{object_key}.blob").open("xb") as out:
                while chunk := stream.read(1024 * 1024):
                    out.write(chunk)
                    digest.update(chunk)
                out.flush()
                os.fsync(out.fileno())
            db.execute(
                "INSERT INTO attachment VALUES (%s,%s,%s,%s,%s)",
                (*key, object_key, filename, digest.hexdigest()),
            )
    return not excluded
