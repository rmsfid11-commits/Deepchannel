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
