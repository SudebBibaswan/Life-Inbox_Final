// Real Chrome + disposable migrated Uvicorn app; external AI/email HTTP is mocked.
const assert=require('node:assert/strict'), fs=require('node:fs'), path=require('node:path');
const {spawn,spawnSync}=require('node:child_process');
const python=path.resolve(process.env.AUDIT_PYTHON || '.venv-gemini/Scripts/python.exe');
const root=path.resolve('.venv-gemini/harness-audit-'+Date.now());fs.mkdirSync(root,{recursive:true});
const port=8014, debug=9341, base='http://127.0.0.1:'+port;
const env={...process.env,PYTHON_DOTENV_DISABLED:'1',LIFE_INBOX_AUDIT:'1',LIFE_INBOX_AUDIT_PORT:String(port),
  DATABASE_URL:'sqlite:///'+path.join(root,'audit.db').replaceAll('\\','/'),LIFE_INBOX_LOCAL_DATA_DIR:root,
  LIFE_INBOX_UPLOAD_DIR:path.join(root,'uploads'),LIFE_INBOX_ENV:'local',LIFE_INBOX_REQUIRE_LOGIN:'false',
  LIFE_INBOX_ALLOW_DEV_LOGIN:'false',LIFE_INBOX_AUTO_CREATE_TABLES:'0',LIFE_INBOX_TIMEZONE:'UTC',
  LIFE_INBOX_EMAIL_WORKER_ENABLED:'false',OPENAI_API_KEY:'',GEMINI_API_KEY:'',BREVO_API_KEY:'',
  LIFE_INBOX_AI_PROVIDER:'openai'};
const migrated=spawnSync(python,['-m','alembic','upgrade','head'],{env,encoding:'utf8',windowsHide:true});
assert.equal(migrated.status,0,migrated.stderr);
let log='';
const server=spawn(python,['-m','tests.harness_browser_server'],{env,windowsHide:true,stdio:['ignore','pipe','pipe']});
server.stderr.on('data',b=>log+=b);server.stdout.on('data',()=>{});
const chrome=spawn(process.env.AUDIT_CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe',
  ['--headless=new','--disable-gpu','--no-first-run','--no-default-browser-check',
   '--remote-debugging-port='+debug,'--user-data-dir='+path.join(root,'chrome'),'about:blank'],{windowsHide:true,stdio:'ignore'});
