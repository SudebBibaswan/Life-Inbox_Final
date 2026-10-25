// Exercise the actual Activity handlers without jsdom or a live database.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync('app/static/timestamps.js', 'utf8') + '\n' + fs.readFileSync('app/static/assistant.js', 'utf8');
const handlers = source.slice(source.indexOf('let activityGeneration ='), source.indexOf('async function refreshCommitments()'));
function setup() {
  function node(text) {
    return {textContent: text, children: [], disabled: false,
      append(...children) { this.children.push(...children); },
      replaceChildren(...children) { this.children = children; },
      setAttribute() {}, addEventListener(type, action) { this.action = action; }, focus() { this.focused = true; },
      close() { this.closed = true; }};
  }
  const nodes = {activityList: node(), detailDialog: node(), clearActivity: node()};
  const root = node(), controls = [], calls = [];
  let fail = false, failRead = false;
  const context = vm.createContext({
    $: id => nodes[id], el: (tag, cls, text) => node(text),
    emptyState: (title, text) => ({title, text}), dateLabel: value => value,
    button: (label, cls, action) => { const control = node(label); control.action = action; controls.push(control); return control; },
    openDialog: () => root, notify() {}, jsonOptions: (method, body) => ({method, body}),
    api: async (...args) => { calls.push(args); if (fail || (failRead && args[0].endsWith('/activity'))) throw new Error('Server unavailable'); return {items: []}; },
  });
  vm.runInContext(handlers, context);
  return {context, nodes, root, controls, calls, setFailure() { fail = true; }, setReadFailure() { failRead = true; }};
}
test('Cancel sends no request and leaves feed untouched', () => {
  const s = setup(); s.nodes.activityList.append('existing');
  s.nodes.clearActivity.action(); s.controls.find(c => c.textContent === 'Cancel').action();
  assert.equal(s.calls.length, 0); assert.deepEqual(s.nodes.activityList.children, ['existing']);
  assert.equal(s.nodes.detailDialog.closed, true);
});
test('Confirm waits for backend and replaces feed with empty state', async () => {
  const s = setup(); s.context.confirmClearActivity();
  await s.controls.find(c => c.textContent === 'Clear Activity').action();
  assert.equal(s.calls[0][0], '/api/assistant/activity/clear');
  assert.equal(s.calls[0][1].body.confirm, true);
  assert.equal(s.calls[1][0], '/api/assistant/activity');
  assert.equal(s.nodes.activityList.children[0].title, "You're all caught up.");
});
test('Failed authoritative refresh does not claim an empty feed', async () => {
  const s = setup(); s.nodes.activityList.append('existing'); s.nodes.clearActivity.action(); s.setReadFailure();
  await s.controls.find(c => c.textContent === 'Clear Activity').action();
  assert.deepEqual(s.nodes.activityList.children, ['existing']);
  assert.equal(s.nodes.detailDialog.closed, undefined);
});
test('Failed clear preserves entries and allows retry', async () => {
  const s = setup(); s.nodes.activityList.append('existing'); s.context.confirmClearActivity(); s.setFailure();
  const clear = s.controls.find(c => c.textContent === 'Clear Activity'); await clear.action();
  assert.deepEqual(s.nodes.activityList.children, ['existing']); assert.equal(clear.disabled, false);
  assert.equal(s.nodes.detailDialog.closed, undefined);
});
test('Empty server feed and failed feed load have useful states', async () => {
  const s = setup(); await s.context.renderActivity();
  assert.equal(s.nodes.activityList.children[0].title, "You're all caught up.");
  s.setFailure(); await s.context.renderActivity();
  assert.equal(s.nodes.activityList.children[0].textContent, 'Server unavailable');
  assert.equal(s.controls.at(-1).textContent, 'Retry');
});
