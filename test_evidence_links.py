import unittest
import editor_engine as e

class EvidenceLinks(unittest.TestCase):
    def test_display(self):
        claims=[dict(type="EVIDENCE",sentence_id="body:"+str(i),section_no=0,source="a") for i in range(2)]
        r=dict(review=dict(passage_version=1,primary_url="a",claims=claims,supported=True,on_topic=True,
                           scores={k:4 for k in e.METRICS}),rejection_reasons=["근거 연결 또는 검수 형식 확인 필요"])
        self.assertIn("초록만",e.display_rejection_reasons(r)[0])
        self.assertEqual(e.display_rejection_reasons(dict(r,passed=True)),[])
        claims[0]["section_no"]=1
        claims.append(dict(claims[0]))
        self.assertIn("중복",e.display_rejection_reasons(r)[0])
        self.assertEqual(len(claims),3)
        claims.pop()
        claims[0]["source"]="b"
        self.assertEqual(e.evidence_link_reasons(r["review"]),["주 논문 본문 근거 미연결"])
        claims[0]["source"]="a"
        self.assertFalse(e.evidence_link_reasons(r["review"]))
        self.assertEqual(e.evidence_link_reasons({}),[])
    def test_hints(self):
        a=dict(title="표본",summary="46명은 파기됐다.",body="5,271명과 502명을 합쳐 4,157명이 분석됐다.")
        checks=e.wording_checks(a)
        self.assertTrue(any("제외 사유" in x for x in checks["summary:0"]))
        self.assertTrue(any("합계" in x for x in checks["body:0"]))
        self.assertIn("단순 전후 비교",e.DRAFT_PROMPT)
        prompt=e.review_payload(dict(a,source="a"),[],"x","y")["system"]
        self.assertIn("different sentence_id",prompt)
        self.assertIn("Prefer a body passage",prompt)