const sleep=ms=>new Promise(r=>setTimeout(r,ms));let ws;
const watchdog=setTimeout(()=>{console.error('Audit timed out');server.kill();chrome.kill();process.exit(1);},120000);
(async()=>{
  let targets;
  for(let i=0;i<100;i++){try{await fetch(base+'/api/health');targets=await(await fetch('http://127.0.0.1:'+debug+'/json')).json();break;}catch{await sleep(200);}}
  assert(targets,'Server/Chrome startup failed: '+log);
  ws=new WebSocket(targets.find(t=>t.type==='page').webSocketDebuggerUrl);
  await new Promise((resolve,reject)=>{ws.addEventListener('open',resolve,{once:true});ws.addEventListener('error',reject,{once:true});});
  let sequence=0;const pending=new Map(),errors=[],failedRequests=[];
  ws.addEventListener('message',e=>{const m=JSON.parse(e.data);if(pending.has(m.id)){const p=pending.get(m.id);pending.delete(m.id);m.error?p.reject(Error(JSON.stringify(m.error))):p.resolve(m.result);}
    if(m.method==='Runtime.exceptionThrown')errors.push(m.params.exceptionDetails);
    if(m.method==='Network.responseReceived' && m.params.response.status>=400)failedRequests.push({url:m.params.response.url,status:m.params.response.status});});
  const send=(method,params={})=>new Promise((resolve,reject)=>{pending.set(++sequence,{resolve,reject});ws.send(JSON.stringify({id:sequence,method,params}));});
  const evaluate=async expression=>{const r=await send('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});assert(!r.exceptionDetails,JSON.stringify(r.exceptionDetails));return r.result.value;};
  const until=async expression=>{for(let i=0;i<120;i++){if(await evaluate(expression))return;await sleep(100);}throw Error('Condition failed: '+expression+' | '+await evaluate(`document.querySelector('#dialogContent')?.textContent`));};
  const click=async(label,scope='document')=>{
    const target=`[...${scope}.querySelectorAll('button')].find(b=>b.textContent.trim()===${JSON.stringify(label)})`;
    await until(`!!(${target})`);return evaluate(`${target}.click()`);
  };
  const api=route=>evaluate(`fetch(${JSON.stringify(route)}).then(r=>r.json())`);
  const screenshot=async name=>{const s=await send('Page.captureScreenshot',{format:'png'});fs.writeFileSync(path.join(root,name+'.png'),Buffer.from(s.data,'base64'));};
  await send('Runtime.enable');await send('Network.enable');await send('Page.enable');
  await send('Emulation.setDeviceMetricsOverride',{width:1365,height:1000,deviceScaleFactor:1,mobile:false});
  await send('Page.navigate',{url:base+'/'});
  await until(`document.readyState==='complete' && typeof openClearAllMyData==='function' && !document.querySelector('#workspaceShell').hidden`);
  const compose=async(text,intent='capture')=>{
    await evaluate(`location.hash='conversation';document.querySelector('[data-intent="${intent}"]').click();document.querySelector('#messageText').value=${JSON.stringify(text)};document.querySelector('#composer').requestSubmit()`);
    await until(`!document.querySelector('#sendMessage').disabled && [...document.querySelectorAll('#messages .exchange')].at(-1)?.querySelector('.message-user').textContent===${JSON.stringify(text)}`);
    return evaluate(`[...document.querySelectorAll('#messages .exchange')].at(-1).querySelector('.message-reply').textContent`);
  };
  const last=`[...document.querySelectorAll('#messages .exchange')].at(-1)`;
  // Lose the response only after the real HTTP write completed, then exercise
  // the user's retry through the same composer/request key.
  await evaluate(`(()=>{const original=window.fetch;let lose=true;window.fetch=async(...args)=>{const response=await original(...args);if(lose && args[0]==='/api/assistant/messages' && args[1]?.method==='POST'){lose=false;throw Error('Synthetic response lost after save');}return response;};document.querySelector('#messageText').value='Retry-safe browser thought.';document.querySelector('#composer').requestSubmit()})()`);
  await until(`!document.querySelector('#sendMessage').disabled && document.querySelector('#globalStatus').textContent.includes('Synthetic response lost after save')`);
  assert.equal(await evaluate(`document.querySelector('#messageText').value`),'Retry-safe browser thought.');
  assert.equal((await api('/api/items')).filter(i=>i.raw_text==='Retry-safe browser thought.').length,1);
  await compose('Retry-safe browser thought.');
  assert.equal((await api('/api/items')).filter(i=>i.raw_text==='Retry-safe browser thought.').length,1);
  assert((await compose('When is my saved telescope appointment?','ask')).includes("couldn't find"));
  await compose('My passport is in the green drawer.');
  assert.equal(await compose('Where is my passport?','ask'),'The saved location is the green drawer.');
  await evaluate(`${last}.querySelector('.source-link').click()`);await until(`document.querySelector('#detailDialog').open && document.querySelector('#dialogContent').textContent.includes('green drawer')`);
  await evaluate(`document.querySelector('#closeDialog').click()`);
  await evaluate(`[...document.querySelectorAll('#messages .exchange')].find(e=>e.querySelector('.message-user').textContent==='My passport is in the green drawer.').querySelectorAll('button')[2].click()`);
  await until(`!!document.querySelector('#dialogContent textarea')`);
  await evaluate(`document.querySelector('#dialogContent textarea').value='My passport is in the blue cabinet.';document.querySelector('#dialogContent form').requestSubmit()`);
  await until(`!document.querySelector('#detailDialog').open`);
  assert.equal(await compose('Where is my passport?','ask'),'The saved location is the blue cabinet.');
  const passportCard=`[...document.querySelectorAll('#memoryList .memory-card')].find(c=>c.textContent.includes('blue cabinet'))`;
  await evaluate(`location.hash='memory'`);await until(`!!(${passportCard})`);
  await click('Remove',passportCard);await until(`!!document.querySelector('#dialogContent form')`);
  await click('Cancel',`document.querySelector('#dialogContent')`);assert.equal((await api('/api/items')).length,2);
  await click('Remove',passportCard);await until(`!!document.querySelector('#dialogContent form')`);
  await click('Permanently Delete',`document.querySelector('#dialogContent')`);await until(`!document.querySelector('#detailDialog').open`);
  assert((await compose('Where is my passport?','ask')).includes("couldn't find"));
  await compose('Call Meera soon.');
  await until(`!!document.querySelector('#messages .commitment-card')`);
  const proposal=(await api('/api/assistant/commitments')).items[0];assert.equal(proposal.due_on,null);assert(proposal.details.clarification);
  await click('Review & confirm',`document.querySelector('#messages')`);await until(`!!document.querySelector('#dialogContent form')`);
  await evaluate(`document.querySelector('#dialogContent input[type=date]').value='2030-01-02';document.querySelector('#dialogContent form').requestSubmit()`);
  await until(`!document.querySelector('#detailDialog').open`);assert.equal((await api('/api/assistant/commitments')).items[0].status,'open');
  await compose('Buy groceries tomorrow.');await click('Dismiss',`document.querySelector('#messages .exchange:last-child')`);
  await until(`!document.querySelector('#messages .exchange:last-child .commitment-card')`);
  assert((await api('/api/assistant/commitments')).items.some(i=>i.title.includes('groceries') && i.status==='cancelled'));
  await evaluate(`location.hash='today'`);await until(`!document.querySelector('#view-today').hidden`);
  await click('Plan my next free window');await until(`!!document.querySelector('#dayPlanForm')`);
  await evaluate(`document.querySelector('#dayPlanForm input[type=date]').value='2030-01-02';document.querySelector('#dayPlanForm input[type=time]').value='10:00';document.querySelector('#dayPlanForm').requestSubmit()`);
  await until(`!![...document.querySelectorAll('#dayPlanPreview button')].find(b=>b.textContent==='Approve these sessions')`);
  await click('Approve these sessions');await until(`document.querySelectorAll('#workSessions .session-card').length===1`);
  const scheduled=await api('/api/day');assert.equal(scheduled.sessions.length,1);assert.equal(scheduled.sessions[0].email_reminder,0);
  assert((await compose('When is my call Meera work session?','ask')).includes('2030-01-02'));
  await evaluate(`${last}.querySelector('.source-link').click()`);
  await until(`document.querySelector('#dialogContent').textContent.includes(${JSON.stringify(scheduled.sessions[0].starts_at)})`);
  assert(await evaluate(`document.querySelector('#dialogContent').textContent.includes('does not confirm email delivery')`));
  await evaluate(`document.querySelector('#closeDialog').click();location.hash='today'`);
  await screenshot('today-verified');
  await send('Page.reload');await until(`document.readyState==='complete' && document.querySelectorAll('#workSessions .session-card').length===1`);
  for(const provider of ['gemini','openai']){
    await evaluate(`location.hash='apps'`);await until(`!![...document.querySelectorAll('button')].find(b=>b.textContent.trim()==='AI settings')`);await click('AI settings');await until(`!!document.querySelector('#dialogContent form select')`);
    const connect=async model=>{
      await evaluate(`(()=>{const form=document.querySelector('#dialogContent form');const select=form.querySelector('select');select.value='${provider}';select.dispatchEvent(new Event('change'));form.querySelector('input[type=password]').value='fake-browser-audit-key';[...form.querySelectorAll('input')].find(i=>i.maxLength===80).value='${model}';form.querySelector('input[type=checkbox]').checked=true;form.requestSubmit()})()`);
      await until(`!document.querySelector('#detailDialog').open`);
    };
    await connect('audit-model');
    await compose(`My ${provider} orchard code is Apricot.`);
    assert((await compose(`What is my ${provider} orchard code?`,'ask')).includes('Apricot'));
    assert.equal((await api('/api/assistant/messages')).at(-1).mode,'ask_live');
    await click('AI settings');await until(`!!document.querySelector('#dialogContent form select')`);
    await connect('audit-quota');
    await until(`!document.querySelector('#detailDialog').open`);
    assert.equal((await api('/api/assistant/ai/settings')).provider,provider);
    await compose('A durable local note during '+provider+' quota exhaustion.');
    await until(`document.querySelector('#messages .exchange:last-child').textContent.includes('quota or billing limit')`);
    assert((await api('/api/items')).some(i=>i.raw_text.includes(provider+' quota exhaustion')));
    await click('AI settings');await until(`!![...document.querySelectorAll('#dialogContent button')].find(b=>b.textContent==='Forget key & use local mode')`);
    await click('Forget key & use local mode');await until(`!document.querySelector('#detailDialog').open`);
    assert.equal((await api('/api/assistant/ai/settings')).connected,false);
  }
  await compose('Acme invoice is paid.');await compose('Acme invoice is not paid.');
  assert((await compose('Is my Acme invoice paid?','ask')).includes('conflicting'));
  await evaluate(`location.hash='memory';document.querySelector('#memoryQuality').open=true`);
  await until(`document.querySelector('#memoryQualityContent').textContent.includes('Possible change or contradiction')`);
  await screenshot('memory-conflict');
  await evaluate(`location.hash='activity'`);await until(`document.querySelector('#activityList').textContent.includes('Acme')`);
  await evaluate(`location.hash='apps'`);await click('Manage email reminders');
  await until(`document.querySelector('#dialogContent').textContent.includes('Brevo')`);
  assert((await api('/api/alerts/email/settings')).worker.embedded_enabled===false);
  await evaluate(`document.querySelector('#closeDialog').click()`);
  await send('Page.navigate',{url:base+'/inbox'});await until(`!![...document.querySelectorAll('a')].find(a=>a.textContent.includes('Enhanced Life Inbox'))`);
  await evaluate(`[...document.querySelectorAll('a')].find(a=>a.textContent.includes('Enhanced Life Inbox')).click()`);
  await until(`document.readyState==='complete' && !document.querySelector('#workspaceShell').hidden`);
  await until(`document.querySelectorAll('#messages .exchange').length>0`);
  await send('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:1,mobile:true});
  assert(await evaluate(`document.documentElement.scrollWidth<=innerWidth`));await screenshot('mobile');
  assert.deepEqual(errors,[]);assert.deepEqual(failedRequests,[]);
  const receipt={status:'passed',external_transports:'mocked',database:'disposable migrated SQLite',
    checks:['lost response after write / idempotent composer retry','no-match','grounded source','edit/invalidation','delete/cancel','proposal approval/rejection',
      'undated clarification','session preview/approval/refresh','Gemini and OpenAI quota fallback',
      'provider disconnect','memory conflicts','Today/Activity/Apps','reminder setup state','Original Workspace return','mobile layout'],
    console_errors:errors,failed_network_requests:failedRequests};
  fs.writeFileSync(path.join(root,'result.json'),JSON.stringify(receipt,null,2));
  console.log('PASS: '+receipt.checks.join('; '));console.log('Artifacts: '+root);
  await send('Browser.close');
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(()=>{clearTimeout(watchdog);ws?.close();server.kill();chrome.kill();});
