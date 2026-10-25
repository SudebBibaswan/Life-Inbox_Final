'use strict';

const $ = (id) => document.getElementById(id);
const state = {messages: [], commitments: [], today: '', intent: 'capture', filter: 'focus',
  busy: false, retry: null, memoryOffset: 0, memoryBusy: false, memoryGeneration: 0, memoryQuery: '',
  briefing: {}, dailyReview: {}, ai: {}, commandTarget: null, undoItem: null, previousVisit: null,
  user: null, requireLogin: false, accountMode: 'login', pace: 'calm', focusId: null,
  focusStep: '', focusSeconds: 300, focusDuration: 300, focusEnd: null, focusFinished: false};

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
function button(label, className, action) {
  const node = el('button', className, label);
  node.type = 'button';
  node.addEventListener('click', action);
  return node;
}
function notify(message) {
  $('globalStatus').textContent = message;
  $('globalStatus').hidden = !message;
}
function verificationNote(value) {
  if (!value) return null;
  const labels = {verified: 'Verified', needs_review: 'Needs review', rejected: 'Rejected', failed: 'Failed'};
  return el('p', 'ai-message-meta', `${labels[value.status] || 'Needs review'} · ${value.reason}`);
}
async function api(path, options = {}) {
  const response = await fetch(path, options);
  if (!response.ok) {
    let detail, aiError;
    try { const body = await response.json(); detail = body.detail; aiError = body.ai_error; } catch { /* Keep a readable fallback. */ }
    const failure = new Error(typeof detail === 'string' ? detail :
      response.status === 401 ? 'Please sign in to open this workspace.' : 'That didn’t work. Please try again.');
    failure.status = response.status; failure.aiError = aiError; throw failure;
  }
  return response.status === 204 ? null : response.json();
}
function jsonOptions(method, body) {
  return {method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)};
}
function dateLabel(value) {
  return value ? LifeInboxTime.date(value) : 'No date set';
}
function timeLabel(value) { return LifeInboxTime.format(value); }
function eventTime(value) { return LifeInboxTime.element(value); }
function kindLabel(kind) { return ({commitment: 'My commitment', waiting: 'Waiting for', follow_up: 'Follow-up'})[kind]; }
function isFocus(item) { return item.status === 'open' && item.due_on && item.due_on <= state.today; }
function statusLabel(item) {
  if (item.target_commitment_id && item.status === 'completed') return 'Update applied';
  if (item.status === 'proposed') return 'To review';
  if (item.status === 'completed') return 'Completed';
  if (item.status === 'cancelled') return 'Dismissed';
  if (item.due_on && item.due_on < state.today) return 'Overdue';
  if (item.due_on === state.today) return 'Today';
  return item.due_on ? 'Upcoming' : 'Open';
}
function emptyState(title, text) {
  const node = el('div', 'empty-state');
  node.append(el('strong', '', title), el('span', '', text));
  return node;
}
function openDialog(title) {
  $('dialogTitle').textContent = title;
  $('dialogContent').replaceChildren();
  if (!$('detailDialog').open) $('detailDialog').showModal();
  return $('dialogContent');
}
async function showSource(id) {
  const root = openDialog('The original thought');
  root.append(el('p', 'muted', 'Opening your saved source…'));
  try {
    const item = await api(`/api/items/${id}`);
    root.replaceChildren(el('p', 'dialog-meta', `${item.item_type.toUpperCase()} · Saved ${timeLabel(item.created_at)}${item.updated_at && item.updated_at !== item.created_at ? ' · Updated ' + timeLabel(item.updated_at) : ''} · #${item.id}`),
      el('div', 'dialog-copy', item.extracted_text || item.raw_text || 'No extracted text yet. Open the original workspace to process this capture.'));
    if (['pdf', 'image', 'voice'].includes(item.item_type)) {
      const link = el('a', 'source-link', 'Open original file ↗');
      link.href = `/api/items/${item.id}/file`; link.target = '_blank'; link.rel = 'noopener';
      root.append(link);
    }
  } catch (error) { root.replaceChildren(el('p', 'error', error.message)); }
}
function commitmentCard(item) {
  const card = el('article', 'commitment-card');
  const top = el('div', 'card-top');
  const label = statusLabel(item);
  top.append(el('span', 'subtle-label', kindLabel(item.kind)),
    el('span', `pill ${item.status} ${item.target_commitment_id ? 'update' : ''} ${label === 'Overdue' ? 'overdue' : ''}`, item.target_commitment_id && item.status === 'proposed' ? 'Suggested change' : label));
  card.append(top, el('h3', '', item.title));
  let meta = item.context ? `${item.context} · ` : '';
  meta += dateLabel(item.due_on);
  if (item.status === 'proposed') meta += item.timing_text ? ` · Suggested from “${item.timing_text}”` : ' · Choose a date when you review';
  card.append(el('div', 'card-meta', meta));
  const details = item.details || {};
  if (item.target_commitment_id && item.status === 'proposed') card.append(el('div', 'update-preview',
    `Existing plan: ${details.previous_title || item.title}\nDate: ${dateLabel(details.previous_due_on)} → ${dateLabel(item.due_on)}. Nothing changes until you confirm.`));
  if (details.dependency) card.append(el('div', 'dependency-note', '↳ Waiting on: ' + details.dependency));
  if (details.clarification && item.status === 'proposed') card.append(el('p', 'clarification', details.clarification));
  if (details.evidence) {
    const evidence = el('details', 'card-evidence');
    evidence.append(el('summary', '', 'Why this suggestion?'), el('p', '', details.evidence));
    if (details.actor || details.recipient) evidence.append(el('p', '', [details.actor && `Who: ${details.actor}`, details.recipient && `For: ${details.recipient}`].filter(Boolean).join(' · ')));
    card.append(evidence);
  }
  if (details.verification && item.status === 'proposed') card.append(verificationNote(details.verification));
  if (details.review_history?.length && !item.target_commitment_id && item.status !== 'proposed') {
    const history = el('details', 'card-evidence'); history.append(el('summary', '', 'Review history'));
    for (const entry of details.review_history.slice(-5).reverse()) {
      history.append(el('p', '', `${timeLabel(entry.at)} · ${entry.action.replaceAll('_', ' ')} · Previously: ${entry.previous.title} · ${dateLabel(entry.previous.due_on)}`),
        button('Review previous wording', 'source-link', () => editCommitment({...item, ...entry.previous, status: item.status})));
    }
    card.append(history);
  }
  const actions = el('div', 'card-actions');
  if (item.status === 'proposed') {
    if (!details.source_changed) actions.append(button(item.target_commitment_id ? 'Review change' : 'Review & confirm', 'primary', () => editCommitment(item)));
    actions.append(button('Dismiss', 'secondary', (event) => changeStatus(item, 'cancelled', event.currentTarget)));
  } else if (item.status === 'open') {
    actions.append(button('Done', 'primary', (event) => changeStatus(item, 'completed', event.currentTarget)),
      button('Edit / reschedule', 'secondary', () => editCommitment(item)),
      button('Prepare follow-up', 'secondary', () => prepareDraft(item)),
      button('Ask to change', 'secondary', () => selectCommand(item)),
      button('Calendar reminder', 'secondary', () => openCalendarExport(item)),
      button('Dismiss', 'source-link', (event) => changeStatus(item, 'cancelled', event.currentTarget)));
  } else if (!item.target_commitment_id) {
    actions.append(button('Reopen', 'secondary', (event) => changeStatus(item, 'open', event.currentTarget)));
  } else {
    actions.append(button('View updated plan', 'secondary', () => showCommitment(item.target_commitment_id)));
  }
    if (item.source_item_id) actions.append(button('View source', 'source-link', () => showSource(item.source_item_id)));
    if (details.latest_update_source_id && details.latest_update_source_id !== item.source_item_id) actions.append(button('Latest update source', 'source-link', () => showSource(details.latest_update_source_id)));
  card.append(actions);
  const dates = el('details', 'card-evidence');
  dates.append(el('summary', '', 'Record times'), el('p', '', 'Created · ' + timeLabel(item.created_at)));
  if (item.updated_at && item.updated_at !== item.created_at) dates.append(el('p', '', 'Updated · ' + timeLabel(item.updated_at)));
  card.append(dates);
  return card;
}
function renderMessages() {
  const root = $('messages'); root.replaceChildren();
  const visible = state.messages.filter(message => !message.note_deleted);
  $('conversationEmpty').hidden = visible.length > 0;
  for (const message of visible) {
    const row = el('article', 'exchange');
    const time = eventTime(message.created_at); time.className = 'message-meta';
    row.append(time, el('div', 'message-user', message.text));
    const genericSave = new Set([
      'Saved to your memory. No new commitments were suggested.',
      'Saved to your memory. No new commitments were suggested; matching confirmed plans stay unchanged.'
    ]);
    const isMemory = message.mode?.startsWith('ask');
    const legacyDump = isMemory && /Historical source|Current user.confirmed records|State\s*:|Due\s*:|Kind\s*:|Saved facts\s*:|From your saved information|Verified\s*·/i.test(message.reply);
    const replyText = legacyDump ? 'Please ask again to get a concise answer from your saved memory.' : message.reply;
    const reply = el('p', genericSave.has(replyText) ? 'message-reply saved-status' : 'message-reply',
      genericSave.has(replyText) ? 'Saved' : replyText);
    reply.setAttribute('aria-label', 'Assistant response');
    row.append(reply);
    if (message.replied_at || !message.mode?.endsWith('_pending')) {
      const replyTime = el('small', 'message-response-time', 'Reply · ');
      replyTime.append(eventTime(message.replied_at)); row.append(replyTime);
    }
    if (message.note_updated_at && message.note_updated_at !== message.note_saved_at) {
      const edited = el('small', 'message-response-time', 'Note edited · '); edited.append(eventTime(message.note_updated_at)); row.append(edited);
    }
    const sources = el('div', 'message-sources');
    if (message.source_item_id) {
      sources.append(button('View note ↗', 'source-link', () => showSource(message.source_item_id)),
        button(message.note_category ? `Category: ${message.note_category} · change` : 'Choose a note category', 'source-link', () =>
          document.dispatchEvent(new CustomEvent('lifeInbox:category', {detail: {itemId: message.source_item_id, category: message.note_category}}))));
      if (message.can_manage_note) sources.append(
        button('Edit', 'source-link', () => editSavedNote(message.source_item_id)),
        button('Delete', 'source-link note-delete', () => deleteSavedNote(message.source_item_id)));
    }
    const seen = new Set(message.source_item_id ? [`item:${message.source_item_id}`] : []);
    for (const citation of legacyDump ? [] : (message.citations || [])) {
      const key = citation.task_id ? `task:${citation.task_id}` : citation.session_id ? `session:${citation.session_id}` : citation.commitment_id ? `plan:${citation.commitment_id}` : `item:${citation.item_id}`;
      if (seen.has(key)) continue;
      seen.add(key);
      sources.append(button(`Source: ${citation.title || 'Saved item'}${citation.task_id ? ' · Stored task' : citation.session_id ? ' · Work session' : citation.commitment_id ? ' · Confirmed plan' : ''}`, 'source-link', () => citation.task_id ? showTask(citation.task_id) : citation.session_id ? showSession(citation.session_id) : citation.commitment_id ? showCommitment(citation.commitment_id) : showSource(citation.item_id)));
    }
    if (seen.size > 3) {
      const details = el('details', 'message-source-details');
      details.append(el('summary', '', `${seen.size} sources`), sources); row.append(details);
    } else if (sources.childElementCount) row.append(sources);
    const meta = message.meta || {};
    // Memory answers show the answer and source link. Operational diagnostics
    // remain in API metadata/Activity, never in ordinary conversation prose.
    if (!message.mode?.startsWith('ask')) {
      if (meta.fallback) row.append(el('p', 'ai-message-meta fallback', meta.fallback));
      if (meta.recovery) row.append(el('p', 'ai-message-meta fallback', meta.recovery.reason));
      if (meta.verification && meta.verification.status !== 'verified') row.append(verificationNote(meta.verification));
    }
    for (const item of state.commitments.filter((item) => item.exchange_id === message.id && item.status === 'proposed')) row.append(commitmentCard(item));
    root.append(row);
  }
  if (state.messages.length === 100) root.prepend(el('p', 'muted', 'Showing the latest 100 exchanges. Original captures remain in Memory.'));
}
function renderDay() {
  const open = state.commitments.filter((i) => i.status === 'open');
  const counts = {focus: open.filter(isFocus).length, review: state.commitments.filter((i) => i.status === 'proposed').length,
    waiting: open.filter((i) => i.kind === 'waiting').length, completed: state.commitments.filter((i) => i.status === 'completed' && !i.target_commitment_id).length};
  $('todayBadge').textContent = counts.focus + counts.review;
  $('todayBadge').hidden = counts.focus + counts.review === 0;
  $('previewDate').textContent = dateLabel(state.today);
  $('daySummary').replaceChildren(el('div', 'summary-number', String(counts.focus)),
    el('div', 'summary-label', counts.focus === 1 ? 'commitment needs attention' : 'commitments need attention'));
  for (const [label, count] of [['Suggestions to review', counts.review], ['Waiting for someone', counts.waiting]]) {
    const row = el('div', 'summary-row'); row.append(el('span', '', label), el('b', '', String(count))); $('daySummary').append(row);
  }
  $('todayStats').replaceChildren();
  for (const [label, count] of [['Today & overdue', counts.focus], ['To review', counts.review], ['Waiting for', counts.waiting], ['Completed', counts.completed]]) {
    const stat = el('div', 'stat'); stat.append(el('strong', '', String(count)), el('span', '', label)); $('todayStats').append(stat);
  }
  $('reviewCount').textContent = counts.review ? `(${counts.review})` : '';
  renderBriefing();
  renderDailyReview();
  const filtered = state.commitments.filter((item) => {
    if (state.filter === 'focus') return isFocus(item);
    if (state.filter === 'proposed' || state.filter === 'completed') return item.status === state.filter && !(state.filter === 'completed' && item.target_commitment_id);
    if (state.filter === 'waiting') return item.status === 'open' && item.kind === 'waiting';
    if (state.filter === 'upcoming') return item.status === 'open' && item.due_on && item.due_on > state.today;
    return item.status === 'open';
  }).sort((a, b) => (a.due_on || '9999').localeCompare(b.due_on || '9999') || b.id - a.id);
  $('commitmentList').replaceChildren(...(state.pace === 'calm' ? filtered.slice(0, 3) : filtered).map(commitmentCard));
  if (state.pace === 'calm' && filtered.length > 3) $('commitmentList').append(button(
    `See all ${filtered.length} in this list`, 'secondary', () => setPace('overview')));
  if (!filtered.length) $('commitmentList').append(emptyState(
    state.filter === 'focus' ? 'A little breathing room.' : 'Nothing here just yet.',
    state.filter === 'focus' ? 'Nothing is due. You can leave it here, save a thought, or choose All open.' : 'Your commitments will appear here as you capture and review them.'));
  renderPace();
}

