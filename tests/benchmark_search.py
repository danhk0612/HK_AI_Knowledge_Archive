"""Run explicitly against an isolated test database; all generated data is rolled back."""
import contextlib
import json
import math
import re
import time
from html import unescape
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from psycopg import sql

from archive.ai import search_evidence
from archive.db import connect
from archive.web import app


def timed(fn, runs=20):
    samples=[]
    for _ in range(runs):
        start=time.perf_counter()
        result=fn()
        samples.append(1000*(time.perf_counter()-start))
    return result,round(sorted(samples)[math.ceil(.95*runs)-1],1)


def main(db):
    schema="bench_"+uuid4().hex
    db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    db.execute(sql.SQL("SET LOCAL search_path TO {},public").format(sql.Identifier(schema)))
    migrations=sorted(Path("archive/sql").glob("*.sql"))
    for path in migrations:
        if path.name < "037.sql":
            db.execute(path.read_text())
    db.execute("INSERT INTO connection VALUES(true,-7)")
    load="""INSERT INTO message(chat,id,version,author,sent_at,kind,body,deleted)
        SELECT -7,n,1,1+mod(n,40),'2025-01-01'::timestamptz+n*interval '1 second','text',
            CASE WHEN mod(n,10)=0 THEN '현장' ELSE '업무' END || ' 진행 보고서 REF-' || n,false
        FROM generate_series(%s::integer,%s::integer) n"""
    start=time.perf_counter()
    db.execute(load,(1,100000))
    print("100k initial insert seconds",round(time.perf_counter()-start,2),flush=True)
    def write_sample(first):
        _,ms=timed(lambda:db.execute(load,(first,first+2999)),1)
        return ms
    baseline=write_sample(100001)
    db.execute("DELETE FROM message WHERE id>100000")
    before=db.execute("SELECT pg_indexes_size('message') n").fetchone()["n"]
    for path in migrations:
        if path.name >= "037.sql":
            db.execute(path.read_text())
    after=db.execute("SELECT pg_indexes_size('message') n").fetchone()["n"]
    print("message indexes MiB before/after",round(before/2**20,1),round(after/2**20,1),
          "3000 inserts ms before/after",baseline,write_sample(103001),flush=True)
    db.execute("DELETE FROM message WHERE id>100000")
    for table in ("message","connection","attachment"):
        db.execute("ANALYZE "+table)
    with (app.test_client() as client,patch("archive.views.connect",lambda:contextlib.nullcontext(db)),
          patch("archive.views.require_current_member",return_value=True)):
        with client.session_transaction() as session:
            session.update(uid=1,csrf="benchmark")
        def get(path):
            response=client.get(path)
            assert response.status_code==200
            return response.get_data(as_text=True)
        html,first=timed(lambda:get("/timeline"))
        following=unescape(re.search(r'rel="next" href="([^"]+)',html)[1])
        metrics={"first":first,"next":timed(lambda:get(following))[1]}
        for key,path in (("deep","?page=1700"),("common","?q=현장"),("long","?q=진행+보고서+REF-1000"),("rare","?q=REF-99997")):
            metrics[key]=timed(lambda:get("/timeline"+path))[1]
        print("100k timeline route p95 ms (20 reads)",metrics,flush=True)
        assert max(metrics["first"],metrics["next"])<=200, metrics
        assert max(metrics["common"],metrics["long"],metrics["rare"])<=500, metrics

    # Ten lexical IDs, ten page references, ten semantic-only questions.
    db.execute("INSERT INTO service_consent(chat,author,terms_version,accepted_at) SELECT -7,n,1,to_timestamp(0) FROM generate_series(1,40) n")
    db.execute("""INSERT INTO attachment(chat,id,object_key,filename,digest,search_text)
        SELECT -7,n,gen_random_uuid(),'작업.pdf','fixture','[PDF 2쪽]' || chr(10) ||
        repeat('문서 본문 ',600) || '부품코드-' || n || 'Z' FROM generate_series(11,20)n""")
    hits=0
    latencies=[]
    for n in range(1,31):
        vector=[float(i==n) for i in range(31)]
        if n<=10:
            term=f"REF-{n*10000}"
            expected=n*10000
        elif n<=20:
            term=f"부품코드-{n}Z"
            expected=n
        else:
            term="뜻으로 찾기"
            expected=n
            db.execute("INSERT INTO classification(chat,id,model,embedding) VALUES(-7,%s,'fixture',%s::vector)",(n,json.dumps(vector)))
        start=time.perf_counter()
        rows=search_evidence(db,([term.lower()],"all",""),None,None,None,
                             lambda *args:("fixture",{"data":[{"embedding":vector}]}))
        latencies.append(1000*(time.perf_counter()-start))
        hits+=any(r["id"]==expected and (not 11<=n<=20 or term in r["body"]) for r in rows[:8])
    print("AI recall@8",hits,"/30; retrieval p95 ms",round(sorted(latencies)[28],1),flush=True)
    assert hits>=27

    db.execute("CREATE TEMP TABLE bench_vectors(id int PRIMARY KEY,v vector(64)) ON COMMIT DROP")
    db.execute("SELECT setseed(0.42)")
    db.execute("""INSERT INTO bench_vectors SELECT n,ARRAY(SELECT random()::real FROM generate_series(1,64) WHERE n>0)::vector
        FROM generate_series(1,10000)n""")
    db.execute("ANALYZE bench_vectors")
    vectors=[r["v"] for r in db.execute("SELECT v FROM bench_vectors WHERE id<=30 ORDER BY id")]
    def nearest(subset=False):
        condition = "id>30 AND id<1031" if subset else "id>30"
        return [[r["id"] for r in db.execute("SELECT id FROM bench_vectors WHERE "+condition+" ORDER BY v <=> %s::vector LIMIT 10",(v,))] for v in vectors]
    exact,base=timed(nearest,3)
    filtered=nearest(True)
    db.execute("CREATE INDEX bench_hnsw ON bench_vectors USING hnsw(v vector_cosine_ops)")
    db.execute("SET LOCAL hnsw.iterative_scan=strict_order")
    approx,fast=timed(nearest,3)
    recall=sum(len(set(a)&set(b)) for a,b in zip(exact,approx))/300
    narrowed=nearest(True)
    print("filtered (10% eligible) recall@10",sum(len(set(a)&set(b)) for a,b in zip(filtered,narrowed))/300,flush=True)
    print("HNSW 10k x 64d, exact/ANN ms per 30 queries",base,fast,"recall@10",round(recall,3),flush=True)


if __name__=="__main__":
    with connect() as connection:
        try:
            main(connection)
        finally:
            connection.rollback()
