// Automated browser acceptance against an empty migrated database, never the personal inbox.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn, spawnSync} = require('node:child_process');
const python = path.resolve(process.env.AUDIT_PYTHON || '.venv-gemini/Scripts/python.exe');
const testRoot = path.resolve('.venv-gemini/browser-harness-' + Date.now()); fs.mkdirSync(testRoot);
const env = {...process.env, PYTHON_DOTENV_DISABLED:'1', DATABASE_URL:'sqlite:///' + path.join(testRoot,'test.db').replaceAll('\\','/'),
  LIFE_INBOX_UPLOAD_DIR:path.join(testRoot,'uploads'), LIFE_INBOX_LOCAL_DATA_DIR:testRoot, LIFE_INBOX_ENV:'local', LIFE_INBOX_REQUIRE_LOGIN:'false',
  LIFE_INBOX_EMAIL_WORKER_ENABLED:'false', LIFE_INBOX_ALLOW_DEV_LOGIN:'false', LIFE_INBOX_AUTO_CREATE_TABLES:'0',
  OPENAI_API_KEY:'', GEMINI_API_KEY:'', LIFE_INBOX_AI_PROVIDER:'openai', BREVO_API_KEY:'', LIFE_INBOX_TIMEZONE:'UTC'};
const migrated = spawnSync(python, ['-m','alembic','upgrade','head'], {env, windowsHide:true, encoding:'utf8'});
assert.equal(migrated.status, 0, migrated.stderr);
let serverLog = '';
const server = spawn(python, ['-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8012'], {env, windowsHide:true, stdio:['ignore','pipe','pipe']});
server.stderr.on('data', data => { serverLog += data.toString(); });
server.stdout.on('data', () => {});
const chrome = spawn(process.env.AUDIT_CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe', ['--headless=new','--disable-gpu','--no-first-run',
  '--no-default-browser-check','--remote-debugging-port=9339','--user-data-dir='+path.join(testRoot,'chrome'),'about:blank'], {windowsHide:true,stdio:'ignore'});
