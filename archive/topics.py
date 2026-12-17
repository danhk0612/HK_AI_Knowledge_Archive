from flask import abort


def change_topic(db, form):
    action = form["action"]
    db.execute("SELECT pg_advisory_xact_lock(897663)")
    if action in ("merge", "move", "split"):
        db.execute("DELETE FROM discussion")
    if action in ("create", "split"):
        label = form["name"].strip()
        if not label:
            abort(400)
        dest = db.execute(
            "INSERT INTO topic(name) VALUES (%s) RETURNING id", (label,)
        ).fetchone()["id"]
        if action == "create":
            return
    else:
        dest = form.get("topic", type=int)
        if not db.execute("SELECT id FROM topic WHERE id=%s", (dest,)).fetchone():
            abort(404)
    db.execute("UPDATE topic SET source_chat=NULL,source_id=NULL WHERE id=%s", (dest,))
    db.execute("DELETE FROM topic_source WHERE topic=%s", (dest,))
    if action == "rename":
        name = form["name"].strip()
        if not name:
            abort(400,"주제 이름을 입력하세요.")
        db.execute("UPDATE topic SET name=%s WHERE id=%s", (name, dest))
    elif action == "tags":
        db.execute(
            "UPDATE topic SET tags=%s WHERE id=%s",
            ([t.strip() for t in form["tags"].split(",") if t.strip()], dest),
        )
    elif action == "merge":
        source = form.get("source", type=int)
        if (
            source == dest
            or not db.execute("SELECT id FROM topic WHERE id=%s", (source,)).fetchone()
        ):
            abort(400)
        db.execute(
            "UPDATE classification SET topic=%s,manual=true WHERE topic=%s",
            (dest, source),
        )
        db.execute("DELETE FROM topic WHERE id=%s", (source,))
    elif action in ("split", "move"):
        ids = [int(x) for value in form.getlist("messages") for x in value.split(",") if x.strip().isdigit()]
        if not ids:
            abort(400)
        rows = db.execute(
            """INSERT INTO classification(chat,id,topic,manual)
            SELECT chat,id,%s,true FROM message WHERE NOT deleted AND id=ANY(%s)
            ON CONFLICT(chat,id) DO UPDATE SET topic=excluded.topic,manual=true""",
            (dest, ids),
        )
        if rows.rowcount != len(set(ids)):
            abort(404)
    else:
        abort(400)
