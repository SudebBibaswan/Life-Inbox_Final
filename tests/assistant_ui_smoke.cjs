// Isolated DOM checks. No real inbox, browser, API key, or paid provider.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {randomUUID} = require('node:crypto');
const {createRequire} = require('node:module');
const {JSDOM, VirtualConsole} = createRequire(path.resolve('.venv/ui-check/package.json'))('jsdom');
const root = process.cwd();
const failures = [];
const virtualConsole = new VirtualConsole();
virtualConsole.on('jsdomError', (error) => failures.push(error));
const dom = new JSDOM(fs.readFileSync(path.join(root, 'app/templates/assistant.html'), 'utf8'), {
  url: 'http://localhost/', runScripts: 'outside-only', pretendToBeVisual: true, virtualConsole,
});
const w = dom.window, d = w.document;
w.HTMLElement.prototype.scrollIntoView = function () {};
w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
w.HTMLDialogElement.prototype.close = function () { this.open = false; };
Object.defineProperty(w.crypto, 'randomUUID', {value: randomUUID});
let messages = [], commitments = [], captures = [], copied = '', connected = false, firstAIFailure = true;
let emailConnected = false, emailPrefs = null;
Object.defineProperty(w.navigator, 'clipboard', {value: {writeText: async (text) => { copied = text; }}});
w.fetch = async (input, options = {}) => {
  const url = new URL(input, 'http://localhost'), route = url.pathname;
  let body;
  if (route === '/api/auth/me') body = {display_name: 'Test Owner', email: 'test@example.com'};
  else if (route === '/api/auth/options') body = {require_login: false, password_accounts: true};
  else if (route === '/api/alerts/email/settings') {
    if (options.method === 'POST') {
      const payload = JSON.parse(options.body); assert.equal(payload.consent, true);
      assert.equal(payload.provider, 'brevo');
      emailConnected = true; emailPrefs = {provider:'brevo', address: payload.address, timezone_name: payload.timezone_name,
        daily_hour: payload.daily_hour, include_titles: payload.include_titles, enabled: 1};
    }
    if (options.method === 'DELETE') { emailConnected = false; emailPrefs.enabled = 0; }
    body = {provider:'brevo', connected:false, server_configured:true, preferences: emailPrefs, attempts_today: 0, daily_cap: 3, history: []};
  }
  else if (route === '/api/alerts/email/test') body = {state: 'sent', message: 'Accepted by Brevo.'};
  else if (route === '/api/integrations/apps') body = {gmail: {connected: emailConnected, enabled: emailConnected, attempts_today: 0, daily_cap: 3}, calendar: {mode: 'file_export', live_connected: false}, ai: {connected}};
  else if (/^\/api\/integrations\/calendar-file\/\d+\/preview$/.test(route)) body = {title: 'Send the revised quote', local_start: '2026-10-17T09:00:00+00:00', utc_start: '2026-10-17T09:00:00+00:00'};
  else if (route === '/api/assistant/ai/settings') {
    if (options.method === 'POST' && firstAIFailure) {
      firstAIFailure = false;
      return {ok:false,status:429,json:async()=>({detail:'OpenAI API quota reached. The new key was not saved.',
        ai_error:{category:'quota',stage:'provider_request',code:'insufficient_quota',diagnostic_id:'test-diagnostic'}})};
    }
    if (options.method === 'POST') {
      const payload = JSON.parse(options.body);
      assert.equal(payload.consent, true);
      assert.equal(payload.provider, 'gemini');
      assert.equal(payload.model, 'gemini-3.5-flash-lite');
      connected = true;
    }
    if (options.method === 'DELETE') connected = false;
    body = {connected, mode: connected ? 'live' : 'local', model: 'gpt-5-mini', calls: 0, tokens: 0, last_ms: 0};
  }
  else if (route === '/api/assistant/settings') body = {timezone: 'UTC'};
  else if (route === '/api/assistant/commitments') body = {reference_date: '2026-10-17', items: commitments};
  else if (route === '/api/assistant/messages' && options.method === 'POST') {
    const payload = JSON.parse(options.body), id = messages.length + 1;
    captures.push({id, raw_text: payload.text, item_type: 'text', created_at: '2026-10-17T12:00:00Z'});
    body = {id, text: payload.text, reply: 'Saved. Review your suggestion.', mode: 'capture_local',
      source_item_id: id, created_at: '2026-10-17T12:00:00Z', citations: []};
    messages.push(body);
    commitments.push({id, exchange_id: id, title: payload.text, status: 'proposed', kind: 'commitment',
      source_item_id: id, timing_text: 'today', due_on: '2026-10-17', context: '',
      created_at: '2026-10-17T12:00:00Z', updated_at: '2026-10-17T12:00:00Z'});
  } else if (route === '/api/assistant/messages') body = messages;
  else if (/^\/api\/assistant\/commitments\/\d+\/draft$/.test(route)) body = {text: 'Hi, checking in.', source_item_id: 1, sent: false};
  else if (/^\/api\/assistant\/commitments\/\d+$/.test(route)) {
    const id = Number(route.split('/').pop()), item = commitments.find((item) => item.id === id);
    Object.assign(item, JSON.parse(options.body)); body = item;
  } else if (route === '/api/items') body = captures;
  else if (/^\/api\/items\/\d+$/.test(route)) body = captures.find((item) => item.id === Number(route.split('/').pop()));
  else throw new Error('Unexpected API path ' + route);
  // Real fetch returns detached JSON objects.
  return {ok: true, status: 200, json: async () => JSON.parse(JSON.stringify(body))};
};
const wait = async () => { for (let i = 0; i < 8; i++) await new Promise((resolve) => setTimeout(resolve, 0)); };
const clickText = (root, text) => {
  const node = [...root.querySelectorAll('button')].find((button) => button.textContent === text);
  assert(node, 'Button missing: ' + text); node.click();
};
const submit = (form) => form.dispatchEvent(new w.Event('submit', {bubbles: true, cancelable: true}));
(async () => {
  w.eval(fs.readFileSync('app/static/timestamps.js', 'utf8'));
  w.eval(fs.readFileSync(path.join(root, 'app/static/assistant.js'), 'utf8') + '\n' +
    fs.readFileSync(path.join(root, 'app/static/brevo_settings.js'), 'utf8') +
    '\nwindow.testClock = updateFocusClock; window.testRefresh = refreshCommitments;');
  await wait();
  assert.equal(d.getElementById('ownerName').textContent, 'Test Owner');
  assert.equal(d.querySelector('[data-view="conversation"]').getAttribute('aria-current'), 'page');
  d.getElementById('openAISettings').click();
  const settings = d.querySelector('#detailDialog form');
  const aiProvider = settings.querySelector('select');
  assert.deepEqual(Array.from(aiProvider.options, option => option.value), ['openai', 'gemini']);
  settings.querySelector('input[type="password"]').value = 'old-key';
  aiProvider.value = 'gemini'; aiProvider.dispatchEvent(new w.Event('change'));
  assert.equal(settings.querySelector('input[type="password"]').value, '');
  settings.querySelector('input[type="password"]').value = 'sk-fixture-not-a-real-key';
  settings.querySelector('input[type="checkbox"]').checked = true;
  submit(settings); await wait();
  assert.equal(d.getElementById('aiModeLabel').textContent, 'Local mode');
  assert.equal(settings.querySelector('input[type="password"]').value, '');
  assert.match(settings.querySelector('[role=status]').textContent, /quota.*\n.*provider_request.*insufficient_quota.*test-diagnostic/);
  settings.querySelector('input[type="password"]').value = 'sk-fixture-not-a-real-key';
  submit(settings); await wait();
  assert.equal(d.getElementById('aiModeLabel').textContent, 'Live AI');
  assert.equal(settings.querySelector('input[type="password"]').value, '');
  assert(!JSON.stringify(w.localStorage).includes('sk-fixture'));
  d.getElementById('openAISettings').click();
  clickText(d.getElementById('dialogContent'), 'Forget key & use local mode'); await wait();
  assert.equal(d.getElementById('aiModeLabel').textContent, 'Local mode');
  d.getElementById('openEmailSettings').click(); await wait();
  const emailForm = d.querySelector('#detailDialog form');
  emailForm.querySelector('input[type="email"]').value = 'fixture@gmail.com';
  assert.equal(emailForm.querySelector('input[type="password"]'), null);
  emailForm.querySelectorAll('input[type="checkbox"]')[1].checked = true;
  submit(emailForm); await wait();
  assert.equal(emailConnected, true);
  clickText(d.getElementById('dialogContent'), 'Send Test Email'); await wait();
  assert.match(d.getElementById('dialogContent').textContent, /Accepted by Brevo/);
  clickText(d.getElementById('dialogContent'), 'Pause email reminders'); await wait();
  assert.equal(emailConnected, false);
  d.getElementById('closeDialog').click();
  d.getElementById('emailStatusButton').click(); await wait();
  assert.equal(d.getElementById('dialogTitle').textContent, 'Email reminders · Brevo');
  assert.equal(d.querySelector('#dialogContent input[type=password]'), null);
  assert(!/Google app password|Configure Gmail/i.test(d.getElementById('dialogContent').textContent));
  d.getElementById('closeDialog').click();
  const text = 'Send <img src=x onerror="alert(1)"> the proposal today.';
  d.getElementById('messageText').value = text;
  submit(d.getElementById('composer')); await wait();
  assert.equal(d.querySelector('.message-user').textContent, text);
  assert.equal(d.querySelectorAll('.message-user img').length, 0);
  assert.equal(d.querySelectorAll('.exchange .commitment-card').length, 1);
  assert.equal(d.getElementById('messageText').value, '');
  clickText(d.querySelector('.exchange'), 'Review & confirm');
  const form = d.querySelector('#detailDialog form');
  form.querySelector('textarea').value = 'Send the revised quote';
  form.querySelector('input[type="date"]').value = '2026-10-17';
  submit(form); await wait();
  assert.equal(commitments[0].status, 'open');
  assert.equal(d.getElementById('detailDialog').open, false);
  w.location.hash = 'today'; await wait();
  assert.equal(d.getElementById('view-today').hidden, false);
  assert.match(d.getElementById('commitmentList').textContent, /Send the revised quote/);
  assert.equal(d.getElementById('todayStats').hidden, true);
  d.querySelector('[data-pace="one"]').click();
  assert.equal(d.getElementById('commitmentList').hidden, true);
  assert.match(d.getElementById('oneThing').textContent, /Send the revised quote/);
  const firstStep = d.getElementById('focusStep');
  firstStep.value = 'Open the quote'; firstStep.dispatchEvent(new w.Event('input'));
  d.getElementById('focusLength').value = '120';
  d.getElementById('focusLength').dispatchEvent(new w.Event('change'));
  assert.equal(d.getElementById('focusClock').textContent, '2:00');
  d.getElementById('toggleFocus').click();
  assert.equal(d.getElementById('toggleFocus').textContent, 'Pause focus');
  d.getElementById('toggleFocus').click();
  assert.equal(d.getElementById('focusLength').disabled, false);
  assert.equal(commitments[0].status, 'open');
  clickText(d.getElementById('oneThing'), 'Stop timer');
  assert.equal(d.getElementById('focusClock').textContent, '2:00');
  const realNow = w.Date.now;
  d.getElementById('toggleFocus').click();
  w.Date.now = () => realNow() + 121000;
  w.testClock();
  assert.equal(d.getElementById('focusClock').textContent, '0:00');
  assert.match(d.getElementById('focusStatus').textContent, /Time is up/);
  assert.equal(commitments[0].status, 'open');
  w.Date.now = realNow;
  const originalCount = commitments.length;
  for (let id = 20; id < 24; id++) commitments.push({...commitments[0], id, title: 'Extra plan ' + id});
  commitments.push({...commitments[0], id: 30, title: 'Blocked plan', details: {dependency: 'Approval'}});
  await w.testRefresh();
  assert.equal(d.getElementById('focusStep').value, 'Open the quote');
  assert.equal(d.getElementById('focusLength').value, '120');
  d.getElementById('toggleFocus').click();
  assert.equal(d.getElementById('focusClock').textContent, '2:00');
  clickText(d.getElementById('oneThing'), 'Stop timer');
  assert(!d.getElementById('focusPlan').textContent.includes('Blocked plan'));
  d.querySelector('[data-pace="calm"]').click();
  assert.equal(d.querySelectorAll('#commitmentList .commitment-card').length, 3);
  clickText(d.getElementById('commitmentList'), 'See all 6 in this list');
  assert.equal(d.querySelectorAll('#commitmentList .commitment-card').length, 6);
  commitments.splice(originalCount);
  await w.testRefresh();
  d.querySelector('[data-pace="overview"]').click();
  assert.equal(d.getElementById('todayStats').hidden, false);
  d.querySelector('[data-pace="one"]').click();
  assert.equal(d.getElementById('focusStep').value, 'Open the quote');
  d.querySelector('[data-pace="calm"]').click();
  clickText(d.getElementById('commitmentList'), 'Calendar reminder');
  submit(d.querySelector('#detailDialog form')); await wait();
  assert.match(d.getElementById('dialogContent').textContent, /Download calendar file/);
  d.getElementById('closeDialog').click();
  clickText(d.getElementById('commitmentList'), 'Prepare follow-up'); await wait();
  d.querySelector('.draft-text').value = 'Hi Meera, checking in.';
  clickText(d.getElementById('dialogContent'), 'Copy draft'); await wait();
  assert.equal(copied, 'Hi Meera, checking in.');
  d.getElementById('closeDialog').click();
  clickText(d.getElementById('commitmentList'), 'Done'); await wait();
  assert.equal(d.getElementById('completionToast').hidden, false);
  d.getElementById('undoCompletion').click(); await wait();
  assert.equal(commitments[0].status, 'open');
  clickText(d.getElementById('commitmentList'), 'Done'); await wait();
  d.querySelector('[data-filter="completed"]').click();
  assert.match(d.getElementById('commitmentList').textContent, /Completed/);
  clickText(d.getElementById('commitmentList'), 'Reopen'); await wait();
  assert.equal(commitments[0].status, 'open');
  w.location.hash = 'memory'; await wait();
  assert.equal(d.querySelectorAll('.memory-card').length, 1);
  clickText(d.getElementById('memoryList'), 'Open original ↗'); await wait();
  assert.equal(d.querySelector('.dialog-copy').textContent, text);
  assert.equal(d.querySelectorAll('.dialog-copy img').length, 0);
  d.getElementById('closeDialog').click();
  w.location.hash = 'apps'; await wait();
  assert.match(d.getElementById('appsList').textContent, /File export/);
  assert.equal(failures.length, 0, failures.map(String).join('\n'));
  console.log('PASS: Calm list cap, One thing selection/step, timer pause/stop/expiry, Overview, AI, email, calendar, capture, review, drafts, completion/undo and Memory.');
  w.close();
  const authDom = new JSDOM(fs.readFileSync(path.join(root, 'app/templates/assistant.html'), 'utf8'), {
    url: 'http://localhost/', runScripts: 'outside-only', pretendToBeVisual: true, virtualConsole,
  });
  const authWindow = authDom.window, authDocument = authWindow.document, authRequests = [];
  authWindow.fetch = async (input, options = {}) => {
    authRequests.push(input);
    const isOptions = input === '/api/auth/options';
    return {ok: isOptions, status: isOptions ? 200 : 401,
      json: async () => isOptions ? {require_login: true} : {detail: 'Email or password is incorrect.'}};
  };
  authWindow.eval(fs.readFileSync('app/static/timestamps.js', 'utf8'));
  authWindow.eval(fs.readFileSync(path.join(root, 'app/static/assistant.js'), 'utf8'));
  await wait();
  assert.equal(authDocument.getElementById('authGate').hidden, false);
  assert.equal(authDocument.getElementById('workspaceShell').hidden, true);
  assert(!authRequests.includes('/api/assistant/messages'));
  authDocument.getElementById('accountEmail').value = 'fixture@example.com';
  authDocument.getElementById('accountPassword').value = 'wrong-test-only-password';
  authDocument.getElementById('passwordAccountForm').dispatchEvent(new authWindow.Event('submit', {cancelable: true}));
  await wait();
  assert.equal(authDocument.getElementById('accountPassword').value, '');
  assert.match(authDocument.getElementById('accountError').textContent, /incorrect/);
  assert.equal(failures.length, 0, failures.map(String).join('\n'));
  authWindow.close();
  console.log('PASS: private-account gate blocks data loading; failed sign-in clears the password and shows the error.');
})().catch((error) => { console.error(error); w.close(); process.exitCode = 1; });
