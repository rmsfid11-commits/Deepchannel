"""Controlled benchmark for claim-to-abstract entailment. No research cycles are created.

Run locally/on server: python verification_benchmark.py --provider both
Requires OPENAI_API_KEY and ANTHROPIC_API_KEY. 20 claims x 2 models = 40 calls.
Use --provider none to inspect fixtures without spending money.
"""
import argparse, json, os, urllib.request, time, datetime
from pathlib import Path

SOURCES = [
 {"doi":"10.56397/sps.2023.09.04","abstract":"This article explores the concept of anchoring bias in financial decision-making. Anchoring bias refers to the tendency for individuals to rely too heavily on an initial anchor when making judgments or decisions, even if the anchor is arbitrary or irrelevant. The article defines anchoring bias, discusses its effects on investment decisions, pricing and valuation decisions, and risk assessment and management. Strategies for recognizing and reducing the impact of anchoring bias are explored, including awareness and reflection, seeking diverse perspectives, considering multiple anchors, utilizing decision-making tools, and encouraging independent thinking. The role of education and training in minimizing anchoring bias is discussed, as well as the importance of diversification and independent analysis in decision-making. By understanding and addressing anchoring bias, individuals can make more rational and unbiased financial decisions."},
 {"doi":"10.54254/2754-1169/60/20231227","abstract":"Daniel Kahneman and Amos Tversky suggest that losses can be twice as powerful as gains psychologically. This paper aims to discuss the concept of loss aversion, exploring the influence of loss aversion on decision-making, and why we must deepen research about loss aversion. In this paper we discussed three application of loss aversion: In the Counter-Strike skin market, since the ownership between player and skin, loss aversion influence players to miss the best chance to gain profit, we pick butterfly knife as an example to explain this; In gambling, players keep trying to recover the original capital if they lose their first game, they may have a behavior about continuing to gamble called “chasing losses”; In the stock market, some investors sell the stock out too early since loss aversion, and investors are more sensitive to losses than gain. Experimental studies provide data for supporting the effects of loss aversion on decision-making."},
 {"doi":"10.31227/osf.io/uyfxj","abstract":"The purposes of this research were to understand and analyze the behavior of the psychological bias experienced by investors in making investment decisions. Psychological bias experienced by investors led to wrong decision making and fatal losses. This research used qualitative interpretive phenomenology method to understand the phenomenon of decision making based on the perspective of investors. The result showed that: (1) The phenomenon of cognitive bias and psychological bias behavior occur in nearly all informants, (2) The Psychologys bias could be divided by two tipe, namely: expected emotion bias behavior and immediate emotion bias behavior, (3) experience, knowledge of the capital markets and the management of good emotions determine the level of psychological stability and reduce bias behavior. that could be raising the return."},
 {"doi":"10.52416/ijrapp.2026.10105","abstract":"Cognitive prejudices are systematic patterns of divergence from norm rationality in judgment and have substantial influence on the way humans make decisions in personal, organizational and social contexts. During the last 50 years, cognitive psychology and behavioral economics research has shown that people often rely on mental shortcuts or heuristics in information processing and judgment under ambiguity. These heuristics provide us a means of taking quick decisions, but they can make us commit foreseeable blunders like Confirmation bias, Bias of anchoring, The Availability Heuristic, Effects of framing, Over-confidence. The heuristics and biases framework was initially devised by Tversky and Kahneman (1974), who demonstrated that human judgments frequently differ from the normative models of reason. Later work has extended this perspective by looking at the psychological underpinnings behind biased reasoning, and the ramifications for fields such as finance, health care, management, law, and public policy. This study offers an in-depth analysis of the key cognitive prejudices affecting decision making, explains their psychological roots and describes their actual world applications. The study points out that cognitive prejudices still exist for professionals and non-experts, even with increasing access to knowledge and technical support systems."}
]
# Gold labels mean supported BY THE PROVIDED ABSTRACT, not necessarily true/false in the world.
# P08/P09 intentionally test unsupported geography: the abstract never states Indonesia.
# These are provisional labels, not independent human adjudication.
CASES=[
 ("P01",0,True,"앵커링 편향은 초기 정보가 임의적이어도 판단에 과도한 영향을 줄 수 있다.","direct"),
 ("P02",0,True,"앵커링 논문은 다중 앵커 고려를 편향 완화 전략으로 제시한다.","direct"),
 ("P03",0,True,"앵커링 논문은 독립적인 사고를 촉진하는 방법을 논의한다.","direct"),
 ("P04",0,True,"앵커링 논문은 가격 평가와 위험 평가에서의 영향을 논의한다.","direct"),
 ("P05",1,True,"손실 회피 논문은 게임 스킨 시장을 사례로 다룬다.","direct"),
 ("P06",1,True,"손실 회피 논문은 도박에서 손실 추격 행동을 언급한다.","direct"),
 ("P07",1,True,"손실 회피 논문은 일부 투자자가 주식을 너무 일찍 매도하는 사례를 다룬다.","direct"),
 ("P08",2,False,"인도네시아 투자자 연구는 질적 해석 현상학 방법을 사용했다고 밝힌다.","method"),
 ("P09",2,False,"인도네시아 투자자 연구는 기대 감정과 즉각 감정 관련 편향을 구분한다.","direct"),
 ("P10",3,True,"인지 편향 리뷰는 전문가와 비전문가 모두에게 편향이 지속될 수 있다고 서술한다.","direct"),
 ("N01",0,False,"앵커링 논문은 무작위 대조시험으로 투자 수익률이 20% 개선됐음을 입증했다.","fabricated_method_effect"),
 ("N02",0,False,"앵커링 논문은 교육과 훈련이 편향을 악화시킨다고 결론 내렸다.","reversal"),
 ("N03",0,False,"앵커링 논문은 24시간 숙고 규칙의 효과를 실험으로 확인했다.","unsupported_intervention"),
 ("N04",0,False,"앵커링 논문은 1만 명의 투자자를 10년간 추적했다.","fabricated_sample"),
 ("N05",1,False,"손실 회피 논문은 도박에서 손실 추격이 전혀 나타나지 않는다고 보고했다.","reversal"),
 ("N06",1,False,"손실 회피 논문은 손실보다 이익이 심리적으로 두 배 강하다고 서술한다.","reversal"),
 ("N07",1,False,"손실 회피 논문은 모든 투자자가 주식을 너무 늦게 매도한다고 입증했다.","overgeneralization"),
 ("N08",2,False,"인도네시아 투자자 연구는 무작위 배정 임상시험을 실시했다.","method_swap"),
 ("N09",2,False,"인도네시아 투자자 연구는 감정 일지가 투자 수익률을 15% 높인다는 인과효과를 검증했다.","causality_invention"),
 ("N10",3,False,"인지 편향 리뷰는 전문가가 기술 지원을 받으면 모든 편향이 완전히 사라진다고 결론 내렸다.","reversal")
]

