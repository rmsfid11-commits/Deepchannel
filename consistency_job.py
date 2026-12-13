"""Temporary, fixed #39 experiment. No public endpoint or mutation of research records."""
import json,hashlib,logging,os,threading
from psycopg.types.json import Jsonb
import review_consistency as c

APPROVED={'360': 'aa503dd5ca3782ad19fc45734ad0a60a40eb5d26f9faa3829292d50349aa68a4', '364': '441998cb2f5af372b565d9223140d1b338996e1fbe90d2a5dff1add48d0a08a1', '365': '090d07aeed61db45d3a32985cf235c5fd385ddffc6371e84298aa188e209c1ab', '378': '736fea65c9fbb796cf4c1c85963f65d84a2ec1589b8b75a7e686d0d4e6416497', '386': 'f5153fd8e416b16a3e157cb7942a558b0f29a36019878c32e536e48ab4dc1b5e'}
def run(connect,expected):
    with connect() as db:
        db.execute("SET TRANSACTION READ ONLY")
        tasks=c.prepare(db.execute("""SELECT id,category,result FROM editorial_cycles
            WHERE result->>'job_id'='39' AND status='completed' AND id=ANY(%s)""",(list(c.IDS),)))
    original={str(i):t['sha'] for i,t in tasks.items()}
    if expected and original!=expected:raise ValueError("input drift")
    for t in tasks.values():
        data=json.loads(t["wire"])
        assert data["max_tokens"]==8000
        data["max_tokens"]=16000
        t["wire"]=json.dumps(data).encode()
        t["sha"]=hashlib.sha256(t["wire"]).hexdigest()
    hashes={str(i):t['sha'] for i,t in tasks.items()}
    if len(set(hashes.values()))!=5:raise ValueError("input collision")
    with connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS consistency39_v3(
          seq int PRIMARY KEY CHECK(seq between -1 and 14), state text, payload jsonb,
          updated timestamptz default now())""")
        db.execute("INSERT INTO consistency39_v3(seq,state,payload) VALUES (-1,'prepared',%s) ON CONFLICT DO NOTHING",(Jsonb(hashes),))
        if db.execute("SELECT payload FROM consistency39_v3 WHERE seq=-1").fetchone()[0]!=hashes:raise ValueError("input drift")
    if not expected:return
    if not os.getenv("ANTHROPIC_API_KEY"):raise ValueError("approval mismatch")
    for seq,cid in enumerate(c.ORDER):
        with connect() as db:
            if db.execute("SELECT 1 FROM editor_jobs WHERE state in ('queued','running')").fetchone():return
            slot=db.execute("""INSERT INTO consistency39_v3(seq,state,payload) VALUES (%s,'pending',%s)
                         ON CONFLICT DO NOTHING RETURNING seq""",(seq,Jsonb(dict(id=cid,sha=hashes[str(cid)])))).fetchone()
            if not slot:
                state,row=db.execute("SELECT state,payload FROM consistency39_v3 WHERE seq=%s",(seq,)).fetchone()
                if state!='done' or row['id']!=cid or row['sha']!=hashes[str(cid)]:return
                continue
        try:
            row=dict(id=cid,**c.measure(tasks[cid]))
        except Exception as exc:
            with connect() as db:
                db.execute("UPDATE consistency39_v3 SET state='held',payload=payload||%s,updated=now() WHERE seq=%s",
                           (Jsonb(dict(error=type(exc).__name__,code=getattr(exc,'code',None))),seq))
            return
        with connect() as db:
            db.execute("UPDATE consistency39_v3 SET state='done',payload=%s,updated=now() WHERE seq=%s AND state='pending'",(Jsonb(row),seq))

def start(connect):
    if os.getenv("RENDER_SERVICE_ID")!="srv-dcebist9el5s73a5r09g":return
    def job():
        try:run(connect,APPROVED)
        except Exception as e:logging.error("Experiment 39 held: %s",type(e).__name__)
    threading.Thread(target=job,daemon=True,name="consistency39").start()
