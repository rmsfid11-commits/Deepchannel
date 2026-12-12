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