const sleep = ms => new Promise(r=>setTimeout(r,ms));
let ws;
const watchdog = setTimeout(()=>{console.error('Browser walkthrough timed out'); server.kill(); chrome.kill();process.exit(1);},60000);
(async()=>{
  let targets;
  for(let i=0;i<80;i++) {
    try {await fetch('http://127.0.0.1:8012/api/health'); targets=await(await fetch('http://127.0.0.1:9339/json')).json();break;}
    catch {await sleep(250);}
  }
  assert(targets, 'Isolated server or Chrome failed: '+serverLog);
  const request = async(route,body)=>{
    const response=await fetch('http://127.0.0.1:8012'+route,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    assert(response.ok, await response.text());
  };
  for (const text of ['Call Meera tomorrow','Acme invoice is paid.','Acme invoice is not paid.','I have planned to revise for my statistics quiz on Friday.','I have a Life Inbox demo with my team tomorrow.'])
    await request('/api/assistant/messages',{text,request_key:crypto.randomUUID()});
  ws=new WebSocket(targets.find(t=>t.type==='page').webSocketDebuggerUrl);
  await new Promise((resolve,reject)=>{ws.addEventListener('open',resolve,{once:true});ws.addEventListener('error',reject,{once:true});});
  let id=0;const pending=new Map();
  ws.addEventListener('message',e=>{const data=JSON.parse(e.data);if(pending.has(data.id)){const p=pending.get(data.id);pending.delete(data.id);data.error?p.reject(Error(JSON.stringify(data.error))):p.resolve(data.result);}});
  const send=(method,params={})=>new Promise((resolve,reject)=>{pending.set(++id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));});
  const evaluate=async expression=>{const result=await send('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});assert(!result.exceptionDetails,JSON.stringify(result.exceptionDetails));return result.result.value;};
  const until=async expression=>{for(let i=0;i<80;i++){if(await evaluate(expression))return;await sleep(100);}throw Error('Condition failed: '+expression+' | '+await evaluate("document.querySelector('#dialogContent')?.textContent || document.body.innerText"));};
  const click=label=>evaluate(`[...document.querySelectorAll('button')].find(b=>b.textContent.trim()===${JSON.stringify(label)}).click()`);
  ws.addEventListener('message',e=>{const m=JSON.parse(e.data);if(m.method==='Runtime.exceptionThrown') console.error('BROWSER_ERROR',JSON.stringify(m.params.exceptionDetails));});
  await send('Runtime.enable');await send('Page.enable');await send('Emulation.setDeviceMetricsOverride',{width:1365,height:900,deviceScaleFactor:1,mobile:false});
  await send('Page.navigate',{url:'http://127.0.0.1:8012/apps'});

  await until(`!!document.querySelector('#clearAllMyData') && !document.querySelector('#workspaceShell').hidden`);
  await until(`document.readyState==='complete' && typeof openClearAllMyData==='function'`);
  const who = await(await fetch('http://127.0.0.1:8012/api/auth/me')).json();
  const before = await(await fetch('http://127.0.0.1:8012/api/items')).json();assert.equal(before.length,5);
  await click('Clear All My Data');
  await until(`!!document.querySelector('.data-reset-phrase')`);
  assert(await evaluate(`document.querySelector('#dialogContent').textContent.includes('Local development')`));
  assert(await evaluate(`[...document.querySelectorAll('#dialogContent button')].find(b=>b.textContent==='Permanently Delete All My Data').disabled`));
  await click('Cancel');assert.equal((await(await fetch('http://127.0.0.1:8012/api/items')).json()).length,5);
  await click('Clear All My Data');await until(`!!document.querySelector('.data-reset-phrase')`);
  await evaluate(`document.querySelector('.data-reset-phrase').value='delete all my data';document.querySelector('.data-reset-phrase').dispatchEvent(new Event('input'))`);
  assert(await evaluate(`[...document.querySelectorAll('#dialogContent button')].find(b=>b.textContent==='Permanently Delete All My Data').disabled`));
  const shot=await send('Page.captureScreenshot',{format:'png'});fs.writeFileSync(path.join(testRoot,'reset-preview.png'),Buffer.from(shot.data,'base64'));
  await evaluate(`document.querySelector('.data-reset-phrase').value='DELETE ALL MY DATA';document.querySelector('.data-reset-phrase').dispatchEvent(new Event('input'))`);
  await click('Permanently Delete All My Data');
  await until(`location.hash==='#today' && !!document.querySelector('#workspaceShell') && !document.querySelector('#workspaceShell').hidden`);
  assert.deepEqual(await(await fetch('http://127.0.0.1:8012/api/items')).json(),[]);
  assert.deepEqual(await(await fetch('http://127.0.0.1:8012/api/assistant/messages')).json(),[]);
  assert.deepEqual((await(await fetch('http://127.0.0.1:8012/api/assistant/commitments')).json()).items,[]);
  const after=await(await fetch('http://127.0.0.1:8012/api/auth/me')).json();assert.equal(after.id,who.id);assert.equal(after.data_version,who.data_version+1);
  await request('/api/assistant/messages',{text:'New clean memory after reset',intent:'capture',request_key:crypto.randomUUID()});
  assert.equal((await(await fetch('http://127.0.0.1:8012/api/items')).json()).length,1);
  const protectedRun=spawnSync(python,['-c',"from app.personal_data import _local_database; from fastapi import HTTPException\ntry: _local_database()\nexcept HTTPException as e:\n assert e.status_code==403 and 'production' in e.detail; print('PRODUCTION_BLOCKED')\nelse: raise AssertionError('production allowed')"],{env:{...env,LIFE_INBOX_ENV:'production'},encoding:'utf8',windowsHide:true});
  assert.equal(protectedRun.status,0,protectedRun.stderr);assert(protectedRun.stdout.includes('PRODUCTION_BLOCKED'));
  console.log('PASS: migrated disposable database; Uvicorn startup; /apps reset diagnostics; Cancel and incorrect phrase preserve data; exact confirmation reaches backend and clears owner data; account/schema survive; fresh capture works; production rejected.');
  console.log('Preview screenshot: '+path.join(testRoot,'reset-preview.png'));
  await send('Browser.close');
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(()=>{clearTimeout(watchdog);ws?.close();server.kill();chrome.kill();});
