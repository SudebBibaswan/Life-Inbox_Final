// Render the real Conversation functions against isolated messages; no personal data.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {createRequire} = require('node:module');
const {JSDOM} = createRequire(path.resolve('.venv/ui-check/package.json'))('jsdom');
const source = fs.readFileSync('app/static/timestamps.js', 'utf8') + '\n' + fs.readFileSync('app/static/assistant.js', 'utf8');
function setup(messages = []) {
  const dom = new JSDOM(fs.readFileSync('app/templates/assistant.html', 'utf8'), {runScripts:'outside-only'});
  const w = dom.window;
  w.eval(source.slice(0, source.indexOf('async function showSource')) + `
    state.messages = ${JSON.stringify(messages)};
    window.opened = []; window.showSource = id => opened.push(id);
    window.showCommitment = id => opened.push('plan:' + id);
    window.editSavedNote = id => opened.push('edit:' + id);
    window.deleteSavedNote = id => opened.push('delete:' + id);
    window.commitmentCard = item => el('div', 'commitment-card', item.title);
    ` + source.slice(source.indexOf('function renderMessages()'), source.indexOf('function renderDay()')) + '\nrenderMessages()');
  return {w, d:w.document, close:() => w.close()};
}
const message = overrides => ({id:1, text:'Remember the book', created_at:'2026-10-25T10:00:00Z',
  reply:'Saved to your memory. No new commitments were suggested; matching confirmed plans stay unchanged.',
  source_item_id:42, mode:'capture_local', citations:[], ...overrides});

test('empty welcome collapses for saved messages; known save boilerplate becomes Saved', () => {
  const empty = setup(); assert.equal(empty.d.getElementById('conversationEmpty').hidden, false); empty.close();
  const s = setup([message()]);
  assert.equal(s.d.getElementById('conversationEmpty').hidden, true);
  assert.equal(s.d.querySelector('.message-reply').textContent, 'Saved');
  assert.equal(s.d.querySelectorAll('.assistant-label, .ai-message-meta').length, 0);
  assert.equal(s.d.querySelector('time').dateTime, '2026-10-25T10:00:00Z');
  s.d.querySelector('.message-sources button').click(); assert.deepEqual([...s.w.opened], [42]);
  let category;
  s.d.addEventListener('lifeInbox:category', e => { category = e.detail; });
  s.d.querySelectorAll('.message-sources button')[1].click(); assert.equal(category.itemId, 42);
  assert.equal(s.d.querySelector('#captureCategory option').textContent, 'Leave unfiled'); s.close();
});

test('message and reply have distinct persisted instants and share the selected display timezone', () => {
  const s = setup([message({created_at:'2026-10-25T09:05:00Z', replied_at:'2026-10-25T09:06:00Z'})]);
  s.w.LifeInboxTime.setTimezone('Asia/Kolkata');
  const times = [...s.d.querySelectorAll('.exchange time')];
  assert.equal(times[0].textContent, 'Oct 25, 2026 · 2:35 PM');
  assert.equal(times[1].textContent, 'Oct 25, 2026 · 2:36 PM');
  assert.equal(times[1].dateTime, '2026-10-25T09:06:00Z');
  s.w.LifeInboxTime.setTimezone('America/New_York');
  assert.equal(times[0].textContent, 'Oct 25, 2026 · 5:05 AM'); s.close();
});

test('date-only and broken message times render without guessed historical hours', () => {
  const s = setup([message({created_at:'2026-10-25'}), message({id:2,created_at:'broken',replied_at:null})]);
  assert.equal(s.d.querySelector('time').textContent, 'Oct 25, 2026 · time not recorded');
  assert.match(s.d.querySelectorAll('.exchange')[1].textContent, /Time not recorded/);
  assert.equal(s.d.querySelectorAll('.exchange')[1].querySelector('time').getAttribute('datetime'), null); s.close();
});