function setPace(pace) {
  state.pace = pace;
  try { localStorage.setItem('lifeInbox.pace.' + (state.user.id || state.user.email), pace); } catch { /* Optional preference only. */ }
  renderDay();
}
function resetFocus() {
  state.focusStep = ''; state.focusEnd = null; state.focusSeconds = 300; state.focusDuration = 300; state.focusFinished = false;
}
function renderPace() {
  const one = state.pace === 'one';
  document.querySelectorAll('[data-pace]').forEach((node) => node.setAttribute('aria-pressed', String(node.dataset.pace === state.pace)));
  $('paceDescription').textContent = one ? 'Pick one confirmed plan. Start as small as you like. Your other plans stay saved.' :
    state.pace === 'calm' ? 'Up to three plans at a time. No need to fill a quiet day.' : 'Your full briefing, counts and lists. Switch back whenever you like.';
  $('todayStats').hidden = state.pace !== 'overview'; $('smartBriefing').hidden = state.pace !== 'overview';
  $('commitmentList').hidden = one;
  document.querySelector('#view-today .filter-bar').hidden = one;
  const root = $('oneThing'); root.hidden = !one;
  if (!one) return;
  const choices = state.commitments.filter((item) => item.status === 'open' && item.kind !== 'waiting' && !(item.details || {}).dependency)
    .sort((a, b) => (a.due_on || '9999').localeCompare(b.due_on || '9999') || a.id - b.id);
  let item = choices.find((entry) => entry.id === state.focusId);
  if (!item) { item = choices[0]; state.focusId = item?.id || null; resetFocus(); }
  // Polling must not replace a step being typed or move keyboard focus.
  const signature = JSON.stringify([choices.map((entry) => [entry.id, entry.title, entry.due_on]), state.focusId]);
  if (root.dataset.signature === signature) return;
  root.dataset.signature = signature; root.replaceChildren();
  if (!item) {
    root.append(emptyState('Nothing you need to start here.', 'No ready confirmed plans. Waiting or blocked plans remain in Overview. You can rest, capture a thought, or review suggestions.'),
      button('Open overview', 'secondary', () => setPace('overview'))); return;
  }
  const picker = el('select'); picker.id = 'focusPlan';
  for (const entry of choices) { const option = el('option', '', entry.title); option.value = entry.id; picker.append(option); }
  picker.value = item.id;
  picker.addEventListener('change', () => { state.focusId = Number(picker.value); resetFocus(); renderPace(); });
  const label = el('label', 'focus-field', 'Choose a plan (dated plans first)'); label.append(picker);
  root.append(label, el('h2', '', item.title), el('p', 'muted', dateLabel(item.due_on)));
  const step = el('input'); step.id = 'focusStep'; step.maxLength = 240; step.value = state.focusStep;
  step.placeholder = 'For example: open the document and write one line';
  step.addEventListener('input', () => { state.focusStep = step.value; });
  const stepLabel = el('label', 'focus-field', 'What is the smallest first step? (optional)'); stepLabel.append(step); root.append(stepLabel);
  const length = el('select'); length.id = 'focusLength';
  for (const minutes of [2, 5, 10, 25]) { const option = el('option', '', `${minutes} minutes`); option.value = minutes * 60; length.append(option); }
  length.value = state.focusDuration; length.disabled = state.focusEnd !== null;
  length.addEventListener('change', () => { state.focusDuration = Number(length.value); state.focusSeconds = state.focusDuration; state.focusFinished = false; updateFocusClock(); });
  const durationLabel = el('label', 'focus-field', 'Optional focus time'); durationLabel.append(length);
  const clock = el('p', 'focus-clock'); clock.id = 'focusClock'; clock.setAttribute('aria-label', 'Focus time remaining');
  const status = el('p', 'muted'); status.id = 'focusStatus'; status.setAttribute('role', 'status');
  const actions = el('div', 'card-actions');
  const toggle = button('Start focus', 'primary', () => {
    if (state.focusEnd !== null) { state.focusSeconds = Math.max(0, Math.ceil((state.focusEnd - Date.now()) / 1000)); state.focusEnd = null; }
    else { if (!state.focusSeconds) state.focusSeconds = Number(length.value); state.focusFinished = false; state.focusEnd = Date.now() + state.focusSeconds * 1000; }
    updateFocusClock();
  }); toggle.id = 'toggleFocus';
  actions.append(toggle, button('Stop timer', 'secondary', () => { state.focusEnd = null; state.focusSeconds = Number(length.value); state.focusFinished = false; updateFocusClock(); }),
    button('Done with this plan', 'secondary', (event) => changeStatus(item, 'completed', event.currentTarget)),
    button('Change the plan or date', 'secondary', () => editCommitment(item)));
  root.append(durationLabel, clock, status, actions,
    el('p', 'muted', 'The timer never completes a plan for you. No sound or extra emails. Your step and timer stay only in this open tab; reloading clears them.'));
  updateFocusClock();
}
function updateFocusClock() {
  if (state.focusEnd !== null && Date.now() >= state.focusEnd) { state.focusEnd = null; state.focusSeconds = 0; state.focusFinished = true; }
  const seconds = state.focusEnd === null ? state.focusSeconds : Math.max(0, Math.ceil((state.focusEnd - Date.now()) / 1000));
  if (!$('focusClock')) return;
  $('focusClock').textContent = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
  $('toggleFocus').textContent = state.focusEnd !== null ? 'Pause focus' : state.focusFinished ? 'Start again' : 'Start / resume focus';
  $('focusLength').disabled = state.focusEnd !== null;
  const message = state.focusFinished ? 'Time is up. Take a break, keep going, or mark the plan done when it is ready.' : state.focusEnd !== null ? 'Just this step for now. You can pause anytime.' : 'Ready when you are. Starting the timer is optional.';
  if ($('focusStatus').textContent !== message) $('focusStatus').textContent = message;
}
document.querySelectorAll('[data-pace]').forEach((node) => node.addEventListener('click', () => setPace(node.dataset.pace)));
setInterval(updateFocusClock, 1000);
let activityGeneration = 0;
let activityClearing = false;
async function renderActivity(throwOnError = false) {
  if (activityClearing && !throwOnError) return;
  const generation = ++activityGeneration;
  try {
  const {items: events} = await api('/api/assistant/activity', {cache: 'no-store'});
  if (generation !== activityGeneration) return;
  $('activityList').replaceChildren(...events.slice(0, 100).map((event) => {
    const row = el('article', 'activity-item'), content = el('div');
    const meta = el('p', '', event.detail + ' · '); meta.append(eventTime(event.occurred_at || event.date));
    content.append(el('h3', '', event.title), meta);
    if (event.reply) content.append(el('p', '', event.reply));
    if (event.replied_at) { const at = el('p', 'muted', 'Reply · '); at.append(eventTime(event.replied_at)); content.append(at); }
    if (event.verification) content.append(verificationNote(event.verification));
    if (event.recovery) content.append(el('p', 'muted', event.recovery.reason));
    row.append(el('span', 'activity-dot'), content); return row;
  }));
  if (!events.length) $('activityList').append(emptyState("You're all caught up.", 'New activity will appear here.'));
  } catch (error) {
    if (generation !== activityGeneration) return;
    if (throwOnError === true) throw error;
    $('activityList').replaceChildren(el('p', 'error', error.message), button('Retry', 'secondary', renderActivity));
  }
}
function confirmClearActivity() {
  const root = openDialog('Clear your activity history?');
  root.append(el('p', '', 'This will remove old entries from your Activity feed. Your original notes, tasks, commitments, and saved information will remain unchanged.'));
  const status = el('p', 'error'); status.setAttribute('role', 'status');
  const actions = el('div', 'dialog-actions');
  const cancel = button('Cancel', 'secondary', () => $('detailDialog').close());
  const clear = button('Clear Activity', 'secondary clear-activity', async () => {
    if (activityClearing) return;
    activityClearing = true;
    ++activityGeneration;
    clear.disabled = true; cancel.disabled = true; status.textContent = 'Clearing activity…';
    try {
      await api('/api/assistant/activity/clear', jsonOptions('POST', {confirm: true}));
      await renderActivity(true);
      $('detailDialog').close();
      notify('Activity history cleared.');
    } catch (error) { status.textContent = error.message; }
    finally { activityClearing = false; clear.disabled = false; cancel.disabled = false; }
  });
  actions.append(cancel, clear); root.append(status, actions);
  cancel.focus();
}
$('clearActivity').addEventListener('click', confirmClearActivity);
async function refreshCommitments() {
  const result = await api('/api/assistant/commitments');
  state.commitments = result.items; state.today = result.reference_date;
  state.briefing = result.briefing || {};
  state.dailyReview = result.daily_review || {};
  renderMessages(); renderDay(); renderActivity();
  document.dispatchEvent(new Event('lifeInbox:commitments'));
}
document.addEventListener('lifeInbox:source', (event) => showSource(event.detail));
document.addEventListener('lifeInbox:workChanged', () => refreshCommitments().catch((error) => notify(error.message)));
async function changeStatus(item, status, control) {
  control.disabled = true;
  try {
    const saved = await api(`/api/assistant/commitments/${item.id}`, jsonOptions('PATCH', {...item, status, expected_version: item.updated_at}));
    if (saved.verification && saved.verification.status !== 'verified') throw new Error(saved.verification.reason);
    await refreshCommitments(); notify(status === 'completed' ? 'One less thing on your mind. Marked complete.' : 'Commitment updated.');
    if (status === 'completed') {
      state.undoItem = item; $('completionToast').hidden = false;
    }
  } catch (error) { notify(error.message); control.disabled = false; }
}
function editCommitment(item) {
  const root = openDialog(item.status === 'proposed' ? 'Make it yours.' : 'A change of plans.');
  root.append(el('p', 'dialog-meta', item.status === 'proposed' ? 'Check the wording and date. Confirming adds this to your in-app attention list.' : 'Your corrections stay in control.'));
  const form = el('form', 'edit-form');
  function field(label, input) { const wrapper = el('label', '', label); wrapper.append(input); return wrapper; }
  const title = el('textarea'); title.value = item.title; title.required = true; title.maxLength = 500;
  const context = el('input'); context.value = item.context; context.maxLength = 120; context.placeholder = 'A person, client, or project (optional)';
  const kind = el('select');
  for (const value of ['commitment', 'waiting', 'follow_up']) { const option = el('option', '', kindLabel(value)); option.value = value; kind.append(option); }
  kind.value = item.kind;
  const due = el('input'); due.type = 'date'; due.value = item.due_on || '';
  const dependency = el('input'); dependency.maxLength = 700; dependency.value = (item.details || {}).dependency || '';
  dependency.placeholder = 'Leave empty if nothing is blocking this';
  const columns = el('div', 'form-row'); columns.append(field('What kind of loose end?', kind), field('Bring it back on (optional)', due));
  const errorLine = el('div', 'error'); errorLine.setAttribute('role', 'alert');
  const save = el('button', 'primary', item.status === 'proposed' ? 'Confirm commitment' : 'Save changes'); save.type = 'submit';
  if (item.target_commitment_id) root.append(el('p', 'dialog-warning', `This updates an existing plan from ${dateLabel((item.details || {}).previous_due_on)} to ${dateLabel(item.due_on)}. Review all fields.`));
  form.append(field('Commitment', title), field('Context', context), columns, field('Waiting on / dependency', dependency),
    el('p', 'muted', 'No date? It stays under All open. Optional daily emails cover due and overdue confirmed plans.'), errorLine, save);
  form.addEventListener('submit', async (event) => {
    event.preventDefault(); save.disabled = true; errorLine.textContent = '';
    try {
      const saved = await api(`/api/assistant/commitments/${item.id}`, jsonOptions('PATCH', {
        title: title.value, context: context.value.trim(), kind: kind.value,
        due_on: due.value || null, dependency: dependency.value.trim(), expected_version: item.updated_at, status: item.status === 'proposed' ? 'open' : item.status}));
      if (saved.verification && saved.verification.status !== 'verified') throw new Error(saved.verification.reason);
      $('detailDialog').close(); await refreshCommitments(); notify('Saved. You can change your plans at any time.');
    } catch (error) { errorLine.textContent = error.message; save.disabled = false; }
  });
  root.append(form);
}
async function prepareDraft(item) {
  const root = openDialog('A starting point for your follow-up.');
  root.append(el('p', 'muted', 'Preparing an editable template…'));
  try {
    const result = await api(`/api/assistant/commitments/${item.id}/draft`, jsonOptions('POST', {}));
    root.replaceChildren(el('p', 'dialog-meta', (result.mode === 'live' ? 'Live AI draft using your saved context.' : 'Local template based on your commitment.') + ' Review before sending. Nothing has been sent.'));
    if (result.generated_at) root.append(el('p', 'muted', 'Draft generated · ' + timeLabel(result.generated_at)));
    const draft = el('textarea', 'draft-text'); draft.value = result.text; draft.setAttribute('aria-label', 'Editable follow-up draft');
    const status = el('p', 'muted'); status.setAttribute('role', 'status');
    const copy = button('Copy draft', 'primary', async () => {
      try { await navigator.clipboard.writeText(draft.value); status.textContent = 'Copied. Paste it into your messaging app when ready.'; }
      catch { draft.focus(); draft.select(); status.textContent = 'Selected. Press Ctrl+C or Command+C to copy.'; }
    });
    const actions = el('div', 'dialog-actions'); actions.append(copy);
    if (result.source_item_id) actions.append(button('View source', 'secondary', () => showSource(result.source_item_id)));
    const controls = el('form', 'draft-instructions'), instruction = el('input');
    instruction.placeholder = 'Make it shorter, warmer, more direct…'; instruction.maxLength = 500; instruction.required = true;
    instruction.setAttribute('aria-label', 'How should the draft change?');
    const rewrite = el('button', 'secondary', 'Refine draft'); rewrite.type = 'submit';
    controls.append(instruction, rewrite);
    controls.addEventListener('submit', async (event) => {
      event.preventDefault(); rewrite.disabled = true; status.textContent = 'Refining your draft…';
      try {
        const next = await api(`/api/assistant/commitments/${item.id}/draft`, jsonOptions('POST', {instruction: instruction.value, previous_draft: draft.value}));
        draft.value = next.text; status.textContent = next.notice || (next.mode === 'live' ? 'Refined with live AI. Review before sending.' : 'Local template. Connect AI for more flexible edits.');
      } catch (error) { status.textContent = error.message; }
      finally { rewrite.disabled = false; refreshAI().catch(() => {}); }
    });
    if (result.notice) status.textContent = result.notice;
    root.append(draft, controls, actions, status); refreshAI().catch(() => {});
  } catch (error) { root.replaceChildren(el('p', 'error', error.message)); }
}
async function loadMemory(reset = true) {
  if (!reset && state.memoryBusy) return;
  if (reset) { state.memoryGeneration++; state.memoryOffset = 0; state.memoryQuery = $('memoryQuery').value.trim(); $('memoryList').replaceChildren();
    if ($('memoryQuality')?.open) loadMemoryQuality();
  }
  const generation = state.memoryGeneration;
  state.memoryBusy = true; $('moreMemory').disabled = true;
  $('memoryCount').textContent = 'Finding your saved thoughts…';
  try {
    const params = new URLSearchParams({limit: '24', offset: String(state.memoryOffset)});
    if (state.memoryQuery) params.set('q', state.memoryQuery);
    const folder = $('memoryFolder').value;
    if (folder) params.set('category', folder);
    const items = await api((folder ? '/api/writing/notes?' : '/api/items?') + params);
    if (generation !== state.memoryGeneration) return;
    state.memoryOffset += items.length;
    for (const item of items) {
      const card = el('article', 'memory-card'), text = item.extracted_text || item.raw_text || item.source_url || item.original_filename || '';
      card.append(el('small', '', `${item.item_type.toUpperCase()} · Saved ${timeLabel(item.created_at)}${item.updated_at && item.updated_at !== item.created_at ? ' · Updated ' + timeLabel(item.updated_at) : ''}`),
        el('h3', '', item.title || text.slice(0, 65) || 'Saved capture'), el('p', '', text.slice(0, 220) + (text.length > 220 ? '…' : '')),
        button('Open original ↗', 'source-link', () => showSource(item.id)),
        button(item.note_category ? `Category: ${item.note_category} · change` : 'Choose a note category', 'source-link', () =>
          document.dispatchEvent(new CustomEvent('lifeInbox:category', {detail: {itemId: item.id, category: item.note_category}}))));
      card.append(button('Remove', 'source-link note-delete', () => deleteSavedNote(item.id)));
      $('memoryList').append(card);
    }
    $('memoryCount').textContent = `${state.memoryOffset} saved item${state.memoryOffset === 1 ? '' : 's'} loaded`;
    $('moreMemory').hidden = items.length < 24;
    if (!state.memoryOffset) $('memoryList').append(emptyState('Make a little space.', 'Save a thought in Conversation, or upload something in the original workspace.'));
  } catch (error) { notify(error.message); $('memoryCount').textContent = 'Couldn’t load memory. Search again to retry.'; }
  finally { if (generation === state.memoryGeneration) { state.memoryBusy = false; $('moreMemory').disabled = false; } }
}
async function loadMemoryQuality() {
  const root = $('memoryQualityContent');
  const requestId = crypto.randomUUID(); root.dataset.requestId = requestId;
  root.replaceChildren(el('p', 'muted', 'Comparing saved wording…'));
  try {
    const result = await api('/api/assistant/memory-quality', {cache: 'no-store'});
    if (root.dataset.requestId !== requestId) return;
    root.replaceChildren(el('p', 'muted', `${result.notice} Checked ${result.checked} of ${result.total} captures.`));
    for (const suggestion of result.suggestions) {
      const row = el('article', 'insight-card');
      row.append(el('h3', '', ({potential_duplicate: 'Potential duplicate', possible_conflict: 'Possible change or contradiction', related: 'Related thoughts'})[suggestion.kind]),
        el('p', '', suggestion.reason));
      for (const source of suggestion.sources) row.append(el('p', '', `${source.excerpt} · Saved ${timeLabel(source.created_at)}${source.updated_at && source.updated_at !== source.created_at ? ' · Updated ' + timeLabel(source.updated_at) : ''}`),
        button(`Open: ${source.title}`, 'source-link', () => showSource(source.item_id)));
      row.append(verificationNote(suggestion.verification)); root.append(row);
    }
    if (!result.suggestions.length) root.append(el('p', '', 'No close wording matches surfaced in this window.'));
  } catch (error) {
    if (root.dataset.requestId === requestId) root.replaceChildren(el('p', 'error', error.message), button('Retry comparison', 'secondary', loadMemoryQuality));
  }
}
$('memoryQuality')?.addEventListener('toggle', () => { if ($('memoryQuality').open) loadMemoryQuality(); });
function setIntent(intent) {
  state.intent = intent;
  document.querySelectorAll('[data-intent]').forEach((node) => {
    const selected = node.dataset.intent === intent; node.classList.toggle('selected', selected); node.setAttribute('aria-pressed', String(selected));
  });
  $('messageText').placeholder = intent === 'ask' ? 'What would you like to find in your saved memory?' : intent === 'command' ? 'Try “Move this to Monday”. Changes are reviewed first.' : 'What would you like to get off your mind?';
  $('sendMessage').replaceChildren(document.createTextNode(intent === 'ask' ? 'Ask memory ' : intent === 'command' ? 'Suggest change ' : 'Save thought '), el('span', '', '↑'));
  $('composerHint').textContent = intent === 'ask' ? 'Answers use saved captures and confirmed plans, with sources.' : intent === 'command' ? 'Choose a plan in Today → Ask to change, or name it with live AI.' : 'Thoughts stay saved. You decide which suggestions become commitments.';
  $('commandContext').hidden = intent !== 'command' || !state.commandTarget;
  $('captureCategoryField').hidden = intent !== 'capture';
  document.dispatchEvent(new Event('lifeInbox:intent'));
}
function switchView() {
  const view = ['conversation', 'today', 'memory', 'activity', 'apps'].includes(location.hash.slice(1)) ? location.hash.slice(1) : 'conversation';
  document.querySelectorAll('.view').forEach((node) => { node.hidden = node.id !== 'view-' + view; });
  document.querySelectorAll('[data-view]').forEach((node) => { const selected = node.dataset.view === view; node.classList.toggle('active', selected); if (selected) node.setAttribute('aria-current', 'page'); else node.removeAttribute('aria-current'); });
  $('breadcrumb').textContent = `Your space / ${view[0].toUpperCase() + view.slice(1)}`;
  if (view === 'memory' && state.user) loadMemory();
  if (view === 'apps' && state.user) loadApps();
  if (view === 'activity' && state.user) renderActivity();
}
async function showSession(id) {
  const root = openDialog('Your saved work session');
  try {
    const result = await api('/api/day', {cache: 'no-store'});
    const session = result.sessions.find(row => row.id === id);
    if (!session) throw new Error('This session is no longer available. Ask again for current information.');
    root.append(el('h3', '', session.title),
      el('p', '', `${session.starts_at} · ${session.timezone_name} · ${session.minutes} minutes`),
      el('p', '', `This session is ${session.state}.`),
      el('p', '', session.first_step),
      el('p', 'muted', 'A saved session does not confirm email delivery or completed work.'),
      button('Open confirmed plan', 'source-link', () => showCommitment(session.commitment_id)));
  } catch (error) { root.append(el('p', 'error', error.message)); }
}
async function showCommitment(id) {
  const root = openDialog('Your confirmed plan');
  try {
    const item = await api(`/api/assistant/commitments/${id}`);
    root.append(commitmentCard(item));
  } catch (error) { root.append(el('p', 'error', error.message)); }
}
async function showTask(id) {
  const root = openDialog('Your saved task');
  root.append(el('p', 'muted', 'Opening task…'));
  try {
    const task = (await api('/api/tasks?status=all')).find(item => item.id === id);
    if (!task) throw new Error('This task is no longer available.');
    root.replaceChildren(el('h3', '', task.text),
      el('p', '', `${task.status} · ${task.timing_confirmed ? 'Confirmed date' : 'Suggested date, not confirmed'}: ${dateLabel(task.due_on)}`),
      el('p', '', `In-app reminder: ${task.reminder_at || 'None set'}`));
    for (const sourceId of task.source_item_ids) root.append(button('View source', 'source-link', () => showSource(sourceId)));
    const link = el('a', 'source-link', 'Manage in Original Workspace ↗'); link.href = '/inbox'; root.append(link);
  } catch (error) { root.replaceChildren(el('p', 'error', error.message)); }
}
function renderDailyReview() {
  const root = $('dailyReviewContent');
  if (!root) return;
  const review = state.dailyReview || {};
  root.replaceChildren(el('p', 'muted', 'From saved records and confirmed dates. Suggestions awaiting review are counted separately.'));
  for (const entry of review.entries || []) {
    const row = el('article', 'insight-card');
    row.append(el('h3', '', entry.title), el('p', '', `${entry.kind} · ${entry.reason}`),
      button('Open saved record', 'source-link', () => entry.task_id ? showTask(entry.task_id) : showCommitment(entry.commitment_id)));
    if (entry.source_item_id) row.append(button('View source', 'source-link', () => showSource(entry.source_item_id)));
    root.append(row);
  }
  if (!(review.entries || []).length) root.append(el('p', '', 'No dated work or pending follow-ups surfaced in this review.'));
  root.append(el('p', 'muted', `${review.suggestions_to_review || 0} suggestions awaiting your approval.`));
  if (review.total > 12) root.append(el('p', 'muted', `Showing 12 of ${review.total}. Open your full lists for the rest.`));
}
function selectCommand(item) {
  state.commandTarget = item;
  $('commandContext').replaceChildren(el('span', '', 'Changing: ' + item.title), button('×', '', () => {
    state.commandTarget = null; $('commandContext').hidden = true;
  }));
  location.hash = 'conversation'; setIntent('command');
  $('messageText').value = ''; $('messageText').focus(); $('composer').scrollIntoView({block: 'center', behavior: 'smooth'});
}
function renderBriefing() {
  const data = state.briefing || {}, root = $('smartBriefing');
  const title = el('div', 'briefing-title');
  title.append(el('h2', '', 'Your next clear step.'), el('span', '', 'From your confirmed plans'));
  root.replaceChildren(title);
  const intro = data.updates_to_review ? `${data.updates_to_review} suggested change${data.updates_to_review === 1 ? '' : 's'} to review before your plans change.` :
    data.insights?.length ? 'A few things worth a look. Every suggestion has a reason.' : 'Nothing urgent surfaced. Capture a thought, or enjoy the breathing room.';
  root.append(el('p', 'briefing-intro', intro));
  if (data.updates_to_review) root.append(button('Review changes', 'secondary', () => {
    state.filter = 'proposed'; document.querySelectorAll('[data-filter]').forEach((node) => node.classList.toggle('selected', node.dataset.filter === 'proposed')); renderDay();
  }));
  const grid = el('div', 'insight-grid');
  for (const insight of data.insights || []) {
    const card = el('article', 'insight-card');
    card.append(el('span', 'pill', ({blocked: 'Waiting on something', overdue: 'Needs a new plan', due_soon: 'Coming up', waiting: 'Time to check in'})[insight.category]),
      el('h3', '', insight.title), el('p', '', insight.reason));
    const actions = el('div', 'card-actions');
    const item = state.commitments.find((i) => i.id === insight.id);
    if (item) actions.append(button('Open plan', 'secondary', () => editCommitment(item)),
      button('Prepare follow-up', 'source-link', () => prepareDraft(item)));
    if (insight.source_item_id) actions.append(button('View source', 'source-link', () => showSource(insight.source_item_id)));
    card.append(actions); grid.append(card);
  }
  root.append(grid);
  const completed = data.completed_today || 0;
  $('progressNote').replaceChildren(el('span', '', completed ? `${completed} thing${completed === 1 ? '' : 's'} taken care of today. A little more breathing room.` : 'Small steps count. Your progress will appear here.'));
  if (completed) {
    const track = el('div', 'progress-track'), fill = el('div', 'progress-fill');
    fill.style.width = Math.round(completed / Math.max(1, completed + (data.open || 0)) * 100) + '%';
    track.append(fill); $('progressNote').append(track);
  }
  if (state.previousVisit) {
    const changed = state.commitments.filter((i) => i.updated_at > state.previousVisit && i.status === 'proposed').length;
    $('returnNote').hidden = changed === 0;
    if (changed) $('returnNote').replaceChildren(document.createTextNode(`${changed} suggestion${changed === 1 ? '' : 's'} since your last visit. Ready when you are.`),
      button('Take a look', '', () => { location.hash = 'today'; state.filter = 'proposed'; renderDay(); }));
  }
}
async function refreshAI() {
  const result = await api('/api/assistant/ai/settings'); state.ai = result;
  $('aiModeLabel').textContent = result.connected ? 'Live AI' : 'Local mode';
  $('aiConnectionLabel').textContent = result.connected ? 'AI connected' : 'Connect AI';
  $('aiStatusButton').classList.toggle('live', result.connected);
  $('openAISettings').classList.toggle('live', result.connected);
  $('aiExplanation').textContent = result.connected ? 'Live AI with your saved context. Suggested changes always need your review.' : 'Local suggestions. Source-backed answers. Connect AI for deeper understanding.';
}
async function openAISettings() {
  const root = openDialog('A little more intelligence.');
  root.append(el('p', 'ai-settings-copy', 'Connect an OpenAI or Gemini API key to understand messy requests, search by meaning, and prepare follow-ups from your context. Your key stays in server memory for this browser session, up to four hours. It is forgotten on sign out or server restart. For inbox analysis, Ask and voice transcription, configure the same provider in the server environment.'));
  const usage = el('div', 'ai-usage');
  usage.textContent = state.ai.connected ? `${state.ai.model} · ${state.ai.calls} successful API calls · ${state.ai.tokens} reported tokens\nLast API call: ${state.ai.last_ms} ms. Token counts include embeddings; these are not a bill or a price estimate.` : 'Local mode is active. You can keep using the app without a key.';
  root.append(usage);
  const form = el('form', 'edit-form');
  const key = el('input'); key.type = 'password'; key.required = true; key.autocomplete = 'off'; key.spellcheck = false; key.maxLength = 300; key.placeholder = 'Paste your API key here';
  const provider = el('select');
  for (const [value, name] of [['openai', 'OpenAI'], ['gemini', 'Gemini']]) {
    const option = el('option', '', name); option.value = value; provider.append(option);
  }
  provider.value = state.ai.provider || 'openai';
  const providerLabel = el('label', '', 'AI provider'); providerLabel.append(provider);
  const keyLabel = el('label', '', 'API key'); keyLabel.append(key);
  const model = el('input'); model.value = state.ai.model || 'gpt-5-mini'; model.required = true; model.maxLength = 80;
  const modelLabel = el('label', '', 'Model'); modelLabel.append(model);
  provider.addEventListener('change', () => {
    model.value = provider.value === 'gemini' ? 'gemini-3.5-flash-lite' : 'gpt-5-mini';
    key.value = '';
  });
  const consent = el('input'); consent.type = 'checkbox'; consent.required = true;
  const consentLabel = el('label', 'consent-label'); consentLabel.append(consent, document.createTextNode('Allow selected saved content to be sent to the selected AI provider for AI requests. API use may be billed to my account. Connection testing sends a small test request.'));
  const error = el('p', 'error'); error.setAttribute('role', 'status');
  const connect = el('button', 'primary', 'Connect & test'); connect.type = 'submit';
  form.append(providerLabel, keyLabel, modelLabel, consentLabel, error, connect);
  form.addEventListener('submit', async (event) => {
    event.preventDefault(); connect.disabled = true; error.textContent = 'Testing connection…';
    const candidate = key.value; key.value = '';
    try {
      const result = await api('/api/assistant/ai/settings', jsonOptions('POST', {provider: provider.value, api_key: candidate, model: model.value, consent: consent.checked}));
      await refreshAI(); $('detailDialog').close(); notify('AI connected. ' + (result.notice || 'Your next request can use live AI.'));
    } catch (failure) {
      const diagnostic = failure.aiError;
      error.textContent = failure.message + (diagnostic ? '\n' + [diagnostic.category, diagnostic.stage,
        diagnostic.code, diagnostic.diagnostic_id && 'Diagnostic ' + diagnostic.diagnostic_id].filter(Boolean).join(' · ') : '');
    }
    finally { connect.disabled = false; }
  });
  root.append(form);
  if (state.ai.connected) root.append(button('Forget key & use local mode', 'secondary', async (event) => {
    const control = event.currentTarget; control.disabled = true;
    try { await api('/api/assistant/ai/settings', {method: 'DELETE'}); await refreshAI(); $('detailDialog').close(); notify('Key forgotten. Local mode is active.'); }
    catch (failure) { error.textContent = failure.message; control.disabled = false; }
  }));
}
async function openEmailSettings() {
  const root = openDialog('Email reminders · Brevo');
  root.append(el('p', 'muted', 'Loading reminder settings…'));
  try { renderBrevoSettings(await api('/api/alerts/email/settings', {cache: 'no-store'})); }
  catch (error) { root.replaceChildren(el('p', 'error', error.message), button('Retry', 'secondary', openEmailSettings)); }
}
function showAccountGate() {
  $('authGate').hidden = false; $('workspaceShell').hidden = true;
  if (!state.requireLogin && state.user && !$('returnLocalWorkspace')) {
    const back = button('Return to local workspace', 'quiet-button', () => { $('authGate').hidden = true; $('workspaceShell').hidden = false; });
    back.id = 'returnLocalWorkspace'; $('toggleAccountMode').after(back);
  }
  $('accountEmail').focus();
}
function openAccountSettings() {
  if (!state.user || state.user.auth_provider !== 'password') { showAccountGate(); return; }
  const root = openDialog('Your private account');
  root.append(el('p', 'ai-settings-copy', `${state.user.display_name} · ${state.user.email}`),
    el('p', 'ai-settings-copy', 'Signing out revokes your password-account sessions and forgets connected session credentials. Your saved plans remain.'),
    button('Sign out', 'primary', async () => {
      try { await api('/api/auth/logout', {method: 'POST'}); location.reload(); } catch (error) { notify(error.message); }
    }));
}
$('toggleAccountMode').addEventListener('click', () => {
  state.accountMode = state.accountMode === 'login' ? 'register' : 'login';
  const register = state.accountMode === 'register';
  $('displayNameLabel').hidden = !register;
  $('accountSubmit').textContent = register ? 'Create my private account' : 'Sign in';
  $('toggleAccountMode').textContent = register ? 'Already have an account? Sign in' : 'New here? Create an account';
  $('accountPassword').autocomplete = register ? 'new-password' : 'current-password';
  $('accountError').textContent = '';
});
$('passwordAccountForm').addEventListener('submit', async (event) => {
  event.preventDefault(); $('accountSubmit').disabled = true; $('accountError').textContent = '';
  const password = $('accountPassword').value; $('accountPassword').value = '';
  try {
    await api('/api/auth/' + state.accountMode, jsonOptions('POST', {email: $('accountEmail').value,
      password, display_name: $('accountName').value}));
    location.reload();
  } catch (error) { $('accountError').textContent = error.message; }
  finally { $('accountSubmit').disabled = false; }
});
$('accountButton').addEventListener('click', openAccountSettings);
$('appsAccountButton').addEventListener('click', openAccountSettings);
async function loadApps() {
  const root = $('appsList'); root.replaceChildren(el('p', 'muted', 'Checking your connections…'));
  try {
    const apps = await api('/api/integrations/apps'); root.replaceChildren();
    function card(name, badge, text, label, action) {
      const node = el('article', 'app-card');
      node.append(el('span', 'pill', badge), el('h2', '', name), el('p', '', text), button(label, 'primary', action)); root.append(node);
    }
    const email = apps.email || apps.gmail;
    card('Email reminders · Brevo', email.server_configured ? 'Server settings present · verify' : 'Server setup required',
      'Approved session emails and timed task reminders. Pending work survives server restarts. Review configuration and delivery history.', 'Manage email reminders', openEmailSettings);
    card('Calendar reminders', 'File export · not live sync',
      'Export a confirmed plan with an alarm for Google, Apple or Outlook Calendar. Import the file and check notifications in that calendar. No account access or automatic calendar writes.', 'Prepare a calendar reminder', () => openCalendarExport());
    card('OpenAI / Gemini', apps.ai.connected ? 'Connected · API use may be billed' : 'Optional · local mode available',
      'Use your own key for deeper understanding and meaning search. Email and calendar reminders do not need AI.', 'AI settings', openAISettings);
  } catch (error) { root.replaceChildren(el('p', 'error', error.message)); }
}
function openCalendarExport(selected) {
  const root = openDialog('A reminder in your calendar.');
  const eligible = state.commitments.filter((item) => item.status === 'open' && item.due_on);
  root.append(el('p', 'ai-settings-copy', 'Download a calendar file, then import it in your calendar app. It includes an alarm, but your calendar may override imported alarms—check the event’s notification settings. Later Life Inbox changes do not sync.'));
  if (!eligible.length || (selected && !selected.due_on)) {
    root.append(el('p', 'muted', 'Confirm a plan with a date in Today first.')); return;
  }
  const form = el('form', 'edit-form');
  const plans = el('select');
  for (const item of eligible) { const option = el('option', '', item.title.slice(0, 100)); option.value = item.id; plans.append(option); }
  if (selected) plans.value = selected.id;
  const time = el('input'); time.type = 'time'; time.required = true; time.value = '09:00';
  const zone = el('input'); zone.required = true; zone.value = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'; zone.maxLength = 80;
  const alarm = el('select');
  for (const value of [0, 15, 30, 60]) { const option = el('option', '', value ? `${value} minutes before` : 'At the event time'); option.value = value; alarm.append(option); }
  alarm.value = '30';
  for (const [label, input] of [['Confirmed plan', plans], ['Event time on the confirmed date', time], ['Timezone', zone], ['Requested alarm', alarm]]) {
    const wrapper = el('label', '', label); wrapper.append(input); form.append(wrapper);
  }
  const review = el('button', 'primary', 'Review calendar file'); review.type = 'submit'; form.append(review);
  const output = el('div'); form.addEventListener('change', () => output.replaceChildren());
  form.addEventListener('submit', async (event) => {
    event.preventDefault(); review.disabled = true; output.replaceChildren();
    const params = new URLSearchParams({local_time: time.value, timezone_name: zone.value, alarm_minutes: alarm.value});
    const base = `/api/integrations/calendar-file/${plans.value}`;
    try {
      const preview = await api(base + '/preview?' + params);
      output.append(el('p', 'dialog-meta', `${preview.title}\nStarts: ${preview.local_start}\nUTC: ${preview.utc_start}`),
        el('p', 'dialog-warning', 'The file includes this plan’s title and context. Nothing is added to an external account until you import it.'));
      output.append(button('Download calendar file', 'primary', async (event) => {
        const control = event.currentTarget; control.disabled = true;
        try {
          const response = await fetch(base + '?' + params);
          if (!response.ok) throw new Error('Could not export this plan. Review its date and status.');
          const url = URL.createObjectURL(await response.blob()), link = el('a');
          link.href = url; link.download = `life-inbox-${plans.value}.ics`; document.body.append(link); link.click(); link.remove();
          setTimeout(() => URL.revokeObjectURL(url), 1000);
          notify('Calendar file downloaded. Import it, then check the event and notification settings.');
        } catch (error) { output.append(el('p', 'error', error.message)); }
        finally { control.disabled = false; }
      }));
    } catch (error) { output.append(el('p', 'error', error.message)); }
    finally { review.disabled = false; }
  });
  root.append(form, output);
}
$('openEmailSettings').addEventListener('click', openEmailSettings);
$('emailStatusButton').addEventListener('click', openEmailSettings);
$('openAISettings').addEventListener('click', openAISettings);
$('aiStatusButton').addEventListener('click', openAISettings);
$('quickCapture').addEventListener('click', () => { location.hash = 'conversation'; setIntent('capture'); $('messageText').focus(); $('composer').scrollIntoView({block: 'center', behavior: 'smooth'}); });
$('dismissCompletion').addEventListener('click', () => { $('completionToast').hidden = true; });
$('undoCompletion').addEventListener('click', async (event) => {
  const control = event.currentTarget;
  if (state.undoItem) { await changeStatus(state.undoItem, 'open', control); $('completionToast').hidden = true; control.disabled = false; }
});
document.querySelectorAll('[data-question]').forEach((node) => node.addEventListener('click', () => {
  setIntent('ask'); $('messageText').value = node.dataset.question; $('messageText').focus();
}));
document.addEventListener('keydown', (event) => {
  if (event.key === '/' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(event.target.tagName) && !event.target.isContentEditable && !$('detailDialog').open) {
    event.preventDefault(); $('quickCapture').click();
  }
});
$('composer').addEventListener('submit', async (event) => {
  event.preventDefault();
  const text = $('messageText').value.trim(); if (!text || state.busy) return;
  state.busy = true; $('sendMessage').disabled = true; $('processing').hidden = false; notify('');
  const signature = state.intent + ':' + text + ':' + (state.commandTarget?.id || '');
  if (!state.retry || state.retry.signature !== signature) state.retry = {signature, key: crypto.randomUUID()};
  try {
    const result = await api('/api/assistant/messages', jsonOptions('POST', {text, intent: state.intent, request_key: state.retry.key,
      commitment_id: state.intent === 'command' ? state.commandTarget?.id || null : null,
      capture_category: state.intent === 'capture' ? $('captureCategory').value || null : null}));
    const existing = state.messages.findIndex((m) => m.id === result.id);
    if (existing < 0) state.messages.push(result); else state.messages[existing] = result;
    state.messages = state.messages.slice(-100);
    // Don't erase another thought typed while the first was being saved.
    if ($('messageText').value.trim() === text) $('messageText').value = '';
    state.retry = null; renderMessages();
    $('captureCategory').value = '';
    document.dispatchEvent(new Event('lifeInbox:draftSaved'));
    try { await refreshCommitments(); } catch { notify('Your message is saved. Reload to refresh commitments.'); }
    $('messages').lastElementChild?.scrollIntoView({behavior: 'smooth', block: 'nearest'});
    refreshAI().catch(() => {});
  } catch (error) { notify(error.message + ' Your text is still here; submit again to retry.'); }
  finally { state.busy = false; $('sendMessage').disabled = false; $('processing').hidden = true; }
});
$('messageText').addEventListener('keydown', (event) => { if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) $('composer').requestSubmit(); });
function resizeComposer() {
  const text = $('messageText');
  text.style.height = 'auto'; text.style.height = Math.min(text.scrollHeight || 64, 160) + 'px';
}
$('messageText').addEventListener('input', resizeComposer);
document.addEventListener('lifeInbox:draftSaved', resizeComposer);
document.querySelectorAll('[data-intent]').forEach((node) => node.addEventListener('click', () => setIntent(node.dataset.intent)));
document.querySelectorAll('[data-example]').forEach((node) => node.addEventListener('click', () => { setIntent('capture'); $('messageText').value = node.dataset.example; $('messageText').focus(); }));
document.querySelectorAll('[data-filter]').forEach((node) => node.addEventListener('click', () => {
  state.filter = node.dataset.filter; document.querySelectorAll('[data-filter]').forEach((other) => other.classList.toggle('selected', other === node)); renderDay();
}));
$('memorySearch').addEventListener('submit', (event) => { event.preventDefault(); loadMemory(); });
$('memoryFolder').addEventListener('change', () => loadMemory());
document.addEventListener('lifeInbox:categorySaved', (event) => {
  for (const message of state.messages) if (message.source_item_id === event.detail.item_id) message.note_category = event.detail.category;
  renderMessages(); if (location.hash === '#memory') loadMemory();
});
$('moreMemory').addEventListener('click', () => loadMemory(false));
$('closeDialog').addEventListener('click', () => $('detailDialog').close());
$('sessionForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  try { await api('/api/auth/dev-login', jsonOptions('POST', {email: $('loginEmail').value})); location.reload(); }
  catch (error) { notify(error.message); }
});
$('signOut').addEventListener('click', async () => {
  try { await api('/api/auth/logout', {method: 'POST'}); location.reload(); } catch (error) { notify(error.message); }
});
window.addEventListener('hashchange', switchView);
document.addEventListener('lifeInbox:timezone', () => {
  renderMessages(); renderDay();
  if (state.user) { renderActivity(); if (location.hash === '#memory') loadMemory(); }
});
window.addEventListener('pageshow', (event) => { if (event.persisted) location.reload(); });
async function start() {
  try {
    const options = await api('/api/auth/options'); state.requireLogin = options.require_login;
    try { state.user = await api('/api/auth/me'); }
    catch (error) { if (error.status === 401) { showAccountGate(); return; } throw error; }
  } catch (error) { notify(error.message); return; }
  try { state.previousVisit = localStorage.getItem('lifeInbox.lastVisit'); localStorage.setItem('lifeInbox.lastVisit', new Date().toISOString()); } catch { /* Storage is optional. */ }
  switchView();
  const user = state.user;
  try { const pace = localStorage.getItem('lifeInbox.pace.' + (user.id || user.email)); if (['calm', 'one', 'overview'].includes(pace)) state.pace = pace; } catch { /* Storage is optional. */ }
  $('ownerName').textContent = user.display_name; $('ownerEmail').textContent = user.email;
  $('accountButton').textContent = user.auth_provider === 'password' ? 'My account / sign out' : 'Create a private account';
  const hour = new Date().getHours(); $('personalGreeting').textContent = hour < 12 ? 'A FRESH START' : hour < 18 ? 'A LITTLE ROOM TO FOCUS' : 'LEAVE A LITTLE ROOM FOR TOMORROW';
  const results = await Promise.allSettled([
    api('/api/assistant/messages').then((messages) => { state.messages = messages; renderMessages(); renderActivity(); }),
    refreshCommitments(),
    api('/api/assistant/settings').then((settings) => { LifeInboxTime.setTimezone(settings.display_timezone || settings.timezone); $('timezoneLabel').textContent = settings.timezone; }),
    refreshAI(),
  ]);
  const failure = results.find((r) => r.status === 'rejected');
  if (failure) notify(failure.reason.message);
}
// This only refreshes the open app. It is not a background delivery service.
setInterval(() => { if (state.user && !document.hidden && !state.busy && !$('detailDialog').open) {
  refreshCommitments().catch(() => {}); refreshAI().catch(() => {});
} }, 60000);
start();
