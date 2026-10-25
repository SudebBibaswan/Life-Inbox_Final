'use strict';

async function refreshNoteViews() {
  // Request generations prevent an older Memory response overwriting fresh data.
  state.memoryGeneration++;
  state.messages = await api('/api/assistant/messages', {cache:'no-store'});
  renderMessages();
  document.dispatchEvent(new Event('lifeInbox:draftSaved'));
  await Promise.all([loadMemory(), renderActivity(), refreshCommitments()]);
}

async function noteDialog(itemId, deleting) {
  const heading = deleting ? 'Remove this saved item from Memory?' : 'Edit saved note';
  const root = openDialog(heading);
  const requestId = crypto.randomUUID(); root.dataset.noteRequest = requestId;
  root.append(el('p', 'muted', 'Loading the current saved note…'));
  let note;
  try { note = await api(`/api/assistant/notes/${itemId}`, {cache:'no-store'}); }
  catch (error) { if (root.dataset.noteRequest === requestId) root.replaceChildren(el('p', 'error', error.message)); return; }
  if (!$('detailDialog').open || $('dialogTitle').textContent !== heading || root.dataset.noteRequest !== requestId) return;
  root.replaceChildren();
  const form = el('form', 'edit-form');
  const status = el('p', 'error'); status.setAttribute('role', 'status');
  const label = (text, input) => { const node = el('label', '', text); node.append(input); return node; };
  const text = el('textarea'); text.value = note.raw_text; text.required = true; text.maxLength = 2000;
  const title = el('input'); title.value = note.title || ''; title.maxLength = 200;
  const category = el('select');
  for (const [value, name] of [['','Leave unfiled'],['work','Work'],['study','Study'],['personal','Personal'],['ideas','Ideas'],['admin','Life admin']]) {
    const option = el('option', '', name); option.value = value; category.append(option);
  }
  category.value = note.category || '';
  if (deleting) form.append(el('p', 'dialog-copy', (note.title ? note.title + '\n' : '') +
    (note.raw_text || note.extracted_text || note.source_url || note.original_filename || 'Saved capture').slice(0, 300)),
    el('p', 'muted', 'This permanently removes this saved item from Memory, active views and retrieval. Uploaded files are deleted only when no saved item still references them. Independent tasks, commitments, reminders and historical messages remain. Backups and external copies are not erased.'));
  else form.append(label('Note content', text), label('Title (optional)', title), label('Category', category));
  if (!deleting && note.history?.length) {
    const history = el('details', 'card-evidence'); history.append(el('summary', '', 'Previous saved versions'));
    for (const entry of note.history.slice().reverse()) history.append(
      el('p', '', `${timeLabel(entry.at)} · ${entry.text.slice(0, 180)}`),
      button('Review this version', 'source-link', () => {
        text.value = entry.text; title.value = entry.title || ''; category.value = entry.category || '';
        status.textContent = 'Previous wording loaded for review. Save Changes to restore it.'; text.focus();
      }));
    form.append(history);
  }
  const actions = el('div', 'dialog-actions');
  const cancel = button('Cancel', 'secondary', () => $('detailDialog').close());
  const save = el('button', deleting ? 'secondary clear-activity' : 'primary', deleting ? 'Permanently Delete' : 'Save Changes'); save.type = 'submit';
  actions.append(cancel, save); form.append(status, actions); root.append(form);
  let busy = false;
  form.addEventListener('submit', async event => {
    event.preventDefault(); if (busy) return;
    if (!deleting && !text.value.trim()) { status.textContent = 'Enter note content.'; text.focus(); return; }
    busy = true; save.disabled = true; cancel.disabled = true; $('closeDialog').disabled = true;
    status.textContent = deleting ? 'Deleting…' : 'Saving…';
    try {
      const result = await api(`/api/assistant/notes/${itemId}`, jsonOptions(deleting ? 'DELETE' : 'PUT',
        deleting ? {confirm:true, expected_version:note.version} :
          {text:text.value, title:title.value, category:category.value || null, expected_version:note.version}));
      if (result.verification && result.verification.status !== 'verified') throw new Error(result.verification.reason);
      // Apply the confirmed canonical result even if a subsequent refresh fails.
      if (deleting) state.messages = state.messages.filter(m => m.source_item_id !== itemId);
      else for (const message of state.messages) if (message.source_item_id === itemId) {
        message.text = result.raw_text; message.note_category = result.category;
      }
      renderMessages(); $('detailDialog').close();
      try { localStorage.setItem('lifeInbox.noteChange.' + (state.user.id || state.user.email), crypto.randomUUID()); } catch { /* Optional cross-tab signal. */ }
      try { await refreshNoteViews(); notify(deleting ? 'Saved item removed from Memory.' : 'Note updated.'); }
      catch { notify((deleting ? 'Saved item removed.' : 'Note updated.') + ' Reload to refresh the remaining views.'); }
    } catch (error) { status.textContent = error.message; }
    finally { busy = false; save.disabled = false; cancel.disabled = false; $('closeDialog').disabled = false; }
  });
  if (!deleting) text.focus(); else cancel.focus();
  const preventClose = event => { if (busy) event.preventDefault(); };
  $('detailDialog').addEventListener('cancel', preventClose);
  $('detailDialog').addEventListener('close', () => $('detailDialog').removeEventListener('cancel', preventClose), {once:true});
}
function editSavedNote(id) { return noteDialog(id, false); }
function deleteSavedNote(id) { return noteDialog(id, true); }
window.addEventListener('storage', event => {
  if (state.user && event.key === 'lifeInbox.noteChange.' + (state.user.id || state.user.email))
    refreshNoteViews().catch(() => notify('A note changed in another tab. Reload to refresh.'));
});
window.addEventListener('focus', () => {
  if (state.user && !$('detailDialog').open) refreshNoteViews().catch(() => {});
});
