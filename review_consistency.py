"""Read-only #39 repeatability experiment. Default: prepare only, zero model calls."""
import argparse, hashlib, json, os
from collections import Counter
from pathlib import Path
import psycopg
import editor_engine as engine

IDS=(365,378,386,360,364)
ORDER=IDS*3

def prepare(rows):
    tasks={}
    for cid,category,r in rows:
        if cid not in IDS or cid in tasks:raise ValueError("Unexpected article")
        article,refs=r["article"],r["sources"]
        history=r["review_history"]
        if not refs or not r["query"] or not history:raise ValueError("Missing inputs")
        last=history[-1]
        if last["sentence_snapshot"]!={k:v[3] for k,v in engine.sentence_index(article).items()}:
            raise ValueError("Final article differs from review snapshot")
        prior=next((h["review"] for h in history if h["round"]==last["round"]-1),{})
        prev=[i for i in prior.get("issues",[]) if i.get("issue_id")]
        payload=engine.review_payload(article,refs,category,r["query"],prev)
        if payload["model"]!=r["review_model"]:raise ValueError("Reviewer model changed")
        wire=json.dumps(payload).encode()
        tasks[cid]=dict(wire=wire,sha=hashlib.sha256(wire).hexdigest(),article=article,
                        refs=refs,previous=prev,revision=last["round"],original=r["passed"])
    if set(tasks)!=set(IDS):raise ValueError("Missing articles")
    return tasks

def measure(t):
    review,usage,model=engine.request_review(json.loads(t["wire"]),t["article"],t["refs"],retry=False)
    engine.track_findings(review,t["article"],t["refs"],t["previous"],t["revision"])
    passed=engine.validate_claude_review(review,t["refs"])
    issues=[i for i in review["issues"] if i["severity"] in ("critical","caution")]
    return dict(sha=t["sha"],model=model,passed=passed,supported=review["supported"],
                originality=review["scores"]["originality"],usage=usage,original=t["original"],
                issues=[{k:i.get(k) for k in ("severity","sentence_ids","basis","error_type","status")} for i in issues])

def summarize(rows):
    if [r["id"] for r in rows]!=list(ORDER):raise ValueError("Incomplete or out-of-order experiment")
    report={}
    for cid in IDS:
        batch=[r for r in rows if r["id"]==cid]
        if len({r["sha"] for r in batch})!=1:raise ValueError("Input changed")
        counts=Counter()
        for r in batch:
            counts.update({key for issue in r["issues"] for key in issue.get("sentence_ids") or []})
        report[cid]=dict(original=batch[0]["original"],sentence_hits=dict(counts),
            unlinked=[sum(not i.get("sentence_ids") for i in r["issues"]) for r in batch])
        for field in ("passed","supported","originality"):
            values=[r[field] for r in batch]
            report[cid][field]=values
            report[cid][field+"_stable"]=len(set(values))==1
    return report

def run(tasks,folder):
    folder=Path(folder)
    folder.mkdir(mode=0o700,exist_ok=True)
    rows=[]
    # Exclusive reservation before the request. Never repeat an ambiguous paid call.
    for n,cid in enumerate(ORDER):
        path=folder/f"{n:02d}.json"
        marker=path.with_suffix(".pending")
        if path.exists():
            row=json.loads(path.read_text())
            if row["id"]!=cid or row["sha"]!=tasks[cid]["sha"]:raise ValueError("Input changed")
        else:
            with marker.open("x") as f:f.write(tasks[cid]["sha"])
            row=dict(id=cid,**measure(tasks[cid]))
            marker.write_text(json.dumps(row,ensure_ascii=False))
            marker.replace(path)
        rows.append(row)
    return summarize(rows)

def assessment(report):
    """Exploratory flags, never a publishing decision."""
    if set(report)!=set(IDS):raise ValueError("All five articles required")
    controls=[i for i in (360,364) if not all(report[i]["passed"])]
    mixed=[i for i in IDS if not report[i]["passed_stable"]]
    hits=[v for r in report.values() for v in r["sentence_hits"].values()]
    once=hits.count(1)
    missing=sum(sum(r["unlinked"]) for r in report.values())
    flags=[]
    if controls:flags.append("대조군 재현 실패")
    if len(mixed)>=2:flags.append("두 편 이상 통과 판정 변동")
    if hits and 2*once>=len(hits):flags.append("한 번만 지적된 문장 50% 이상")
    return dict(label="검수 단독 판정",control_failures=controls,mixed=mixed,
                all_three_failed_controls=[i for i in controls if not any(report[i]["passed"])],
                originality_changes=[i for i in IDS if not report[i]["originality_stable"]],
                supported_changes=[i for i in IDS if not report[i]["supported_stable"]],
                once=once,distinct_sentences=len(hits),once_ratio=once/len(hits) if hits else None,
                unlinked_issues=missing,flags=flags,
                status="불안정 신호" if flags else "판정 보류" if missing or not hits else "경보 기준 미해당")

def export(folder):
    folder=Path(folder)
    rows=[json.loads((folder/f"{n:02d}.json").read_text()) for n in range(len(ORDER))]
    report=summarize(rows)
    result=dict(assessment=assessment(report),articles=report,
                inputs={r["id"]:r["sha"] for r in rows},usage=[r.get("usage",{}) for r in rows])
    raw=json.dumps(result,ensure_ascii=False,indent=2)
    tmp=folder/"summary.json.tmp"
    tmp.write_text(raw,encoding="utf-8")
    tmp.replace(folder/"summary.json")
    return raw

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument("--paid-15",action="store_true")
    mode.add_argument("--summary-only",action="store_true")
    args=parser.parse_args()
    folder=Path.home()/".life-os-review-39"
    if args.summary_only:
        print(export(folder))
        raise SystemExit
    with psycopg.connect(os.environ["DATABASE_URL"],connect_timeout=8) as db:
        db.execute("SET TRANSACTION READ ONLY")
        tasks=prepare(db.execute("""SELECT id,category,result FROM editorial_cycles
            WHERE result->>'job_id'='39' AND status='completed' AND id=ANY(%s)""",(list(IDS),)))
    if not args.paid_15:print({cid:t["sha"] for cid,t in tasks.items()})
    if args.paid_15:
        if not os.getenv("ANTHROPIC_API_KEY"):raise SystemExit("Missing provider key")
        run(tasks,folder)
        print(export(folder))
