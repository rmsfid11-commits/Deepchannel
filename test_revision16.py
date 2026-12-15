import json
import os
import unittest
from unittest.mock import patch
import editor_engine as e


class Correction(unittest.TestCase):
    def setUp(self):
        self.article=dict(title="제목",summary="요약",body="첫 문장이다. 둘째 문장이다.")
        self.targets={k:dict(text=v[3]) for k,v in e.sentence_index(self.article).items()}
        self.reply={k:dict(action="keep",replacement="") for k in self.targets}
        self.result=dict(usage=[],writer_model="test")
        self.d={}

    def run_batch(self,*responses):
        with patch.object(e,"chat",side_effect=responses):
            return e.request_edits("prompt",dict(targets=self.targets),self.result,self.d)

    def test_keys(self):
        schema=e.edit_schema(self.targets)
        self.assertEqual(set(schema["required"]),set(self.reply))
        self.assertEqual(set(schema["properties"]),set(self.reply))
        self.assertFalse(schema["additionalProperties"])
        self.assertTrue(e.valid_decisions(self.targets,self.reply))
        for k in self.reply:
            partial=self.reply.copy()
            del partial[k]
            self.assertFalse(e.valid_decisions(self.targets,partial))
        self.assertFalse(e.valid_decisions(self.targets,dict(self.reply,bad={})))
        for bad in [None,{},dict(action="keep",replacement="delete"),
                    dict(action="edit",replacement=" "),dict(action="x",replacement="")]:
            self.assertFalse(e.valid_decisions(self.targets,dict(self.reply,**{"body:0":bad})))

    def test_keep_and_delete(self):
        self.reply["body:0"]=dict(action="edit",replacement="")
        out=self.run_batch((self.reply,dict(finish_reason="stop")))
        revised=e.apply_edits(self.article,self.targets,out,self.d)
        self.assertEqual(revised["summary"],"요약")
        self.assertEqual(revised["body"].strip(),"둘째 문장이다.")
        self.assertEqual(self.d["omitted"],[])
        self.assertEqual(len(self.d["kept"]),3)

    def test_split(self):
        parts=[(dict(list(self.reply.items())[a:a+2]),dict(finish_reason="stop")) for a in (0,2)]
        out=self.run_batch((None,dict(finish_reason="length")),*parts)
        self.assertEqual(len(out["edits"]),4)
        self.assertEqual(len(self.result["usage"]),3)
        self.assertEqual([len(x["ids"]) for x in self.d["correction_calls"]],[4,2,2])

    def test_partial_failure(self):
        half=dict(list(self.reply.items())[:2])
        half["title:0"]=dict(action="edit",replacement="변경")
        out=self.run_batch((None,dict(finish_reason="length")),(half,dict(finish_reason="stop")),
                           (None,dict(finish_reason="length")))
        self.assertIsNone(out)
        self.assertEqual(self.d["applied"],[])
        self.assertEqual(len(self.result["usage"]),3)

    def test_missing_no_retry(self):
        self.assertIsNone(self.run_batch(({},dict(finish_reason="stop"))))
        self.assertTrue(self.d["correction_failed"])
        self.assertEqual(len(self.result["usage"]),1)

    @patch.dict(os.environ,{"OPENAI_API_KEY":"test"})
    def test_transport(self):
        for reason,content in [("length","{"),("stop",'{"a":1,"a":2}'),("stop","{}")]:
            obj=dict(usage=dict(total_tokens=45),choices=[dict(finish_reason=reason,message=dict(content=content))])
            with patch("editor_exam.provider_json",return_value=obj) as provider:
                value,u=e.chat("p",{},e.edit_schema(self.targets),correction=True)
                self.assertEqual(u["total_tokens"],45)
                self.assertEqual(json.loads(provider.call_args.args[0].data)["max_tokens"],6000)
                self.assertEqual(value,{} if content=="{}" else None)

    def test_qualifier(self):
        a=dict(title="중국 초등학생의 신체활동",summary="요약",body="특정 지역(둔화시) 초등학생에 한정된다.")
        r=dict(issues=[dict(severity="editorial",sentence_ids=["title:0"],detail="중국 초등학생 표본은 둔화시에서 모집")])
        t={}
        e.add_editorial(e.sentence_index(a),r,t)
        self.assertEqual(t["title:0"]["allowed_options"],["중국 둔화시 초등학생의 신체활동"])
        a["body"]="둔화시 성인과 다른 지역 초등학생을 비교했다."
        t={}
        e.add_editorial(e.sentence_index(a),r,t)
        self.assertFalse(t)

    def test_absence(self):
        a=dict(title="제목",summary="요약",body="통계량이 제시되지 않았다.")
        self.assertIn(e.ABSENCE_HINT,e.check_groups(a))
        a["body"]="제공된 발췌에서는 통계량이 제시되지 않았다."
        self.assertNotIn(e.ABSENCE_HINT,e.check_groups(a))