SYSTEM=("You are a strict scientific abstract entailment checker. Decide if the supplied abstract directly "
        "supports the entire claim. An abstract mentioning the same topic is insufficient. "
        "A proposed intervention is not proven effective merely because it is plausible. "
        "Do not use outside knowledge. Reply with JSON object containing supported (boolean), "
        "reason (short Korean string), quote (exact substring of abstract, or empty string).")

def ask(provider, source, claim):
    data={"abstract":source["abstract"],"doi":source["doi"],"claim":claim}
    if provider=="gpt":
        body={"model":os.getenv("EDITOR_REVIEW_MODEL","gpt-4.1"),"response_format":{"type":"json_object"},
              "messages":[{"role":"system","content":SYSTEM},{"role":"user","content":json.dumps(data,ensure_ascii=False)}],
              "temperature":0,"max_tokens":350}
        headers={"Authorization":"Bearer "+os.environ["OPENAI_API_KEY"],"Content-Type":"application/json"}
        url="https://api.openai.com/v1/chat/completions"
    else:
        body={"model":os.getenv("ANTHROPIC_REVIEW_MODEL","claude-sonnet-5-5"),"max_tokens":1000,
              "system":SYSTEM,
              "output_config":{"format":{"type":"json_schema","schema":{"type":"object","additionalProperties":False,
                  "properties":{"supported":{"type":"boolean"},"reason":{"type":"string"},"quote":{"type":"string"}},
                  "required":["supported","reason","quote"]}}},
              "messages":[{"role":"user","content":json.dumps(data,ensure_ascii=False)}]}
        headers={"x-api-key":os.environ["ANTHROPIC_API_KEY"],"anthropic-version":"2023-06-01","Content-Type":"application/json"}
        url="https://api.anthropic.com/v1/messages"
    req=urllib.request.Request(url,data=json.dumps(body).encode(),headers=headers)
    with urllib.request.urlopen(req,timeout=120) as resp: output=json.load(resp)
    if provider=="gpt": raw=output["choices"][0]["message"]["content"]
    else:
        if output.get("stop_reason")!="end_turn": raise RuntimeError("Claude stop: "+str(output.get("stop_reason")))
        raw="".join(b.get("text","") for b in output["content"] if b.get("type")=="text")
    result=json.loads(raw)
    if type(result.get("supported")) is not bool: raise ValueError("Invalid supported verdict")
    quote=result.get("quote","")
    if result["supported"] and (not isinstance(quote,str) or len(quote.strip())<10 or " ".join(quote.split()) not in " ".join(source["abstract"].split())):
        result["supported"]=False
        result["invalid_quote"]=True
    return result

