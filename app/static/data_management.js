'use strict';
let personalDataClearing = false;
const resetPhrase = 'DELETE ALL MY DATA';
function clearPersonalClientState() {
  const user = state.user;
  for (const storage of ['localStorage', 'sessionStorage']) {
    try {
      for (const key of [`lifeInbox.pace.${user.id}`, `lifeInbox.pace.${user.email}`, 'lifeInbox.lastVisit', `lifeInbox.resetResult.${user.id}`]) {
        window[storage].removeItem(key);
      }
    } catch { /* Storage is optional. Never clear another app's or user's storage. */ }
  }
  Object.assign(state, {messages: [], commitments: [], briefing: {}, commandTarget: null, undoItem: null,
    retry: null, ai: {}, focusId: null, focusEnd: null, focusFinished: false, memoryOffset: 0, previousVisit: null});
  state.memoryGeneration++;
  for (const id of ['messages', 'memoryList', 'activityList', 'commitmentList', 'workSessions', 'dayPlanEditor', 'smartBriefing', 'writingHelp', 'returnNote']) {
    document.getElementById(id)?.replaceChildren();
  }
  for (const id of ['messageText', 'memoryQuery']) {
    const input = document.getElementById(id); if (input) input.value = '';
  }
  document.dispatchEvent(new Event('lifeInbox:draftSaved'));
}
function reloadAfterPersonalDataClear() {
  window.location.replace('/#today');
  window.location.reload();
}
async function openClearAllMyData() {
  if (personalDataClearing) return;
  const root = openDialog('Permanently delete all your Life Inbox data?');
  root.append(el('p', '', 'This will permanently delete your saved notes, conversations, tasks, commitments, reminders, uploaded content, and other eligible personal application data. Your application code and account infrastructure will remain. This action cannot be undone without a backup.'));
  const status = el('p', 'muted', 'Checking your account and data…'); status.setAttribute('role', 'status'); root.append(status);
  try {
    const scope = await api('/api/assistant/data/prepare', jsonOptions('POST', {}));
    if (scope.diagnostics) root.append(el('p', 'muted',
      'Local development · Life Inbox SQLite database · permitted data directory. Only your account’s data will be cleared.'));
    const names = {inbox_items:'Saved notes, links and rich captures', assistant_exchanges:'Assistant messages',
      assistant_commitments:'Commitments, waiting-for items and suggestions', work_sessions:'Planned sessions', work_progress:'Saved work progress',
      tasks:'Tasks and reminders', email_alert_deliveries:'Email jobs and history', email_alert_preferences:'Email settings',
      assistant_embeddings:'Embeddings', activity_history:'Activity history', personal_preferences:'Personal preferences',
      topics:'Topics', analysis_runs:'Analyses and saved summaries', item_insights:'Note insights', item_relations:'Note relations',
      note_categories:'Note categories', task_source_items:'Task source links', calendar_action_receipts:'Calendar receipts', notes:'Owned legacy note copies'};
    const list = el('ul', 'data-reset-counts');
    for (const [name, count] of Object.entries(scope.counts)) list.append(el('li', '', `${names[name] || name}: ${count}`));
    list.append(el('li', '', `Exclusively owned uploaded files/thumbnails: ${scope.files}`), el('li', '', `Shared files preserved: ${scope.shared_files_preserved}`));
    if (Object.hasOwn(scope.counts, 'notes')) list.append(el('li', '', scope.legacy_policy));
    root.append(list, el('p', 'muted', scope.backup_policy), el('p', 'muted', 'Previously sent email, downloaded calendar files, provider logs and external copies cannot be erased here. An email already being processed must finish before reset.'));
    const label = el('label', '', `Type ${resetPhrase} to confirm`);
    const input = el('input', 'data-reset-phrase'); input.autocomplete = 'off'; input.spellcheck = false; input.maxLength = 80; label.append(input);
    const actions = el('div', 'dialog-actions');
    const cancel = button('Cancel', 'secondary', () => $('detailDialog').close());
    const remove = button('Permanently Delete All My Data', 'data-reset-confirm', async () => {
      if (personalDataClearing || input.value !== resetPhrase) return;
      personalDataClearing = true; remove.disabled = true; cancel.disabled = true; input.disabled = true;
      const preventClose = event => event.preventDefault(); $('detailDialog').addEventListener('cancel', preventClose);
      $('closeDialog').disabled = true; status.textContent = 'Backing up your data and clearing active records…';
      try {
        const result = await api('/api/assistant/data/clear', jsonOptions('POST', {confirmation: input.value, token: scope.token}));
        clearPersonalClientState();
        let receiptSaved = false;
        try {
          sessionStorage.setItem(`lifeInbox.resetResult.${state.user.id}`, JSON.stringify(result));
          receiptSaved = true;
        } catch { /* Show the success dialog until the user navigates. */ }
        try {
          localStorage.setItem(`lifeInbox.resetVersion.${state.user.id}`, String(Date.now()));
        } catch { /* Other tabs still lose backend access to old context. */ }
        root.replaceChildren(el('h3', '', result.message), el('p', '', result.detail), el('p', 'muted', 'Private recovery backup: ' + result.backup_path),
          button('Open My Day', 'primary', reloadAfterPersonalDataClear));
        notify(result.message + ' ' + result.detail);
        if (receiptSaved) reloadAfterPersonalDataClear();
      } catch (error) {
        status.className = 'error'; status.textContent = error.message;
      } finally {
        personalDataClearing = false; remove.disabled = input.value !== resetPhrase; cancel.disabled = false; input.disabled = false;
        $('closeDialog').disabled = false; $('detailDialog').removeEventListener('cancel', preventClose);
      }
    });
    remove.disabled = true;
    input.addEventListener('input', () => { remove.disabled = personalDataClearing || input.value !== resetPhrase; });
    actions.append(cancel, remove); status.textContent = ''; root.append(label, actions); cancel.focus();
  } catch (error) { status.className = 'error'; status.textContent = error.message; }
}
$('clearAllMyData').addEventListener('click', openClearAllMyData);
window.addEventListener('storage', event => {
  if (state.user && event.key === `lifeInbox.resetVersion.${state.user.id}`) {
    clearPersonalClientState(); reloadAfterPersonalDataClear();
  }
});
window.addEventListener('load', () => {
  // Auth/startup may still be in progress. The success receipt is displayed once after sign-in resolves.
  const receipt = () => {
    if (!state.user) return;
    try {
      const key = `lifeInbox.resetResult.${state.user.id}`, raw = sessionStorage.getItem(key);
      if (raw) { sessionStorage.removeItem(key); const result = JSON.parse(raw); notify(result.message + ' ' + result.detail + ' Private recovery backup: ' + result.backup_path); }
    } catch { /* Optional receipt only. */ }
  };
  receipt(); document.addEventListener('lifeInbox:commitments', receipt, {once: true});
});
