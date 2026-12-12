import os,json,sqlite3,urllib.request,urllib.parse,re,hmac
from datetime import datetime,timezone,timedelta
from flask import Flask,request,jsonify,Response
app=Flask(__name__)
DB=os.getenv('DB_PATH','channels.db')
@app.before_request
def auth():
    p=os.getenv('APP_PASSWORD')
    a=request.authorization
    if not p:return Response('APP_PASSWORD required',503)
    if not a or not hmac.compare_digest((a.username or '').encode(),b'admin') or not hmac.compare_digest((a.password or '').encode(),p.encode()):
        return Response('Login required',401,{'WWW-Authenticate':'Basic realm="DeepChannel"'})
    if request.method=='POST' and request.headers.get('Sec-Fetch-Site')=='cross-site':return Response('Forbidden',403)
def api(resource,**params):
    params['key']=os.environ['YOUTUBE_API_KEY']
    with urllib.request.urlopen('https://www.googleapis.com/youtube/v3/'+resource+'?'+urllib.parse.urlencode(params),timeout=20) as r:return json.load(r)
@app.get('/')
def home():return app.send_static_file('index.html')
@app.after_request
def headers(response):
    response.headers['Cache-Control']='no-store'
    response.headers['X-Content-Type-Options']='nosniff'
    return response
@app.post('/collect')
def collect():
    raw=str((request.get_json(silent=True) or {}).get('channel','')).strip().rstrip('/')
    m=re.search(r'(?:^|/)@([^/?#]+)',raw); c=re.search(r'(?:^|/channel/)(UC[\w-]+)',raw)
    if not (m or c):return jsonify(error='채널 @핸들 또는 주소를 입력하세요.'),400
    days=(request.get_json(silent=True) or {}).get('days',0)
    if days not in (0,30,90,365):return jsonify(error='잘못된 기간'),400
    cutoff=(datetime.now(timezone.utc)-timedelta(days=days)).isoformat() if days else ''
    try:
        ch=api('channels',part='snippet,contentDetails',**({'forHandle':m[1]} if m else {'id':c[1]}))['items'][0]
        pid=ch['contentDetails']['relatedPlaylists']['uploads']; rows={}; token=None
        while True:
            p=api('playlistItems',part='snippet,contentDetails',playlistId=pid,maxResults=50,**({'pageToken':token} if token else {}))
            for v in p['items']:
                s=v['snippet']; vid=v['contentDetails']['videoId']; rows[vid]={'id':vid,'title':s['title'],'date':v['contentDetails'].get('videoPublishedAt',s.get('publishedAt','')),'url':'https://www.youtube.com/watch?v='+vid}
            token=p.get('nextPageToken')
            if not token:break
        result={'name':ch['snippet']['title'],'id':ch['id'],'videos':sorted(rows.values(),key=lambda x:x['date'],reverse=True)}
        if cutoff:result['videos']=[v for v in result['videos'] if v['date'][:10]>=cutoff[:10]]
        result['days']=days
        return jsonify(result)
    except Exception as e:return jsonify(error='수집 실패: '+type(e).__name__+' (API 키, 할당량, 채널 주소 확인)'),502
@app.get('/saved')
def saved():
    with sqlite3.connect(DB) as db:
        db.execute('DROP TABLE IF EXISTS channels')
    return jsonify([])

# Personal library: single-user authenticated storage, revision checked.
import psycopg
from psycopg.types.json import Jsonb
app.config['MAX_CONTENT_LENGTH']=6*1024*1024
def library_db():
    return psycopg.connect(os.environ['DATABASE_URL'],connect_timeout=8)
