// ---- Network: share duplicate reads and keep connections free for the page's own files ----
// Browsers open only 6 connections per host. At startup the app asks for 20+ lists at once, which used to
// starve the scripts, images and fonts that were still waiting (they loaded ~7 s late). So: at most 4
// background reads run at a time, and the same read asked for again within 1.5 s shares one answer.
(function () {
  const nativeFetch = window.fetch.bind(window);
  const MAX_READS = 4;
  const SHARE_MS = 1500;
  const shared = new Map();
  const waiting = [];
  let active = 0;

  const methodOf = (input, init) => ((init && init.method) || (input && input.method) || 'GET').toUpperCase();
  const urlOf = input => (typeof input === 'string' ? input : (input && input.url) || '');

  function limited(input, init) {
    return new Promise((resolve, reject) => {
      const start = () => {
        active += 1;
        nativeFetch(input, init).then(resolve, reject).finally(() => {
          active -= 1;
          const next = waiting.shift();
          if (next) next();
        });
      };
      if (active < MAX_READS) start(); else waiting.push(start);
    });
  }

  window.fetch = function (input, init) {
    const url = urlOf(input);
    if (!url.includes('/api/')) return nativeFetch(input, init);
    if (methodOf(input, init) !== 'GET') {
      // a change: forget shared answers before and after it, so nothing stale is shown
      shared.clear();
      const done = nativeFetch(input, init);
      done.then(() => shared.clear(), () => shared.clear());
      return done;
    }
    if ((init && (init.signal || init.cache)) || (input && input.signal && input.signal.aborted)) return nativeFetch(input, init);
    const hit = shared.get(url);
    if (hit && Date.now() - hit.t < SHARE_MS) return hit.promise.then(r => r.clone());
    const promise = limited(input, init);
    shared.set(url, {t: Date.now(), promise});
    promise.then(r => { if (!r.ok) shared.delete(url); }, () => shared.delete(url));
    return promise.then(r => r.clone());
  };
})();

let isSavingNote = false;
let isAnalyzingInbox = false;
const pendingNoteActions = new Set();
const pendingTaskActions = new Set();
const itemFilterFields = {
  q: 'itemSearch',
  item_type: 'itemTypeFilter',
  category: 'categoryFilter',
  priority: 'priorityFilter',
  processing_status: 'processingStatusFilter',
  pinned: 'pinnedFilter',
  parked: 'parkedFilter',
  created_after: 'afterFilter',
  created_before: 'beforeFilter'
};

// Finished results (saved, completed, failed) pop up as toasts; "working…" stays inline.
const TOAST_STATUS_IDS = new Set(['noteStatus', 'taskStatus', 'topicStatus', 'analysisStatus', 'calendarStatus']);

function setStatus(elementId, message, isError = false) {
  const element = document.getElementById(elementId);
  const inProgress = /(…|\.\.\.)$/.test(message || '');
  if (TOAST_STATUS_IDS.has(elementId) && message && !inProgress && window.lifeInboxToast) {
    element.textContent = '';
    element.classList.remove('error');
    window.lifeInboxToast(message, isError ? 'error' : 'success');
    return;
  }
  element.textContent = message;
  element.classList.toggle('error', isError);
}

// A toast with an Undo button. Falls back to a plain message if toasts are not available.
function offerUndo(message, onUndo, extra) {
  if (!window.lifeInboxToast) { setStatus('taskStatus', message); if (extra && extra.onClose) extra.onClose(); return; }
  window.lifeInboxToast(message, 'success', Object.assign({actionLabel: 'Undo', duration: 4000, onAction: onUndo}, extra || {}));
}

// Move siblings smoothly when one of them appears or disappears (FLIP)
function flipLayout(container, mutate) {
  const items = Array.from(container.children).filter(el => el.nodeType === 1);
  const first = new Map(items.map(el => [el, el.getBoundingClientRect()]));
  mutate();
  items.forEach(el => {
    if (!el.isConnected || getComputedStyle(el).display === 'none') return;
    const a = first.get(el);
    const b = el.getBoundingClientRect();
    const dx = a.left - b.left;
    const dy = a.top - b.top;
    if (!dx && !dy) return;
    el.style.transition = 'none';
    el.style.transform = `translate(${dx}px, ${dy}px)`;
    requestAnimationFrame(() => {
      el.style.transition = 'transform 0.6s cubic-bezier(0.16, 1, 0.3, 1)';
      el.style.transform = '';
      setTimeout(() => { el.style.transition = ''; }, 650);
    });
  });
}

const pendingDeletes = new Map();
window.addEventListener('pagehide', () => {
  pendingDeletes.forEach((entry, id) => {
    try { fetch(`/api/items/${id}`, {method: 'DELETE', keepalive: true}); } catch (_) { /* nothing more to do */ }
  });
});

async function undoTask(taskId) {
  try {
    await fetchJson(`/api/tasks/${taskId}/reopen`, {method: 'POST'}, 'Unable to restore this task.');
    setStatus('taskStatus', 'Task restored.');
    loadTasks({quiet: true});
    loadAttention({quiet: true});
  } catch {
    setStatus('taskStatus', 'We could not restore this task.', true);
  }
}

// A button briefly says what happened, then goes back to normal.
function flashButton(buttonId, label, idleLabel) {
  const button = document.getElementById(buttonId);
  if (!button) return;
  button.textContent = label;
  button.classList.add('ok');
  setTimeout(() => {
    button.textContent = idleLabel;
    button.classList.remove('ok');
  }, 1300);
}

function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

// Fold a card away smoothly before the list refreshes.
function collapseCard(card) {
  // Fade the card out, then take it out of the flow while its neighbours glide into the gap (transforms only).
  // It stays in the DOM, so an Undo can bring it straight back.
  if (!card || card.classList.contains('leaving')) return Promise.resolve();
  card.classList.add('leaving');
  return new Promise(resolve => {
    setTimeout(() => {
      const parent = card.parentElement;
      if (parent && card.classList.contains('leaving')) flipLayout(parent, () => { card.style.display = 'none'; });
      resolve();
    }, 360);
  });
}

function setButtonBusy(buttonId, busy, busyLabel, idleLabel) {
  const button = document.getElementById(buttonId);
  button.disabled = busy;
  const icon = button.querySelector('.btn-ico');
  button.textContent = busy ? busyLabel : idleLabel;
  if (icon) button.prepend(icon);
  button.setAttribute('aria-busy', String(busy));
}

function itemFilterParams() {
  const params = new URLSearchParams();
  for (const [name, elementId] of Object.entries(itemFilterFields)) {
    const value = document.getElementById(elementId).value.trim();
    if (value) params.set(name, value);
  }
  return params;
}

function hasItemFilters() {
  return itemFilterParams().size > 0;
}

function updateUrl(updates) {
  const url = new URL(window.location.href);
  for (const [name, value] of Object.entries(updates)) {
    if (value) {
      url.searchParams.set(name, value);
    } else {
      url.searchParams.delete(name);
    }
  }
  window.history.pushState({}, '', url);
}

function syncControlsFromUrl() {
  const params = new URLSearchParams(window.location.search);
  for (const [name, elementId] of Object.entries(itemFilterFields)) {
    const element = document.getElementById(elementId);
    const value = params.get(name) || '';
    if (
      name === 'category'
      && value
      && !Array.from(element.options).some(option => option.value === value)
    ) {
      const option = document.createElement('option');
      option.value = value;
      option.textContent = value;
      element.appendChild(option);
    }
    element.value = value;
  }
  const parkingChip = document.getElementById('parkingChip');
  if (parkingChip) {
    const parked = params.get('parked') === 'true';
    parkingChip.classList.toggle('is-active', parked);
    parkingChip.setAttribute('aria-pressed', String(parked));
  }

  const taskStatus = params.get('task_status');
  document.getElementById('taskStatusFilter').value =
    ['open', 'completed', 'dismissed', 'all'].includes(taskStatus)
      ? taskStatus
      : 'open';
}

function populateCategoryFilter(data) {
  const select = document.getElementById('categoryFilter');
  const selected =
    new URLSearchParams(window.location.search).get('category')
    || select.value;
  const categories = Array.from(
    new Set((data.buckets || []).map(bucket => bucket.name))
  ).sort((first, second) => first.localeCompare(second));

  select.replaceChildren();
  const allOption = document.createElement('option');
  allOption.value = '';
  allOption.textContent = 'All';
  select.appendChild(allOption);

  if (selected && !categories.includes(selected)) {
    categories.push(selected);
    categories.sort((first, second) => first.localeCompare(second));
  }
  for (const category of categories) {
    const option = document.createElement('option');
    option.value = category;
    option.textContent = category;
    select.appendChild(option);
  }
  select.value = selected;
  if (window.paintLibraryFilters) window.paintLibraryFilters();
}

// ---- Smart search: "pdf from last week", "pinned links", "images past 10 days" ----
const SMART_TYPES = [
  [/\b(links?|urls?|websites?|web pages?)\b/, 'url', 'Links'],
  [/\b(pdfs?|documents?)\b/, 'pdf', 'PDFs'],
  [/\b(images?|photos?|pictures?|screenshots?)\b/, 'image', 'Images'],
  [/\b(voice(?: notes?)?|audio|recordings?)\b/, 'voice', 'Voice']
];

function isoDay(date) {
  const pad = n => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function parseSmartQuery(raw) {
  let text = ` ${(raw || '').toLowerCase()} `;
  const found = {pinned: '', item_type: '', after: '', before: '', labels: {}};
  const take = (pattern, apply) => {
    const match = text.match(pattern);
    if (!match) return false;
    text = text.replace(pattern, ' ');
    apply(match);
    return true;
  };
  if (take(/\bpinned\b/, () => { found.pinned = 'true'; })) found.labels.pinned = 'Pinned';
  for (const [pattern, type, label] of SMART_TYPES) {
    if (take(pattern, () => { found.item_type = type; })) { found.labels.type = label; break; }
  }
  const today = new Date();
  const day = n => { const d = new Date(today); d.setDate(d.getDate() + n); return d; };
  const monday = () => day(-((today.getDay() + 6) % 7));
  const setRange = (after, before, label) => { found.after = isoDay(after); found.before = isoDay(before); found.labels.when = label; };
  if (take(/\byesterday\b/, () => {})) setRange(day(-1), day(0), 'Yesterday');
  else if (take(/\btoday\b/, () => {})) setRange(day(0), day(1), 'Today');
  else if (take(/\blast week\b/, () => {})) setRange(new Date(monday().setDate(monday().getDate() - 7)), monday(), 'Last week');
  else if (take(/\bthis week\b/, () => {})) setRange(monday(), day(1), 'This week');
  else if (take(/\blast month\b/, () => {})) setRange(new Date(today.getFullYear(), today.getMonth() - 1, 1), new Date(today.getFullYear(), today.getMonth(), 1), 'Last month');
  else if (take(/\bthis month\b/, () => {})) setRange(new Date(today.getFullYear(), today.getMonth(), 1), day(1), 'This month');
  else take(/\b(?:in the |from the )?(?:past|last) (\d{1,3}) (days?|weeks?|months?)\b/, m => {
    const n = Number(m[1]);
    const days = n * (m[2].startsWith('month') ? 30 : m[2].startsWith('week') ? 7 : 1);
    setRange(day(-days), day(1), `Last ${n} ${m[2]}`);
  });
  const recognised = Object.keys(found.labels).length > 0;
  const rest = text.replace(/\b(from|of|the|my|show|me|all|in|with)\b/g, ' ').replace(/\s+/g, ' ').trim();
  return {recognised, found, rest};
}

// A filter that covers exactly one local day (from the calendar, or restored from the address bar) gets a day label
function recogniseDayFilter() {
  const after = document.getElementById('afterFilter');
  const before = document.getElementById('beforeFilter');
  if (!after || !before || after.dataset.day || !after.value.includes('T') || !before.value.includes('T')) return;
  const from = new Date(after.value);
  const to = new Date(before.value);
  const next = new Date(from.getFullYear(), from.getMonth(), from.getDate() + 1);
  if (from.getHours() !== 0 || from.getMinutes() !== 0 || to.getTime() !== next.getTime()) return;
  const day = `${from.getFullYear()}-${String(from.getMonth() + 1).padStart(2, '0')}-${String(from.getDate()).padStart(2, '0')}`;
  after.dataset.day = day;
  after.dataset.label = `On ${exactDay(day)}`;
}

function paintSmartChips() {
  recogniseDayFilter();
  const box = document.getElementById('smartChips');
  const pinned = document.getElementById('pinnedFilter').value;
  const after = document.getElementById('afterFilter');
  const before = document.getElementById('beforeFilter');
  box.replaceChildren();
  const add = (label, onRemove) => {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'smart-chip';
    chip.innerHTML = `<span>${esc(label)}</span><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7L7 17"/></svg>`;
    chip.setAttribute('aria-label', `Remove filter ${label}`);
    chip.addEventListener('click', () => { onRemove(); paintSmartChips(); applyItemFilters(new Event('submit')); });
    box.append(chip);
  };
  if (pinned) add('Pinned', () => { document.getElementById('pinnedFilter').value = ''; });
  if (after.value || before.value) {
    add(after.dataset.label || (after.value ? `Since ${exactDay(after.value)}` : `Until ${exactDay(before.value)}`), () => {
      after.value = ''; before.value = ''; delete after.dataset.label;
    });
  }
  box.hidden = !box.children.length;
  if (window.syncDateChip) window.syncDateChip();
  const chip = document.getElementById('pinnedChip');
  if (chip) { chip.classList.toggle('is-active', Boolean(pinned)); chip.setAttribute('aria-pressed', pinned ? 'true' : 'false'); }
}
window.paintSmartChips = paintSmartChips;

function applyItemFilters(event) {
  event.preventDefault();
  const search = document.getElementById('itemSearch');
  const smart = parseSmartQuery(search.value);
  if (smart.recognised) {
    // Turn the words into filters you can see and remove, and keep only the real search words
    if (smart.found.pinned) document.getElementById('pinnedFilter').value = 'true';
    if (smart.found.item_type) {
      document.getElementById('itemTypeFilter').value = smart.found.item_type;
      if (window.paintLibraryFilters) window.paintLibraryFilters();
    }
    if (smart.found.after) {
      const after = document.getElementById('afterFilter');
      after.value = smart.found.after;
      after.dataset.label = smart.found.labels.when;
      document.getElementById('beforeFilter').value = smart.found.before;
    }
    search.value = smart.rest;
  }
  paintSmartChips();
  const values = {};
  const params = itemFilterParams();
  for (const name of Object.keys(itemFilterFields)) {
    values[name] = params.get(name) || '';
  }
  updateUrl(values);
  loadNotes();
}

document.getElementById('parkingChip')?.addEventListener('click', () => {
  const field = document.getElementById('parkedFilter');
  field.value = field.value ? '' : 'true';
  updateUrl({parked: field.value});
  document.getElementById('parkingChip').classList.toggle('is-active', Boolean(field.value));
  document.getElementById('parkingChip').setAttribute('aria-pressed', String(Boolean(field.value)));
  loadNotes();
});

function clearItemFilters() {
  for (const elementId of Object.values(itemFilterFields)) {
    document.getElementById(elementId).value = '';
  }
  updateUrl(
    Object.fromEntries(
      Object.keys(itemFilterFields).map(name => [name, ''])
    )
  );
  delete document.getElementById('afterFilter').dataset.label;
  paintSmartChips();
  loadNotes();
}

let taskSwapToken = 0;
async function changeTaskStatusFilter() {
  const status = document.getElementById('taskStatusFilter').value;
  updateUrl({task_status: status});
  const root = document.getElementById('tasks');
  const token = ++taskSwapToken;
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (root && !reduced && root.querySelector('.task, .panel')) {
    // Hold the height so the page does not jump, let the old cards drift away, then flow the new ones in.
    root.style.minHeight = root.offsetHeight + 'px';
    root.classList.add('swap-out');
    await sleep(230);
    if (token !== taskSwapToken) return;
  }
  await loadTasks();
  if (!root) return;
  root.classList.remove('swap-out');
  if (token !== taskSwapToken) return;
  // Glide the held height down to the new content so the footer eases into place instead of
  // jumping when the hold is released.
  const held = parseFloat(root.style.minHeight);
  if (!held || reduced) { root.style.minHeight = ''; return; }
  root.style.minHeight = '';
  const target = root.offsetHeight;
  if (target >= held - 1) return;
  root.style.minHeight = held + 'px';
  void root.offsetHeight;
  root.style.transition = 'min-height 0.55s var(--glide)';
  root.style.minHeight = target + 'px';
  setTimeout(() => {
    if (token !== taskSwapToken) return;
    root.style.transition = '';
    root.style.minHeight = '';
  }, 600);
}

async function fetchJson(url, options, friendlyError) {
  let response;
  try {
    response = await fetch(url, options);
  } catch (error) {
    if (error?.name === 'AbortError') throw error;
    throw new Error(friendlyError);
  }

  if (!response.ok) {
    let errorData = null;
    try {
      errorData = await response.json();
    } catch (_) {}
    const msg = (errorData && (errorData.message || errorData.detail)) || friendlyError;
    const err = new Error(typeof msg === 'string' ? msg : friendlyError);
    err.status = response.status;
    err.data = errorData;
    throw err;
  }

  if (response.status === 204) {
    return null;
  }

  try {
    return await response.json();
  } catch {
    throw new Error(friendlyError);
  }
}

function appendQueryFlag(url, flag) {
  return url + (url.includes('?') ? '&' : '?') + flag;
}

async function attachNoteRelation(parentId, rawText, { asCorrection = false, updateType = null } = {}) {
  const param = asCorrection ? `as_correction_to=${encodeURIComponent(parentId)}` : `as_update_to=${encodeURIComponent(parentId)}`;
  const typeParam = updateType ? `&update_type=${encodeURIComponent(updateType)}` : '';
  return fetchJson(
    `/api/items?${param}${typeParam}`,
    {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({raw_text: rawText})
    },
    asCorrection ? 'Unable to record correction.' : 'Unable to append update.'
  );
}

function showDuplicateModal(duplicateInfo, onSaveAnyway, onCancel, onAddAsUpdate, onApplyCorrection) {
  const modal = document.getElementById('duplicateModal');
  if (!modal) return;

  const titleEl = document.getElementById('dupModalTitle');
  const descEl = document.getElementById('dupModalDesc');
  const badgeEl = document.getElementById('dupBadge');
  const dateEl = document.getElementById('dupDate');
  const snippetEl = document.getElementById('dupSnippet');
  const evidenceEl = document.getElementById('dupEvidence');
  const candidatesEl = document.getElementById('dupCandidates');
  const openBtn = document.getElementById('dupOpenBtn');
  const correctBtn = document.getElementById('dupCorrectBtn');
  const updateBtn = document.getElementById('dupUpdateBtn');
  const anywayBtn = document.getElementById('dupAnywayBtn');
  const cancelBtn = document.getElementById('dupCancelBtn');

  const rawCat = duplicateInfo.assessment_category || duplicateInfo.decision || '';
  const dupKind = duplicateInfo.duplicate_type || 'exact';
  const pct = Math.round((duplicateInfo.similarity || duplicateInfo.confidence || 0.85) * 100);
  const category = rawCat || (dupKind === 'exact' ? 'EXACT_DUPLICATE' : (dupKind === 'semantic' ? 'SEMANTIC_DUPLICATE' : 'NEAR_DUPLICATE'));

  const metaByCategory = {
    EXACT_DUPLICATE: ['Exact duplicate detected', 'This identical capture already exists in your Life Inbox.', `Exact match (100%)`, 'exact'],
    NEAR_DUPLICATE: ['Near-duplicate note detected', 'A very similar note already exists in your Life Inbox.', `Near match (${pct}%)`, 'near'],
    SEMANTIC_DUPLICATE: ['Same meaning already saved', 'This carries the same meaning as an existing capture.', `Semantic match (${pct}%)`, 'semantic'],
    EXISTING_INFORMATION_UPDATE: ['New update to an existing note', 'Add this as a timestamped progress update without overwriting your original note.', 'Contextual update', 'update'],
    EXISTING_NOTE_UPDATE: ['New update to an existing note', 'Add this as a timestamped progress update without overwriting your original note.', 'Contextual update', 'update'],
    EXISTING_INFORMATION_CORRECTION: ['Correction to existing information', 'Record this correction while keeping the original note in history.', 'Correction', 'correction'],
    CONFLICTING_INFORMATION: ['Conflicting information detected', 'This differs from details recorded earlier. Choose how to keep both clear.', 'Conflict detected', 'conflict'],
    AMBIGUOUS_INTENT: ['Multiple matching notes found', 'Choose which existing note should receive this update, or save separately.', 'Choose target note', 'update'],
    POSSIBLE_TASK_DUPLICATE: ['Similar open task already exists', 'An active or proposed task with the same action is already tracked.', 'Open task', 'task'],
  };
  const [heading, desc, badgeLabel, badgeCls] = metaByCategory[category] || metaByCategory.NEAR_DUPLICATE;
  if (titleEl) titleEl.textContent = heading;
  if (descEl) descEl.textContent = duplicateInfo.explanation || duplicateInfo.warning || duplicateInfo.message || desc;
  if (badgeEl) {
    badgeEl.textContent = badgeLabel;
    badgeEl.className = 'dup-badge ' + badgeCls;
  }

  const match = duplicateInfo.matching_item || duplicateInfo.matching_task || {};
  const matchId = duplicateInfo.matching_item_id || duplicateInfo.suggested_parent_id || match.id;
  const rawSnippet = duplicateInfo.matching_item_snippet || duplicateInfo.suggested_parent_snippet || match.title || match.raw_text || match.extracted_text || match.text || duplicateInfo.matching_item_title || '';
  if (snippetEl) snippetEl.textContent = rawSnippet || '(Existing record)';

  const createdIso = duplicateInfo.matching_item_created_at || match.created_at;
  if (dateEl) {
    if (createdIso) {
      try {
        const d = new Date(createdIso);
        dateEl.textContent = 'Saved ' + d.toLocaleDateString(undefined, {month: 'short', day: 'numeric', year: 'numeric'});
      } catch (_) {
        dateEl.textContent = '';
      }
    } else {
      dateEl.textContent = '';
    }
  }

  if (evidenceEl) {
    const chips = [];
    (duplicateInfo.matching_entities || []).slice(0, 4).forEach(e => chips.push(`Entity: ${e}`));
    (duplicateInfo.evidence || []).slice(0, 2).forEach(ev => chips.push(ev));
    const cd = duplicateInfo.conflict_details;
    if (cd && cd.old_value && cd.new_value) {
      chips.push(`Earlier: ${cd.old_value} → Now: ${cd.new_value}`);
    } else if (cd && cd.previous && cd.new) {
      chips.push(`Earlier: ${(cd.previous || []).join(', ') || 'prior'} → New: ${(cd.new || []).join(', ') || 'updated'}`);
    }
    if (chips.length) {
      evidenceEl.hidden = false;
      evidenceEl.innerHTML = chips.map(c => `<span class="dup-chip">${esc(c)}</span>`).join('');
    } else {
      evidenceEl.hidden = true;
      evidenceEl.innerHTML = '';
    }
  }

  function cleanup() {
    modal.hidden = true;
    document.body.classList.remove('gated');
    openBtn.onclick = null;
    if (correctBtn) correctBtn.onclick = null;
    if (updateBtn) updateBtn.onclick = null;
    anywayBtn.onclick = null;
    cancelBtn.onclick = null;
  }

  const candList = Array.isArray(duplicateInfo.candidate_items) ? duplicateInfo.candidate_items : [];
  if (candidatesEl) {
    if (category === 'AMBIGUOUS_INTENT' && candList.length > 1 && typeof onAddAsUpdate === 'function') {
      candidatesEl.hidden = false;
      candidatesEl.innerHTML = candList.slice(0, 4).map(c =>
        `<button type="button" class="dup-candidate-btn" data-cid="${c.id}">↳ Add update to: <strong>${esc(c.title || c.snippet || ('Item ' + c.id))}</strong></button>`
      ).join('');
      candidatesEl.querySelectorAll('.dup-candidate-btn').forEach(btn => {
        btn.onclick = async () => {
          const cid = Number(btn.dataset.cid);
          cleanup();
          await onAddAsUpdate(cid, duplicateInfo.suggested_update_type || 'update');
        };
      });
    } else {
      candidatesEl.hidden = true;
      candidatesEl.innerHTML = '';
    }
  }

  if (openBtn) {
    openBtn.hidden = !matchId;
    openBtn.onclick = () => {
      cleanup();
      if (matchId) {
        location.hash = category === 'POSSIBLE_TASK_DUPLICATE' ? '#tasks' : '#library';
        if (category !== 'POSSIBLE_TASK_DUPLICATE') {
          setTimeout(() => {
            if (typeof selectItem === 'function') selectItem(matchId);
          }, 100);
        }
      }
    };
  }

  const canModifyExisting = Boolean(matchId && category !== 'AMBIGUOUS_INTENT' && category !== 'POSSIBLE_TASK_DUPLICATE');
  if (correctBtn) {
    const showCorrect = Boolean(
      canModifyExisting
      && typeof onApplyCorrection === 'function'
      && (category === 'EXISTING_INFORMATION_CORRECTION' || category === 'CONFLICTING_INFORMATION')
    );
    correctBtn.hidden = !showCorrect;
    correctBtn.textContent = category === 'CONFLICTING_INFORMATION' ? 'Resolve conflict on existing note' : 'Apply as correction (keep history)';
    if (showCorrect) {
      correctBtn.onclick = async () => {
        cleanup();
        await onApplyCorrection(matchId, duplicateInfo.suggested_update_type || (category === 'CONFLICTING_INFORMATION' ? 'conflict_resolution' : 'correction'));
      };
    }
  }

  if (updateBtn) {
    const showUpdate = Boolean(canModifyExisting && typeof onAddAsUpdate === 'function');
    updateBtn.hidden = !showUpdate;
    updateBtn.textContent = category === 'CONFLICTING_INFORMATION' ? 'Record as contextual note update' : 'Add as an update';
    if (showUpdate) {
      updateBtn.onclick = async () => {
        cleanup();
        await onAddAsUpdate(matchId, duplicateInfo.suggested_update_type || 'update');
      };
    }
  }

  anywayBtn.textContent = category === 'CONFLICTING_INFORMATION' || category === 'EXISTING_INFORMATION_CORRECTION'
    ? 'Save as separate note anyway'
    : 'Save as separate note anyway';
  anywayBtn.onclick = async () => {
    cleanup();
    if (typeof onSaveAnyway === 'function') {
      await onSaveAnyway();
    }
  };

  cancelBtn.onclick = () => {
    cleanup();
    if (typeof onCancel === 'function') onCancel();
  };

  modal.hidden = false;
  document.body.classList.add('gated');
}

const SUMMARY_MIN_CHARS = 400;
const NOTE_TITLE_MAX = 60;
const NOTE_TEXT_MAX = 2000;

// A note keeps one raw_text. A short first line followed by more text is its
// head; everything else is content. These two helpers keep that one rule in
// the capture form, the edit form and the card.
function splitNoteText(raw) {
  const text = (raw || '').trim();
  const [firstLine, ...restLines] = text.split('\n');
  const first = firstLine.trim();
  const rest = restLines.join('\n').trim();
  if (rest && first.length <= NOTE_TITLE_MAX) return {title: first, body: rest};
  return {title: '', body: text};
}

function composeNoteText(title, body) {
  const head = (title || '').trim();
  const content = (body || '').trim();
  if (head && content) return `${head}\n${content}`;
  return content || head;
}

async function addNote() {
  if (isSavingNote) return;

  const titleInput = document.getElementById('noteTitle');
  const textarea = document.getElementById('noteText');
  const text = composeNoteText(titleInput.value, textarea.value);
  if (!text) {
    setStatus('noteStatus', 'Write a note before saving.', true);
    textarea.focus();
    return;
  }
  if (text.length > NOTE_TEXT_MAX) {
    setStatus('noteStatus', `This note is too long (${text.length}/${NOTE_TEXT_MAX} characters).`, true);
    textarea.focus();
    return;
  }

  const finishCaptureNote = async (item, msg, flashLabel = 'Saved ✓') => {
    if (composeNoteText(titleInput.value, textarea.value) === text) {
      titleInput.value = '';
      textarea.value = '';
    }
    const suggEl = document.getElementById('captureContextSuggestion');
    if (suggEl) {
      suggEl.hidden = true;
      suggEl.innerHTML = '';
    }
    setStatus('noteStatus', msg);
    flashButton('addNoteButton', flashLabel, 'Save note');
    await loadNotes(
      'Your note was saved, but the list could not refresh. Reload to try again.'
    );
    await loadLatestAnalysis();
    afterCapture(item);
  };

  isSavingNote = true;
  setButtonBusy('addNoteButton', true, 'Saving…', 'Save note');
  setStatus('noteStatus', 'Saving your note…');

  try {
    const forceNewFromBanner = textarea.dataset.dismissedUpdateText === text;
    const postUrl = forceNewFromBanner ? '/api/items?save_anyway=true' : '/api/items?warn_on_duplicate=true';
    const item = await fetchJson(
      postUrl,
      {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({raw_text: text})
      },
      'Unable to save note.'
    );
    delete textarea.dataset.dismissedUpdateText;
    await finishCaptureNote(item, 'Note saved.');
  } catch (err) {
    if (err && err.status === 400 && err.data && err.data.status === 'invalid_date') {
      setStatus('noteStatus', err.data.message || 'Impossible date detected.', true);
      const suggEl = document.getElementById('captureContextSuggestion');
      if (suggEl) {
        suggEl.hidden = false;
        suggEl.innerHTML = `<div class="context-banner date-warning"><span>⚠️ ${esc(err.data.message)}</span></div>`;
      }
      return;
    }
    if (err && err.status === 409 && err.data && (err.data.status === 'duplicate_detected' || err.data.duplicate_type)) {
      setStatus('noteStatus', 'Review match before saving. Your text is preserved.', true);
      showDuplicateModal(
        err.data,
        async () => {
          try {
            setButtonBusy('addNoteButton', true, 'Saving…', 'Save note');
            const item = await fetchJson(
              '/api/items?save_anyway=true',
              {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({raw_text: text})
              },
              'Unable to save note.'
            );
            delete textarea.dataset.dismissedUpdateText;
            await finishCaptureNote(item, 'Note saved as separate entry.');
          } catch (retryErr) {
            setStatus('noteStatus', retryErr.message || 'We could not save your note.', true);
          } finally {
            setButtonBusy('addNoteButton', false, 'Saving…', 'Save note');
          }
        },
        () => {
          setStatus('noteStatus', 'Capture cancelled. Your text is still here.');
        },
        async (targetParentId, updType) => {
          try {
            setButtonBusy('addNoteButton', true, 'Updating…', 'Save note');
            const item = await attachNoteRelation(targetParentId, text, {asCorrection: false, updateType: updType});
            await finishCaptureNote(item, 'Appended contextual update to existing note.', 'Updated ✓');
          } catch (updErr) {
            setStatus('noteStatus', updErr.message || 'Could not append update.', true);
          } finally {
            setButtonBusy('addNoteButton', false, 'Updating…', 'Save note');
          }
        },
        async (targetParentId, updType) => {
          try {
            setButtonBusy('addNoteButton', true, 'Updating…', 'Save note');
            const item = await attachNoteRelation(targetParentId, text, {asCorrection: true, updateType: updType || 'correction'});
            await finishCaptureNote(item, 'Recorded correction while preserving original note history.', 'Corrected ✓');
          } catch (corrErr) {
            setStatus('noteStatus', corrErr.message || 'Could not record correction.', true);
          } finally {
            setButtonBusy('addNoteButton', false, 'Updating…', 'Save note');
          }
        }
      );
    } else {
      setStatus(
        'noteStatus',
        'We could not save your note. Your text is still here—please try again.',
        true
      );
    }
  } finally {
    isSavingNote = false;
    const saveButton = document.getElementById('addNoteButton');
    saveButton.disabled = false;
    saveButton.setAttribute('aria-busy', 'false');
    if (!saveButton.classList.contains('ok')) saveButton.textContent = 'Save note';
  }
}

// ---- "Also make it a task": the person's own priority, due date and reminder, for any capture ----
const captureTask = {on: false, priority: 'Medium', due: null, remind: null};

function localIsoDay(date) {
  const pad = n => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function dueDayLabel(iso) {
  const [y, m, d] = iso.split('-').map(Number);
  const day = new Date(y, m - 1, d);
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const diff = Math.round((day - today) / 86400000);
  if (diff === 0) return 'Today';
  if (diff === 1) return 'Tomorrow';
  return day.toLocaleDateString([], {weekday: 'short', day: 'numeric', month: 'short'});
}

// "Snoozed till tomorrow" / "Snoozed till Fri 6 Nov", never a raw 2026-11-06
function snoozeText(iso) {
  if (!iso) return 'Snoozed';
  const day = dueDayLabel(String(iso).slice(0, 10));
  return `Snoozed till ${/^(Today|Tomorrow)$/.test(day) ? day.toLowerCase() : day}`;
}

function duePresets() {
  const day = offset => { const d = new Date(); d.setHours(0, 0, 0, 0); d.setDate(d.getDate() + offset); return d; };
  const now = new Date();
  const toSaturday = (6 - now.getDay() + 7) % 7;
  const toMonday = ((8 - now.getDay()) % 7) || 7;
  const presets = [{label: 'Today', date: day(0)}, {label: 'Tomorrow', date: day(1)}];
  if (toSaturday > 1) presets.push({label: 'This weekend', date: day(toSaturday)});
  presets.push({label: 'Next week', date: day(toMonday)});
  return presets;
}

function dueButtonText(due) {
  const day = due ? dueDayLabel(due) : '';
  return day ? `Due ${/^(Today|Tomorrow)$/.test(day) ? day.toLowerCase() : day}` : 'Due date';
}

// Priority, due date and reminder controls for a task that is about to be made: the same component on
// Capture ("Also make it a task") and on Ask's suggested task. `state` holds {priority, due, remind};
// the returned element has .refresh() for when the state is changed from outside.
const PRIORITIES = ['Low', 'Medium', 'High'];
function taskOptionsRow(state, host) {
  const wrap = host || document.createElement('div');
  wrap.classList.add('ct-fields');
  wrap.innerHTML = `
    <div class="ct-prio" role="radiogroup" aria-label="Priority"><i class="ct-thumb" aria-hidden="true"></i>${PRIORITIES.map(level =>
      `<button type="button" class="ghost ct-p" role="radio" data-p="${level}" aria-checked="false"><i class="ct-dot ct-${level.toLowerCase()}" aria-hidden="true"></i>${level}</button>`).join('')}</div>
    <button type="button" class="ghost ct-pick" data-icon="calendar" data-kind="due"><span class="ct-val"></span><span class="ct-x" aria-hidden="true" title="Clear"></span></button>
    <button type="button" class="ghost ct-pick" data-icon="clock" data-kind="remind"><span class="ct-val"></span><span class="ct-x" aria-hidden="true" title="Clear"></span></button>`;
  const [dueBtn, remindBtn] = wrap.querySelectorAll('.ct-pick');
  const render = () => {
    wrap.querySelector('.ct-prio').style.setProperty('--i', String(Math.max(0, PRIORITIES.indexOf(state.priority))));
    wrap.querySelectorAll('.ct-p').forEach(b => b.setAttribute('aria-checked', String(b.dataset.p === state.priority)));
    dueBtn.querySelector('.ct-val').textContent = dueButtonText(state.due);
    dueBtn.classList.toggle('is-set', Boolean(state.due));
    dueBtn.setAttribute('aria-label', state.due ? `${dueButtonText(state.due)}. Change or clear the date` : 'Pick a due date');
    remindBtn.querySelector('.ct-val').textContent = state.remind ? reminderWhen(state.remind) : 'Remind me';
    remindBtn.classList.toggle('is-set', Boolean(state.remind));
    remindBtn.setAttribute('aria-label', state.remind ? `Reminder ${reminderWhen(state.remind)}. Change or clear it` : 'Set a reminder');
  };
  wrap.querySelector('.ct-prio').addEventListener('click', event => {
    const button = event.target.closest('.ct-p');
    if (!button) return;
    state.priority = button.dataset.p;
    render();
  });
  dueBtn.addEventListener('click', event => {
    event.stopPropagation();
    if (event.target.closest('.ct-x')) { state.due = null; state.dueChanged = true; closeReminderMenu(); render(); return; }
    openReminderMenu({reminder_at: state.due}, dueBtn, {
      title: 'Due', presets: duePresets(), dateOnly: true, setLabel: 'Set date', removeLabel: 'No due date',
      onChoose: value => { state.due = value; state.dueChanged = true; render(); }
    });
  });
  remindBtn.addEventListener('click', event => {
    event.stopPropagation();
    if (event.target.closest('.ct-x')) { state.remind = null; closeReminderMenu(); render(); return; }
    openReminderMenu({reminder_at: state.remind}, remindBtn, {
      onChoose: value => {
        state.remind = value;
        render();
        if (value && 'Notification' in window && Notification.permission === 'default') Notification.requestPermission();
      }
    });
  });
  wrap.refresh = render;
  render();
  return wrap;
}

function placeCaptureTask() {
  const row = document.getElementById('capTask');
  const foot = document.querySelector('.composer .mode-panel.is-active .composer-foot');
  if (row && foot && row.nextElementSibling !== foot) foot.before(row);
}

function renderCaptureTask() {
  const toggle = document.getElementById('capTaskToggle');
  const fields = document.getElementById('capTaskFields');
  if (!toggle || !fields) return;
  toggle.setAttribute('aria-pressed', String(captureTask.on));
  // The options open smoothly under the box when it is ticked (the box keeps its width), and fold away again.
  fields.hidden = false;
  const reveal = document.getElementById('capTaskReveal');
  if (reveal) reveal.classList.toggle('open', captureTask.on);
  fields.inert = !captureTask.on;
  if (fields.refresh) fields.refresh();
}

function resetCaptureTask() {
  Object.assign(captureTask, {on: false, priority: 'Medium', due: null, remind: null});
  renderCaptureTask();
}

(function wireCaptureTask() {
  const row = document.getElementById('capTask');
  if (!row) return;
  placeCaptureTask();
  document.querySelectorAll('.composer .mode').forEach(m => m.addEventListener('click', () => requestAnimationFrame(placeCaptureTask)));
  taskOptionsRow(captureTask, document.getElementById('capTaskFields'));
  document.getElementById('capTaskToggle').addEventListener('click', () => {
    captureTask.on = !captureTask.on;
    renderCaptureTask();
  });
  renderCaptureTask();
})();

// After anything is saved: make the task the person set up, then sort the new capture into its topic.
async function afterCapture(item, {organize = true} = {}) {
  if (!item || !item.id) return;
  latestMeaningCaptureId = item.id;
  watchCaptureClassification(item);
  if (captureTask.on) {
    const body = {priority: captureTask.priority, due_on: captureTask.due, reminder_at: captureTask.remind};
    const saveTask = async (saveAnyway = false) => {
      const taskUrl = `/api/items/${item.id}/task` + (saveAnyway ? '?save_anyway=true' : '?warn_on_duplicate=true');
      const task = await fetchJson(taskUrl, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
      }, 'Unable to make the task.');
      resetCaptureTask();
      if (window.lifeInboxToast) {
        window.lifeInboxToast(`Task added: ${task.text}`, 'success', {actionLabel: 'View', onAction: () => { location.hash = '#tasks'; }});
      }
      loadTasks({quiet: true});
      loadAttention({quiet: true});
    };
    try {
      await saveTask(false);
    } catch (taskErr) {
      if (taskErr && taskErr.status === 409 && taskErr.data && taskErr.data.status === 'task_duplicate_detected') {
        showDuplicateModal(
          taskErr.data,
          async () => {
            try { await saveTask(true); } catch {
              setStatus('noteStatus', 'Saved note, but the duplicate task could not be created.', true);
            }
          },
          () => {
            resetCaptureTask();
            setStatus('noteStatus', 'Note saved. Skipped creating a duplicate task.');
          }
        );
      } else {
        setStatus('noteStatus', 'Saved, but the task could not be made. You can add it from Tasks.', true);
      }
    }
  }
  if (organize) organizeQuietly(item.id);
}

async function submitAssetWithDuplicateCheck(endpoint, makeInit, errMsg, { onSaved, onStatusMsg }) {
  try {
    const item = await fetchJson(appendQueryFlag(endpoint, 'warn_on_duplicate=true'), makeInit(), errMsg);
    await onSaved(item);
    return item;
  } catch (err) {
    if (err && err.status === 409 && err.data && (err.data.status === 'duplicate_detected' || err.data.duplicate_type)) {
      if (onStatusMsg) onStatusMsg(err.data.message || 'Duplicate capture detected.', true);
      showDuplicateModal(
        err.data,
        async () => {
          const item = await fetchJson(appendQueryFlag(endpoint, 'save_anyway=true'), makeInit(), errMsg);
          await onSaved(item);
        },
        () => {
          if (onStatusMsg) onStatusMsg('Upload cancelled. Existing item preserved.');
        }
      );
      return null;
    }
    throw err;
  }
}

// Organize in the background so a new capture lands in its topic without pressing Analyze.
// Only new or edited notes are sent to a model, so this stays cheap.
let quietOrganizeRunning = false;
let quietOrganizeAgain = false;
async function organizeQuietly(savedItemId = null) {
  if (quietOrganizeRunning || isAnalyzingInbox) { quietOrganizeAgain = true; return; }
  quietOrganizeRunning = true;
  try {
    const before = new Set(proposalIds);
    await fetchJson('/api/analyze?only_new=true', {method: 'POST'}, 'organize');
    await loadLatestAnalysis();
    await loadProposals();
    const found = [...proposalIds].filter(id => !before.has(id)).length;
    if (found && window.lifeInboxToast) {
      window.lifeInboxToast(`Found ${found} task${found === 1 ? '' : 's'} in your note.`, 'success', {
        actionLabel: 'Review', duration: 9000, onAction: () => { location.hash = '#organize'; }
      });
    }
    if (found && savedItemId) {
      const groups = await fetchJson('/api/proposals', undefined, 'proposals');
      const sourceGroup = groups.find(group =>
        (group.item_ids || []).includes(savedItemId)
        && group.tasks.some(task => !before.has(task.id))
      );
      if (sourceGroup) showSavedNoteTaskDialog(sourceGroup);
    }
  } catch { /* the capture is saved; Organize can still be run by hand */ }
  quietOrganizeRunning = false;
  if (quietOrganizeAgain) { quietOrganizeAgain = false; organizeQuietly(); }
}

// A saved note may contain more than one action. These are proposals only:
// nothing reaches Tasks until the person checks it and confirms.
function showSavedNoteTaskDialog(group) {
  document.querySelector('.saved-task-backdrop')?.remove();
  const tasks = group.tasks || [];
  if (!tasks.length) return;
  const backdrop = document.createElement('div');
  backdrop.className = 'editor-backdrop saved-task-backdrop';
  backdrop.setAttribute('role', 'dialog');
  backdrop.setAttribute('aria-modal', 'true');
  backdrop.setAttribute('aria-label', 'Suggested tasks from saved note');
  const plural = tasks.length === 1 ? 'task' : 'tasks';
  backdrop.innerHTML = `
    <section class="editor-dialog saved-task-dialog">
      <header class="editor-head"><h2>I found ${tasks.length} potential ${plural} in this note</h2>
        <button type="button" class="editor-x saved-task-close" aria-label="Decide later">×</button></header>
      <p class="saved-task-copy">Choose one or more tasks to create. Nothing is added until you confirm.</p>
      <div class="saved-task-list">${tasks.map((task, index) => `
        <label class="saved-task-option">
          <input type="checkbox" data-task-id="${Number(task.id)}" ${index === 0 ? 'checked' : ''}>
          <span><strong>${esc(task.text)}</strong><small>${esc(proposalMeta(task))}</small></span>
        </label>`).join('')}</div>
      <div class="editor-actions saved-task-actions">
        <button type="button" class="secondary saved-task-later">Decide later</button>
        <button type="button" class="btn-shiny saved-task-create">Create selected</button>
      </div>
    </section>`;
  const close = () => {
    backdrop.classList.add('is-out');
    setTimeout(() => backdrop.remove(), 200);
  };
  const create = backdrop.querySelector('.saved-task-create');
  backdrop.querySelector('.saved-task-close').addEventListener('click', close);
  backdrop.querySelector('.saved-task-later').addEventListener('click', close);
  backdrop.addEventListener('click', event => { if (event.target === backdrop) close(); });
  create.addEventListener('click', async () => {
    const ids = [...backdrop.querySelectorAll('input:checked')].map(input => Number(input.dataset.taskId));
    if (!ids.length) { close(); return; }
    create.disabled = true;
    try {
      await fetchJson('/api/proposals/accept', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({task_ids: ids})
      }, 'Unable to create selected tasks.');
      close();
      await loadProposals();
      loadTasks({quiet: true});
      loadAttention({quiet: true});
      window.lifeInboxToast?.(ids.length === 1 ? 'Task created from your note.' : `${ids.length} tasks created from your note.`, 'success', {
        actionLabel: 'View', onAction: () => { location.hash = '#tasks'; }
      });
    } catch (error) {
      create.disabled = false;
      window.lifeInboxToast?.(error.message || 'Could not create selected tasks.', 'error');
    }
  });
  document.body.append(backdrop);
  requestAnimationFrame(() => backdrop.classList.add('is-in'));
  backdrop.querySelector('input')?.focus();
}

async function addPdf() {
  const input = document.getElementById('pdfFile');
  const file = input.files && input.files[0];
  if (!file) {
    setStatus('noteStatus', 'Choose a PDF file before uploading.', true);
    input.focus();
    return;
  }
  setButtonBusy('addPdfButton', true, 'Uploading…', 'Upload PDF');
  setStatus('noteStatus', 'Saving PDF and extracting text…');
  const makeInit = () => {
    const formData = new FormData();
    formData.append('file', file);
    return {method: 'POST', body: formData};
  };
  try {
    await submitAssetWithDuplicateCheck('/api/items/pdf', makeInit, 'Unable to upload PDF.', {
      onStatusMsg: (m, isErr) => setStatus('noteStatus', m, isErr),
      onSaved: async item => {
        input.value = '';
        input.dispatchEvent(new Event('change'));
        setStatus(
          'noteStatus',
          item.processing_status === 'ready'
            ? 'PDF saved and processed.'
            : `PDF saved but processing failed: ${item.error_message || 'unknown error'}`,
          item.processing_status !== 'ready'
        );
        await loadNotes();
        await loadLatestAnalysis();
        await loadDashboard();
        afterCapture(item);
      }
    });
  } catch {
    setStatus('noteStatus', 'We could not upload that PDF.', true);
  } finally {
    setButtonBusy('addPdfButton', false, 'Uploading…', 'Upload PDF');
  }
}

async function addImage() {
  const input = document.getElementById('imageFile');
  const file = input.files && input.files[0];
  if (!file) {
    setStatus('noteStatus', 'Choose an image before uploading.', true);
    input.focus();
    return;
  }
  setButtonBusy('addImageButton', true, 'Uploading…', 'Upload image');
  setStatus('noteStatus', 'Saving image and running OCR…');
  const makeInit = () => {
    const formData = new FormData();
    formData.append('file', file);
    return {method: 'POST', body: formData};
  };
  try {
    await submitAssetWithDuplicateCheck('/api/items/image', makeInit, 'Unable to upload image.', {
      onStatusMsg: (m, isErr) => setStatus('noteStatus', m, isErr),
      onSaved: async item => {
        input.value = '';
        input.dispatchEvent(new Event('change'));
        setStatus(
          'noteStatus',
          item.processing_status === 'ready'
            ? 'Image saved and processed.'
            : `Image saved but processing failed: ${item.error_message || 'unknown error'}`,
          item.processing_status !== 'ready'
        );
        await loadNotes();
        await loadLatestAnalysis();
        await loadDashboard();
        afterCapture(item);
      }
    });
  } catch {
    setStatus('noteStatus', 'We could not upload that image.', true);
  } finally {
    setButtonBusy('addImageButton', false, 'Uploading…', 'Upload image');
  }
}

let voiceRecorder = null;
let voiceChunks = [];
let voiceStream = null;

async function addVoice() {
  const input = document.getElementById('voiceFile');
  const file = input.files && input.files[0];
  if (!file) {
    setStatus('noteStatus', 'Choose an audio file or record one first.', true);
    input.focus();
    return;
  }
  await uploadVoiceFile(file, 'Uploading voice note…');
  input.value = '';
  input.dispatchEvent(new Event('change'));
}

// After a transcribed voice note, look for tasks in it and say how many were found
async function tasksFromVoice() {
  try {
    const before = new Set(proposalIds);
    await fetchJson('/api/analyze?only_new=true', {method: 'POST'}, 'analyze');
    loadLatestAnalysis();
    await loadProposals();
    const fresh = [...proposalIds].filter(id => !before.has(id));
    if (fresh.length && window.lifeInboxToast) {
      window.lifeInboxToast(`Found ${fresh.length} task${fresh.length === 1 ? '' : 's'} in your voice note.`, 'success', {
        actionLabel: 'Review', duration: 9000, onAction: () => { location.hash = '#organize'; }
      });
    }
  } catch { /* the note itself is saved; tasks can still be made from Organize */ }
}

async function uploadVoiceFile(file, statusMessage) {
  setButtonBusy('addVoiceButton', true, 'Uploading…', 'Upload audio');
  setStatus('noteStatus', statusMessage);
  const makeInit = () => {
    const formData = new FormData();
    formData.append('file', file, file.name || 'voice-note.webm');
    return {method: 'POST', body: formData};
  };
  try {
    await submitAssetWithDuplicateCheck('/api/items/voice', makeInit, 'Unable to upload voice note.', {
      onStatusMsg: (m, isErr) => setStatus('noteStatus', m, isErr),
      onSaved: async item => {
        setStatus(
          'noteStatus',
          item.processing_status === 'ready'
            ? (item.extracted_text
              ? 'Voice note saved and transcribed.'
              : 'Voice note saved. Add or edit the transcript if needed.')
            : `Voice note saved but processing failed: ${item.error_message || 'unknown error'}`,
          item.processing_status !== 'ready'
        );
        setStatus('voiceStatus', '');
        await loadNotes();
        await loadLatestAnalysis();
        await loadDashboard();
        const transcribed = item.processing_status === 'ready' && item.extracted_text;
        await afterCapture(item, {organize: !transcribed});
        if (transcribed) tasksFromVoice();
      }
    });
  } catch {
    setStatus('noteStatus', 'We could not upload that voice note.', true);
  } finally {
    setButtonBusy('addVoiceButton', false, 'Uploading…', 'Upload audio');
  }
}

// ---- Live audio levels for voice: real loudness from the mic or the playing note drives the bars ----
let sharedAudioContext = null;
function audioContext() {
  const Ctx = window.AudioContext || window.webkitAudioContext;
  if (!Ctx) return null;
  if (!sharedAudioContext) sharedAudioContext = new Ctx();
  if (sharedAudioContext.state === 'suspended') sharedAudioContext.resume().catch(() => {});
  return sharedAudioContext;
}

// Feeds N bar elements from an analyser; returns a stop function. Bars rest flat when motion is reduced.
function runLevelMeter(analyser, bars, onLevel) {
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const data = new Uint8Array(analyser.frequencyBinCount);
  const smooth = new Float32Array(bars.length);
  let frame = 0;
  let running = true;
  // Voice lives below ~5 kHz; spreading bars over the whole spectrum would leave the right half still
  const usable = Math.max(bars.length, Math.floor(data.length * 0.22));
  (function tick() {
    if (!running) return;
    analyser.getByteFrequencyData(data);
    let total = 0;
    for (let i = 0; i < bars.length; i++) {
      // Spread bars across the speech range, a little denser at the low end
      const from = Math.floor(Math.pow(i / bars.length, 1.4) * usable);
      const to = Math.max(from + 1, Math.floor(Math.pow((i + 1) / bars.length, 1.4) * usable));
      let peak = 0;
      for (let j = from; j < to; j++) peak = Math.max(peak, data[j]);
      const target = peak / 255;
      smooth[i] += (target - smooth[i]) * (target > smooth[i] ? 0.55 : 0.18);
      total += smooth[i];
      if (!reduced) bars[i].style.transform = `scaleY(${(0.12 + smooth[i] * 0.88).toFixed(3)})`;
    }
    if (onLevel) onLevel(total / bars.length);
    frame = requestAnimationFrame(tick);
  })();
  return () => {
    running = false;
    cancelAnimationFrame(frame);
    bars.forEach(bar => { bar.style.transform = ''; });
    if (onLevel) onLevel(0);
  };
}

let stopRecordingMeter = null;
let recordingTimer = 0;
function showRecordingUi(on, stream) {
  const panel = document.querySelector('.voice-capture');
  const live = document.getElementById('recLive');
  const button = document.getElementById('recordVoiceButton');
  if (!panel || !live) return;
  panel.classList.toggle('is-recording', on);
  button.classList.toggle('is-recording', on);
  live.hidden = !on;
  clearInterval(recordingTimer);
  if (stopRecordingMeter) { stopRecordingMeter(); stopRecordingMeter = null; }
  if (!on) return;
  const started = Date.now();
  const clock = document.getElementById('recTime');
  clock.textContent = '0:00';
  recordingTimer = setInterval(() => { clock.textContent = clockTime((Date.now() - started) / 1000); }, 250);
  const ctx = audioContext();
  if (ctx && stream) {
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 512;
    analyser.smoothingTimeConstant = 0.6;
    ctx.createMediaStreamSource(stream).connect(analyser);
    stopRecordingMeter = runLevelMeter(analyser, [...document.querySelectorAll('#recBars i')]);
  }
}

async function toggleVoiceRecording() {
  if (voiceRecorder && voiceRecorder.state === 'recording') {
    voiceRecorder.stop();
    showRecordingUi(false);
    setButtonBusy('recordVoiceButton', false, 'Recording…', 'Record');
    document.getElementById('recordVoiceButton').dataset.icon = 'mic';
    setStatus('voiceStatus', 'Processing recording…');
    return;
  }

  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    setStatus('voiceStatus', 'Browser recording is not available here. Upload an audio file instead.', true);
    return;
  }

  try {
    voiceStream = await navigator.mediaDevices.getUserMedia({audio: true});
    voiceChunks = [];
    voiceRecorder = new MediaRecorder(voiceStream);
    voiceRecorder.addEventListener('dataavailable', event => {
      if (event.data && event.data.size > 0) voiceChunks.push(event.data);
    });
    voiceRecorder.addEventListener('stop', async () => {
      if (voiceStream) {
        voiceStream.getTracks().forEach(track => track.stop());
        voiceStream = null;
      }
      const blob = new Blob(voiceChunks, {type: voiceRecorder.mimeType || 'audio/webm'});
      voiceRecorder = null;
      if (!blob.size) {
        setStatus('voiceStatus', 'Recording was empty.', true);
        return;
      }
      const file = new File([blob], `recording-${Date.now()}.webm`, {
        type: blob.type || 'audio/webm'
      });
      await uploadVoiceFile(file, 'Saving recorded voice note…');
    });
    voiceRecorder.start();
    setButtonBusy('recordVoiceButton', true, 'Stop', 'Record');
    document.getElementById('recordVoiceButton').textContent = 'Stop';
    document.getElementById('recordVoiceButton').dataset.icon = 'stop';
    document.getElementById('recordVoiceButton').disabled = false;
    setStatus('voiceStatus', '');
    showRecordingUi(true, voiceStream);
  } catch {
    setStatus(
      'voiceStatus',
      'Could not access the microphone. You can still upload an audio file.',
      true
    );
  }
}

async function addUrl() {
  const input = document.getElementById('urlText');
  const url = input.value.trim();
  if (!url) {
    setStatus('noteStatus', 'Paste a URL before saving.', true);
    input.focus();
    return;
  }
  setButtonBusy('addUrlButton', true, 'Saving…', 'Save link');
  setStatus('noteStatus', 'Saving URL and fetching article text…');
  try {
    await submitAssetWithDuplicateCheck(
      '/api/items/url',
      () => ({
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({url})
      }),
      'Unable to save URL.',
      {
        onStatusMsg: (msg, isErr) => setStatus('noteStatus', msg, isErr),
        onSaved: async item => {
          if (input.value.trim() === url) input.value = '';
          setStatus(
            'noteStatus',
            item.processing_status === 'ready'
              ? 'URL saved and processed.'
              : `URL saved but processing failed: ${item.error_message || 'unknown error'}`,
            item.processing_status !== 'ready'
          );
          await loadNotes();
          await loadLatestAnalysis();
          await loadDashboard();
          afterCapture(item);
        }
      }
    );
  } catch (err) {
    setStatus('noteStatus', (err && err.message) || 'We could not save that URL.', true);
  } finally {
    setButtonBusy('addUrlButton', false, 'Saving…', 'Save link');
  }
}

function esc(str) {
  return String(str ?? '').replace(/[&<>'"]/g, tag => ({
    '&':'&amp;', '<':'&lt;', '>':'&gt;', "'":'&#39;', '"':'&quot;'
  }[tag]));
}

// Buttons made in JS get an icon from their label (see the [data-icon] styles).
const ACTION_ICONS = {
  'Edit': 'pencil', 'Edit transcript': 'pencil', 'Edit OCR text': 'pencil',
  'Delete': 'trash', 'Retry': 'refresh', 'Save': 'check', 'Save transcript': 'check', 'Save OCR text': 'check',
  'Cancel': 'x', 'Dismiss': 'x', 'Reopen': 'undo', 'Snooze 1 day': 'clock',
  'Confirm date': 'calendar-check', 'Preview calendar': 'calendar', 'Confirm (mock only)': 'check'
};

function actionButton(label, className, onClick) {
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = label;
  if (ACTION_ICONS[label]) button.dataset.icon = ACTION_ICONS[label];
  button.className = className;
  button.addEventListener('click', onClick);
  return button;
}

function captureTypeLabel(itemType) {
  if (itemType === 'pdf') return 'PDF';
  if (itemType === 'image') return 'Image';
  if (itemType === 'voice') return 'Voice';
  if (itemType === 'url') return 'URL';
  return 'Item';
}

const KIND_LABEL = {text: 'Note', url: 'Link', pdf: 'PDF', image: 'Image', voice: 'Voice'};

// Exact dates: "Fri, 30 Oct 2026" for a day, "30 Oct 2026, 4:05 pm" for a moment
function exactDay(iso) {
  if (!iso) return '';
  const day = new Date(`${String(iso).slice(0, 10)}T00:00:00`);
  if (Number.isNaN(day.getTime())) return String(iso);
  return day.toLocaleDateString(undefined, {weekday: 'short', day: 'numeric', month: 'short', year: 'numeric'});
}

function exactMoment(iso) {
  const when = new Date(iso);
  if (Number.isNaN(when.getTime())) return '';
  return when.toLocaleString(undefined, {day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit'});
}

function savedSort(key, fallback, allowed) {
  try { const v = localStorage.getItem(key); return allowed.includes(v) ? v : fallback; } catch { return fallback; }
}

// Read a sort picker, restoring the remembered choice the first time (lists can load before the pickers are wired)
function sortValue(id, key, fallback, allowed) {
  const el = document.getElementById(id);
  if (!el) return fallback;
  if (!el.dataset.ready) { el.value = savedSort(key, fallback, allowed); el.dataset.ready = '1'; }
  return el.value;
}
const ITEM_SORTS = ['newest', 'oldest', 'edited'];
const TASK_SORTS = ['due', 'priority', 'newest', 'oldest'];
const TASK_PRIORITIES = ['all', 'High', 'Medium', 'Low'];

function timeAgo(iso) {
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return '';
  const seconds = Math.max(0, (Date.now() - then.getTime()) / 1000);
  if (seconds < 60) return 'just now';
  const units = [[60, 'm'], [3600, 'h'], [86400, 'd'], [604800, 'w']];
  let label = 'm';
  let value = seconds / 60;
  for (const [size, unit] of units) {
    if (seconds >= size) { label = unit; value = seconds / size; }
  }
  if (seconds >= 2629800) return then.toLocaleDateString(undefined, {day: 'numeric', month: 'short', year: 'numeric'});
  return `${Math.floor(value)}${label} ago`;
}

// ---- Checklists inside notes: "- [ ] milk" becomes a box you can tick ----
const CHECK_LINE = /^(\s*[-*]\s+)\[( |x|X)\]\s+(.*)$/;

function renderChecklist(note, title) {
  const lines = (note.raw_text || '').split('\n');
  const start = title ? 1 : 0;
  if (!lines.slice(start).some(line => CHECK_LINE.test(line))) return null;
  const list = document.createElement('div');
  list.className = 'checklist';
  lines.slice(start).forEach((line, offset) => {
    const index = start + offset;
    const match = line.match(CHECK_LINE);
    if (!match) {
      if (line.trim()) {
        const p = document.createElement('p');
        p.className = 'note-excerpt';
        p.textContent = line.trim();
        list.append(p);
      }
      return;
    }
    const row = document.createElement('label');
    row.className = 'cl-item' + (match[2].toLowerCase() === 'x' ? ' is-done' : '');
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.checked = match[2].toLowerCase() === 'x';
    box.setAttribute('aria-label', match[3]);
    const mark = document.createElement('span');
    mark.className = 'box';
    mark.innerHTML = TASK_CHECK_ICON;
    const label = document.createElement('span');
    label.className = 'cl-text';
    label.textContent = match[3];
    row.append(box, mark, label);
    box.addEventListener('change', () => toggleChecklistLine(note, index, box, row));
    list.append(row);
  });
  return list;
}

async function toggleChecklistLine(note, index, box, row) {
  const lines = (note.raw_text || '').split('\n');
  const match = (lines[index] || '').match(CHECK_LINE);
  if (!match) return;
  const done = box.checked;
  row.classList.toggle('is-done', done);
  lines[index] = `${match[1]}[${done ? 'x' : ' '}] ${match[3]}`;
  const next = lines.join('\n');
  try {
    const updated = await fetchJson(`/api/items/${note.id}`, {
      method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({raw_text: next})
    }, 'Unable to update this checklist.');
    note.raw_text = updated.raw_text;
    note.updated_at = updated.updated_at;
    if (window.lifeInboxHaptic) window.lifeInboxHaptic('soft');
  } catch {
    box.checked = !done;
    row.classList.toggle('is-done', !done);
    setStatus('noteStatus', 'We could not update that checklist. Please try again.', true);
  }
}

const ASK_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/></svg>';
const TUNE_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/></svg>';

function iconActionButton(label, svg, onClick) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'secondary ic-btn';
  button.innerHTML = svg;
  button.title = label;
  button.setAttribute('aria-label', label);
  button.addEventListener('click', event => { event.stopPropagation(); onClick(); });
  return button;
}

// ---- Ask about one item ----
let askScope = null;
function setAskScope(scope) {
  askScope = scope;
  const box = document.getElementById('askScope');
  const input = document.getElementById('askQuestion');
  if (scope) {
    box.querySelector('.ask-scope-text').textContent = `Asking only about “${scope.title}”`;
    input.placeholder = 'What would you like to know about this?';
  } else {
    input.placeholder = 'What did I plan about car insurance?';
  }
  box.hidden = !scope;
}

function openAskAbout(note) {
  setAskScope({id: note.id, title: pinTitle(note).slice(0, 60)});
  location.hash = '#ask';
  setTimeout(() => document.getElementById('askQuestion').focus(), 350);
}
document.getElementById('askScopeClear').addEventListener('click', () => setAskScope(null));

// ---- Adjust topic, priority and tags on one item ----
let openTuneEl = null;
function closeTuneMenu() {
  if (!openTuneEl) return;
  const el = openTuneEl;
  openTuneEl = null;
  el.classList.add('out');
  setTimeout(() => el.remove(), 220);
}
document.addEventListener('click', event => {
  if (openTuneEl && !openTuneEl.contains(event.target) && !event.target.closest('.ic-btn')) closeTuneMenu();
});
document.addEventListener('keydown', event => { if (event.key === 'Escape') closeTuneMenu(); });

async function openTuneMenu(note, button) {
  if (openTuneEl) { closeTuneMenu(); return; }
  const menu = document.createElement('div');
  menu.className = 'tune-menu';
  menu.innerHTML = '<p class="tune-note muted">Loading…</p>';
  document.body.append(menu);
  const rect = button.getBoundingClientRect();
  menu.style.left = `${Math.max(12, Math.min(rect.left - 100, window.innerWidth - 332))}px`;
  openTuneEl = menu;
  const place = () => {
    const below = rect.bottom + 8;
    menu.style.top = `${below + menu.offsetHeight > window.innerHeight ? Math.max(12, rect.top - menu.offsetHeight - 8) : below}px`;
  };
  place();
  let insight;
  let topics = [];
  try {
    [insight, topics] = await Promise.all([
      fetchJson(`/api/items/${note.id}/insight`, undefined, 'none'),
      fetchJson('/api/topics', undefined, 'topics')
    ]);
  } catch {
    menu.innerHTML = '<p class="tune-note">Run <b>Organize</b> first. Once your inbox has been analysed, you can adjust the topic, priority and tags here.</p>';
    place();
    return;
  }
  menu.innerHTML = `
    <label><span>Topic</span><select class="t-topic"><option value="">Automatic</option>${topics.map(t => `<option value="${t.id}">${esc(t.name)}</option>`).join('')}</select></label>
    <label><span>Priority</span><select class="t-prio"><option value="">Automatic</option><option>High</option><option>Medium</option><option>Low</option></select></label>
    <label><span>Tags</span><input class="t-tags" type="text" maxlength="120" placeholder="insurance, family" /></label>
    <div class="tune-actions"><button type="button" class="ghost t-reset">Reset to automatic</button><button type="button" class="secondary t-save">Save</button></div>`;
  const topicSel = menu.querySelector('.t-topic');
  const prioSel = menu.querySelector('.t-prio');
  const tagsInput = menu.querySelector('.t-tags');
  topicSel.value = insight.user_topic_id ? String(insight.user_topic_id) : '';
  prioSel.value = insight.user_priority || '';
  tagsInput.value = (insight.user_tags || []).join(', ');
  place();
  const send = async body => fetchJson(`/api/items/${note.id}/insight`, {
    method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
  }, 'Unable to save.');
  menu.querySelector('.t-save').addEventListener('click', async () => {
    try {
      const wasSet = {topic: Boolean(insight.user_topic_id), prio: Boolean(insight.user_priority), tags: Boolean(insight.user_tags && insight.user_tags.length)};
      const clearing = (wasSet.topic && !topicSel.value) || (wasSet.prio && !prioSel.value) || (wasSet.tags && !tagsInput.value.trim());
      if (clearing) await send({clear_overrides: true});
      const body = {};
      if (topicSel.value) body.user_topic_id = Number(topicSel.value);
      if (prioSel.value) body.user_priority = prioSel.value;
      const tags = tagsInput.value.split(',').map(t => t.trim()).filter(Boolean).slice(0, 12);
      if (tags.length) body.user_tags = tags;
      if (Object.keys(body).length) await send(body);
      closeTuneMenu();
      setStatus('noteStatus', 'Saved. Your choices come before the automatic ones.');
      loadDashboard();
    } catch { setStatus('noteStatus', 'We could not save those changes.', true); }
  });
  menu.querySelector('.t-reset').addEventListener('click', async () => {
    try { await send({clear_overrides: true}); closeTuneMenu(); setStatus('noteStatus', 'Back to automatic.'); loadDashboard(); }
    catch { setStatus('noteStatus', 'We could not reset that.', true); }
  });
}

const PIN_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 4h6M10 4v6l-3 4h10l-3-4V4M12 14v7"/></svg>';

// Where a card belongs: pinned first, then oldest first (the same order the server uses)
function noteSlot(grid, root, pinned) {
  const id = Number(root.dataset.noteId);
  const others = Array.from(grid.querySelectorAll(':scope > .note')).filter(el => el !== root && el.style.display !== 'none');
  for (const el of others) {
    const elPinned = el.classList.contains('is-pinned');
    const elId = Number(el.dataset.noteId);
    if (pinned) {
      if (!elPinned || elId > id) return el;
    } else if (!elPinned && elId > id) {
      return el;
    }
  }
  return null;
}

// Pinned notes on the Capture screen: a quiet row of shortcuts
function pinTitle(item) {
  if (item.item_type === 'text') {
    const {title, body} = splitNoteText(item.raw_text);
    return title || body.split('\n')[0].replace(CHECK_LINE, '$3') || 'Note';
  }
  if (item.item_type === 'voice' && isPlaceholderTitle(item.title, item.original_filename)) return 'Voice note';
  return item.title || item.original_filename || item.source_url || KIND_LABEL[item.item_type] || 'Item';
}

async function loadPinnedStrip() {
  const strip = document.getElementById('pinnedStrip');
  if (!strip) return;
  try {
    const items = await fetchJson('/api/items?pinned=true&limit=4', undefined, 'Unable to load pinned items.');
    strip.replaceChildren();
    if (!items.length) { strip.hidden = true; return; }
    const label = document.createElement('div');
    label.className = 'pinned-label';
    label.innerHTML = `${PIN_ICON}<span>Pinned</span>`;
    const row = document.createElement('div');
    row.className = 'pinned-row';
    items.forEach((item, index) => {
      const card = document.createElement('button');
      card.type = 'button';
      card.className = 'pin-card';
      card.dataset.kind = item.item_type;
      card.style.setProperty('--i', String(index));
      card.innerHTML = '<i class="dot" aria-hidden="true"></i><span></span>';
      card.querySelector('span').textContent = pinTitle(item);
      card.addEventListener('click', () => {
        document.getElementById('pinnedFilter').value = 'true';
        updateUrl({pinned: 'true'});
        paintSmartChips();
        location.hash = '#library';
        loadNotes();
      });
      row.append(card);
    });
    strip.append(label, row);
    strip.hidden = false;
  } catch { /* the strip is a convenience; stay quiet */ }
}

async function togglePin(note, root, paint) {
  if (root.dataset.pinBusy) return;
  const wantPinned = !root.classList.contains('is-pinned');
  root.dataset.pinBusy = '1';
  const grid = root.parentElement;
  // Show the change straight away: the icon fills, then the card glides to its new place
  root.classList.toggle('is-pinned', wantPinned);
  paint();
  if (grid) flipLayout(grid, () => grid.insertBefore(root, noteSlot(grid, root, wantPinned)));
  if (window.lifeInboxHaptic) window.lifeInboxHaptic('soft');
  try {
    await fetchJson(`/api/items/${note.id}/${wantPinned ? 'pin' : 'unpin'}`, {method: 'POST'}, 'Unable to change the pin.');
    loadPinnedStrip();
  } catch {
    root.classList.toggle('is-pinned', !wantPinned);
    paint();
    if (grid) flipLayout(grid, () => grid.insertBefore(root, noteSlot(grid, root, !wantPinned)));
    setStatus('noteStatus', 'We could not change the pin. Please try again.', true);
  } finally {
    delete root.dataset.pinBusy;
  }
}

// ---- Voice notes: a small custom player (play, a scrubbable line, the time) instead of the browser's grey control ----
const VP_PLAY = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13l11-6.5z"/></svg>';
const VP_PAUSE = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7.5 5h3v14h-3zM13.5 5h3v14h-3z"/></svg>';

function voicePlayerHtml(note) {
  return `<div class="vplayer">
    <button type="button" class="vp-play" aria-label="Play voice note">${VP_PLAY}</button>
    <div class="vp-track" role="slider" tabindex="0" aria-label="Position" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><i class="vp-fill"></i></div>
    <span class="vp-eq" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></span>
    <span class="vp-time">0:00</span>
    <audio preload="metadata" src="/api/items/${note.id}/file"></audio>
  </div>`;
}

function clockTime(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return '0:00';
  const s = Math.floor(seconds);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

function wireVoicePlayer(scope) {
  const box = scope.querySelector('.vplayer');
  if (!box) return;
  const audio = box.querySelector('audio');
  const play = box.querySelector('.vp-play');
  const track = box.querySelector('.vp-track');
  const fill = box.querySelector('.vp-fill');
  const time = box.querySelector('.vp-time');
  const known = () => Number.isFinite(audio.duration) && audio.duration > 0;
  const paint = () => {
    const ratio = known() ? audio.currentTime / audio.duration : 0;
    fill.style.transform = `scaleX(${Math.min(1, ratio)})`;
    track.setAttribute('aria-valuenow', String(Math.round(ratio * 100)));
    time.textContent = audio.paused && audio.currentTime === 0 && known() ? clockTime(audio.duration) : clockTime(audio.currentTime);
  };
  audio.addEventListener('loadedmetadata', () => {
    // Recordings from the browser often report no length until read once; ask for it by seeking far ahead
    if (!known()) {
      const restore = () => { audio.removeEventListener('timeupdate', restore); audio.currentTime = 0; paint(); };
      audio.addEventListener('timeupdate', restore);
      audio.currentTime = 1e7;
    }
    paint();
  });
  audio.addEventListener('durationchange', () => {
    paint();
  });
  // timeupdate only fires about four times a second, which made the line jump; while playing, follow every frame
  let raf = 0;
  const follow = () => { paint(); if (!audio.paused) raf = requestAnimationFrame(follow); };
  audio.addEventListener('playing', () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(follow); });
  audio.addEventListener('pause', () => { cancelAnimationFrame(raf); paint(); });
  audio.addEventListener('seeked', paint);
  audio.addEventListener('timeupdate', () => { if (audio.paused) paint(); });
  let analyser = null;
  let stopMeter = null;
  audio.addEventListener('play', () => {
    box.classList.add('is-playing'); play.innerHTML = VP_PAUSE; play.setAttribute('aria-label', 'Pause voice note');
    const ctx = audioContext();
    if (ctx && !analyser) {
      try {
        analyser = ctx.createAnalyser();
        analyser.fftSize = 256;
        analyser.smoothingTimeConstant = 0.55;
        const source = ctx.createMediaElementSource(audio);
        source.connect(analyser);
        analyser.connect(ctx.destination);
      } catch { analyser = null; }
    }
    if (analyser) {
      stopMeter = runLevelMeter(analyser, [...box.querySelectorAll('.vp-eq i')], (level) => {
        box.style.setProperty('--vp-level', Math.min(1, level * 1.8).toFixed(3));
      });
    }
  });
  audio.addEventListener('pause', () => {
    box.classList.remove('is-playing'); play.innerHTML = VP_PLAY; play.setAttribute('aria-label', 'Play voice note');
    if (stopMeter) { stopMeter(); stopMeter = null; }
  });
  audio.addEventListener('ended', () => { audio.currentTime = 0; paint(); });
  play.addEventListener('click', (e) => {
    e.stopPropagation();
    if (audio.paused) {
      document.querySelectorAll('.vplayer audio').forEach(other => { if (other !== audio) other.pause(); });
      audio.play().catch(() => setStatus('noteStatus', 'This recording could not be played.', true));
    } else {
      audio.pause();
    }
  });
  const seek = (clientX) => {
    if (!known()) return;
    const r = track.getBoundingClientRect();
    audio.currentTime = Math.max(0, Math.min(1, (clientX - r.left) / r.width)) * audio.duration;
    paint();
  };
  track.addEventListener('click', (e) => { e.stopPropagation(); seek(e.clientX); });
  track.addEventListener('keydown', (e) => {
    if (!known()) return;
    if (e.key === 'ArrowRight') { audio.currentTime = Math.min(audio.duration, audio.currentTime + 5); e.preventDefault(); }
    if (e.key === 'ArrowLeft') { audio.currentTime = Math.max(0, audio.currentTime - 5); e.preventDefault(); }
    if (e.key === ' ' || e.key === 'Enter') { play.click(); e.preventDefault(); }
  });
}

// ---- Card helpers: a readable title, and one quiet line for where the item came from ----
// Titles the app made up while it had nothing better ("[Voice note — transcript pending] Filename: …", "recording-123")
function isPlaceholderTitle(title, filename) {
  const t = String(title || '').trim();
  if (!t) return true;
  if (t.startsWith('[') || /transcript pending|^filename:/i.test(t) || /^recording[-_ ]?\d+/i.test(t)) return true;
  const base = String(filename || '').replace(/\.[a-z0-9]{2,5}$/i, '');
  return Boolean(base) && t.includes(base);
}

function clusterRowTitle(n) {
  return /^\[voice note/i.test(String(n.title || '').trim()) ? 'Voice note' : n.title;
}

// A cluster row: a note's own title on its line and a short preview under it, never run together
// into one sentence ("Reading list Rohan recommended…"). A note without a title shows its text.
function clusterRowHtml(n) {
  const {title, body} = splitNoteText(String(clusterRowTitle(n) || ''));
  if (title && body) return `<b class="rt-head">${esc(title)}</b><span class="rt-body">${esc(body)}</span>`;
  return `<span class="rt-body rt-only">${esc(body || title)}</span>`;
}

function hostOf(url) {
  try { return new URL(url).hostname.replace(/^www\./, ''); } catch { return ''; }
}

function prettyFileName(name) {
  const base = String(name || '').replace(/\.[a-z0-9]{2,5}$/i, '').replace(/[-_]+/g, ' ').trim();
  return base ? base.charAt(0).toUpperCase() + base.slice(1) : '';
}

// The stored title is often just the first words of the text cut off ("…lower bu..."); prefer the file's name then
function cardTitle(note, body, fallback) {
  let stored = (note.title || '').trim();
  if (stored.startsWith('[')) stored = '';  // "[AI description …]" is the app's own text, never a title
  const core = stored.replace(/(\.\.\.|…)$/, '');
  const truncatedCopy = stored && core !== stored && body && body.startsWith(core);
  if (stored && !truncatedCopy) return stored;
  return prettyFileName(note.original_filename) || stored || fallback;
}

function sourceLine(label, href, action) {
  const open = href ? `<a class="ns-open" href="${esc(href)}" target="_blank" rel="noopener">${esc(action)}<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 16L16 8M9 8h7v7"/></svg></a>` : '';
  return `<div class="note-source"><span class="ns-name">${esc(label)}</span>${open}</div>`;
}

// ---- Library tiles: one size, only what helps you find a note. Open one to see everything. ----
const TILE_KIND = {text: 'Note', url: 'Link', pdf: 'PDF', image: 'Image', voice: 'Voice'};
const KIND_ICON = {text: 'note', url: 'link', pdf: 'file', image: 'image', voice: 'mic'};

function tileDay(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const same = d.getFullYear() === new Date().getFullYear();
  const label = d.toLocaleDateString(undefined, same ? {day: 'numeric', month: 'short'} : {day: 'numeric', month: 'short', year: 'numeric'});
  const friendly = friendlyDate(iso);
  return friendly === 'Today' || friendly === 'Yesterday' ? friendly : label;
}

function tileContent(note) {
  const own = value => (value || '').split('[AI description')[0].trim();
  if (note.item_type === 'url') {
    const host = hostOf(note.source_url);
    const body = own(note.extracted_text || note.raw_text);
    return {title: note.title && !note.title.startsWith('[') ? note.title : (host || 'Saved link'), line: host, body};
  }
  if (note.item_type === 'pdf') {
    const body = own(note.extracted_text || note.raw_text);
    return {title: cardTitle(note, body, 'PDF document'), line: '', body};
  }
  if (note.item_type === 'image') {
    const ocr = own(note.extracted_text);
    return {title: cardTitle(note, ocr, 'Image'), line: '', body: ocr, thumb: note.storage_path ? `/api/items/${note.id}/file?variant=thumb` : ''};
  }
  if (note.item_type === 'voice') {
    const title = isPlaceholderTitle(note.title, note.original_filename) ? 'Voice note' : note.title;
    return {title, line: '', body: (note.extracted_text || '').trim() || 'No transcript yet'};
  }
  const {title, body} = splitNoteText(note.raw_text);
  return {title: title || '', line: '', body: title ? body : own(note.raw_text)};
}

function renderNoteTile(note) {
  const c = tileContent(note);
  const tile = document.createElement('article');
  tile.className = `note note-tile${note.pinned ? ' is-pinned' : ''}`;
  tile.dataset.noteId = String(note.id);
  tile._classificationNote = note;
  tile.dataset.kind = note.item_type || 'text';
  tile.tabIndex = 0;
  tile.setAttribute('role', 'button');
  const failed = note.processing_status === 'failed';
  const busy = note.processing_status && note.processing_status !== 'ready' && !failed;
  const tag = failed ? 'Needs a retry' : busy ? 'Processing' : note.outdated ? 'Outdated' : '';
  const hasTitle = Boolean(c.title);
  tile.innerHTML = `
    <div class="tile-top"><span class="note-kind kind-${esc(note.item_type || 'text')}"><i class="kind-ic" data-icon="${KIND_ICON[note.item_type] || 'note'}" aria-hidden="true"></i>${esc(TILE_KIND[note.item_type] || 'Item')}</span>${note.pinned ? `<span class="tile-pin" aria-label="Pinned">${PIN_ICON}</span>` : ''}${c.thumb ? `<button type="button" class="ghost tile-thumb" data-image-id="${Number(note.id)}" aria-label="View image: ${esc(c.title || 'image')}"><img loading="lazy" decoding="async" src="${esc(c.thumb)}" alt="" /></button>` : ''}</div>
    ${hasTitle ? `<h3 class="tile-title">${esc(c.title)}</h3>` : ''}
    ${c.line ? `<div class="tile-line">${esc(c.line)}</div>` : ''}
    ${c.body ? `<p class="tile-body${hasTitle ? '' : ' no-title'}">${esc(c.body.slice(0, 220))}</p>` : ''}
    <div class="tile-foot"><span>${esc(tileDay(note.created_at))}</span>${tag ? `<span class="tile-tag">${esc(tag)}</span>` : note.match_reasons && note.match_reasons.length ? `<span class="tile-tag">Matched by meaning</span>` : ''}</div>`;
  const meaning = document.createElement('span');
  meaning.className = 'capture-classification capture-classification-label';
  meaning.textContent = classificationLabel(note.classification);
  tile.querySelector('.tile-foot').append(meaning);
  watchCaptureClassification(note);
  const open = () => openNoteSheet(note, tile);
  tile.addEventListener('click', e => {
    const pic = e.target.closest('.tile-thumb');
    if (pic) { e.stopPropagation(); openImageViewer(Number(pic.dataset.imageId), pic); return; }
    open();
  });
  tile.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } });
  return tile;
}

// ---- Opening a note: it grows out of its tile into the full card (read it, edit it, delete it) ----
let noteSheet = null;

// Opens from anywhere (a Library tile, a cluster row, a task's source): it grows from what was clicked.
function openNoteSheet(note, origin) {
  if (noteSheet) return;
  const tile = origin && origin.classList && origin.classList.contains('note-tile')
    ? origin
    : document.querySelector(`#notes .note-tile[data-note-id="${Number(note.id)}"]`);
  const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const overlay = document.createElement('div');
  overlay.className = 'note-sheet';
  overlay.setAttribute('role', 'dialog');
  overlay.setAttribute('aria-modal', 'true');
  overlay.setAttribute('aria-label', 'Note details');
  const panel = document.createElement('div');
  panel.className = 'note-sheet-panel';
  const full = renderNote(note);
  full.classList.add('in-sheet');
  const close = document.createElement('button');
  close.type = 'button';
  close.className = 'sheet-close secondary';
  close.setAttribute('aria-label', 'Close');
  close.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7L7 17"/></svg>';
  panel.append(close, full);
  overlay.append(panel);
  document.body.append(overlay);
  document.documentElement.classList.add('sheet-open');
  noteSheet = {overlay, note, tile};

  // Grow from the tile's place to the centre; fade the backdrop. (Transforms only, so it stays smooth.)
  if (!reduced) {
    const from = (origin || panel).getBoundingClientRect(), to = panel.getBoundingClientRect();
    const dx = from.left + from.width / 2 - (to.left + to.width / 2), dy = from.top + from.height / 2 - (to.top + to.height / 2);
    const sx = Math.min(1, from.width / to.width), sy = Math.min(1, from.height / to.height);
    overlay.animate([{opacity: 0}, {opacity: 1}], {duration: 260, easing: 'ease-out'});
    panel.animate([
      {transform: `translate(${dx}px, ${dy}px) scale(${Math.max(sx, 0.6)}, ${Math.max(sy, 0.6)})`, opacity: 0},
      {transform: 'none', opacity: 1}
    ], {duration: 420, easing: 'cubic-bezier(0.16, 1, 0.3, 1)'});
  }

  // If the note is deleted from here (it can be undone for a few seconds), the sheet closes and the tile steps aside.
  const watch = new MutationObserver(() => {
    const root = panel.querySelector('.note');
    if (!root) { closeNoteSheet({gone: true}); return; }
    if (tile) tile.style.display = root.classList.contains('note-out') || root.style.display === 'none' ? 'none' : '';
    if (root.classList.contains('note-out')) closeNoteSheet({gone: true});
  });
  watch.observe(panel, {childList: true, subtree: true, attributes: true, attributeFilter: ['class', 'style']});
  noteSheet.watch = watch;

  overlay.addEventListener('mousedown', e => { if (e.target === overlay) closeNoteSheet(); });
  close.addEventListener('click', () => closeNoteSheet());
  // Capture phase: decided before the editor (if one is open on top) handles the same Escape.
  noteSheet.onKey = e => { if (e.key === 'Escape' && !document.querySelector('.editor-dialog, .img-viewer, .pick-layer')) closeNoteSheet(); };
  document.addEventListener('keydown', noteSheet.onKey, true);
  close.focus({preventScroll: true});
}

// ---- Image viewer: the real uploaded image, at its own shape. ←/→ step through the images in
// the Library, Escape or a click outside closes it, and the page behind stays still.
let imageViewer = null;

function libraryImages() {
  return (itemPagination.loadedItems || []).filter(n => n.item_type === 'image' && n.storage_path);
}

function openImageViewer(id, origin) {
  if (imageViewer) return;
  let list = libraryImages();
  if (!list.some(n => n.id === id)) list = [{id, title: 'Image'}];
  let index = Math.max(0, list.findIndex(n => n.id === id));
  const overlay = document.createElement('div');
  overlay.className = 'img-viewer';
  overlay.setAttribute('role', 'dialog');
  overlay.setAttribute('aria-modal', 'true');
  overlay.innerHTML = `
    <figure class="iv-frame"><img class="iv-img" alt="" /><figcaption class="iv-cap"></figcaption></figure>
    <button type="button" class="iv-btn iv-close secondary" aria-label="Close"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7L7 17"/></svg></button>
    ${list.length > 1 ? `<button type="button" class="iv-btn iv-prev secondary" aria-label="Previous image"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 6l-6 6 6 6"/></svg></button>
    <button type="button" class="iv-btn iv-next secondary" aria-label="Next image"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6"/></svg></button>` : ''}`;
  const img = overlay.querySelector('.iv-img');
  const cap = overlay.querySelector('.iv-cap');
  const show = i => {
    index = (i + list.length) % list.length;
    const item = list[index];
    const name = item.title && !String(item.title).startsWith('[') ? item.title : prettyFileName(item.original_filename) || 'Image';
    img.src = `/api/items/${item.id}/file`;
    img.alt = name;
    cap.textContent = list.length > 1 ? `${name} · ${index + 1} of ${list.length}` : name;
    overlay.setAttribute('aria-label', name);
  };
  const close = () => {
    if (!imageViewer) return;
    document.removeEventListener('keydown', onKey, true);
    imageViewer = null;
    if (!noteSheet) document.documentElement.classList.remove('sheet-open');
    const done = () => overlay.remove();
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) done();
    else {
      overlay.animate([{opacity: 1}, {opacity: 0}], {duration: 180, easing: 'ease-in', fill: 'forwards'}).finished.then(done, done);
      setTimeout(done, 240);  // a hidden tab can pause animations; never leave the overlay behind
    }
    if (origin && origin.focus) origin.focus({preventScroll: true});
  };
  const onKey = e => {
    if (e.key === 'Escape') { e.stopPropagation(); close(); }
    else if (e.key === 'ArrowRight' && list.length > 1) show(index + 1);
    else if (e.key === 'ArrowLeft' && list.length > 1) show(index - 1);
  };
  overlay.addEventListener('click', e => {
    if (e.target.closest('.iv-close')) close();
    else if (e.target.closest('.iv-next')) show(index + 1);
    else if (e.target.closest('.iv-prev')) show(index - 1);
    else if (!e.target.closest('.iv-img')) close();
  });
  document.addEventListener('keydown', onKey, true);
  show(index);
  document.body.append(overlay);
  document.documentElement.classList.add('sheet-open');
  imageViewer = {close};
  if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
    overlay.animate([{opacity: 0}, {opacity: 1}], {duration: 220, easing: 'ease-out'});
    overlay.querySelector('.iv-frame').animate([{transform: 'scale(0.96)'}, {transform: 'none'}], {duration: 320, easing: 'cubic-bezier(0.16, 1, 0.3, 1)'});
  }
  overlay.querySelector('.iv-close').focus({preventScroll: true});
}

// Any image link in a note card opens the viewer (a modifier-click still opens the file in a tab).
document.addEventListener('click', e => {
  const link = e.target.closest('a.thumb-link[data-image-id]');
  if (!link || e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
  e.preventDefault();
  openImageViewer(Number(link.dataset.imageId), link);
});

async function openNoteById(id, origin) {
  try {
    const r = await fetch(`/api/items/${Number(id)}`);
    if (!r.ok) throw new Error();
    openNoteSheet(await r.json(), origin);
  } catch {
    setStatus('noteStatus', 'That note is no longer here.', true);
  }
}

async function closeNoteSheet({gone = false} = {}) {
  if (!noteSheet) return;
  const {overlay, note, tile, watch, onKey} = noteSheet;
  noteSheet = null;
  watch.disconnect();
  document.removeEventListener('keydown', onKey, true);
  if (!imageViewer) document.documentElement.classList.remove('sheet-open');
  const panel = overlay.querySelector('.note-sheet-panel');
  const finish = () => overlay.remove();
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) finish();
  else {
    overlay.animate([{opacity: 1}, {opacity: 0}], {duration: 200, easing: 'ease-in', fill: 'forwards'});
    panel.animate([{transform: 'none', opacity: 1}, {transform: 'scale(0.97)', opacity: 0}], {duration: 200, easing: 'ease-in', fill: 'forwards'}).finished.then(finish, finish);
    setTimeout(finish, 260);  // a hidden tab can pause animations; never leave the overlay behind
  }
  clusterNoteCache.delete(Number(note.id));
  if (gone || !tile) return;
  // Bring the tile up to date with whatever was changed inside (edit, pin, summary, retry).
  try {
    const r = await fetch(`/api/items/${note.id}`);
    if (r.status === 404) { tile.remove(); return; }
    if (!r.ok) return;
    const fresh = await r.json();
    if (fresh.pinned !== note.pinned) { loadNotes(); return; }
    if (tile.isConnected) tile.replaceWith(renderNoteTile(fresh));
  } catch { /* the tile keeps what it had */ }
}

function renderNote(note) {
  const root = document.createElement('div');
  root.className = note.pinned ? 'note is-pinned' : 'note';
  root.dataset.noteId = String(note.id);
  root._classificationNote = note;
  root.dataset.kind = note.item_type || 'text';

  const text = document.createElement('div');
  text.className = 'note-text';
  if (note.item_type === 'url') {
    const host = hostOf(note.source_url);
    const title = note.title || host || 'Saved link';
    const body = (note.extracted_text || note.raw_text || '').trim();
    text.innerHTML = [
      `<strong>${esc(title)}</strong>`,
      sourceLine(host || note.source_url || '', note.source_url, 'Open'),
      body ? `<p class="note-excerpt">${esc(body.slice(0, 400))}</p>` : ''
    ].join('');
  } else if (note.item_type === 'pdf') {
    const body = (note.extracted_text || note.raw_text || '').trim();
    const title = cardTitle(note, body, 'PDF document');
    text.innerHTML = [
      `<strong>${esc(title)}</strong>`,
      sourceLine(note.original_filename || 'PDF', note.storage_path ? `/api/items/${note.id}/file` : '', 'Open'),
      body ? `<p class="note-excerpt">${esc(body.slice(0, 400))}</p>` : ''
    ].join('');
  } else if (note.item_type === 'image') {
    const ocr = (note.extracted_text || '').trim();
    const ai = (note.ai_description || '').trim();
    const title = cardTitle(note, ocr, 'Image');
    const thumb = note.storage_path
      ? `<a class="thumb-link" href="/api/items/${note.id}/file" target="_blank" rel="noopener" data-image-id="${Number(note.id)}"><img class="capture-thumb" src="/api/items/${note.id}/file" alt="${esc(title)}" decoding="async" /></a>`
      : '';
    text.innerHTML = [
      `<strong>${esc(title)}</strong>`,
      thumb,
      ocr ? `<p class="note-excerpt">${esc(ocr.slice(0, 400))}</p>` : '',
      ai ? `<p class="note-ai"><span class="label">AI</span> ${esc(ai.slice(0, 240))}${ai.length > 240 ? '…' : ''}</p>` : ''
    ].join('');
  } else if (note.item_type === 'voice') {
    // People do not need the file name or "extracted" jargon: a clear title, a player, and the words (the date sits in the footer)
    const title = isPlaceholderTitle(note.title, note.original_filename) ? 'Voice note' : note.title;
    const transcript = (note.extracted_text || '').trim();
    text.innerHTML = [
      `<strong>${esc(title)}</strong>`,
      note.storage_path ? voicePlayerHtml(note) : '',
      transcript ? `<p class="voice-transcript">${esc(transcript.slice(0, 320))}${transcript.length > 320 ? '…' : ''}</p>` : ''
    ].join('');
    wireVoicePlayer(text);
  } else {
    const {title, body} = splitNoteText(note.raw_text);
    const checklist = renderChecklist(note, title);
    text.innerHTML = `${title ? `<strong class="note-title">${esc(title)}</strong>` : ''}${checklist ? '' : (body ? `<p class="note-excerpt">${esc(body)}</p>` : '')}`;
    if (checklist) text.append(checklist);
  }

  const summary = note.item_type !== 'image' ? (note.ai_description || '').trim() : '';
  if (summary) {
    // The summary stands in for the long excerpt; the saved original is still there to open or edit.
    if (note.item_type !== 'text') text.querySelectorAll('.note-excerpt, .voice-transcript').forEach(el => el.remove());
    else text.querySelectorAll('.note-excerpt').forEach(el => el.classList.add('is-clamped'));
    const block = document.createElement('div');
    block.className = 'note-summary';
    block.innerHTML = '<span class="ns-label" title="Written automatically from the text. Your original is unchanged.">Summary</span><ul></ul>';
    summary.split('\n').map(l => l.replace(/^-\s*/, '').trim()).filter(Boolean).forEach(line => {
      const li = document.createElement('li');
      li.textContent = line;
      block.querySelector('ul').append(li);
    });
    text.append(block);
  }

  // Update History Timeline for note updates
  if (Array.isArray(note.updates) && note.updates.length > 0) {
    const updatesTimeline = document.createElement('div');
    updatesTimeline.className = 'note-updates-timeline';
    updatesTimeline.innerHTML = `
      <div class="updates-header">
        <span class="updates-title">Updates (${note.updates.length})</span>
      </div>
      <div class="updates-list"></div>
    `;
    const listEl = updatesTimeline.querySelector('.updates-list');
    const UPDATE_TYPE_LABELS = {
      correction: 'Correction',
      conflict_resolution: 'Conflict resolution',
      status_update: 'Status update',
      milestone: 'Milestone',
      progress: 'Progress',
      update: 'Update',
    };
    note.updates.forEach(u => {
      const rawType = String(u.update_type || 'update').toLowerCase();
      const safeClassType = rawType.replace(/[^a-z0-9_-]/g, '') || 'update';
      const typeLabel = UPDATE_TYPE_LABELS[rawType] || u.update_type || 'update';
      const entry = document.createElement('div');
      entry.className = 'update-entry';
      entry.innerHTML = `
        <div class="update-meta">
          <span class="update-type type-${esc(safeClassType)}">${esc(typeLabel)}</span>
          <span class="update-date">${exactMoment(u.created_at)}</span>
        </div>
        <div class="update-content">${esc(u.content)}</div>
        <div class="update-actions">
          <button type="button" class="edit-upd-btn">Edit</button>
          <button type="button" class="delete-upd-btn">Delete</button>
        </div>
      `;
      const editBtn = entry.querySelector('.edit-upd-btn');
      const delBtn = entry.querySelector('.delete-upd-btn');
      editBtn.onclick = () => {
        const newContent = prompt('Edit update content:', u.content);
        if (newContent !== null && newContent.trim() && newContent.trim() !== u.content) {
          fetchJson(`/api/items/${note.id}/updates/${u.id}`, {
            method: 'PUT',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({content: newContent.trim()})
          }).then(updatedUpd => {
            u.content = updatedUpd.content;
            entry.querySelector('.update-content').textContent = updatedUpd.content;
            setStatus('noteStatus', 'Update saved.');
          }).catch(() => setStatus('noteStatus', 'Failed to edit update.', true));
        }
      };
      delBtn.onclick = () => {
        if (confirm('Delete this update?')) {
          fetchJson(`/api/items/${note.id}/updates/${u.id}`, {
            method: 'DELETE'
          }).then(() => {
            entry.remove();
            note.updates = note.updates.filter(x => x.id !== u.id);
            const countEl = updatesTimeline.querySelector('.updates-title');
            if (countEl) countEl.textContent = `Updates (${note.updates.length})`;
            if (note.updates.length === 0) updatesTimeline.remove();
            setStatus('noteStatus', 'Update deleted.');
          }).catch(() => setStatus('noteStatus', 'Failed to delete update.', true));
        }
      };
      listEl.append(entry);
    });
    text.append(updatesTimeline);
  }

  const head = document.createElement('div');
  head.className = 'note-top';
  const notReady = note.processing_status && note.processing_status !== 'ready';
  head.innerHTML = `<span class="note-kind"><i class="dot" aria-hidden="true"></i>${esc(KIND_LABEL[note.item_type] || 'Item')}</span>${notReady ? `<span class="pill ${note.processing_status === 'failed' ? 'high' : 'medium'}">${esc(note.processing_status)}</span>` : ''}`;

  const pin = document.createElement('button');
  pin.type = 'button';
  pin.className = 'pin-btn';
  pin.innerHTML = PIN_ICON;
  const paintPin = () => {
    const on = root.classList.contains('is-pinned');
    pin.setAttribute('aria-pressed', on ? 'true' : 'false');
    pin.setAttribute('aria-label', on ? 'Unpin this item' : 'Pin this item to the top');
    pin.title = on ? 'Unpin' : 'Pin to the top';
  };
  paintPin();
  pin.addEventListener('click', e => {
    e.stopPropagation();
    togglePin(note, root, paintPin);
  });
  head.append(pin);

  const time = document.createElement('div');
  time.className = 'note-time';
  const edited = note.updated_at && note.updated_at !== note.created_at;
  const stamp = edited ? note.updated_at : note.created_at;
  time.title = `${edited ? 'Updated' : 'Saved'} ${timeAgo(stamp)}${edited ? ` · first saved ${exactMoment(note.created_at)}` : ''}`;
  time.textContent = `${edited ? 'Updated' : 'Saved'} ${exactMoment(stamp)}`;

  const actions = document.createElement('div');
  actions.className = 'note-actions';
  actions.append(actionButton(note.is_parked ? 'Unpark' : 'Move to Parking Lot', 'secondary', async () => {
    try {
      await fetchJson(`/api/items/${note.id}/${note.is_parked ? 'unpark' : 'park'}`, {method: 'POST'}, 'Unable to update the Parking Lot.');
      note.is_parked = !note.is_parked;
      setStatus('noteStatus', note.is_parked ? 'Saved to your Parking Lot.' : 'Returned to your Library.');
      if (document.getElementById('parkedFilter').value) loadNotes();
      loadHomeDashboard();
    } catch { setStatus('noteStatus', 'Could not update the Parking Lot.', true); }
  }));

  if (note.item_type === 'text') {
    const editButton = actionButton('Edit', 'secondary', () => {
      showEditNote(note, root);
    });
    const deleteButton = actionButton('Delete', 'danger', () => {
      deleteExistingNote(note, root, editButton, deleteButton);
    });
    const addUpdateBtn = actionButton('Add update', 'secondary', () => {
      let composer = root.querySelector('.note-update-composer');
      if (composer) {
        composer.remove();
        return;
      }
      composer = document.createElement('div');
      composer.className = 'note-update-composer';
      composer.innerHTML = `
        <textarea placeholder="Add a new development, progress, or update…"></textarea>
        <div class="note-update-composer-actions">
          <button type="button" class="btn ghost sm cancel-upd">Cancel</button>
          <button type="button" class="btn primary sm save-upd">Save update</button>
        </div>
      `;
      composer.querySelector('.cancel-upd').onclick = () => composer.remove();
      composer.querySelector('.save-upd').onclick = async () => {
        const area = composer.querySelector('textarea');
        const val = (area.value || '').trim();
        if (!val) {
          area.focus();
          return;
        }
        composer.querySelector('.save-upd').disabled = true;
        composer.querySelector('.save-upd').textContent = 'Saving…';
        try {
          await fetchJson(`/api/items/${note.id}/updates`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({content: val, update_type: 'update'})
          }, 'Unable to save update.');
          composer.remove();
          const fresh = await fetchJson(`/api/items/${note.id}`);
          root.replaceWith(renderNote(fresh));
          setStatus('noteStatus', 'Update attached.');
        } catch (err) {
          setStatus('noteStatus', err.message || 'Failed to save update.', true);
          composer.querySelector('.save-upd').disabled = false;
          composer.querySelector('.save-upd').textContent = 'Save update';
        }
      };
      text.append(composer);
      composer.querySelector('textarea').focus();
    });
    actions.append(addUpdateBtn, editButton, deleteButton);
  } else if (
    ['url', 'pdf', 'image', 'voice'].includes(note.item_type) &&
    note.processing_status === 'failed'
  ) {
    actions.append(
      actionButton('Retry', '', async () => {
        try {
          const updated = await fetchJson(
            `/api/items/${note.id}/retry`,
            {method: 'POST'},
            'Unable to retry capture processing.'
          );
          root.replaceWith(renderNote(updated));
          const label = captureTypeLabel(note.item_type);
          setStatus(
            'noteStatus',
            updated.processing_status === 'ready'
              ? `${label} processed.`
              : `${label} still failed.`
          );
          await loadLatestAnalysis();
          await loadDashboard();
        } catch {
          setStatus('noteStatus', 'Retry failed.', true);
        }
      })
    );
    actions.append(
      actionButton('Delete', 'danger', () => {
        deleteExistingNote(note, root, null, null);
      })
    );
  } else if (
    (note.item_type === 'image' || note.item_type === 'voice') &&
    note.processing_status === 'ready'
  ) {
    actions.append(
      actionButton(
        note.item_type === 'voice' ? (note.extracted_text ? 'Edit transcript' : 'Add transcript') : 'Edit OCR text',
        'secondary',
        () => {
          showEditExtractedText(note, root);
        }
      )
    );
    if (note.item_type === 'voice') {
      const again = actionButton('Transcribe again', 'secondary', async () => {
        again.disabled = true;
        setStatus('noteStatus', 'Transcribing the original audio…');
        try {
          const response = await fetch(`/api/items/${note.id}/transcribe`, {method: 'POST'});
          const body = await response.json().catch(() => ({}));
          if (!response.ok) throw new Error(body.detail || 'Couldn’t transcribe it right now. Your note is unchanged.');
          root.replaceWith(renderNote(body));
          setStatus('noteStatus', 'Transcribed again. The old text is kept in history.');
        } catch (err) {
          again.disabled = false;
          setStatus('noteStatus', err.message, true);
        }
      });
      actions.append(again);
    }
    actions.append(
      actionButton('Delete', 'danger', () => {
        deleteExistingNote(note, root, null, null);
      })
    );
  } else if (note.item_type === 'pdf') {
    actions.append(
      actionButton('Delete', 'danger', () => {
        deleteExistingNote(note, root, null, null);
      })
    );
  } else {
    actions.append(
      actionButton('Delete', 'danger', () => {
        deleteExistingNote(note, root, null, null);
      })
    );
  }

  const sourceText = (note.extracted_text || note.raw_text || '').trim();
  if (note.item_type !== 'image' && note.processing_status === 'ready' && sourceText.length >= SUMMARY_MIN_CHARS) {
    const sumButton = actionButton(summary ? 'Redo summary' : 'Summarize', 'secondary', async () => {
      if (pendingNoteActions.has(note.id)) return;
      pendingNoteActions.add(note.id);
      sumButton.disabled = true;
      root.classList.add('is-summarizing');
      try {
        const updated = await fetchJson(`/api/items/${note.id}/summary`, {method: 'POST'}, 'We could not summarize this right now.');
        flipLayout(root.parentElement, () => { root.replaceWith(renderNote(updated)); });
      } catch (err) {
        sumButton.disabled = false;
        root.classList.remove('is-summarizing');
        setStatus('noteStatus', err.message || 'We could not summarize this right now.', true);
      } finally {
        pendingNoteActions.delete(note.id);
      }
    });
    actions.prepend(sumButton);
  }

  const foot = document.createElement('div');
  foot.className = 'note-foot';
  foot.append(time, actions);
  root.append(head, text);
  if (note.error_message) {
    const failure = document.createElement('div');
    failure.className = 'note-error';
    failure.textContent = note.error_message;
    root.append(failure);
  }
  const doubts = (note.capture_meta && note.capture_meta.doubts) || [];
  if (doubts.length) {
    // Not sure about something? Say so, next to the text it concerns. Facts and guesses stay apart.
    const unsure = document.createElement('div');
    unsure.className = 'note-time';
    unsure.textContent = `Check: ${doubts.join(' ')}`;
    root.append(unsure);
  }
  if (note.outdated) {
    // A newer note cancelled this plan. Your word wins: one click puts it back.
    const stale = document.createElement('div');
    stale.className = 'note-time';
    stale.textContent = note.outdated.by_text
      ? `Outdated · cancelled by your newer note “${note.outdated.by_text}”`
      : 'Outdated · a newer note cancelled this plan';
    const backOn = actionButton('It’s back on', 'secondary', async () => {
      backOn.disabled = true;
      try {
        const updated = await fetchJson(`/api/items/${note.id}/back-on`, {method: 'POST'}, 'Could not update this note.');
        root.replaceWith(renderNote(updated));
        loadAttention({quiet: true});
      } catch (err) {
        backOn.disabled = false;
        setStatus('noteStatus', err.message, true);
      }
    });
    actions.prepend(backOn);
    root.append(stale);
  }
  if (note.match_reasons && note.match_reasons.length) {
    const why = document.createElement('div');
    why.className = 'note-time';
    why.textContent = `Matched by meaning: ${note.match_reasons.join(', ')}`;
    root.append(why);
  }
  root.append(classificationDetails(note), extractionDetails(note), relatedContextDetails(note), foot);
  watchCaptureClassification(note);
  return root;
}


const CAPTURE_TYPES = ['THOUGHT','IDEA','GOAL','TASK','COMMITMENT','DECISION','OBSERVATION','BLOCKER','INFORMATION','MEETING_NOTE','QUESTION','ASPIRATION','REFERENCE','PROJECT_UPDATE','COMPLETED_ACTION','FOLLOW_UP','DEPENDENCY','PREFERENCE','EVENT','REMINDER','GENERAL_NOTE','OTHER'];
const classificationWatches = new Map();
let latestMeaningCaptureId = null;
function classificationLabel(value) {
  if (!value) return 'General note';
  if (!value.primary_type) return ['queued','processing'].includes(value.status) ? 'Understanding…' : 'General note';
  const title = value.primary_type.toLowerCase().replaceAll('_',' ');
  return title.charAt(0).toUpperCase()+title.slice(1)+(value.is_stale?' · Needs refresh':value.status==='uncertain'?' · Uncertain':'')+(value.reminder_intent?' · Reminder intent':'');
}
function classificationDetails(note) {
  const details = document.createElement('details');
  details.className = 'capture-classification';
  const summary = document.createElement('summary');
  summary.textContent = classificationLabel(note.classification) || 'Understand this capture';
  details.append(summary);
  const c = note.classification;
  details.addEventListener('toggle',()=>{if(!details.open&&details.isConnected&&c!==note.classification)details.replaceWith(classificationDetails(note));});
  const explanation = document.createElement('p');
  explanation.textContent = c?.is_stale ? 'The source changed. This previous classification needs review.' : c?.explanation || (c?.status === 'unavailable' ? 'AI is off or not connected. Your original note is saved.' : c?.status === 'failed' ? 'Classification could not complete. Your original note is saved.' : 'Meaning is processed after saving. No tasks or reminders are created by classification.');
  details.append(explanation);
  if (c?.intent_summary) { const p=document.createElement('p');p.textContent=c.intent_summary;details.append(p); }
  if (c?.confidence != null) { const p=document.createElement('p');p.className='note-time';p.textContent=`Model confidence: ${Math.round(c.confidence*100)}% (not measured accuracy)${c.model?' · '+c.model:''}`;details.append(p); }
  if (c?.secondary_types?.length) { const p=document.createElement('p');p.textContent='Also: '+c.secondary_types.map(t=>t.toLowerCase().replaceAll('_',' ')).join(', ');details.append(p); }
  for (const evidence of c?.evidence || []) { const p=document.createElement('p');p.textContent=`“${evidence.text}” → ${evidence.supports.toLowerCase()}`;details.append(p); }
  if (c?.source_version) {
    const label=document.createElement('label');label.textContent='Correct meaning';
    const select=document.createElement('select');select.setAttribute('aria-label','Correct capture meaning');
    for(const type of CAPTURE_TYPES){const option=document.createElement('option');option.value=type;option.textContent=type.toLowerCase().replaceAll('_',' ');option.selected=type===c.primary_type;select.append(option);}
    label.append(select);details.append(label);
    details.append(actionButton('Save meaning','secondary',async()=>{
      try {note.classification=await fetchJson(`/api/items/${note.id}/classification`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({primary_type:select.value,secondary_types:[],source_version:c.source_version})},'Unable to correct meaning.');details.replaceWith(classificationDetails(note));loadNotes();}
      catch(err){explanation.textContent=err.message||'Could not save. Reload this note before retrying.';}
    }));
  }
  details.append(actionButton(c?.status==='failed'?'Retry understanding':'Understand capture','secondary',async()=>{
    try {note.classification=await fetchJson(`/api/items/${note.id}/classification`,{method:'POST'},'Unable to queue classification.');details.replaceWith(classificationDetails(note));watchCaptureClassification(note);}
    catch(err){explanation.textContent=err.message||'Could not queue classification.';}
  }));
  return details;
}
function watchCaptureClassification(note) {
  if (!note?.id || (!['queued','processing'].includes(note.classification?.status)&&!['queued','processing'].includes(note.extraction?.status)) || classificationWatches.has(note.id)) return;
  let attempts=0;
  const tick=async()=>{
    try {
      const value=await fetchJson(`/api/items/${note.id}/classification`,{},'Unable to load meaning.');
      const extracted=await fetchJson(`/api/items/${note.id}/extraction`,{},'Unable to load extracted information.');
      note.classification=value;
      note.extraction=extracted;
      const done = !['queued','processing'].includes(value?.status)&&!['queued','processing'].includes(extracted?.status);
      if (done) {
        try {
          const refreshedItem = await fetchJson(`/api/items/${note.id}`, {}, 'Unable to load connections.');
          note.relationships = refreshedItem.relationships || null;
        } catch {}
      }
      for(const root of document.querySelectorAll(`[data-note-id="${Number(note.id)}"]`)) {
        if(root._classificationNote){root._classificationNote.classification=value;root._classificationNote.extraction=extracted;if(done)root._classificationNote.relationships=note.relationships;}
        for(const section of root.querySelectorAll('.capture-extraction')) {
          if(!section.open)section.replaceWith(extractionDetails(note));
          else section.querySelector('summary').textContent=extractionTitle(extracted);
        }
        for(const el of root.querySelectorAll('.capture-classification')) {
          if(el.tagName==='DETAILS'&&!el.open)el.replaceWith(classificationDetails(note));
          else if(el.tagName==='DETAILS')el.querySelector('summary').textContent=classificationLabel(value);
          else el.textContent=classificationLabel(value);
        }
        if (done) {
          for(const relSec of root.querySelectorAll('.capture-relationships')) {
            if(!relSec.open)relSec.replaceWith(relatedContextDetails(note));
          }
        }
      }
      if(done){
        if(note.id===latestMeaningCaptureId&&value?.primary_type&&document.getElementById('noteStatus')?.textContent==='Note saved.')setStatus('noteStatus',`Note saved · ${classificationLabel(value)}`);
        classificationWatches.delete(note.id);return;
      }
    } catch { classificationWatches.delete(note.id);return; }
    if(++attempts<40)classificationWatches.set(note.id,setTimeout(tick,3000));
    else classificationWatches.delete(note.id);
  };
  classificationWatches.set(note.id,setTimeout(tick,2000));
}

const RELATION_STATUS_OPTIONS = ['ACTIVE', 'RESOLVED', 'SUPERSEDED', 'UNCERTAIN'];

function relTitleSummary(summary) {
  const count = summary?.total || 0;
  if (!count) return 'Related context · None active';
  const parts = [`Related context · ${count}`];
  if (summary.projects?.length) parts.push(summary.projects.slice(0, 2).join(', '));
  if (summary.has_uncertain) parts.push('Uncertain');
  return parts.join(' · ');
}

function buildRelationshipRow(rel, note, details, notice) {
  const li = document.createElement('li');
  li.className = 'rel-row';
  const headline = document.createElement('div');
  headline.className = 'rel-row-head';
  const text = document.createElement('span');
  const typeLabel = String(rel.relation_type || '').toLowerCase().replaceAll('_', ' ');
  text.textContent = `${rel.source_label} → ${rel.target_label}` + (rel.role ? ` (${rel.role})` : '');
  const meta = document.createElement('span');
  meta.className = 'rel-badges';
  const badgeSpecs = [
    [typeLabel, 'type'],
    [String(rel.status || 'ACTIVE').toLowerCase(), `status-${String(rel.status || 'ACTIVE').toLowerCase()}`],
    [rel.user_confirmed ? 'confirmed' : rel.basis === 'inferred' ? 'inferred' : 'from text', rel.user_confirmed ? 'confirmed' : rel.basis === 'inferred' ? 'inferred' : 'explicit'],
  ];
  if (rel.context_project_name) badgeSpecs.push([rel.context_project_name, 'project']);
  if (rel.source_ambiguity === 'unresolved_identity' || rel.target_ambiguity === 'unresolved_identity') {
    badgeSpecs.push(['identity unresolved', 'warn']);
  }
  if (rel.is_stale) badgeSpecs.push(['needs refresh', 'warn']);
  for (const [label, kind] of badgeSpecs) {
    const b = document.createElement('span');
    b.className = `rel-badge rel-badge-${kind}`;
    b.textContent = label;
    meta.append(b);
  }
  headline.append(text, meta);
  li.append(headline);

  if (rel.evidence_excerpt) {
    const ev = document.createElement('p');
    ev.className = 'rel-evidence';
    ev.textContent = `“${rel.evidence_excerpt}”`;
    if (rel.source_item_id && rel.source_item_id !== note.id) {
      const jump = document.createElement('button');
      jump.type = 'button';
      jump.className = 'ghost rel-source-link';
      jump.textContent = rel.source_item_title ? `Source: ${rel.source_item_title}` : `Source #${rel.source_item_id}`;
      jump.addEventListener('click', () => {
        const targetCard = document.querySelector(`[data-note-id="${Number(rel.source_item_id)}"]`);
        if (targetCard) targetCard.scrollIntoView({behavior: 'smooth', block: 'center'});
      });
      ev.append(' ', jump);
    }
    li.append(ev);
  }

  if (rel.history && rel.history.length) {
    const histBox = document.createElement('details');
    histBox.className = 'rel-history';
    const histSum = document.createElement('summary');
    histSum.textContent = `Timeline (${rel.history.length})`;
    histBox.append(histSum);
    const histList = document.createElement('ul');
    for (const h of rel.history) {
      const hLi = document.createElement('li');
      hLi.textContent = `${h.previous_status || 'NEW'} → ${h.new_status}${h.reason ? ` · ${h.reason}` : ''}${h.evidence_excerpt ? ` (“${h.evidence_excerpt}”)` : ''}`;
      histList.append(hLi);
    }
    histBox.append(histList);
    li.append(histBox);
  }

  if (!rel.dismissed && rel.status !== 'INVALIDATED') {
    const controls = document.createElement('div');
    controls.className = 'rel-actions';
    if (!rel.user_confirmed || rel.status === 'UNCERTAIN') {
      controls.append(actionButton('Confirm', 'ghost', async () => {
        try {
          await fetchJson(`/api/relationships/${rel.id}`, {
            method: 'PATCH',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({user_confirmed: true, status: rel.status === 'UNCERTAIN' ? 'ACTIVE' : rel.status}),
          }, 'Unable to confirm connection.');
          const refreshed = await fetchJson(`/api/items/${note.id}`, {}, 'Unable to refresh item.');
          note.relationships = refreshed.relationships || null;
          details.replaceWith(relatedContextDetails(note, {open: true}));
        } catch (err) {
          notice.textContent = err.message || 'Could not confirm connection.';
        }
      }));
    }

    const editBox = document.createElement('div');
    editBox.className = 'rel-edit-box';
    editBox.hidden = true;
    const statusSel = document.createElement('select');
    statusSel.setAttribute('aria-label', 'Connection status');
    for (const st of RELATION_STATUS_OPTIONS) {
      const opt = document.createElement('option');
      opt.value = st;
      opt.textContent = st;
      opt.selected = st === rel.status;
      statusSel.append(opt);
    }
    const roleInput = document.createElement('input');
    roleInput.type = 'text';
    roleInput.placeholder = 'Role (optional)';
    roleInput.value = rel.role || '';
    const targetInput = document.createElement('input');
    targetInput.type = 'text';
    targetInput.placeholder = 'Target';
    targetInput.value = rel.target_label || '';
    editBox.append(
      statusSel,
      roleInput,
      targetInput,
      actionButton('Save', 'secondary', async () => {
        try {
          await fetchJson(`/api/relationships/${rel.id}`, {
            method: 'PATCH',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
              status: statusSel.value,
              role: roleInput.value.trim() || null,
              target_label: targetInput.value.trim() || rel.target_label,
            }),
          }, 'Unable to update connection.');
          const refreshed = await fetchJson(`/api/items/${note.id}`, {}, 'Unable to refresh item.');
          note.relationships = refreshed.relationships || null;
          details.replaceWith(relatedContextDetails(note, {open: true}));
        } catch (err) {
          notice.textContent = err.message || 'Could not update connection.';
        }
      }),
      actionButton('Cancel', 'ghost', () => { editBox.hidden = true; })
    );

    controls.append(
      actionButton('Correct', 'ghost', () => { editBox.hidden = !editBox.hidden; }),
      actionButton('Dismiss', 'ghost', async () => {
        try {
          await fetchJson(`/api/relationships/${rel.id}/dismiss`, {method: 'POST'}, 'Unable to dismiss connection.');
          const refreshed = await fetchJson(`/api/items/${note.id}`, {}, 'Unable to refresh item.');
          note.relationships = refreshed.relationships || null;
          details.replaceWith(relatedContextDetails(note, {open: true}));
        } catch (err) {
          notice.textContent = err.message || 'Could not dismiss connection.';
        }
      })
    );
    li.append(controls, editBox);
  }
  return li;
}

function renderRelationshipList(container, items, note, details, notice, limit = 4) {
  container.replaceChildren();
  const visible = limit ? items.slice(0, limit) : items;
  for (const rel of visible) {
    container.append(buildRelationshipRow(rel, note, details, notice));
  }
  if (limit && items.length > limit) {
    const moreBtn = actionButton(`Show ${items.length - limit} more`, 'ghost', () => {
      renderRelationshipList(container, items, note, details, notice, 0);
    });
    container.append(moreBtn);
  }
}

function relatedContextDetails(note, opts = {}) {
  const details = document.createElement('details');
  const rels = note.relationships;
  const items = rels?.items || [];
  details.className = 'capture-relationships' + (items.length ? '' : ' is-empty');
  if (opts.open) details.open = true;
  const summary = document.createElement('summary');
  summary.textContent = relTitleSummary(rels);
  details.append(summary);

  const notice = document.createElement('p');
  notice.className = 'note-time';
  notice.textContent = items.length
    ? 'Source-backed connections across your notes and tasks. Confirm, correct, or dismiss any connection.'
    : 'No active connections detected for this note yet.';
  details.append(notice);

  if (rels) {
    const chipGroups = [];
    if (rels.projects?.length) chipGroups.push(...rels.projects.map(p => [`Project: ${p}`, 'project']));
    if (rels.people?.length) {
      for (const person of rels.people) {
        const suffix = person.ambiguity === 'unresolved_identity' ? ' · identity unresolved' : person.role ? ` · ${person.role}` : '';
        chipGroups.push([`${person.name}${suffix}`, person.ambiguity === 'unresolved_identity' ? 'warn' : 'person']);
      }
    }
    if (rels.tasks?.length) {
      for (const t of rels.tasks) chipGroups.push([`Task: ${t.text}`, 'task']);
    }
    if (chipGroups.length) {
      const strip = document.createElement('div');
      strip.className = 'rel-summary-chips';
      for (const [label, kind] of chipGroups) {
        const pill = document.createElement('span');
        pill.className = `rel-badge rel-badge-${kind}`;
        pill.textContent = label;
        strip.append(pill);
      }
      details.append(strip);
    }
  }

  const list = document.createElement('ul');
  list.className = 'rel-list';
  if (items.length) {
    renderRelationshipList(list, items, note, details, notice, opts.showAll ? 0 : 4);
  }
  details.append(list);

  const historyBtn = actionButton('Show history & inactive', 'secondary', async () => {
    try {
      const data = await fetchJson(`/api/items/${note.id}/relationships?include_inactive=true`, {}, 'Unable to load relationship history.');
      const all = data.relationships || [];
      if (!all.length) {
        notice.textContent = 'No active or historical connections recorded for this note.';
        return;
      }
      notice.textContent = `Showing ${all.length} total connection record(s), including resolved, superseded, or dismissed history.`;
      renderRelationshipList(list, all, note, details, notice, 0);
    } catch (err) {
      notice.textContent = err.message || 'Could not load relationship history.';
    }
  });
  details.append(historyBtn);
  return details;
}

const EXTRACTION_GROUPS = {people:'People',organisations:'Organisations',places:'Places',projects:'Projects',products:'Products',events:'Events',dates:'Dates & times',actions:'Actions',commitments:'Commitments',decisions:'Decisions',reasons:'Reasons',alternatives:'Alternatives',blockers:'Blockers',dependencies:'Dependencies',questions:'Questions',goals:'Goals',pending_responses:'Pending responses',quantities:'Quantities & amounts'};
function extractionTitle(value){return 'Understood from this note'+(value?.is_stale?' · Needs refresh':['queued','processing'].includes(value?.status)?' · Processing…':'');}
function extractionDetails(note){
  const details=document.createElement('details');details.className='capture-extraction';
  const summary=document.createElement('summary');summary.textContent=extractionTitle(note.extraction);details.append(summary);
  const value=note.extraction;
  details.addEventListener('toggle',()=>{if(!details.open&&details.isConnected&&value!==note.extraction)details.replaceWith(extractionDetails(note));});
  const notice=document.createElement('p');notice.className='note-time';
  notice.textContent=value?.is_stale?'The source changed; these previous suggestions need review.':value?.status==='unavailable'?'AI is off or unavailable. Your original note is saved.':value?.status==='failed'?'Extraction could not complete. Your original note is saved.':value?.user_corrected?'Source-linked suggestions, with your edits. No tasks or reminders are created here.':'AI suggestions backed by source quotes. No tasks or reminders are created here.';
  details.append(notice);
  for(const [kind,title] of Object.entries(EXTRACTION_GROUPS)){
    const entries=value?.data?.[kind];if(!entries?.length)continue;
    const heading=document.createElement('strong');heading.textContent=title;details.append(heading);
    const list=document.createElement('ul');
    entries.forEach((entry,index)=>{
      const li=document.createElement('li');const text=document.createElement('span');
      const label=entry.name||entry.description||entry.original_expression||entry.value;
      const state=entry.resolution_status==='unresolved_identity'?'identity unresolved':entry.status||entry.role||'';
      text.textContent=label+(state?' · '+state.replaceAll('_',' '):'')+(entry.basis==='inferred'?' · inferred':'')+(entry.uncertain?' · uncertain':'');li.append(text);
      const evidence=document.createElement('details');const caption=document.createElement('summary');caption.textContent='Source evidence';evidence.append(caption);
      const quote=document.createElement('p');quote.textContent=entry.evidence;evidence.append(quote);
      for(const field of ['responsible_person','recipient','deadline','related_project','workstream','reason','context','resolved_date','resolved_time','resolved_datetime','timezone','validation_note','unit'])if(entry[field]){const p=document.createElement('p');const title=field.startsWith('resolved_')&&entry.status==='requires_confirmation'?field.replace('resolved_','proposed '):field.replaceAll('_',' ');p.textContent=title+': '+entry[field];evidence.append(p);}
      li.append(evidence);
      if(!value.is_stale){li.append(actionButton('Edit','ghost',async()=>{
        const field=entry.name?'name':entry.original_expression?'original_expression':entry.value?'value':'description';
        const replacement=prompt('Correct '+title.toLowerCase()+' (keep source evidence unchanged):',entry[field]);
        if(replacement===null||!replacement.trim())return;
        await saveExtractionEdit(note,kind,index,{...entry,[field]:replacement.trim()},notice,details);
      }),actionButton('Remove','ghost',async()=>saveExtractionEdit(note,kind,index,null,notice,details)));}
      list.append(li);
    });details.append(list);
  }
  if(value?.data?.coverage_note){const p=document.createElement('p');p.textContent=value.data.coverage_note;details.append(p);}
  if(value?.user_corrected)details.append(actionButton('Use AI suggestions','secondary',async()=>{
    try{note.extraction=await fetchJson(`/api/items/${note.id}/extraction/correction?source_version=${encodeURIComponent(value.source_version)}`,{method:'DELETE'},'Unable to clear your extraction correction.');details.replaceWith(extractionDetails(note));}
    catch(error){notice.textContent=error.message;}
  }));
  details.append(actionButton(value?.status==='failed'?'Retry extraction':'Extract information','secondary',async()=>{
    try{note.extraction=await fetchJson(`/api/items/${note.id}/extraction`,{method:'POST'},'Unable to queue extraction.');details.replaceWith(extractionDetails(note));watchCaptureClassification(note);}
    catch(error){notice.textContent=error.message;}
  }));return details;
}
async function saveExtractionEdit(note,kind,index,replacement,notice,details){
  const fields=['evidence','confidence','basis','name','role','workstream','description','status','responsible_person','recipient','deadline','related_project','reason','context','original_expression','kind','value','unit'];
  const payload={};
  for(const group of Object.keys(EXTRACTION_GROUPS)){
    const rows=note.extraction.data[group];if(!rows?.length)continue;
    payload[group]=rows.flatMap((entry,i)=>{const next=group===kind&&i===index?replacement:entry;if(!next)return[];return[Object.fromEntries(Object.entries(next).filter(([key])=>fields.includes(key)&&!(group==='dates'&&key==='status')))];});
  }
  try{note.extraction=await fetchJson(`/api/items/${note.id}/extraction`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({source_version:note.extraction.source_version,extraction:payload})},'Unable to save extraction correction.');details.replaceWith(extractionDetails(note));}
  catch(error){notice.textContent=error.message||'Reload the note and check its evidence before retrying.';}
}

// Editing opens in a centred dialog over a dimmed, softly blurred page, so the rest of the Library
// stays put underneath and nothing reflows. Escape, the close button or a click outside cancels.
function openEditor(label, nodes, {canClose = () => true, onCancel = () => {}, onSave = null} = {}) {
  const backdrop = document.createElement('div');
  backdrop.className = 'editor-backdrop';
  const dialog = document.createElement('div');
  dialog.className = 'editor-dialog';
  dialog.setAttribute('role', 'dialog');
  dialog.setAttribute('aria-modal', 'true');
  dialog.setAttribute('aria-label', label);
  const head = document.createElement('div');
  head.className = 'editor-head';
  head.innerHTML = `<h2>${esc(label)}</h2>`;
  const x = document.createElement('button');
  x.type = 'button';
  x.className = 'editor-x';
  x.setAttribute('aria-label', 'Close');
  x.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7L7 17"/></svg>';
  head.append(x);
  const tip = document.createElement('p');
  tip.className = 'editor-tip';
  tip.textContent = onSave ? '\u2318\u21b5 to save \u00b7 Esc to cancel' : 'Esc to cancel';
  dialog.append(head, ...nodes, tip);
  backdrop.append(dialog);
  document.body.append(backdrop);
  document.documentElement.classList.add('editor-open');
  requestAnimationFrame(() => backdrop.classList.add('is-in'));

  let closed = false;
  function close() {
    if (closed) return;
    closed = true;
    document.removeEventListener('keydown', onKey, true);
    document.documentElement.classList.remove('editor-open');
    backdrop.classList.remove('is-in');
    backdrop.classList.add('is-out');
    setTimeout(() => backdrop.remove(), 260);
  }
  function cancel() {
    if (!canClose()) return;
    close();
    onCancel();
  }
  function onKey(e) {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); cancel(); }
    else if (onSave && e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); onSave(); }
  }
  document.addEventListener('keydown', onKey, true);
  x.addEventListener('click', cancel);
  backdrop.addEventListener('mousedown', (e) => { if (e.target === backdrop) cancel(); });
  return {close, dialog};
}

function showEditExtractedText(note, root) {
  if (pendingNoteActions.has(note.id)) return;

  const textarea = document.createElement('textarea');
  textarea.className = 'note-edit-input';
  textarea.maxLength = 20000;
  textarea.value = note.extracted_text || '';

  const hint = document.createElement('div');
  hint.className = 'provenance';
  const isVoice = note.item_type === 'voice';
  hint.innerHTML = isVoice
    ? '<span class="label">Transcript</span>: write what was said, so you can search and ask about it later.'
    : '<span class="label">Editing extracted / OCR text</span> (facts). AI description stays separate.';

  const actions = document.createElement('div');
  actions.className = 'note-actions';

  let editor = null;
  const saveButton = actionButton(isVoice ? 'Save transcript' : 'Save OCR text', '', async () => {
    if (pendingNoteActions.has(note.id)) return;
    pendingNoteActions.add(note.id);
    saveButton.disabled = true;
    cancelButton.disabled = true;
    saveButton.textContent = 'Saving…';
    setStatus('noteStatus', 'Saving extracted text…');
    try {
      const updated = await fetchJson(
        `/api/items/${note.id}/extracted-text`,
        {
          method: 'PATCH',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({extracted_text: textarea.value})
        },
        'Unable to update extracted text.'
      );
      editor.close();
      root.replaceWith(renderNote(updated));
      setStatus('noteStatus', isVoice ? 'Transcript updated.' : 'Extracted text updated.');
      await loadLatestAnalysis();
    } catch {
      setStatus('noteStatus', 'Could not update extracted text.', true);
      saveButton.disabled = false;
      cancelButton.disabled = false;
      saveButton.textContent = isVoice ? 'Save transcript' : 'Save OCR text';
    } finally {
      pendingNoteActions.delete(note.id);
    }
  });

  const cancelButton = actionButton('Cancel', 'secondary', () => {
    if (pendingNoteActions.has(note.id)) return;
    editor.close();
  });

  actions.append(saveButton, cancelButton);
  editor = openEditor(isVoice ? 'Edit transcript' : 'Edit extracted text', [hint, textarea, actions], {
    canClose: () => !pendingNoteActions.has(note.id),
    onSave: () => saveButton.click()
  });
  textarea.focus();
}

function showEditNote(note, root) {
  if (pendingNoteActions.has(note.id)) return;

  const parts = splitNoteText(note.raw_text);
  const titleInput = document.createElement('input');
  titleInput.type = 'text';
  titleInput.className = 'note-title-input';
  titleInput.maxLength = NOTE_TITLE_MAX;
  titleInput.placeholder = 'Title (optional)';
  titleInput.setAttribute('aria-label', 'Title');
  titleInput.value = parts.title;

  const textarea = document.createElement('textarea');
  textarea.className = 'note-edit-input';
  textarea.maxLength = NOTE_TEXT_MAX;
  textarea.setAttribute('aria-label', 'Content');
  textarea.placeholder = 'Write your note…';
  textarea.value = parts.body;

  const actions = document.createElement('div');
  actions.className = 'note-actions';

  let editor = null;
  const saveButton = actionButton('Save', '', async () => {
    const text = composeNoteText(titleInput.value, textarea.value);
    if (!text) {
      setStatus('noteStatus', 'Edited note text cannot be empty.', true);
      textarea.focus();
      return;
    }
    if (text.length > NOTE_TEXT_MAX) {
      setStatus('noteStatus', `This note is too long (${text.length}/${NOTE_TEXT_MAX} characters).`, true);
      return;
    }
    if (pendingNoteActions.has(note.id)) return;

    pendingNoteActions.add(note.id);
    saveButton.disabled = true;
    cancelButton.disabled = true;
    saveButton.textContent = 'Saving…';
    setStatus('noteStatus', 'Saving your changes…');

    try {
      const updatedNote = await fetchJson(
        `/api/items/${note.id}`,
        {
          method: 'PUT',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({raw_text: text})
        },
        'Unable to update note.'
      );
      LifeInboxPagination.afterLoadedNoteUpdated(itemPagination, updatedNote);
      editor.close();
      root.replaceWith(renderNote(updatedNote));
      setStatus('noteStatus', 'Note updated.');
      await loadLatestAnalysis();
    } catch {
      setStatus(
        'noteStatus',
        'We could not update this note. Your changes are still here—please try again.',
        true
      );
      saveButton.disabled = false;
      cancelButton.disabled = false;
      saveButton.textContent = 'Save';
    } finally {
      pendingNoteActions.delete(note.id);
    }
  });

  const cancelButton = actionButton('Cancel', 'secondary', () => {
    if (pendingNoteActions.has(note.id)) return;
    editor.close();
    setStatus('noteStatus', 'Edit cancelled.');
  });

  const historyPanel = document.createElement('div');
  historyPanel.className = 'note-history';
  historyPanel.hidden = true;
  let historyLoaded = false;
  const historyButton = actionButton('History', 'secondary', async () => {
    historyPanel.hidden = !historyPanel.hidden;
    historyButton.setAttribute('aria-expanded', String(!historyPanel.hidden));
    if (historyPanel.hidden || historyLoaded) return;
    historyPanel.textContent = 'Loading…';
    try {
      const versions = await fetchJson(`/api/items/${note.id}/history`, {}, 'Unable to load history.');
      historyLoaded = true;
      renderHistory(versions);
    } catch {
      historyPanel.textContent = 'Could not load earlier versions.';
    }
  });
  historyButton.setAttribute('aria-expanded', 'false');

  function renderHistory(versions) {
    historyPanel.replaceChildren();
    if (!versions.length) {
      historyPanel.textContent = 'No earlier versions yet. They appear here after you edit.';
      return;
    }
    versions.forEach((version) => {
      const row = document.createElement('div');
      row.className = 'history-row';
      const when = document.createElement('span');
      when.className = 'history-when';
      when.textContent = timeAgo(version.created_at);
      const preview = document.createElement('span');
      preview.className = 'history-preview';
      preview.textContent = version.raw_text.replace(/\s+/g, ' ').slice(0, 90);
      preview.title = version.raw_text.slice(0, 600);
      const restore = actionButton('Restore', 'secondary', async () => {
        if (pendingNoteActions.has(note.id)) return;
        pendingNoteActions.add(note.id);
        restore.disabled = true;
        try {
          const restored = await fetchJson(
            `/api/items/${note.id}/restore/${version.id}`,
            {method: 'POST'},
            'Unable to restore this version.'
          );
          LifeInboxPagination.afterLoadedNoteUpdated(itemPagination, restored);
          editor.close();
          root.replaceWith(renderNote(restored));
          setStatus('noteStatus', 'Earlier version restored.');
          await loadLatestAnalysis();
        } catch {
          restore.disabled = false;
          setStatus('noteStatus', 'Could not restore that version.', true);
        } finally {
          pendingNoteActions.delete(note.id);
        }
      });
      row.append(when, preview, restore);
      historyPanel.append(row);
    });
  }

  actions.append(saveButton, cancelButton, historyButton);
  editor = openEditor('Edit note', [titleInput, textarea, actions, historyPanel], {
    canClose: () => !pendingNoteActions.has(note.id),
    onCancel: () => setStatus('noteStatus', 'Edit cancelled.'),
    onSave: () => saveButton.click()
  });
  textarea.focus();
}

async function deleteExistingNote(note, root, editButton, deleteButton) {
  if (pendingNoteActions.has(note.id)) return;
  pendingNoteActions.add(note.id);
  const grid = root.parentElement;
  if (editButton) editButton.disabled = true;
  if (deleteButton) deleteButton.disabled = true;

  // The note leaves the screen right away; the real delete waits a few seconds so it can be undone
  root.classList.add('note-out');
  await sleep(280);
  flipLayout(grid, () => { root.style.display = 'none'; });

  let settled = false;
  const restore = () => {
    flipLayout(grid, () => { root.style.display = ''; });
    requestAnimationFrame(() => root.classList.remove('note-out'));
    if (editButton) editButton.disabled = false;
    if (deleteButton) deleteButton.disabled = false;
  };
  const commit = async () => {
    if (settled) return;
    settled = true;
    pendingDeletes.delete(note.id);
    try {
      await fetchJson(`/api/items/${note.id}`, {method: 'DELETE'}, 'Unable to delete note.');
      LifeInboxPagination.afterLoadedNoteDeleted(itemPagination, note.id);
      root.remove();
      await loadLatestAnalysis();
      await loadTasks({quiet: true});
    } catch {
      restore();
      setStatus('noteStatus', 'We could not delete this note. It is still here. Please try again.', true);
    } finally {
      pendingNoteActions.delete(note.id);
    }
  };
  pendingDeletes.set(note.id, commit);
  offerUndo('Note deleted.', () => {
    if (settled) return;
    settled = true;
    pendingDeletes.delete(note.id);
    pendingNoteActions.delete(note.id);
    restore();
    setStatus('noteStatus', 'Note restored.');
  }, {duration: 6500, onClose: commit});
}

const TASK_CHECK_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.2 4.2L19 7"/></svg>';

function taskStatusInfo(task) {
  if (task.status === 'completed') return {label: 'Completed', tone: 'ok'};
  if (task.status === 'dismissed') return {label: 'Dismissed', tone: 'muted'};
  const today = new Date().toISOString().slice(0, 10);
  if (task.snoozed_until && task.snoozed_until.slice(0, 10) > today) {
    return {label: 'Snoozed', tone: 'cyan'};
  }
  if (task.due_on && task.due_on.slice(0, 10) < today) {
    return {label: 'Overdue', tone: 'danger'};
  }
  return {label: 'Open', tone: 'violet'};
}

// One short line about when, and nothing when there is no date: "Due today", "Due Fri 6 Nov", "Overdue by 3 days".
function taskDueText(task) {
  if (task.due_on) {
    const day = new Date(`${String(task.due_on).slice(0, 10)}T00:00:00`);
    if (Number.isNaN(day.getTime())) return '';
    const today = new Date(); today.setHours(0, 0, 0, 0);
    const diff = Math.round((day - today) / 86400000);
    const sameYear = day.getFullYear() === today.getFullYear();
    const label = day.toLocaleDateString(undefined, {weekday: 'short', day: 'numeric', month: 'short', ...(sameYear ? {} : {year: 'numeric'})});
    if (diff === 0) return 'Due today';
    if (diff === 1) return 'Due tomorrow';
    if (diff === -1) return 'Overdue since yesterday';
    return diff < 0 ? `Overdue by ${-diff} days` : `Due ${label}`;
  }
  return task.timing_text ? `Due ${task.timing_text}` : '';
}

// Tasks can be ordered by due date (soonest first, undated last), by priority (High first, then the
// soonest due), or by when they were created
const PRIORITY_RANK = {High: 0, Medium: 1, Low: 2};
function sortTasks(tasks) {
  const mode = sortValue('taskSort', 'lifeInboxTaskSort', 'due', TASK_SORTS);
  const created = t => new Date(t.created_at || 0).getTime() || 0;
  const list = [...tasks];
  if (mode === 'newest') return list.sort((a, b) => created(b) - created(a) || b.id - a.id);
  if (mode === 'oldest') return list.sort((a, b) => created(a) - created(b) || a.id - b.id);
  const due = t => (t.due_on ? String(t.due_on).slice(0, 10) : '9999-12-31');
  const rank = t => PRIORITY_RANK[t.priority] ?? 3;
  if (mode === 'priority') return list.sort((a, b) => rank(a) - rank(b) || due(a).localeCompare(due(b)) || a.id - b.id);
  return list.sort((a, b) => due(a).localeCompare(due(b)) || a.id - b.id);
}

// Only the tasks of one priority, when one is picked
function taskPriorityFilter() {
  const value = sortValue('taskPriority', 'lifeInboxTaskPriority', 'all', TASK_PRIORITIES);
  document.querySelector('.task-prio-pick')?.classList.toggle('is-on', value !== 'all');
  return value;
}

// ---- Reminders: pick a time on a task, get a browser notification while the app is open ----
const BELL_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 16v-5a6 6 0 1 1 12 0v5l1.5 2h-15L6 16zM10 20a2 2 0 0 0 4 0"/></svg>';

// A date-only value (a snooze) means 9:00 that morning, in your own time zone
function reminderDate(value) {
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    const [y, m, d] = value.split('-').map(Number);
    return new Date(y, m - 1, d, 9, 0, 0);
  }
  return new Date(value);
}

function reminderWhen(value) {
  const d = reminderDate(value);
  const startOfDay = x => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((startOfDay(d) - startOfDay(new Date())) / 86400000);
  const time = d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
  if (diff === 0) return `Today, ${time}`;
  if (diff === 1) return `Tomorrow, ${time}`;
  return `${d.toLocaleDateString([], {weekday: 'short', day: 'numeric', month: 'short'})}, ${time}`;
}

function reminderPresets() {
  const now = new Date();
  const at = (dayOffset, hour) => { const d = new Date(now); d.setDate(d.getDate() + dayOffset); d.setHours(hour, 0, 0, 0); return d; };
  const presets = [{label: 'In 1 hour', date: new Date(now.getTime() + 3600000)}];
  if (now.getHours() < 17) presets.push({label: 'This evening', date: at(0, 18)});
  presets.push({label: 'Tomorrow morning', date: at(1, 9)});
  const toMonday = ((8 - now.getDay()) % 7) || 7;
  presets.push({label: 'Next Monday', date: at(toMonday, 9)});
  return presets;
}

let openReminderMenuEl = null;
function closeReminderMenu() {
  if (!openReminderMenuEl) return;
  const el = openReminderMenuEl;
  openReminderMenuEl = null;
  let gone = false;
  const done = () => { if (!gone) { gone = true; el.remove(); } };
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (!reduced && el.animate) {
    el.animate([{opacity: 1}, {opacity: 0}], {duration: 180, easing: 'ease-in', fill: 'forwards'});
    const sheet = el.querySelector('.pick-sheet');
    if (sheet) sheet.animate([{transform: 'none'}, {transform: 'scale(0.96) translateY(6px)'}], {duration: 180, easing: 'ease-in', fill: 'forwards'});
    setTimeout(done, 200);
  } else {
    done();
  }
  if (el.returnFocus && el.returnFocus.isConnected) el.returnFocus.focus({preventScroll: true});
}
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && openReminderMenuEl) { event.stopImmediatePropagation(); closeReminderMenu(); }
}, true);

async function saveReminder(task, value, button) {
  try {
    if (value) {
      await fetchJson(`/api/tasks/${task.id}/reminder`, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({reminder_at: value})
      }, 'Unable to set the reminder.');
      task.reminder_at = value;
      if ('Notification' in window && Notification.permission === 'default') Notification.requestPermission();
      setStatus('taskStatus', `We will remind you ${reminderWhen(value)}.`);
    } else {
      await fetchJson(`/api/tasks/${task.id}/reminder`, {method: 'DELETE'}, 'Unable to remove the reminder.');
      task.reminder_at = null;
      setStatus('taskStatus', 'Reminder removed.');
    }
    button.querySelector('span').textContent = task.reminder_at ? reminderWhen(task.reminder_at) : 'Remind me';
    button.classList.toggle('has-reminder', Boolean(task.reminder_at));
  } catch {
    setStatus('taskStatus', 'We could not save that reminder. Please try again.', true);
  }
}

// A small calendar and time stepper that match the app (the browser's own picker cannot be styled)
function buildDateTimePicker(onResize, {dateOnly = false, initial = null} = {}) {
  const now = new Date();
  let start = new Date(now.getTime() + 3600000);
  start.setMinutes(0, 0, 0);
  if (initial && !Number.isNaN(initial.getTime()) && initial >= new Date(now.getFullYear(), now.getMonth(), now.getDate())) start = initial;
  let picked = new Date(start.getFullYear(), start.getMonth(), start.getDate());
  let view = new Date(picked.getFullYear(), picked.getMonth(), 1);
  let hour = start.getHours();
  let minute = Math.round(start.getMinutes() / 5) * 5 % 60;
  const el = document.createElement('div');
  el.className = 'dtp';
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());

  function render() {
    const monthName = view.toLocaleDateString([], {month: 'long', year: 'numeric'});
    const first = new Date(view.getFullYear(), view.getMonth(), 1);
    const lead = (first.getDay() + 6) % 7; // Monday first
    const days = new Date(view.getFullYear(), view.getMonth() + 1, 0).getDate();
    const cells = [];
    for (let i = 0; i < lead; i++) cells.push('<span class="dtp-blank"></span>');
    for (let d = 1; d <= days; d++) {
      const date = new Date(view.getFullYear(), view.getMonth(), d);
      const classes = ['dtp-day'];
      if (date.getTime() === picked.getTime()) classes.push('is-picked');
      if (date.getTime() === today.getTime()) classes.push('is-today');
      cells.push(`<button type="button" class="${classes.join(' ')}" data-day="${d}"${date < today ? ' disabled' : ''}>${d}</button>`);
    }
    const pad = n => String(n).padStart(2, '0');
    el.innerHTML = `
      <div class="dtp-head">
        <button type="button" class="dtp-nav" data-nav="-1" aria-label="Previous month"><svg viewBox="0 0 24 24"><path d="M14 7l-5 5 5 5"/></svg></button>
        <span class="dtp-month">${esc(monthName)}</span>
        <button type="button" class="dtp-nav" data-nav="1" aria-label="Next month"><svg viewBox="0 0 24 24"><path d="M10 7l5 5-5 5"/></svg></button>
      </div>
      <div class="dtp-week">${['M', 'T', 'W', 'T', 'F', 'S', 'S'].map(d => `<span>${d}</span>`).join('')}</div>
      <div class="dtp-grid">${cells.join('')}</div>
      ${dateOnly ? '' : `<div class="dtp-time">
        <div class="dtp-step"><button type="button" data-step="hour:-1" aria-label="Earlier hour">−</button><b>${pad(hour)}</b><button type="button" data-step="hour:1" aria-label="Later hour">+</button></div>
        <span class="dtp-colon">:</span>
        <div class="dtp-step"><button type="button" data-step="minute:-5" aria-label="Earlier minute">−</button><b>${pad(minute)}</b><button type="button" data-step="minute:5" aria-label="Later minute">+</button></div>
      </div>`}`;
  }
  el.addEventListener('click', event => {
    const target = event.target.closest('button');
    if (!target) return;
    event.stopPropagation();
    if (target.dataset.day) picked = new Date(view.getFullYear(), view.getMonth(), Number(target.dataset.day));
    else if (target.dataset.nav) view = new Date(view.getFullYear(), view.getMonth() + Number(target.dataset.nav), 1);
    else if (target.dataset.step) {
      const [unit, delta] = target.dataset.step.split(':');
      if (unit === 'hour') hour = (hour + Number(delta) + 24) % 24;
      else minute = (minute + Number(delta) + 60) % 60;
    }
    render();
    if (onResize) onResize();
  });
  render();
  return {
    el,
    value: () => new Date(picked.getFullYear(), picked.getMonth(), picked.getDate(), hour, minute, 0)
  };
}

// The date and reminder picker opens like the note editor: it grows from the button into a small sheet
// in the middle of the screen, over a soft blur. Quick choices on top, a calendar under them.
// options (all optional) let a capture or a suggested task reuse it before its task exists:
// title, presets, dateOnly (a due date, no time), setLabel, removeLabel, onChoose(value)
function openReminderMenu(task, button, options = {}) {
  closeReminderMenu();
  const dateOnly = Boolean(options.dateOnly);
  const asValue = date => (dateOnly ? localIsoDay(date) : date.toISOString());
  const title = options.title || 'Remind me';
  const layer = document.createElement('div');
  layer.className = 'pick-layer';
  layer.returnFocus = button;
  layer.innerHTML = `
    <div class="pick-sheet" role="dialog" aria-modal="true" aria-label="${esc(title)}">
      <div class="pick-head"><h3>${esc(title)}</h3>
        <button type="button" class="ghost pick-close" aria-label="Close"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7L7 17"/></svg></button></div>
      <div class="pick-presets"></div>
      <button type="button" class="ghost pick-more" aria-expanded="false"><span>${dateOnly ? 'Pick a day' : 'Pick a day and time'}</span><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 10l5 5 5-5"/></svg></button>
      <div class="pick-reveal"><div class="pick-reveal-inner"><div class="pick-cal"></div><div class="pick-set-row"></div></div></div>
      <div class="pick-foot"></div>
    </div>`;
  const sheet = layer.querySelector('.pick-sheet');
  const choose = async value => {
    closeReminderMenu();
    if (options.onChoose) options.onChoose(value);
    else await saveReminder(task, value, button);
  };
  const presets = layer.querySelector('.pick-presets');
  (options.presets || reminderPresets()).forEach(preset => {
    const item = document.createElement('button');
    item.type = 'button';
    item.className = 'ghost pick-preset';
    item.innerHTML = '<b></b><small></small>';
    item.querySelector('b').textContent = preset.label;
    item.querySelector('small').textContent = dateOnly
      ? preset.date.toLocaleDateString([], {weekday: 'short', day: 'numeric', month: 'short'})
      : reminderWhen(preset.date.toISOString());
    item.addEventListener('click', () => choose(asValue(preset.date)));
    presets.append(item);
  });
  const current = task && task.reminder_at;
  const initial = current ? (dateOnly ? new Date(`${String(current).slice(0, 10)}T09:00:00`) : reminderDate(current)) : null;
  const picker = buildDateTimePicker(null, {dateOnly, initial});
  layer.querySelector('.pick-cal').append(picker.el);
  // The calendar stays folded until asked for, so the sheet opens small
  const more = layer.querySelector('.pick-more'), reveal = layer.querySelector('.pick-reveal');
  reveal.inert = true;
  more.addEventListener('click', () => {
    const open = !reveal.classList.contains('open');
    reveal.classList.toggle('open', open);
    reveal.inert = !open;
    more.setAttribute('aria-expanded', String(open));
  });
  const foot = layer.querySelector('.pick-foot');
  if (current) {
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'ghost pick-clear';
    remove.textContent = options.removeLabel || 'Remove reminder';
    remove.addEventListener('click', () => choose(null));
    foot.append(remove);
  }
  const set = document.createElement('button');
  set.type = 'button';
  set.className = 'btn-shiny pick-set';
  set.textContent = options.setLabel || 'Set reminder';
  set.addEventListener('click', () => choose(asValue(picker.value())));
  layer.querySelector('.pick-set-row').append(set);
  foot.hidden = !foot.children.length;
  layer.querySelector('.pick-close').addEventListener('click', closeReminderMenu);
  layer.addEventListener('mousedown', event => { if (event.target === layer) closeReminderMenu(); });
  layer.addEventListener('click', event => event.stopPropagation());
  document.body.append(layer);
  openReminderMenuEl = layer;

  // Grow from the button to the centre (transforms only), as the note sheet does
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (!reduced && sheet.animate && button) {
    const from = button.getBoundingClientRect(), to = sheet.getBoundingClientRect();
    const dx = from.left + from.width / 2 - (to.left + to.width / 2), dy = from.top + from.height / 2 - (to.top + to.height / 2);
    layer.animate([{opacity: 0}, {opacity: 1}], {duration: 220, easing: 'ease-out'});
    sheet.animate([
      {transform: `translate(${dx}px, ${dy}px) scale(0.6)`, opacity: 0},
      {transform: 'none', opacity: 1}
    ], {duration: 380, easing: 'cubic-bezier(0.16, 1, 0.3, 1)'});
  }
  (presets.querySelector('button') || set).focus({preventScroll: true});
}

const REMINDER_FIRED_KEY = 'lifeInboxReminderFired';
// Your notification settings; browser pop-ups follow them (loaded once, updated from Settings).
const notifySettings = {browser: true};
fetch('/api/notifications').then(r => r.ok ? r.json() : null).then(s => { if (s) notifySettings.browser = s.browser; }).catch(() => {});

async function checkReminders() {
  let tasks;
  try { tasks = await fetchJson('/api/tasks?status=open', undefined, 'reminders'); } catch { return; }
  let fired = {};
  try { fired = JSON.parse(localStorage.getItem(REMINDER_FIRED_KEY) || '{}'); } catch { /* start fresh */ }
  const now = Date.now();
  for (const task of tasks) {
    if (!task.reminder_at || fired[task.id] === task.reminder_at) continue;
    const due = reminderDate(task.reminder_at).getTime();
    if (Number.isNaN(due) || due > now) continue;
    fired[task.id] = task.reminder_at;
    if (now - due > 86400000) continue; // long past: do not replay old reminders
    if (window.lifeInboxToast) {
      // short and quick: the bell, a few words of the task, View
      window.lifeInboxToast(clip(String(task.text), 36), 'reminder', {
        actionLabel: 'View', duration: 5000, undoable: false, onAction: () => { location.hash = '#tasks'; }
      });
    }
    if (notifySettings.browser && 'Notification' in window && Notification.permission === 'granted') {
      try { new Notification('Life Inbox reminder', {body: task.text, tag: `task-${task.id}`}); } catch { /* not allowed here */ }
    }
  }
  try { localStorage.setItem(REMINDER_FIRED_KEY, JSON.stringify(fired)); } catch { /* storage unavailable */ }
}
setTimeout(checkReminders, 4000);
setInterval(checkReminders, 30000);
window.addEventListener('focus', checkReminders);

function renderTask(task) {
  const root = document.createElement('div');
  root.className = 'task';
  root.dataset.taskId = String(task.id);
  root.dataset.status = task.status;
  root.dataset.priority = (task.priority || '').toLowerCase();

  const actions = document.createElement('div');
  actions.className = 'task-actions';

  const check = document.createElement('label');
  check.className = 'check';
  const box = document.createElement('input');
  box.type = 'checkbox';
  box.checked = task.status === 'completed';
  box.disabled = task.status === 'dismissed';
  box.setAttribute(
    'aria-label',
    task.status === 'completed' ? `Mark "${task.text}" as not done` : `Mark "${task.text}" as done`
  );
  box.addEventListener('change', () => {
    check.classList.add('pop');
    transitionTask(task.id, task.status === 'completed' ? 'reopen' : 'complete', actions);
  });
  const mark = document.createElement('span');
  mark.className = 'box';
  mark.innerHTML = TASK_CHECK_ICON;
  check.append(box, mark);

  const body = document.createElement('div');
  body.className = 'task-body';

  const head = document.createElement('div');
  head.className = 'task-head';
  const title = document.createElement('h3');
  title.className = 'task-title';
  title.textContent = task.text;
  const prio = document.createElement('span');
  prio.className = 'task-prio';
  prio.textContent = task.priority;
  head.append(title, prio);
  body.append(head);

  const foot = document.createElement('div');
  foot.className = 'task-foot';
  const due = document.createElement('span');
  due.className = 'task-due';
  due.textContent = taskDueText(task);
  if (task.due_on) due.title = `Due ${exactDay(task.due_on)}`;
  if (due.textContent.startsWith('Overdue')) root.dataset.overdue = 'true';
  const info = taskStatusInfo(task);
  const statePill = document.createElement('span');
  statePill.className = `state-pill ${info.tone}`;
  statePill.textContent = info.label;
  // "Open" is the normal state and says nothing; only unusual states (snoozed, overdue, done) get a label
  if (due.textContent) foot.append(due);
  // the due line already says "Overdue by …", so the pill would only repeat it
  if (info.label !== 'Open' && !(info.label === 'Overdue' && due.textContent.startsWith('Overdue'))) foot.append(statePill);
  if (foot.children.length) body.append(foot);

  if (task.status === 'open') {
    actions.append(actionButton('Focus on this', 'secondary', () => {
      location.hash = '#overview';
      setTimeout(() => {
        const selector = document.getElementById('focusTaskSelect');
        if (selector) { selector.value = String(task.id); selector.scrollIntoView({behavior: 'smooth', block: 'center'}); }
      }, 160);
    }));
    actions.append(
      actionButton('Snooze 1 day', 'secondary', async () => {
        const until = new Date();
        until.setUTCDate(until.getUTCDate() + 1);
        const iso = until.toISOString().slice(0, 10);
        try {
          await fetchJson(
            `/api/tasks/${task.id}/snooze`,
            {
              method: 'POST',
              headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({until: iso})
            },
            'Unable to snooze task.'
          );
          setStatus('taskStatus', `${snoozeText(iso)}.`);
          await loadTasks();
          await loadAttention({quiet: true});
        } catch {
          setStatus('taskStatus', 'Could not snooze task.', true);
        }
      }),
      actionButton('Dismiss', 'secondary', () => {
        transitionTask(task.id, 'dismiss', actions);
      })
    );
    const remind = document.createElement('button');
    remind.type = 'button';
    remind.className = 'secondary remind-btn' + (task.reminder_at ? ' has-reminder' : '');
    remind.innerHTML = `${BELL_ICON}<span>${task.reminder_at ? esc(reminderWhen(task.reminder_at)) : 'Remind me'}</span>`;
    remind.addEventListener('click', event => { event.stopPropagation(); openReminderMenu(task, remind); });
    actions.append(remind);
    if (task.timing_text && !task.timing_confirmed) {
      actions.append(
        actionButton('Confirm date', 'secondary', async () => {
          try {
            await fetchJson(
              `/api/tasks/${task.id}/confirm-timing`,
              {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({timing_text: task.timing_text})
              },
              'Unable to confirm timing.'
            );
            setStatus('taskStatus', 'Timing confirmed.');
            await loadTasks();
            await loadDashboard();
            await loadAttention({quiet: true});
          } catch {
            setStatus('taskStatus', 'Could not confirm timing.', true);
          }
        })
      );
    }
    if (task.timing_confirmed && (task.due_on || task.timing_text)) {
      actions.append(
        actionButton('Preview calendar', 'secondary', () => {
          previewCalendarForTask(task);
        })
      );
    }
  } else if (task.status === 'dismissed') {
    actions.append(
      actionButton('Reopen', 'secondary', () => {
        transitionTask(task.id, 'reopen', actions);
      })
    );
  }
  const relChips = renderTaskRelChips(task.relationship_context);
  if (relChips) body.append(relChips);
  if (actions.children.length) body.append(actions);

  root.append(check, body);
  return root;
}

async function transitionTask(taskId, action, actions) {
  if (pendingTaskActions.has(taskId)) return;

  pendingTaskActions.add(taskId);
  const buttons = actions.querySelectorAll('button');
  buttons.forEach(button => {
    button.disabled = true;
  });
  const startedAt = performance.now();
  const card = actions.closest ? actions.closest('.task, .focus-card, .parked-row') : null;
  if (card) card.classList.add('is-updating');
  if (action === 'reopen' && card) card.classList.add('reopen-anim');
  if (action === 'complete' && card) {
    card.classList.add('done-anim');
    const check = card.querySelector('.check');
    if (check) check.classList.add('pop');
  }

  // Dismissing has nothing to celebrate: the card starts leaving the instant it is tapped while the request runs alongside.
  const earlyExit = (action === 'dismiss' && card) ? collapseCard(card) : null;

  try {
    await fetchJson(
      `/api/tasks/${taskId}/${action}`,
      {method: 'POST'},
      'Unable to update task.'
    );
    // Finishing a task gets a short beat to enjoy it; everything else moves straight on.
    const celebrate = card && action === 'complete' ? 800 : 0;
    await sleep(Math.max(0, celebrate - (performance.now() - startedAt)));
    await (earlyExit || collapseCard(card));
    const messages = {
      complete: 'Task completed.',
      dismiss: 'Task dismissed.',
      reopen: 'Task reopened.'
    };
    // The toast arrives once the cards have settled, and the heavier refreshes wait until it has finished sliding in.
    await new Promise(resolve => requestAnimationFrame(resolve));
    if (action === 'complete' || action === 'dismiss') offerUndo(messages[action], () => undoTask(taskId));
    else setStatus('taskStatus', messages[action]);
    const root = document.getElementById('tasks');
    const filter = document.getElementById('taskStatusFilter').value;
    if (card && root.contains(card) && filter !== 'all') {
      setTimeout(() => {
        // The card is already gone from this view: drop it without rebuilding the whole list.
        card.remove();
        if (!root.querySelector('.task')) {
          root.innerHTML = `<div class="panel muted">${TASK_EMPTY_MESSAGE[filter] || 'No tasks in this view.'}</div>`;
        }
        refreshTaskCounts();
      }, 650);
    } else {
      setTimeout(() => loadTasks({quiet: true}), 650);
    }
    setTimeout(() => loadAttention({quiet: true}), 700);
  } catch {
    setStatus(
      'taskStatus',
      'We could not update this task. Please try again.',
      true
    );
    buttons.forEach(button => {
      button.disabled = false;
    });
    if (card) { card.classList.remove('done-anim', 'reopen-anim', 'is-updating', 'leaving'); card.style.display = ''; }
    await loadTasks();
  } finally {
    pendingTaskActions.delete(taskId);
  }
}

const TASK_EMPTY_MESSAGE = {
  open: 'Nothing open. Run Organize to create tasks from your notes.',
  completed: 'No completed tasks yet.',
  dismissed: 'No dismissed tasks.',
  all: 'No tasks yet. Run Organize to create some from your notes.'
};

async function refreshTaskCounts() {
  try {
    const all = await fetchJson('/api/tasks?status=all', undefined, 'Unable to load tasks.');
    const counts = {open: 0, completed: 0, dismissed: 0, all: all.length};
    for (const task of all) counts[task.status] += 1;
    document.dispatchEvent(new CustomEvent('tasks:counts', {detail: counts}));
    if (window.paintTaskTabs) window.paintTaskTabs();
  } catch { /* the next full load will correct the counts */ }
}

let taskLoadToken = 0;
async function loadTasks(options) {
  const quiet = Boolean(options && options.quiet);
  const token = ++taskLoadToken;
  try {
    const all = await fetchJson(
      '/api/tasks?status=all',
      undefined,
      'Unable to load tasks.'
    );
    // a newer load (another sort or filter picked meanwhile) draws the list; this one stands down
    if (token !== taskLoadToken) return true;
    const filter = document.getElementById('taskStatusFilter').value;
    const counts = {open: 0, completed: 0, dismissed: 0, all: all.length};
    for (const task of all) counts[task.status] += 1;
    document.dispatchEvent(new CustomEvent('tasks:counts', {detail: counts}));
    if (window.paintTaskTabs) window.paintTaskTabs();

    const priority = taskPriorityFilter();
    const inView = filter === 'all' ? all : all.filter(task => task.status === filter);
    const tasks = sortTasks(priority === 'all' ? inView : inView.filter(task => task.priority === priority));
    const root = document.getElementById('tasks');
    root.classList.toggle('no-enter', quiet);
    root.innerHTML = '';

    if (!tasks.length) {
      root.innerHTML = inView.length
        ? `<div class="panel muted">No ${esc(priority.toLowerCase())} priority tasks here. <button type="button" class="ghost link-btn" data-clear-priority>Show all priorities</button></div>`
        : `<div class="panel muted">${TASK_EMPTY_MESSAGE[filter] || 'No tasks in this view.'}</div>`;
      root.querySelector('[data-clear-priority]')?.addEventListener('click', () => {
        const pick = document.getElementById('taskPriority');
        pick.value = 'all';
        pick.dispatchEvent(new Event('change', {bubbles: true}));
      });
      return true;
    }

    tasks.forEach((task, i) => {
      const card = renderTask(task);
      if (!quiet) card.style.animationDelay = `${Math.min(i, 9) * 55}ms`;
      root.appendChild(card);
    });
    return true;
  } catch {
    setStatus(
      'taskStatus',
      'We could not load tasks. Reload to try again.',
      true
    );
    return false;
  }
}

const PRIORITY_CLASS = {High: 'high', Medium: 'medium', Low: 'low'};

function priorityDot(priority) {
  return `<i class="p-dot ${PRIORITY_CLASS[priority] || ''}" title="${esc(priority)} priority" role="img" aria-label="${esc(priority)} priority"></i>`;
}

function priorityPill(priority) {
  return `<span class="pill ${PRIORITY_CLASS[priority] || ''}">${esc(priority)}</span>`;
}

const CLUSTER_ROWS = 3;
const TODO_ROWS = 4;
const TOPIC_ROWS = 5;

function toggleExpand(button, selector) {
  const box = button.closest(selector);
  const open = box.classList.toggle('open');
  button.textContent = open ? 'Show less' : button.dataset.label;
  button.setAttribute('aria-expanded', open ? 'true' : 'false');
}

// A card's height eases between its closed and open size (one element, a quarter second).
function easeHeight(el, change) {
  const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const from = el.getBoundingClientRect().height;
  change();
  if (reduced) return;
  const to = el.getBoundingClientRect().height;
  if (Math.abs(to - from) < 2) return;
  el.style.overflow = 'hidden';
  const anim = el.animate([{height: `${from}px`}, {height: `${to}px`}], {duration: 260, easing: 'cubic-bezier(0.16, 1, 0.3, 1)'});
  const done = () => { el.style.overflow = ''; };
  anim.finished.then(done, done);
}

function toggleCluster(button) {
  const box = button.closest('.cluster');
  easeHeight(box, () => {
    const open = box.classList.toggle('open');
    button.textContent = open ? 'Show less' : button.dataset.label;
    button.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (!open) box.querySelectorAll('.c-row.extra.is-open').forEach(row => closeClusterRow(row));
  });
}

function closeClusterRow(row) {
  const text = row.querySelector('.row-text');
  if (text.dataset.short !== undefined) text.innerHTML = text.dataset.short;
  row.classList.remove('is-open');
  row.querySelector('.row-open').setAttribute('aria-expanded', 'false');
  row.querySelector('.row-more').hidden = true;
}

// A row opens in place: the whole note, and a way into it. Loaded once, kept while the page lives.
const clusterNoteCache = new Map();
document.addEventListener('click', async e => {
  const opener = e.target.closest('.c-row .row-open');
  if (!opener) return;
  const row = opener.closest('.c-row');
  const box = row.closest('.cluster');
  const more = row.querySelector('.row-more');
  if (row.classList.contains('is-open')) { easeHeight(box, () => closeClusterRow(row)); return; }
  const id = Number(row.dataset.noteId);
  let note = clusterNoteCache.get(id);
  if (!note) {
    try {
      const r = await fetch(`/api/items/${id}`);
      if (!r.ok) throw new Error();
      note = await r.json();
      clusterNoteCache.set(id, note);
    } catch {
      more.innerHTML = '<p class="row-full">This note is no longer here.</p>';
    }
  }
  if (note) {
    // The row itself grows into the whole note (title, then body), so nothing is shown twice.
    const c = tileContent(note);
    const text = opener.querySelector('.row-text');
    if (text.dataset.short === undefined) text.dataset.short = text.innerHTML;
    const body = (c.body || '').trim();
    const cut = value => (value.length > 900 ? `${value.slice(0, 900)}…` : value);
    text.innerHTML = c.title && body && body !== c.title
      ? `<b class="rt-head">${esc(c.title)}</b><span class="rt-body">${esc(cut(body))}</span>`
      : `<span class="rt-body rt-only">${esc(cut(body || c.title || text.textContent))}</span>`;
    const saved = note.created_at ? new Date(note.created_at).toLocaleDateString([], {day: 'numeric', month: 'short'}) : '';
    more.innerHTML = `<div class="row-foot"><span class="row-meta">${saved ? `Saved ${esc(saved)}` : ''}</span><button type="button" class="ghost row-link">Open note</button></div>`;
    more.querySelector('.row-link').addEventListener('click', ev => { ev.stopPropagation(); openNoteSheet(note, row); });
  }
  easeHeight(box, () => {
    row.classList.add('is-open');
    opener.setAttribute('aria-expanded', 'true');
    more.hidden = false;
  });
});

const svg = inner => `<svg viewBox="0 0 24 24" aria-hidden="true">${inner}</svg>`;
const CLUSTER_STYLES = [
  {match: ['money', 'admin', 'finance', 'bill'], color: '#f59e0b', icon: svg('<rect x="3" y="6" width="18" height="13" rx="2.5"/><path d="M3 10.5h18M7 15h3"/>')},
  {match: ['learn', 'read', 'study'], color: '#06b6d4', icon: svg('<path d="M12 7c-1.6-1.5-4-2-7-2v13c3 0 5.4.5 7 2 1.6-1.5 4-2 7-2V5c-3 0-5.4.5-7 2z"/><path d="M12 7v13"/>')},
  {match: ['work', 'career', 'job'], color: '#ec4899', icon: svg('<rect x="3" y="7" width="18" height="13" rx="2.5"/><path d="M9 7V5.5A1.5 1.5 0 0 1 10.5 4h3A1.5 1.5 0 0 1 15 5.5V7M3 13h18"/>')},
  {match: ['health', 'fitness'], color: '#10b981', icon: svg('<path d="M12 20s-7.5-4.6-7.5-10.2A4.3 4.3 0 0 1 12 7.2a4.3 4.3 0 0 1 7.5 2.6C19.500 15.400 12 20 12 20z"/>')},
  {match: ['idea', 'startup', 'product'], color: '#8b5cf6', icon: svg('<path d="M9 18h6M10 21h4"/><path d="M12 3a6 6 0 0 0-3.600 10.800c.600.500 1.100 1.200 1.100 2.200h5c0-1 .5-1.700 1.100-2.200A6 6 0 0 0 12 3z"/>')},
  {match: ['travel', 'trip'], color: '#38bdf8', icon: svg('<path d="M21 3L10 14"/><path d="M21 3l-6.500 18-3.500-7.500L3.500 10 21 3z"/>')},
  {match: ['shop', 'errand'], color: '#fb923c', icon: svg('<path d="M5.500 8h13l1 12h-15l1-12z"/><path d="M9 8V7a3 3 0 0 1 6 0v1"/>')},
  {match: ['people', 'friend', 'family'], color: '#a78bfa', icon: svg('<circle cx="9" cy="8.500" r="3.200"/><path d="M3 20c0-3.300 2.700-6 6-6s6 2.700 6 6"/><path d="M16 5.600a3 3 0 0 1 0 5.800M18 14.500c1.900.900 3 2.700 3 5.500"/>')},
  {match: ['personal', 'reference', 'misc'], color: '#64748b', icon: svg('<path d="M6.500 3h11v18L12 17.500 6.500 21V3z"/>')}
];
const CLUSTER_FALLBACKS = ['#8b5cf6', '#06b6d4', '#10b981', '#f472b6', '#fbbf24'];
const ICON_FOLDER = svg('<path d="M3 7.500A2.500 2.500 0 0 1 5.500 5H9l2 2.500h7.500A2.500 2.500 0 0 1 21 10v7.500A2.500 2.500 0 0 1 18.500 20h-13A2.500 2.500 0 0 1 3 17.500v-10z"/>');

function clusterStyle(name, index) {
  const lowered = String(name || '').toLowerCase();
  const found = CLUSTER_STYLES.find(style => style.match.some(word => lowered.includes(word)));
  return found || {color: CLUSTER_FALLBACKS[index % CLUSTER_FALLBACKS.length], icon: ICON_FOLDER};
}

const CLUSTER_COLORS = ['#8b5cf6', '#06b6d4', '#10b981', '#f472b6', '#fbbf24'];
const ICON_LAYERS = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l9 5-9 5-9-5 9-5zM3 13l9 5 9-5"/></svg>';
const ICON_SPARK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/></svg>';
const ICON_TICK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.2 4.2L19 7"/></svg>';

function setOrgPill(kind, text) {
  // The header badge was removed (the Analysis card says the same thing); kept as a no-op for older callers
  const pill = document.getElementById('orgPill');
  if (!pill) return;
  pill.className = `phase-pill ${kind}`;
  document.getElementById('orgPillText').textContent = text;
}

function renderAnalysisEmpty() {
  setOrgPill('idle', 'Not analyzed yet');
  document.getElementById('orgLead').textContent =
    'Group everything into clusters, priorities and to-dos.';
  document.getElementById('clusterMeta').textContent = '';
  document.getElementById('aiOutput').innerHTML = `
    <div class="ins-head ok">${ICON_SPARK}<h3>Analysis</h3></div>
    <p class="ins-text">No saved analysis yet. Save a few notes, then run Analyze.</p>`;
  document.getElementById('orgGroups').innerHTML =
    '<div class="empty-card">Your clusters will appear here after the first analysis.</div>';
  document.getElementById('orgPriority').innerHTML = `
    <div class="ins-head"><h3>Priority mix</h3></div>
    <p class="ins-text">Appears after analysis.</p>`;
}

function renderAnalysis(data) {
  const generatedAt = data.generated_at ? timeAgo(data.generated_at) : null;
  const buckets = data.buckets || [];
  const todos = data.todos || [];
  const pv = data.priority_view || {High: [], Medium: [], Low: []};
  const noteCount = buckets.reduce((n, b) => n + (b.notes || []).length, 0);

  setOrgPill(data.is_stale ? 'warn' : 'ok', data.is_stale ? 'Stale' : 'Up to date');
  document.getElementById('orgLead').textContent =
    `Analyzed ${noteCount} ${noteCount === 1 ? 'item' : 'items'} into ${buckets.length} ${buckets.length === 1 ? 'cluster' : 'clusters'}, and found ${todos.length} ${todos.length === 1 ? 'to-do' : 'to-dos'}. New ones wait above until you add them.`;
  document.getElementById('clusterMeta').textContent =
    `${buckets.length} ${buckets.length === 1 ? 'cluster' : 'clusters'} · ${noteCount} ${noteCount === 1 ? 'item' : 'items'}`;

  document.getElementById('aiOutput').innerHTML = `
    <div class="ins-head ok">${ICON_SPARK}<h3>Analysis</h3></div>
    ${data.is_stale ? '<div class="banner warn stale-banner" role="status"><span>New or edited notes since this run.</span><button type="button" class="stale-btn" onclick="analyzeInbox()">Organize again</button></div>' : ''}
    <dl class="kv">
      <div><dt>Status</dt><dd>${data.is_stale ? 'Out of date' : 'Up to date'}</dd></div>
      ${generatedAt ? `<div><dt>Last organized</dt><dd>${esc(generatedAt)}</dd></div>` : ''}
    </dl>`;

  // Two independent columns: a card that opens grows on its own, its neighbour keeps its natural
  // height (no shared grid row stretching it). On narrow screens the columns dissolve into one
  // list in the original order.
  const cards = buckets.map((bucket, i) => {
        const notes = bucket.notes || [];
        const high = notes.filter(n => n.priority === 'High').length;
        const hidden = notes.length - CLUSTER_ROWS;
        const look = clusterStyle(bucket.name, i);
        return `
        <section class="cluster" style="--c:${look.color};--i:${i};order:${i}">
          <div class="cluster-top">
            <span class="c-icon">${look.icon}</span>
            <div class="c-title">
              <h3>${esc(bucket.name)}</h3>
              <span class="c-meta" data-total="${notes.length}">${notes.length} ${notes.length === 1 ? 'item' : 'items'}</span>
            </div>
          </div>
          <ul class="rows">
            ${notes.map((n, idx) => `<li class="c-row${idx >= CLUSTER_ROWS ? ' extra' : ''}" data-note-id="${Number(n.id)}"><button type="button" class="ghost row-open" aria-expanded="false"><span class="row-text">${clusterRowHtml(n)}</span>${priorityDot(n.priority)}</button><div class="row-more" hidden></div></li>`).join('')}
          </ul>
          ${hidden > 0 ? `<button type="button" class="more-btn" data-label="+${hidden} more" aria-expanded="false" onclick="toggleCluster(this)">+${hidden} more</button>` : ''}
        </section>`;
  });
  document.getElementById('orgGroups').innerHTML = buckets.length
    ? `<div class="cluster-col">${cards.filter((_, i) => i % 2 === 0).join('')}</div><div class="cluster-col">${cards.filter((_, i) => i % 2 === 1).join('')}</div>`
    : '<div class="empty-card">No notes yet.</div>';
  applyOrgFocus();


  const counts = {
    High: (pv.High || []).length,
    Medium: (pv.Medium || []).length,
    Low: (pv.Low || []).length
  };
  const total = counts.High + counts.Medium + counts.Low;
  document.getElementById('orgPriority').innerHTML = `
    <div class="ins-head"><h3>Priority mix</h3><span class="ins-meta">${total} ${total === 1 ? 'item' : 'items'}</span></div>
    <ul class="prio-rows">
      ${['High', 'Medium', 'Low'].map((level, i) => `
        <li>
          <div class="prio-row ${PRIORITY_CLASS[level]}" data-priority="${level}" style="--w:${total ? counts[level] / total : 0};--i:${i}"
            role="group" aria-label="${level} priority: ${counts[level]} of ${total}">
            <span class="pr-top"><span class="pr-name">${level}</span><span class="pr-num"><b>${counts[level]}</b></span></span>
            <span class="pr-track" aria-hidden="true"><i></i></span>
          </div>
        </li>`).join('')}
    </ul>`;
}

// ---- Settings: about you (preferences), privacy and AI, notifications. Every change saves at once.
const FEATURE_NAMES = {ask: 'Ask', organize: 'Organize', topics: 'Topic ideas', summary: 'Summary', assistant: 'Understanding a message', image: 'Image', voice: 'Voice note'};

function settingsRow(title, hint, control) {
  return `<div class="set-row"><span class="set-text"><b>${title}</b>${hint ? `<small>${hint}</small>` : ''}</span>${control ? `<span class="set-control">${control}</span>` : ''}</div>`;
}

function currentLifeInboxAppearance() {
  const root = document.documentElement;
  return {
    theme: root.dataset.workspaceTheme || 'classic',
    mode: root.dataset.colorMode || (root.dataset.theme === 'light' ? 'light' : 'dark'),
  };
}

function applyLifeInboxAppearance(settings) {
  const theme = ['classic', 'cosmic', 'cutie'].includes(settings?.theme) ? settings.theme : 'classic';
  const mode = theme === 'cosmic' ? 'dark' : theme === 'cutie' ? 'light' : settings?.mode === 'light' ? 'light' : 'dark';
  const root = document.documentElement;
  root.dataset.workspaceTheme = theme;
  root.dataset.colorMode = mode;
  if (theme === 'cutie' || (theme === 'classic' && mode === 'light')) root.dataset.theme = 'light';
  else delete root.dataset.theme;
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', theme === 'cosmic' ? '#091126' : theme === 'cutie' ? '#fff8fb' : mode === 'light' ? '#f6f5f2' : '#030303');
  document.dispatchEvent(new CustomEvent('appearance:changed', {detail: {theme, mode}}));
  return {theme, mode};
}

async function saveLifeInboxAppearance(theme, mode) {
  const previous = currentLifeInboxAppearance();
  const next = applyLifeInboxAppearance({theme, mode});
  try {
    return await fetchJson('/api/theme', {
      method: 'PUT', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(next),
    }, 'Unable to save your appearance.');
  } catch (error) {
    applyLifeInboxAppearance(previous);
    throw error;
  }
}
window.saveLifeInboxAppearance = saveLifeInboxAppearance;
window.applyLifeInboxAppearance = applyLifeInboxAppearance;
let appearanceOwnerId = Number(document.documentElement.dataset.appearanceOwnerId || 0) || null;
document.addEventListener('auth:user', event => {
  const userId = Number(event.detail?.id) || null;
  if (userId === appearanceOwnerId) return;
  appearanceOwnerId = userId;
  fetchJson('/api/theme', {}, 'Unable to load appearance preference.')
    .then(applyLifeInboxAppearance)
    .catch(() => applyLifeInboxAppearance({theme: 'classic', mode: 'dark'}));
});
document.addEventListener('auth:anonymous', () => { appearanceOwnerId = null; });

// Settings is a page of its own (#settings). It loads each time it opens, so it is always current.
function openSettings() { location.hash = '#settings'; }
window.addEventListener('hashchange', () => { if (location.hash === '#settings') renderSettings(); });
if (location.hash === '#settings') renderSettings();

async function renderSettings() {
  const body = document.getElementById('settingsBody');
  try {
    const [prefs, privacy, notify, writing, me, appearance] = await Promise.all([
      fetchJson('/api/preferences', {}, 'Unable to load settings.'),
      fetchJson('/api/privacy', {}, 'Unable to load settings.'),
      fetchJson('/api/notifications', {}, 'Unable to load settings.'),
      fetchJson('/api/writing', {}, 'Unable to load settings.'),
      fetchJson('/api/auth/me', {}, 'Unable to load settings.'),
      fetchJson('/api/theme', {}, 'Unable to load appearance settings.'),
    ]);
    const health = await fetchJson('/api/health', {}, 'Unable to load settings.').catch(() => ({}));
    const DEMO_EMAIL = 'dev@life-inbox.test';
    const inDemo = Boolean(me && me.email === DEMO_EMAIL);
    const demoCard = !health.dev_login_enabled ? '' : `
      <section class="panel set-card" id="demoAccountCard" aria-labelledby="demoAccountTitle">
        <h2 id="demoAccountTitle">Demo account <small class="demo-badge">DEMO DATA</small></h2>
        ${inDemo
          ? settingsRow('You are in the demo account', 'A small sample workspace: notes in every topic, overdue, due-today and upcoming tasks, reminders, parked ideas, related notes and focus history. Nothing here is real.',
              '<button type="button" class="secondary" id="demoReset">Reset demo data</button> <button type="button" class="secondary" id="demoLeave">Sign out of demo</button>')
          : settingsRow('Sign in to the demo account', 'One click, no password. Opens a small sample workspace that shows every feature, ready for a demo. Your own notes stay in your account.',
              '<button type="button" id="demoSignIn">Sign in to demo account</button>')}
        <p class="status muted" id="demoAccountStatus" role="status" aria-live="polite"></p>
      </section>`;
    const hidden = h => Object.entries(h || {}).map(([k, n]) => `${n} ${k}${n > 1 ? 's' : ''}`).join(', ');
    const aiProviderName = ({ollama: 'Phi-3 on this computer', openai: 'OpenAI', gemini: 'Gemini', claude: 'Claude'})[privacy.ai_provider] || 'AI model';
    const aiHint = privacy.ai_configured
      ? `${aiProviderName} is connected${privacy.ai_provider_source === 'session' ? ' with your own key (saved securely to your account)' : ''}. ${privacy.ai_enabled ? 'AI is on.' : 'AI is off; built-in behavior is being used.'}`
      : 'No model is connected, so built-in behavior is used.';
    const sent = privacy.last_sent.slice(0, 3).map(p => settingsRow(
      `${esc(FEATURE_NAMES[p.feature] || p.feature)} · ${esc(timeAgo(p.sent_at))}`,
      `${p.items ? `${p.items} item${p.items > 1 ? 's' : ''} · ` : ''}${p.chars} characters${hidden(p.hidden) ? ` · hidden: ${esc(hidden(p.hidden))}` : ''}${p.preview ? `<br>“${esc(p.preview)}”` : ''}`
    )).join('');
    body.innerHTML = `
      <section class="panel set-card">
        <h2>About you</h2>
        ${settingsRow('Your name', 'Ask greets you with it.', `<input type="text" id="setName" maxlength="60" autocomplete="name" value="${esc(me && me.display_name !== 'Local Owner' ? me.display_name : '')}" placeholder="Your first name" aria-label="Your name">`)}
        ${prefs.length ? prefs.map(p => settingsRow(esc(p.label), `From ${esc(p.source)} · ${esc(friendlyDate(p.updated_at))}`,
          `${p.source === 'chat' ? `<button type="button" class="secondary" data-edit-pref="${esc(p.key)}" data-value="${esc(p.value)}" data-label="${esc(p.label)}">Edit</button>` : ''} <button type="button" class="secondary" data-forget="${esc(p.key)}">Forget</button>`)).join('')
          : settingsRow('Nothing remembered yet', 'Tell Ask “keep my daily plan to three tasks” and it will ask before remembering.')}
      </section>
      <section class="panel set-card">
        <h2>Privacy and AI</h2>
        ${settingsRow('Use AI for organizing, Ask, Copilot and summaries', aiHint,
          `<input type="checkbox" id="setAi" ${privacy.ai_enabled ? 'checked' : ''} aria-label="Use AI">`)}
        ${settingsRow('Gemini', 'Connect Google Gemini to try model-backed features.',
          `<button type="button" class="ai-connect-trigger" id="setGemini" aria-expanded="false" aria-controls="geminiConnectPanel"><span aria-hidden="true">✦</span> ${privacy.ai_provider === 'gemini' ? 'Gemini connected' : 'Connect Gemini'}</button>`)}
        <div class="gemini-connect-panel" id="geminiConnectPanel" hidden>
          <p>Get an API key from <a href="https://aistudio.google.com/app/apikey" target="_blank" rel="noopener noreferrer">Google AI Studio</a>. Google AI Pro is a consumer subscription and does not include Gemini API access or quota; the API key's project must have Gemini API access. Connect checks it with one short request, which may use API quota. The key is saved to your account, encrypted, so it keeps working after the server restarts. It is never shown again or saved in your browser; use Forget key to remove it. When you use a text model feature, its redacted prompt is sent to Google Gemini. Voice transcription uses OpenAI. Image descriptions use OpenAI only when vision is enabled. Gemini currently handles text features only.</p>
          <label class="gemini-key-label" for="geminiModel">Gemini model ID</label>
          <div class="gemini-connect-controls gemini-model-controls">
            <input type="text" id="geminiModel" maxlength="128" value="${esc(privacy.gemini_model || 'gemini-3.8-flash')}" spellcheck="false" placeholder="gemini-3.8-flash" aria-label="Gemini model ID">
            ${privacy.ai_provider === 'gemini' ? '<button type="button" class="secondary" id="applyGeminiModel">Apply model</button>' : ''}
          </div>
          <small class="gemini-model-help">Gemini generateContent expects the model ID in its endpoint path. Enter an ID enabled for your API project.</small>
          <label class="gemini-key-label" for="geminiApiKey">Gemini API key</label>
          <div class="gemini-connect-controls">
            <input type="password" id="geminiApiKey" autocomplete="off" spellcheck="false" placeholder="Paste your Gemini key" aria-label="Gemini API key">
            <button type="button" class="secondary" id="connectGemini">Connect</button>
            ${privacy.ai_provider === 'gemini' && privacy.ai_provider_source === 'session' ? '<button type="button" class="secondary" id="disconnectGemini">Forget key</button>' : ''}
            <button type="button" class="gemini-cancel" id="cancelGemini">Cancel</button>
          </div>
          <small class="gemini-connect-status" id="geminiConnectStatus" role="status" aria-live="polite"></small>
        </div>
        ${sent || settingsRow('Nothing sent to AI yet', 'When something is sent, it shows here, with phone numbers, emails and card numbers hidden.')}
        ${privacy.files_sent_when_used.length ? settingsRow('Sent only when you use it', esc(privacy.files_sent_when_used.join(' · '))) : ''}
        ${settingsRow('Never sent', esc(privacy.never_sent.join(' · ')))}
      </section>
      <section class="panel set-card">
        <h2>Notifications</h2>
        ${settingsRow('Heads-ups on Today', 'Deadlines, waiting on someone, things you said you’d do.', `<input type="checkbox" id="setHeads" ${notify.heads_up ? 'checked' : ''} aria-label="Heads-ups on Today">`)}
        ${settingsRow('At most per day', '', `<input type="number" id="setMax" min="1" max="10" value="${notify.heads_up_max}" aria-label="Heads-ups per day">`)}
        ${settingsRow('Quiet hours', 'Reminders that fall inside are held until they end, never dropped.',
          `<input type="time" id="setQuietStart" value="${notify.quiet_start || ''}" aria-label="Quiet hours start"> <input type="time" id="setQuietEnd" value="${notify.quiet_end || ''}" aria-label="Quiet hours end">`)}
        ${settingsRow('Browser pop-ups', 'While Life Inbox is open.', `<input type="checkbox" id="setBrowser" ${notify.browser ? 'checked' : ''} aria-label="Browser pop-ups">`)}
        ${settingsRow('Email reminders', 'Only if this server has email set up.', `<input type="checkbox" id="setEmail" ${notify.email ? 'checked' : ''} aria-label="Email reminders">`)}
      </section>
      <section class="panel set-card">
        <h2>Writing</h2>
        ${settingsRow('Suggest the next word', 'From words you have written before. Press Tab to take it.', `<input type="checkbox" id="setSuggest" ${writing.suggest ? 'checked' : ''} aria-label="Suggest the next word">`)}
        ${settingsRow('Fix clear typos', 'Like “teh” to “the”. Names and Hinglish are left alone. Backspace right after puts your word back.', `<input type="checkbox" id="setAutocorrect" ${writing.autocorrect ? 'checked' : ''} aria-label="Fix clear typos">`)}
        ${writing.kept.length ? settingsRow('Words you kept as typed', esc(writing.kept.slice(-8).join(', ')) + (writing.kept.length > 8 ? ` and ${writing.kept.length - 8} more` : ''),
          '<button type="button" class="secondary" id="setKeptClear">Clear</button>') : ''}
      </section>
      <section class="panel set-card appearance-theme-section" aria-labelledby="appearanceThemeTitle">
        <div class="appearance-theme-heading"><div><p class="home-kicker">MAKE THIS SPACE YOURS</p><h2 id="appearanceThemeTitle">Appearance &amp; Themes</h2></div><p>Choose a visual style for your workspace. It saves to your account and follows you across sessions.</p></div>
        <div class="appearance-theme-grid" role="radiogroup" aria-label="Workspace theme">
          <label class="appearance-theme-option theme-option-cosmic">
            <input type="radio" name="appearanceTheme" value="cosmic" ${appearance.theme === 'cosmic' ? 'checked' : ''}>
            <span class="appearance-theme-preview" aria-hidden="true"><span class="preview-top"><i></i><i></i><i></i></span><span class="preview-content"><i class="preview-orbit"></i><b></b><b></b><b></b><span class="preview-swatch-row"><i></i><i></i><i></i></span></span></span>
            <span class="appearance-theme-copy"><b>Cosmic Stardust</b><small>Midnight blues, twinkling stars, quiet nebulae, and a serene universe of your own.</small></span>
          </label>
          <label class="appearance-theme-option theme-option-cutie">
            <input type="radio" name="appearanceTheme" value="cutie" ${appearance.theme === 'cutie' ? 'checked' : ''}>
            <span class="appearance-theme-preview" aria-hidden="true"><span class="preview-top"><i></i><i></i><i></i></span><span class="preview-content"><i class="preview-cloud"></i><b></b><b></b><b></b><span class="preview-swatch-row"><i></i><i></i><i></i></span></span></span>
            <span class="appearance-theme-copy"><b>Cutie Patootie</b><small>Warm pastels, soft shapes and a cheerful planner feel, made for grown-up focus.</small></span>
          </label>
          <label class="appearance-theme-option theme-option-classic">
            <input type="radio" name="appearanceTheme" value="classic" ${appearance.theme === 'classic' ? 'checked' : ''}>
            <span class="appearance-theme-preview" aria-hidden="true"><span class="preview-top"><i></i><i></i><i></i></span><span class="preview-content"><i class="preview-classic-mark"></i><b></b><b></b><b></b><span class="preview-swatch-row"><i></i><i></i><i></i></span></span></span>
            <span class="appearance-theme-copy"><b>Classic Life Inbox</b><small>The familiar Life Inbox look, with its existing dark and light options.</small></span>
          </label>
        </div>
        <div class="appearance-classic-mode" ${appearance.theme !== 'classic' ? 'hidden' : ''}>
          <label><input type="checkbox" id="appearanceClassicLight" ${appearance.mode === 'light' ? 'checked' : ''}> Use the Classic light appearance</label>
          <span>Only applies while Classic Life Inbox is selected.</span>
        </div>
        <p class="appearance-theme-status" id="appearanceThemeStatus" role="status" aria-live="polite"></p>
      </section>
      ${demoCard}
      <details class="panel set-card" id="dangerZone">
        <summary><b>Advanced account actions</b> <small>This is intentionally tucked away.</small></summary>
        <p class="hint">Permanently erase this account’s Library, Tasks, chats, saved places, and AI-derived index. Your sign-in remains.</p>
        <button type="button" class="danger" id="clearAccountData">Delete all account data</button>
        <hr>
        <p class="hint">Demo profiles replace this account’s current data. They do not call Phi-3 while loading.</p>
        <button type="button" class="secondary" id="loadCompactDemo">Load compact Ask demo</button>
        <button type="button" class="secondary" id="loadShowcaseDemo">Load feature showcase (sample data)</button>
      </details>`;
    // Demo account: one click into a small sample workspace (local developer sign-in only).
    const demoStatus = text => { const el = body.querySelector('#demoAccountStatus'); if (el) el.textContent = text; };
    const loadLiteDemo = async refresh => {
      const r = await fetch(`/api/demo-workspace/${refresh ? 'refresh' : 'load'}?size=lite`, {method: 'POST', headers: {'X-Life-Inbox-Demo': '1'}});
      if (r.status === 404) throw new Error('Sample data is turned off on this server. Start it with LIFE_INBOX_ENABLE_DEMO_TOOLS=1.');
      if (!r.ok) throw new Error('Could not load the sample data.');
      return r.json();
    };
    body.querySelector('#demoSignIn')?.addEventListener('click', async e => {
      const button = e.currentTarget;
      button.disabled = true;
      demoStatus('Opening the demo account…');
      try {
        const r = await fetch('/api/auth/dev-login', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({email: DEMO_EMAIL, display_name: 'Demo'})});
        if (!r.ok) throw new Error('Could not open the demo account.');
        const state = await fetch('/api/demo-workspace').then(x => (x.ok ? x.json() : null)).catch(() => null);
        if (state && !state.loaded) { demoStatus('Adding the sample data…'); await loadLiteDemo(false); }
        location.hash = '#overview';
        location.reload();
      } catch (error) {
        demoStatus(error.message || 'Could not open the demo account.');
        button.disabled = false;
      }
    });
    body.querySelector('#demoReset')?.addEventListener('click', async e => {
      const button = e.currentTarget;
      button.disabled = true;
      demoStatus('Resetting the sample data…');
      try {
        const counts = await loadLiteDemo(true);
        demoStatus(`Fresh sample data: ${counts.items} notes, ${counts.tasks} tasks, ${counts.topics} topics.`);
      } catch (error) {
        demoStatus(error.message || 'Could not reset the sample data.');
      } finally { button.disabled = false; }
    });
    body.querySelector('#demoLeave')?.addEventListener('click', async () => {
      try { await fetch('/api/auth/logout', {method: 'POST'}); } catch { /* reload anyway */ }
      location.hash = '#capture';
      location.reload();
    });
    body.querySelectorAll('input[name="appearanceTheme"]').forEach(control => control.addEventListener('change', async () => {
      if (!control.checked) return;
      const previous = appearance.theme;
      const nextTheme = control.value;
      const modeRow = body.querySelector('.appearance-classic-mode');
      modeRow.hidden = nextTheme !== 'classic';
      setStatus('appearanceThemeStatus', 'Saving your theme…');
      try {
        await saveLifeInboxAppearance(nextTheme, nextTheme === 'cutie' ? 'light' : 'dark');
        setStatus('appearanceThemeStatus', `${control.closest('.appearance-theme-option').querySelector('.appearance-theme-copy b').textContent} selected.`);
      } catch (error) {
        body.querySelector(`input[name="appearanceTheme"][value="${previous}"]`).checked = true;
        modeRow.hidden = previous !== 'classic';
        setStatus('appearanceThemeStatus', error.message || 'Could not save this theme.', true);
      }
    }));
    body.querySelector('#appearanceClassicLight').addEventListener('change', async event => {
      try {
        await saveLifeInboxAppearance('classic', event.target.checked ? 'light' : 'dark');
        setStatus('appearanceThemeStatus', 'Classic appearance updated.');
      } catch (error) {
        event.target.checked = !event.target.checked;
        setStatus('appearanceThemeStatus', error.message || 'Could not save the Classic appearance.', true);
      }
    });
    body.querySelectorAll('[data-edit-pref]').forEach(b => b.addEventListener('click', async () => {
      const value = window.prompt('Update this remembered preference', b.dataset.value);
      if (value === null) return;
      const label = window.prompt('Preference name shown in Settings', b.dataset.label);
      if (label === null) return;
      try {
        const r = await fetch(`/api/preferences/${encodeURIComponent(b.dataset.editPref)}`, {
          method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({value, label})
        });
        if (!r.ok) throw new Error();
        setStatus('settingsStatus', 'Preference updated.');
        renderSettings();
      } catch {
        setStatus('settingsStatus', 'Couldn’t update that preference.', true);
      }
    }));
    body.querySelectorAll('[data-forget]').forEach(b => b.addEventListener('click', async () => {
      b.disabled = true;
      try {
        const r = await fetch(`/api/preferences/${encodeURIComponent(b.dataset.forget)}`, {method: 'DELETE'});
        if (!r.ok) throw new Error();
        setStatus('settingsStatus', 'Forgotten.');
        renderSettings();
      } catch {
        b.disabled = false;
        setStatus('settingsStatus', 'Couldn’t forget that. Nothing changed.', true);
      }
    }));
    // Every change saves at once. If it fails, the control goes back to what is really saved.
    const save = async (url, payload, done, control) => {
      try {
        const r = await fetch(url, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
        if (!r.ok) throw new Error();
        setStatus('settingsStatus', done);
        loadAttention({quiet: true});
        return true;
      } catch {
        setStatus('settingsStatus', 'Couldn’t save that. Nothing changed.', true);
        if (control && control.type === 'checkbox') control.checked = !control.checked;
        else renderSettings();
        return false;
      }
    };
    body.querySelector('#setAi').addEventListener('change', e => save('/api/privacy', {ai_enabled: e.target.checked}, e.target.checked ? 'AI is on.' : 'AI is off. Built-in rules only.', e.target));
    const geminiPanel = body.querySelector('#geminiConnectPanel');
    const geminiInput = body.querySelector('#geminiApiKey');
    const geminiModelInput = body.querySelector('#geminiModel');
    const geminiStatus = body.querySelector('#geminiConnectStatus');
    body.querySelector('#setGemini').addEventListener('click', () => {
      geminiPanel.hidden = !geminiPanel.hidden;
      body.querySelector('#setGemini').setAttribute('aria-expanded', String(!geminiPanel.hidden));
      if (!geminiPanel.hidden) geminiInput.focus();
      else geminiInput.value = '';
    });
    body.querySelector('#cancelGemini').addEventListener('click', () => {
      geminiPanel.hidden = true;
      geminiInput.value = '';
      body.querySelector('#setGemini').setAttribute('aria-expanded', 'false');
      geminiStatus.textContent = '';
    });
    body.querySelector('#connectGemini').addEventListener('click', async e => {
      const button = e.currentTarget;
      const key = geminiInput.value.trim();
      if (!key) { geminiStatus.textContent = 'Paste your Gemini API key first.'; return; }
      button.disabled = true;
      geminiStatus.textContent = 'Checking the key with Gemini…';
      try {
        const r = await fetch('/api/ai/gemini/connect', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({api_key: key, model: geminiModelInput.value.trim()})});
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || 'Gemini could not connect. Check the key and try again.');
        geminiInput.value = '';
        setStatus('settingsStatus', `Gemini connected for this session (${data.model}).`);
        await renderSettings();
      } catch (err) {
        geminiInput.value = '';
        geminiStatus.textContent = err.message || 'Gemini could not connect. Check the key and try again.';
      } finally {
        button.disabled = false;
      }
    });
    body.querySelector('#applyGeminiModel')?.addEventListener('click', async e => {
      const button = e.currentTarget;
      button.disabled = true;
      geminiStatus.textContent = 'Checking this model with Gemini…';
      try {
        const r = await fetch('/api/ai/gemini/model', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({model: geminiModelInput.value.trim()})});
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || 'Gemini could not use this model. Check its model ID and API project access.');
        setStatus('settingsStatus', `Gemini model set to ${data.model}.`);
        await renderSettings();
      } catch (err) {
        geminiStatus.textContent = err.message || 'Gemini could not use this model. Check its model ID and API project access.';
      } finally {
        button.disabled = false;
      }
    });
    body.querySelector('#disconnectGemini')?.addEventListener('click', async e => {
      e.currentTarget.disabled = true;
      geminiStatus.textContent = 'Disconnecting Gemini…';
      try {
        const r = await fetch('/api/ai/gemini/connect', {method: 'DELETE'});
        if (!r.ok) throw new Error();
        setStatus('settingsStatus', 'Gemini disconnected.');
        await renderSettings();
      } catch {
        e.currentTarget.disabled = false;
        geminiStatus.textContent = 'Could not disconnect Gemini. Try again.';
      }
    });
    body.querySelector('#setHeads').addEventListener('change', e => save('/api/notifications', {heads_up: e.target.checked}, 'Saved.', e.target));
    body.querySelector('#setMax').addEventListener('change', e => save('/api/notifications', {heads_up_max: Number(e.target.value)}, 'Saved.', e.target));
    body.querySelector('#setBrowser').addEventListener('change', async e => {
      if (await save('/api/notifications', {browser: e.target.checked}, 'Saved.', e.target)) notifySettings.browser = e.target.checked;
    });
    const nameInput = body.querySelector('#setName');
    nameInput.addEventListener('change', async () => {
      const name = nameInput.value.trim();
      if (!name) { nameInput.value = me.display_name !== 'Local Owner' ? me.display_name : ''; return; }
      if (await save('/api/auth/me', {display_name: name}, `Hi, ${name.split(/\s+/)[0]}.`, nameInput)) { me.display_name = name; loadAskWelcome(); }
    });
    nameInput.addEventListener('keydown', e => { if (e.key === 'Enter') nameInput.blur(); });
    body.querySelector('#setKeptClear')?.addEventListener('click', async () => {
      if (await save('/api/writing', {clear_kept: true}, 'Autocorrect may fix those words again.')) { window.reloadWritingHelp?.(); renderSettings(); }
    });
    body.querySelector('#clearAccountData')?.addEventListener('click', async () => {
      const confirmation = window.prompt('This permanently erases this account’s Life Inbox data. Type DELETE MY DATA to continue.');
      if (confirmation !== 'DELETE MY DATA') return;
      const button = body.querySelector('#clearAccountData');
      button.disabled = true;
      try {
        const r = await fetch('/api/account/data?confirm=DELETE%20MY%20DATA', {method: 'DELETE'});
        if (!r.ok) throw new Error();
        const result = await r.json();
        setStatus('settingsStatus', `Deleted ${result.deleted_items} Library item(s) and ${result.deleted_tasks} task(s). Start fresh ✨`);
        await renderSettings();
        loadNotes(); loadTasks();
      } catch {
        button.disabled = false;
        setStatus('settingsStatus', 'Couldn’t erase data. Nothing was changed.', true);
      }
    });
    const loadDemoProfile = async (profile, phrase) => {
      if (window.prompt(`This replaces this account’s current data. Type ${phrase} to continue.`) !== phrase) return;
      const button = body.querySelector(profile === 'compact' ? '#loadCompactDemo' : '#loadShowcaseDemo');
      button.disabled = true;
      try {
        const size = profile === 'showcase' ? '&size=lite' : '';
        const r = await fetch(`/api/demo-profiles/${profile}?confirm=${encodeURIComponent(phrase)}${size}`, {method: 'POST'});
        if (!r.ok) throw new Error();
        setStatus('settingsStatus', profile === 'compact' ? 'Compact Ask demo loaded ✨' : 'Feature showcase loaded — opening your Overview…');
        loadNotes(); loadTasks(); loadAttention({quiet: true});
        if (profile === 'showcase') { location.hash = '#overview'; location.reload(); }
      } catch {
        button.disabled = false;
        setStatus('settingsStatus', 'Couldn’t load the demo profile. Your current data may be unchanged.', true);
      }
    };
    body.querySelector('#loadCompactDemo')?.addEventListener('click', () => loadDemoProfile('compact', 'LOAD COMPACT DEMO'));
    body.querySelector('#loadShowcaseDemo')?.addEventListener('click', () => loadDemoProfile('showcase', 'LOAD FEATURE SHOWCASE'));
    ['Suggest', 'Autocorrect'].forEach(name => body.querySelector(`#set${name}`).addEventListener('change', async e => {
      if (await save('/api/writing', {[name.toLowerCase()]: e.target.checked}, 'Saved.', e.target)) window.reloadWritingHelp?.();
    }));
    body.querySelector('#setEmail').addEventListener('change', e => save('/api/notifications', {email: e.target.checked}, 'Saved.', e.target));
    const quiet = () => {
      const start = body.querySelector('#setQuietStart').value, end = body.querySelector('#setQuietEnd').value;
      if (start && end) save('/api/notifications', {quiet_start: start, quiet_end: end}, `Quiet from ${start} to ${end}.`);
      else if (!start && !end) save('/api/notifications', {clear_quiet_hours: true}, 'No quiet hours.');
    };
    body.querySelector('#setQuietStart').addEventListener('change', quiet);
    body.querySelector('#setQuietEnd').addEventListener('change', quiet);
  } catch (err) {
    body.innerHTML = `<p class="status error">${esc(err.message)}</p>`;
  }
}

// ---- People & places: tap a name, or type any word, and the clusters show only the notes about it.
// Names come from what your notes mention;
// matching uses the same search as Library, so "food" also finds your dinner plans.
let orgFocus = null;  // {word, ids: Set of item ids}

async function loadConnections() {
  const card = document.getElementById('connCard');
  if (!card) return;
  let top = [];
  try {
    const graph = await fetchJson('/api/graph', {}, 'Unable to load connections.');
    const degree = {};
    for (const e of graph.edges) { degree[e.to] = (degree[e.to] || 0) + 1; degree[e.from] = (degree[e.from] || 0) + 1; }
    top = graph.nodes
      .filter(n => n.kind === 'person' || n.kind === 'place')
      .sort((a, b) => (degree[b.id] || 0) - (degree[a.id] || 0))
      .slice(0, 8);
  } catch { /* the word box still works */ }
  card.hidden = false;
  const chips = document.getElementById('connChips');
  chips.innerHTML = '';
  chips.hidden = !top.length;
  for (const n of top) chips.append(actionButton(n.label, 'chip', () => showConnection(n.label)));
  markActiveChip();
}

document.getElementById('connFind')?.addEventListener('submit', event => {
  event.preventDefault();
  const word = document.getElementById('connWord').value.trim();
  if (word) showConnection(word);
});

function markActiveChip() {
  const word = orgFocus ? orgFocus.word.toLowerCase() : '';
  document.querySelectorAll('#connChips button').forEach(b => b.classList.toggle('is-active', b.textContent.toLowerCase() === word));
}

async function showConnection(word) {
  const root = document.getElementById('connDetail');
  if (orgFocus && orgFocus.word.toLowerCase() === word.toLowerCase()) { clearOrgFocus(); return; }  // tap again to clear
  let hits;
  try {
    hits = await fetchJson(`/api/search?q=${encodeURIComponent(word)}&limit=25`, {}, 'Unable to search your notes.');
  } catch (err) {
    root.innerHTML = `<p class="ins-text">${esc(err.message)}</p>`;
    return;
  }
  const seen = new Map();
  for (const h of hits) if (!seen.has(h.item_id)) seen.set(h.item_id, h);
  const notes = [...seen.values()];
  orgFocus = {word, ids: new Set(notes.map(n => n.item_id))};
  root.innerHTML = '';  // the notes themselves show in the clusters, not again here
  markActiveChip();
  applyOrgFocus();
}

// Show only the matching notes in the clusters (each cluster opens fully), hide clusters with none.
function applyOrgFocus() {
  const groups = document.getElementById('orgGroups');
  const banner = document.getElementById('orgFocus');
  if (!groups || !banner) return;
  groups.classList.toggle('is-focused', Boolean(orgFocus));
  let shown = 0;
  groups.querySelectorAll('.cluster').forEach(box => {
    let match = 0;
    box.querySelectorAll('.c-row').forEach(row => {
      const hit = Boolean(orgFocus) && orgFocus.ids.has(Number(row.dataset.noteId));
      row.classList.toggle('is-match', hit);
      if (hit) match += 1;
    });
    box.classList.toggle('no-match', Boolean(orgFocus) && !match);
    const meta = box.querySelector('.c-meta[data-total]');
    if (meta) {
      const total = Number(meta.dataset.total);
      meta.textContent = orgFocus ? `${match} of ${total}` : `${total} ${total === 1 ? 'item' : 'items'}`;
    }
    shown += match;
  });
  banner.hidden = !orgFocus;
  if (!orgFocus) { banner.innerHTML = ''; return; }
  banner.innerHTML = `<span>${shown ? `Showing ${shown} note${shown === 1 ? '' : 's'} about <b>${esc(orgFocus.word)}</b>` : `No sorted notes about <b>${esc(orgFocus.word)}</b>`}</span><button type="button" class="ghost org-focus-clear">Show all</button>`;
  banner.querySelector('.org-focus-clear').addEventListener('click', clearOrgFocus);
}

function clearOrgFocus() {
  orgFocus = null;
  markActiveChip();
  applyOrgFocus();
  const root = document.getElementById('connDetail');
  if (root) root.innerHTML = '';
  const input = document.getElementById('connWord');
  if (input) input.value = '';
}

async function loadLatestAnalysis() {
  try {
    const data = await fetchJson(
      '/api/analyze/latest',
      undefined,
      'Unable to load saved analysis.'
    );
    if (!data) {
      renderAnalysisEmpty();
      setStatus('analysisStatus', '');
      return;
    }

    populateCategoryFilter(data);
    renderAnalysis(data);
    loadProposals();
    // Staleness is already shown by the status pill and the Analysis card.
    setStatus('analysisStatus', '');
  } catch {
    setStatus(
      'analysisStatus',
      'We could not load the saved analysis. You can try analyzing again.',
      true
    );
  }
}

// ---- Tasks Organize found wait here as proposals: one card per note, "Add" or "Cancel".
// Nothing becomes a task until the person says so; a cancelled one is never proposed again.
let proposalIds = new Set();
const PROPOSAL_CARDS_SHOWN = 4;

async function loadProposals() {
  const root = document.getElementById('orgProposals');
  if (!root) return;
  let groups;
  try { groups = await fetchJson('/api/proposals', undefined, 'proposals'); } catch { return; }
  proposalIds = new Set(groups.flatMap(g => g.tasks.map(t => t.id)));
  root.innerHTML = '';
  root.hidden = !groups.length;
  groups.forEach((group, i) => {
    const card = proposalGroupCard(group);
    if (i >= PROPOSAL_CARDS_SHOWN) card.hidden = true;
    root.append(card);
  });
  if (groups.length > PROPOSAL_CARDS_SHOWN) {
    const more = document.createElement('button');
    more.type = 'button';
    more.className = 'ghost prop-more';
    more.textContent = `Show ${groups.length - PROPOSAL_CARDS_SHOWN} more`;
    more.addEventListener('click', () => { root.querySelectorAll('.prop-card[hidden]').forEach(c => { c.hidden = false; }); more.remove(); });
    root.append(more);
  }
}

function proposalMeta(task) {
  const when = task.due_on ? friendlyDate(task.due_on) : (task.timing_text || 'No date');
  return `${when} · ${task.priority}`;
}

function proposalGroupCard(group) {
  const n = group.tasks.length;
  const card = document.createElement('section');
  card.className = 'prop-card';
  const source = (group.sources || [])[0];
  card.innerHTML = `
    <h3 class="prop-q">${n === 1 ? 'Add this task from your note?' : `Add ${n} tasks from this note?`}</h3>
    ${source ? '<p class="prop-src">From <button type="button" class="ghost source-link"></button></p>' : ''}
    <ul class="prop-list">${group.tasks.map(t => `<li><span class="prop-text">${esc(t.text)}</span><span class="prop-meta">${esc(proposalMeta(t))}</span></li>`).join('')}</ul>
    <div class="prop-actions"><button type="button" class="btn-shiny prop-add">${n === 1 ? 'Add task' : `Add ${n} tasks`}</button><button type="button" class="secondary prop-cancel">Cancel</button></div>`;
  if (source) {
    const link = card.querySelector('.source-link');
    link.textContent = source.label;
    link.addEventListener('click', () => openNoteById(source.id, link));
  }
  const ids = group.tasks.map(t => t.id);
  const decide = async accept => {
    card.querySelectorAll('.prop-actions button').forEach(b => { b.disabled = true; });
    try {
      await fetchJson(`/api/proposals/${accept ? 'accept' : 'decline'}`, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({task_ids: ids})
      }, 'Unable to save that.');
    } catch {
      card.querySelectorAll('.prop-actions button').forEach(b => { b.disabled = false; });
      setStatus('analysisStatus', 'We could not save that. Please try again.', true);
      return;
    }
    ids.forEach(id => proposalIds.delete(id));
    easeHeight(card.parentElement, () => card.remove());
    const root = document.getElementById('orgProposals');
    if (!root.querySelector('.prop-card:not([hidden])')) root.querySelector('.prop-card[hidden]')?.removeAttribute('hidden');
    if (!root.querySelector('.prop-card')) { root.hidden = true; root.innerHTML = ''; }
    if (accept) {
      if (window.lifeInboxToast) {
        window.lifeInboxToast(n === 1 ? 'Task added.' : `${n} tasks added.`, 'success', {actionLabel: 'View', onAction: () => { location.hash = '#tasks'; }});
      }
      loadTasks({quiet: true});
      loadAttention({quiet: true});
    }
  };
  card.querySelector('.prop-add').addEventListener('click', () => decide(true));
  card.querySelector('.prop-cancel').addEventListener('click', () => decide(false));
  return card;
}

async function analyzeInbox() {
  if (isAnalyzingInbox) return;

  isAnalyzingInbox = true;
  setButtonBusy(
    'analyzeButton',
    true,
    'Analyzing…',
    'Analyze Entire Inbox with AI'
  );
  setStatus('analysisStatus', 'Analyzing your saved notes…');

  try {
    const data = await fetchJson(
      '/api/analyze',
      {method: 'POST'},
      'Unable to analyze inbox.'
    );
    populateCategoryFilter(data);
    renderAnalysis(data);
    await loadProposals();
    await loadTasks();
    await loadTopics();
    await loadDashboard();
    setStatus('analysisStatus', 'Analysis complete.');
    openInboxAnalysis(document.getElementById('analyzeButton'));
  } catch {
    setStatus(
      'analysisStatus',
      'We could not analyze your inbox. Your notes are still here—please try again.',
      true
    );
  } finally {
    isAnalyzingInbox = false;
    setButtonBusy(
      'analyzeButton',
      false,
      'Analyzing…',
      'Analyze Entire Inbox with AI'
    );
  }
}

const itemPagination = LifeInboxPagination.createState(
  LifeInboxPagination.PAGE_SIZE
);

function updateLoadMoreButton(failureMessage) {
  const existingMore = document.getElementById('loadMoreItems');
  if (existingMore) existingMore.remove();
  if (!itemPagination.hasMore) return;

  const root = document.getElementById('notes');
  const more = document.createElement('button');
  more.id = 'loadMoreItems';
  more.type = 'button';
  more.className = 'secondary';
  more.textContent = itemPagination.listRequestInFlight
    ? 'Loading…'
    : 'Load more';
  more.disabled = itemPagination.listRequestInFlight;
  more.setAttribute(
    'aria-busy',
    String(itemPagination.listRequestInFlight)
  );
  more.addEventListener('click', () => {
    if (itemPagination.listRequestInFlight) return;
    loadNotes(failureMessage, {append: true});
  });
  root.appendChild(more);
}

async function loadNotes(
  failureMessage = 'We could not load your notes. Reload to try again.',
  {append = false} = {}
) {
  // Load more waits its turn; a new filter or search replaces any older request,
  // whose late response is then dropped instead of overwriting the newer list.
  let token;
  if (append) {
    if (!LifeInboxPagination.beginListRequest(itemPagination)) {
      return false;
    }
    token = LifeInboxPagination.currentRequestToken(itemPagination);
  } else {
    token = LifeInboxPagination.beginReload(itemPagination);
  }
  const isStale = () => !LifeInboxPagination.isCurrentRequest(itemPagination, token);

  const params = itemFilterParams();
  if (!append) {
    LifeInboxPagination.resetForReload(itemPagination);
  }
  params.set('limit', String(itemPagination.pageSize));
  params.set('offset', String(itemPagination.loadedOffset));
  const filtered = [...params.keys()].some(
    key => key !== 'limit' && key !== 'offset' && params.get(key)
  );
  params.set('sort', sortValue('itemSort', 'lifeInboxItemSort', 'newest', ITEM_SORTS));
  const query = params.toString();

  if (append) {
    updateLoadMoreButton(failureMessage);
  }

  try {
    const notes = await fetchJson(
      `/api/items?${query}`,
      undefined,
      'Unable to load notes.'
    );
    if (isStale()) return false;
    const root = document.getElementById('notes');
    if (!append) {
      root.innerHTML = '';
    } else {
      const existingMore = document.getElementById('loadMoreItems');
      if (existingMore) existingMore.remove();
    }

    if (!append && !notes.length) {
      root.innerHTML = filtered
        ? '<div class="panel muted">No inbox items match these filters.</div>'
        : '<div class="panel muted">No saved notes yet. Capture a thought above to get started.</div>';
      setStatus(
        'searchStatus',
        filtered ? 'No results found.' : ''
      );
      return true;
    }

    const {textNotes, hasMore} = LifeInboxPagination.applyFetchedPage(
      itemPagination,
      notes,
      {append}
    );

    for (const note of textNotes) {
      root.appendChild(renderNoteTile(note));
    }

    if (hasMore) {
      updateLoadMoreButton(failureMessage);
    }

    const loadedCount = itemPagination.loadedItems.length;
    setStatus(
      'searchStatus',
      filtered
        ? `${loadedCount}${hasMore ? '+' : ''} matching item${loadedCount === 1 ? '' : 's'}.`
        : hasMore
          ? `Showing ${loadedCount}+ items.`
          : ''
    );
    return true;
  } catch {
    if (isStale()) return false;
    if (append) {
      setStatus(
        'noteStatus',
        'We could not load more notes. Your current notes are still here—please try again.',
        true
      );
      updateLoadMoreButton(failureMessage);
    } else if (filtered) {
      setStatus(
        'searchStatus',
        'Search failed. Please try again.',
        true
      );
    } else {
      setStatus('noteStatus', failureMessage, true);
    }
    return false;
  } finally {
    if (!isStale()) {
      LifeInboxPagination.endListRequest(itemPagination);
      if (itemPagination.hasMore) {
        updateLoadMoreButton(failureMessage);
      }
    }
  }
}

// This card lists only the topics you made yourself. The built-in ones already show up as clusters.
let topicCardHasMine = false;
function syncTopicCard(hasSuggestions) {
  const card = document.getElementById('topicCard');
  if (card) card.hidden = !(topicCardHasMine || hasSuggestions);
}
async function loadTopics() {
  try {
    const topics = await fetchJson('/api/topics', undefined, 'Unable to load topics.');
    const root = document.getElementById('topics');
    root.replaceChildren();
    const mine = topics.filter(t => t.is_custom);
    root.hidden = !mine.length;
    topicCardHasMine = mine.length > 0;
    mine.forEach(topic => {
      const chip = document.createElement('div');
      chip.className = 'my-topic';
      const state = topic.item_count
        ? `${topic.item_count} ${topic.item_count === 1 ? 'note' : 'notes'}`
        : 'no notes yet';
      chip.innerHTML = `<span class="mt-name"></span><small class="mt-state${topic.item_count ? '' : ' wait'}">${state}</small>
        <button type="button" class="mt-x" aria-label="Remove topic"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7L7 17"/></svg></button>`;
      chip.querySelector('.mt-name').textContent = topic.name;
      chip.querySelector('.mt-x').addEventListener('click', async (e) => {
        e.currentTarget.disabled = true;
        try {
          await fetchJson(`/api/topics/${topic.id}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({archived: true})}, 'Unable to remove topic.');
          chip.classList.add('leaving');
          setStatus('topicStatus', `Removed “${topic.name}”. Organize again to refresh your clusters.`);
          setTimeout(() => { loadTopics(); }, 220);
        } catch { e.currentTarget.disabled = false; setStatus('topicStatus', 'Could not remove that topic.', true); }
      });
      root.append(chip);
    });
    loadTopicSuggestions();
  } catch {
    setStatus('topicStatus', 'We could not load topics.', true);
  }
}

// Nothing to type: when the same theme keeps showing up in your notes, it is offered here.
// One tap adds it and organizes straight away, so the notes move into it right then.
async function loadTopicSuggestions() {
  const box = document.getElementById('topicSuggestions');
  if (!box) return;
  try {
    const list = await fetchJson('/api/topics/suggestions', undefined, 'suggestions');
    box.replaceChildren();
    if (!list.length) { box.hidden = true; syncTopicCard(false); return; }
    const label = document.createElement('div');
    label.className = 'mini-label';
    label.textContent = 'Keeps showing up in your notes';
    const row = document.createElement('div');
    row.className = 'suggest-chips';
    list.forEach(s => {
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'suggest-chip';
      chip.innerHTML = `<span></span><small>${s.item_count}</small><b aria-hidden="true">+</b>`;
      chip.firstChild.textContent = s.name;
      chip.title = `Seen in ${s.item_count} notes. Tap to add it and organize.`;
      chip.addEventListener('click', async () => {
        chip.disabled = true;
        try {
          await fetchJson('/api/topics', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name: s.name})}, 'Unable to create topic.');
          chip.classList.add('leaving');
          if (window.lifeInboxToast) window.lifeInboxToast(`Added “${s.name}”. Organizing your notes…`, 'success', {undoable: false});
          await analyzeInbox();
          await loadTopics();
        } catch { chip.disabled = false; setStatus('topicStatus', 'Could not add that topic.', true); }
      });
      row.append(chip);
    });
    box.append(label, row);
    box.hidden = false;
    syncTopicCard(true);
  } catch { box.hidden = true; syncTopicCard(false); }
}

async function loadDashboard() {
  // The Activity card was removed from Organize, so there is nothing to fill.
  if (!document.getElementById('dashboard')) return;
  try {
    const data = await fetchJson(
      '/api/dashboard',
      undefined,
      'Unable to load dashboard.'
    );
    const root = document.getElementById('dashboard');
    const card = (title, count, body) => `
      <div class="ins-card">
        <div class="ins-head"><h3>${esc(title)}</h3>${count !== null ? `<span class="ins-meta">${count}</span>` : ''}</div>
        ${body}
      </div>`;
    const listOrEmpty = (items, render, empty) =>
      items && items.length
        ? `<ul class="rows plain">${items.map(render).join('')}</ul>`
        : `<p class="ins-text">${empty}</p>`;

    const review = data.needs_review || [];
    const related = data.related_items || [];
    const line = (label, count, items, render) => `
      <div class="act-block">
        <div class="act-row"><span>${label}</span><b>${count}</b></div>
        ${count ? `<ul class="rows plain">${items.slice(0, 3).map(render).join('')}</ul>` : ''}
      </div>`;
    root.innerHTML = card('Activity', null, [
      line('Needs review', review.length, review, item =>
        `<li><span class="row-text">${esc(item.title || item.reason || 'Review needed')}</span></li>`),
      line('Related items', related.length, related, rel =>
        `<li><span class="row-text">Two notes look ${esc(String(rel.relation_type).replaceAll('_', ' '))}</span></li>`)
    ].join(''));
    setStatus('dashboardStatus', '');
  } catch {
    setStatus('dashboardStatus', 'We could not load the organized dashboard.', true);
  }
}

// ---- Home: a joined view of the existing inbox and task records, without creating dashboard copies.
let homeMonth = new Date(new Date().getFullYear(), new Date().getMonth(), 1);
let homeTasks = [];
async function refreshLibraryIntelligenceProgress() {
  const root = document.getElementById('intelligenceProgress');
  const text = document.getElementById('intelligenceProgressText');
  const button = document.getElementById('intelligenceBackfillButton');
  if (!root || !text || !button) return;
  try {
    const report = await fetchJson('/api/intelligence/status', undefined, 'Unable to check Library processing.');
    const outstanding = Number(report.unprocessed || 0) + Number(report.failed || 0) + Number(report.stale || 0) + Number(report.classification_missing || 0);
    root.hidden = Number(report.library_records || 0) === 0;
    if (!outstanding) {
      text.textContent = `Library understanding is up to date · ${report.library_records || 0} saved item${Number(report.library_records) === 1 ? '' : 's'}.`;
      button.hidden = true;
      return;
    }
    text.textContent = `${outstanding} Library item${outstanding === 1 ? '' : 's'} need${outstanding === 1 ? 's' : ''} understanding or a retry.`;
    button.hidden = false;
  } catch { root.hidden = true; }
}

async function backfillLibraryIntelligence() {
  const button = document.getElementById('intelligenceBackfillButton');
  const text = document.getElementById('intelligenceProgressText');
  if (!button || !text) return;
  button.disabled = true;
  try {
    const result = await fetchJson('/api/intelligence/backfill?limit=200', {method: 'POST'}, 'Unable to queue Library processing.');
    text.textContent = result.queued_for_evaluation ? `Queued ${result.queued_for_evaluation} item${result.queued_for_evaluation === 1 ? '' : 's'} for understanding.` : 'No Library items need processing.';
    setTimeout(refreshLibraryIntelligenceProgress, 1200);
  } catch (error) {
    text.textContent = error.message || 'Could not queue Library processing.';
  } finally { button.disabled = false; }
}

let homeSelectedDay = null; // set when a day is opened in the popup
const HOME_MONTHS_AHEAD = 12;

function homeDayKey(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}

function getHomeDate() {
  const params = new URLSearchParams(window.location.search);
  const d = params.get('home_date');
  return (d && /^\d{4}-\d{2}-\d{2}$/.test(d)) ? d : null;
}

function setHomeDate(date) {
  updateUrl({home_date: date || null});
  if (date) {
    const [y, m] = date.split('-').map(Number);
    homeMonth = new Date(y, m - 1, 1);
  }
  loadHomeDashboard({force: true});
}

function formatSelectedDateLong(dateStr) {
  const [y, m, d] = dateStr.split('-').map(Number);
  const dt = new Date(y, m - 1, d);
  return dt.toLocaleDateString([], {weekday: 'long', month: 'long', day: 'numeric', year: 'numeric'});
}

function formatSelectedDateShort(dateStr) {
  const [y, m, d] = dateStr.split('-').map(Number);
  const dt = new Date(y, m - 1, d);
  return dt.toLocaleDateString([], {month: 'long', day: 'numeric'});
}

// A task covers every day from its start to its end (a multi-day task is one task on several days).
function homeTaskDays(task) {
  if (!task.due_on) return [];
  const first = new Date(`${String(task.due_on).slice(0, 10)}T12:00:00`);
  const lastRaw = task.due_end_on ? new Date(`${String(task.due_end_on).slice(0, 10)}T12:00:00`) : first;
  const last = lastRaw < first ? first : lastRaw;
  const days = [];
  for (let d = new Date(first), n = 0; d <= last && n < 62; d.setDate(d.getDate() + 1), n++) days.push(homeDayKey(d));
  return days;
}
function homeTaskCoversDay(task, key) { return homeTaskDays(task).includes(key); }
function homeTimeLabel(hhmm) {
  if (!hhmm) return '';
  const [h, m] = String(hhmm).split(':').map(Number);
  return new Date(2000, 0, 1, h, m).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
}
function homeWhenLabel(task) {
  if (!task.due_on) return 'No due date';
  const short = {month: 'short', day: 'numeric'};
  const a = new Date(`${String(task.due_on).slice(0, 10)}T12:00:00`);
  let text = a.toLocaleDateString([], short);
  if (task.due_end_on && task.due_end_on !== task.due_on) {
    const b = new Date(`${String(task.due_end_on).slice(0, 10)}T12:00:00`);
    text = a.getMonth() === b.getMonth() ? `${a.getDate()}–${b.getDate()} ${a.toLocaleDateString([], {month: 'short'})}` : `${text} – ${b.toLocaleDateString([], short)}`;
  }
  if (task.start_time) text += ` · ${homeTimeLabel(task.start_time)}`;
  return text;
}

function renderHomeCalendar(tasks) {
  const grid = document.getElementById('homeCalendarGrid');
  if (!grid) return;
  const year = homeMonth.getFullYear(), month = homeMonth.getMonth();
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const selectedDate = getHomeDate();
  const monthTasks = new Map();
  tasks.filter(task => task.status === 'open' && task.due_on).forEach(task => {
    homeTaskDays(task).forEach(key => monthTasks.set(key, [...(monthTasks.get(key) || []), task]));
  });
  const firstOffset = (new Date(year, month, 1).getDay() + 6) % 7;
  const days = new Date(year, month + 1, 0).getDate();
  const cells = [];
  for (let i = 0; i < firstOffset; i++) cells.push('<span class="home-cal-blank" aria-hidden="true"></span>');
  for (let day = 1; day <= days; day++) {
    const date = new Date(year, month, day), key = homeDayKey(date), due = monthTasks.get(key) || [];
    const intensity = due.length ? Math.min(4, due.length) : 0;
    const classes = ['home-cal-day', `heat-${intensity}`];
    if (+date === +today) classes.push('is-today');
    if (key === homeSelectedDay) classes.push('is-selected');
    const label = `${date.toLocaleDateString([], {month: 'long', day: 'numeric'})}: ${due.length} open ${due.length === 1 ? 'task' : 'tasks'} due`;
    cells.push(`<button type="button" class="${classes.join(' ')}" data-date="${key}" aria-label="${esc(label)}" aria-pressed="${key === homeSelectedDay}"><span>${day}</span>${due.length ? `<i>${due.length}</i>` : ''}</button>`);
  }
  while (cells.length % 7) cells.push('<span class="home-cal-blank" aria-hidden="true"></span>');
  grid.innerHTML = cells.join('');
  document.getElementById('homeMonthLabel').textContent = homeMonth.toLocaleDateString([], {month: 'long', year: 'numeric'});
  const next = new Date(year, month + 1, 1);
  document.getElementById('homeMonthNext').disabled = next > new Date(today.getFullYear() + HOME_MONTHS_AHEAD, today.getMonth(), 1);
  // Choosing a day highlights it and opens the day popup
  grid.querySelectorAll('[data-date]').forEach(button => button.addEventListener('click', () => openDaySheet(button.dataset.date, button)));
}

// ---- Day popup: what is due on one calendar day (Esc, outside click, or the arrows step between days)
let daySheetReturnFocus = null;
let daySheetCloseTimer = null;
function homeOpenTasksOn(key) {
  return homeTasks.filter(t => t.status === 'open' && t.due_on && homeTaskCoversDay(t, key));
}
function shiftDayKey(key, delta) {
  const d = new Date(`${key}T12:00:00`);
  d.setDate(d.getDate() + delta);
  return homeDayKey(d);
}
function relativeDayLabel(key) {
  const today = new Date(); today.setHours(12, 0, 0, 0);
  const diff = Math.round((new Date(`${key}T12:00:00`) - today) / 86400000);
  if (diff === 0) return 'Today';
  if (diff === 1) return 'Tomorrow';
  if (diff === -1) return 'Yesterday';
  return diff > 0 ? `In ${diff} days` : `${-diff} days ago`;
}
function syncCalendarSelection() {
  const grid = document.getElementById('homeCalendarGrid');
  if (!grid) return;
  const [y, m] = homeSelectedDay.split('-').map(Number);
  if (homeMonth.getFullYear() !== y || homeMonth.getMonth() !== m - 1) {
    homeMonth = new Date(y, m - 1, 1);
    renderHomeCalendar(homeTasks);
    return;
  }
  grid.querySelectorAll('[data-date]').forEach(b => { const on = b.dataset.date === homeSelectedDay; b.classList.toggle('is-selected', on); b.setAttribute('aria-pressed', String(on)); });
}
function paintDaySheet(animate) {
  const due = homeOpenTasksOn(homeSelectedDay);
  const date = new Date(`${homeSelectedDay}T12:00:00`);
  document.getElementById('daySheetKicker').textContent = relativeDayLabel(homeSelectedDay).toUpperCase();
  document.getElementById('daySheetTitle').textContent = date.toLocaleDateString([], {weekday: 'long', day: 'numeric', month: 'long'});
  document.getElementById('daySheetCount').textContent = due.length ? `${due.length} open ${due.length === 1 ? 'task' : 'tasks'} due` : 'Nothing due';
  const body = document.getElementById('daySheetBody');
  body.innerHTML = due.length
    ? due.map(t => `<a class="daysheet-task" href="#tasks" data-task-ref="${Number(t.id)}"><span class="home-task-mark" aria-hidden="true"></span><span class="daysheet-task-text">${esc(t.text || 'Untitled task')}</span>${t.priority && t.priority !== 'Medium' ? `<span class="daysheet-pill">${esc(t.priority)}</span>` : ''}</a>`).join('')
    : '<p class="daysheet-empty">A free day. Nothing is waiting for you here.</p>';
  if (animate) { body.classList.remove('swap'); void body.offsetWidth; body.classList.add('swap'); }
}
function openDaySheet(key, trigger) {
  const sheet = document.getElementById('daySheet');
  if (!sheet) return;
  homeSelectedDay = key;
  syncCalendarSelection();
  paintDaySheet(!sheet.hidden);
  if (!sheet.hidden) return;
  clearTimeout(daySheetCloseTimer);
  daySheetReturnFocus = trigger || document.activeElement;
  sheet.hidden = false;
  void sheet.offsetWidth;
  sheet.classList.add('is-open');
  document.getElementById('daySheetClose').focus({preventScroll: true});
}
function closeDaySheet() {
  const sheet = document.getElementById('daySheet');
  if (!sheet || sheet.hidden) return;
  sheet.classList.remove('is-open');
  daySheetCloseTimer = setTimeout(() => { sheet.hidden = true; }, 320);
  const back = document.querySelector(`.home-cal-day[data-date="${homeSelectedDay}"]`) || daySheetReturnFocus;
  if (back && back.focus) back.focus({preventScroll: true});
}
document.getElementById('daySheetClose')?.addEventListener('click', closeDaySheet);
document.getElementById('daySheet')?.addEventListener('click', event => {
  if (event.target.id === 'daySheet') closeDaySheet();
  else if (event.target.closest('.daysheet-task, .daysheet-open')) closeDaySheet();
});
document.getElementById('daySheetPrev')?.addEventListener('click', () => openDaySheet(shiftDayKey(homeSelectedDay, -1)));
document.getElementById('daySheetNext')?.addEventListener('click', () => openDaySheet(shiftDayKey(homeSelectedDay, 1)));
document.addEventListener('keydown', event => {
  const sheet = document.getElementById('daySheet');
  if (!sheet || sheet.hidden) return;
  if (event.key === 'Escape') { event.preventDefault(); closeDaySheet(); }
  else if (event.key === 'ArrowLeft') { event.preventDefault(); openDaySheet(shiftDayKey(homeSelectedDay, -1)); }
  else if (event.key === 'ArrowRight') { event.preventDefault(); openDaySheet(shiftDayKey(homeSelectedDay, 1)); }
});
window.addEventListener('hashchange', closeDaySheet);

function homeTaskRows(rootId, tasks, emptyText) {
  const root = document.getElementById(rootId);
  if (!root) return;
  if (!tasks.length) {
    root.innerHTML = `<p class="home-empty">${esc(emptyText)}</p>`;
    return;
  }
  root.innerHTML = tasks.slice(0, 6).map(task => {
    const isDone = task.status === 'completed';
    const dueDate = task.due_on ? new Date(`${String(task.due_on).slice(0, 10)}T12:00:00`) : null;
    const when = homeWhenLabel(task);
    const isOverdue = !isDone && dueDate && dueDate < new Date(new Date().setHours(0, 0, 0, 0));
    const source = (task.source_item_ids || [])[0];
    const priority = task.priority ? `<span class="home-task-priority priority-${esc(task.priority.toLowerCase())}">${esc(task.priority)}</span>` : '';
    const statusBadge = `<span class="home-task-status status-${esc(task.status)}">${isDone ? 'Completed' : isOverdue ? 'Overdue' : 'Open'}</span>`;
    return `<div class="home-task-row${isDone ? ' is-done' : ''}${isOverdue ? ' is-overdue' : ''}" data-task-id="${Number(task.id)}" data-task-status="${esc(task.status || (isDone ? 'completed' : 'open'))}">
      <button type="button" class="home-task-mark${isDone ? ' is-checked' : ''}" data-task-toggle="${Number(task.id)}" title="${isDone ? 'Reopen task' : 'Mark task complete'}" aria-label="${isDone ? 'Reopen task' : 'Mark task complete'}"></button>
      <div class="home-task-copy">
        <a class="home-task-title" href="#tasks" data-task-ref="${Number(task.id)}" data-task-status="${esc(task.status || (isDone ? 'completed' : 'open'))}" title="${esc(task.text || 'Untitled task')}">${esc(task.text || 'Untitled task')}</a>
        <div class="home-task-meta" aria-label="Task details">
          ${statusBadge}
          ${priority}
          <span class="home-task-date${isOverdue ? ' is-overdue' : ''}">${esc(when)}</span>
        </div>
        ${source ? `<a class="home-task-source" href="#library" data-source-item="${Number(source)}" title="Open source note">↗ Source note</a>` : ''}
      </div>
      ${!isDone ? `<button type="button" class="focus-this-task" data-focus-task="${Number(task.id)}" aria-label="Focus on ${esc(task.text || 'this task')}" title="Choose this task for a focus session">Focus</button>` : ''}
    </div>`;
  }).join('');
}

function briefingRecordLink(record) {
  const taskId = Number(record?.source_task_id || record?.target_task_id || 0);
  const itemId = Number(record?.source_item_id || record?.target_item_id || 0);
  const label = record?.context_project_name || record?.source_item_title || record?.source_label || record?.target_label || 'Open recorded context';
  if (taskId) return `<a href="#tasks" data-task-ref="${taskId}" class="home-briefing-record">${esc(label)}</a>`;
  if (itemId) return `<a href="#library" data-item-id="${itemId}" class="home-briefing-record">${esc(label)}</a>`;
  return `<span class="home-briefing-record">${esc(label)}</span>`;
}

function renderHomeDailyBriefing(briefing) {
  const root = document.getElementById('homeDailyBriefing');
  if (!root) return;
  if (!briefing || typeof briefing !== 'object') {
    root.innerHTML = '<p class="home-empty">Your daily briefing is unavailable. Refresh to try again.</p>';
    return;
  }
  const counts = briefing.counts || {};
  const chips = [
    [counts.overdue, 'overdue'], [counts.today, 'today'], [counts.upcoming, 'upcoming'],
  ].filter(([count]) => Number(count) > 0).map(([count, label]) => `<a href="#tasks" class="home-briefing-chip">${Number(count)} ${esc(label)}</a>`);
  const relationships = briefing.relationships || {};
  const groups = [
    ['Blockers & dependencies', relationships.blockers],
    ['Follow-ups', relationships.follow_ups],
    ['Commitments', relationships.pending_commitments],
  ].filter(([, records]) => Array.isArray(records) && records.length);
  const focus = briefing.focus_suggestion;
  const focusHtml = focus ? `<a class="home-briefing-focus" href="#tasks" data-task-ref="${Number(focus.task_id)}"><span>${esc(focus.label || 'Suggested focus')}</span><b>${esc(focus.text || 'Open task')}</b><small>${esc(focus.explanation || focus.reason || '')}</small></a>` : '';
  const relationHtml = groups.map(([title, records]) => `<div class="home-briefing-group"><span>${esc(title)}</span>${records.slice(0, 2).map(briefingRecordLink).join('')}</div>`).join('');
  root.innerHTML = `<p class="home-briefing-summary">${esc(briefing.summary || 'No dated open tasks or recorded follow-ups today.')}</p>${chips.length ? `<div class="home-briefing-chips">${chips.join('')}</div>` : ''}${focusHtml}${relationHtml || (!focus ? '<p class="home-empty">Add dates, commitments, or dependencies to see a more detailed briefing.</p>' : '')}`;
}

function renderParkingPreview(summary) {
  const root = document.getElementById('homeParkingItems');
  if (!root) return;
  const items = summary.items || [];
  const count = Number(summary.count || 0);
  document.getElementById('parkingCount').textContent = `${count} ${count === 1 ? 'saved idea' : 'saved ideas'}`;
  root.innerHTML = items.length ? items.slice(0, 3).map(item => {
    const title = (item.title || item.raw_text || item.source_url || 'Saved item').split(/\r?\n/)[0].slice(0, 75);
    const date = item.parked_at ? new Date(item.parked_at).toLocaleDateString([], {month: 'short', day: 'numeric'}) : '';
    return `<a class="home-recent-row" href="#library" data-item-id="${Number(item.id)}"><span class="home-recent-type">${esc((item.item_type || 'note').slice(0, 1).toUpperCase())}</span><span class="home-recent-copy"><b>${esc(title)}</b><small>${esc(item.item_type || 'note')}${item.topic ? ` · ${esc(item.topic)}` : ''}${date ? ` · Parked ${esc(date)}` : ''}</small></span><span class="home-recent-arrow">↗</span></a>`;
  }).join('') : '<p class="home-empty">Nothing parked yet. Save a thought to revisit later.</p>';
}

let focusDuration = 25 * 60;
let focusSession = null;
let focusTick = null;
let focusSyncing = false;
let focusActionBusy = false;
let focusSyncSeq = 0;
let focusMutSeq = 0;
let focusFinishFiredForId = null;

function parseFocusTimestampMs(stamp) {
  if (!stamp || typeof stamp !== 'string') return NaN;
  const trimmed = stamp.trim();
  const normalized = /(?:Z|[+-]\d{2}:\d{2})$/i.test(trimmed) ? trimmed : `${trimmed}Z`;
  return new Date(normalized).getTime();
}

function hydrateFocusSession(session) {
  if (!session || typeof session !== 'object') return null;
  const next = Object.assign({}, session);
  const rem = Number(next.remaining_seconds);
  if (Number.isFinite(rem)) {
    next._remainingAtSync = Math.max(0, rem);
    next._syncedAtPerf = (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now();
  }
  return next;
}

function focusRemaining(session = focusSession) {
  if (!session || (session.status !== 'running' && session.status !== 'paused' && session.status !== 'completed')) {
    return focusDuration;
  }
  if (session.status === 'completed') {
    const planned = Number(session.planned_duration_seconds || 0);
    const elapsed = Number(session.elapsed_seconds || 0);
    return Math.max(0, planned - elapsed);
  }
  if (session.status === 'running' && Number.isFinite(session._remainingAtSync) && Number.isFinite(session._syncedAtPerf)) {
    const nowPerf = (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now();
    const delta = Math.max(0, Math.floor((nowPerf - session._syncedAtPerf) / 1000));
    return Math.max(0, session._remainingAtSync - delta);
  }
  if (session.status === 'paused' && Number.isFinite(session._remainingAtSync)) {
    return Math.max(0, session._remainingAtSync);
  }
  let elapsed = Number(session.elapsed_seconds || 0);
  if (session.status === 'running' && session.segment_started_at) {
    const startedMs = parseFocusTimestampMs(session.segment_started_at);
    if (Number.isFinite(startedMs)) {
      elapsed += Math.max(0, Math.floor((Date.now() - startedMs) / 1000));
    }
  }
  return Math.max(0, Number(session.planned_duration_seconds || focusDuration) - elapsed);
}

function paintFocus() {
  const timerEl = document.getElementById('focusTimer');
  const durationLabel = document.getElementById('focusDurationLabel');
  if (!timerEl || !durationLabel) return;
  const seconds = focusRemaining();
  // Digits and colon are separate so the colon can blink while a session runs (numbers only, no user text)
  const timerText = `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
  if (timerEl.dataset.shown !== timerText) {
    timerEl.dataset.shown = timerText;
    timerEl.innerHTML = `<span>${timerText.slice(0, 2)}</span><i>:</i><span>${timerText.slice(3)}</span>`;
  }
  document.getElementById('focusDurationLabel').textContent = `${Math.round(focusDuration / 60)} minutes`;
  const active = focusSession && ['running', 'paused'].includes(focusSession.status);
  // The ring drains as time passes: --frac is the share of the session still left
  const ring = document.getElementById('focusRing');
  if (ring) {
    const state = active ? focusSession.status : (focusSession && focusSession.status === 'completed' ? 'completed' : 'idle');
    const planned = active ? (Number(focusSession.planned_duration_seconds) || focusDuration) : focusDuration;
    const frac = active ? Math.max(0, Math.min(1, seconds / planned)) : 1;
    if (ring.dataset.state !== state) ring.dataset.state = state;
    ring.style.setProperty('--frac', frac.toFixed(4));
    document.getElementById('focusRingState').textContent = {idle: 'Ready', running: 'Focusing', paused: 'Paused', completed: 'Done'}[state];
    if (!active && ring.dataset.minutes !== String(focusDuration)) {
      // A new length was picked: give the number a small pop
      if (ring.dataset.minutes) { ring.classList.remove('bump'); void ring.offsetWidth; ring.classList.add('bump'); }
      ring.dataset.minutes = String(focusDuration);
    }
  }
  document.getElementById('focusStart').hidden = Boolean(active);
  document.getElementById('focusPause').hidden = !active || focusSession.status !== 'running';
  document.getElementById('focusResume').hidden = !active || focusSession.status !== 'paused';
  document.getElementById('focusFinish').hidden = !active;
  document.getElementById('focusCancel').hidden = !active;
  document.getElementById('focusCompleteTask').hidden = !(focusSession && focusSession.status === 'completed' && focusSession.task_id);
  document.getElementById('focusMinus').disabled = Boolean(active);
  document.getElementById('focusPlus').disabled = Boolean(active);
  document.getElementById('focusDurationControls').hidden = Boolean(active);
  document.getElementById('focusPresets').hidden = Boolean(active);
  // The length picker is a segmented control: a thumb slides under the chosen preset (none for a custom length)
  const presetRow = document.getElementById('focusPresets');
  const presetButtons = [...presetRow.querySelectorAll('[data-focus-minutes]')];
  const chosen = presetButtons.findIndex(b => Number(b.dataset.focusMinutes) * 60 === focusDuration);
  presetRow.style.setProperty('--idx', String(Math.max(chosen, 0)));
  presetRow.classList.toggle('has-thumb', chosen >= 0);
  presetButtons.forEach((b, i) => { b.classList.toggle('is-on', i === chosen); b.setAttribute('aria-pressed', i === chosen ? 'true' : 'false'); });
  document.getElementById('focusTaskSelect').disabled = Boolean(active);
  if (focusSession && focusSession.status === 'completed') document.getElementById('focusStatus').textContent = `Focus session complete! You dedicated ${Math.round(focusSession.elapsed_seconds / 60)} minutes${focusSession.task_title ? ` to ${focusSession.task_title}` : ''}. Take a 5-minute break, or start another session.`;
  else if (active) document.getElementById('focusStatus').textContent = `${focusSession.status === 'paused' ? 'Paused' : 'Focusing'}${focusSession.task_title ? ` · ${focusSession.task_title}` : ' · General focus'}`;
}

async function syncFocus(targetDate = null, signal = null, opts = {}) {
  const force = Boolean(opts && opts.force);
  if (focusSyncing && !force) return;
  const mySync = ++focusSyncSeq;
  const startMut = focusMutSeq;
  focusSyncing = true;
  try {
    const focusUrl = targetDate ? `/api/focus?date=${encodeURIComponent(targetDate)}` : '/api/focus';
    const data = await fetchJson(focusUrl, signal ? {signal} : undefined, 'Unable to load Focus Capsule.');
    if (mySync !== focusSyncSeq || startMut !== focusMutSeq) return;
    if (data.active) {
      focusSession = hydrateFocusSession(data.active);
    } else if (focusSession && focusSession.status === 'completed') {
      // Keep the just-finished summary banner until the user adjusts duration or starts again.
    } else {
      focusSession = null;
    }
    const tasks = homeTasks.filter(task => task.status === 'open');
    if (focusSession?.task_id && !tasks.some(task => task.id === focusSession.task_id)) {
      tasks.push({id: focusSession.task_id, text: focusSession.task_title || 'Current task', due_on: focusSession.task_due_on});
    }
    const select = document.getElementById('focusTaskSelect');
    const selected = focusSession?.task_id || select.value;
    select.innerHTML = '<option value="">General focus</option>' + tasks.map(t => `<option value="${Number(t.id)}" data-text="${esc(t.text)}" data-due="${esc(t.due_on || '')}">${esc(t.text)}${t.due_on ? ` · ${esc(homeWhenLabel(t))}` : ''}</option>`).join('');
    const hasTasks = tasks.length > 0;
    document.getElementById('focusTaskChooser').hidden = !hasTasks;
    document.getElementById('focusGeneral').hidden = hasTasks;
    if (selected) select.value = String(selected);
    const recent = data.recent ? ` · Last: ${Math.max(1, Math.round((data.recent.elapsed_seconds || 0) / 60))} min${data.recent.task_title ? ` on ${data.recent.task_title}` : ''}` : '';
    const historyDay = targetDate ? formatSelectedDateShort(targetDate) : 'today';
    const historyEl = document.getElementById('focusHistory');
    if (historyEl) {
      historyEl.textContent = `${Math.floor((data.focus_seconds_today || 0) / 60)} minutes recorded ${historyDay} · ${data.completed_sessions_today || 0} completed ${data.completed_sessions_today === 1 ? 'session' : 'sessions'}${recent}`;
    }
    paintFocus();
  } catch (error) {
    if (error.name !== 'AbortError' && mySync === focusSyncSeq && startMut === focusMutSeq) {
      const statusEl = document.getElementById('focusStatus');
      if (statusEl) statusEl.textContent = error.message;
    }
  } finally {
    if (mySync === focusSyncSeq) focusSyncing = false;
  }
}

async function focusAction(action) {
  if (focusActionBusy) return;
  focusActionBusy = true;
  focusMutSeq += 1;
  const startBtn = document.getElementById('focusStart');
  const statusEl = document.getElementById('focusStatus');
  if (action === 'start' && startBtn) {
    startBtn.disabled = true;
    startBtn.textContent = 'Starting…';
    if (statusEl) statusEl.textContent = 'Starting focus timer…';
  }
  try {
    if (action === 'start') {
      const taskSelect = document.getElementById('focusTaskSelect');
      const taskId = Number(taskSelect?.value) || null;
      const payload = {duration_seconds: focusDuration, task_id: taskId};
      focusFinishFiredForId = null;
      focusSession = hydrateFocusSession(await fetchJson('/api/focus/sessions', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload),
      }, 'Unable to start focus session.'));
    } else {
      if (!focusSession?.id) return;
      const updated = await fetchJson(`/api/focus/sessions/${focusSession.id}/${action}`, {method: 'POST'}, 'Unable to update focus session.');
      if (action === 'cancel') {
        focusSession = null;
        focusFinishFiredForId = null;
        if (statusEl) statusEl.textContent = 'Session reset. You can begin again when ready.';
      } else {
        focusSession = hydrateFocusSession(updated);
      }
    }
    paintFocus();
    await syncFocus(null, null, {force: true});
    try { localStorage.setItem('lifeInboxFocusSync', String(Date.now())); } catch (_) { /* cross-tab refresh is best effort */ }
  } catch (error) {
    const activeFromConflict = error?.status === 409 ? error?.data?.detail?.active : null;
    if (activeFromConflict) {
      focusSession = hydrateFocusSession(activeFromConflict);
      focusFinishFiredForId = null;
      paintFocus();
      if (statusEl) statusEl.textContent = 'Resumed your active focus session.';
      await syncFocus(null, null, {force: true});
    } else {
      if (statusEl) statusEl.textContent = error.message || 'Could not update the session.';
      await syncFocus(null, null, {force: true});
    }
  } finally {
    focusActionBusy = false;
    paintFocus();
  }
}

document.getElementById('focusStart')?.addEventListener('click', () => focusAction('start'));
document.getElementById('focusPause')?.addEventListener('click', () => focusAction('pause'));
document.getElementById('focusResume')?.addEventListener('click', () => focusAction('resume'));
document.getElementById('focusFinish')?.addEventListener('click', () => focusAction('finish'));
document.getElementById('focusCancel')?.addEventListener('click', () => focusAction('cancel'));
document.getElementById('focusCompleteTask')?.addEventListener('click', async () => {
  if (!focusSession?.task_id) return;
  try {
    await fetchJson(`/api/tasks/${focusSession.task_id}/complete`, {method: 'POST'}, 'Unable to complete the task.');
    document.getElementById('focusCompleteTask').hidden = true;
    document.getElementById('focusStatus').textContent = 'Task marked complete.';
    await loadTasks();
    await loadHomeDashboard({force: true});
  } catch (error) { document.getElementById('focusStatus').textContent = error.message || 'Could not complete the task.'; }
});
document.getElementById('focusMinus')?.addEventListener('click', () => {
  if (focusSession && focusSession.status === 'completed') {
    focusSession = null;
    const statusEl = document.getElementById('focusStatus');
    if (statusEl) statusEl.textContent = '';
  }
  focusDuration = Math.max(60, focusDuration - 5 * 60);
  paintFocus();
});
document.getElementById('focusPlus')?.addEventListener('click', () => {
  if (focusSession && focusSession.status === 'completed') {
    focusSession = null;
    const statusEl = document.getElementById('focusStatus');
    if (statusEl) statusEl.textContent = '';
  }
  focusDuration = Math.min(3600, focusDuration + 5 * 60);
  paintFocus();
});
document.querySelectorAll('[data-focus-minutes]').forEach(button => button.addEventListener('click', () => {
  if (focusSession && focusSession.status === 'completed') {
    focusSession = null;
    const statusEl = document.getElementById('focusStatus');
    if (statusEl) statusEl.textContent = '';
  }
  focusDuration = Number(button.dataset.focusMinutes) * 60;
  paintFocus();
}));
document.getElementById('homeDashboard')?.addEventListener('click', event => {
  const focusButton = event.target.closest('[data-focus-task]');
  if (focusButton) {
    if (focusSession && focusSession.status === 'completed') focusSession = null;
    const select = document.getElementById('focusTaskSelect');
    if (select) {
      select.value = focusButton.dataset.focusTask;
      select.scrollIntoView({behavior: 'smooth', block: 'center'});
    }
    paintFocus();
  }
});
document.getElementById('parkingViewAll')?.addEventListener('click', () => {
  document.getElementById('parkedFilter').value = 'true';
  updateUrl({parked: 'true'});
  setTimeout(() => { document.getElementById('parkingChip').classList.add('is-active'); document.getElementById('parkingChip').setAttribute('aria-pressed', 'true'); loadNotes(); }, 0);
});
document.addEventListener('visibilitychange', () => { if (!document.hidden) syncFocus(null, null, {force: true}); });
window.addEventListener('storage', event => { if (event.key === 'lifeInboxFocusSync') syncFocus(null, null, {force: true}); });
focusTick = setInterval(() => {
  if (!focusSession || focusSession.status !== 'running') return;
  paintFocus();
  if (focusRemaining() <= 0 && !focusActionBusy && focusFinishFiredForId !== focusSession.id) {
    focusFinishFiredForId = focusSession.id;
    focusAction('finish');
  }
}, 500);
setInterval(() => { if (!document.hidden) syncFocus(); }, 5000);

function renderHomeRecent(items) {
  const root = document.getElementById('homeRecent');
  if (!root) return;
  root.innerHTML = items.length ? items.slice(0, 5).map(item => {
    const text = (item.title || item.raw_text || item.extracted_text || 'Saved item').trim();
    const title = text.split(/\r?\n/)[0].slice(0, 88);
    const kind = (item.item_type || 'note').replaceAll('_', ' ');
    const date = item.created_at ? new Date(item.created_at).toLocaleDateString([], {month: 'short', day: 'numeric'}) : '';
    return `<a class="home-recent-row" href="#library" data-item-id="${Number(item.id)}"><span class="home-recent-type">${esc(kind.slice(0, 1).toUpperCase())}</span><span class="home-recent-copy"><b>${esc(title)}</b><small>${esc(kind)}${date ? ` · ${esc(date)}` : ''}</small></span><span class="home-recent-arrow" aria-hidden="true">↗</span></a>`;
  }).join('') : '<p class="home-empty">Your saved notes and captures will appear here.</p>';
}

function renderHomeInsight(data, briefing, heads) {
  const root = document.getElementById('homeInsight');
  const item = (data.high_priority || [])[0] || (data.needs_review || [])[0];
  const head = (heads && heads.heads_up || [])[0];
  if (item) {
    const title = item.effective_title || item.title || item.raw_text || 'A saved item';
    const reason = item.rationale || item.reason || 'This item may need a second look.';
    root.innerHTML = `<p class="home-insight-text">${esc(reason)}</p><a class="home-insight-source" href="#library" data-item-id="${Number(item.id)}">${esc(String(title).split(/\r?\n/)[0].slice(0, 100))}<span>↗</span></a>`;
  } else if (head) {
    const sourceId = (head.evidence || []).find(e => e.kind === 'note')?.item_id;
    root.innerHTML = `<p class="home-insight-text">${esc(head.title || head.why || 'Something in your inbox may need attention.')}</p>${sourceId ? `<a class="home-insight-source" href="#library" data-item-id="${Number(sourceId)}">Open the note<span>↗</span></a>` : '<a class="home-insight-source" href="#today">See today’s overview<span>↗</span></a>'}`;
  } else {
    root.innerHTML = `<p class="home-insight-text">${esc(briefing.summary || 'Your saved notes and open tasks will shape useful nudges here.')}</p><a class="home-insight-source" href="#today">See today’s overview<span>↗</span></a>`;
  }
}

let homeLoadPromise = null;
let homeLoadKey = null;
let homeLoadController = null;
let homeLoadSequence = 0;

function applyHomeSummary(data) {
  // The Overview page shows the whole inbox; picking a calendar day opens a popup instead of filtering the page.
  document.getElementById('homeDate').textContent = new Date().toLocaleDateString([], {weekday: 'long', month: 'long', day: 'numeric'});
  const authName = document.getElementById('authUser')?.textContent;
  document.getElementById('homeName').textContent = authName && authName !== 'Checking session…' && authName !== 'Not signed in' ? authName.split(' ')[0] : 'at a glance';
  document.getElementById('homeItemCount').textContent = Number(data.item_count || 0).toLocaleString();
  renderHomeRecent(data.recently_captured || []);
  const topics = document.getElementById('homeTopics');
  topics.innerHTML = (data.topics || []).slice(0, 6).map(topic => `<a class="home-topic" href="#organize"><span class="home-topic-dot" aria-hidden="true"></span>${esc(topic.name)}</a>`).join('') || '<p class="home-empty">Create a topic in Organize to group related notes.</p>';
}

function applyHomeWorkload(workload, summary) {
  const tasks = workload.tasks || [];
  const attention = workload.attention || {};
  const briefing = workload.briefing || {};
  homeTasks = tasks;
  renderHomeCalendar(tasks);
  document.getElementById('homeOpenCount').textContent = tasks.filter(task => task.status === 'open').length.toLocaleString();
  document.getElementById('homeDoneCount').textContent = tasks.filter(task => task.status === 'completed').length.toLocaleString();
  // Nothing due or overdue? Then focus on the open tasks that have no date yet (highest priority first),
  // so the card is useful instead of empty. Tasks already shown under "Coming up" are left out.
  let focusTasks = briefing.focus || [];
  if (!focusTasks.length) {
    const upcomingIds = new Set((attention.upcoming || []).map(task => task.id));
    const rank = {High: 0, Medium: 1, Low: 2};
    focusTasks = tasks
      .filter(task => task.status === 'open' && !task.due_on && !upcomingIds.has(task.id))
      .sort((a, b) => (rank[a.priority] ?? 3) - (rank[b.priority] ?? 3) || String(b.created_at || '').localeCompare(String(a.created_at || '')));
  }
  homeTaskRows('homeFocus', focusTasks, 'No tasks need your attention today. Enjoy the space.');
  homeTaskRows('homeUpcoming', attention.upcoming || [], 'Nothing scheduled ahead yet.');
  renderHomeDailyBriefing(briefing);
  renderHomeInsight(summary || {}, briefing, null);
  syncFocus(null, homeLoadController?.signal);
}

function loadHomeDashboard({force = false} = {}) {
  if (!document.getElementById('homeDashboard')) return Promise.resolve();
  const selectedDate = getHomeDate();
  const key = selectedDate || '';
  if (!force && homeLoadPromise && homeLoadKey === key && !homeLoadController?.signal.aborted) return homeLoadPromise;
  homeLoadController?.abort();
  const controller = new AbortController();
  homeLoadController = controller;
  homeLoadKey = key;
  const sequence = ++homeLoadSequence;
  const isCurrent = () => sequence === homeLoadSequence && !controller.signal.aborted;
  const options = {signal: controller.signal};
  const dateQuery = selectedDate ? `?date=${encodeURIComponent(selectedDate)}` : '';

  homeLoadPromise = (async () => {
    let summary = null;
    let workload = null;
    const loadErrors = [];
    const summaryRequest = fetchJson(`/api/home/summary${dateQuery}`, options, 'Unable to load Home summary.').then(data => {
      if (isCurrent()) {
        summary = data;
        applyHomeSummary(data, selectedDate);
        if (workload) applyHomeWorkload(workload, summary, selectedDate);
      }
      return data;
    }).catch(error => { if (isCurrent() && error.name !== 'AbortError') loadErrors.push(error.message || 'Could not load Home summary.'); return null; });
    const workloadRequest = fetchJson('/api/home/workload', options, 'Unable to load Home tasks.').then(data => {
      if (isCurrent()) { workload = data; applyHomeWorkload(data, summary, selectedDate); }
      return data;
    }).catch(error => { if (isCurrent() && error.name !== 'AbortError') loadErrors.push(error.message || 'Could not load Home tasks.'); return null; });

    await Promise.all([summaryRequest, workloadRequest]);
    if (!isCurrent()) return;
    setStatus('homeStatus', loadErrors.join(' '), loadErrors.length > 0);

    // Non-critical widgets start after the primary task and count data is visible.
    const [heads, parked] = await Promise.all([
      fetchJson('/api/home/heads-up', options, 'Unable to load inbox nudges.').catch(error => { if (error.name !== 'AbortError') loadErrors.push(error.message); return null; }),
      fetchJson('/api/parking-lot/summary', options, 'Unable to load Parking Lot.').catch(error => { if (error.name !== 'AbortError') loadErrors.push(error.message); return null; }),
    ]);
    if (!isCurrent()) return;
    if (parked) renderParkingPreview(parked);
    if (summary && workload) renderHomeInsight(summary, workload.briefing || {}, heads);
    setStatus('homeStatus', loadErrors.join(' '), loadErrors.length > 0);
  })().finally(() => {
    if (sequence === homeLoadSequence) {
      homeLoadPromise = null;
      homeLoadKey = null;
      homeLoadController = null;
    }
  });
  return homeLoadPromise;
}

document.getElementById('homeDateFocusClear')?.addEventListener('click', () => setHomeDate(null));
document.getElementById('homeBriefingRefresh')?.addEventListener('click', async event => {
  const button = event.currentTarget;
  button.disabled = true;
  button.textContent = 'Refreshing…';
  try { await loadHomeDashboard({force: true}); }
  finally { button.disabled = false; button.textContent = 'Refresh'; }
});
document.getElementById('homeMonthPrev')?.addEventListener('click', () => { homeMonth = new Date(homeMonth.getFullYear(), homeMonth.getMonth() - 1, 1); renderHomeCalendar(homeTasks); });
document.getElementById('homeMonthNext')?.addEventListener('click', () => { homeMonth = new Date(homeMonth.getFullYear(), homeMonth.getMonth() + 1, 1); renderHomeCalendar(homeTasks); });
document.getElementById('homeCaptureForm')?.addEventListener('submit', async event => {
  event.preventDefault();
  const field = document.getElementById('homeCaptureText');
  const button = document.getElementById('homeCaptureButton');
  const suggEl = document.getElementById('homeContextSuggestion');
  const text = field.value.trim();
  if (!text) { field.focus(); setStatus('homeStatus', 'Write something before saving.', true); return; }
  const saveAnywayFlag = field.dataset.dismissedUpdateText === text;
  const endpoint = saveAnywayFlag ? '/api/items?save_anyway=true' : '/api/items?warn_on_duplicate=true';
  const finishHomeSave = async (item, message) => {
    field.value = '';
    delete field.dataset.dismissedUpdateText;
    if (suggEl) {
      suggEl.hidden = true;
      suggEl.innerHTML = '';
    }
    setStatus('homeStatus', message);
    await loadNotes();
    await afterCapture(item);
    await loadHomeDashboard({force: true});
  };
  button.disabled = true;
  try {
    const item = await fetchJson(endpoint, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({raw_text: text})}, 'Unable to save this note.');
    await finishHomeSave(item, 'Saved to your Library.');
  } catch (error) {
    if (error && error.status === 409 && error.data && (error.data.status === 'duplicate_detected' || error.data.duplicate_type)) {
      setStatus('homeStatus', 'Review match before saving. Your text is preserved.', true);
      showDuplicateModal(
        error.data,
        async () => {
          try {
            button.disabled = true;
            const item = await fetchJson('/api/items?save_anyway=true', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({raw_text: text})}, 'Unable to save this note.');
            await finishHomeSave(item, 'Saved as separate note in Library.');
          } catch (e) {
            setStatus('homeStatus', e.message || 'Could not save note.', true);
          } finally {
            button.disabled = false;
          }
        },
        () => {
          setStatus('homeStatus', 'Capture cancelled. Text preserved.');
        },
        async (targetParentId, updType) => {
          try {
            button.disabled = true;
            const item = await attachNoteRelation(targetParentId, text, {asCorrection: false, updateType: updType});
            await finishHomeSave(item, 'Appended contextual update to existing note.');
          } catch (e) {
            setStatus('homeStatus', e.message || 'Could not append update.', true);
          } finally {
            button.disabled = false;
          }
        },
        async (targetParentId, updType) => {
          try {
            button.disabled = true;
            const item = await attachNoteRelation(targetParentId, text, {asCorrection: true, updateType: updType || 'correction'});
            await finishHomeSave(item, 'Recorded correction while preserving original note history.');
          } catch (e) {
            setStatus('homeStatus', e.message || 'Could not record correction.', true);
          } finally {
            button.disabled = false;
          }
        }
      );
    } else {
      setStatus('homeStatus', error.message || 'We could not save your note. Your text is still here.', true);
    }
  } finally { button.disabled = false; }
});
document.getElementById('homeDashboard')?.addEventListener('click', async event => {
  const taskToggle = event.target.closest('[data-task-toggle]');
  if (taskToggle) {
    event.preventDefault();
    const taskId = Number(taskToggle.dataset.taskToggle);
    const row = taskToggle.closest('.home-task-row');
    const isDone = row?.classList.contains('is-done');
    try {
      const endpoint = isDone ? `/api/tasks/${taskId}/reopen` : `/api/tasks/${taskId}/complete`;
      await fetchJson(endpoint, {method: 'POST'}, 'Could not update task.');
      await loadHomeDashboard({force: true});
    } catch (err) {
      setStatus('homeStatus', err.message || 'Could not update task.', true);
    }
    return;
  }
  const noteLink = event.target.closest('a[data-item-id], a[data-source-item]');
  if (noteLink && !event.metaKey && !event.ctrlKey && !event.shiftKey && event.button === 0) {
    event.preventDefault();
    const id = Number(noteLink.dataset.itemId || noteLink.dataset.sourceItem);
    if (Number.isInteger(id) && id > 0) openNoteById(id, noteLink);
    return;
  }
  const taskLink = event.target.closest('a[data-task-ref]');
  if (taskLink && !event.metaKey && !event.ctrlKey && !event.shiftKey && event.button === 0) {
    const taskId = taskLink.dataset.taskRef;
    let status = taskLink.dataset.taskStatus;
    if (!status && Array.isArray(homeTasks)) {
      const found = homeTasks.find(t => String(t.id) === String(taskId));
      if (found) status = found.status;
    }
    status = status || 'open';
    try {
      sessionStorage.setItem('lifeInboxFocusTask', taskId);
      sessionStorage.setItem('lifeInboxFocusTaskStatus', status);
    } catch (_) { /* the task list still opens */ }

    const taskFilter = document.getElementById('taskStatusFilter');
    if (taskFilter) {
      taskFilter.value = status;
    }
    updateUrl({task_status: status});
    if (window.paintTaskTabs) window.paintTaskTabs();
  }
});
window.addEventListener('hashchange', () => { if (location.hash === '#overview') loadHomeDashboard({force: true}); });
window.addEventListener('hashchange', () => {
  // The dashboard now lives at #overview. Only cancel its load when leaving it; cancelling here on
  // #overview aborted the load the handler above had just started, so the page stayed on "—".
  if (location.hash === '#overview') return;
  if (location.hash === '#home' || !location.hash) loadHomeDashboard();
  else homeLoadController?.abort();
});
window.addEventListener('hashchange', async () => {
  if (location.hash !== '#tasks') return;
  let id = null;
  let status = null;
  try {
    id = sessionStorage.getItem('lifeInboxFocusTask');
    sessionStorage.removeItem('lifeInboxFocusTask');
    status = sessionStorage.getItem('lifeInboxFocusTaskStatus');
    sessionStorage.removeItem('lifeInboxFocusTaskStatus');
  } catch (_) { /* no stored focus */ }
  if (!id) return;

  if (!status && Array.isArray(homeTasks)) {
    const found = homeTasks.find(t => String(t.id) === String(id));
    if (found) status = found.status;
  }
  if (!status) {
    try {
      const all = await fetchJson('/api/tasks?status=all');
      const found = (all || []).find(t => String(t.id) === String(id));
      if (found) status = found.status;
    } catch (_) {}
  }
  status = status || 'open';

  const taskFilter = document.getElementById('taskStatusFilter');
  if (taskFilter && taskFilter.value !== status) {
    taskFilter.value = status;
    updateUrl({task_status: status});
    if (window.paintTaskTabs) window.paintTaskTabs();
  }
  await loadTasks({quiet: true});

  setTimeout(() => {
    const task = document.querySelector(`#tasks .task[data-task-id="${Number(id)}"]`);
    if (!task) return;
    task.tabIndex = -1;
    task.scrollIntoView({behavior: 'smooth', block: 'center'});
    task.focus({preventScroll: true});
    task.classList.add('is-focused-target');
    setTimeout(() => task.classList.remove('is-focused-target'), 2000);
  }, 100);
});
document.addEventListener('auth:user', () => { if (location.hash === '#overview') loadHomeDashboard(); });

// ---- Ask's opening screen: "Hi <name>", and questions worth asking, made from what you saved.
// Only questions it answers well are offered: your plan for today (or what is due this week), how you
// are doing overall, what you planned with someone you mention, and one thing to tell it ("Remind me to …"), which it always
// asks about before doing.
const TRY_ICONS = {
  today: '<path d="M12 4v2M12 18v2M4 12h2M18 12h2M6.3 6.3l1.4 1.4M16.3 16.3l1.4 1.4M6.3 17.7l1.4-1.4M16.3 7.7l1.4-1.4"/><circle cx="12" cy="12" r="3.2"/>',
  week: '<rect x="3.5" y="5" width="17" height="15" rx="2.5"/><path d="M8 3v4M16 3v4M3.5 10h17"/>',
  person: '<circle cx="12" cy="8.5" r="3.5"/><path d="M5 20c1.2-3.6 3.9-5.5 7-5.5s5.8 1.9 7 5.5"/>',
  remind: '<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z"/><path d="M10 20a2 2 0 0 0 4 0"/>',
  saved: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
  overall: '<path d="M4 19h16"/><path d="M7 15v-3M12 15V8M17 15v-5"/>'
};

// "Good evening, Shashwat": the time of day, and the first name you go by (set in Settings)
function askGreeting(me) {
  const name = String((me && me.display_name) || '').trim();
  const first = name && name !== 'Local Owner' ? name.split(/\s+/)[0] : '';
  const hour = new Date().getHours();
  const part = hour < 5 ? 'Up late' : hour < 12 ? 'Good morning' : hour < 17 ? 'Good afternoon' : 'Good evening';
  return first ? `${part}, <span class="ask-name">${esc(first)}</span>` : part;
}

async function loadAskWelcome() {
  const list = document.getElementById('askTry');
  if (!list) return;
  const get = url => fetch(url).then(r => (r.ok ? r.json() : null)).catch(() => null);
  const [me, tasks, graph] = await Promise.all([get('/api/auth/me'), get('/api/tasks?status=open'), get('/api/graph')]);
  document.getElementById('t-ask').innerHTML = askGreeting(me);

  const open = tasks || [];
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const inWeek = open.some(t => {
    if (!t.due_on) return false;
    const days = Math.round((new Date(`${String(t.due_on).slice(0, 10)}T00:00:00`) - today) / 86400000);
    return days >= 0 && days <= 7;
  });
  const degree = {};
  for (const e of (graph && graph.edges) || []) { degree[e.to] = (degree[e.to] || 0) + 1; degree[e.from] = (degree[e.from] || 0) + 1; }
  const person = ((graph && graph.nodes) || []).filter(n => n.kind === 'person').sort((a, b) => (degree[b.id] || 0) - (degree[a.id] || 0))[0];

  const picks = [];
  if (open.length) picks.push(['today', 'What should I do today?']);
  else if (inWeek) picks.push(['week', 'What’s due this week?']);
  if (open.length) picks.push(['overall', 'How am I doing overall?']);
  if (person) picks.push(['person', `What did I plan with ${person.label}?`]);
  picks.push(['remind', person ? `Remind me to call ${person.label} tomorrow` : 'Remind me to call the bank tomorrow']);
  if (picks.length < 4) picks.push(['saved', 'What did I save this week?']);
  list.innerHTML = picks.slice(0, 4).map(([icon, text]) => `
    <button type="button" class="ghost ask-try-row" data-q="${esc(text)}">
      <svg class="atr-ic" viewBox="0 0 24 24" aria-hidden="true">${TRY_ICONS[icon]}</svg><span>${esc(text)}</span>
      <svg class="atr-go" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg>
    </button>`).join('');
}
document.getElementById('askTry')?.addEventListener('click', event => {
  const row = event.target.closest('.ask-try-row');
  if (!row) return;
  const input = document.getElementById('askQuestion');
  input.value = row.dataset.q;
  document.getElementById('askForm').requestSubmit();
});
loadAskWelcome();

function renderTaskRelChips(ctx) {
  if (!ctx) return null;
  const chips = [];
  for (const proj of ctx.projects || []) chips.push([proj, 'project']);
  for (const person of ctx.people || []) chips.push([person, 'person']);
  for (const dep of ctx.dependencies || []) {
    const suffix = dep.status === 'RESOLVED' ? ' · resolved' : dep.basis === 'inferred' ? ' · inferred' : '';
    chips.push([`${dep.label}${suffix}`, dep.status === 'RESOLVED' ? 'resolved' : 'blocked']);
  }
  for (const com of ctx.commitments || []) chips.push([com.summary, 'commitment']);
  if (!chips.length) return null;
  const wrap = document.createElement('div');
  wrap.className = 'task-rel-chips';
  for (const [text, kind] of chips.slice(0, 6)) {
    const span = document.createElement('span');
    span.className = `rel-badge rel-badge-${kind}`;
    span.textContent = text;
    wrap.append(span);
  }
  return wrap;
}

const KIND_NAMES = {text: 'Note', url: 'Link', pdf: 'PDF', image: 'Image', voice: 'Voice'};

function renderAskResponse(body, data) {
  body.innerHTML = askResponseHtml(data);
}

function askResponseHtml(data) {
  const level = String(data.confidence || '').toLowerCase();
  const levelLabel = level === 'insufficient'
    ? 'Not enough evidence'
    : `${level.charAt(0).toUpperCase()}${level.slice(1)} confidence`;
  const how = [data.answer_kind, data.mode]
    .filter(Boolean)
    .map(part => String(part).replaceAll('_', ' '))
    .join(' · ');

  // The summary arrives as one string: the best match, then "Also related:" items.
  const [mainText, ...related] = String(data.answer || '').split(' Also related: ');
  const citations = data.citations || [];
  const relationships = (data.relationships || []).slice(0, 5);
  const engineNotice = data.engine && data.engine.notice
    ? `<p class="ask-engine-notice" role="status">${esc(data.engine.notice)}</p>` : '';

  return `
    <div class="answer-meta">
      <span class="conf ${esc(level)}"><i class="dot" aria-hidden="true"></i>${esc(levelLabel)}</span>
      ${how ? `<span class="answer-how">${esc(how)}</span>` : ''}
      ${data.time_window ? `<span class="answer-how">Only items saved ${esc(data.time_window.label)}</span>` : ''}
      ${data.scoped_item_id ? '<span class="answer-how">Only this item</span>' : ''}
    </div>
    <p class="answer-text">${esc(mainText)}</p>
    ${engineNotice}
    ${data.safety_notice ? `<p class="mini-label" role="note">${esc(data.safety_notice)}</p>` : ''}
    ${data.outdated_notice ? `<p class="mini-label" role="note">${esc(data.outdated_notice)}</p>` : ''}
    ${relationships.length ? `
      <div class="ask-rels">
        <span class="mini-label">Connected context</span>
        <ul>${relationships.map(r => `<li><span>${esc(r.source_label)} → ${esc(r.target_label)}</span> <small>${esc(String(r.relation_type || '').toLowerCase().replaceAll('_', ' '))} · ${esc(String(r.status || '').toLowerCase())}${r.user_confirmed ? ' · confirmed' : r.basis === 'inferred' ? ' · inferred' : ''}</small></li>`).join('')}</ul>
      </div>` : ''}
    ${related.length ? `
      <div class="answer-related">
        <span class="mini-label">Also related</span>
        <ul>${related.map(text => `<li>${esc(text)}</li>`).join('')}</ul>
      </div>` : ''}
    ${citations.length ? `
      <div class="src-head"><span>Sources</span><b>${citations.length}</b></div>
      <ol class="sources">
        ${citations.map((cite, i) => `
          <li class="source">
            <span class="src-n">${i + 1}</span>
            <div class="src-body">
              <div class="src-title">${esc(cite.title)}</div>
              <div class="src-meta">${esc(KIND_NAMES[cite.item_type] || 'Item')} · ${esc(String(cite.source_kind).replaceAll('_', ' '))}${cite.created_at ? ` · saved ${esc(friendlyDate(cite.created_at))}` : ''}</div>
              <p class="src-excerpt">${esc(cite.excerpt)}</p>
            </div>
            ${cite.preview_url ? `<a class="src-open" href="${esc(cite.preview_url)}" target="_blank" rel="noopener" aria-label="Open source">Open</a>` : ''}
          </li>`).join('')}
      </ol>` : ''}`;
}

// ---- Ask as a conversation: it remembers the last few turns, works out what you mean,
// and only changes anything after you confirm. Asking about one note keeps the old single answer.
const chatHistory = [];
const CONFIRM_LABELS = {create_task: 'Create task', reschedule: 'Move it', complete: 'Mark done', save_preference: 'Remember', save_note: 'Save note'};

function rememberTurn(role, text, ref) {
  chatHistory.push(ref ? {role, text: String(text).slice(0, 600), ref} : {role, text: String(text).slice(0, 600)});
  while (chatHistory.length > 12) chatHistory.shift();
}

// A conversation: each question and its reply stay on screen, newest at the bottom, just above
// the input. "New chat" starts over (and forgets what "that" meant).
const CHAT_TURNS_SHOWN = 40;
function chatTurnShell(message) {
  const root = document.getElementById('askOutput');
  while (root.querySelectorAll('.chat-turn').length >= CHAT_TURNS_SHOWN) root.querySelector('.chat-turn').remove();
  const turn = document.createElement('div');
  turn.className = 'chat-turn';
  turn.innerHTML = `<div class="chat-you-row"><p class="chat-you">${esc(message)}</p></div><div class="chat-reply"><p class="chat-intent" hidden></p><div class="chat-body"><p class="chat-thinking"><span class="ct-dots" aria-hidden="true"><i></i><i></i><i></i></span><span class="ct-hint">Reading your notes…</span></p></div></div>`;
  const hints = ['Reading your notes…', 'Checking your tasks…', 'Putting it together…'];
  let h = 0;
  const cycle = setInterval(() => {
    const hint = turn.querySelector('.ct-hint');
    if (!hint) { clearInterval(cycle); return; }
    hint.textContent = hints[++h % hints.length];
  }, 1100);
  root.append(turn);
  document.getElementById('view-ask').classList.add('has-chat');
  scrollChatToEnd();
  return turn.querySelector('.chat-body');
}

// On a wide screen Ask is laid out like a chat app: the page itself never scrolls, only the
// conversation column does (the chats sidebar stays put). On a narrow screen the page scrolls as usual.
function askScroller() {
  const main = document.getElementById('askMain');
  return main && /(auto|scroll)/.test(getComputedStyle(main).overflowY) ? main : null;
}

// The newest turn sits just above the composer at the bottom of the screen.
function scrollChatToEnd() {
  requestAnimationFrame(() => {
    const column = askScroller();
    if (column) column.scrollTo({top: column.scrollHeight, behavior: 'smooth'});
    else window.scrollTo({top: document.documentElement.scrollHeight, behavior: 'smooth'});
  });
}

function startNewChat() {
  chatHistory.length = 0;
  currentChatId = null;
  markActiveChat();
  showChatsPanel(false);
  document.getElementById('askOutput').innerHTML = '';
  document.getElementById('view-ask').classList.remove('has-chat');
  const column = askScroller();
  if (column) column.scrollTo({top: 0, behavior: 'smooth'});
  else window.scrollTo({top: 0, behavior: 'smooth'});
  loadAskWelcome();
  document.getElementById('askQuestion').focus();
}
document.getElementById('askNew')?.addEventListener('click', startNewChat);

// What it understood, in a few quiet words above the reply ("Change a plan · “that” = …").
function showIntent(body, data) {
  const line = body.closest('.chat-reply')?.querySelector('.chat-intent');
  if (!line || !data.intent || !data.intent.label) return;
  const parts = [data.intent.label];
  if (data.resolved && data.resolved.that) parts.push(`“that” = ${data.resolved.that.text}`);
  line.textContent = parts.join(' · ');
  line.hidden = false;
}

// An answer from your notes: the answer, then its sources folded away.
function chatAnswerHtml(a) {
  const cites = a.citations || [];
  const own = ['plan', 'blockers', 'explanation'].includes(a.answer_kind);
  const text = own || a.confidence === 'insufficient' || a.mode === 'llm_grounded' || !cites.length
    ? a.answer
    : cites[0].excerpt;
  const notices = [a.safety_notice, a.outdated_notice].filter(Boolean)
    .map(n => `<p class="mini-label chat-note" role="note">${esc(n)}</p>`).join('');
  const engineNotice = a.engine && a.engine.notice
    ? `<p class="ask-engine-notice" role="status">${esc(a.engine.notice)}</p>` : '';
  return `<p class="answer-text">${esc(text)}</p>${engineNotice}${notices}
    ${cites.length ? `<details class="chat-src"><summary>${cites.length} source${cites.length > 1 ? 's' : ''}</summary>
      ${cites.map(c => `<button type="button" class="ghost conn-note chat-src-item" data-item="${Number(c.item_id)}"><span>${esc(c.title)}</span><small>${esc(friendlyDate(c.created_at))}${c.page ? ` · page ${c.page}` : ''}</small></button>`).join('')}
    </details>` : ''}`;
}

function renderChatReply(body, message, data, past = {}) {
  rememberTurn('assistant', data.reply, data.resolved && data.resolved.that ? {task_id: data.resolved.that.task_id} : null);
  showIntent(body, data);
  if (data.mode === 'answer') {
    body.innerHTML = chatAnswerHtml(data.answer);
    return;
  }
  // A proposal is a card: what will happen, the details, one clear yes and a quiet no.
  const p = data.mode === 'proposal' ? data.proposal : null;
  const card = p ? proposalCard(p) : null;
  const lead = p && ['create_task', 'reschedule', 'complete'].includes(p.type) ? '' : `<p class="answer-text">${esc(data.reply)}</p>`;
  // It is already saved: the note, one tap to open it
  const found = data.found ? `<button type="button" class="ghost conn-note chat-src-item chat-found" data-item="${Number(data.found.item_id)}"><span>${esc(data.found.title)}</span><small>${esc(friendlyDate(data.found.created_at))}</small></button>` : '';
  body.innerHTML = `${lead}${found}${card ? `<div class="suggest-card"><span class="sc-label">${esc(card.label)}</span><strong class="sc-title">${esc(card.title)}</strong>${card.meta ? `<span class="sc-meta">${esc(card.meta)}</span>` : ''}<div class="chat-actions"></div></div>` : '<div class="chat-actions"></div>'}`;
  const actions = body.querySelector('.chat-actions');
  if (p) {
    let send = () => p;
    let options = null;
    if (p.type === 'create_task') {
      // Before it is added: how important, when it is due, when to remind you
      const state = {priority: p.priority || 'Medium', due: p.due_on || null, remind: null};
      options = taskOptionsRow(state);
      options.classList.add('sc-opts');
      body.querySelector('.sc-meta')?.remove();
      actions.before(options);
      send = () => ({
        ...p,
        priority: state.priority,
        timing_text: state.dueChanged ? state.due : (p.timing_text || state.due),
        reminder_at: state.remind
      });
    }
    const settle = () => options && options.remove();
    const yes = actionButton(CONFIRM_LABELS[p.type] || 'Yes', 'ghost chat-btn', async () => {
      if (await confirmProposal(send(), actions)) settle();
    });
    const no = actionButton('Not now', 'ghost chat-btn', () => {
      settle();
      actions.innerHTML = '<span class="mini-label">Okay, nothing changed.</span>';
      keepOutcome(body, 'Okay, nothing changed.');
    });
    actions.append(yes, no);
    if (past.outcome) { settle(); actions.innerHTML = `<span class="mini-label">${esc(past.outcome)}</span>`; return; }
  }
  // Every choice in a reply looks the same: a soft button that brightens on hover
  (data.options || []).forEach(option => {
    const button = actionButton(option.label, 'ghost chat-btn', () => {
      actions.querySelectorAll('button').forEach(b => { b.disabled = true; });
      if (option.proposal) return confirmProposal(option.proposal, actions);
      // "Which task?": the picked task becomes "that", then the same request runs again
      rememberTurn('assistant', `You picked ${option.label}`, {task_id: option.task_id});
      sendToAssistant(message);
    });
    actions.append(button);
  });
  if (!actions.children.length) actions.remove();
}

// "Due Fri 6 Nov · High · reminder Tomorrow, 09:00" for a task that was just added
function taskSummary(task) {
  const parts = [task.due_on ? dueButtonText(task.due_on) : 'No date', task.priority];
  if (task.reminder_at) parts.push(`reminder ${reminderWhen(task.reminder_at)}`);
  return parts.join(' · ');
}

function proposalCard(p) {
  const day = iso => iso ? new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, {weekday: 'short', day: 'numeric', month: 'short'}) : '';
  if (p.type === 'create_task') {
    return {label: 'Suggested task', title: p.text, meta: [day(p.due_on) || (p.timing_text ? p.timing_text : 'No date'), p.priority].filter(Boolean).join(' · ')};
  }
  if (p.type === 'reschedule') return {label: 'Change the date', title: p.text, meta: p.due_on ? `Move to ${day(p.due_on)}` : ''};
  if (p.type === 'complete') return {label: 'Mark as done', title: p.text, meta: ''};
  return null;
}

async function confirmProposal(proposal, actions) {
  actions.querySelectorAll('button').forEach(b => { b.disabled = true; });
  try {
    const response = await fetch('/api/assistant/confirm', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({proposal})
    });
    const done = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(done.detail || 'Couldn’t save that. Nothing was changed.');
    const checked = done.saved_check && done.saved_check.ok;
    const extra = done.task && ['create_task', 'task_from_note'].includes(proposal.type) ? taskSummary(done.task) : '';
    actions.innerHTML = `<span class="mini-label">${esc(done.reply)}${checked && proposal.type !== 'ack' ? ' ✓' : ''}${extra ? ` · ${esc(extra)}` : ''}</span>`;
    keepOutcome(actions.closest('.chat-body'), actions.textContent.trim());
    rememberTurn('assistant', done.reply, done.ref || null);
    if (done.task) { loadTasks({quiet: true}); loadAttention({quiet: true}); }
    return true;
  } catch (err) {
    actions.querySelectorAll('button').forEach(b => { b.disabled = false; });
    setStatus('askStatus', err.message, true);
    return false;
  }
}

// ---- Chat history: every conversation is kept (privately, on the server) so it can be opened again,
// searched, renamed or deleted from the sidebar. A chat starts with your first question.
let currentChatId = null;
const pendingChatDeletes = new Map();  // chats deleted, waiting out their Undo
const PENCIL_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>';
const MORE_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="6" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="18" cy="12" r="1.4"/></svg>';
const TRASH_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4h6v3"/></svg>';

async function ensureChat() {
  if (!currentChatId) {
    const chat = await fetchJson('/api/chats', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'}, 'chat');
    currentChatId = chat.id;
  }
  return currentChatId;
}

// Keeping history never gets in the way of answering: a failed save is simply skipped.
async function keepMessage(role, text, data) {
  try {
    const id = await ensureChat();
    return await fetchJson(`/api/chats/${id}/messages`, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({role, text: String(text).slice(0, 4000), data: data || null})
    }, 'chat');
  } catch { return null; }
}

async function keepReply(body, text, data) {
  const kept = await keepMessage('assistant', text, data);
  if (kept && body) {
    body.dataset.msgId = String(kept.id);
    body.dataset.chatId = String(currentChatId);
    if (body.dataset.pendingOutcome) keepOutcome(body, body.dataset.pendingOutcome);
  }
  loadChatList();
}

function keepOutcome(body, outcome) {
  if (!body || !outcome) return;
  if (!body.dataset.msgId) { body.dataset.pendingOutcome = outcome; return; }  // saved once the reply is kept
  fetch(`/api/chats/${body.dataset.chatId}/messages/${body.dataset.msgId}/outcome`, {
    method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({outcome: outcome.slice(0, 400)})
  }).catch(() => {});
}

function chatWhen(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const today = new Date(); today.setHours(0, 0, 0, 0);
  return d >= today ? d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}) : d.toLocaleDateString([], {day: 'numeric', month: 'short'});
}

async function loadChatList() {
  const list = document.getElementById('chatList');
  if (!list) return;
  const q = document.getElementById('chatSearch').value.trim();
  let chats;
  try { chats = await fetchJson(`/api/chats${q ? `?q=${encodeURIComponent(q)}` : ''}`, undefined, 'chats'); } catch { return; }
  if (!chats.length) {
    list.innerHTML = `<p class="chat-empty">${q ? `No chats match “${esc(q)}”.` : 'Your chats will show up here.'}</p>`;
    return;
  }
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const week = new Date(today.getTime() - 6 * 86400000);
  const groups = [['Today', []], ['Previous 7 days', []], ['Earlier', []]];
  for (const c of chats) {
    if (pendingChatDeletes.has(c.id)) continue;  // deleted, waiting out its Undo
    const d = new Date(c.updated_at);
    groups[d >= today ? 0 : d >= week ? 1 : 2][1].push(c);
  }
  // Titles get the whole width; the group says when, and the time shows on hover.
  // Rows ease in only when the list first fills, not on every refresh after a message.
  list.classList.toggle('cr-enter', !list.querySelector('.chat-row'));
  let n = 0;
  list.innerHTML = groups.filter(([, rows]) => rows.length).map(([label, rows]) => `
    <p class="chat-group" style="--i:${Math.min(n++, 14)}">${label}</p>
    ${rows.map(c => `
      <div class="chat-row${c.id === currentChatId ? ' is-active' : ''}" data-id="${Number(c.id)}" style="--i:${Math.min(n++, 14)}">
        <button type="button" class="ghost chat-open" aria-label="Open chat: ${esc(c.title)}" title="${esc(c.title)} · ${esc(chatWhen(c.updated_at))}">
          <span class="cr-text"><span class="cr-top"><b class="cr-title">${esc(c.title)}</b></span></span>
        </button>
        <button type="button" class="ghost cr-more" data-act="menu" aria-label="Chat options" aria-haspopup="menu" title="Options">${MORE_ICON}</button>
      </div>`).join('')}`).join('');
}

function markActiveChat() {
  document.querySelectorAll('#chatList .chat-row').forEach(r => r.classList.toggle('is-active', Number(r.dataset.id) === currentChatId));
}

async function openChat(id) {
  let chat;
  try { chat = await fetchJson(`/api/chats/${id}`, undefined, 'Unable to open that chat.'); } catch (err) { setStatus('askStatus', err.message, true); return; }
  chatHistory.length = 0;
  currentChatId = chat.id;
  markActiveChat();
  showChatsPanel(false);
  const root = document.getElementById('askOutput');
  root.innerHTML = '';
  let body = null, asked = '';
  for (const m of chat.messages) {
    if (m.role === 'user') {
      body = chatTurnShell(m.text);
      asked = m.text;
      rememberTurn('user', m.text);
    } else if (body) {
      showSavedReply(body, asked, m);
      body = null;
    }
  }
  if (body) body.innerHTML = '<p class="mini-label">No answer was kept for this one.</p>';
  if (!chat.messages.length) document.getElementById('view-ask').classList.remove('has-chat');
  scrollChatToEnd();
}

function showSavedReply(body, asked, m) {
  body.dataset.msgId = String(m.id);
  body.dataset.chatId = String(currentChatId);
  const data = m.data;
  if (data && data.scoped) { body.innerHTML = askResponseHtml(data.ask); return; }
  if (data && data.mode) { renderChatReply(body, asked, data, {outcome: m.outcome}); return; }
  body.innerHTML = `<p class="answer-text">${esc(m.text)}</p>`;
  rememberTurn('assistant', m.text);
}

function showChatsPanel(open) {
  const view = document.getElementById('view-ask');
  view?.classList.toggle('show-chats', open);
  document.getElementById('askChatsToggle')?.setAttribute('aria-expanded', String(open));
}

// Wide screens: the chats sidebar can be folded away and brought back; the choice is remembered.
function setAskSidebar(open, remember) {
  const view = document.getElementById('view-ask');
  if (!view) return;
  view.classList.toggle('ask-side-closed', !open);
  const openBtn = document.getElementById('askSideOpen');
  openBtn.setAttribute('aria-hidden', String(open));
  openBtn.tabIndex = open ? -1 : 0;
  document.getElementById('askSideOpen').setAttribute('aria-expanded', String(open));
  document.getElementById('askSideClose').setAttribute('aria-expanded', String(open));
  if (remember) { try { localStorage.setItem('lifeInboxAskSide', open ? 'open' : 'closed'); } catch { /* a nicety */ } }
  if (!open && document.activeElement === document.getElementById('askSideClose')) document.getElementById('askSideOpen').focus();
  if (open && document.activeElement === document.getElementById('askSideOpen')) document.getElementById('askSideClose').focus();
}

(function wireChatSidebar() {
  const list = document.getElementById('chatList');
  if (!list) return;
  let savedSide = 'open';
  try { savedSide = localStorage.getItem('lifeInboxAskSide') || 'open'; } catch { /* default */ }
  setAskSidebar(savedSide !== 'closed', false);
  document.getElementById('askSideClose').addEventListener('click', () => setAskSidebar(false, true));
  document.getElementById('askSideOpen').addEventListener('click', () => setAskSidebar(true, true));
  document.getElementById('askSideNew').addEventListener('click', startNewChat);
  document.getElementById('askChatsToggle')?.addEventListener('click', () => {
    showChatsPanel(!document.getElementById('view-ask').classList.contains('show-chats'));
  });
  let searchTimer;
  document.getElementById('chatSearch').addEventListener('input', () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadChatList, 220);
  });
  list.addEventListener('click', async event => {
    const row = event.target.closest('.chat-row');
    if (!row) return;
    const id = Number(row.dataset.id);
    const act = event.target.closest('[data-act]')?.dataset.act;
    if (act === 'menu') return openChatMenu(row, id, event.target.closest('.cr-more'));
    if (event.target.closest('.chat-open') && !row.querySelector('.cr-rename')) openChat(id);
  });
  loadChatList();
})();

// A chat's options (rename, delete) live in one small menu, so the row itself stays clean.
let chatMenuEl = null;
function closeChatMenu() {
  if (!chatMenuEl) return;
  chatMenuEl.remove();
  chatMenuEl = null;
  document.querySelectorAll('#chatList .chat-row.menu-open').forEach(r => r.classList.remove('menu-open'));
}
function openChatMenu(row, id, button) {
  const same = chatMenuEl && chatMenuEl.dataset.id === String(id);
  closeChatMenu();
  if (same || !button) return;
  const menu = document.createElement('div');
  menu.className = 'chat-menu';
  menu.setAttribute('role', 'menu');
  menu.dataset.id = String(id);
  menu.innerHTML = `
    <button type="button" role="menuitem" class="ghost cm-item" data-act="rename">${PENCIL_ICON}<span>Rename</span></button>
    <button type="button" role="menuitem" class="ghost cm-item cm-danger" data-act="delete">${TRASH_ICON}<span>Delete</span></button>`;
  document.body.append(menu);
  const r = button.getBoundingClientRect();
  menu.style.top = `${Math.round(r.bottom + 6)}px`;
  menu.style.left = `${Math.round(Math.max(12, Math.min(r.right - menu.offsetWidth, window.innerWidth - menu.offsetWidth - 12)))}px`;
  row.classList.add('menu-open');
  menu.addEventListener('click', event => {
    const act = event.target.closest('[data-act]')?.dataset.act;
    closeChatMenu();
    if (act === 'rename') renameChatRow(row, id);
    if (act === 'delete') deleteChatSoftly(row, id);
  });
  chatMenuEl = menu;
  menu.querySelector('.cm-item').focus();
}
document.addEventListener('click', event => {
  if (chatMenuEl && !chatMenuEl.contains(event.target) && !event.target.closest('.cr-more')) closeChatMenu();
});
document.addEventListener('keydown', event => { if (event.key === 'Escape' && chatMenuEl) closeChatMenu(); });
document.getElementById('chatList')?.addEventListener('scroll', closeChatMenu, {passive: true});
window.addEventListener('resize', closeChatMenu);

function renameChatRow(row, id) {
  const title = row.querySelector('.cr-title');
  if (!title || row.querySelector('.cr-rename')) return;
  const input = document.createElement('input');
  input.className = 'cr-rename';
  input.maxLength = 80;
  input.value = title.textContent;
  input.setAttribute('aria-label', 'Chat name');
  title.replaceWith(input);
  input.focus();
  input.select();
  let done = false;
  const finish = async save => {
    if (done) return;
    done = true;
    const name = input.value.trim();
    if (save && name && name !== title.textContent) {
      try {
        await fetchJson(`/api/chats/${id}`, {method: 'PATCH', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({title: name})}, 'Unable to rename.');
      } catch (err) { setStatus('askStatus', err.message, true); }
    }
    loadChatList();
  };
  input.addEventListener('click', e => e.stopPropagation());
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); finish(true); }
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); finish(false); }
  });
  input.addEventListener('blur', () => finish(true));
}

// Delete at once, no "are you sure": the row folds away and a toast offers Undo for a few seconds.
// The chat is only really deleted when that time is up (or when the page is left).
function deleteChatSoftly(row, id) {
  const wasOpen = id === currentChatId;
  const height = row.offsetHeight;
  const fold = row.animate([
    {height: `${height}px`, opacity: 1, transform: 'none', marginTop: '1px', marginBottom: '1px'},
    {height: '0px', opacity: 0, transform: 'translateX(-10px)', marginTop: '0px', marginBottom: '0px'},
  ], {duration: 260, easing: 'cubic-bezier(0.4, 0, 0.2, 1)', fill: 'forwards'});
  row.style.overflow = 'hidden';
  fold.onfinish = () => { row.hidden = true; };
  if (wasOpen) startNewChat();
  let settled = false;
  const commit = async () => {
    if (settled) return;
    settled = true;
    pendingChatDeletes.delete(id);
    try {
      await fetchJson(`/api/chats/${id}`, {method: 'DELETE', keepalive: true}, 'Unable to delete that chat.');
      row.remove();
    } catch (err) {
      setStatus('askStatus', 'That chat could not be deleted. It is still here.', true);
      loadChatList();
    }
  };
  pendingChatDeletes.set(id, commit);
  offerUndo('Chat deleted.', () => {
    if (settled) return;
    settled = true;
    pendingChatDeletes.delete(id);
    fold.cancel();
    row.hidden = false;
    row.style.overflow = '';
    row.animate([{opacity: 0, transform: 'translateX(-10px)'}, {opacity: 1, transform: 'none'}], {duration: 260, easing: 'cubic-bezier(0.16, 1, 0.3, 1)'});
    if (wasOpen) openChat(id);
  }, {onClose: commit});
}
// Leaving the page before the toast is gone still deletes what was deleted
window.addEventListener('pagehide', () => { pendingChatDeletes.forEach(commit => commit()); });

// On a wide screen the Ask layout fills the screen under the navbar, so the page has nothing to scroll.
// (The composer needs no positioning: it is sticky at the bottom of the conversation column.)
function syncAskDock() {
  if (document.documentElement.dataset.view !== 'ask' || !askScroller()) return;
  if (window.scrollY) window.scrollTo({top: 0, behavior: 'instant'});
  // Where the layout starts, measured without the page's entrance animation (offsetTop ignores
  // transforms), so its height is the same on every visit and the composer never shifts.
  const layout = document.querySelector('.ask-layout');
  let top = 0;
  for (let el = layout; el; el = el.offsetParent) top += el.offsetTop;
  layout.style.setProperty('--ask-top', `${Math.round(top)}px`);
}
window.addEventListener('resize', syncAskDock);
// Nothing (a focused field, the keyboard) may move the page while Ask fills the screen
window.addEventListener('scroll', () => { if (window.scrollY && document.documentElement.dataset.view === 'ask' && askScroller()) window.scrollTo({top: 0, behavior: 'instant'}); });
window.addEventListener('hashchange', () => requestAnimationFrame(() => { syncAskDock(); if (location.hash === '#ask') loadChatList(); }));
setTimeout(syncAskDock, 300);

// ---- Ask, smoother: a reply appears word by word, each word easing in (a soft fade, a little blur, a small
// rise) at a calm reading pace; long answers are capped so nobody waits. Then its card, buttons and sources
// fade in. The animation runs in CSS, so it stays smooth. Skipped for people who prefer less motion.
const WORD_MS = 45, WORDS_MAX_MS = 2800, WORD_EASE_MS = 520;
function typeOut(body, done) {
  const finish = () => { if (done) done(); };
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) { finish(); return; }
  const texts = [...body.querySelectorAll(':scope > .answer-text')];
  const rest = [...body.children].filter(el => !texts.includes(el));
  if (!texts.length) { finish(); return; }
  rest.forEach(el => el.classList.add('is-later'));
  let i = 0;
  const next = () => {
    const p = texts[i++];
    if (!p) { rest.forEach(el => el.classList.remove('is-later')); finish(); return; }
    const full = p.textContent;
    const parts = full.split(/(\s+)/);
    const count = parts.filter(w => w && !/^\s+$/.test(w)).length;
    const gap = Math.min(WORD_MS, WORDS_MAX_MS / Math.max(1, count));
    let n = 0;
    p.innerHTML = parts.map(w => (!w || /^\s+$/.test(w)) ? esc(w) : `<span class="tw" style="--d:${Math.round(n++ * gap)}ms">${esc(w)}</span>`).join('');
    setTimeout(() => {
      if (!p.isConnected) return;
      p.textContent = full;  // plain text again once it has arrived
      next();
    }, Math.round((count - 1) * gap) + WORD_EASE_MS);
  };
  next();
}

// ---- Ask, smarter: after an answer, one or two useful next steps. Only questions it answers well are
// offered, plus "Open" for the note an answer came from. They sit under the newest reply only.
function addFollowUps(body, message, data) {
  document.querySelectorAll('#askOutput .chat-next').forEach(el => el.remove());
  if (!body.isConnected || data.mode === 'proposal' || (data.options || []).length) return;
  const asked = message.toLowerCase();
  const kind = data.intent && data.intent.kind;
  const picks = [];
  const cite = data.answer && (data.answer.citations || [])[0];
  if (cite && cite.item_id) picks.push({label: `Open “${clip(firstWords(cite.title), 32)}”`, note: cite.item_id});
  if (kind !== 'plan_day' && !/do today/.test(asked)) picks.push({label: 'What should I do today?'});
  if (kind !== 'overall_status' && !/overall/.test(asked)) picks.push({label: 'How am I doing overall?'});
  if (!picks.length) return;
  const row = document.createElement('div');
  row.className = 'chat-next';
  picks.slice(0, 2).forEach(p => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'ghost chat-next-btn';
    b.textContent = p.label;
    b.addEventListener('click', () => {
      if (p.note) { openNoteById(p.note, b); return; }
      row.remove();
      document.getElementById('askQuestion').value = p.label;
      document.getElementById('askForm').requestSubmit();
    });
    row.append(b);
  });
  body.append(row);
}
function firstWords(text) { return String(text || '').split('\n')[0].trim(); }
function clip(text, n) { return text.length > n ? `${text.slice(0, n - 1).replace(/\s+\S*$/, '')}…` : text; }

// Sources in an answer open the note they came from
document.getElementById('askOutput')?.addEventListener('click', event => {
  const src = event.target.closest('.chat-src-item');
  if (src && src.dataset.item) openNoteById(Number(src.dataset.item), src);
});

// ↑ in an empty composer brings back the last question, to fix or ask again
document.getElementById('askQuestion')?.addEventListener('keydown', event => {
  const input = event.currentTarget;
  if (event.key !== 'ArrowUp' || input.value) return;
  const last = [...chatHistory].reverse().find(t => t.role === 'user');
  if (!last) return;
  event.preventDefault();
  input.value = last.text;
  requestAnimationFrame(() => input.setSelectionRange(input.value.length, input.value.length));
});

// Under the composer: whether answers come from a model or from the built-in rules
async function showAskEngine() {
  const foot = document.querySelector('.ask-foot');
  if (!foot) return;
  let info;
  try { info = await fetchJson('/api/privacy', undefined, 'privacy'); } catch { return; }
  const on = info.ai_configured && info.ai_enabled;
  const name = info.ai_provider === 'ollama' ? 'Phi-3 (local)' : info.ai_provider === 'claude' ? 'Claude' : info.ai_provider === 'openai' ? 'OpenAI' : info.ai_provider === 'gemini' ? 'Gemini' : 'AI';
  const status = on ? `${esc(name)} answers` : info.ai_configured ? `${esc(name)} disabled · built-in answers` : 'Built-in answers';
  const title = on ? 'A language model writes answers from your notes.' : info.ai_configured
    ? `${name} is configured but AI answering is disabled; questions use built-in search and rules.`
    : 'Every question uses built-in search and rules until a local or cloud AI provider is available.';
  foot.innerHTML = `<span class="ask-engine${on ? ' is-on' : ''}" title="${esc(title)}"><i></i>${status}</span> · Only from what you saved. It asks before changing anything.`;
}
showAskEngine();

async function sendToAssistant(message) {
  const body = chatTurnShell(message);
  const history = chatHistory.slice(-6);
  rememberTurn('user', message);
  const keptQuestion = keepMessage('user', message);
  try {
    const response = await fetch('/api/assistant', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({message, history, chat_id: currentChatId || null})
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || 'Unable to answer that.');
    renderChatReply(body, message, data);
    typeOut(body, () => { addFollowUps(body, message, data); scrollChatToEnd(); });
    scrollChatToEnd();
    setStatus('askStatus', '');
    await keptQuestion;
    keepReply(body, data.reply || (data.answer && data.answer.answer) || 'Answered.', data);
  } catch (err) {
    body.innerHTML = `<p class="mini-label">${esc(err.message)}</p>`;
  }
}

async function askInbox(event) {
  event.preventDefault();
  const input = document.getElementById('askQuestion');
  const question = input.value.trim();
  if (!question) return;
  if (!askScope) {
    input.value = '';
    setButtonBusy('askButton', true, 'Thinking…', 'Ask');
    try { await sendToAssistant(question); } finally { setButtonBusy('askButton', false, 'Thinking…', 'Ask'); }
    return;
  }
  input.value = '';
  const body = chatTurnShell(question);
  const keptQuestion = keepMessage('user', question);
  setButtonBusy('askButton', true, 'Thinking…', 'Ask');
  try {
    const data = await fetchJson(
      '/api/ask',
      {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(askScope ? {question, item_id: askScope.id, chat_id: currentChatId || null} : {question, chat_id: currentChatId || null})
      },
      'Unable to answer from your inbox.'
    );
    renderAskResponse(body, data);
    scrollChatToEnd();
    setStatus('askStatus', '');
    await keptQuestion;
    keepReply(body, data.answer || 'Answered.', {scoped: true, ask: data});
  } catch {
    body.innerHTML = '<p class="mini-label">Couldn’t answer that from your inbox. Please try again.</p>';
  } finally {
    setButtonBusy('askButton', false, 'Thinking…', 'Ask');
  }
}

function friendlyDate(iso) {
  if (!iso) return '';
  const day = new Date(`${String(iso).slice(0, 10)}T00:00:00`);
  if (Number.isNaN(day.getTime())) return String(iso);
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const diff = Math.round((day - today) / 86400000);
  if (diff === 0) return 'Today';
  if (diff === 1) return 'Tomorrow';
  if (diff === -1) return 'Yesterday';
  return day.toLocaleDateString(undefined, {weekday: 'short', day: 'numeric', month: 'short'});
}

function dueLabel(item) {
  if (item.normalized_due_on) return friendlyDate(item.normalized_due_on);
  return item.original_timing_phrase || 'No date';
}

function focusReason(item) {
  const parts = [];
  if (item.attention_bucket === 'overdue') parts.push('Overdue');
  else if (item.attention_bucket === 'today') parts.push('Due today');
  // (the words the date came from, like “tomorrow”, are left out: the date itself is on the right)
  if (item.attention_bucket === 'overdue' || item.attention_bucket === 'today') {
    parts.push(`${item.priority} priority`);
  }
  if (item.needs_confirmation) parts.push('needs confirmation');
  return parts.join(' · ');
}

function renderFocusCard(item) {
  const card = document.createElement('div');
  card.className = 'focus-card';
  card.dataset.priority = (item.priority || '').toLowerCase();
  card.dataset.bucket = item.attention_bucket || '';
  card.dataset.id = String(item.id);

  const check = document.createElement('label');
  check.className = 'check';
  const box = document.createElement('input');
  box.type = 'checkbox';
  box.setAttribute('aria-label', `Mark "${item.text}" as done`);
  box.addEventListener('change', () => {
    check.classList.add('pop');
    transitionTask(item.id, 'complete', card);
  });
  const mark = document.createElement('span');
  mark.className = 'box';
  mark.innerHTML = TASK_CHECK_ICON;
  check.append(box, mark);

  const body = document.createElement('div');
  body.className = 'fc-body';
  const title = document.createElement('h3');
  title.textContent = item.text;
  title.title = item.text;  // the card keeps one line; the whole task shows on hover
  body.append(title);
  const why = focusReason(item);
  if (why) {
    const reason = document.createElement('p');
    reason.textContent = why;
    body.append(reason);
  }
  const relChips = renderTaskRelChips(item.relationship_context);
  if (relChips) body.append(relChips);

  const time = document.createElement('span');
  time.className = 'fc-time';
  time.textContent = dueLabel(item);

  card.append(check, body, time);
  return card;
}

// Rebuild a list and let the sections below glide to their new place. Only transforms move, so the page
// is laid out once instead of on every frame (the old height animation re-flowed the whole Today screen).
function smoothSwap(root, rebuild) {
  const view = root.closest('.view') || document;
  const followers = Array.from(view.querySelectorAll('.t-section, .weekly-card'))
    .filter(el => !el.contains(root) && (root.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING));
  const before = followers.map(el => el.getBoundingClientRect().top);
  rebuild();
  followers.forEach((el, i) => {
    const dy = before[i] - el.getBoundingClientRect().top;
    if (Math.abs(dy) < 1) return;
    el.style.transition = 'none';
    el.style.transform = `translateY(${dy}px)`;
    requestAnimationFrame(() => {
      el.style.transition = 'transform 0.6s cubic-bezier(0.32, 0.72, 0, 1)';
      el.style.transform = '';
      setTimeout(() => { el.style.transition = ''; }, 650);
    });
  });
}

function fillFocusList(rootId, metaId, items, emptyMessage, metaLabel, quiet) {
  const root = document.getElementById(rootId);
  // Quiet refresh: cards that were already on screen do not replay their entrance animation
  const known = new Set(quiet ? Array.from(root.querySelectorAll('.focus-card')).map(c => c.dataset.id) : []);
  const sig = items.map(i => `${i.id}:${i.due_on || ''}:${i.priority || ''}:${i.snoozed_until || ''}`).join('|');
  if (quiet && root.dataset.sig === sig && root.children.length) {
    document.getElementById(metaId).textContent = items.length ? `${items.length} ${metaLabel}` : '';
    return;
  }
  root.dataset.sig = sig;
  document.getElementById(metaId).textContent =
    items.length ? `${items.length} ${metaLabel}` : '';
  const build = () => {
    root.replaceChildren();
    if (!items.length) {
      const empty = document.createElement('div');
      empty.className = 'empty-card';
      empty.textContent = emptyMessage;
      root.append(empty);
      return;
    }
    items.forEach((item, index) => {
      const card = renderFocusCard(item);
      card.style.setProperty('--i', String(index));
      if (known.has(String(item.id))) card.classList.add('no-enter');
      root.append(card);
    });
  };
  if (quiet) smoothSwap(root, build); else build();
}

const PARKED_ICONS = {
  today: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M18.4 5.6l-2.1 2.1M7.7 16.3l-2.1 2.1"/><circle cx="12" cy="12" r="3.2"/></svg>',
  tomorrow: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h13M13 6l6 6-6 6"/></svg>',
  dismiss: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>'
};

async function parkedAction(item, kind, row) {
  if (pendingTaskActions.has(item.id)) return;
  const buttons = row.querySelectorAll('button');
  buttons.forEach(b => { b.disabled = true; });
  const today = new Date().toISOString().slice(0, 10);

  // Start the exit animation right away; the request runs alongside it
  collapseCard(row);
  row.classList.add('is-updating');

  const request = (async () => {
    if (kind === 'today' || kind === 'tomorrow') {
      if (item.snoozed_until && item.snoozed_until.slice(0, 10) > today) {
        await fetchJson(`/api/tasks/${item.id}/snooze`, {
          method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({until: today})
        }, 'Unable to wake this task.');
      }
      await fetchJson(`/api/tasks/${item.id}/confirm-timing`, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({timing_text: kind})
      }, 'Unable to schedule this task.');
      return kind === 'today' ? 'Moved to today. It now shows under “Needs you now”.' : 'Scheduled for tomorrow.';
    }
    await fetchJson(`/api/tasks/${item.id}/dismiss`, {method: 'POST'}, 'Unable to dismiss this task.');
    return 'Task dismissed.';
  })();

  try {
    const message = await request;
    await sleep(720);
    row.remove();
    if (kind === 'dismiss') offerUndo(message, () => undoTask(item.id));
    else setStatus('taskStatus', message);
    loadAttention({quiet: true});
    loadTasks({quiet: true});
  } catch {
    // Put the row back the way it was
    row.classList.remove('is-updating', 'leaving');
    row.style.height = '';
    row.style.overflow = '';
    row.style.display = '';
    buttons.forEach(b => { b.disabled = false; });
    setStatus('taskStatus', 'We could not update this task. Please try again.', true);
  }
}

function renderParked(parked, quiet) {
  document.getElementById('parkedMeta').textContent = parked.length ? `${parked.length} parked` : '';
  const root = document.getElementById('parkedList');
  if (quiet && root.querySelector('.parked-row')) {
    // Reconcile in place: drop rows that left, add rows that arrived, leave the rest untouched
    const keep = new Set(parked.map(p => String(p.item.id)));
    root.querySelectorAll('.parked-row').forEach(row => { if (!keep.has(row.dataset.id)) row.remove(); });
    const present = new Set(Array.from(root.querySelectorAll('.parked-row')).map(r => r.dataset.id));
    parked.forEach((entry, index) => { if (!present.has(String(entry.item.id))) root.append(buildParkedRow(entry, index)); });
    if (!parked.length) root.innerHTML = '<div class="empty-card">Nothing parked. Every open task has a date.</div>';
    return;
  }
  root.replaceChildren();
  if (!parked.length) {
    root.innerHTML = '<div class="empty-card">Nothing parked. Every open task has a date.</div>';
    return;
  }
  parked.forEach((entry, index) => root.append(buildParkedRow(entry, index)));
}

function buildParkedRow({item, label, tone}, index) {
  {
    const row = document.createElement('div');
    row.className = 'parked-row';
    row.dataset.id = String(item.id);
    row.dataset.priority = (item.priority || '').toLowerCase();
    row.style.setProperty('--i', String(index));

    const check = document.createElement('label');
    check.className = 'check';
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.setAttribute('aria-label', `Mark "${item.text}" as done`);
    const mark = document.createElement('span');
    mark.className = 'box';
    mark.innerHTML = TASK_CHECK_ICON;
    check.append(box, mark);

    const text = document.createElement('span');
    text.className = 'row-text';
    text.textContent = item.text;
    text.title = item.text;

    const pill = document.createElement('span');
    pill.className = `state-pill ${tone}`;
    pill.textContent = label;

    const actions = document.createElement('div');
    actions.className = 'parked-actions';
    const make = (kind, title) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = `secondary p-act ${kind}`;
      b.innerHTML = `${PARKED_ICONS[kind]}<span>${title}</span>`;
      b.addEventListener('click', () => parkedAction(item, kind, row));
      return b;
    };
    actions.append(make('today', 'Do today'), make('tomorrow', 'Tomorrow'), make('dismiss', 'Dismiss'));

    box.addEventListener('change', () => {
      check.classList.add('pop');
      transitionTask(item.id, 'complete', row);
    });

    row.append(check, text, pill, actions);
    return row;
  }
}

// ---- Today: "Worth a second look" (dormant notes) and "This week" ----
function daysAgo(iso) {
  const days = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 86400000));
  return days === 0 ? 'today' : days === 1 ? 'yesterday' : `${days} days ago`;
}

async function loadRevisit() {
  const section = document.getElementById('revisitSection');
  if (!section) return;
  try {
    const items = await fetchJson('/api/revisit?days=30&limit=6', undefined, 'revisit');
    const list = document.getElementById('revisitList');
    list.replaceChildren();
    section.hidden = !items.length;
    document.getElementById('revisitMeta').textContent = items.length ? `${items.length} to review` : '';
    items.forEach((item, index) => {
      const row = document.createElement('div');
      row.className = 'parked-row';
      row.dataset.id = String(item.id);
      row.style.setProperty('--i', String(index));
      const text = document.createElement('span');
      text.className = 'row-text';
      text.textContent = pinTitle(item);
      text.title = pinTitle(item);
      const when = document.createElement('span');
      when.className = 'state-pill';
      when.textContent = `Saved ${daysAgo(item.reviewed_at || item.updated_at || item.created_at)}`;
      const actions = document.createElement('div');
      actions.className = 'parked-actions';
      const keep = document.createElement('button');
      keep.type = 'button';
      keep.className = 'secondary p-act today';
      keep.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.2 4.2L19 7"/></svg><span>Keep</span>`;
      keep.addEventListener('click', async () => {
        keep.disabled = true;
        collapseCard(row);
        try {
          await fetchJson(`/api/items/${item.id}/keep`, {method: 'POST'}, 'Unable to update this note.');
          setTimeout(() => { row.remove(); loadRevisit(); }, 760);
        } catch {
          row.classList.remove('leaving'); row.style.height = ''; row.style.overflow = ''; row.style.display = ''; keep.disabled = false;
          setStatus('noteStatus', 'We could not update that note.', true);
        }
      });
      const letGo = document.createElement('button');
      letGo.type = 'button';
      letGo.className = 'secondary p-act dismiss';
      letGo.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg><span>Let go</span>`;
      letGo.addEventListener('click', () => {
        // Hide it now; the real delete waits a few seconds so it can be undone
        keep.disabled = letGo.disabled = true;
        collapseCard(row);
        let settled = false;
        const commit = async () => {
          if (settled) return;
          settled = true;
          try { await fetchJson(`/api/items/${item.id}`, {method: 'DELETE'}, 'Unable to delete note.'); row.remove(); loadRevisit(); loadNotes(); }
          catch { row.classList.remove('leaving'); row.style.height = ''; row.style.overflow = ''; row.style.display = ''; keep.disabled = letGo.disabled = false; setStatus('noteStatus', 'We could not delete that note.', true); }
        };
        offerUndo('Note deleted.', () => {
          if (settled) return;
          settled = true;
          row.classList.remove('leaving'); row.style.height = ''; row.style.overflow = ''; row.style.display = ''; keep.disabled = letGo.disabled = false;
        }, {duration: 6500, onClose: commit});
      });
      actions.append(keep, letGo);
      row.append(text, when, actions);
      list.append(row);
    });
  } catch { section.hidden = true; }
}

const WK_ICONS = {
  saved: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 13l2-7h12l2 7v5H4v-5zM4 13h5l1 2h4l1-2h5"/></svg>',
  finished: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.2 4.2L19 7"/></svg>',
  open: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8"/><path d="M12 8v4l3 2"/></svg>',
  overdue: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4l9 16H3L12 4zM12 10v4M12 17v.01"/></svg>'
};

function countUpTo(el, target, duration = 900) {
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches || target < 2) { el.textContent = target; return; }
  const started = performance.now();
  (function tick(now) {
    const t = Math.min(1, (now - started) / duration);
    el.textContent = Math.round(target * (1 - Math.pow(1 - t, 3)));
    if (t < 1) requestAnimationFrame(tick);
  })(started);
}

// The "This week" card plays its animation every time it scrolls into view, and resets when it leaves
function watchWeeklyCard() {
  const card = document.getElementById('weeklyCard');
  if (!card || !('IntersectionObserver' in window)) { if (card) card.classList.add('in'); return; }
  const play = () => {
    card.classList.add('in');
    card.querySelectorAll('[data-n]').forEach(el => countUpTo(el, Number(el.dataset.n), el.closest('.wk-pct') ? 1400 : 1000));
  };
  const reset = () => {
    card.classList.remove('in');
    card.querySelectorAll('[data-n]').forEach(el => { el.textContent = '0'; });
  };
  new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (entry.intersectionRatio >= 0.4 && !card.classList.contains('in')) play();
      else if (entry.intersectionRatio === 0 && card.classList.contains('in')) reset();
    }
  }, {threshold: [0, 0.4]}).observe(card);
}
watchWeeklyCard();

async function loadWeekly() {
  const section = document.getElementById('weeklySection');
  if (!section) return;
  try {
    const w = await fetchJson('/api/weekly', undefined, 'weekly');
    const card = document.getElementById('weeklyCard');
    document.getElementById('weeklyMeta').textContent = 'last 7 days';
    const total = w.finished + w.open;
    const pct = total ? Math.round((w.finished / total) * 100) : 0;
    const tile = (kind, n, label, color, i) =>
      `<div class="wk-stat" style="--c:${color}; --i:${i}"><span class="wk-ic">${WK_ICONS[kind]}</span><b data-n="${n}">${n}</b><span class="wk-label">${label}</span></div>`;
    const plural = (n, one, many) => `<b class="wk-num">${n}</b> ${n === 1 ? one : many}`;
    const summary = `You saved ${plural(w.saved, 'item', 'items')} and finished ${plural(w.finished, 'task', 'tasks')}.`
      + (w.open ? ` ${plural(w.open, 'is', 'are')} still open${w.overdue ? `, <b class="wk-num">${w.overdue}</b> overdue` : ''}.` : '');
    card.innerHTML = `
      <div class="wk-top">
        <div class="wk-ring-wrap" role="img" aria-label="${pct} percent of tasks done">
          <div class="wk-ring" style="--wkp:${pct}"></div>
          <div class="wk-cap" style="--wkp:${pct}" aria-hidden="true"></div>
          <span class="wk-pct"><b data-n="${pct}">${pct}</b><small>%</small></span>
        </div>
        <div class="wk-lead">
          <p class="wk-summary">${summary}</p>
          <p class="wk-sub">${w.finished} of ${total} tasks done${w.overdue ? `, ${w.overdue} overdue` : ''}</p>
        </div>
      </div>
      <div class="wk-stats">
        ${tile('saved', w.saved, 'saved', '#8b5cf6', 0)}${tile('finished', w.finished, 'finished', '#10b981', 1)}${tile('open', w.open, 'open', '#f59e0b', 2)}${tile('overdue', w.overdue, 'overdue', '#f43f5e', 3)}
      </div>
`;
    // Numbers start at 0 and count up each time the card scrolls into view (see watchWeeklyCard)
    if (!card.classList.contains('in')) card.querySelectorAll('[data-n]').forEach(el => { el.textContent = '0'; });
    section.hidden = false;
  } catch { section.hidden = true; }
}

const REMINDER_STATUS = {scheduled: 'Scheduled', delivered: 'Shown here', retrying: 'Retrying', failed: 'Failed', cancelled: 'Cancelled', held: 'Held (quiet hours)'};
const EMAIL_STATUS = {delivered: 'emailed', retrying: 'email retrying', failed: 'email failed', pending: 'email pending'};

function reminderLabel(r) {
  // Each channel speaks for itself: "Shown here" never hides an email that failed.
  const base = r.status === 'held' && r.held_until ? `Held until ${r.held_until}` : (REMINDER_STATUS[r.status] || r.status);
  return r.email_status ? `${base} · ${EMAIL_STATUS[r.email_status] || r.email_status}` : base;
}

async function loadReminders() {
  const section = document.getElementById('reminderSection');
  if (!section) return;
  try {
    const rows = (await fetchJson('/api/reminders', {}, 'Unable to load reminders.')).filter(r => r.status !== 'cancelled').slice(0, 5);  // done tasks' old reminders are noise
    section.hidden = !rows.length;
    document.getElementById('reminderMeta').textContent = '';
    document.getElementById('reminderList').innerHTML = rows.map(r => `
      <div class="suggest-row">
        <span class="s-main rem-main"><span class="hu-text">${esc(r.text)}</span><small>${esc(reminderWhen(r.reminder_at))}${r.error ? ` · ${esc(r.error)}` : ''}</small></span>
        <span class="s-tag rs-${esc(r.status)}">${esc(reminderLabel(r))}</span>
      </div>`).join('');
  } catch {
    section.hidden = true;
  }
}

// Heads-ups are one quiet line each. Tap a line to see why it is there.
function renderHeadsUp(data) {
  const section = document.getElementById('headsUpSection');
  const list = document.getElementById('headsUpList');
  const items = (data && data.heads_up) || [];
  // Heads-ups are opt-in: while they are off, one quiet card says what they are and turns them on
  if (data && data.paused) {
    section.hidden = false;
    document.getElementById('headsUpMeta').textContent = '';
    list.innerHTML = `<div class="suggest-row hu-optin"><span class="s-main rem-main"><span class="hu-text">Heads-ups are off</span><small>Coming deadlines, people you wait on, things you said you'd do.</small></span></div>`;
    const row = list.querySelector('.hu-optin');
    row.append(actionButton('Turn on', 'secondary hu-on', async () => {
      try {
        const r = await fetch('/api/notifications', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({heads_up: true})});
        if (!r.ok) throw new Error();
        loadAttention({quiet: true});
        if (typeof loadAlerts === 'function') loadAlerts();
      } catch { setStatus('briefingStatus', 'Couldn’t turn heads-ups on. Try again in Settings.', true); }
    }));
    return;
  }
  section.hidden = !items.length;
  if (!items.length) return;
  document.getElementById('headsUpMeta').textContent = `${items.length}`;
  list.innerHTML = '';
  for (const h of items) {
    const row = document.createElement('details');
    row.className = 'hu';
    row.innerHTML = `
      <summary class="suggest-row"><span class="s-main"><span class="hu-text">${esc(h.short || h.title)}</span></span><span class="s-tag">${esc(h.when || h.label)}</span></summary>
      <div class="hu-why"><span>${esc(h.why || '')}</span></div>`;
    const why = row.querySelector('.hu-why');
    if (h.kind === 'promise' && h.proposal_text) {
      const source = h.evidence[0] ? h.evidence[0].item_id : 0;
      const slug = h.proposal_text.toLowerCase().replace(/[^a-z0-9]+/g, '-').slice(0, 40);
      const key = `promise-${source}-${slug}`.slice(0, 64).replace(/-+$/, '');
      why.append(actionButton('Make it a task', 'secondary', () => confirmProposal({
        type: 'create_task', text: h.proposal_text, idempotency_key: key, source_text: h.evidence[0] ? h.evidence[0].text : h.proposal_text
      }, why)));
    } else if (h.kind === 'deadline') {
      const open = document.createElement('a');
      open.className = 'src-open';
      open.href = '#tasks';
      open.textContent = 'Open';
      why.append(open);
    }
    list.append(row);
  }
}

async function loadAttention(options) {
  const quiet = Boolean(options && options.quiet);
  const briefingRoot = document.getElementById('briefing');
  try {
    const [briefing, board] = await Promise.all([
      fetchJson('/api/briefing', {}, 'Unable to load briefing.'),
      fetchJson('/api/attention', {}, 'Unable to load attention board.')
    ]);

    const heads = await fetchJson('/api/heads-up', {}, 'Unable to load heads-up.').catch(() => null);
    renderHeadsUp(heads);
    loadReminders();
    // Your own rule ("3 tasks a day") caps what Today asks of you; the rest waits, it isn't lost.
    const cap = heads && heads.plan && heads.plan.limit;
    const focus = briefing.focus || [];
    fillFocusList(
      'focusList', 'focusMeta', cap ? focus.slice(0, cap) : focus,
      'Nothing needs you right now. Enjoy the quiet.', 'pending today', quiet
    );
    const outdated = board.outdated || [];
    const hint = document.getElementById('outdatedHint');
    hint.hidden = !outdated.length;
    hint.textContent = outdated.length
      ? `${outdated.length} task${outdated.length > 1 ? 's' : ''} hidden: ${outdated.length > 1 ? 'their plans were' : 'its plan was'} cancelled`
      : '';
    hint.title = outdated.map(t => t.text).join('\n');
    if (cap) {
      const kept = Math.max(0, focus.length - cap);
      document.getElementById('focusMeta').textContent = `Your rule: ${cap} a day${kept ? ` · ${kept} kept for later` : ''}`;
    }
    fillFocusList(
      'upcomingList', 'upcomingMeta', board.upcoming || [],
      'Nothing is scheduled ahead yet.', 'upcoming', quiet
    );

    const parked = [
      ...(board.unscheduled || []).map(item => ({item, label: 'No date', tone: ''})),
      ...(board.snoozed || []).map(item => ({
        item,
        label: snoozeText(item.snoozed_until),
        tone: 'cyan'
      }))
    ];
    renderParked(parked, quiet);

    briefingRoot.innerHTML = `
      <div class="insight-label"><i class="dot violet" aria-hidden="true"></i>Briefing</div>
      <p class="insight-text">${esc(briefing.summary)}${(briefing.priority_suggestions || []).length ? '' : ' No timed open tasks need focus yet.'}</p>
      <div class="insight-foot"><span class="fc-time">Reference date ${esc(briefing.reference_date)}</span></div>`;

    const confirm = board.needs_confirmation || [];
    document.getElementById('suggestList').innerHTML = confirm.length
      ? confirm.map(item => `
          <a class="suggest-row" href="#tasks">
            <span class="s-main"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg><span>Confirm the date for “${esc(item.text)}”</span></span>
            <span class="s-tag">Needs confirmation</span>
          </a>`).join('')
      : '<div class="empty-card">No suggestions right now. Dates that need your confirmation will show up here.</div>';

    setStatus('briefingStatus', '');
    if (!quiet) { loadRevisit(); loadWeekly(); }
  } catch {
    setStatus('briefingStatus', 'Could not load your focus for today.', true);
  }
}

async function previewCalendarForTask(task) {
  setStatus('calendarStatus', 'Building calendar preview…');
  try {
    const preview = await fetchJson(
      '/api/calendar/preview',
      {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({task_id: task.id})
      },
      'Unable to preview calendar event.'
    );
    const root = document.getElementById('calendarPreview');
    root.innerHTML = [
      `<strong>Calendar preview</strong> (${esc(preview.provider)} / ${esc(preview.status)})`,
      `<div>${esc(preview.title)} · ${esc(preview.start_date)} (${esc(preview.timezone)})</div>`,
      `<div class="provenance">${(preview.notes || []).map(note => esc(note)).join(' · ')}</div>`
    ].join('');
    const confirmBtn = actionButton('Confirm (mock only)', '', async () => {
      try {
        const confirmed = await fetchJson(
          '/api/calendar/confirm',
          {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({draft_id: preview.draft_id})
          },
          'Unable to confirm calendar action.'
        );
        setStatus(
          'calendarStatus',
          confirmed.status === 'confirmed_mock'
            ? 'Mock calendar confirmation recorded. No external event created.'
            : `Calendar action status: ${confirmed.status}`
        );
        root.innerHTML += `<div class="provenance"><span class="label">Receipt</span>: ${esc(confirmed.status)} / ${esc(confirmed.provider)}</div>`;
      } catch (error) {
        setStatus('calendarStatus', error.message || 'Calendar confirm blocked or failed.', true);
      }
    });
    root.appendChild(confirmBtn);
    setStatus('calendarStatus', 'Preview ready — confirm explicitly to record a mock receipt.');
  } catch (error) {
    setStatus('calendarStatus', error.message || 'Calendar preview failed.', true);
  }
}

(function setupBookmarklet() {
  const link = document.getElementById('bookmarkletLink');
  if (!link) return;
  const code = `(function(){window.open('${location.origin}/share?url='+encodeURIComponent(location.href)+'&title='+encodeURIComponent(document.title),'_blank','width=460,height=520')})()`;
  link.setAttribute('href', 'javascript:' + code);
  link.addEventListener('click', event => {
    event.preventDefault();
    setStatus('noteStatus', 'Drag this link to your bookmarks bar. Click it on any page to save that page here.');
  });
})();

// The account button shows a person glyph rather than initials
const ACCOUNT_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="8.6" r="3.6"/><path d="M5 19.4c1.2-3.3 4-5 7-5s5.8 1.7 7 5"/></svg>';
function paintAvatars() {
  ['avatarInitials', 'avatarBig'].forEach((id) => {
    const el = document.getElementById(id);
    if (el && !el.querySelector('svg')) el.innerHTML = ACCOUNT_ICON;
  });
}

async function loadAuthUser() {
  try {
    const user = await fetchJson('/api/auth/me', {}, 'Unable to load session.');
    const engineering = document.getElementById('engineeringConsoleLink');
    if (engineering) engineering.hidden = !user.engineering_console;
    document.getElementById('authUser').textContent = user.display_name;
    document.getElementById('authEmail').textContent = user.email;
    paintAvatars();
    document.getElementById('accountToggle').title = `${user.display_name} · ${user.email}`;
    window.lifeInboxAuthState = {user};  // scripts that load later read this (they may miss the event)
    document.dispatchEvent(new CustomEvent('auth:user', {detail: user}));
    loadDemoWorkspace();
  } catch {
    const engineering = document.getElementById('engineeringConsoleLink');
    if (engineering) engineering.hidden = true;
    document.getElementById('authUser').textContent = 'Not signed in';
    document.getElementById('authEmail').textContent = '';
    paintAvatars();
    document.getElementById('accountToggle').title = 'Account';
    window.lifeInboxAuthState = {user: null};
    document.dispatchEvent(new CustomEvent('auth:anonymous'));
  }
}

async function loadDemoWorkspace() {
  const menu = document.getElementById('demoWorkspaceMenu');
  if (!menu) return;
  try {
    const state = await fetchJson('/api/demo-workspace', {}, '');
    menu.hidden = false;
    document.getElementById('demoWorkspaceStatus').textContent = state.loaded ? `DEMO DATA loaded · ${state.counts.items} items, ${state.counts.tasks} tasks` : 'Synthetic India data for a safe product walkthrough.';
  } catch { menu.hidden = true; }
}

(function demoWorkspaceControls() {
  const menu = document.getElementById('demoWorkspaceMenu');
  if (!menu) return;
  const status = document.getElementById('demoWorkspaceStatus');
  const request = (url, method) => fetchJson(url, {method, headers: {'X-Life-Inbox-Demo': '1'}}, 'Demo Workspace action failed.');
  menu.addEventListener('click', async (event) => {
    const button = event.target.closest('[data-demo-action]');
    if (!button) return;
    const action = button.dataset.demoAction;
    if (action === 'walkthrough') {
      const data = await fetchJson('/api/demo-workspace/walkthrough', {}, 'Unable to load walkthrough.');
      status.textContent = data.steps.join('  •  ');
      return;
    }
    const messages = {
      load: 'Load a complete Life Inbox demo workspace? This will add sample information to your account without removing your existing data.',
      refresh: 'Refresh demo data? Demo-generated records and any edits to them will be replaced. Your other data stays untouched.',
      remove: 'Remove demo-generated data only? Your existing personal notes, tasks and files will stay untouched.'
    };
    if (!window.confirm(messages[action])) return;
    button.disabled = true;
    try {
      const data = await request(action === 'remove' ? '/api/demo-workspace' : `/api/demo-workspace/${action}`, action === 'remove' ? 'DELETE' : 'POST');
      if (action === 'remove') status.textContent = data.removed ? 'Demo-generated records were removed.' : 'No demo workspace was loaded.';
      else status.textContent = `Your demo workspace is ready. ${data.items} inbox items, ${data.tasks} tasks, ${data.topics} topics, ${data.parked} parked ideas, ${data.focus_sessions} focus sessions and ${data.relations} links created.`;
      await Promise.all([loadNotes(), loadTasks(), loadTopics(), loadDashboard(), loadAttention(), loadHomeDashboard(), loadDemoWorkspace()]);
    } catch (error) { status.textContent = error.message || 'Demo Workspace action failed.'; }
    finally { button.disabled = false; }
  });
  document.addEventListener('keydown', event => {
    if (event.ctrlKey && event.altKey && event.key.toLowerCase() === 'd' && !menu.hidden) {
      event.preventDefault(); document.getElementById('accountToggle').click();
    }
  });
})();

async function devLogin(event) {
  event.preventDefault();
  const email = document.getElementById('devLoginEmail').value.trim();
  if (!email) return;
  try {
    const user = await fetchJson(
      '/api/auth/dev-login',
      {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({email})
      },
      'Unable to sign in.'
    );
    location.hash = '#capture';
    setStatus('authStatus', `Signed in as ${user.email}`);
    await loadAuthUser();
    await loadLatestAnalysis();
    await loadNotes();
    await loadTasks();
    await loadAttention();
    await loadDashboard();
    await loadHomeDashboard();
  } catch {
    setStatus('authStatus', 'Sign-in failed (dev login may be disabled).', true);
  }
}

async function logoutSession() {
  try {
    await fetchJson('/api/auth/logout', {method: 'POST'}, 'Unable to sign out.');
    setStatus('authStatus', 'Signed out.');
    await loadAuthUser();
    await loadLatestAnalysis();
    await loadNotes();
    await loadTasks();
    await loadAttention();
    await loadDashboard();
  } catch {
    setStatus('authStatus', 'Sign-out failed.', true);
  }
}

syncControlsFromUrl();
paintSmartChips();
loadAuthUser();
loadTasks();
loadDashboard();
// Everything else waits until the first paint is done, so the screen shows up immediately.
(window.requestIdleCallback || (fn => setTimeout(fn, 150)))(() => {
  loadNotes();
  refreshLibraryIntelligenceProgress();
  loadLatestAnalysis();
  loadTopics();
  loadAttention();
  loadPinnedStrip();
  loadConnections();
}, {timeout: 700});

window.addEventListener('popstate', () => {
  syncControlsFromUrl();
  loadNotes();
  loadTasks();
});


/* ---------- Bulk select on the Tasks screen ---------- */
(function bulkTasks() {
  const view = document.getElementById('view-tasks');
  const list = document.getElementById('tasks');
  const toggle = document.getElementById('bulkToggle');
  const bar = document.getElementById('bulkBar');
  const count = document.getElementById('bulkCount');
  if (!view || !list || !toggle || !bar) return;
  const selected = new Set();

  function paint() {
    count.textContent = `${selected.size} selected`;
    list.querySelectorAll('.task').forEach((card) => {
      card.classList.toggle('is-selected', selected.has(Number(card.dataset.taskId)));
    });
    bar.querySelectorAll('[data-bulk="complete"],[data-bulk="dismiss"]').forEach((b) => { b.disabled = !selected.size; });
  }

  function setMode(on) {
    view.classList.toggle('selecting', on);
    toggle.setAttribute('aria-pressed', String(on));
    toggle.textContent = on ? 'Done' : 'Select';
    bar.hidden = !on;
    if (!on) selected.clear();
    paint();
  }

  toggle.addEventListener('click', () => setMode(!view.classList.contains('selecting')));

  list.addEventListener('click', (event) => {
    if (!view.classList.contains('selecting')) return;
    const card = event.target.closest('.task');
    if (!card) return;
    event.preventDefault();
    event.stopPropagation();
    const id = Number(card.dataset.taskId);
    if (selected.has(id)) selected.delete(id); else selected.add(id);
    paint();
  }, true);

  // The list is rebuilt after loads; keep the highlight in step.
  new MutationObserver(() => paint()).observe(list, {childList: true});

  bar.addEventListener('click', async (event) => {
    const button = event.target.closest('[data-bulk]');
    if (!button) return;
    const action = button.dataset.bulk;
    if (action === 'cancel') { setMode(false); return; }
    if (!selected.size) return;
    const ids = [...selected];
    bar.querySelectorAll('button').forEach((b) => { b.disabled = true; });
    try {
      await fetchJson(
        '/api/tasks/bulk',
        {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ids, action})},
        'Unable to update tasks.'
      );
      const verb = action === 'complete' ? 'completed' : 'dismissed';
      if (window.lifeInboxToast) window.lifeInboxToast(`${ids.length} task${ids.length === 1 ? '' : 's'} ${verb}.`);
      setMode(false);
      await loadTasks({quiet: true});
    } catch {
      setStatus('taskStatus', 'Could not update the selected tasks. Nothing was changed.', true);
      paint();
    } finally {
      bar.querySelectorAll('button').forEach((b) => { b.disabled = false; });
      paint();
    }
  });
})();

(function deleteAllTasks() {
  const button = document.getElementById('deleteAllTasks');
  if (!button) return;

  button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      const tasks = await fetchJson('/api/tasks?status=all', undefined, 'Unable to load tasks.');
      if (!tasks.length) {
        setStatus('taskStatus', 'There are no tasks to delete.');
        return;
      }
      const message = `Delete all ${tasks.length} task${tasks.length === 1 ? '' : 's'} permanently? This cannot be undone.`;
      if (!window.confirm(message)) return;
      const result = await fetchJson('/api/tasks', {method: 'DELETE'}, 'Unable to delete tasks.');
      const deleted = result.deleted || 0;
      if (window.lifeInboxToast) {
        window.lifeInboxToast(`${deleted} task${deleted === 1 ? '' : 's'} deleted.`);
      } else {
        setStatus('taskStatus', `${deleted} task${deleted === 1 ? '' : 's'} deleted.`);
      }
      await loadTasks({quiet: true});
      loadAttention({quiet: true});
      loadDashboard();
    } catch {
      setStatus('taskStatus', 'Could not delete tasks. Nothing was changed.', true);
    } finally {
      button.disabled = false;
    }
  });
})();


/* ---------- Import notes from files ---------- */
(function importNotes() {
  const button = document.getElementById('importButton');
  const input = document.getElementById('importFile');
  if (!button || !input) return;
  button.addEventListener('click', () => input.click());

  async function textsFrom(file) {
    const body = await file.text();
    if (/\.json$/i.test(file.name)) {
      const data = JSON.parse(body);
      const items = Array.isArray(data.items) ? data.items : [];
      return items
        .filter((item) => item && item.item_type === 'text' && typeof item.raw_text === 'string')
        .map((item) => item.raw_text);
    }
    const name = file.name.replace(/\.[^.]+$/, '');
    return [body.trim().startsWith('#') ? body : `${name}\n${body}`];
  }

  input.addEventListener('change', async () => {
    const files = [...input.files];
    input.value = '';
    if (!files.length) return;
    const texts = [];
    try {
      for (const file of files) {
        if (file.size > 2_000_000) throw new Error('too big');
        texts.push(...await textsFrom(file));
      }
    } catch {
      if (window.lifeInboxToast) window.lifeInboxToast('Could not read that file. Use a Life Inbox JSON export, or .md / .txt notes.');
      return;
    }
    if (!texts.length) {
      if (window.lifeInboxToast) window.lifeInboxToast('Nothing to import in those files.');
      return;
    }
    try {
      const result = await fetchJson(
        '/api/import',
        {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({texts: texts.slice(0, 500)})},
        'Unable to import.'
      );
      const skipped = result.duplicates + result.too_long + result.empty;
      const note = `Imported ${result.imported} note${result.imported === 1 ? '' : 's'}`
        + (skipped ? `, skipped ${skipped} (already saved, empty, or over ${NOTE_TEXT_MAX} characters).` : '.');
      if (window.lifeInboxToast) window.lifeInboxToast(note);
      if (result.imported) {
        if (typeof loadNotes === 'function') await loadNotes();
      }
    } catch {
      if (window.lifeInboxToast) window.lifeInboxToast('Import failed. Nothing was added.');
    }
  });
})();


/* ---------- Capture drop areas: show the chosen file, accept drag and drop ---------- */
(function dropZones() {
  document.querySelectorAll('.composer .drop-zone input[type="file"]').forEach((input) => {
    const zone = input.closest('.drop-zone');
    const sub = zone.querySelector('.dz-sub');
    input.addEventListener('change', () => {
      const file = input.files && input.files[0];
      zone.classList.toggle('has-file', Boolean(file));
      sub.textContent = file ? file.name : sub.dataset.empty;
    });
    ['dragenter', 'dragover'].forEach((ev) => input.addEventListener(ev, () => zone.classList.add('is-over')));
    ['dragleave', 'drop'].forEach((ev) => input.addEventListener(ev, () => zone.classList.remove('is-over')));
  });

  // Dragging a link from another tab fills the URL field
  const urlZone = document.getElementById('urlDrop');
  const urlInput = document.getElementById('urlText');
  if (urlZone && urlInput) {
    urlZone.addEventListener('dragover', (e) => { e.preventDefault(); urlZone.classList.add('is-over'); });
    urlZone.addEventListener('dragleave', () => urlZone.classList.remove('is-over'));
    urlZone.addEventListener('drop', (e) => {
      e.preventDefault();
      urlZone.classList.remove('is-over');
      const dropped = (e.dataTransfer.getData('text/uri-list') || e.dataTransfer.getData('text/plain') || '').split('\n')[0].trim();
      if (dropped) { urlInput.value = dropped; urlInput.focus(); }
    });
  }
})();


/* ---------- Date sorting controls (Library and Tasks), remembered per browser ---------- */
(function dateSortControls() {
  const itemSort = document.getElementById('itemSort');
  if (itemSort) {
    sortValue('itemSort', 'lifeInboxItemSort', 'newest', ITEM_SORTS);
    itemSort.addEventListener('change', () => {
      try { localStorage.setItem('lifeInboxItemSort', itemSort.value); } catch { /* not saved */ }
      loadNotes();
    });
  }
  const taskSort = document.getElementById('taskSort');
  if (taskSort) {
    sortValue('taskSort', 'lifeInboxTaskSort', 'due', TASK_SORTS);
    taskSort.addEventListener('change', () => {
      try { localStorage.setItem('lifeInboxTaskSort', taskSort.value); } catch { /* not saved */ }
      changeTaskStatusFilter();
    });
  }
  const taskPriority = document.getElementById('taskPriority');
  if (taskPriority) {
    taskPriorityFilter();
    taskPriority.addEventListener('change', () => {
      try { localStorage.setItem('lifeInboxTaskPriority', taskPriority.value); } catch { /* not saved */ }
      changeTaskStatusFilter();
    });
  }
})();


/* ---------- Library: show notes from one day. A small calendar marks the days you saved something ---------- */
(function dayFilter() {
  const chip = document.getElementById('dateChip');
  const pop = document.getElementById('dayPop');
  const label = document.getElementById('dateChipText');
  const after = document.getElementById('afterFilter');
  const before = document.getElementById('beforeFilter');
  if (!chip || !pop || !after || !before) return;
  const counts = new Map(); // "2026-10" -> {"2026-10-30": 3}
  const today = new Date(); today.setHours(0, 0, 0, 0);
  let view = new Date(today.getFullYear(), today.getMonth(), 1);
  const key = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
  const dayKey = d => `${key(d)}-${String(d.getDate()).padStart(2, '0')}`;
  const pickedDay = () => (after.dataset.day ? new Date(`${after.dataset.day}T00:00:00`) : null);

  async function loadCounts(month) {
    if (counts.has(month)) return counts.get(month);
    try {
      const data = await fetchJson(`/api/items/calendar?month=${month}&tz_offset=${new Date().getTimezoneOffset()}`, undefined, 'Unable to load the calendar.');
      counts.set(month, data.days || {});
    } catch { counts.set(month, {}); }
    return counts.get(month);
  }

  async function render() {
    const month = key(view);
    const days = await loadCounts(month);
    if (month !== key(view)) return; // the person moved on while this loaded
    const picked = pickedDay();
    const lead = (new Date(view.getFullYear(), view.getMonth(), 1).getDay() + 6) % 7;
    const total = new Date(view.getFullYear(), view.getMonth() + 1, 0).getDate();
    const cells = [];
    for (let i = 0; i < lead; i++) cells.push('<span class="dtp-blank"></span>');
    for (let d = 1; d <= total; d++) {
      const date = new Date(view.getFullYear(), view.getMonth(), d);
      const n = days[dayKey(date)] || 0;
      const cls = ['dtp-day'];
      if (n) cls.push('has-items');
      if (date.getTime() === today.getTime()) cls.push('is-today');
      if (picked && date.getTime() === picked.getTime()) cls.push('is-picked');
      const title = n ? `${n} ${n === 1 ? 'item' : 'items'}` : 'Nothing saved';
      cells.push(`<button type="button" class="${cls.join(' ')}" data-day="${d}" title="${title}"${date > today ? ' disabled' : ''}>${d}</button>`);
    }
    const nextDisabled = view.getFullYear() === today.getFullYear() && view.getMonth() === today.getMonth();
    pop.innerHTML = `
      <div class="dtp">
        <div class="dtp-head">
          <button type="button" class="dtp-nav" data-nav="-1" aria-label="Previous month"><svg viewBox="0 0 24 24"><path d="M14 7l-5 5 5 5"/></svg></button>
          <span class="dtp-month">${esc(view.toLocaleDateString([], {month: 'long', year: 'numeric'}))}</span>
          <button type="button" class="dtp-nav" data-nav="1" aria-label="Next month"${nextDisabled ? ' disabled' : ''}><svg viewBox="0 0 24 24"><path d="M10 7l5 5-5 5"/></svg></button>
        </div>
        <div class="dtp-week">${['M', 'T', 'W', 'T', 'F', 'S', 'S'].map(d => `<span>${d}</span>`).join('')}</div>
        <div class="dtp-grid">${cells.join('')}</div>
        ${after.value || before.value ? '<div class="day-pop-foot"><button type="button" class="day-clear">Show all dates</button></div>' : ''}
      </div>`;
  }

  function choose(date) {
    const next = new Date(date.getFullYear(), date.getMonth(), date.getDate() + 1);
    after.value = date.toISOString();
    before.value = next.toISOString();
    after.dataset.day = dayKey(date);
    after.dataset.label = `On ${exactDay(dayKey(date))}`;
    close();
    applyItemFilters(new Event('submit'));
  }

  function clearDay() {
    after.value = ''; before.value = '';
    delete after.dataset.day; delete after.dataset.label;
    close();
    applyItemFilters(new Event('submit'));
  }

  function open() {
    const picked = pickedDay();
    view = picked ? new Date(picked.getFullYear(), picked.getMonth(), 1) : new Date(today.getFullYear(), today.getMonth(), 1);
    pop.hidden = false;
    chip.setAttribute('aria-expanded', 'true');
    // Open towards whichever side has room, so it never runs off the screen
    pop.classList.remove('align-right');
    if (chip.getBoundingClientRect().left + pop.offsetWidth > window.innerWidth - 12) pop.classList.add('align-right');
    render();
  }
  function close() { pop.hidden = true; chip.setAttribute('aria-expanded', 'false'); }

  chip.addEventListener('click', (e) => { e.stopPropagation(); if (pop.hidden) open(); else close(); });
  pop.addEventListener('click', (e) => {
    e.stopPropagation();
    const nav = e.target.closest('[data-nav]');
    if (nav) { view = new Date(view.getFullYear(), view.getMonth() + Number(nav.dataset.nav), 1); render(); return; }
    const day = e.target.closest('.dtp-day');
    if (day && !day.disabled) { choose(new Date(view.getFullYear(), view.getMonth(), Number(day.dataset.day))); return; }
    if (e.target.closest('.day-clear')) clearDay();
  });
  document.addEventListener('click', () => { if (!pop.hidden) close(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && !pop.hidden) { close(); chip.focus(); } });

  // The chip says what is filtered: a day, some other range (from typed words like "last week"), or nothing
  window.syncDateChip = function () {
    const on = Boolean(after.value || before.value);
    if (!on) delete after.dataset.day;
    recogniseDayFilter();
    const day = after.dataset.day;
    label.textContent = day ? new Date(`${day}T00:00:00`).toLocaleDateString([], {day: 'numeric', month: 'short'}) : (on ? 'Date range' : 'Any date');
    chip.classList.toggle('is-active', on);
    counts.clear(); // new or deleted notes change the dots
  };
  window.syncDateChip();
})();

// ---- Stay on the newest version. An open tab keeps running the code it loaded, so when the
// server has newer files the page reloads itself, but only while you aren't typing anything.
(function keepFresh() {
  const mine = (document.querySelector('script[src*="/static/app.js"]')?.src.match(/[?&]v=([^&]+)/) || [])[1];
  if (!mine) return;
  const busy = () => {
    const el = document.activeElement;
    if (el && /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) && el.value) return true;
    return [...document.querySelectorAll('textarea, input[type="text"], input[type="search"]')].some(f => f.value.trim());
  };
  const check = async () => {
    if (document.hidden) return;
    try {
      const {version} = await (await fetch('/api/health', {cache: 'no-store'})).json();
      if (version && version !== mine && !busy()) location.reload();
    } catch { /* offline: try again later */ }
  };
  setInterval(check, 30000);
  document.addEventListener('visibilitychange', check);
})();

// ---- Notifications (the navbar bell): reminders that went off, what is overdue or due today, tasks
// Organize found, and heads-ups. Built on the server from your own data; "read" is remembered there.
const ALERT_GROUPS = [
  ['Reminders', ['reminder']],
  ['Needs you', ['overdue', 'today']],
  ['Waiting for you', ['proposal']],
  ['Heads-up', ['heads-up']]
];
const ALERT_ICONS = {
  reminder: '<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z"/><path d="M10 20a2 2 0 0 0 4 0"/>',
  overdue: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
  today: '<rect x="3.5" y="5" width="17" height="15" rx="2.5"/><path d="M8 3v4M16 3v4M3.5 10h17"/>',
  proposal: '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/>',
  'heads-up': '<path d="M12 4a6 6 0 0 0-3.5 10.9V17h7v-2.1A6 6 0 0 0 12 4z"/><path d="M10 20h4"/>'
};
let alertsState = {items: [], unread: 0};

function alertWhen(alert) {
  if (alert.kind !== 'reminder') return '';
  const mins = Math.round((Date.now() - new Date(alert.when).getTime()) / 60000);
  if (mins < 1) return 'just now';
  if (mins < 60) return `${mins} min ago`;
  const hours = Math.round(mins / 60);
  return hours < 24 ? `${hours} h ago` : `${Math.round(hours / 24)} d ago`;
}

function renderAlerts() {
  const badge = document.getElementById('bellBadge');
  const list = document.getElementById('bellList');
  if (!badge || !list) return;
  const {items, unread} = alertsState;
  badge.hidden = !unread;
  badge.textContent = unread > 9 ? '9+' : String(unread);
  document.getElementById('bellButton').setAttribute('aria-label', unread ? `Notifications, ${unread} new` : 'Notifications');
  document.getElementById('bellReadAll').hidden = !unread;
  if (!items.length) {
    list.innerHTML = `<div class="bp-empty"><span class="bp-empty-ic"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.2 4.2L19 7"/></svg></span>
      <b>You’re all caught up</b><small>Reminders and anything due will show up here.</small></div>`;
    return;
  }
  list.innerHTML = ALERT_GROUPS.map(([label, kinds]) => {
    const rows = items.filter(a => kinds.includes(a.kind));
    if (!rows.length) return '';
    return `<p class="bp-group">${label}</p>${rows.map(a => `
      <div class="bp-row k-${esc(a.kind)}${a.read ? '' : ' is-new'}" data-key="${esc(a.key)}" data-go="${esc(a.go)}" role="button" tabindex="0">
        <span class="bp-ic bp-${esc(a.kind)}"><svg viewBox="0 0 24 24" aria-hidden="true">${ALERT_ICONS[a.kind] || ''}</svg></span>
        <span class="bp-text"><b>${esc(a.title)}</b><small>${esc(a.detail)}${alertWhen(a) ? ` · ${esc(alertWhen(a))}` : ''}</small></span>
        ${a.task_id ? `<button type="button" class="ghost bp-done" data-task="${Number(a.task_id)}" aria-label="Mark “${esc(a.title)}” done" title="Mark done"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.2 4.2L19 7"/></svg></button>` : ''}
        ${a.read ? '' : '<i class="bp-dot" aria-hidden="true"></i>'}
      </div>`).join('')}`;
  }).join('');
}

async function loadAlerts() {
  let data;
  try { data = await fetchJson('/api/alerts', undefined, 'alerts'); } catch { return; }
  const before = alertsState.unread;
  alertsState = data;
  renderAlerts();
  if (data.unread > before) {
    const bell = document.getElementById('bellButton');
    bell.classList.remove('ring');
    void bell.offsetWidth;  // restart the little ring
    bell.classList.add('ring');
  }
}

async function markAlertsRead(body) {
  try {
    alertsState = await fetchJson('/api/alerts/read', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
    }, 'alerts');
    renderAlerts();
  } catch { /* stays unread; nothing else depends on it */ }
}

function placeBellPanel() {
  const panel = document.getElementById('bellPanel');
  const r = document.getElementById('bellButton').getBoundingClientRect();
  const width = Math.min(380, window.innerWidth - 24);
  panel.style.width = `${width}px`;
  panel.style.left = `${Math.max(12, Math.min(r.right - width, window.innerWidth - width - 12))}px`;
  if (r.top > window.innerHeight / 2) { panel.style.top = 'auto'; panel.style.bottom = `${window.innerHeight - r.top + 10}px`; }
  else { panel.style.bottom = 'auto'; panel.style.top = `${r.bottom + 12}px`; }
}

function toggleBell(open) {
  const panel = document.getElementById('bellPanel');
  const button = document.getElementById('bellButton');
  if (!panel) return;
  const show = open === undefined ? panel.hidden : open;
  panel.hidden = !show;
  button.setAttribute('aria-expanded', String(show));
  if (show) {
    // only one menu at a time: the account menu (or any other) closes as this opens
    document.dispatchEvent(new CustomEvent('popup:open', {detail: 'bell'}));
    placeBellPanel();
    loadAlerts();
  }
}
document.addEventListener('popup:open', event => { if (event.detail !== 'bell') toggleBell(false); });

(function wireBell() {
  const button = document.getElementById('bellButton');
  const panel = document.getElementById('bellPanel');
  if (!button || !panel) return;
  button.addEventListener('click', event => { event.stopPropagation(); toggleBell(); });
  button.addEventListener('animationend', () => button.classList.remove('ring'));
  document.getElementById('bellReadAll').addEventListener('click', () => markAlertsRead({all: true}));
  panel.addEventListener('click', async event => {
    event.stopPropagation();
    const done = event.target.closest('.bp-done');
    if (done) {
      const id = Number(done.dataset.task);
      done.disabled = true;
      try {
        await fetchJson(`/api/tasks/${id}/complete`, {method: 'POST'}, 'Unable to complete the task.');
        offerUndo('Marked done.', () => undoTask(id).then(loadAlerts));
        loadTasks({quiet: true});
        loadAttention({quiet: true});
      } catch { done.disabled = false; }
      loadAlerts();
      return;
    }
    const row = event.target.closest('.bp-row');
    if (!row) return;
    if (row.classList.contains('is-new')) markAlertsRead({keys: [row.dataset.key]});
    toggleBell(false);
    location.hash = `#${row.dataset.go}`;
  });
  panel.addEventListener('keydown', event => {
    const row = event.target.closest('.bp-row');
    if (row && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); row.click(); }
  });
  document.addEventListener('click', event => { if (!panel.hidden && !panel.contains(event.target)) toggleBell(false); });
  document.addEventListener('keydown', event => { if (event.key === 'Escape' && !panel.hidden) { toggleBell(false); button.focus(); } });
  window.addEventListener('resize', () => { if (!panel.hidden) placeBellPanel(); });
  window.addEventListener('focus', loadAlerts);
  window.addEventListener('hashchange', () => setTimeout(loadAlerts, 400));
  setInterval(loadAlerts, 60000);
  loadAlerts();
})();

// The mouse wheel over the navbar, the notifications panel or a small menu never scrolls the page
// behind it. A list inside that can scroll (the notifications) scrolls on its own, and stops at its ends.
document.addEventListener('wheel', event => {
  let zone = event.target.closest && event.target.closest('.sidebar, .bell-panel, .chat-menu, .pick-layer, .account-pop, .ia-layer, .note-sheet, .img-viewer, .cop-panel');
  // Ask on a wide screen fills the screen: its chat list and conversation scroll, the page never does
  if (!zone && askScroller()) zone = event.target.closest && event.target.closest('.ask-layout');
  if (!zone) return;
  for (let el = event.target; el && el !== zone.parentElement; el = el.parentElement) {
    if (el.scrollHeight <= el.clientHeight + 1 || !/(auto|scroll)/.test(getComputedStyle(el).overflowY)) continue;
    const canMove = event.deltaY < 0 ? el.scrollTop > 0 : el.scrollTop + el.clientHeight < el.scrollHeight - 1;
    if (canMove) { event.stopPropagation(); return; }  // this list scrolls; the page does not
  }
  event.preventDefault();
  event.stopPropagation();
}, {capture: true, passive: false});

// ---- Inbox analysis screen: after Analyze (or "See what's in your inbox"), a sheet that tells you
// what is in your inbox and what to do first. Everything comes from /api/overview (your own data).
let analysisLayer = null;
const IA_ICONS = {
  focus: '<circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="4.5"/><circle cx="12" cy="12" r="0.8"/>',
  topics: '<rect x="4" y="4" width="7" height="7" rx="1.8"/><rect x="13" y="4" width="7" height="7" rx="1.8"/><rect x="4" y="13" width="7" height="7" rx="1.8"/><rect x="13" y="13" width="7" height="7" rx="1.8"/>',
  link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
  wait: '<path d="M7 4h10M7 20h10M8 4c0 4 8 4 8 8s-8 4-8 8M16 4c0 4-8 4-8 8"/>',
  tidy: '<path d="M12 3l1.6 4.6L18 9l-4.4 1.4L12 15l-1.6-4.6L6 9l4.4-1.4z"/><path d="M18.5 15l.7 2 2 .7-2 .7-.7 2-.7-2-2-.7 2-.7z"/>',
  shield: '<path d="M12 3l7 3v5c0 4.5-3 8-7 10-4-2-7-5.5-7-10V6z"/>'
};
function closeInboxAnalysis() {
  if (!analysisLayer) return;
  const layer = analysisLayer;
  analysisLayer = null;
  document.documentElement.classList.remove('sheet-open');
  const done = () => layer.remove();
  if (layer.animate && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    layer.animate([{opacity: 1}, {opacity: 0}], {duration: 180, easing: 'ease-in', fill: 'forwards'});
    setTimeout(done, 200);
  } else done();
}

async function openInboxAnalysis(origin) {
  closeInboxAnalysis();
  let ov;
  try { ov = await fetchJson('/api/overview', undefined, 'Unable to load the analysis.'); } catch (err) { setStatus('analysisStatus', err.message, true); return; }
  const c = ov.counts;
  const tile = (n, label, tone = '') => `<div class="ia-stat${tone}"><b>${n}</b><span>${label}</span></div>`;
  const section = (title, body, icon) => body ? `<section class="ia-sec"><h3>${icon ? `<svg viewBox="0 0 24 24" aria-hidden="true">${IA_ICONS[icon]}</svg>` : ''}${title}</h3>${body}</section>` : '';
  // one tidy, read-only line per note: its name (cut short when long) and, if any, why it is listed
  const noteLine = (n, side = '') => `<div class="ia-line"><span>${esc(n.label)}</span>${side ? `<small>${esc(side)}</small>` : ''}</div>`;
  const TOPICS_SHOWN = 6;
  const topics = ov.topics.slice(0, TOPICS_SHOWN);
  const moreTopics = ov.topics.length - topics.length;
  const maxTopic = Math.max(1, ...topics.map(t => t.count));
  const focus = section('Do these first', ov.focus.length ? `<ol class="ia-focus">${ov.focus.map(t => `<li class="ia-task"><span>${esc(t.text)}</span><small>${esc(t.when)}</small></li>`).join('')}</ol>` : '', 'focus');
  const waiting = section('Waiting on someone', ov.waiting.length ? `<div class="ia-list">${ov.waiting.map(w => `<div class="ia-plain"><span>${esc(w.title)}</span><small>${esc(w.detail)}</small></div>`).join('')}</div>` : '', 'wait');
  const topicList = section('Topics', topics.length ? `<div class="ia-topics">${topics.map(t => `<div class="ia-topic"><span>${esc(t.name)}</span><i style="--w:${(t.count / maxTopic).toFixed(3)}"></i><b>${t.count}</b></div>`).join('')}${moreTopics ? `<p class="ia-more">+${moreTopics} more topic${moreTopics > 1 ? 's' : ''}</p>` : ''}</div>` : '', 'topics');
  // each repeat says what the two notes share and what to do, then names the two notes
  const cap = text => text.charAt(0).toUpperCase() + text.slice(1);
  const related = section('Written more than once', ov.similar.length ? `<div class="ia-list">${ov.similar.map(p => `<div class="ia-repeat"><div class="ia-repeat-head"><b>${esc(cap(p.subject))}</b><small>${esc(p.advice)}</small></div><div class="ia-link"><span class="ia-rail" aria-hidden="true"></span><div class="ia-link-notes">${noteLine(p.a)}${noteLine(p.b)}</div></div></div>`).join('')}</div>` : '', 'link');
  const tidy = section('Tidy up', ov.cleanup.length ? `<div class="ia-list">${ov.cleanup.map(n => noteLine(n, n.why)).join('')}</div>` : '', 'tidy');
  const safety = section('Safety', ov.safety.length ? `<p class="ia-hint">Text in these notes reads like an instruction. It is treated as plain text and never followed.</p><div class="ia-list">${ov.safety.map(n => noteLine(n)).join('')}</div>` : '', 'shield');
  const layer = document.createElement('div');
  layer.className = 'ia-layer';
  layer.innerHTML = `
    <div class="ia-sheet" role="dialog" aria-modal="true" aria-labelledby="iaTitle">
      <header class="ia-head">
        <div><h2 id="iaTitle">Your inbox, at a glance</h2><p class="ia-kicker">${ov.organized_by ? `Organized by ${esc(ov.organized_by)}` : 'Not organized yet'}</p></div>
        <button type="button" class="ghost ia-close" aria-label="Close"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10M17 7L7 17"/></svg></button>
      </header>
      <div class="ia-body">
        <p class="ia-headline">${esc(ov.headline)}</p>
        <div class="ia-stats">${tile(c.notes, 'notes')}${tile(c.topics, 'topics')}${tile(c.open_tasks, 'open tasks')}${tile(c.overdue, 'overdue', c.overdue ? ' is-warn' : '')}</div>
        ${focus || waiting || topicList ? `<div class="ia-grid"><div class="ia-col">${focus}${waiting}</div><div class="ia-col">${topicList}</div></div>` : ''}
        ${related}${tidy}${safety}
        ${ov.organized_by === 'built-in rules' ? '<p class="ia-foot">With an AI key, organizing reads what notes mean, not just their words.</p>' : ''}
      </div>
    </div>`;
  document.body.append(layer);
  document.documentElement.classList.add('sheet-open');
  analysisLayer = layer;
  const sheet = layer.querySelector('.ia-sheet');
  // the header only gets a background (and a hairline) once the sheet has scrolled under it
  sheet.addEventListener('scroll', () => sheet.classList.toggle('is-scrolled', sheet.scrollTop > 2), {passive: true});
  layer.addEventListener('mousedown', e => { if (e.target === layer) closeInboxAnalysis(); });
  layer.querySelector('.ia-close').addEventListener('click', closeInboxAnalysis);
  if (origin && sheet.animate && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    const from = origin.getBoundingClientRect(), to = sheet.getBoundingClientRect();
    const dx = from.left + from.width / 2 - (to.left + to.width / 2), dy = from.top + from.height / 2 - (to.top + to.height / 2);
    layer.animate([{opacity: 0}, {opacity: 1}], {duration: 240, easing: 'ease-out'});
    sheet.animate([{transform: `translate(${dx}px, ${dy}px) scale(0.6)`, opacity: 0}, {transform: 'none', opacity: 1}], {duration: 420, easing: 'cubic-bezier(0.16, 1, 0.3, 1)'});
  }
  layer.querySelector('.ia-close').focus({preventScroll: true});
}
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && analysisLayer && !document.querySelector('.note-sheet, .pick-layer')) closeInboxAnalysis();
});

function wireContextualCaptureInput({
  inputEl,
  suggEl,
  titleEl = null,
  statusTargetId = 'noteStatus',
  buttonId = 'addNoteButton',
  defaultBtnLabel = 'Save note',
  onDone = null,
}) {
  if (!inputEl || !suggEl || inputEl.dataset.contextWired) return;
  inputEl.dataset.contextWired = '1';
  let analyzeTimer = null;
  let latestSeq = 0;

  const getComposed = () => (titleEl ? composeNoteText(titleEl.value, inputEl.value) : (inputEl.value || '').trim());
  const hideBanner = () => {
    suggEl.hidden = true;
    suggEl.innerHTML = '';
  };

  const applyRelation = async (parentId, textVal, {asCorrection = false, updateType = null, label = 'Updated ✓', msg = 'Updated note.'}) => {
    const item = await attachNoteRelation(parentId, textVal, {asCorrection, updateType});
    inputEl.value = '';
    if (titleEl) titleEl.value = '';
    delete inputEl.dataset.dismissedUpdateText;
    hideBanner();
    setStatus(statusTargetId, msg);
    if (buttonId) flashButton(buttonId, label, defaultBtnLabel);
    await loadNotes();
    await loadLatestAnalysis();
    if (typeof onDone === 'function') await onDone(item);
    afterCapture(item);
  };

  const triggerAnalyze = () => {
    clearTimeout(analyzeTimer);
    const val = getComposed();
    if (inputEl.dataset.dismissedUpdateText && inputEl.dataset.dismissedUpdateText !== val) {
      delete inputEl.dataset.dismissedUpdateText;
    }
    if (val.length < 5) {
      hideBanner();
      return;
    }
    analyzeTimer = setTimeout(async () => {
      const seq = ++latestSeq;
      try {
        const res = await fetchJson('/api/capture/analyze', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({text: val, use_llm: false, is_typing: true})
        });
        if (!res || seq !== latestSeq || getComposed() !== val) return;
        const cat = res.assessment_category || res.decision || 'NEW_INFORMATION';

        if (res.is_invalid_date) {
          suggEl.hidden = false;
          suggEl.innerHTML = `
            <div class="context-banner date-warning">
              <span>⚠️ ${esc(res.date_error_message || res.warning)}</span>
            </div>
          `;
          return;
        }

        const dismissBtnHtml = '<button type="button" class="btn ghost sm js-ctx-dismiss">Save as new</button>';
        const titleHtml = `<strong>${esc(res.suggested_parent_title || 'Existing note')}</strong>`;
        const extraHtml = res.explanation ? `<span class="muted"> — ${esc(res.explanation)}</span>` : '';

        if ((cat === 'EXISTING_INFORMATION_UPDATE' || cat === 'EXISTING_NOTE_UPDATE' || res.decision === 'EXISTING_NOTE_UPDATE') && res.suggested_parent_id) {
          suggEl.hidden = false;
          suggEl.innerHTML = `
            <div class="context-banner update-suggestion">
              <div class="context-msg">
                <span class="context-badge">Update Suggestion</span>
                <span>Does this update: ${titleHtml}?${extraHtml}</span>
              </div>
              <div class="context-actions">
                <button type="button" class="btn primary sm js-ctx-attach">Add as update</button>
                ${dismissBtnHtml}
              </div>
            </div>
          `;
        } else if (cat === 'EXISTING_INFORMATION_CORRECTION' && res.suggested_parent_id) {
          suggEl.hidden = false;
          suggEl.innerHTML = `
            <div class="context-banner correction-suggestion">
              <div class="context-msg">
                <span class="context-badge">Correction</span>
                <span>Record correction on ${titleHtml}?${extraHtml}</span>
              </div>
              <div class="context-actions">
                <button type="button" class="btn primary sm js-ctx-correct">Record correction</button>
                ${dismissBtnHtml}
              </div>
            </div>
          `;
        } else if (cat === 'CONFLICTING_INFORMATION' && res.suggested_parent_id) {
          suggEl.hidden = false;
          suggEl.innerHTML = `
            <div class="context-banner conflict-suggestion">
              <div class="context-msg">
                <span class="context-badge">Conflict Detected</span>
                <span>Differs from ${titleHtml}${extraHtml}</span>
              </div>
              <div class="context-actions">
                <button type="button" class="btn primary sm js-ctx-correct">Record correction</button>
                <button type="button" class="btn secondary sm js-ctx-attach">Add as update</button>
                ${dismissBtnHtml}
              </div>
            </div>
          `;
        } else if ((cat === 'AMBIGUOUS_INTENT' || res.decision === 'AMBIGUOUS_INTENT') && Array.isArray(res.candidate_items) && res.candidate_items.length > 1) {
          const candBtns = res.candidate_items.slice(0, 3).map(c =>
            `<button type="button" class="btn secondary sm js-ctx-cand" data-cid="${c.id}">↳ ${esc(c.title || c.snippet || ('Item ' + c.id))}</button>`
          ).join('');
          suggEl.hidden = false;
          suggEl.innerHTML = `
            <div class="context-banner update-suggestion">
              <div class="context-msg">
                <span class="context-badge">Multiple Matches</span>
                <span>Choose which note receives this update:</span>
              </div>
              <div class="context-actions">
                ${candBtns}
                ${dismissBtnHtml}
              </div>
            </div>
          `;
        } else if (['EXACT_DUPLICATE', 'NEAR_DUPLICATE', 'SEMANTIC_DUPLICATE'].includes(cat) && res.suggested_parent_id) {
          const dupTitle = cat === 'EXACT_DUPLICATE' ? 'Exact Duplicate' : (cat === 'SEMANTIC_DUPLICATE' ? 'Same Meaning' : 'Near Duplicate');
          suggEl.hidden = false;
          suggEl.innerHTML = `
            <div class="context-banner duplicate-warning">
              <div class="context-msg">
                <span class="context-badge">${dupTitle}</span>
                <span>Matches ${titleHtml}${extraHtml}</span>
              </div>
              <div class="context-actions">
                <button type="button" class="btn secondary sm js-ctx-open" data-cid="${res.suggested_parent_id}">Open existing</button>
                <button type="button" class="btn ghost sm js-ctx-hide">Dismiss</button>
              </div>
            </div>
          `;
        } else if (cat === 'POSSIBLE_TASK_DUPLICATE') {
          suggEl.hidden = false;
          suggEl.innerHTML = `
            <div class="context-banner duplicate-warning">
              <div class="context-msg">
                <span class="context-badge">Similar Open Task</span>
                <span>${esc(res.explanation || 'A matching open task already exists in Tasks.')}</span>
              </div>
              <div class="context-actions">
                <button type="button" class="btn secondary sm js-ctx-tasks">View tasks</button>
                <button type="button" class="btn ghost sm js-ctx-hide">Dismiss</button>
              </div>
            </div>
          `;
        } else {
          hideBanner();
          return;
        }

        const btnAttach = suggEl.querySelector('.js-ctx-attach');
        if (btnAttach && res.suggested_parent_id) {
          btnAttach.onclick = async () => {
            btnAttach.disabled = true;
            btnAttach.textContent = 'Appending…';
            try {
              await applyRelation(res.suggested_parent_id, val, {
                asCorrection: false,
                updateType: res.suggested_update_type || (cat === 'CONFLICTING_INFORMATION' ? 'status_update' : null),
                label: 'Updated ✓',
                msg: `Appended update to "${res.suggested_parent_title || 'existing note'}".`,
              });
            } catch (_) {
              btnAttach.disabled = false;
              btnAttach.textContent = 'Add as update';
              setStatus(statusTargetId, 'Failed to append update.', true);
            }
          };
        }

        const btnCorrect = suggEl.querySelector('.js-ctx-correct');
        if (btnCorrect && res.suggested_parent_id) {
          btnCorrect.onclick = async () => {
            btnCorrect.disabled = true;
            btnCorrect.textContent = 'Saving…';
            try {
              await applyRelation(res.suggested_parent_id, val, {
                asCorrection: true,
                updateType: cat === 'CONFLICTING_INFORMATION' ? 'conflict_resolution' : 'correction',
                label: 'Corrected ✓',
                msg: `Recorded correction on "${res.suggested_parent_title || 'existing note'}". Original note preserved.`,
              });
            } catch (_) {
              btnCorrect.disabled = false;
              btnCorrect.textContent = 'Record correction';
              setStatus(statusTargetId, 'Failed to record correction.', true);
            }
          };
        }

        suggEl.querySelectorAll('.js-ctx-cand').forEach(btn => {
          btn.onclick = async () => {
            const cid = Number(btn.dataset.cid);
            btn.disabled = true;
            try {
              await applyRelation(cid, val, {
                asCorrection: false,
                updateType: res.suggested_update_type || 'update',
                label: 'Updated ✓',
                msg: 'Appended contextual update to selected note.',
              });
            } catch (_) {
              btn.disabled = false;
              setStatus(statusTargetId, 'Failed to append update.', true);
            }
          };
        });

        const btnOpen = suggEl.querySelector('.js-ctx-open');
        if (btnOpen) {
          btnOpen.onclick = () => {
            const cid = Number(btnOpen.dataset.cid);
            hideBanner();
            location.hash = '#library';
            setTimeout(() => { if (typeof selectItem === 'function') selectItem(cid); }, 100);
          };
        }

        const btnTasks = suggEl.querySelector('.js-ctx-tasks');
        if (btnTasks) {
          btnTasks.onclick = () => {
            hideBanner();
            location.hash = '#tasks';
          };
        }

        const btnDismiss = suggEl.querySelector('.js-ctx-dismiss');
        if (btnDismiss) {
          btnDismiss.onclick = () => {
            inputEl.dataset.dismissedUpdateText = val;
            hideBanner();
          };
        }

        const btnHide = suggEl.querySelector('.js-ctx-hide');
        if (btnHide) {
          btnHide.onclick = () => hideBanner();
        }
      } catch (_) {
        // Non-blocking background check
      }
    }, 350);
  };

  inputEl.addEventListener('input', triggerAnalyze);
  if (titleEl) titleEl.addEventListener('input', triggerAnalyze);
}

// Intelligent Capture real-time suggestion and date validation listener
function wireIntelligentCapture() {
  wireContextualCaptureInput({
    inputEl: document.getElementById('noteText'),
    titleEl: document.getElementById('noteTitle'),
    suggEl: document.getElementById('captureContextSuggestion'),
    statusTargetId: 'noteStatus',
    buttonId: 'addNoteButton',
    defaultBtnLabel: 'Save note',
  });
  wireContextualCaptureInput({
    inputEl: document.getElementById('homeCaptureText'),
    suggEl: document.getElementById('homeContextSuggestion'),
    statusTargetId: 'homeStatus',
    buttonId: 'homeCaptureButton',
    defaultBtnLabel: 'Save',
    onDone: async () => {
      if (typeof loadHomeDashboard === 'function') await loadHomeDashboard({force: true});
    },
  });
}

function wireSavedPlaces() {
  const form = document.getElementById('savedPlaceForm');
  const list = document.getElementById('savedPlacesList');
  if (!form || !list || form.dataset.wired) return;
  form.dataset.wired = 'true';
  const render = async () => {
    try {
      const response = await fetch('/api/saved-places');
      const places = response.ok ? (await response.json()).saved_places : [];
      list.replaceChildren();
      if (!places.length) { list.textContent = 'No saved places yet.'; return; }
      places.slice(0, 3).forEach(place => {
        const row = document.createElement('div'); row.className = 'saved-place-row';
        const text = document.createElement('div');
        const title = document.createElement('strong'); title.textContent = place.project;
        const next = document.createElement('span'); next.textContent = place.next_action || place.current_objective || 'No next action saved.';
        const remove = document.createElement('button'); remove.type = 'button'; remove.className = 'ghost'; remove.textContent = 'Remove';
        remove.onclick = async () => { await fetch(`/api/saved-places/${encodeURIComponent(place.id)}`, {method: 'DELETE'}); render(); };
        text.append(title, next); row.append(text, remove); list.append(row);
      });
    } catch (_) { list.textContent = 'Could not load saved places.'; }
  };
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const project = document.getElementById('savedPlaceProject').value.trim();
    const next_action = document.getElementById('savedPlaceNext').value.trim() || null;
    const response = await fetch('/api/saved-places', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({project, next_action})});
    if (response.ok) { form.reset(); render(); }
  });
  render();
}
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', () => { wireIntelligentCapture(); wireSavedPlaces(); });
} else {
  wireIntelligentCapture(); wireSavedPlaces();
}
window.addEventListener('hashchange', () => setTimeout(() => { wireIntelligentCapture(); wireSavedPlaces(); }, 100));



// ---- One set of tasks, many screens (Overview, Tasks, Organize, Calendar, other tabs) ----
// Any change to a task, a proposal, a focus session or an analysis announces itself. Other screens and other
// tabs hear it and re-read; a screen that is not on show re-reads when it is opened.
(function wireTaskSync() {
  const KEY = 'lifeInboxTasksSync';
  let timer = 0;
  function announce() {
    document.dispatchEvent(new CustomEvent('tasks:changed', {detail: {source: 'app'}}));
    try { localStorage.setItem(KEY, String(Date.now())); } catch { /* other tabs refresh when they next look */ }
  }
  const nativeFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    const request = nativeFetch(input, init);
    try {
      const url = String((input && input.url) || input);
      const method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
      if (method !== 'GET' && /\/api\/(tasks|proposals|analyze|focus)(\/|\?|$)/.test(url)) request.then(r => { if (r.ok) announce(); }, () => {});
    } catch { /* never get in the way of a request */ }
    return request;
  };
  function refreshVisible() {
    clearTimeout(timer);
    timer = setTimeout(() => {
      if (document.hidden) return;
      const view = location.hash;
      if (view === '#overview') loadHomeDashboard({force: true});
      else if (view === '#tasks') loadTasks({quiet: true});
      else refreshTaskCounts();
    }, 350);
  }
  // another tab, or the Calendar, changed something
  window.addEventListener('storage', e => { if (e.key === KEY) refreshVisible(); });
  document.addEventListener('tasks:changed', e => { if (e.detail && e.detail.source && e.detail.source !== 'app') refreshVisible(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshVisible(); });
})();
