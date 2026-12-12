"""Persistent serial worker. PostgreSQL session lock fences worker ownership."""
import time, threading, logging
import editor_engine

def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS editor_jobs (
      id bigserial PRIMARY KEY, state text NOT NULL DEFAULT 'queued',
      total integer NOT NULL, completed integer NOT NULL DEFAULT 0,
      passed integer NOT NULL DEFAULT 0, failed integer NOT NULL DEFAULT 0,
      attempts integer NOT NULL DEFAULT 0, error text,
      created timestamptz DEFAULT now(), updated timestamptz DEFAULT now())""")
    db.execute("ALTER TABLE editor_jobs ADD COLUMN IF NOT EXISTS recovery_test boolean NOT NULL DEFAULT false")

def enqueue(connect,n,recovery_test=False):
    if type(n) is not int or n not in (1,10,50,100):raise ValueError("Invalid count")
    with connect() as db:
        init(db)
        db.execute("SELECT pg_advisory_xact_lock(812741)")
        if db.execute("SELECT 1 FROM editor_jobs WHERE state IN ('queued','running')").fetchone():
            raise ValueError("Job already active")
        return db.execute("INSERT INTO editor_jobs(total,recovery_test) VALUES (%s,%s) RETURNING id",(n,bool(recovery_test))).fetchone()[0]

def status(connect):
    with connect() as db:
        init(db)
        rows=db.execute("SELECT id,state,total,completed,passed,failed,attempts,error,created,updated FROM editor_jobs ORDER BY id DESC LIMIT 10")
        keys=[c.name for c in rows.description]
        jobs=[dict(zip(keys,r)) for r in rows.fetchall()]
        cycles=db.execute("""SELECT id,category,status,created,result FROM editorial_cycles ORDER BY id DESC LIMIT 12""").fetchall() if db.execute("SELECT to_regclass('public.editorial_cycles')").fetchone()[0] else []
        latest=[{"id":cid,"category":cat,"status":state,"created":created.isoformat() if created else None,
                 "stage":(result or {}).get("current_stage"),"stage_seconds":(result or {}).get("stage_seconds",{}),
                 "verification":(result or {}).get("verification_status"),"passed":(result or {}).get("passed"),
                 "article":(result or {}).get("article"),"review":(result or {}).get("review"),
                 "error":(result or {}).get("error")} for cid,cat,state,created,result in cycles]
        for job in jobs:
            job["latest_cycles"]=latest
            if job["state"]=="running" and latest and latest[0]["status"]=="running":
                job["active_cycle"]=latest[0]
                if job["error"]=="Research engine busy; awaiting recovery":
                    job["error"]=None
        return jobs

def stop(connect):
    with connect() as db:
        init(db)
        db.execute("UPDATE editor_jobs SET state='cancelled',updated=now() WHERE state IN ('queued','running')")

def tick(connect):
    with connect() as owner:
        if not owner.execute("SELECT pg_try_advisory_lock(812740)").fetchone()[0]:return False
        owner.commit()
        with connect() as db:
            init(db)
            row=db.execute("SELECT id,total,completed,failed,attempts,recovery_test FROM editor_jobs WHERE state IN ('queued','running') ORDER BY id LIMIT 1 FOR UPDATE").fetchone()
            if not row:return False
            jid,total,done,failed,attempts,recovery_test=row
            db.execute("UPDATE editor_jobs SET state='running',updated=now() WHERE id=%s",(jid,))
        try:
            result=editor_engine.run(connect,False,job_id=jid,inject_failure=recovery_test)
        except Exception as exc:
            if str(exc)=="Engine busy":
                with connect() as db:
                    db.execute("UPDATE editor_jobs SET error='Research engine busy; awaiting recovery',updated=now() WHERE id=%s AND state='running'",(jid,))
                return False
            if isinstance(exc,editor_engine.ClaudePermanentError):
                with connect() as db:
                    db.execute("""UPDATE editor_jobs SET failed=failed+1,attempts=0,error=%s,
                      state=CASE WHEN state='cancelled' THEN state WHEN completed+failed+1>=total THEN 'finished' ELSE 'running' END,
                      updated=now() WHERE id=%s""",(type(exc).__name__,jid))
                return True
            with connect() as db:
                db.execute("""UPDATE editor_jobs SET attempts=CASE WHEN attempts>=2 THEN 0 ELSE attempts+1 END,
                  failed=failed+CASE WHEN attempts>=2 THEN 1 ELSE 0 END,
                  state=CASE WHEN state='cancelled' THEN state WHEN completed+failed+CASE WHEN attempts>=2 THEN 1 ELSE 0 END>=total THEN 'finished' ELSE 'running' END,
                  error=%s,updated=now() WHERE id=%s""",(type(exc).__name__,jid))
            return True
        with connect() as db:
            db.execute("""UPDATE editor_jobs SET completed=completed+1,passed=passed+%s,attempts=0,error=NULL,
              state=CASE WHEN state='cancelled' THEN state WHEN completed+failed+1>=total THEN 'finished' ELSE 'running' END,
              updated=now() WHERE id=%s""",(int(result['passed']),jid))
        if (done+1)%4==0 or done+failed+1>=total:
            try:
                m=editor_engine.editor_memory.semantic_merge(connect,editor_engine.chat)
                for _ in range(m['merged']):
                    editor_engine.editor_memory.review_merge(connect,editor_engine.chat)
            except Exception:
                logging.exception("Queue memory consolidation failed")
        return True

def start(connect):
    def loop():
        # Do not compete with Gunicorn startup and Render port health checks.
        time.sleep(60)
        while True:
            try:
                worked=tick(connect)
            except Exception:
                logging.exception("Queue worker tick failed")
                worked=False
            time.sleep(2 if worked else 10)
    threading.Thread(target=loop,name="editor-queue",daemon=True).start()
