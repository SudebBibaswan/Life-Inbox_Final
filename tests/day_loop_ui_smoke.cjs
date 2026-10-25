// Temporary DOM and mocked APIs: no personal inbox, live browser or provider.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {createRequire} = require('node:module');
const {JSDOM, VirtualConsole} = createRequire(path.resolve('.venv/ui-check/package.json'))('jsdom');
const failures = [], calls = [];
const virtualConsole = new VirtualConsole();
virtualConsole.on('jsdomError', error => failures.push(error));
let sessions = [], rejectCheckpoint = false;
const wait = async () => { for (let i = 0; i < 8; i++) await new Promise(resolve => setTimeout(resolve, 0)); };
function click(root, text) {
  const button = [...root.querySelectorAll('button')].find(b => b.textContent === text);
  assert(button, 'Missing button: ' + text); button.click();
}
function field(root, text) {
  const label = [...root.querySelectorAll('label')].find(l => l.firstChild.textContent === text);
  assert(label, 'Missing label: ' + text); return label.querySelector('input,textarea,select');
}
function makeDom() {
  const dom = new JSDOM(fs.readFileSync('app/templates/assistant.html', 'utf8'), {
    url: 'http://localhost/', runScripts: 'outside-only', pretendToBeVisual: true, virtualConsole,
  });
  const w = dom.window;
  w.fetch = async (path, options = {}) => {
    calls.push([path, options.method]);
    let body, status = 200;
    const payload = options.body ? JSON.parse(options.body) : null;
    if (path === '/api/day') body = {sessions, now: '2030-01-02T09:00:00+00:00',
      email: {enabled: false, connected: false, daily_cap: 3, attempts_today: 0}};
    else if (path === '/api/day/preview') body = {mode: 'local', notice: 'Local plan. Review your steps.',
      window_start: '2030-01-02T10:00:00+00:00', timezone_name: 'UTC', available_minutes: 30,
      blocks: [{commitment_id: 1, title: 'Write <img src=x> assignment', starts_at: '2030-01-02T10:00:00+00:00',
        minutes: 10, first_step: 'Open the brief', steps: ['Open the brief', 'Draft an outline'], resume: {}}]};
    else if (path === '/api/day/confirm') {
      assert.equal(payload.blocks[0].email_reminder, false, 'No implicit email consent');
      sessions = payload.blocks.map((b, index) => ({...b, id: index + 1, timezone_name: 'UTC',
        title: 'Write <img src=x> assignment', commitment_status: 'open', state: 'planned', ready: true,
        updated_at: 'v1', progress: {resource_url: b.resource_url}}));
      body = {sessions};
    } else if (path === '/api/day/sessions/1') {
      if (rejectCheckpoint) { status = 409; body = {detail: 'Please try again.'}; }
      else {
        assert.equal(payload.expected_version, sessions[0].updated_at);
        const row = sessions[0]; row.state = {start: 'active', pause: 'paused', done: 'done', move: 'planned', skip: 'skipped'}[payload.action];
        row.updated_at += 'x';
        if (payload.progress) row.progress = payload.progress;
        if (payload.action === 'move') { row.starts_at = payload.starts_at; row.minutes = payload.minutes; }
        if (payload.action === 'done') row.commitment_status = 'completed';
        body = row;
      }
    } else throw new Error('Unexpected API: ' + path);
    return {ok: status < 400, status, json: async () => JSON.parse(JSON.stringify(body))};
  };
  w.eval(fs.readFileSync('app/static/timestamps.js', 'utf8'));
  w.eval(fs.readFileSync('app/static/day_loop.js', 'utf8'));
  return dom;
}
(async () => {
  let dom = makeDom(), w = dom.window, d = w.document;
  assert.equal(calls.length, 0, 'No private API fetch before authenticated workspace event');
  d.dispatchEvent(new w.Event('lifeInbox:commitments')); await wait();
  d.getElementById('openDayPlan').click();
  const form = d.getElementById('dayPlanForm');
  field(form, 'Date').value = '2030-01-02';
  field(form, 'Start of my free window').value = '10:00';
  form.dispatchEvent(new w.Event('submit', {cancelable: true})); await wait();
  assert.equal(sessions.length, 0, 'Preview must not save');
  const preview = d.getElementById('dayPlanPreview');
  assert.equal(preview.querySelectorAll('img').length, 0, 'Task titles must stay text');
  field(preview, 'A first step I can actually start').value = 'Read the marking rubric';
  field(preview, 'Link to the material (optional)').value = 'https://example.com/brief';
  click(preview, 'Approve these sessions'); await wait();
  assert.equal(sessions[0].first_step, 'Read the marking rubric');
  assert.equal(d.getElementById('dayPlanEditor').hidden, true);
  let card = d.querySelector('.session-card');
  assert.equal(card.querySelector('a').href, 'https://example.com/brief');
  click(card, 'Start this step'); await wait();
  card = d.querySelector('.session-card'); assert.match(card.textContent, /Working/);
  click(card, 'Save where I stopped');
  let edit = card.querySelector('form');
  field(edit, 'What did I finish?').value = 'Outlined three points';
  field(edit, 'Exactly what should I do next?').value = 'Write paragraph one';
  d.dispatchEvent(new w.Event('lifeInbox:commitments')); await wait();
  assert.equal(field(d.querySelector('.session-editor'), 'Exactly what should I do next?').value, 'Write paragraph one', 'Polling must not erase text');
  rejectCheckpoint = true;
  edit.dispatchEvent(new w.Event('submit', {cancelable: true})); await wait();
  assert.equal(field(edit, 'Exactly what should I do next?').value, 'Write paragraph one');
  assert.equal(edit.querySelector('button').disabled, false, 'Retry available after failure');
  rejectCheckpoint = false;
  edit.dispatchEvent(new w.Event('submit', {cancelable: true})); await wait();
  assert.equal(sessions[0].state, 'paused');
  dom.window.close();
  dom = makeDom(); w = dom.window; d = w.document;
  d.dispatchEvent(new w.Event('lifeInbox:commitments')); await wait();
  card = d.querySelector('.session-card');
  assert.match(card.textContent, /Write paragraph one/);
  assert.match(card.textContent, /Outlined three points/);
  click(card, 'Move / shorten session');
  edit = card.querySelector('form');
  field(edit, 'New time in this browser’s timezone').value = '2030-01-03T11:00';
  edit.dispatchEvent(new w.Event('submit', {cancelable: true})); await wait();
  assert.equal(sessions[0].minutes, 10);
  card = d.querySelector('.session-card'); click(card, 'Mark whole plan done');
  assert.equal(sessions[0].state, 'planned', 'Completing whole commitment needs explicit confirmation');
  click(card, 'Yes, the whole plan is finished'); await wait();
  assert.equal(sessions[0].state, 'done');
  assert.equal(d.querySelectorAll('.session-card').length, 0);
  assert.equal(failures.length, 0, failures.map(String).join('\n'));
  dom.window.close();
  console.log('PASS: reviewed plan, explicit email opt-in, safe titles, resource link, start, durable resume, polling/error text preservation, move and confirmed completion.');
})().catch(error => { console.error(error); process.exitCode = 1; });
