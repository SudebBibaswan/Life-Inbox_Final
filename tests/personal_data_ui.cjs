// Real dialog DOM and actual handlers; API responses are isolated mocks.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {createRequire} = require('node:module');
const {JSDOM} = createRequire(path.resolve('.venv/ui-check/package.json'))('jsdom');
const tick = () => new Promise(resolve => setTimeout(resolve, 0));
function setup({prepareError} = {}) {
  const dom = new JSDOM('<button id="clearAllMyData">Clear All My Data</button><dialog id="detailDialog"><button id="closeDialog">Close</button><div id="root"></div></dialog><div id="messages">OLD</div>', {url:'http://localhost/',runScripts:'outside-only'});
  const w=dom.window, d=w.document, calls=[];
  let fail=false, resolveClear=null;
  w.state={user:{id:1,email:'owner@example.com'},messages:['OLD'],commitments:['OLD'],memoryGeneration:0};
  w.$=id=>d.getElementById(id);
  w.el=(tag,cls,text)=>{const n=d.createElement(tag); if(cls)n.className=cls; if(text!==undefined)n.textContent=text;return n;};
  w.button=(label,cls,action)=>{const n=w.el('button',cls,label);n.type='button';n.addEventListener('click',action);return n;};
  w.openDialog=title=>{const root=w.$('root');root.replaceChildren();w.title=title;w.$('detailDialog').open=true;return root;};
  w.$('detailDialog').close=function(){this.open=false;};
  w.notify=text=>{w.lastNotice=text;};
  w.jsonOptions=(method,body)=>({method,body});
  w.api=async(url,options)=>{
    calls.push({url,options});
    if(url.endsWith('/prepare')) {
      if (prepareError) throw Error(prepareError);
      return {token:'signed-token',diagnostics:{environment:'local'},counts:{inbox_items:3,email_alert_deliveries:1},files:2,shared_files_preserved:1,backup_policy:'Private backup retained.'};
    }
    if(fail)throw Error('Reset failed; no changes committed.');
    return new Promise(resolve=>{resolveClear=resolve;});
  };
  w.localStorage.setItem('lifeInbox.pace.1','overview');
  w.localStorage.setItem('lifeInbox.pace.2','calm');
  w.localStorage.setItem('unrelated-app','keep');
  w.eval(fs.readFileSync('app/static/data_management.js','utf8')+'\nreloadAfterPersonalDataClear = () => {window.didReload=true;};');
  function find(label){return [...d.querySelectorAll('button')].find(n=>n.textContent===label);}
  return {w,d,calls,find,dom,fail(){fail=true;},complete(){resolveClear({message:'Your Life Inbox is ready for a fresh start.',detail:'Your selected personal application data has been cleared.',backup_path:'private/reset-backups/test'});}};
}
test('Preview and cancellation do not send a clear request', async()=>{
  const s=setup();s.find('Clear All My Data').click();await tick();
  assert.equal(s.w.title,'Permanently delete all your Life Inbox data?');
  assert.match(s.d.querySelector('.data-reset-counts').textContent,/Saved notes, links and rich captures: 3/);
  assert.match(s.d.querySelector('#root').textContent,/Local development.*Life Inbox SQLite database/);
  s.find('Cancel').click();assert.equal(s.calls.length,1);
  assert.deepEqual(s.w.state.messages,['OLD']);assert.equal(s.w.$('detailDialog').open,false);s.dom.window.close();
});

test('Failed eligibility check shows actionable reason without deletion controls',async()=>{
  const reason='The active database is outside the permitted local data directory.';
  const s=setup({prepareError:reason});s.find('Clear All My Data').click();await tick();
  assert.equal(s.d.querySelector('[role=status]').textContent,reason);
  assert.equal(s.find('Permanently Delete All My Data'),undefined);
  assert.equal(s.d.querySelector('.data-reset-phrase'),null);
  assert.equal(s.calls.length,1);assert.deepEqual(s.w.state.messages,['OLD']);s.dom.window.close();
});
test('Exact phrase, duplicate prevention, server success, and scoped client cleanup',async()=>{
  const s=setup();s.find('Clear All My Data').click();await tick();
  const input=s.d.querySelector('.data-reset-phrase'), remove=s.find('Permanently Delete All My Data');
  assert.equal(remove.disabled,true);
  input.value='delete all my data';input.dispatchEvent(new s.w.Event('input'));assert.equal(remove.disabled,true);
  input.value='DELETE ALL MY DATA';input.dispatchEvent(new s.w.Event('input'));assert.equal(remove.disabled,false);
  remove.click();remove.dispatchEvent(new s.w.Event('click'));await tick();
  assert.equal(s.calls.filter(c=>c.url.endsWith('/clear')).length,1);assert.equal(remove.disabled,true);
  assert.equal(s.w.state.messages[0],'OLD');
  assert.deepEqual({...s.calls[1].options.body},{confirmation:'DELETE ALL MY DATA',token:'signed-token'});
  s.complete();await tick();
  assert.equal(s.w.state.messages.length,0);assert.equal(s.w.didReload,true);
  assert.equal(s.w.localStorage.getItem('lifeInbox.pace.1'),null);
  assert.equal(s.w.localStorage.getItem('lifeInbox.pace.2'),'calm');assert.equal(s.w.localStorage.getItem('unrelated-app'),'keep');
  assert.match(s.w.lastNotice,/ready for a fresh start/);s.dom.window.close();
});
test('Backend failure preserves content and enables a retry',async()=>{
  const s=setup();s.find('Clear All My Data').click();await tick();s.fail();
  const input=s.d.querySelector('.data-reset-phrase');input.value='DELETE ALL MY DATA';input.dispatchEvent(new s.w.Event('input'));
  const remove=s.find('Permanently Delete All My Data');remove.click();await tick();
  assert.equal(remove.disabled,false);assert.equal(s.w.didReload,undefined);
  assert.deepEqual(s.w.state.messages,['OLD']);assert.equal(s.w.localStorage.getItem('lifeInbox.pace.1'),'overview');
  assert.match(s.d.querySelector('[role=status]').textContent,/Reset failed/);s.dom.window.close();
});