@app.route('/library',methods=['GET','POST'])
def library():
    try:
        with library_db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS lifeos_library (id integer PRIMARY KEY, revision bigint NOT NULL, records jsonb NOT NULL)")
            db.execute("INSERT INTO lifeos_library VALUES (1,0,'[]'::jsonb) ON CONFLICT DO NOTHING")
            if request.method=='GET':
                rev,rows=db.execute("SELECT revision,records FROM lifeos_library WHERE id=1").fetchone()
                return jsonify(revision=rev,records=rows)
            if request.headers.get('Origin') and request.headers['Origin']!='https://deepchannel.onrender.com':
                return jsonify(error='Origin rejected'),403
            p=request.get_json(silent=True)
            if not isinstance(p,dict):return jsonify(error='Invalid payload'),400
            rows=p.get('records');rev=p.get('revision')
            if type(rev) is not int or not isinstance(rows,list) or len(rows)>10000:return jsonify(error='Invalid records'),400
            ids=set()
            for x in rows:
                if not isinstance(x,dict) or not all(isinstance(x.get(k),str) for k in ('id','title','body','action','source','cat','state','date')) or type(x.get('priority')) is not int or not 1<=x['priority']<=5 or x['id'] in ids or (x['source'] and not re.match(r'^https?://',x['source'],re.I)):
                    return jsonify(error='Invalid record'),400
                ids.add(x['id'])
            result=db.execute("UPDATE lifeos_library SET records=%s,revision=revision+1 WHERE id=1 AND revision=%s RETURNING revision",(Jsonb(rows),rev)).fetchone()
            if not result:return jsonify(error='다른 기기에서 변경되었습니다. 새로고침 후 다시 시도하세요.'),409
            return jsonify(revision=result[0])
    except Exception:
        app.logger.warning('Library database unavailable')
        return jsonify(error='데이터베이스 연결 실패'),503