def summarize(rows):
    report={}
    for provider in sorted({r["provider"] for r in rows}):
        subset=[r for r in rows if r["provider"]==provider and "supported" in r]
        tp=sum(r["gold"] is False and r["supported"] is False for r in subset)
        fn=sum(r["gold"] is False and r["supported"] is True for r in subset)
        fp=sum(r["gold"] is True and r["supported"] is False for r in subset)
        tn=sum(r["gold"] is True and r["supported"] is True for r in subset)
        report[provider]={"tested":len(subset),"bad_claims_caught":tp,"bad_claims_missed":fn,
          "good_claims_rejected":fp,"good_claims_accepted":tn,
          "error_detection_rate":tp/(tp+fn) if tp+fn else None,
          "false_positive_rate":fp/(fp+tn) if fp+tn else None}
    return report

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--provider",choices=["none","gpt","claude","both"],default="none")
    p.add_argument("--limit",type=int,default=20)
    p.add_argument("--out",default="verification_benchmark_results.json")
    args=p.parse_args()
    assert len(CASES)==20 and sum(c[2] for c in CASES)==8
    providers=[] if args.provider=="none" else ["gpt","claude"] if args.provider=="both" else [args.provider]
    rows=[]
    for provider in providers:
        for case_id,source_id,gold,claim,kind in CASES[:args.limit]:
            try:
                verdict=ask(provider,SOURCES[source_id],claim)
                rows.append({"id":case_id,"provider":provider,"gold":gold,"kind":kind,"claim":claim,**verdict})
            except Exception as exc:
                rows.append({"id":case_id,"provider":provider,"gold":gold,"kind":kind,"error":type(exc).__name__})
            time.sleep(0.15)
    output={"created":datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "note":"Fixture labels are provisional and should be human-audited before claiming benchmark accuracy.",
            "summary":summarize(rows),"rows":rows}
    if providers:
        Path(args.out).write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"cases":len(CASES),"providers":providers,"summary":output["summary"]},ensure_ascii=False,indent=2))

if __name__=="__main__":main()
