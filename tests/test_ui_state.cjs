const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../static/index.html'), 'utf8').match(/<script>([\s\S]*?)<\/script>/)[1];
function harness(handler) {
  const elements = new Map(), pendingTimers = [];
  const node = id => {
    if (!elements.has(id)) elements.set(id, {value:'',textContent:'',innerHTML:'',hidden:false,disabled:false,
      style:{}, classList:{add(){},remove(){},toggle(){},contains(){return false}},addEventListener(){},insertAdjacentHTML(){},removeAttribute(){}});
    return elements.get(id);
  };
  const ctx=vm.createContext({document:{getElementById:node, body:{style:{}},addEventListener(){}},
    window:{}, location:{search:'',hash:'',origin:'http://127.0.0.1:8765'}, history:{replaceState(){}}, URLSearchParams, URL,
    fetch:async()=>({ok:true,json:async()=>({home:'/synthetic'})}), setTimeout(fn){pendingTimers.push(fn);return pendingTimers.length;},clearTimeout(){},
    alert(){},console, AbortController});
  vm.runInContext(source,ctx);
  ctx.handler=handler;
  vm.runInContext('api = handler',ctx);
  return {run:s=>vm.runInContext(s,ctx),node,pendingTimers};
}
const row = p=>({path:p,name:p.split('/').pop(),rel:p.split('/').pop(),secs:2,track:'1',identity:['1','2','3','4']});
const result = p=>({path:p,files:[row(p+'/1.mp3')],count:1,secs:2,size:100,tagged:1,orig:false,already:[]});
const job = {id:'123',name:'Synthetic',state:'encoding',n:1,secs:2,pct:1,elapsed:1,checks:[],log:[]};

test('a late scan cannot replace a more recently picked folder',async()=>{
  let resolveFirst;
  const h=harness(path=>path.includes('%2Ffirst')?new Promise(r=>resolveFirst=r):Promise.resolve(result('/second')));
  h.run("setFolder('/first')"); const first=h.run("scan()");
  h.run("setFolder('/second')"); await h.run("scan()");
  resolveFirst(result('/first')); await first;
  assert.equal(h.run('folder'),'/second');
  assert.equal(h.run('list[0].path'),'/second/1.mp3');
});
test('failed scan of another folder must not leave the old source active',async()=>{
  const h=harness(path=>Promise.resolve(path.includes('%2Ffirst')?result('/first'):{error:'could not read'}));
  h.run("setFolder('/first')");await h.run('scan()');
  h.run("setFolder('/second')");await h.run('scan()');
  assert.equal(h.run('list.length'),0);
});
test('folder navigation is not a selection or destination change',async()=>{
  const h=harness(()=>Promise.resolve({path:'/browsing',parent:'/',dirs:[],files:[],audio:0}));
  h.run("setFolder('/chosen')");await h.run("listDir('/browsing')");
  assert.equal(h.run('folder'),'/chosen');
});
test('concurrent add cannot duplicate a chapter',async()=>{
  let resolves=[];
  const h=harness(()=>new Promise(r=>resolves.push(r)));
  h.run("setFolder('/chosen')");
  const a=h.run("addPaths('/chosen/1.mp3')"),b=h.run("addPaths('/chosen/1.mp3')");
  resolves.forEach(r=>r({files:[row('/chosen/1.mp3')]}));
  await Promise.all([a,b]);
  assert.equal(h.run('list.length'),1);
});
test('clear list during a pending add does not resurrect it',async()=>{
  let resolve;
  const h=harness(()=>new Promise(r=>resolve=r));
  h.run("setFolder('/chosen')");
  const a=h.run("addPaths('/chosen/1.mp3')");
  h.run('clearFiles()');resolve({files:[row('/chosen/1.mp3')]});await a;
  assert.equal(h.run('list.length'),0);
});
test('start network error does not strand a disabled button and spinner',async()=>{
  const h=harness(()=>Promise.reject(new Error('offline')));
  h.run("setFolder('/chosen'); list=[{path:'/chosen/1.mp3',title:'',on:true,identity:['1','2','3','4']}]");
  await h.run('start()');
  assert.equal(h.node('go').disabled,false);
  assert.match(h.node('planout').innerHTML,/could|offline|engine/i);
});
test('poll failure retains last job and schedules retry',async()=>{
  let count=0;
  const h=harness(()=>Promise.resolve(++count===1?{jobs:[job]}:{error:'offline'}));
  await h.run('poll(true)');await h.run('poll(true)');
  assert.equal(h.run('lastJobs.length'),1);
  assert.match(h.node('jobs').innerHTML,/Synthetic/);
  assert.ok(h.pendingTimers.length>=2);
});
test('a late catalogue result cannot apply to a different book',async()=>{
  let resolve;
  const h=harness(()=>new Promise(r=>resolve=r));
  h.run("setFolder('/first'); $('author').value='First Author'");
  const a=h.run('lookup()');
  h.run("setFolder('/second')");
  resolve({results:[{title:'Wrong book',author:'Wrong author',cover:'https://example.invalid/cover'}]});
  await a;
  assert.equal(h.node('searchout').innerHTML,'');
});
test('choosing catalogue entry without artwork or narrator clears previous ones',()=>{
  const h=harness(()=>Promise.resolve({}));
  h.run("useCandidate(JSON.stringify({title:'First', author:'A', narrator:'Narrator', year:'2020', cover:'https://example.invalid/cover'})); useCandidate(JSON.stringify({title:'Second', author:'B'}))");
  assert.equal(h.node('narrator').value,'');
  assert.equal(h.node('year').value,'');
  assert.equal(h.node('coverbox').style.display,'none');
});

test('start carries the exact selected file identity strings to the server',async()=>{
  let body;
  const h=harness((path,b)=>{if(path==='/api/start')body=b;return Promise.resolve({error:'fixture only'})});
  h.run("setFolder('/chosen'); list=[{path:'/chosen/1.mp3',title:'',on:true,identity:['1','2','3','1787687623405511234']}]");
  await h.run('start()');
  assert.equal(body.identities['/chosen/1.mp3'][3],'1787687623405511234');
});
test('scan advertises excluded unreadable tracks and blocks accidental partial book',async()=>{
  let started=false;
  const h=harness(path=>Promise.resolve(path==='/api/start'?(started=true,{error:'fixture only'}):{...result('/chosen'),locked:['locked.aax']}));
  h.run("setFolder('/chosen')");await h.run('scan()');await h.run('start()');
  assert.equal(started,false);
  assert.match(h.node('scanout').innerHTML,/partial book/);
  h.node('skiplocked').checked=true;await h.run('start()');
  assert.equal(started,true);
});
