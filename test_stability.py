import io,unittest,tempfile
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit
import editor_engine as engine,editor_fulltext as ft
from test_graduation import sample

class Stability(unittest.TestCase):
    def test_identity(self):
        ref=dict(url='https://doi.org/10.1/abc',pmcid='PMC123')
        for doi,pmc,ok in [('10.1/ABC','123',True),('https://doi.org/10.1/ABC','PMC123',True),
                           ('10.1/other','123',False),('10.1/ABC','124',False),('','123',False),('10.1/abc','',False)]:
            xml=f'<article><front><article-meta><article-id pub-id-type="doi">{doi}</article-id><article-id pub-id-type="pmc">{pmc}</article-id></article-meta></front><body><p>Result</p></body><back><article-id pub-id-type="doi">10.1/abc</article-id></back></article>'
            with patch.object(ft.urllib.request,'urlopen',return_value=io.BytesIO(xml.encode())):
                self.assertEqual(bool(ft._europe_fulltext(ref)),ok)
    def test_batch_recovery(self):
        refs=[dict(url=f'https://doi.org/10.1/{n}',pmcid=f'PMC{n}') for n in range(6)]
        trace={}
        with patch.object(ft,'_ncbi_xml',side_effect=[TimeoutError(),[dict(refs[4],full_text={'sections':[{'text':'good'}]})]]),patch.object(engine.time,'sleep'):
            self.assertEqual(engine.retrieve_batch(refs,diagnostics=trace)[0]['pmcid'],'PMC4')
            self.assertEqual(trace['batch_errors'],['TimeoutError'])
    def test_next_page(self):
        trace={}
        with patch.object(ft,'_get_json',side_effect=[{'nextCursorMark':'a+b/x='},{'resultList':{'result':[dict(doi='10.1/a',pmcid='PMC123',abstractText='x'*120)]}}]) as get:
            self.assertTrue(ft.search_open_fulltext_candidates('cognitive bias',page=2,trace=trace))
            self.assertEqual(parse_qs(urlsplit(get.call_args.args[0]).query)['cursorMark'],['a+b/x='])
        with patch.object(ft,'_ncbi_search',return_value=[]) as ncbi:
            ft.search_open_fulltext_candidates('cognitive bias',page=3,trace=trace)
            self.assertEqual(trace['provider'],'NCBI')
            self.assertEqual(ncbi.call_args.args[2],0)
            ft.search_open_fulltext_candidates('cognitive bias',page=3,ncbi_offset=8)
            self.assertEqual(ncbi.call_args.args[2],8)
    def test_duplicates_first_attempt(self):
        def page(doi,mark):
            return dict(nextCursorMark=mark,resultList=dict(result=[dict(doi=doi,pmcid='PMC123',abstractText='x'*120)]))
        trace={}
        with patch.object(ft,'_get_json',side_effect=[page('10.1/A','b'),page('10.1/b','c')]),patch.object(ft,'_ncbi_search',side_effect=AssertionError):
            result=ft.search_open_fulltext_candidates('bias',seen={'https://doi.org/10.1/a'},trace=trace)
            self.assertEqual(result[0]['url'],'https://doi.org/10.1/b')
            self.assertEqual([x['fresh'] for x in trace['pages']],[0,1])
    def test_consecutive_errors(self):
        refs=[dict(url=f'https://doi.org/10.1/{n}',pmcid=f'PMC{n}') for n in range(9)]
        with patch.object(ft,'_ncbi_xml',side_effect=TimeoutError()) as fetch,patch.object(ft,'_europe_fulltext',return_value=None),patch.object(ft.time,'sleep'):
            self.assertEqual(engine.retrieve_batch(refs),[])
            self.assertEqual(fetch.call_count,2)
            fetch.reset_mock()
            with patch.object(ft.urllib.request,'urlopen',return_value=io.BytesIO(b'{"esearchresult":{"idlist":["1","2","3","4","5","6","7","8"]}}')):
                with self.assertRaises(ft.FulltextProviderUnavailable):ft._ncbi_search(['test'],8)
            self.assertEqual(fetch.call_count,2)
    def test_ncbi_partial_progress(self):
        raw=b'{"esearchresult":{"idlist":["1","2","3","4","5","6","7","8"]}}'
        trace={}
        with patch.object(ft.urllib.request,'urlopen',return_value=io.BytesIO(raw)),patch.object(ft.time,'sleep'),patch.object(ft,'_ncbi_xml',side_effect=lambda ids:[dict(title='s',abstract='x'*120,url='doi/'+i) for i in ids]):
            ft.search_open_fulltext_candidates('bias',page=3,trace=trace,seen={'doi/1','doi/2','doi/3'})
            self.assertEqual(trace['ncbi_next'],6)
    def test_reasons(self):
        v=sample()[2]
        v['scores']['depth']=2
        v['on_topic']=False
        self.assertEqual(engine.rejection_reasons({'review':v}),['주제 불일치','점수 미달 depth'])
    def test_exam(self):
        import os,pgserver,psycopg,editor_exam as x,editor_queue as q
        from psycopg.types.json import Jsonb
        from flask import Flask
        srv=pgserver.get_server(tempfile.mkdtemp(dir='/tmp'))
        def connect():return psycopg.connect(srv.get_uri())
        app=Flask(__name__)
        x.register(app,connect,engine,q)
        with patch.dict(os.environ,OPENAI_API_KEY='mock',ANTHROPIC_API_KEY='mock'),connect() as db:
            q.init(db)
            db.execute('CREATE TABLE learning_fresh(cohort integer,category text,result jsonb)')
            db.execute("INSERT INTO learning_fresh SELECT 1,'사고·인지','{}'::jsonb FROM generate_series(1,2)")
            job=x.start(db,engine)
            counts=db.execute("select count(*) from editor_slots where job=%s group by category",(job,)).fetchall()
            self.assertEqual(sorted(n for n, in counts),[1]*4+[2]*8)
            plan=db.execute("SELECT category,query,slot FROM editor_slots WHERE job=%s ORDER BY slot",(job,)).fetchall()
            self.assertEqual(len({(cat,q.split()[0]) for cat,q,n in plan if cat=='사고·인지'}),2)
            for cat,q,n in plan:self.assertEqual(engine.allocate_topic(db,job,n),(cat,q,n))
            ref,a,v=sample()
            engine.bind_review(v,a,[ref])
            result=dict(job_id=str(job),slot_no=1,search_started=True,fulltext_count=1,article=a,sources=[ref],review=v,passed=True,published=False,exam_version='test',lesson_gate='pending',lessons=['A'])
            cid=db.execute("insert into editorial_cycles(category,status,result) values('test','completed',%s) returning id",(Jsonb(result),)).fetchone()[0]
            db.execute("update editor_jobs set state='finished',completed=1,failed=19,passed=1")
            engine.editor_memory.backfill(db)
            self.assertFalse(engine.editor_memory.retrieve(db,'test'))
        for n in range(2):
            resp=app.test_client().post('/graduation',json=dict(id=job,action='check',key=f'{cid}/{n}',previous='pending',value='ok'),headers={'Origin':'https://deepchannel.onrender.com'})
            self.assertEqual(resp.status_code,200)
            with connect() as db:
                engine.editor_memory.backfill(db)
                self.assertEqual(len(engine.editor_memory.retrieve(db,'test')),n)

        with connect() as db:
            engine.editor_memory.remember(db,'test',cid,['shared'])
            engine.editor_memory.remember(db,'test',cid+100,['shared'])
        resp=app.test_client().post('/graduation',json=dict(id=job,action='check',key=f'{cid}/0',previous='ok',value='reject'),headers={'Origin':'https://deepchannel.onrender.com'})
        self.assertEqual(resp.status_code,200)
        with connect() as db:
            engine.editor_memory.backfill(db)
            self.assertEqual([r[1] for r in engine.editor_memory.retrieve(db,'test')],['shared'])
            self.assertEqual(db.execute("select evidence from editorial_memory where lesson='shared'").fetchone()[0],[cid+100])

    def test_topic_rotation(self):
        self.assertEqual(set(engine.TOPIC_ALTERNATES),set(dict(engine.TOPICS)))
        for cat,initial in engine.TOPICS:
            words=[engine.topic_query(cat,n) for n in range(4)]
            self.assertEqual(len(set(words[:3])),3)
            self.assertEqual(words[0],initial)
            self.assertEqual(words[3],initial)

    def test_edit_feedback(self):
        a=dict(title='제목',summary='요약',body='관찰 결과다.')
        report={'round':0}
        targets={'body:0':{'text':a['body']}}
        self.assertEqual(engine.apply_edits(a,targets,{'edits':[dict(id='body:0',replacement='하나. 둘.')]},report),a)
        self.assertEqual(report['format_rejected'],['body:0'])
        new={'body:0':{'text':'다른 문장'},'body:12':{'text':a['body']},'summary:0':{'text':a['body']}}
        engine.attach_edit_feedback(new,[dict(round=0,sentence_snapshot={'body:0':a['body']})],[report],1)
        self.assertEqual([k for k,v in new.items() if 'format_feedback' in v],['body:12'])