test('eligible notes expose compact Edit/Delete with stable IDs; ineligible and deleted entries do not', () => {
  const s=setup([message({can_manage_note:true}),message({id:2,can_manage_note:false}),
    message({id:3,note_deleted:true})]);
  assert.equal(s.d.querySelectorAll('.exchange').length,2);
  const rows=s.d.querySelectorAll('.exchange');
  for(const action of ['Edit','Delete']) [...rows[0].querySelectorAll('button')].find(b=>b.textContent===action).click();
  assert.deepEqual([...s.w.opened],['edit:42','delete:42']);
  assert(![...rows[1].querySelectorAll('button')].some(b=>b.textContent==='Edit'));
  assert.equal(rows[0].querySelector('.message-source-details'),null); s.close();
});
test('long responses, meaningful approvals and fallback warnings are preserved safely', () => {
  const text = '<script>bad()</script>\n' + 'A long note. '.repeat(300);
  const s = setup([message({text, reply:'Review the suggested plan before adding it.',
    meta:{fallback:'AI unavailable; using saved records.'}}), message({id:2, reply:text})]);
  assert.equal(s.d.querySelector('.message-user').textContent, text);
  assert.equal(s.d.querySelectorAll('.exchange')[1].querySelector('.message-reply').textContent, text);
  assert.match(s.d.querySelector('.message-reply').textContent, /Review/);
  assert.match(s.d.querySelector('.fallback').textContent, /AI unavailable/);
  assert.equal(s.d.querySelector('.message-user script'), null); s.close();
});
test('sources are deduplicated, long lists collapse, and actions open correct records', () => {
  const s = setup([message({citations:[{item_id:42},{item_id:43,title:'Second'},{item_id:43},
    {item_id:44},{commitment_id:8,title:'Plan'}]})]);
  const details = s.d.querySelector('.message-source-details'); assert(details); assert.equal(details.open, false);
  const buttons = [...details.querySelectorAll('button')]; assert.equal(buttons.length, 5);
  buttons.find(b => b.textContent.includes('Second')).click();
  buttons.find(b => b.textContent.includes('Confirmed plan')).click();
  assert.deepEqual([...s.w.opened], [43, 'plan:8']); s.close();
});
test('many messages keep one composer outside the independently scrolling feed', () => {
  const s = setup(Array.from({length:80}, (_,i) => message({id:i+1,text:'Note ' + i})));
  assert.equal(s.d.querySelectorAll('.exchange').length, 80);
  assert.equal(s.d.querySelectorAll('#composer').length, 1);
  assert.equal(s.d.querySelector('.conversation-scroll #composer'), null);
  assert(s.d.querySelector('.conversation-scroll #messages'));
  assert.equal(s.d.querySelectorAll('#view-conversation .day-preview').length, 0);
  assert(s.d.querySelector('#view-today #daySummary')); s.close();
});

test('composer blocks duplicate requests, preserves failed text and retries through real save handler', async () => {
  const dom = new JSDOM(fs.readFileSync('app/templates/assistant.html', 'utf8'), {runScripts:'outside-only'});
  const w = dom.window, d = w.document;
  let finish, calls = 0;
  w.fetch = () => { calls++; return new Promise(resolve => { finish = resolve; }); };
  Object.defineProperty(w.crypto, 'randomUUID', {value:require('node:crypto').randomUUID});
  w.HTMLElement.prototype.scrollIntoView = function() {};
  const start = source.indexOf("$('composer').addEventListener('submit'");
  const handler = source.slice(start, source.indexOf("document.querySelectorAll('[data-intent]')", start));
  w.eval(source.slice(0, source.indexOf('async function showSource')) + `
    function renderMessages() {} async function refreshCommitments() {} async function refreshAI() {}
    ` + handler);
  const submit = () => d.getElementById('composer').dispatchEvent(new w.Event('submit', {cancelable:true}));
  const tick = () => new Promise(resolve => setTimeout(resolve, 0));
  d.getElementById('messageText').value = 'A thought to keep';
  submit(); submit(); assert.equal(calls, 1);
  assert.equal(d.getElementById('sendMessage').disabled, true);
  assert.equal(d.getElementById('processing').hidden, false);
  finish({ok:false,status:503,json:async () => ({detail:'Temporarily unavailable'})}); await tick();
  assert.equal(d.getElementById('messageText').value, 'A thought to keep');
  assert.match(d.getElementById('globalStatus').textContent, /Temporarily unavailable.*retry/);
  assert.equal(d.getElementById('sendMessage').disabled, false);
  submit(); finish({ok:true,status:200,json:async () => message()}); await tick();
  assert.equal(calls, 2); assert.equal(d.getElementById('messageText').value, '');
  assert.equal(d.getElementById('processing').hidden, true);
  let keyboardSubmits = 0;
  d.getElementById('composer').requestSubmit = () => keyboardSubmits++;
  d.getElementById('messageText').dispatchEvent(new w.KeyboardEvent('keydown', {key:'Enter',ctrlKey:true}));
  d.getElementById('messageText').dispatchEvent(new w.KeyboardEvent('keydown', {key:'Enter',shiftKey:true}));
  assert.equal(keyboardSubmits, 1);
  Object.defineProperty(d.getElementById('messageText'), 'scrollHeight', {value:300});
  d.getElementById('messageText').dispatchEvent(new w.Event('input'));
  assert.equal(d.getElementById('messageText').style.height, '160px'); w.close();
});
