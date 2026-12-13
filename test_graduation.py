"""Offline regression tests. No external model, publishing or hosted DB calls."""
import unittest
from copy import deepcopy
from collections import Counter
import editor_engine as e

def sample():
    ref=dict(url='https://doi.org/10.123/test',title="Pilot",abstract="There were nine trainees.",
        full_text=dict(sections=[dict(section="Results",text="Seven trainees had placements at site A. Two were placed at site B.")]),evidence_scope="full_text")
    article=dict(title="연구 대상",summary="실습생 9명이 참여했다.",body="7명이 A에서 실습했다.",source=ref['url'])
    pid=next(e.body_passages(ref,"S1"))['id']
    claims=[dict(type="EVIDENCE",claim=article[k],sentence_id=k+":0",source=ref['url'],passage_id=pid) for k in ("summary","body")]
    review=dict(claims=claims,lessons=["a","b","c"],scores=dict.fromkeys(e.METRICS,4),supported=True,on_topic=True,issues=[])
    return ref,article,review

class Checks(unittest.TestCase):
    def test_rotation(self):
        for weak in (None,e.TOPICS[1][0]):
            c=Counter()
            for slot in range(1,49):
                cat,_,extra=e.plan_topic(e.TOPICS,sum(c.values()),slot,weak)
                if not extra:c[cat]+=1
            self.assertEqual(len(c),12)
            self.assertEqual(set(c.values()),{3 if weak else 4})

    def test_binding(self):
        ref,a,v=sample()
        for mode in ("good","inference","changed","wrong_url","absent","abstract","duplicate"):
            r,b=deepcopy(ref),deepcopy(v)
            if mode=="inference":
                for claim in b["claims"]:claim["type"]="INFERENCE"
            if mode=="changed":r["abstract"]+=" edited"
            if mode=="wrong_url":b["claims"][0]["source"]="https://doi.org/other"
            if mode=="absent":b["claims"][0]["passage_id"]="x"
            if mode=="abstract":
                for claim in b["claims"]:claim["passage_id"]=next(e.body_passages(ref,"",True))["id"]
            if mode=="duplicate":b["claims"][0]["sentence_id"]="body:0"
            e.bind_review(b,a,[r])
            self.assertEqual(e.validate_claude_review(b,[r]),mode=="good",mode)

    def test_correction(self):
        ref,a,v=sample()
        patch=dict(id="body:0",source=ref["url"],passage_id=v["claims"][0]["passage_id"],replacement="A에서 실습한 인원은 7명이었다.")
        for p,ok in [(patch,True),(dict(patch,passage_id="missing"),False),(dict(patch,replacement="12명이었다."),False)]:
            self.assertEqual(e.precheck_article(a,[ref],dict(corrections=[p]),{})!=a,ok)

