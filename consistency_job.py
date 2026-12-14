"""Isolated #39 passage comparison, two slots, no retries."""
import hashlib,json,logging,os,threading
from psycopg.types.json import Jsonb
import review_consistency as c
import editor_engine as e

EXPECTED={"360":"aa503dd5ca3782ad19fc45734ad0a60a40eb5d26f9faa3829292d50349aa68a4","364":"441998cb2f5af372b565d9223140d1b338996e1fbe90d2a5dff1add48d0a08a1","365":"090d07aeed61db45d3a32985cf235c5fd385ddffc6371e84298aa188e209c1ab","378":"736fea65c9fbb796cf4c1c85963f65d84a2ec1589b8b75a7e686d0d4e6416497","386":"f5153fd8e416b16a3e157cb7942a558b0f29a36019878c32e536e48ab4dc1b5e"}
CHANGES={
378:{
791:"중국 동부 4개 대학 학부생의 신체활동 점수가 높을수록 수면의 질이 좋음을 뜻하는 낮은 PSQI 점수가 관찰됐다.",
861:"신체활동 증가가 PSQI 점수 하락에 앞설까, 아니면 PSQI 점수 하락이 신체활동 증가에 앞설까?",
1099:"후속 연구에서는 신체활동 점수와 PSQI 점수를 반복 측정해 어느 쪽의 변화가 먼저 나타나는지 비교해 볼 것을 제안한다.",
1163:"이때 부정적 주의 편향과 취침 미루기의 변화도 함께 살펴보되, 시간 순서만으로 인과관계를 확정할 수는 없다.",
1209:""},
386:{230:"근거의 상당수는 즉각적인 판단이나 자기보고 반응 또는 EFL 환경 밖의 집단을 다뤘다. 이 리뷰는 이모지 해석이 문화와 친숙도, 메시지 목적, 발신자 정체성, 관계 이력에 따라 달라질 수 있다고 제안한다."}}
def rewrite(cid,t):
    if t["sha"]!=EXPECTED[str(cid)]:raise ValueError("input drift")
    a=dict(t["article"])
    index=e.sentence_index(a)
    for pos,new in sorted(CHANGES[cid].items(),reverse=True):
        _,lo,hi,_=index[f"body:{pos}"]
        a["body"]=a["body"][:lo]+new+a["body"][hi:]
    a["body"]=a["body"].rstrip()
    payload=json.loads(t["wire"])
    data=json.loads(payload["messages"][0]["content"])
    new=e.review_payload(a,t["refs"],data["category"],data["query"],t["previous"])
    check=json.loads(new["messages"][0]["content"])
    for k in ("sentences","article_metadata"):data[k]=check[k]
    payload["messages"][0]["content"]=json.dumps(data,ensure_ascii=False)
    if payload!=new:raise ValueError("review drift")
    new["max_tokens"]=16000
    wire=json.dumps(new).encode()
    return dict(t,article=a,wire=wire,sha=hashlib.sha256(wire).hexdigest())
def measure(t):
    review,usage,model=e.request_review(json.loads(t['wire']),t['article'],t['refs'],retry=False)
    e.track_findings(review,t['article'],t['refs'],t['previous'],t['revision'])
    passed=e.validate_claude_review(review,t['refs'])
    return dict(sha=t['sha'],model=model,passed=passed,supported=review['supported'],scores=review['scores'],
                on_topic=review['on_topic'],usage=usage,issues=review['issues'],
                sentences={k:v[3] for k,v in e.sentence_index(t['article']).items()})
def run(connect):
    with connect() as db:
        db.execute("SET TRANSACTION READ ONLY")
        tasks=c.prepare(db.execute("""SELECT id,category,result FROM editorial_cycles
            WHERE result->>'job_id'='39' AND status='completed' AND id=ANY(%s)""",(list(c.IDS),)))
    trials={i:rewrite(i,tasks[i]) for i in CHANGES}
    for cid,t in trials.items():
        with connect() as db:
            if db.execute("SELECT 1 FROM editor_jobs WHERE state in ('queued','running')").fetchone():return
            db.execute("CREATE TABLE IF NOT EXISTS audit39_r7 (id int PRIMARY KEY CHECK(id in (378,386)),state text,payload jsonb)")
            if not db.execute("INSERT INTO audit39_r7 VALUES (%s,'pending',%s) ON CONFLICT DO NOTHING RETURNING id",(cid,Jsonb({'sha':t['sha']}))).fetchone():
                if db.execute("SELECT state FROM audit39_r7 WHERE id=%s",(cid,)).fetchone()[0]!='done':return
                continue
        try:state,row='done',measure(t)
        except Exception as err:state,row='held',dict(error=type(err).__name__)
        with connect() as db:
            db.execute("UPDATE audit39_r7 SET state=%s,payload=payload||%s WHERE id=%s",(state,Jsonb(row),cid))
        if state!='done':return
def start(connect):
    if os.getenv("RENDER_SERVICE_ID")!="srv-dcebist9el5s73a5r09g":return
    def job():
        try:run(connect)
        except Exception as e:logging.error("Experiment 39 held: %s",type(e).__name__)
    threading.Thread(target=job,daemon=True,name="consistency39").start()
