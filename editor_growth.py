import os, random
from flask import request,jsonify
from psycopg.types.json import Jsonb
import editor_engine as engine

HISTORY="""select id,result->'review'->'scores', result->'passed',
result->'quality_metrics', array(select (h->'sentence_audit') || jsonb_build_object('round',(h->>'round')::int+1) from
jsonb_array_elements(result->'review_history') h where h ? 'sentence_audit' and (h->>'round')::int>0)
from editorial_cycles where status='completed' and result ? 'review_model'
and jsonb_typeof(result->'passed')='boolean' order by id"""

TARGET="""select id,category,result->>'query',result->'sources',result->'evidence_brief'
from editorial_cycles where status='completed' and result ? 'review_model'
and jsonb_array_length(result->'sources')=1 and result->'sources'->0->>'evidence_scope'='full_text'
and result ? 'evidence_brief' order by id desc limit 1"""

LESSONS="""select m.lesson from editorial_memory m
join editorial_cycles c on c.id=(m.evidence->>0)::int
where m.scope=%s and c.id<%s and c.status='completed' and c.result->>'passed'='true'
and (not (c.result ? 'exam_version') or c.result->>'lesson_gate'='approved')
and jsonb_array_length(m.evidence)=1 and m.state in ('candidate','verified')
and not exists(select from jsonb_array_elements(c.result->'sources') s where rtrim(regexp_replace(lower(btrim(s->>'url')), '^(https?://(dx[.])?doi[.]org/|doi: *)', ''),'/')
    = rtrim(regexp_replace(lower(btrim(%s)), '^(https?://(dx[.])?doi[.]org/|doi: *)', ''),'/'))
order by c.id,m.id"""

def growth(rows):
    groups=[]
    changes=[]
    for start in range(0,len(rows),20):
        part=rows[start:start+20]
        def mean(key):
            vals=[(s or {}).get(key) for _,s,*_ in part]
            vals=[v for v in vals if type(v) in (int,float) and 1<=v<=5]
            return round(sum(vals)/len(vals),2) if vals else None
        costs=[]
        for cid,_,passed,m,audits in part:
            tokens=[(m or {}).get(k+'_tokens') for k in
                    ('openai_input','openai_output','claude_input','claude_output')]
            if not (m or {}).get('usage_incomplete') and all(type(x)==int and x>0 for x in tokens):
                costs.append((sum(tokens),passed))
            for n,a in enumerate(audits,2):
                changes.append([cid,a.get("round",n),*[len(a.get('new_on_'+k,[])) for k in
                                ('unchanged','edited','mixed','unknown')]])
        wins=sum(p for _,p in costs)
        groups.append([start+1,start+len(part),mean('accuracy'),mean('originality'),
                       sum(p for _,_,p,*_ in part),len(costs),
                       round(sum(t for t,_ in costs)/wins) if wins else None])
    return dict(groups=groups,changes=changes[-20:])

def prepare(db):
    row=db.execute(TARGET).fetchone()
    if not row:return
    cid,cat,query,refs,brief=row
    lessons=list(dict.fromkeys(x[0] for x in db.execute(LESSONS,(cat,cid,refs[0]['url']))))
    if len(lessons)<6:return
    arms={'없음':[],'초기':lessons[:3],'최근':lessons[-3:]}
    return dict(cid=cid,cat=cat,query=query,refs=refs,brief=brief,arms=arms,
                order=random.sample(list(arms),3),step=0,results={},writer=engine.WRITER_MODEL,
                judge=os.getenv('ANTHROPIC_REVIEW_MODEL','claude-sonnet-5-5'),prompt=engine.DRAFT_PROMPT)

