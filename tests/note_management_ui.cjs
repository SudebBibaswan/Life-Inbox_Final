const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'), path=require('node:path');
const {createRequire}=require('node:module');
const {JSDOM}=createRequire(path.resolve('.venv/ui-check/package.json'))('jsdom');
const tick=async()=>{for(let i=0;i<5;i++) await new Promise(r=>setTimeout(r,0));};
function setup() {
  const dom=new JSDOM(fs.readFileSync('app/templates/assistant.html','utf8'),{url:'http://localhost',runScripts:'outside-only'});
  const w=dom.window,d=w.document,calls=[];
  w.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
  w.HTMLDialogElement.prototype.close=function(){this.open=false;this.dispatchEvent(new w.Event('close'));};
  Object.defineProperty(w.crypto,'randomUUID',{value:require('node:crypto').randomUUID});
  let note={id:42,raw_text:'Original note',title:'Original title',category:'study',version:'a'.repeat(64)};
  let failure=false, deleted=false;
  w.fetch=async(url,options={})=>{
    calls.push({url,options});
    if (failure && options.method) return {ok:false,status:409,json:async()=>({detail:'Changed elsewhere. Reopen the editor.'})};
    let result;
    if(url==='/api/assistant/messages') result=deleted?[]:[{id:1,source_item_id:42,text:note.raw_text,note_category:note.category,can_manage_note:true,created_at:'2026-10-25',reply:'Saved',citations:[]}];
    else if(url==='/api/assistant/notes/42') {
      if(options.method==='PUT') {const body=JSON.parse(options.body); assert.equal(body.expected_version,note.version); note={...note,raw_text:body.text,title:body.title,category:body.category};}
      if(options.method==='DELETE') {assert.equal(JSON.parse(options.body).confirm,true);deleted=true;}
      result=note;
    } else throw Error('Unexpected URL '+url);
    return {ok:true,status:200,json:async()=>JSON.parse(JSON.stringify(result))};
  };
const source=fs.readFileSync('app/static/timestamps.js','utf8')+'\n'+fs.readFileSync('app/static/assistant.js','utf8');
  w.eval(source.slice(0,source.indexOf('async function showSource')) + `
    state.user={id:1}; state.messages=[{id:1,source_item_id:42,text:'Original note'}];
    function renderMessages() {window.rendered=state.messages;}
    async function loadMemory() {window.memoryRefreshed=true;}
    async function renderActivity() {window.activityRefreshed=true;}
    async function refreshCommitments() {window.plansRefreshed=true;}
    `+fs.readFileSync('app/static/note_management.js','utf8')+`
    window.editSavedNote=editSavedNote;window.deleteSavedNote=deleteSavedNote;`);
  return {w,d,calls,get note(){return note;},get deleted(){return deleted;},fail(){failure=true;},close(){w.close();}};
}
test('edit loads authoritative category; Cancel sends no write; Save updates canonical content and all views',async()=>{
  const s=setup(); await s.w.editSavedNote(42);
  assert.equal(s.d.querySelector('#dialogContent textarea').value,'Original note');
  assert.equal(s.d.querySelector('#dialogContent select').value,'study');
  [...s.d.querySelectorAll('#dialogContent button')].find(n=>n.textContent==='Cancel').click();
  assert.equal(s.calls.filter(c=>c.options.method).length,0);
  await s.w.editSavedNote(42);
  s.d.querySelector('#dialogContent textarea').value='Updated note';
  const form=s.d.querySelector('#dialogContent form');
  form.dispatchEvent(new s.w.Event('submit',{cancelable:true}));
  form.dispatchEvent(new s.w.Event('submit',{cancelable:true})); await tick();
  assert.equal(s.calls.filter(c=>c.options.method==='PUT').length,1);
  assert.equal(s.note.raw_text,'Updated note'); assert.equal(s.note.category,'study');
  assert.equal(s.w.rendered[0].text,'Updated note');
  assert(s.w.memoryRefreshed && s.w.activityRefreshed && s.w.plansRefreshed); s.close();
});
test('delete identifies note, Cancel preserves it, confirm removes only after backend success',async()=>{
  const s=setup(); await s.w.deleteSavedNote(42);
  assert.match(s.d.querySelector('#dialogContent').textContent,/Original note/);
  [...s.d.querySelectorAll('#dialogContent button')].find(n=>n.textContent==='Cancel').click();
  assert.equal(s.deleted,false);
  await s.w.deleteSavedNote(42);
  s.d.querySelector('#dialogContent form').dispatchEvent(new s.w.Event('submit',{cancelable:true})); await tick();
  assert(s.deleted); assert.equal(s.w.rendered.length,0); s.close();
});
test('conflict/failure retains the visible note and editor text without false success',async()=>{
  const s=setup(); await s.w.editSavedNote(42); s.fail();
  const text=s.d.querySelector('#dialogContent textarea'); text.value='Unsaved draft';
  s.d.querySelector('#dialogContent form').dispatchEvent(new s.w.Event('submit',{cancelable:true})); await tick();
  assert.equal(text.value,'Unsaved draft'); assert.equal(s.note.raw_text,'Original note');
  assert.match(s.d.querySelector('#dialogContent [role=status]').textContent,/Changed elsewhere/);
  assert.equal(s.d.getElementById('detailDialog').open,true);
  assert.equal(s.d.querySelector('#dialogContent button[type=submit]').disabled,false); s.close();
});
