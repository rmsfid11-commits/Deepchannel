"""Reader-facing guidance. Anchors are navigation aids, never verdicts."""
import re

CHECKS = {
    '읽을 이유': '첫 부분에서 독자가 품을 구체적인 의문과 끝까지 읽고 새로 알게 될 차이가 있는가? 제목의 약속을 본문에서 풀어라.',
    '화자와 지시 대상': '대사마다 말하는 이, 듣는 이, 기다리는 답의 주인과 관계를 앞 문맥으로 구별할 수 있는가? 실제 발언·상상·회상과 시점 전환을 구별하라.',
    '감정의 호흡': '중요한 말 직후 감정을 건너뛰거나 지나치게 함축해 독자가 몇 번씩 되읽어야 하는가? 앞서 나온 행동이나 짧은 반응으로 빠진 연결만 보여라.',
    '연구로의 전환': '각 연구 직전에 독자에게 어떤 의문이 남았는가? 장면과 연구가 멀면 짧은 한 문단으로 그 의문이 생기는 과정을 잇고, 결과 뒤에 처음 질문으로 돌아가라. 주제만 비슷한 연구는 덜어라.',
    '결말의 여운': '처음의 구체적인 말이나 장면을 다시 볼 때 의미가 달라지는가? 이미 전달된 감정을 해설하거나 새 교훈을 붙이지 마라. 너와 우리처럼 말 한마디의 차이가 의미를 전하면 거기서 멈춰라.',
}
GUIDE = '\n' + '\n'.join(f'[{k}] {v}' for k,v in CHECKS.items()) + """
담백한 한국어로 문장 길이와 호흡을 조절하라. 사실 전달에 불필요한 감상·비유·문답을 강요하지 마라.
연구로 바로 시작하는 설명문도 허용한다. 예시의 단어, 정해진 문단 수나 감성적인 결말은 요구하지 않는다.
실험이 측정한 것과 필자의 해석을 구분하고, 일반 연구로 특정 인물의 속마음을 단정하지 마라. 근거와 한계는 생략하지 마라.
"""
WRITE = GUIDE + """집필 전 독자가 읽을 이유와 마지막에 남을 발견을 정하되 계획을 출력하지 마라.
초안을 처음 읽는 사람처럼 대화 직전과 연구가 처음 등장하는 문장에서 멈춰 필요한 단서가 이미 나왔는지 확인하고 고쳐라.
실제 자료에 없는 인물·경험·대사를 짓지 마라. 단서가 없으면 표현을 좁히거나 생략하라.
"""
REVIEW = GUIDE + """reading_flow는 본문의 문단 시작과 재독할 후보 문장 ID다. 후보 유무로 판단하지 말고 전체 맥락을 읽어라.
문맥상 충분한 연결이나 의도적인 여백은 지적하지 마라. 서사 문제는 narrative 평가에 반영하고 사실 교정에서 제외하라.
"""
INDEPENDENT = REVIEW + """순수 편집 문제는 severity와 basis 모두 editorial, error_type 기타·불명이다. supported와 정확성은 바꾸지 마라.
문제 문장만 sentence_ids에 넣고 detail에는 [항목명], 앞 단서의 ID 또는 없음, 독자가 막힐 이유, 최소 수정 한 가지를 적어라.
연구 전환이 끊기면 장면이 남긴 질문과 실제 측정 질문을 대조하라. 과장된 인과나 사실 왜곡은 편집 의견으로 낮추지 마라.
"""
STUDY = re.compile(r'연구진|연구자|연구에서|실험에서|논문에서|심리학자|발표된 (?:두 |세 )?(?:연구|실험)')
QUOTE = re.compile(r'["“「『]')

def anchors(index, body):
    # Keep IDs from sentence_index, including when quoted words recur.
    result = {'paragraphs': [], 'dialogue': [], 'research': []}
    last = 0
    for sid,(field,start,end,line) in index.items():
        if field != 'body':
            continue
        if not last or '\n' in body[last:start]:
            result['paragraphs'].append(sid)
        if QUOTE.search(line):
            result['dialogue'].append(sid)
        if STUDY.search(line):
            result['research'].append(sid)
        last = end
    return result