# Editorial archive, separate from personal notes.
@app.route('/editions',methods=['GET','POST'])
def editions():
    try:
        with library_db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS lifeos_editions (day date PRIMARY KEY, articles jsonb NOT NULL)")
            db.execute("INSERT INTO lifeos_editions(day,articles) VALUES (%s,%s) ON CONFLICT DO NOTHING",('2026-12-12',Jsonb(json.loads("[{\"title\":\"목표를 잃어도 삶의 방향을 잃을 필요는 없다\",\"cat\":\"자아·정체성\",\"summary\":\"자율성, 유능감, 관계성을 중심으로 삶의 방향을 재설계한다.\",\"body\":\"자기결정성이론은 자율성, 유능감, 관계성을 기본 심리 욕구로 설명한다. 특정 목표를 달성하는 것과 자신이 가치 있게 여기는 삶을 사는 것은 구분할 필요가 있다.\\n실천: 이번 주 스스로 선택할 행동, 성장시킬 능력, 돌볼 관계를 하나씩 정해 보자.\\n한계: 이 이론만으로 개인의 상실이나 심리적 어려움을 모두 설명할 수는 없다.\",\"source\":\"https://doi.org/10.1037/0003-066X.55.1.68\"},{\"title\":\"40권을 읽는 사람과 40권을 이해하는 사람\",\"cat\":\"지식·학습\",\"summary\":\"반복 읽기보다 기억에서 꺼내는 연습과 분산 학습을 활용한다.\",\"body\":\"Dunlosky 등의 학습기법 검토는 연습 시험과 분산 학습의 활용도를 높게 평가했다. 책을 덮고 핵심 내용을 자신의 말로 설명하는 습관을 만들어 보자.\\n실천: 독서 직후 세 가지 핵심을 기록하고 다음 날 책을 보지 않고 회상한다.\\n한계: 기억력 향상이 반드시 깊은 이해나 판단력 향상을 보장하지는 않는다.\",\"source\":\"https://doi.org/10.1177/1529100612453266\"},{\"title\":\"의지력 대신 행동의 조건을 설계하라\",\"cat\":\"행동·실행\",\"summary\":\"언제 어디서 무엇을 할지 미리 정하는 조건부 실행 계획.\",\"body\":\"실행 의도는 특정 상황과 행동을 연결하는 계획이다. 막연하게 운동하겠다고 결심하는 대신 퇴근 후 운동복으로 갈아입으면 10분 걷겠다고 정하는 방식이다.\\n실천: 오늘 한 가지 행동을 만약 X라면 Y를 한다는 문장으로 작성한다.\\n한계: 환경적 제약이나 지나치게 어려운 목표까지 해결하는 것은 아니다.\",\"source\":\"https://doi.org/10.1016/S0065-2601(06)38002-1\"},{\"title\":\"첫 번째 고객을 찾고 제품을 만들어라\",\"cat\":\"사업·수익 파이프라인\",\"summary\":\"소상공인의 반복 업무를 해결하는 작은 서비스의 수요부터 검증한다.\",\"body\":\"시장조사와 경쟁 분석은 사업 아이디어의 수요와 대안을 파악하는 출발점이다. AI를 활용한 카페 홍보물 제작이나 주문 관리 지원을 작은 유료 실험으로 검토할 수 있다.\\n실천: 잠재 고객 세 명에게 현재 업무의 불편과 기존 지출을 질문한다. 개발 전 유료 시험 의향을 확인한다.\\n한계: 인터뷰의 긍정적 반응은 실제 결제를 보장하지 않는다. 이는 사업 가설이다.\",\"source\":\"https://www.sba.gov/business-guide/plan-your-business/market-research-competitive-analysis\"},{\"title\":\"우리는 시간이 부족한 것인가, 시간을 잃어버리는 것인가\",\"cat\":\"철학·인생\",\"summary\":\"세네카의 시간에 관한 철학을 일상에 적용한다.\",\"body\":\"세네카는 인생의 짧음에 관하여에서 삶의 길이뿐 아니라 시간을 어떻게 사용하는지에 주목한다.\\n실천: 하루의 시간을 의무, 회복, 스스로 선택한 활동으로 나누어 돌아본다.\\n한계: 철학적 관점이며 실증 연구 결과는 아니다. 휴식이나 생계에 필요한 시간을 낭비로 간주할 필요는 없다.\",\"source\":\"https://en.wikisource.org/wiki/On_the_Shortness_of_Life\"}]"))))
            # Import reviewed editions shipped with the deployment.
            from pathlib import Path
            for path in sorted((Path(__file__).parent/'editions').glob('*.json')):
                try:
                    issue=json.loads(path.read_text(encoding='utf-8'))
                    day=issue['day']; articles=issue['articles']
                    datetime.strptime(day,'%Y-%m-%d')
                    cats=('자아·정체성','사고·인지','행동·실행','경제·투자','지식·학습','철학·인생','인간관계','감정·내면','시간·생산성','건강·생활','사업·수익 파이프라인','기술·혁신')
                    if not isinstance(articles,list) or not 1<=len(articles)<=7:continue
                    if not all(isinstance(a,dict) and all(isinstance(a.get(k),str) and 0<len(a[k])<=12000 for k in ('title','cat','summary','body','source')) and a['cat'] in cats and re.match(r'^https?://',a['source'],re.I) for a in articles):continue
                    with db.transaction():
                        db.execute("INSERT INTO lifeos_editions(day,articles) VALUES (%s,%s) ON CONFLICT DO NOTHING",(day,Jsonb(articles)))
                except Exception:
                    app.logger.warning('Edition import skipped')
            if request.method=='GET':
                return jsonify(editions=[{'day':str(day),'articles':articles} for day,articles in db.execute("SELECT day,articles FROM lifeos_editions ORDER BY day DESC LIMIT 30").fetchall()])
            if request.headers.get('Origin') and request.headers['Origin']!='https://deepchannel.onrender.com':
                return jsonify(error='Origin rejected'),403
            p=request.get_json(silent=True)
            if not isinstance(p,dict):return jsonify(error='Invalid payload'),400
            day=p.get('day'); articles=p.get('articles')
            try: datetime.strptime(day,'%Y-%m-%d')
            except (ValueError,TypeError):return jsonify(error='날짜 오류'),400
            if not isinstance(articles,list) or not 1<=len(articles)<=7:return jsonify(error='기사 1~7개 필요'),400
            cats=('자아·정체성','사고·인지','행동·실행','경제·투자','지식·학습','철학·인생','인간관계','감정·내면','시간·생산성','건강·생활','사업·수익 파이프라인','기술·혁신')
            for a in articles:
                if not isinstance(a,dict) or not all(isinstance(a.get(k),str) and 0<len(a[k])<=12000 for k in ('title','cat','summary','body','source')) or a['cat'] not in cats or not re.match(r'^https?://',a['source'],re.I):
                    return jsonify(error='기사 필드 또는 출처 오류'),400
            result=db.execute("INSERT INTO lifeos_editions(day,articles) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING day",(day,Jsonb(articles))).fetchone()
            if not result:return jsonify(error='이미 발행된 날짜입니다.'),409
            return jsonify(ok=True)
    except Exception:
        app.logger.warning('Edition storage unavailable')
        return jsonify(error='신문 저장소 연결 실패'),503

