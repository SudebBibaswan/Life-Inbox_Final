// Real settings DOM + handlers, mocked backend, no external email.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {createRequire} = require('node:module');
const {JSDOM} = createRequire(path.resolve('.venv/ui-check/package.json'))('jsdom');
const wait = () => new Promise(resolve => setTimeout(resolve, 0));
function setup() {
  const dom = new JSDOM('<div id="root"></div>', {runScripts:'outside-only'});
  const w = dom.window, calls = [];
  let fail = false;
  const result = {provider:'brevo', preferences:{provider:'brevo', address:'owner@example.com', timezone_name:'UTC', enabled:1}, history:[]};
  w.openDialog = () => { const root=w.document.getElementById('root'); root.replaceChildren(); return root; };
  w.el = (tag, cls, text) => { const n=w.document.createElement(tag); if (cls) n.className=cls; if (text) n.textContent=text; return n; };
  w.button = (text, cls, action) => { const n=w.el('button', cls, text); n.type='button'; n.addEventListener('click', action); return n; };
  w.jsonOptions = (method, body) => ({method, body});
  w.api = async (url, options) => {
    calls.push({url, options}); if (fail) throw Error('Configuration unavailable');
    return url.endsWith('/test') ? {state:'sent', message:'Accepted by Brevo; inbox delivery is not confirmed.'} : result;
  };
  w.openEmailSettings = async () => {};
  w.eval(fs.readFileSync('app/static/brevo_settings.js','utf8') + '\nwindow.renderBrevoSettings = renderBrevoSettings;');
  w.renderBrevoSettings(result);
  return {w, calls, fail() {fail=true;}, dom};
}
test('Existing email settings save Brevo consent and authorized recipient', async () => {
  const s=setup(), d=s.w.document;
  const form=d.querySelector('form');
  form.querySelector('input[type=email]').value='authorized@example.com';
  form.querySelectorAll('input[type=checkbox]')[1].checked=true;
  form.dispatchEvent(new s.w.Event('submit', {cancelable:true})); await wait();
  assert.equal(s.calls[0].url, '/api/alerts/email/settings');
  assert.equal(s.calls[0].options.body.provider,'brevo');
  assert.equal(s.calls[0].options.body.address,'authorized@example.com');
  assert.equal(s.calls[0].options.body.consent,true); s.dom.window.close();
});
test('Test email reports provider acceptance and failure accurately', async () => {
  const s=setup(), d=s.w.document;
  const control=[...d.querySelectorAll('button')].find(n=>n.textContent==='Send Test Email');
  control.click(); assert.equal(control.disabled,true); await wait();
  assert.equal(s.calls[0].options.body.confirm,true);
  assert.match(d.querySelector('[role=status]').textContent,/Accepted by Brevo/);
  s.fail(); control.click(); await wait();
  assert.equal(control.disabled,false);
  assert.equal(d.querySelector('[role=status]').textContent,'Configuration unavailable'); s.dom.window.close();
});

test('Brevo-only interface has no legacy form and verification reports backend result', async () => {
  const s=setup(), d=s.w.document;
  assert.equal(d.querySelector('input[type=password]'), null);
  assert(!/Gmail|app password|daily check-in/i.test(d.body.textContent));
  assert.match(d.body.textContent,/Server-managed configuration/);
  const verify=[...d.querySelectorAll('button')].find(n=>n.textContent==='Verify Brevo Configuration');
  s.w.api=async (url, options) => { s.calls.push({url,options}); return {state:'valid',message:'Provider verified; no email sent.'}; };
  verify.click(); assert.equal(verify.disabled,true); await wait();
  assert.equal(s.calls[0].url,'/api/alerts/email/verify');
  assert.equal(d.querySelector('[role=status]').textContent,'Provider verified; no email sent.');
  assert.equal(verify.disabled,false); s.dom.window.close();
});

test('failed enable preserves form and recipient; duplicate submission is blocked', async () => {
  const s=setup(), d=s.w.document, form=d.querySelector('form');
  form.querySelector('input[type=email]').value='authorized@example.com';
  form.querySelectorAll('input[type=checkbox]')[1].checked=true;
  s.fail();
  form.dispatchEvent(new s.w.Event('submit',{cancelable:true}));
  form.dispatchEvent(new s.w.Event('submit',{cancelable:true}));
  assert.equal(form.querySelector('button[type=submit]').disabled,true); await wait();
  assert.equal(s.calls.length,1);
  assert.equal(d.querySelector('form'),form);
  assert.equal(form.querySelector('input[type=email]').value,'authorized@example.com');
  assert.equal(form.querySelector('[role=status]').textContent,'Configuration unavailable');
  assert.equal(form.querySelector('button[type=submit]').disabled,false); s.dom.window.close();
});
