import unittest
import editor_engine as e


class Revision15(unittest.TestCase):
    def test_business_retry(self):
        q=e.topic_query(e.BUSINESS,0)+" recent advances"
        next_q=q
        for n in (1,2):
            cp=dict(query=next_q,retrieval_outcome="no_verified_body")
            next_q=e.retry_topic(e.BUSINESS,q,cp)
            self.assertEqual(next_q,e.topic_query(e.BUSINESS,n)+" recent advances")
        self.assertEqual(q,e.retry_topic("기타",q,cp))
        self.assertEqual(q,e.retry_topic(e.BUSINESS,q,dict(query=q,retrieval_outcome="provider_unavailable")))

    def test_hint_scope(self):
        a=dict(title="제목",summary="횡단 연구",body="성과에 영향을 준다. 차이가 없었다(p=0.22).")
        self.assertIn(e.BODY_HINT,e.check_groups(a))
        self.assertIn(e.NULL_HINT,e.check_groups(a))
        a.update(summary="실험",body="성과에 영향을 준다. 유의한 차이가 없었다(p=0.22).")
        self.assertNotIn(e.BODY_HINT,e.check_groups(a))
        self.assertNotIn(e.NULL_HINT,e.check_groups(a))

    def test_repeat(self):
        a=dict(title="감정",summary="사진을 본 뒤 감정을 평가했다(SAM).",body="각 시행마다 SAM 측정이 있었다.")
        t={"body:0":dict(text=a["body"],issues=["SAM 시점 확인"])}
        d={}
        e.expand_targets(a,{},t,d)
        self.assertEqual(d["repeat_sources"]["summary:0"],"body:0")
        self.assertIn("summary:0",t)

    def test_editorial(self):
        a=dict(title="제목",summary="범위",body="두 지표가 일치한다.")
        r=dict(issues=[dict(severity="editorial",sentence_ids=["body:0"],detail="가설임을 표시",error_type="기타·불명")])
        t={}
        e.expand_targets(a,r,t,{})
        self.assertFalse(t)
        t["title:0"]=dict(text="제목",issues=["좁히기"])
        e.expand_targets(a,r,t,{})
        for bad in ("","참가자 50명이었다."):
            self.assertEqual(a,e.apply_edits(a,t,dict(edits=[dict(id="body:0",replacement=bad)])))
        option=t["body:0"]["allowed_options"][0]
        self.assertEqual(option,e.apply_edits(a,t,dict(edits=[dict(id="body:0",replacement=option)]))["body"])

    def test_material_priority(self):
        a=dict(title="제목",summary="요약",body="관찰 결과다.")
        r=dict(issues=[dict(severity="editorial",sentence_ids=["body:0"],detail="가설 표현")])
        t={"body:0":dict(text=a["body"],issues=["수치 오류"])}
        e.expand_targets(a,r,t,{})
        self.assertEqual(len(t["body:0"]["issues"]),2)
        self.assertNotIn("allowed_options",t["body:0"])

    def test_preserve_first_attribution(self):
        line="차이가 있으나, 저자는 효과라고 서술했다."
        self.assertEqual(e.editorial_options(line,"반복",[]),[])
        self.assertEqual(e.editorial_options(line,"반복",[line]),["차이가 있다."])
