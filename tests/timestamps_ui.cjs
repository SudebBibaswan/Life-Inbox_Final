const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path');
const {createRequire} = require('node:module');
const {JSDOM} = createRequire(path.resolve('.venv/ui-check/package.json'))('jsdom');
const timeSource = fs.readFileSync('app/static/timestamps.js', 'utf8');

test('offsets, midnight, DST and all-day dates keep their exact meanings', () => {
  const t = require('../app/static/timestamps.js');
  t.setTimezone('Asia/Kolkata');
  assert.equal(t.format('2026-10-25T09:05:00Z'), 'Oct 25, 2026 · 2:35 PM');
  assert.equal(t.format('2026-10-25T14:35:00+05:30'), 'Oct 25, 2026 · 2:35 PM');
  assert.equal(t.format('2026-10-25T23:30:00Z'), 'Oct 26, 2026 · 5:00 AM');
  t.setTimezone('America/New_York');
  assert.equal(t.format('2026-03-08T06:59:00Z'), 'Mar 8, 2026 · 1:59 AM');
  assert.equal(t.format('2026-03-08T07:00:00Z'), 'Mar 8, 2026 · 3:00 AM');
  assert.equal(t.date('2026-10-25'), 'Oct 25, 2026');
  assert.equal(t.format('2026-10-25'), 'Oct 25, 2026 · time not recorded');
  for (const value of [null, undefined, '', 'broken', '2026-02-30T09:00:00Z', '2026-10-25T09:05:00', '2026-10-25T25:00:00Z']) assert.equal(t.format(value), 'Time not recorded');
  assert.equal(t.setTimezone('Bad/Zone'), 'UTC');
});

test('Conversation, Memory, Today history and Activity use the same formatter', async () => {
  const dom = new JSDOM(fs.readFileSync('app/templates/assistant.html', 'utf8'), {url:'http://localhost/', runScripts:'outside-only'});
  const w = dom.window, d = w.document, at = '2026-10-25T09:05:00Z';
  const item = {id:1,item_type:'text',title:'Sample note',raw_text:'Sample note',created_at:at,updated_at:at};
  w.fetch = async input => ({ok:true,status:200,json:async()=>input.startsWith('/api/items?') ? [item] : {items:[{title:'Sample event',detail:'Created',date:at}]}});
  w.HTMLElement.prototype.scrollIntoView = function() {};
  let source = fs.readFileSync('app/static/assistant.js','utf8').replace(/\nstart\(\);\s*$/, '\n');
  w.eval(timeSource + '\n' + source + `
    state.messages=[{id:1,text:'Sample',created_at:'${at}',replied_at:'${at}',mode:'capture_local',reply:'Saved',citations:[]}];
    state.commitments=[{id:1,title:'Sample plan',kind:'commitment',status:'open',context:'',due_on:'2026-10-26',created_at:'${at}',updated_at:'${at}',details:{}}];
    state.today='2026-10-25'; state.filter='all';
    LifeInboxTime.setTimezone('Asia/Kolkata'); renderMessages(); renderDay();
    window.testMemory=loadMemory; window.testActivity=renderActivity;
  `);
  await w.testMemory(); await w.testActivity();
  for (const selector of ['.message-meta','#memoryList small','#commitmentList details','#activityList']) assert.match(d.querySelector(selector).textContent, /Oct 25, 2026 · 2:35 PM/);
  assert.match(d.getElementById('commitmentList').textContent, /Oct 26, 2026/);
  dom.window.close();
});

test('Original Workspace note and task renderers show event times and retain all-day deadlines', () => {
  const dom = new JSDOM(fs.readFileSync('app/templates/index.html','utf8'), {url:'http://localhost/inbox',runScripts:'outside-only'});
  const w = dom.window;
  const app = fs.readFileSync('app/static/app.js','utf8');
  w.eval(timeSource + '\n' + fs.readFileSync('app/static/pagination_state.js','utf8') + '\n' +
    app.slice(0,app.lastIndexOf('\nsyncControlsFromUrl();')) + '\nwindow.testNote=renderNote; window.testTask=renderTask;');
  w.LifeInboxTime.setTimezone('Asia/Kolkata');
  const at='2026-10-25T09:05:00Z';
  const note=w.testNote({id:1,item_type:'text',raw_text:'Sample',created_at:at,updated_at:at,processing_status:'ready'});
  const task=w.testTask({id:1,text:'Sample task',priority:'Low',status:'completed',source_item_ids:[],created_at:at,updated_at:at,due_on:'2026-10-26'});
  assert.match(note.textContent, /Oct 25, 2026 · 2:35 PM/);
  assert.match(task.textContent, /Oct 25, 2026 · 2:35 PM/);
  dom.window.close();
});