class DatabaseChecks(unittest.TestCase):
    def test_sandbox(self):
        import os,tempfile,json,urllib.request,psycopg,pgserver
        from unittest.mock import patch
        from flask import Flask
        from psycopg.types.json import Jsonb
        import editor_exam as x,editor_queue as queue
        server=pgserver.get_server(tempfile.mkdtemp(dir="/tmp"))
        def connect():return psycopg.connect(server.get_uri())
        app=Flask(__name__)
        x.register(app,connect,e,queue)
        client=app.test_client()
        def post(data):
            response=client.post("/graduation",json=data,headers={"Origin":"https://deepchannel.onrender.com"})
            self.assertEqual(response.status_code,200,response.data)
            return response.json
        with patch.dict(os.environ,OPENAI_API_KEY='mock',ANTHROPIC_API_KEY='mock'):
            job=post(dict(action="start",budget=x.LIMIT))["id"]
        with connect() as db:
            frozen=db.execute("SELECT frozen FROM editor_exams").fetchone()[0]
            self.assertEqual(db.execute("SELECT count(distinct category) FROM editor_slots").fetchone()[0],12)
            self.assertEqual(e.allocate_topic(db,job),e.allocate_topic(db,job))
            db.execute("UPDATE editor_jobs SET state='running'")
        request=urllib.request.Request('https://example.invalid',data=json.dumps(dict(messages=['a'],max_tokens=500)).encode())
        with patch.dict(os.environ,OPENAI_API_KEY="mock",ANTHROPIC_API_KEY="mock"),x.scope(connect,job,frozen):
            rid=x.reserve(request)
            with self.assertRaises(x.Hold):x.reserve(request)
            with self.assertRaises(x.Hold):x.settle(rid,{})
            x.settle(rid,dict(input_tokens=100,output_tokens=20,cache_read_input_tokens=10),True)
            with self.assertRaises(x.Hold):x.settle(rid,dict(input_tokens=1,output_tokens=1),True)
            with connect() as db:
                self.assertEqual(db.execute("select spent from editor_exams").fetchone()[0],130)
                db.execute("update editor_exams set spent=2999999")
            with self.assertRaises(x.Hold):x.reserve(request)
            with connect() as db:db.execute("update editor_exams set spent=2000000")
            for n in range(1,21):
                ref,a,v=sample()
                e.bind_review(v,a,[ref])
                result=dict(job_id=str(job),slot_no=n,search_started=True,fulltext_count=1,
                    article=a,sources=[ref],review=v,passed=n<=8,published=False)
                with connect() as db:
                    x.complete(db,result)
                    db.execute("insert into editorial_cycles(category,status,result) values('test','completed',%s)",(Jsonb(result),))
                with self.assertRaises(x.Hold):
                    with connect() as db:x.complete(db,result)
        def get():return client.get("/graduation").json["exam"]
        status=get()
        self.assertTrue(status["warning"])
        self.assertEqual(status["grade"],"직접 대조 대기")
        self.assertEqual(status["pending"],16)
        for paper in status["papers"]:
            for item in paper["items"]:
                status=post(dict(action="check",key=item["key"],id=job,previous="pending",value="ok"))["exam"]
        self.assertEqual(status["grade"],"졸업")
        with connect() as db:
            db.execute("insert into lifeos_editions values(current_date,%s)",(Jsonb([a]),))
        self.assertEqual(get()["grade"],"미통과")

    def test_real_worker_mocked_providers(self):
        import os,tempfile,json,io,pgserver,psycopg
        from unittest.mock import patch
        import editor_exam as x,editor_queue as queue
        server=pgserver.get_server(tempfile.mkdtemp(dir="/tmp"))
        def connect():return psycopg.connect(server.get_uri())
        ref,a,v=sample()
        pid=v["claims"][0]["passage_id"]
        card={k:"test" for k in e.STUDY_FIELDS}
        card.update(id="S1",passage_id=pid,kind="qualitative",relevant=True)
        outputs=[dict(primary="S1",studies=[card]),
                 dict(title=a["title"],summary=a["summary"],source=a["source"],findings=a["body"],
                      interpretation="표본 수가 적다.",hypothesis="",proposal="",applied_lessons=[]),
                 dict(corrections=[],issues=[],lessons=[],scores=v["scores"],on_topic=True,supported=True)]
        v["claims"][1]["sentence_id"]="body:8"
        v["resolutions"]=[]
        def request(req,**kw):
            data=json.loads(req.data)
            if "anthropic" in req.full_url:
                inp=json.loads(data["messages"][0]["content"])
                assert inp["sources"][0]["passages"][1]["id"]==pid
                v["claims"][1]["sentence_id"]=next(k for k in inp["sentences"] if k.startswith("body:"))
                obj=dict(stop_reason="end_turn",content=[dict(type="text",text=json.dumps(v))],
                         usage=dict(input_tokens=250,output_tokens=150))
            else:
                obj=dict(choices=[dict(message=dict(content=json.dumps(outputs.pop(0))))],
                         usage=dict(prompt_tokens=80,completion_tokens=20))
            return io.BytesIO(json.dumps(obj).encode())
        with patch.dict(os.environ,OPENAI_API_KEY='mock',ANTHROPIC_API_KEY='mock'),patch.object(
            e,"sources",return_value=[ref]),patch.object(e,"search_open_fulltext_candidates",return_value=[]),patch.object(
            e,"retrieve_batch",return_value=[ref]),patch.object(e.urllib.request,"urlopen",side_effect=request):
            with connect() as db:
                queue.init(db)
                job=x.start(db,e)
            queue.tick(connect)
            with connect() as db:
                status=x.overview(db,e)
                self.assertEqual((status['spent'],status['passed'],status['done'],status['reserved']),(700,1,1,0))
                self.assertEqual(status['pending'],2)
                self.assertEqual(e.allocate_topic(db,job)[2],2)

