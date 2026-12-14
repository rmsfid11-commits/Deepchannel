import unittest
import editor_engine as e

class Scope(unittest.TestCase):
    def test_repeated(self):
        a=dict(title="학습에 미치는 영향",summary="학습 성과와 자기효능감이 함께 달라졌다.",body="학습 성과와 자기효능감이 함께 달라졌다.")
        t={"body:0":dict(text=a["body"],issues=["test"])}
        d={}
        e.expand_targets(a,{},t,d)
        self.assertEqual(d["repeat_candidates"],["summary:0"])
        self.assertIn("title:0",t)
        self.assertEqual(a,e.apply_edits(a,t,dict(edits=[dict(id="summary:0",replacement="")])))
    def test_restricted(self):
        a=dict(title="제목",summary="요약",body="【검증 전 실천 제안】\n관찰을 제안한다.")
        k=next(k for k in e.sentence_index(a) if k.startswith("body"))
        r=dict(issues=[dict(severity="caution",evidence_check="unverified",article_sentences={k:"관찰을 제안한다."})])
        t={}
        e.expand_targets(a,r,t,{})
        for invalid in ["","3개월 관찰을 제안한다."]:
            self.assertEqual(a,e.apply_edits(a,t,dict(edits=[dict(id=k,replacement=invalid)])))
        self.assertNotEqual(a,e.apply_edits(a,t,dict(edits=[dict(id=k,replacement=t[k]["allowed_prefix"]+t[k]["text"])])))
    def test_status(self):
        h=[dict(round=2,review=dict(issues=[dict(severity="caution"),dict(severity="critical",prior_id="old")]))]
        self.assertIn("1/2",e.editing_summary(dict(engine_version="1.13.4",review_history=h)))
