import json
import unittest
import editor_engine as engine
import editorial_flow as flow


class EditorialFlowTests(unittest.TestCase):
    def article(self,body):
        return dict(title='“그 사람”',summary='연구진',body=body,source='x')

    def test_rules_at_each_stage(self):
        system=engine.review_payload(self.article('내용'), [],'x','y')['system']
        for name,check in flow.CHECKS.items():
            for prompt in (engine.DRAFT_PROMPT,flow.REVIEW,system):
                self.assertIn('['+name+'] '+check,prompt)
        self.assertIn('편집 문제',system)
        self.assertIn('인물·경험·대사를 짓지 마라',engine.DRAFT_PROMPT)

    def test_bridge_preserved_in_review(self):
        scene='그 사람의 판정이 필요하다.'
        bridge='“근데 걔가 뭐래?”\n정말 신경 쓰지 않을까.'
        study='2003년에 발표된 두 실험에서 연구진이 물었다.'
        for parts in ([scene,study],[scene,bridge,study]):
            a=self.article('\n\n'.join(parts))
            payload=engine.review_payload(a, [],'x','y')
            data=json.loads(payload['messages'][0]['content'])
            anchors=data['article_metadata']['reading_flow']
            self.assertEqual(anchors['research'],['body:'+str(a['body'].index(study))])
            self.assertEqual(len(anchors['dialogue']),len(parts)-2)
            self.assertEqual([data['sentences'][i] for i in anchors['paragraphs']],a['body'].splitlines()[::2] if len(parts)==2 else [scene,*bridge.splitlines(),study])

    def test_perspective_and_no_automatic_fact_failure(self):
        a=self.article('“너 첫날에 삼천 원 밑졌잖아.”\n“우리 그날 삼천 원 밑졌잖아.”')
        self.assertEqual(len(engine.reading_flow(a)['dialogue']),2)
        for key in flow.CHECKS:
            self.assertNotIn(key,engine.check_groups(a))
            counts=engine.review_issue_counts({'issues':[dict(severity='editorial', detail='['+key+'] 연결')]})
            self.assertEqual(counts['critical'],0)