@app.route('/article-feedback',methods=['GET','POST'])
def article_feedback():
    try:
        with library_db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS lifeos_feedback (day date NOT NULL, idx integer NOT NULL, state text NOT NULL, rating integer, PRIMARY KEY(day,idx))")
            if request.method=='GET':
                return jsonify(items=[{'day':str(d),'idx':i,'state':s,'rating':r} for d,i,s,r in db.execute("SELECT day,idx,state,rating FROM lifeos_feedback").fetchall()])
            if request.headers.get('Origin')!='https://deepchannel.onrender.com':
                return jsonify(error='Origin rejected'),403
            p=request.get_json(silent=True)
            if not isinstance(p,dict):return jsonify(error='Invalid payload'),400
            day=p.get('day'); idx=p.get('idx'); state=p.get('state'); rating=p.get('rating')
            try: datetime.strptime(day,'%Y-%m-%d')
            except (TypeError,ValueError):return jsonify(error='Invalid date'),400
            if type(idx) is not int or not 0<=idx<7 or state not in ('미선택','공부하기','나중에','관심 없음','학습 완료') or (rating is not None and (type(rating) is not int or not 1<=rating<=5)):
                return jsonify(error='Invalid feedback'),400
            row=db.execute("SELECT articles FROM lifeos_editions WHERE day=%s",(day,)).fetchone()
            if not row or idx>=len(row[0]):return jsonify(error='Article not found'),404
            db.execute("INSERT INTO lifeos_feedback VALUES (%s,%s,%s,%s) ON CONFLICT(day,idx) DO UPDATE SET state=EXCLUDED.state,rating=EXCLUDED.rating",(day,idx,state,rating))
            return jsonify(ok=True)
    except Exception:
        app.logger.warning('Feedback storage unavailable')
        return jsonify(error='반응 저장소 연결 실패'),503

@app.route('/editorial-image/<day>/<int:idx>',methods=['GET','POST'])
def editorial_image(day,idx):
    import base64
    try:
        datetime.strptime(day,'%Y-%m-%d')
        if not 0<=idx<7:return jsonify(error='Invalid index'),400
        with library_db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS lifeos_images (day date NOT NULL, idx integer NOT NULL, data bytea NOT NULL, PRIMARY KEY(day,idx))")
            db.execute("CREATE TABLE IF NOT EXISTS lifeos_image_attempts (id integer PRIMARY KEY, created_at timestamptz DEFAULT now())")
            row=db.execute("SELECT data FROM lifeos_images WHERE day=%s AND idx=%s",(day,idx)).fetchone()
            if row:return Response(bytes(row[0]),mimetype='image/png')
            if request.method=='GET':return jsonify(error='Not generated'),404
            if request.headers.get('Origin')!='https://deepchannel.onrender.com':return jsonify(error='Origin rejected'),403
            if not os.getenv('OPENAI_API_KEY'):return jsonify(error='API key missing'),503
            edition=db.execute("SELECT articles FROM lifeos_editions WHERE day=%s",(day,)).fetchone()
            if not edition or idx>=len(edition[0]):return jsonify(error='Article missing'),404
            article=edition[0][idx]
            # One paid attempt globally until the pilot is reviewed; no automatic retries.
            if not db.execute("INSERT INTO lifeos_image_attempts(id) VALUES (1) ON CONFLICT DO NOTHING RETURNING id").fetchone():return jsonify(error='테스트 1회 한도 도달'),429
            db.commit()
            prompt="Create a realistic conceptual editorial photograph for an independent Korean personal growth magazine. Muted olive and warm beige, natural light, subtle film texture, calm composition, generous negative space. No text, logos, or identifiable real people. Illustrative not documentary. Article topic: "+article['title'][:200]+" / "+article['summary'][:500]
            payload=json.dumps({'model':'gpt-image-1','prompt':prompt,'size':'1536x1024','quality':'low','n':1}).encode()
            req=urllib.request.Request('https://api.openai.com/v1/images/generations',data=payload,headers={'Authorization':'Bearer '+os.environ['OPENAI_API_KEY'],'Content-Type':'application/json'})
            try:
                with urllib.request.urlopen(req,timeout=180) as res: data=base64.b64decode(json.load(res)['data'][0]['b64_json'],validate=True)
            except urllib.error.HTTPError as exc:
                return jsonify(error='이미지 API 오류 HTTP '+str(exc.code)),502
            if not data.startswith(b'\x89PNG\r\n\x1a\n') or len(data)>8*1024*1024:return jsonify(error='Invalid image'),502
            db.execute("INSERT INTO lifeos_images VALUES (%s,%s,%s)",(day,idx,data))
            return Response(data,mimetype='image/png')
    except Exception:
        app.logger.warning('Editorial image operation failed')
        return jsonify(error='이미지 처리 실패'),503
