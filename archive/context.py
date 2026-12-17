"""Bounded prior messages for individual analysis. Never reuse generated prose as evidence."""
from archive.lifecycle import LOCK
from archive.privacy import Excluded, Filter, read_policy
from archive.transfer import date_range


def request_reanalysis(db, start, end):
    lower,upper = date_range({"start":start.isoformat(),"end":end.isoformat()})
    db.execute("SELECT pg_advisory_xact_lock(%s)",(LOCK,))
    count = db.execute("""WITH queued AS (
        DELETE FROM daily_result d USING ai_source s, classification c
        WHERE (d.chat,d.id,d.version)=(s.chat,s.id,s.version)
        AND (c.chat,c.id)=(s.chat,s.id) AND c.summary IS NOT NULL
        AND s.sent_at >= %s AND s.sent_at < %s AND (s.body<>'' OR s.file_status='ready')
        AND NOT EXISTS(SELECT 1 FROM short_analysis_text x WHERE (x.chat,x.id)=(s.chat,s.id))
        RETURNING d.chat,d.id)
        UPDATE message m SET analysis_queue='requested' FROM queued q
        WHERE (m.chat,m.id)=(q.chat,q.id)""",(lower,upper)).rowcount
    if count:
        db.execute("NOTIFY archive_analysis")
    return count


PRIOR = """SELECT s.id,s.version,s.author,s.sent_at,s.body,archive_reply_id(s.metadata) AS parent
    FROM ai_source s JOIN message m USING(chat,id)
    JOIN message target ON target.chat=m.chat AND target.id=%(id)s
    WHERE s.chat=%(chat)s AND m.origin_chat=target.origin_chat
    AND m.analysis_queue IN ('daily','requested')
    AND (s.sent_at,s.id)<(target.sent_at,target.id)
    AND (NOT %(context_same_thread)s OR
        coalesce(s.metadata->>'message_thread_id','1')=coalesce(target.metadata->>'message_thread_id','1'))
    AND btrim(s.body)<>''"""


def previous(db, row, options, vector=None, model=None):
    if not options["context_enabled"]:
        return []
    params = {**options,"chat":row["chat"],"id":row["id"],"time":row["sent_at"]}
    guard = Filter(read_policy(db),"ai")
    selected = {}
    remaining = options["context_chars"]
    authors = {row["author"]:1}

    def add(item,reason):
        nonlocal remaining
        if item["id"] in selected or remaining<=0 or len(selected)>=options["context_count"]:
            return
        try:
            text = guard.text(item["body"]).strip()[:min(remaining,800)]
        except Excluded:
            return
        if text:
            remaining -= len(text)
            selected[item["id"]] = {
                "id":item["id"],"version":item["version"],"reason":reason,
                "author":authors.setdefault(item["author"],len(authors)+1),
                "time":item["sent_at"].isoformat(),"text":text,
            }

    parent = db.execute("SELECT archive_reply_id(metadata) AS parent FROM message WHERE chat=%s AND id=%s",
                        (row["chat"],row["id"])).fetchone()
    for _ in range(options["reply_depth"]):
        if not parent or parent["parent"] is None or parent["parent"] in selected:
            break
        parent = db.execute(PRIOR+" AND s.id=%(parent)s",{**params,"parent":parent["parent"]}).fetchone()
        if parent:
            add(parent,"reply")
    recent = db.execute(PRIOR+"""
        AND s.sent_at >= %(time)s::timestamptz-make_interval(mins=>%(context_minutes)s)
        ORDER BY s.sent_at DESC,s.id DESC LIMIT 60""",params).fetchall()
    # Keep the immediate exchange, then prefer continuations by this speaker.
    def priority(item):
        continuation = item["author"]==row["author"] and (row["sent_at"]-item["sent_at"]).total_seconds()<=600
        return not continuation

    for item in recent[:3]+sorted(recent[3:],key=priority):
        add(item,"recent")
    if options["context_similar"] and vector and remaining and len(selected)<options["context_count"]:
        for item in db.execute(PRIOR+"""
            AND s.id IN (SELECT c.id FROM classification c WHERE c.chat=%(chat)s
                AND c.model=%(model)s AND NOT (c.id=ANY(%(seen)s))
                AND CASE WHEN vector_dims(c.embedding)=vector_dims(%(vector)s::vector)
                    THEN c.embedding <=> %(vector)s::vector END < 0.3)
            ORDER BY (SELECT c.embedding <=> %(vector)s::vector FROM classification c
                WHERE (c.chat,c.id)=(s.chat,s.id)),s.id LIMIT 3""",
                {**params,"model":model,"vector":vector,"seen":list(selected)}):
            add(item,"similar")
    return list(selected.values())


def current(db,row,items):
    expected = {item["id"]:item["version"] for item in [row,*items]}
    return expected == {r["id"]:r["version"] for r in db.execute(
        "SELECT id,version FROM ai_source WHERE chat=%s AND id=ANY(%s)",(row["chat"],list(expected)))}


def save_context(db,row,items):
    db.execute("DELETE FROM analysis_context WHERE chat=%s AND id=%s",(row["chat"],row["id"]))
    if items:
        with db.cursor() as cur:
            cur.executemany("INSERT INTO analysis_context VALUES(%s,%s,%s,%s)",
                [(row["chat"],row["id"],item["id"],item["version"]) for item in items])


def index_text(text,summary):
    return summary[:1200]+"\n"+text if summary else text
