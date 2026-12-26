"""Explicit packaged smoke: run this script directly with a staged Resources or bin path. Never import as a unittest."""
import hashlib,json,math,os,pathlib,secrets,socket,struct,subprocess,sys,tempfile,time,urllib.error,urllib.parse,urllib.request,wave
root=pathlib.Path(sys.argv[1]); binaries=root/'bin' if (root/'bin').exists() else root
with tempfile.TemporaryDirectory(prefix='bb-integration-') as td:
 p=pathlib.Path(td); book=p/'book'; book.mkdir()
 s=socket.socket();s.bind(('127.0.0.1',0));port=s.getsockname()[1];s.close()
 token=secrets.token_hex(32);env={'PATH':str(binaries)+':/usr/bin:/bin','HOME':td,'BOOKBIND_PORT':str(port),'BOOKBIND_PARENT':str(os.getpid()),'BOOKBIND_SESSION':token}
 def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()
 def req(path,body=None,auth=True):
  headers={'X-Bookbind-Session':token} if auth else {}
  if body is not None: headers['Content-Type']='application/json'
  request=urllib.request.Request('http://127.0.0.1:'+str(port)+path, data=None if body is None else json.dumps(body).encode(),headers=headers)
  with urllib.request.urlopen(request,timeout=10) as r: return json.load(r) if path.startswith(('/api','/ready')) else r.read()
 arch=sys.argv[2] if len(sys.argv)>2 else 'arm64'
 with (p/'server.log').open('wb') as log:
  server=subprocess.Popen(['/usr/bin/arch','-'+arch,str(binaries/'BookbindServer')],env=env,cwd=td,stdout=log,stderr=log)
  try:
   for _ in range(100):
    try: ready=req('/ready',auth=False);break
    except OSError:
     if server.poll() is not None: raise RuntimeError((p/'server.log').read_text())
     time.sleep(.1)
   else: raise RuntimeError('no ready')
   assert ready['pid']==server.pid and ready['proof']==hashlib.sha256(('Bookbind readiness:'+token).encode()).hexdigest(),ready
   try: req('/api/jobs',auth=False);raise AssertionError('unauthorized jobs accessible')
   except urllib.error.HTTPError as e: assert e.code==403,e.code
   html=req('/',auth=False);assert b'bookbind-session-v1' in html and b'lockedCount' in html
   for i,freq in enumerate([440,660],1):
    with wave.open(str(book/f'{i}.wav'),'wb') as a:
     a.setparams((1,2,44100,0,'NONE','not compressed'));a.writeframes(b''.join(struct.pack('<h',int(8000*math.sin(2*math.pi*freq*n/44100))) for n in range(44100)))
   subprocess.run([str(binaries/'ffmpeg'),'-v','error','-i',str(book/'2.wav'),str(book/'2.flac')],check=True);(book/'2.wav').unlink()
   hashes={x.name:sha(x) for x in book.iterdir()}
   def scan(): return req('/api/scan?path='+urllib.parse.quote(str(book)))
   r=scan();assert r['count']==2,r
   body={'folder':str(book),'author':'QA','title':'Synthetic chapters','files':[f['path'] for f in r['files']],'identities':{f['path']:f['identity'] for f in r['files']},'titles':{r['files'][0]['path']:'First',r['files'][1]['path']:'Second'}}
   # Wrong input identity must fail before job queues.
   bad=dict(body,identities={})
   try: req('/api/start',bad);raise AssertionError('stale input accepted')
   except urllib.error.HTTPError as e: assert e.code==400,e.code
   j=req('/api/start',body)['job']
   for _ in range(100):
    j=next(x for x in req('/api/jobs')['jobs'] if x['id']==j['id'])
    if j['state'] in ('done','failed','cancelled'):break
    time.sleep(.1)
   assert j['state']=='done',j
   assert all(c['ok'] for c in j['checks']),j['checks']
   out=pathlib.Path(j['out']); orig_out=sha(out)
   probe=json.loads(subprocess.check_output([str(binaries/'ffprobe'),'-v','error','-show_format','-show_chapters','-of','json',str(out)]));assert [c['tags']['title'] for c in probe['chapters']]==['First','Second'],probe
   for n,h in hashes.items(): assert not (book/n).exists() and sha(book/'_originals'/j['id']/n)==h
   assert req('/api/restore',{'id':j['id']})['ok']
   for n,h in hashes.items(): assert sha(book/n)==h
   assert not out.exists() and any(sha(f)==orig_out for f in (book/'_originals'/j['id']).rglob('*.m4b'))
   print('PASS',arch,'owned packaged server, unauthenticated denial, exact chapter identities, mixed-source encode, chapter names, original data hashes, reversible undo')
  finally:
   server.terminate();server.wait(timeout=10)
