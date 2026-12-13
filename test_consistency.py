import json,tempfile,unittest
from unittest.mock import patch
import review_consistency as c
import editor_engine as e
from test_graduation import sample

class Consistency(unittest.TestCase):
    def setUp(self):
        ref,a,v=sample()
        snapshot={k:x[3] for k,x in e.sentence_index(a).items()}
        self.r=dict(article=a,sources=[ref],query='pilot',review_history=[dict(round=0,sentence_snapshot=snapshot)],
                    passed=True,review_model=e.review_payload(a,[ref],'x','pilot')['model'])
        self.tasks=c.prepare([(i,'x',self.r) for i in c.IDS])
    def test_reuse(self):
        with tempfile.TemporaryDirectory() as d,patch.object(c,'measure',side_effect=lambda t:dict(sha=t['sha'],original=True,passed=True,supported=True,originality=3,issues=[])) as call:
            report=c.run(self.tasks,d)
            self.assertEqual(report,c.run(self.tasks,d))
            self.assertEqual(call.call_count,15)
            self.assertEqual(report[360]['passed'],[True]*3)
    def test_ambiguous(self):
        with tempfile.TemporaryDirectory() as d,patch.object(c,'measure',side_effect=TimeoutError()) as call:
            with self.assertRaises(TimeoutError):c.run(self.tasks,d)
            with self.assertRaises(FileExistsError):c.run(self.tasks,d)
            self.assertEqual(call.call_count,1)
    def test_truncation(self):
        with patch.dict('os.environ',ANTHROPIC_API_KEY='mock'),patch('editor_exam.provider_json',return_value={'stop_reason':'max_tokens'}) as call:
            with self.assertRaises(RuntimeError):c.measure(self.tasks[360])
            self.assertEqual(call.call_count,1)
    def test_mixed(self):
        rows=[dict(id=i,sha='same',original=True,passed=True,supported=True,originality=3,issues=[]) for i in c.ORDER]
        rows[0].update(passed=False,originality=2,issues=[dict(sentence_ids=['body:8'])]*2)
        r=c.summarize(rows)[365]
        self.assertFalse(r['passed_stable'])
        self.assertTrue(r['supported_stable'])
        self.assertEqual(r['sentence_hits'],{'body:8':1})
        rows[0]['sha']='changed'
        with self.assertRaises(ValueError):c.summarize(rows)
    def test_signals(self):
        rows=[dict(id=i,sha='same',original=True,passed=True,supported=True,originality=3,issues=[]) for i in c.ORDER]
        def assess():return c.assessment(c.summarize(rows))
        self.assertEqual(assess()['status'],'판정 보류')
        rows[0]['issues']=[dict(sentence_ids=['body:0','body:1'])]
        rows[5]['issues']=[dict(sentence_ids=['body:1'])]
        self.assertEqual(assess()['once_ratio'],0.5)
        self.assertEqual(len(assess()['flags']),1)
        rows[10]['issues']=rows[0]['issues']
        self.assertEqual(assess()['status'],'경보 기준 미해당')
        for r in rows:
            if r['id']==360:r['passed']=False
        self.assertEqual(assess()['all_three_failed_controls'],[360])
        self.assertEqual(assess()['mixed'],[])
        rows[0]['passed']=rows[1]['passed']=False
        self.assertEqual(assess()['mixed'],[365,378])
        self.assertEqual(len(assess()['flags']),2)

    def test_local_export(self):
        with tempfile.TemporaryDirectory() as d,patch.object(c,'measure',side_effect=lambda t:dict(sha=t['sha'],original=True,passed=True,supported=True,originality=3,issues=[])) as call:
            with self.assertRaises(FileNotFoundError):c.export(d)
            c.run(self.tasks,d)
            summary=json.loads(c.export(d))
            self.assertEqual(summary['assessment']['label'],'검수 단독 판정')
            self.assertEqual(len(summary['articles']),5)
            self.assertEqual(call.call_count,15)
