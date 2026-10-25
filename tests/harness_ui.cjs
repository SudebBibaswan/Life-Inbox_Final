// Isolated DOM checks for harness UI states; no personal data or live providers.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {createRequire} = require('node:module');
const {randomUUID} = require('node:crypto');
const {JSDOM, VirtualConsole} = createRequire(path.resolve('.venv/ui-check/package.json'))('jsdom');
const errors = [], calls = [];
const console = new VirtualConsole(); console.on('jsdomError', error => errors.push(error));
const dom = new JSDOM(fs.readFileSync('app/templates/assistant.html', 'utf8'), {
  url: 'http://localhost/', runScripts: 'outside-only', pretendToBeVisual: true, virtualConsole: console,
});
const w = dom.window, d = w.document;
w.HTMLElement.prototype.scrollIntoView = function () {};
w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
w.HTMLDialogElement.prototype.close = function () { this.open = false; };
Object.defineProperty(w.crypto, 'randomUUID', {value: randomUUID});
let qualityFails = true;
const note = {id: 3, item_type: 'text', raw_text: 'Current note', title: '', version: 'a'.repeat(64),
  created_at: '2026-10-25', updated_at: '2026-10-25', history: [{at: '2026-10-24', text: 'Previous wording', title: '', category: null}]};
w.fetch = async (url, options = {}) => {
  calls.push({url, options}); let body;
  if (url === '/api/assistant/messages' && options.method === 'POST') {
    const payload = JSON.parse(options.body);
    assert.equal(payload.intent, 'ask');
    return {ok:true, json:async () => ({id:4, text:payload.text, mode:'ask_local', created_at:'2026-10-25',
      reply:"I couldn't find a saved plan for playing PlayStation 5 with your dad.", citations:[],
      meta:{verification:{status:'needs_review',reason:'Internal check'}, recovery:{reason:'Internal recovery'}}})};
  }
  if (url === '/api/auth/options') body = {require_login: false};
  else if (url === '/api/auth/me') body = {id: 1, display_name: 'Test owner', email: 'test@example.com'};
  else if (url === '/api/assistant/messages') body = [{id: 1, text: 'Invoice?', reply: 'Invoice remains unpaid.',
    mode: 'ask_local', created_at: '2026-10-25', citations: [{task_id: 7, title: 'Invoice'},
      {session_id:8,commitment_id:9,title:'Write report'}],
    meta: {verification: {status: 'verified', reason: 'Exact source quote checked.'},
      recovery: {reason: 'AI quota exhausted. Local excerpts shown.'}}},
    {id: 2, text: 'An old question', reply: 'Historical source. State: open | Due: unset', mode: 'ask_local',
      created_at: '2026-10-25', citations: [], meta: {}},
    {id: 3, text: 'A saved thought', reply: 'Saved to your memory. No new commitments were suggested.', mode: 'capture_local',
      created_at: '2026-10-25', citations: [], meta: {verification: {status:'verified',reason:'The exchange was saved.'}}}];
  else if (url === '/api/assistant/commitments') body = {reference_date: '2026-10-25', items: [], briefing: {},
    daily_review: {entries: [{title: 'Invoice', kind: 'stored task', task_id: 7, source_item_id: 3,
      reason: 'Stored in-app reminder: 2026-10-25.'}], suggestions_to_review: 2}};
  else if (url === '/api/assistant/activity') body = {items: []};
  else if (url === '/api/assistant/settings') body = {timezone: 'UTC'};
  else if (url === '/api/assistant/ai/settings') body = {connected: false};
  else if (url === '/api/assistant/memory-quality') {
    if (qualityFails) return {ok: false, status: 503, json: async () => ({detail: 'Comparison unavailable'})};
    body = {checked: 2, total: 2, notice: 'Local comparisons only.', suggestions: [{kind: 'possible_conflict', reason: 'Review both sources.',
      verification: {status: 'needs_review', reason: 'No data changed.'}, sources: [
        {item_id: 3, title: 'Invoice', excerpt: 'Invoice is paid.', created_at: '2026-10-24', updated_at: '2026-10-24'},
        {item_id: 4, title: 'Invoice update', excerpt: 'Invoice is not paid.', created_at: '2026-10-25', updated_at: '2026-10-25'}]}]};
  } else if (url === '/api/tasks?status=all') body = [{id: 7, text: 'Invoice', status: 'open', timing_confirmed: true,
    due_on: '2026-10-25', reminder_at: '2026-10-25', source_item_ids: [3]}];
  else if (url === '/api/day') body = {sessions:[{id:8,commitment_id:9,title:'Write report',
    starts_at:'2030-01-02T10:00:00+00:00',timezone_name:'UTC',minutes:25,state:'planned',
    first_step:'Open the report outline',email_reminder:0}]};
  else if (url === '/api/items/3') body = note;
  else if (url === '/api/assistant/notes/3') body = note;
  else if (url.startsWith('/api/items?')) body = [note];
  else throw Error('Unexpected request: ' + url);
  return {ok: true, json: async () => body};
};
const wait = async () => { for (let i = 0; i < 8; i++) await new Promise(r => setTimeout(r, 0)); };
const click = (root, text) => {
  const control = [...root.querySelectorAll('button')].find(b => b.textContent === text);
  assert(control, 'Missing control: ' + text); control.click();
};
(async () => {
  w.eval(fs.readFileSync('app/static/timestamps.js', 'utf8'));
  w.eval(fs.readFileSync('app/static/assistant.js', 'utf8') + '\n' + fs.readFileSync('app/static/note_management.js', 'utf8') + '\nwindow.testEdit = editSavedNote;');
  await wait();
  assert.match(d.getElementById('messages').textContent, /Invoice remains unpaid/);
  assert.doesNotMatch(d.getElementById('messages').textContent, /Verified|Exact source quote|quota exhausted/);
  assert.doesNotMatch(d.getElementById('messages').textContent, /Historical source|State:|Due:/);
  assert.match(d.getElementById('messages').textContent, /Please ask again/);
  click(d.getElementById('messages'), 'Source: Invoice · Stored task'); await wait();
  assert.match(d.getElementById('dialogContent').textContent, /Confirmed date/);
  assert.equal(d.querySelector('#dialogContent a').getAttribute('href'), '/inbox');
  d.getElementById('detailDialog').close();
  click(d.getElementById('messages'), 'Source: Write report · Work session'); await wait();
  assert.match(d.getElementById('dialogContent').textContent, /2030-01-02T10:00:00/);
  assert.match(d.getElementById('dialogContent').textContent, /Open the report outline/);
  d.getElementById('detailDialog').close();
  assert.equal(d.getElementById('dailyReview').open, false);
  assert.match(d.getElementById('dailyReviewContent').textContent, /2 suggestions awaiting your approval/);
  d.getElementById('memoryQuality').open = true; await wait();
  assert.match(d.getElementById('memoryQualityContent').textContent, /Comparison unavailable/);
  qualityFails = false; click(d.getElementById('memoryQualityContent'), 'Retry comparison'); await wait();
  assert.match(d.getElementById('memoryQualityContent').textContent, /Possible change or contradiction/);
  assert.match(d.getElementById('memoryQualityContent').textContent, /No data changed/);
  assert.equal(calls.filter(c => ['POST','PATCH','PUT','DELETE'].includes(c.options.method)).length, 0);
  // Each Memory card opens confirmation for that record; Cancel never writes.
  w.location.hash = 'memory'; await wait();
  click(d.getElementById('memoryList'), 'Remove'); await wait();
  assert.match(d.getElementById('dialogTitle').textContent, /Remove this saved item/);
  assert.match(d.getElementById('dialogContent').textContent, /Current note/);
  assert(calls.some(c => c.url === '/api/assistant/notes/3' && !c.options.method));
  click(d.getElementById('dialogContent'), 'Cancel'); await wait();
  assert.equal(calls.filter(c => ['POST','PATCH','PUT','DELETE'].includes(c.options.method)).length, 0);
  click(d.getElementById('memoryQualityContent'), 'Open: Invoice'); await wait();
  assert.match(d.getElementById('dialogContent').textContent, /Current note/);
  d.getElementById('detailDialog').close();
  // Loading an old note version is a draft operation until the user submits Save Changes.
  w.testEdit(3); await wait();
  click(d.getElementById('dialogContent'), 'Review this version');
  assert.equal(d.querySelector('#dialogContent textarea').value, 'Previous wording');
  assert.match(d.getElementById('dialogContent').textContent, /loaded for review/);
  assert.equal(calls.filter(c => ['POST','PATCH','PUT','DELETE'].includes(c.options.method)).length, 0);
  assert.deepEqual(errors, []);
  d.getElementById('detailDialog').close();
  d.querySelector('[data-intent="ask"]').click();
  assert.equal(d.querySelector('[data-intent="ask"]').getAttribute('aria-pressed'), 'true');
  d.getElementById('messageText').value = 'When have I planned to play PlayStation 5 with my dad?';
  d.getElementById('composer').dispatchEvent(new w.Event('submit', {bubbles:true,cancelable:true})); await wait();
  const response = d.querySelector('#messages .exchange:last-child');
  assert.equal(response.querySelector('.message-reply').textContent, "I couldn't find a saved plan for playing PlayStation 5 with your dad.");
  assert.equal(response.querySelectorAll('.source-link,.ai-message-meta').length, 0);
  d.querySelector('[data-intent="capture"]').click();
  assert.equal(d.querySelector('[data-intent="capture"]').getAttribute('aria-pressed'), 'true');
  process.stdout.write('PASS: sourced task links, verification/recovery states, daily review, memory comparison retry, and review-only history restoration.\n');
})().catch(error => {process.stderr.write(error.stack + '\n'); process.exitCode = 1;}).finally(() => w.close());