def advance(t):
    step=t['step']
    arm=t['order'][step//2]
    refs=t['refs']
    r=t['results'].setdefault(arm,{})
    if not step%2:
        schema={**engine.DRAFT_SCHEMA,'properties':{**engine.DRAFT_SCHEMA['properties'],
                'source':{'type':'string','enum':[refs[0]['url']]}}}
        d,u=engine.chat(t['prompt'],dict(category=t['cat'],research_query=t['query'],
            sources=t['brief'],fact_checks=engine.fact_checks(t['brief']),prior_lessons=t['arms'][arm]),schema,model=t['writer'])
        r['article']=dict(title=d['title'],summary=d['summary'],source=d['source'],
                          cat=t['cat'],body=engine.compose_body(d))
        r['writing']=u
        r['applied_lessons']=d.get('applied_lessons',[])
        r['lesson_report']=engine.lesson_report(t['arms'][arm],r['applied_lessons'])
    else:
        if t['judge']!=os.getenv('ANTHROPIC_REVIEW_MODEL','claude-sonnet-5-5'):
            raise ValueError('judge changed')
        v,u,model=engine.claude_review(r['article'],refs,t['cat'],t['query'])
        r['audit']=engine.track_findings(v,r['article'],refs,[],0)
        valid=engine.validate_claude_review(v,refs)
        r.update(review=v,judging=u,model=model,scores=v.get('scores',{}),
                 passed=valid and v.get('supported') is True and v.get('on_topic') is True
                 and min(v['scores'][k] for k in engine.METRICS)>=3)
    t['step']+=1

def register(app,connect):
    @app.route('/learning-panel',methods=['GET','POST'])
    def learning_panel():
        if request.method=='POST' and request.headers.get('Origin')!='https://deepchannel.onrender.com':
            return jsonify(error='Origin rejected'),403
        try:
            with connect() as db:
                return panel(db,request.get_json() if request.method=='POST' else None)
        except Exception:
            app.logger.exception('panel failed')
            return jsonify(error='진행 상태를 새로고침하세요. 재시도 시 추가 비용이 발생할 수 있습니다.'),503

    @app.route('/learning-growth',methods=['GET','POST'])
    def learning_growth():
        try:
            post=request.method=='POST'
            if post and request.headers.get('Origin')!='https://deepchannel.onrender.com':
                return jsonify(error='Origin rejected'),403
            with connect() as db:
                db.execute('CREATE TABLE IF NOT EXISTS editor_growth_v2(cid integer primary key,data jsonb not null)')
                if post and not db.execute('select pg_try_advisory_xact_lock(91352071)').fetchone()[0]:
                    return jsonify(error='비교 실행 중입니다.'),409
                row=db.execute('select data from editor_growth_v2 order by cid desc limit 1').fetchone()
                t=row[0] if row else None
                last=t if t and t['step']==6 else None
                if not t or last:
                    pending=prepare(db)
                    if pending and (not t or pending['cid']>t['cid']):t=pending
                if post:
                    body=request.get_json() or {}
                    if not t or t['step']>=6 or body.get('cid')!=t['cid'] or body.get('step')!=(-1 if not row or last else t['step']):
                        return jsonify(error='진행 상태가 바뀌었습니다. 새로고침하세요.'),409
                    if not row or last:
                        db.execute('insert into editor_growth_v2 values(%s,%s)',(t['cid'],Jsonb(t)))
                        db.commit()
                        return jsonify(step=0)
                    advance(t)
                    db.execute('update editor_growth_v2 set data=%s where cid=%s',(Jsonb(t),t['cid']))
                    return jsonify(step=t['step'])
                out=growth(db.execute(HISTORY).fetchall())
                def view(x):
                    if x:return dict(cid=x['cid'],title=('기존 · ' if x is not t and x.get('prompt')!=engine.DRAFT_PROMPT else '사실 확인 강화 · ')+x['refs'][0]['title'],step=-1 if x is t and (not row or last and t is not last) else x['step'],
                                     results=x['results'],arms=x['arms'])
                old=None
                if t and db.execute("select to_regclass('public.editor_growth_trials')").fetchone()[0]:
                    old=db.execute("select data from editor_growth_trials where cid=%s and data->>'step'='6'",(t['cid'],)).fetchone()
                return jsonify(**out,trial=view(t),previous=view(old[0]) if old else view(last) if last is not t else None)
        except Exception:
            app.logger.exception('growth operation failed')
            return jsonify(error='저장된 진행 상황을 새로고침해 확인하세요. 재시도 시 추가 비용이 발생할 수 있습니다.'),503

PAPERS="""select id,category,result->>'query',result->'sources',result->'evidence_brief'
from editorial_cycles where status='completed' and result ? 'review_model'
and jsonb_array_length(result->'sources')=1 and result->'sources'->0->>'evidence_scope'='full_text'
and result ? 'evidence_brief' and id<306 order by id desc limit 25"""
POOL="""select m.id,m.lesson,m.scope,m.state from editorial_memory m
join editorial_cycles c on c.id=(m.evidence->>0)::int
where m.scope=%s and c.id<%s and c.status='completed' and c.result->>'passed'='true'
and (not (c.result ? 'exam_version') or c.result->>'lesson_gate'='approved')
and jsonb_array_length(m.evidence)=1 and m.state in ('candidate','verified')
and not exists(select from jsonb_array_elements(c.result->'sources') s where rtrim(regexp_replace(lower(btrim(s->>'url')), '^(https?://(dx[.])?doi[.]org/|doi: *)', ''),'/')
    = rtrim(regexp_replace(lower(btrim(%s)), '^(https?://(dx[.])?doi[.]org/|doi: *)', ''),'/'))
order by c.id,m.id"""

def make_panel(db):
    trials=[]
    seen=set()
    for cid,cat,query,refs,brief in db.execute(PAPERS):
        url=engine.paper_key(refs[0].get('url'))
        if not url:continue
        if url in seen:continue
        pool=db.execute(POOL,(cat,cid,url)).fetchall()
        lessons=list(dict.fromkeys(x[1] for x in pool))
        if len(lessons)<6:continue
        ranked,_=engine.rank_lessons(pool,engine.fact_checks(brief),{},diverse=True)
        risk=[x[1] for x in ranked[:3]]
        if len(risk)<3 or set(risk) in (set(lessons[:3]),set(lessons[-3:])):continue
        arms={'없음':[],'초기':lessons[:3],'최근':lessons[-3:],'위험 기반':risk}
        trials.append(dict(cid=cid,cat=cat,query=query,refs=refs,brief=brief,arms=arms,
                      order=random.sample(list(arms),4),step=0,results={},writer=engine.WRITER_MODEL,
                      judge=os.getenv('ANTHROPIC_REVIEW_MODEL','claude-sonnet-5-5'),prompt=engine.DRAFT_PROMPT))
        seen.add(url)
        if len(trials)==5:break
    return trials

def panel(db,body):
    import hashlib,json
    db.execute('create table if not exists editor_panel_v1(id int primary key, data jsonb not null)')
    if body is not None and not db.execute('select pg_try_advisory_xact_lock(91352071)').fetchone()[0]:
        return jsonify(error='이미 실행 중입니다.'),409
    row=db.execute('select data from editor_panel_v1 where id=1').fetchone()
    trials=row[0] if row else make_panel(db)
    if len(trials)!=5:return jsonify(error='비교 가능한 논문 5편이 필요합니다.'),409
    step=sum(t['step'] for t in trials) if row else -1
    signature=hashlib.sha256(json.dumps([{k:v for k,v in t.items() if k not in ('results','order','step')}
                            for t in trials],sort_keys=True).encode()).hexdigest()
    if body is not None:
        if body.get('signature')!=signature or body.get('step')!=step or step>=40:
            return jsonify(error='진행 상태가 바뀌었습니다. 새로고침하세요.'),409
        if not row:
            db.execute('insert into editor_panel_v1 values(1,%s)',(Jsonb(trials),))
        else:
            advance(trials[step//8])
            db.execute('update editor_panel_v1 set data=%s where id=1',(Jsonb(trials),))
        return jsonify(step=step+1)
    return jsonify(step=step,signature=signature,papers=[
        dict(cid=t['cid'],title=t['refs'][0]['title'],arms=t['arms'],results=t['results']) for t in trials])