class RecoveryChecks(unittest.TestCase):
    def setUp(self):
        import os,tempfile,pgserver,psycopg
        from unittest.mock import patch
        from flask import Flask
        import editor_exam as exam,editor_queue as queue
        self.server=pgserver.get_server(tempfile.mkdtemp(dir='/tmp'))
        self.connect=lambda:psycopg.connect(self.server.get_uri())
        self.x=exam
        self.q=queue
        env=patch.dict(os.environ,OPENAI_API_KEY="mock",ANTHROPIC_API_KEY="mock")
        env.start()
        self.addCleanup(env.stop)
        app=Flask(__name__)
        exam.register(app,self.connect,e,queue)
        self.client=app.test_client()
        with self.connect() as db:
            queue.init(db)
            self.job=exam.start(db,e)
            self.frozen=db.execute("SELECT frozen FROM editor_exams").fetchone()[0]
            db.execute("UPDATE editor_jobs SET state='running'")
    def info(self):
        return self.client.get("/graduation").json["exam"]
    def post(self,data):
        return self.client.post("/graduation",json=data,headers={"Origin":"https://deepchannel.onrender.com"})

    def test_classify_retry_settle(self):
        import io,json,urllib.error
        from unittest.mock import patch
        def error(status,kind):
            body=json.dumps(dict(error=dict(type=kind))).encode()
            return urllib.error.HTTPError("https://example.invalid",status,"test",{},io.BytesIO(body))
        ref,a,v=sample()
        ok=io.BytesIO(json.dumps(dict(choices=[dict(message=dict(content="{}"))],usage=dict(prompt_tokens=50,completion_tokens=10))).encode())
        claude=io.BytesIO(json.dumps(dict(stop_reason="end_turn",content=[dict(type="text",text=json.dumps(v))],usage=dict(input_tokens=20,output_tokens=10))).encode())
        with self.x.scope(self.connect,self.job,self.frozen),patch("time.sleep") as sleep:
            with patch.object(e.urllib.request,'urlopen',side_effect=[error(429,'rate_limit_error'),error(500,'server_error'),ok]):
                e.chat('demo',{})
            self.assertEqual([c.args[0] for c in sleep.call_args_list],[2,4])
            with patch.object(e.urllib.request,'urlopen',side_effect=[error(529,'overloaded_error'),claude]):
                e.claude_review(a,[ref],'test','test')
            for status,kind,tries in [(429,'insufficient_quota',1),(429,'credit_balance_exhausted',1),
                                      (401,'auth',1),(400,'invalid',1),(503,'unavailable',3)]:
                with patch.object(e.urllib.request,'urlopen',side_effect=[error(status,kind) for _ in range(tries)]) as api:
                    with self.assertRaises(self.x.Hold):e.chat('demo',{})
                    self.assertEqual(api.call_count,tries)
                    self.assertEqual(self.info()['reserved'],0)
            self.assertEqual(self.info()['spent'],90)
            self.assertEqual(self.x.retry_delay({'Retry-After':'12'},0),12)

    def test_timeout_and_admin_resume(self):
        from unittest.mock import patch
        from psycopg.types.json import Jsonb
        ref,a,v=sample()
        e.bind_review(v,a,[ref])
        with self.connect() as db:
            db.execute("UPDATE editor_jobs SET completed=1,passed=1")
            db.execute("UPDATE editor_exams SET spent=12345")
            db.execute("INSERT INTO editorial_cycles(category,status,result) VALUES('sample','completed',%s)",
                       (Jsonb(dict(job_id=str(self.job),slot_no=1,search_started=True,article=a,
                           sources=[ref],review=v,passed=True,fulltext_count=1)),))
            expected=e.allocate_topic(db,self.job)
        with patch.object(e,"sources",return_value=[ref]),patch.object(e,"search_open_fulltext_candidates",return_value=[]),patch.object(
            e,"retrieve_batch",return_value=[ref]),patch.object(e.urllib.request,"urlopen",side_effect=TimeoutError()) as api,patch.object(e.logging,"exception"):
            self.q.tick(self.connect)
            self.q.tick(self.connect)
            self.assertEqual(api.call_count,1)
        x=self.info()
        self.assertEqual(x['state'],'held')
        self.assertGreater(x['reserved'],0)
        data=dict(action='resume',id=self.job,hold=x['hold'],reserved=x['reserved'],spent=x['spent'],confirm=True)
        for bad in [dict(confirm=False),dict(reserved=0),dict(hold="stale")]:
            self.assertEqual(self.post({**data,**bad}).status_code,409)
        self.assertEqual(self.post(data).status_code,200)
        self.assertEqual(self.post(data).status_code,409)
        y=self.info()
        self.assertEqual((y['done'],y['passed'],y['state'],y['limit']),(1,1,'queued',3000000))
        self.assertEqual(y['papers'],x['papers'])
        self.assertEqual((y['spent'],y['reserved'],y['assumed']),(12345+x['reserved'],0,x['reserved']))
        with self.connect() as db:
            self.assertEqual(e.allocate_topic(db,self.job),expected)
            db.execute("UPDATE editor_jobs SET state='held',updated=now()")
            db.execute("UPDATE editor_exams SET spent=3000000")
        self.assertIsNone(self.info()['hold'])
        self.assertEqual(self.post(data).status_code,409)
