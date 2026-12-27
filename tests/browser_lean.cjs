// Offline browser regression. Install Playwright separately or set NODE_PATH; no server or audio needed.
// CHROME_BIN optionally selects an existing Chrome binary; BOOKBIND_HTML tests another revision.
const {chromium} = require('playwright');
const {readFileSync,mkdtempSync,rmSync} = require('node:fs');
const {join,resolve} = require('node:path');
const {tmpdir} = require('node:os');
const {execFileSync} = require('node:child_process');
const assert = require('node:assert/strict');

(async () => {
  const temp=mkdtempSync(join(tmpdir(),'bookbind-browser-'));
  const browser=await chromium.launch({executablePath:process.env.CHROME_BIN || undefined,headless:true,
    args:['--disable-background-networking','--disable-sync','--no-first-run','--use-mock-keychain','--host-resolver-rules=MAP * ~NOTFOUND'],
    env:{...process.env,HOME:temp,CFFIXED_USER_HOME:temp}});
  try {
    const html=readFileSync(process.env.BOOKBIND_HTML || resolve(__dirname,'../static/index.html'),'utf8');
    const ctx=await browser.newContext({serviceWorkers:'block'}), page=await ctx.newPage();
    page.setDefaultTimeout(7500);
    const browserCdp=await browser.newBrowserCDPSession(), cdp=await ctx.newCDPSession(page);
    await cdp.send('Performance.enable');
    async function sample(){
      const ps=(await browserCdp.send('SystemInfo.getProcessInfo')).processInfo.filter(p=>p.type.toLowerCase()==='renderer');
      const rss=process.platform==='darwin' ? ps.reduce((n,p)=>n+Number(execFileSync('/bin/ps',['-o','rss=','-p',String(p.id)],{encoding:'utf8'}).trim()),0) : null;
      const physical=process.env.BOOKBIND_FOOTPRINT ? Number(execFileSync(process.env.BOOKBIND_FOOTPRINT,ps.map(p=>String(p.id)),{encoding:'utf8'}).trim()) : null;
      const m=(await cdp.send('Performance.getMetrics')).metrics;
      return {rendererCPU_s:ps.reduce((n,p)=>n+p.cpuTime,0),rendererRSS_KiB:rss,rendererPhysicalBytes:physical,jsHeapBytes:m.find(x=>x.name==='JSHeapUsedSize').value};
    }
    const root='http://127.0.0.1:48981', dir='/invented/book';
    const files=Array.from({length:1200},(_,i)=>({path:dir+'/part-'+i+'.wav',name:'part-'+i+'.wav',rel:'part-'+i+'.wav',identity:['1',String(i),'1','1'],secs:2,track:String(i+1)}));
    const jobRows=process.env.BOOKBIND_QUEUE_FIXTURE==='normal' ? 30 : 240;
    const jobs=Array.from({length:jobRows},(_,i)=>({id:String(i),name:'Invented job '+i,state:'done',out:'/invented/out/'+i,n:2,secs:10,pct:100,elapsed:1,note:'',checks:[{ok:true,name:'Example',detail:'OK'}],log:['synthetic log']}));
    let polls=0,body,denied=[];
    await ctx.route('**/*',async r=>{
      const u=new URL(r.request().url());
      if(u.origin!==root){denied.push(u.href);return r.abort();}
      if(u.pathname==='/') return r.fulfill({contentType:'text/html',body:html});
      const json=u.pathname==='/api/jobs'?(polls++,{jobs}):u.pathname==='/api/scan'?{path:dir,files,count:files.length,secs:2400,size:0,tagged:1200,already:[]}:u.pathname==='/api/start'?(body=r.request().postDataJSON(),{error:'synthetic stop'}):u.pathname==='/api/home'?{home:'/invented'}:u.pathname==='/api/version'?{version:'fixture'}:null;
      if(!json) return r.abort();
      return r.fulfill({json});
    });
    let errs=[];page.on('pageerror',e=>errs.push(e.message));
    await page.goto(root+'/?folder='+encodeURIComponent(dir));
    await page.waitForFunction(n=>document.querySelectorAll('.filerow').length===1200 && document.querySelectorAll('#jobs .job').length===n,jobRows);
    const before=await sample();
    const selection=await page.evaluate(()=>{
      const rows=()=>document.querySelectorAll('.filerow');
      const first=rows()[0], box=first.querySelector('input'), t=performance.now();
      box.focus();box.click();
      const keptFocus=document.activeElement===box;
      for(let k=1;k<16;k++) rows()[k*67].querySelector('input').click();
      const duration=performance.now()-t;
      return {ms:duration,keptFocus,sameFirst:first===rows()[0],count:document.getElementById('filecount').textContent};
    });
    assert.equal(selection.count,'1184 of 1200 · 39:28');
    // Match every control to its actual path and state, not just first/last rows.
    const all=await page.locator('.filerow').evaluateAll(rs=>rs.map(r=>[r.querySelector('input[type=text]').title,r.querySelector('input[type=checkbox]').checked,r.classList.contains('off')]));
    assert.deepEqual(all,files.map((f,i)=>[f.path,!(i%67===0 && i/67<16),i%67===0 && i/67<16]));
    const edited=page.locator('.filerow').nth(1101); await edited.locator('input[type=text]').fill('Invented & edited');
    await edited.evaluate(row=>row.testMoveMarker=true);
    await edited.getByTitle('Move up').click();
    const move=await page.locator('.filerow').nth(1100).evaluate(row=>({
      keptRow:!!row.testMoveMarker,keptFocus:row.contains(document.activeElement)
    }));
    await page.evaluate(async()=>{await start();dlgClose();});
    const expected=all.filter(x=>x[1]).map(x=>x[0]);const a=expected.indexOf(files[1101].path);
    [expected[a-1],expected[a]]=[expected[a],expected[a-1]];
    assert.deepEqual(body.files,expected);assert.equal(body.titles[files[1101].path],'Invented & edited');
    await page.evaluate(()=>document.querySelectorAll('#jobs .job').forEach((el,i)=>el.snapshotIndex=i));
    jobs[9].state='encoding';jobs[9].pct=40;
    const t=Date.now(); for(let i=0;i<8;i++){jobs[9].pct++;await page.evaluate(()=>poll(true));}
    const pollsBeforeTimer=polls;
    await page.waitForTimeout(1700); // exercise the real production 800ms timer
    assert.ok(polls > pollsBeforeTimer,'active job did not poll automatically');
    const queueMs=Date.now()-t; const activePolls=polls;
    const queue=await page.evaluate(()=>({unchanged:Array.from(document.querySelectorAll('#jobs .job')).filter((el,i)=>i!==9 && el.snapshotIndex===i).length,
      ordered:Array.from(document.querySelectorAll('#jobs .job .nm'),x=>x.textContent),active:document.querySelectorAll('#jobs .job')[9].querySelector('.st').textContent,
      progress:document.querySelectorAll('#jobs .job')[9].querySelector('.bar i').style.width}));
    assert.deepEqual(queue.ordered,jobs.map(x=>x.name));assert.equal(queue.active,'encoding');assert.equal(queue.progress,'48%');
    const active=await sample();jobs[9].state='done';
    jobs[18].checks[0].detail='changed';jobs[13].log=['new log'];await page.evaluate(()=>poll(true));
    assert.match(await page.locator('#jobs .job').nth(18).innerText(),/changed/);
    assert.match(await page.locator('#jobs .job').nth(13).innerText(),/new log/);
    jobs.reverse();await page.evaluate(()=>poll(true));
    assert.deepEqual(await page.locator('#jobs .job .nm').allTextContents(),jobs.map(x=>x.name));
    const idleBegin=await sample(), p=polls;await page.waitForTimeout(2450);const idleEnd=await sample();
    assert.equal(p,polls);assert.equal(denied.length,0);assert.deepEqual(errs,[]);
    const result={chapters:1200,jobs:jobRows,selection,move,queueMs,activePolls,historyRowsPreserved:queue.unchanged,idleExtraPolls:polls-p,before,active,idleBegin,idleEnd};
    console.log(JSON.stringify(result,null,2));
    assert.ok(selection.sameFirst && selection.keptFocus,'checkbox edit discarded the list or keyboard focus');
    assert.equal(queue.unchanged,jobRows-1,'progress replaced unrelated queue rows');
    assert.ok(move.keptRow && move.keptFocus,'moving one chapter discarded its row or keyboard focus');
    // Prove all 1,200 real controls work, not only the 16 timed ones. Exercise
    // both directions after structural redraw and confirm time totals rebuild.
    const allToggles=await page.evaluate(()=>{
      const boxes=Array.from(document.querySelectorAll('.filerow input[type=checkbox]'));
      boxes.filter(b=>b.checked).forEach(b=>b.click());
      const off=$('filecount').textContent;
      boxes.forEach(b=>b.click());
      return [off,$('filecount').textContent,document.querySelectorAll('.filerow.off').length];
    });
    assert.deepEqual(allToggles,['0 of 1200 · 0:00','1200 of 1200 · 40:00',0]);
    console.log('PASS all 1,200 checkbox controls and exact aggregates after reorder');
    // After swaps, handlers must follow the source, not a row's former index.
    const rs=page.locator('.filerow');
    await rs.nth(1).getByTitle('Move up').click();
    assert.ok(await rs.first().getByTitle('Move up').isDisabled());
    assert.equal(await rs.first().locator('input[type=text]').getAttribute('title'),files[1].path);
    await rs.first().getByTitle('Move down').click();
    await rs.nth(1198).getByTitle('Move down').click();
    assert.ok(await rs.last().getByTitle('Move down').isDisabled());
    await rs.last().getByTitle('Move up').click();
    const moved=rs.nth(1100);
    await moved.locator('input[type=text]').fill('After both swaps');await moved.getByTitle('Include this one').uncheck();
    await page.evaluate(async()=>{await start();dlgClose();});
    const allPaths=files.map(f=>f.path);[allPaths[1100],allPaths[1101]]=[allPaths[1101],allPaths[1100]];
    assert.deepEqual(body.files,allPaths.filter(p=>p!==files[1101].path));
    await moved.getByTitle('Include this one').check();await page.evaluate(async()=>{await start();dlgClose();});
    assert.equal(body.titles[files[1101].path],'After both swaps');
    await moved.getByTitle('Drop from the list').click();await page.evaluate(async()=>{await start();dlgClose();});
    assert.deepEqual(body.files,allPaths.filter(p=>p!==files[1101].path));
    console.log('PASS both move boundaries, edit/toggle/drop follow identity and exact order');
    // Two fractional seconds on opposite sides of a rounding boundary; toggling
    // repeatedly must never leak floating-point error into the displayed total.
    await page.evaluate(()=>{
      list=[{path:'/invented/A',rel:'A',name:'A',title:'',secs:0.29,on:true},
            {path:'/invented/B',rel:'B',name:'B',title:'',secs:0.21,on:true}];
      drawFiles();
      const b=document.querySelector('.filerow input');
      for(let n=0;n<100;n++){b.click();b.click();}
    });
    assert.equal(await page.locator('#filecount').textContent(),'2 of 2 · 0:01');
    // A changed job must still update its open dialogue; an unchanged snapshot
    // should not destroy the button currently focused by a keyboard user.
    jobs[0].state='encoding';jobs[0].pct=25;await page.evaluate(()=>poll(true));
    await page.evaluate(id=>watch(id),jobs[0].id);
    assert.equal(await page.locator('#dlg-pct').textContent(),'28%');
    await page.evaluate(()=>{const b=$('dlg-acts').firstElementChild;b.focus();b.testFocus=true;});
    await page.evaluate(()=>poll(true));
    assert.equal(await page.evaluate(()=>!!document.activeElement.testFocus),true);
    jobs[0].state='done';await page.evaluate(()=>poll(true));
    assert.equal(await page.locator('#dlg-title').textContent(),'Saved');
    await page.evaluate(()=>dlgClose());
    jobs.length=0;await page.evaluate(()=>poll(true));
    assert.match(await page.locator('#jobs').innerText(),/Nothing running yet/);
    console.log('PASS watched-job focus, completion, deletion and empty queue');
  } finally {await browser.close();rmSync(temp,{recursive:true,force:true});}
})().catch(e=>{console.error(e);process.exitCode=1;});
