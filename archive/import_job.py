"""Stage a confirmed large Telegram Desktop import for the maintenance worker."""
import os
import shutil
from tempfile import NamedTemporaryFile
from uuid import uuid4

from psycopg import DataError, IntegrityError
from psycopg.types.json import Jsonb
from werkzeug.exceptions import BadRequest, Conflict

from archive.local_pii import DetectorUnavailable
from archive.db import connect
from archive.desktop import desktop_import, stage_protected_export
from archive.privacy import Filter, read_policy
from archive.lifecycle import FILES
from archive.transfer import source_chat


STAGE_LOCK = 897672
WORK_LOCK = 897673
BACKGROUND_THRESHOLD = 1000


def enqueue(db, stream, start, end, files, actor, selected, root=FILES):
    db.execute("SELECT pg_advisory_xact_lock(%s)", (STAGE_LOCK,))
    if db.execute("SELECT 1 FROM desktop_import_job WHERE result IS NULL AND error IS NULL").fetchone():
        raise Conflict("이미 가져오기를 진행 중입니다. 자료 관리에서 상태를 확인하세요.")
    job = uuid4()
    # A temporary file and atomic rename keep incomplete uploads away from the worker.
    with NamedTemporaryFile(dir=root, prefix="desktop-stage-", delete=False) as temp:
        try:
            policy=read_policy(db)
            if Filter(policy,"store").rules:
                stage_protected_export(db,stream,temp,policy)
            else:
                shutil.copyfileobj(stream, temp, length=1024**2)
            temp.flush()
            os.fsync(temp.fileno())
        except BaseException:
            os.unlink(temp.name)
            raise
    os.replace(temp.name, root / f"desktop-job-{job}")
    db.execute("DELETE FROM desktop_import_job")
    db.execute("""INSERT INTO desktop_import_job(job_id,chat,actor,generation,start_at,end_at,include_files,selected)
                  SELECT %s,%s,%s,generation,%s,%s,%s,%s FROM installation""",
               (job,source_chat(db),actor,start,end,files,selected))


def process_job(root=FILES):
    with connect() as db:
        # Serialize with installation reset/reconnection, then with other workers.
        db.execute("SELECT pg_advisory_xact_lock_shared(897669)")
        if not db.execute("SELECT pg_try_advisory_xact_lock(%s) ok",(WORK_LOCK,)).fetchone()["ok"]:
            return
        row = db.execute("""SELECT j.*,EXISTS(SELECT 1 FROM member WHERE id=j.actor AND admin)
            AND EXISTS(SELECT 1 FROM installation i JOIN connection c ON c.chat=j.chat
                       WHERE i.generation=j.generation) AS valid FROM desktop_import_job j
            WHERE result IS NULL AND error IS NULL FOR UPDATE""").fetchone()
        if row:
            try:
                with db.transaction():
                    if not row["valid"]:
                        raise BadRequest("연결 또는 관리자 권한이 변경되었습니다.")
                    with (root / f"desktop-job-{row['job_id']}").open("rb") as upload:
                        result = desktop_import(db,upload,row["start_at"],row["end_at"],row["include_files"],save=True,root=root)
                    db.execute("UPDATE desktop_import_job SET result=%s",(Jsonb(result),))
            except (DetectorUnavailable, BadRequest, OSError, ValueError, DataError, IntegrityError) as exc:
                error = str(exc) if isinstance(exc,DetectorUnavailable) else exc.description if isinstance(exc,BadRequest) else "업로드 파일 형식과 NAS 저장 공간을 확인하세요."
                db.execute("UPDATE desktop_import_job SET error=%s",(error,))
    # Do this after commit. A terminated worker can retry the original request.
    with connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(%s)",(STAGE_LOCK,))
        pending = db.execute("SELECT job_id FROM desktop_import_job WHERE result IS NULL AND error IS NULL").fetchone()
        keep = f"desktop-job-{pending['job_id']}" if pending else None
        for pattern in ("desktop-job-*","desktop-stage-*"):
            for path in root.glob(pattern):
                if path.name != keep:
                    path.unlink(missing_ok=True)
