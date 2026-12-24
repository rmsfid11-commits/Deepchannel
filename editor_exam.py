"""Opt-in graduation run. Ordinary jobs never enter this context."""
from contextvars import ContextVar
from contextlib import contextmanager
from pathlib import Path
import hashlib,json,os,uuid
from psycopg.types.json import Jsonb

LIMIT=3_000_000
WARN=2_000_000
active=ContextVar("graduation", default=None)

class Hold(Exception):
    pass

def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS editor_exams(
      job bigint PRIMARY KEY REFERENCES editor_jobs(id), frozen jsonb NOT NULL,
      spent bigint NOT NULL DEFAULT 0, reserved bigint NOT NULL DEFAULT 0,
      request_id text, decisions jsonb NOT NULL DEFAULT '{}', unsafe boolean NOT NULL DEFAULT false)""")

def fingerprint():
    root=Path(__file__).parent
    h=hashlib.sha256()
    for filename in ('editor_engine.py','editorial_flow.py','editor_memory.py','editor_fulltext.py','editor_queue.py','editor_exam.py'):
        h.update((root/filename).read_bytes())
    for name in ('EDITOR_WRITER_MODEL','EDITOR_REVIEW_MODEL','ANTHROPIC_REVIEW_MODEL'):
        h.update((name+'='+os.getenv(name,'')).encode())
    return h.hexdigest()

def editions(db):
    return {str(day)+"/"+hashlib.sha256(json.dumps(a,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
            for day,articles in db.execute("SELECT day,articles FROM lifeos_editions")
            for a in articles if isinstance(a,dict)}

def start(db,engine):
    if not all(os.getenv(k) for k in ('OPENAI_API_KEY','ANTHROPIC_API_KEY')):
        raise ValueError("모델 설정이 필요합니다.")
    engine.init(db)
    engine.editor_memory.init(db)
    pools={cat:engine.editor_memory.retrieve(db,cat,limit=80) for cat,_ in engine.TOPICS}
    frozen=dict(signature=fingerprint(),pools=pools,editions=sorted(editions(db)),
                writer=engine.WRITER_MODEL,judge=os.getenv('ANTHROPIC_REVIEW_MODEL','claude-sonnet-5-5'))
    jid=db.execute("INSERT INTO editor_jobs(total) VALUES(20) RETURNING id").fetchone()[0]
    db.execute("INSERT INTO editor_exams(job,frozen) VALUES(%s,%s)",(jid,Jsonb(frozen)))
    # Persist the complete plan before the first paid call.
    for slot in range(1,21):
        engine.allocate_topic(db,jid,slot,balanced=True)
    return jid

@contextmanager
def scope(connect,jid,frozen):
    if not frozen:
        yield
        return
    if not all(os.getenv(k) for k in ("OPENAI_API_KEY","ANTHROPIC_API_KEY")):
        raise Hold("모델 설정 누락")
    if frozen["signature"]!=fingerprint():
        raise Hold("코드 또는 모델 변경")
    token=active.set((connect,jid,frozen))
    try:yield
    finally:active.reset(token)

def estimate(payload):
    # Over-reserve one token per serialized byte plus framing/schema margin and full response.
    if not payload.get("max_tokens") or not payload.get("messages"):raise Hold("입력 상한 미확인")
    return max(len(json.dumps(payload).encode()),len(json.dumps(payload,ensure_ascii=False).encode()))+16_384+payload["max_tokens"]

def reserve(request):
    ctx=active.get()
    if not ctx:return
    connect,jid,_=ctx
    ceiling=estimate(json.loads(request.data))
    rid=uuid.uuid4().hex
    with connect() as db:
        state=db.execute("SELECT state FROM editor_jobs WHERE id=%s FOR UPDATE",(jid,)).fetchone()
        if not state or state[0]!="running":raise Hold("작업 중단")
        row=db.execute("""UPDATE editor_exams SET reserved=%s, request_id=%s
             WHERE job=%s AND reserved=0 AND request_id IS NULL AND NOT unsafe
             AND spent+%s<=%s RETURNING job""",(ceiling,rid,jid,ceiling,LIMIT)).fetchone()
        if not row:raise Hold("예산 한도 또는 미확인 호출")
    return rid

def settle(rid,usage,anthropic=False):
    if not rid:return
    connect,jid,_=active.get()
    keys=("input_tokens","output_tokens","cache_creation_input_tokens","cache_read_input_tokens") if anthropic else ("prompt_tokens","completion_tokens")
    if not isinstance(usage,dict) or any(k not in usage for k in keys[:2]) or any(
            type(usage.get(k,0)) is not int or usage.get(k,0)<0 for k in keys):
        raise Hold("응답 사용량 미확인")
    charge=sum(usage.get(k,0) for k in keys)
    if not anthropic:charge=max(charge,usage.get("total_tokens",0))
    if charge<=0:raise Hold("사용량 누락")
    with connect() as db:
        row=db.execute("""UPDATE editor_exams SET spent=spent+%s,
            unsafe=unsafe OR reserved<%s, reserved=0,request_id=NULL
            WHERE job=%s AND request_id=%s RETURNING unsafe""",(charge,charge,jid,rid)).fetchone()
    if not row or row[0]:raise Hold("예약 금액 대조 필요")

def release_error(rid):
    """Clear only the matching reservation after a returned provider error."""
    connect,jid,_=active.get()
    with connect() as db:
        row=db.execute("""UPDATE editor_exams SET reserved=0,request_id=NULL
            WHERE job=%s AND request_id=%s AND reserved>0 RETURNING job""",(jid,rid)).fetchone()
        if not row:raise Hold("오류 응답 예약 대조 필요")

def error_policy(status,detail):
    fields=" ".join(str(detail.get(k) or "") for k in ("type","code","message")).lower()
    if any(word in fields for word in ("insufficient_quota","credit_balance","credit balance","spend_limit",
           "usage_limit","billing","insufficient funds","spend limit","usage limit","current quota")):
        return False,"잔액·사용 한도 확인"
    if status==429 and "quota" in fields:return False,"사용 한도 확인"
    if status==429:return True,"속도 제한"
    if 500<=status<600:return True,"공급자 일시 오류"
    if status in (401,403):return False,"인증·권한 확인"
    return False,"요청 설정 확인"

def retry_delay(headers,index):
    from email.utils import parsedate_to_datetime
    import time
    raw=(headers or {}).get("Retry-After")
    delay=2**(index+1)
    if raw:
        try:delay=max(delay,float(raw))
        except (TypeError,ValueError):
            try:delay=max(delay,parsedate_to_datetime(raw).timestamp()-time.time())
            except (TypeError,ValueError,OverflowError):pass
    return delay

def provider_json(request,timeout,anthropic=False):
    import time,urllib.request,urllib.error
    from http.client import IncompleteRead
    if not active.get():
        with urllib.request.urlopen(request,timeout=timeout) as response:return json.load(response)
    for attempt in range(3):
        rid=reserve(request)
        try:
            with urllib.request.urlopen(request,timeout=timeout) as response:obj=json.load(response)
        except urllib.error.HTTPError as exc:
            status=exc.code
            headers=exc.headers
            try:
                raw=exc.read(65536)
            finally:exc.close()
            try:body=json.loads(raw)
            except (UnicodeError,ValueError):body={}
            if not isinstance(body,dict):body={}
            detail=body.get("error",{})
            if not isinstance(detail,dict):detail={"message":str(detail)}
            usage=body.get("usage",detail.get("usage"))
            if usage is not None:
                settle(rid,usage,anthropic)
                raise Hold(f"HTTP {status} · 사용량 정산 완료, 재시도 전 확인 필요") from None
            release_error(rid)
            retry,reason=error_policy(status,detail)
            if not retry:raise Hold(f"HTTP {status} · {reason}") from None
            if attempt>=2:raise Hold(f"HTTP {status} · {reason} · 재시도 2회 소진") from None
            delay=retry_delay(headers,attempt)
            if delay>60:raise Hold(f"HTTP {status} · 공급자 대기 요청 60초 초과") from None
            time.sleep(delay)
            continue
        except (OSError,IncompleteRead,ValueError) as exc:
            raise Hold("응답 미확인 · 예약 유지 · "+type(exc).__name__) from None
        if not isinstance(obj,dict):raise Hold("응답 형식 미확인 · 예약 유지")
        settle(rid,obj.get("usage"),anthropic)
        return obj

def complete(db,result):
    ctx=active.get()
    if not ctx:return
    _,jid,_=ctx
    if result.get("published"):raise Hold("공개 발행 감지")
    row=db.execute("""UPDATE editor_jobs SET completed=completed+1, passed=passed+%s,
        attempts=0,error=NULL,state=CASE WHEN completed+failed+1>=total THEN 'finished' ELSE 'running' END,
        updated=now() WHERE id=%s AND state='running' AND completed+failed+1=%s RETURNING id""",
        (int(result["passed"]),jid,result["slot_no"])).fetchone()
    if not row:raise Hold("요청 중복 또는 중지")

def checklist(engine,result):
    v=result["review"]
    lines=engine.sentence_index(result["article"])
    lookup=engine.passage_map(result["sources"])
    items=[]
    for c in v["claims"]:
        if c["type"]!="EVIDENCE":continue
        p=lookup.get((c["source"],c["passage_id"]))
        line=lines.get(c["sentence_id"])
        if not p or not line or p["text"]!=c["quote"] or line[3]!=c["article_text"]:
            raise Hold("근거 연결 불일치")
        items.append(dict(text=line[3],claim=c["claim"],quote=p["text"],url=c["source"],
                    section=p["section"],pid=c["passage_id"],sentence=c["sentence_id"]))
    if not 2<=len(items)<=3:raise Hold("핵심 주장 수 확인 필요")
    return items

def overview(db,engine,jid=None,lock=False):
    sql="""SELECT j.id,j.state,j.completed,j.failed,j.passed,j.error,e.spent,e.reserved,
            e.decisions,e.unsafe,e.frozen->'editions',j.updated FROM editor_jobs j JOIN editor_exams e ON e.job=j.id"""
    row=db.execute(sql+(" WHERE j.id=%s" if jid is not None else " ORDER BY j.id DESC LIMIT 1")+
                   (" FOR UPDATE OF e" if lock else ""),(jid,) if jid is not None else ()).fetchone()
    if not row:return None
    job,state,done,failed,passed,error,spent,reserved,decisions,unsafe,baseline,stamp=row
    rows=db.execute("""SELECT id,status,result FROM editorial_cycles
        WHERE result->>'job_id'=%s ORDER BY id""",(str(job),)).fetchall()
    slots=set()
    duplicates=published=found=attempts=reviews=proposed=applied=0
    papers=[]
    pending=bad=0
    tags={}
    live=editions(db)-set(baseline)
    new_articles=[]
    if live:
        for day,articles in db.execute("SELECT day,articles FROM lifeos_editions"):
            for a in articles:
                if isinstance(a,dict) and str(day)+"/"+hashlib.sha256(json.dumps(a,sort_keys=True,ensure_ascii=False).encode()).hexdigest() in live:
                    new_articles.append(a)
    for cid,status,r in rows:
        if r.get("search_started"):
            attempts+=1
            found+=int(bool(r.get("fulltext_count")))
        a=r.get("article") or {}
        if r.get("published") or (a and any(a.get("body") and a["body"]==x.get("body") or
                (a.get("title"),a.get("source"))==(x.get("title"),x.get("source")) for x in new_articles)):
            published+=1
        if status!="completed":continue
        slot=r.get("slot_no")
        if slot in slots or slot not in range(1,21):duplicates+=1
        slots.add(slot)
        reviews+=len(r.get("review_history",[]))
        proposed+=len(r.get("gpt_review",{}).get("corrections",[]))
        applied+=len(r.get("precheck",{}).get("applied",[]))
        for i in r.get("review",{}).get("issues",[]):
            if i.get("severity")!="editorial":
                k=i.get("error_type","기타·불명")
                tags[k]=tags.get(k,0)+1
        if not r.get("passed"):continue
        try:items=checklist(engine,r)
        except (Hold,KeyError,TypeError):
            bad+=1
            continue
        for i,item in enumerate(items):
            key=f"{cid}/{i}"
            value=decisions.get(key,"pending")
            item.update(key=key,value=value)
            pending+=int(value=="pending")
            bad+=int(value=="reject")
        papers.append(dict(cid=cid,title=a["title"],items=items))
    categories=db.execute("SELECT count(distinct category) FROM editor_slots WHERE job=%s AND NOT extra",(job,)).fetchone()[0]
    finished=state=="finished" and done+failed==20
    consistent=len(slots)==done and len(papers)==passed and attempts>=done and attempts>0
    if bad or duplicates or published:grade="미통과"
    elif unsafe or reserved or not consistent or not finished:grade="판정 보류"
    elif found*5<attempts*4 or passed<8:grade="미통과"
    elif pending:grade="직접 대조 대기"
    else:grade="졸업"
    can_resume=(state=="held" and not (unsafe or published or duplicates or bad)
                and spent+reserved<LIMIT and not (error or "").startswith("예산 한도"))
    return dict(hold=stamp.isoformat() if can_resume else None,assumed=decisions.get("_assumed",0),
        id=job,state=state,done=done,failed=failed,passed=passed,error=error,spent=spent,
        reserved=reserved,warning=spent>=WARN,limit=LIMIT,grade=grade,found=found,attempts=attempts,
        duplicates=duplicates,published=published,pending=pending,bad=bad,papers=papers,tags=tags,
        reviews=reviews,proposed=proposed,applied=applied,categories=categories)

def resume(db,engine,data):
    job=data.get("id")
    if type(job)!=int or data.get("confirm") is not True:
        return None,"관리자 확인이 필요합니다."
    db.execute("SELECT pg_advisory_xact_lock(812741)")
    if not db.execute("SELECT pg_try_advisory_xact_lock(812740)").fetchone()[0]:
        return None,"작업자가 정리 중입니다. 잠시 후 확인하세요."
    if not db.execute("SELECT pg_try_advisory_xact_lock(812736)").fetchone()[0]:
        return None,"다른 연구가 실행 중입니다."
    if db.execute("SELECT 1 FROM editor_jobs WHERE state IN ('queued','running')").fetchone():
        return None,"다른 작업이 진행 중입니다."
    row=db.execute("""SELECT j.state,j.updated,e.frozen,e.spent,e.reserved,e.request_id,e.unsafe
        FROM editor_jobs j JOIN editor_exams e ON e.job=j.id WHERE j.id=%s FOR UPDATE OF j,e""",(job,)).fetchone()
    if not row or row[0]!='held':return None,"보류 중인 시험만 재개할 수 있습니다."
    _,stamp,frozen,spent,reserved,rid,unsafe=row
    if (data.get('hold')!=stamp.isoformat() or data.get('spent')!=spent or data.get('reserved')!=reserved):
        return None,"대조한 예산 또는 보류 시점이 변경됐습니다."
    if unsafe or frozen["signature"]!=fingerprint() or not all(os.getenv(k) for k in ("OPENAI_API_KEY","ANTHROPIC_API_KEY")):
        return None,"시험 버전·안전 상태·모델 설정을 확인하세요."
    report=overview(db,engine,job)
    slot=report["done"]+report["failed"]+1
    if (report["published"] or report["bad"] or report["duplicates"] or not 1<=slot<=20 or
        not db.execute("SELECT 1 FROM editor_slots WHERE job=%s AND slot=%s",(job,slot)).fetchone()):
        return None,"시험 안전 조건 또는 순번을 확인하세요."
    if ((report.get("error") or "").startswith("예산 한도") or
            bool(reserved)!=bool(rid) or spent+reserved>=LIMIT):
        return None,"예약 또는 토큰 한도를 확인하세요."
    if reserved:
        # Unknown usage is charged at the full reservation, once, without claiming an invoice.
        cost=report["assumed"]+reserved
        db.execute("""UPDATE editor_exams SET spent=spent+reserved,reserved=0,request_id=NULL,
            decisions=decisions || %s WHERE job=%s""",
            (Jsonb({"_assumed":cost,"_resume_"+rid:{"tokens":reserved,"slot":slot}}),job))
    db.execute("UPDATE editor_jobs SET state='queued',error=NULL,updated=now() WHERE id=%s",(job,))
    return job,None

def register(app,connect,engine,queue):
    from flask import request,jsonify
    @app.route('/graduation',methods=['GET','POST'])
    def graduation():
        post=request.method=='POST'
        if post and request.headers.get('Origin')!='https://deepchannel.onrender.com':
            return jsonify(error="Origin rejected"),403
        try:
            with connect() as db:
                if not post:
                    if not db.execute("select to_regclass('public.editor_exams')").fetchone()[0]:
                        return jsonify(exam=None)
                    return jsonify(exam=overview(db,engine,request.args.get("id",type=int)))
                data=request.get_json(silent=True) or {}
                if data.get("action")=="start" and data.get("budget")==LIMIT:
                    queue.init(db)
                    init(db)
                    db.execute("SELECT pg_advisory_xact_lock(812741)")
                    if db.execute("SELECT 1 FROM editor_jobs WHERE state IN ('queued','running','held')").fetchone():
                        return jsonify(error="진행 또는 보류 중인 작업이 있습니다."),409
                    if not db.execute("SELECT pg_try_advisory_xact_lock(812736)").fetchone()[0]:
                        return jsonify(error="연구 실행 중입니다."),409
                    last=db.execute("SELECT max(job) FROM editor_exams").fetchone()[0]
                    if data.get("previous")!=last:
                        return jsonify(error="다른 시험이 등록됐습니다. 새로고침하세요."),409
                    return jsonify(id=start(db,engine))
                if data.get("action")=="resume":
                    job,error=resume(db,engine,data)
                    if error:return jsonify(error=error),409
                    return jsonify(id=job)
                if data.get("action")!="check" or type(data.get("id"))!=int or data.get("value") not in ("ok","reject","pending"):
                    return jsonify(error="요청을 확인하세요."),400
                job=data["id"]
                x=overview(db,engine,job,True)
                if not x or x["state"]!="finished":return jsonify(error="시험 종료 후 대조할 수 있습니다."),409
                item=next((i for p in x["papers"] for i in p["items"] if i["key"]==data.get("key")),None)
                if not item or item["value"]=="reject" or item["value"]!=data.get("previous"):
                    return jsonify(error="대조 상태를 새로 확인하세요."),409
                db.execute("UPDATE editor_exams SET decisions=decisions || %s WHERE job=%s",
                           (Jsonb({item["key"]:data["value"]}),job))
                updated=overview(db,engine,job)
                paper=next(p for p in updated["papers"] if any(i["key"]==item["key"] for i in p["items"]))
                gate="approved" if all(i["value"]=="ok" for i in paper["items"]) else "pending"
                changed=db.execute("""UPDATE editorial_cycles SET result=jsonb_set(result,'{lesson_gate}',to_jsonb(%s::text))
                    WHERE id=%s AND result ? 'lesson_gate'""",(gate,paper["cid"]))
                if changed.rowcount and gate=="pending":
                    engine.editor_memory.withdraw(db,paper["cid"])
                return jsonify(exam=updated)
        except ValueError as exc:
            return jsonify(error="설정과 입력값을 확인하세요."),400
        except Exception:
            app.logger.exception("Graduation request failed")
            return jsonify(error="시험 상태를 새로 확인하세요. 자동 재실행하지 않습니다."),503
