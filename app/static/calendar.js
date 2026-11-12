/* Calendar: the Tasks you already have, laid out on a calendar.
 *
 * There is no second copy of anything. Every read comes from GET /api/tasks/calendar (the owner's own
 * task rows for the days on screen) and every change goes to the same task endpoints the Tasks page uses
 * (POST/PATCH/DELETE /api/tasks, /complete, /reopen). The Tasks page and the Calendar stay in step by
 * announcing changes ("tasks:changed") and by re-reading when they come back on screen.
 */
(function lifeInboxCalendar() {
  'use strict';
  const view = document.getElementById('view-calendar');
  if (!view) return;

  // ---------- small helpers ----------
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v == null ? '' : v).replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const pad = (n) => String(n).padStart(2, '0');
  const DAY_MS = 86400000;
  const iso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const parseIso = (s) => { const [y, m, d] = String(s).slice(0, 10).split('-').map(Number); return new Date(y, m - 1, d); };
  const addDays = (d, n) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);  // calendar days, so DST never shifts a date
  const diffDays = (a, b) => Math.round((Date.UTC(b.getFullYear(), b.getMonth(), b.getDate()) - Date.UTC(a.getFullYear(), a.getMonth(), a.getDate())) / DAY_MS);
  const todayIso = () => iso(new Date());
  const toMin = (hhmm) => { const [h, m] = hhmm.split(':').map(Number); return h * 60 + m; };
  const fromMin = (m) => { const c = Math.max(0, Math.min(1439, Math.round(m))); return `${pad(Math.floor(c / 60))}:${pad(c % 60)}`; };
  const fmtTime = (hhmm) => new Date(2000, 0, 1, ...hhmm.split(':').map(Number)).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
  const fmtDay = (d, opts) => d.toLocaleDateString(undefined, opts);
  const zf = () => { const z = parseFloat(getComputedStyle(document.documentElement).zoom); return z > 0 ? z : 1; };
  const reduceMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const isNarrow = () => window.matchMedia('(max-width: 720px)').matches;
  const store = {
    get(k, d) { try { const v = localStorage.getItem('lifeInboxCal.' + k); return v === null ? d : v; } catch { return d; } },
    set(k, v) { try { localStorage.setItem('lifeInboxCal.' + k, String(v)); } catch { /* remembering is a nicety */ } },
  };

  // The app styles every plain <button> as a violet primary button unless it carries one of a few
  // class names. "subtab" has no look of its own, so it is the neutral marker the Calendar's own
  // button styles then build on.
  const markButtons = (root) => root.querySelectorAll('button:not(.subtab)').forEach((b) => b.classList.add('subtab'));

  const PRIORITIES = ['High', 'Medium', 'Low'];
  const VIEWS = ['month', 'week', 'day', 'agenda'];
  const HOUR_PX = 56, SNAP = 15, AGENDA_STEP = 30;
  const REMINDERS = [
    {value: '', label: 'No reminder'},
    {value: '0', label: 'At the time'},
    {value: '10', label: '10 minutes before'},
    {value: '60', label: '1 hour before'},
    {value: '1440', label: '1 day before'},
  ];

  // ---------- state ----------
  const state = {
    mode: store.get('mode', 'calendar') === 'tasks' ? 'tasks' : 'calendar',
    view: VIEWS.includes(store.get('view', 'month')) ? store.get('view', 'month') : 'month',
    anchor: new Date(),
    mini: new Date(),
    weekStart: store.get('weekStart', '0') === '1' ? 1 : 0,
    agendaDays: AGENDA_STEP,
    tasks: [],
    categories: [],
    loaded: false,
    loading: false,
    error: '',
    selectedDay: null,
    sideOpen: store.get('side', 'open') !== 'closed',
    filters: {pending: true, completed: true, overdueOnly: false, priorities: new Set(PRIORITIES), hiddenCategories: new Set()},
  };
  state.anchor = new Date(state.anchor.getFullYear(), state.anchor.getMonth(), state.anchor.getDate());
  state.mini = new Date(state.anchor.getFullYear(), state.anchor.getMonth(), 1);

  const startOfWeek = (d) => addDays(d, -((d.getDay() - state.weekStart + 7) % 7));
  const isActive = () => !view.hidden;

  // ---------- data ----------
  let inflight = null, loadToken = 0, pending = 0, mutationSeq = 0, lastOwnChange = 0, allTasksCache = null;

  function rangeFor() {
    const a = state.anchor;
    if (state.view === 'month') {
      const first = new Date(a.getFullYear(), a.getMonth(), 1);
      const last = new Date(a.getFullYear(), a.getMonth() + 1, 0);
      return {start: startOfWeek(first), end: addDays(startOfWeek(last), 6)};
    }
    if (state.view === 'week') { const s = startOfWeek(a); return {start: s, end: addDays(s, 6)}; }
    if (state.view === 'day') return {start: a, end: a};
    return {start: a, end: addDays(a, state.agendaDays - 1)};
  }

  // Asking twice for the same days shares one request; an answer older than the last change is thrown away.
  function load() {
    const listMode = state.mode === 'tasks';
    const {start, end} = rangeFor();
    const key = listMode ? 'list' : `${iso(start)}|${iso(end)}`;
    if (inflight && inflight.key === key) return inflight.promise;
    const token = ++loadToken;
    const seq = mutationSeq;
    state.loading = true;
    const url = listMode ? '/api/tasks?status=all' : `/api/tasks/calendar?start=${iso(start)}&end=${iso(end)}`;
    const promise = fetchJson(url, undefined, listMode ? 'Could not load your tasks.' : 'Could not load your calendar.')
      .then((raw) => {
        const data = listMode ? {tasks: raw.filter((t) => t.status !== 'dismissed'), categories: [...new Set(raw.map((t) => t.category).filter(Boolean))].sort()} : raw;
        if (token !== loadToken) return;
        if (pending > 0 || seq !== mutationSeq) { setTimeout(load, 60); return; }  // something changed meanwhile: ask again
        state.tasks = data.tasks || [];
        state.categories = data.categories || [];
        state.error = '';
        state.loaded = true;
        miniHeat = {key: '', counts: {}};   // the mini calendar's colours are re-read with every load
      })
      .catch((err) => { if (token === loadToken) state.error = (err && err.message) || 'Could not load your calendar.'; })
      .finally(() => {
        if (inflight && inflight.token === token) inflight = null;
        if (token === loadToken) { state.loading = false; render(); }
      });
    inflight = {key, token, promise};
    return promise;
  }

  function announceChange() {
    lastOwnChange = Date.now();
    allTasksCache = null;
    miniHeat = {key: '', counts: {}};
    document.dispatchEvent(new CustomEvent('tasks:changed', {detail: {source: 'calendar'}}));
    try { localStorage.setItem('lifeInboxTasksSync', String(Date.now())); } catch { /* other tabs refresh when they next look */ }
  }

  function api(path, method, body) {
    return fetchJson(path, {method, headers: body ? {'Content-Type': 'application/json'} : undefined, body: body ? JSON.stringify(body) : undefined}, 'Could not save that change.');
  }

  function showError(message) {
    const b = $('calBanner');
    b.innerHTML = `<span>${esc(message)}</span><button type="button" class="cal-link" id="calBannerClose">Dismiss</button>`;
    markButtons(b);
    b.hidden = false;
    $('calBannerClose').onclick = () => { b.hidden = true; };
    clearTimeout(showError.t);
    showError.t = setTimeout(() => { if (!state.error) b.hidden = true; }, 6000);
  }
  function toast(message) { if (window.lifeInboxToast) window.lifeInboxToast(message, 'success'); else live(message); }
  function live(message) { $('calLive').textContent = ''; setTimeout(() => { $('calLive').textContent = message; }, 20); }

  // Change one task: show it at once, save, and put it back (with a message) if the save fails.
  async function updateTask(task, patch, okMessage) {
    const before = {...task};
    pending++; mutationSeq++;
    Object.assign(task, patch);
    render();
    try {
      const saved = await api(`/api/tasks/${task.id}`, 'PATCH', patch);
      Object.assign(task, saved);
      if (okMessage) live(okMessage);
      announceChange();
    } catch (err) {
      Object.assign(task, before);
      showError(err.message || 'Could not save that change.');
    } finally {
      pending--;
      render();
    }
  }

  async function setDone(task, done) {
    const before = task.status;
    pending++; mutationSeq++;
    task.status = done ? 'completed' : 'open';
    render();
    try {
      const saved = await api(`/api/tasks/${task.id}/${done ? 'complete' : 'reopen'}`, 'POST');
      Object.assign(task, saved);
      live(done ? `Completed: ${task.text}` : `Reopened: ${task.text}`);
      announceChange();
    } catch (err) {
      task.status = before;
      showError(err.message || 'Could not update that task.');
    } finally {
      pending--;
      render();
    }
  }

  async function createTask(body) {
    pending++; mutationSeq++;
    try {
      const saved = await api('/api/tasks', 'POST', body);
      announceChange();
      state.tasks.push(saved);
      return saved;
    } finally { pending--; }
  }

  async function deleteTask(task) {
    pending++; mutationSeq++;
    const index = state.tasks.indexOf(task);
    if (index >= 0) state.tasks.splice(index, 1);
    render();
    try {
      await api(`/api/tasks/${task.id}`, 'DELETE');
      announceChange();
      toast('Task deleted.');
    } catch (err) {
      if (index >= 0) state.tasks.splice(index, 0, task);
      showError(err.message || 'Could not delete that task.');
    } finally { pending--; render(); }
  }

  // ---------- task facts ----------
  const endDay = (t) => t.due_end_on || t.due_on;
  const isTimed = (t) => Boolean(t.start_time);
  const isMulti = (t) => Boolean(t.due_end_on) && t.due_end_on !== t.due_on;
  const isDone = (t) => t.status === 'completed';
  const isLate = (t) => t.status === 'open' && endDay(t) < todayIso();
  const prioClass = (t) => 'p-' + String(t.priority || 'Medium').toLowerCase();
  function categoryHue(name) { let h = 0; for (const c of name) h = (h * 31 + c.charCodeAt(0)) % 360; return h; }

  function visible(t) {
    const f = state.filters;
    if (t.status === 'dismissed') return false;
    if (isDone(t) ? !f.completed : !f.pending) return false;
    if (f.overdueOnly && !isLate(t)) return false;
    if (!f.priorities.has(t.priority)) return false;
    if (f.hiddenCategories.has(t.category || '')) return false;
    return true;
  }

  function whenText(t) {
    const day = parseIso(t.due_on);
    const dateText = fmtDay(day, {weekday: 'long', day: 'numeric', month: 'long'});
    let text = dateText;
    if (isMulti(t)) text = `${fmtDay(day, {weekday: 'short', day: 'numeric', month: 'short'})} – ${fmtDay(parseIso(t.due_end_on), {weekday: 'short', day: 'numeric', month: 'short'})}`;
    if (isTimed(t)) text += isMulti(t) ? ` · from ${fmtTime(t.start_time)}${t.end_time ? ` to ${fmtTime(t.end_time)}` : ''}` : `, ${fmtTime(t.start_time)}${t.end_time ? ' – ' + fmtTime(t.end_time) : ''}`;
    return text;
  }
  function ariaLabelFor(t) {
    const bits = [t.text, whenText(t), `${t.priority} priority`, isDone(t) ? 'completed' : (isLate(t) ? 'overdue' : 'open')];
    if (t.category) bits.push(`category ${t.category}`);
    return bits.join(', ');
  }
  const byTime = (a, b) => (isTimed(a) - isTimed(b)) || String(a.start_time || '').localeCompare(String(b.start_time || '')) || a.id - b.id;

  // ---------- reminders (they ride on the task's existing reminder_at, which the app already fires) ----------
  const localIso = (d) => `${iso(d)}T${pad(d.getHours())}:${pad(d.getMinutes())}:00`;
  const reminderDate = (v) => (/^\d{4}-\d{2}-\d{2}$/.test(v) ? new Date(...v.split('-').map((x, i) => (i === 1 ? Number(x) - 1 : Number(x))), 9, 0) : new Date(v));
  function baseMoment(dueOn, startTime) {
    const d = parseIso(dueOn);
    const [h, m] = (startTime || '09:00').split(':').map(Number);
    return new Date(d.getFullYear(), d.getMonth(), d.getDate(), h, m);
  }
  function reminderFor(dueOn, startTime, minutesBefore) {
    if (minutesBefore === '' || minutesBefore == null || !dueOn) return null;
    return localIso(new Date(baseMoment(dueOn, startTime).getTime() - Number(minutesBefore) * 60000));
  }
  function reminderOffset(t) {
    if (!t.reminder_at || !t.due_on) return '';
    const diff = Math.round((baseMoment(t.due_on, t.start_time) - reminderDate(t.reminder_at)) / 60000);
    return REMINDERS.some((r) => r.value !== '' && Number(r.value) === diff) ? String(diff) : 'custom';
  }
  // When a task moves, its reminder keeps the same distance from it.
  function movedReminder(t, dueOn, startTime) {
    if (!t.reminder_at || !t.due_on) return {};
    const offset = baseMoment(t.due_on, t.start_time) - reminderDate(t.reminder_at);
    return {reminder_at: localIso(new Date(baseMoment(dueOn, startTime).getTime() - offset))};
  }

  // ---------- header, sidebar ----------
  function titleText() {
    if (state.mode === 'tasks') return 'Tasks';
    const {start, end} = rangeFor();
    if (state.view === 'month') return fmtDay(state.anchor, {month: 'long', year: 'numeric'});
    if (state.view === 'day') return fmtDay(state.anchor, {day: 'numeric', month: 'long', year: 'numeric'});
    const sameYear = start.getFullYear() === end.getFullYear();
    const a = fmtDay(start, {day: 'numeric', month: 'short', ...(sameYear ? {} : {year: 'numeric'})});
    return `${a} – ${fmtDay(end, {day: 'numeric', month: 'short', year: 'numeric'})}`;
  }

  function renderHeader() {
    $('calTitle').textContent = titleText();
    view.querySelectorAll('#calViews button').forEach((b) => { b.setAttribute('aria-pressed', String(b.dataset.calView === state.view)); });
    $('calViewSelect').value = state.view;
    view.classList.toggle('side-closed', !state.sideOpen);
    view.classList.toggle('mode-tasks', state.mode === 'tasks');
    view.querySelectorAll('#calMode button').forEach((b) => { b.setAttribute('aria-pressed', String(b.dataset.calMode === state.mode)); });
    const t = $('calSideToggle');
    t.setAttribute('aria-expanded', String(state.sideOpen));
    t.setAttribute('aria-label', state.sideOpen ? 'Hide sidebar' : 'Show sidebar');
  }

  // ---------- mini calendar heat: more tasks on a day, deeper green ----------
  let miniHeat = {key: '', counts: {}}, miniFetch = '';
  const heatLevel = (n) => (n >= 4 ? 4 : n);
  function ensureMiniHeat(gridStart, rows) {
    const start = iso(gridStart), end = iso(addDays(gridStart, rows * 7 - 1)), key = `${start}|${end}`;
    if (miniHeat.key === key || miniFetch === key) return;
    miniFetch = key;
    fetchJson(`/api/tasks/calendar?start=${start}&end=${end}`, undefined, '')
      .then((data) => {
        const counts = {};
        for (const t of data.tasks || []) {
          if (t.status === 'dismissed') continue;
          for (let d = parseIso(t.due_on < start ? start : t.due_on), last = parseIso(endDay(t) > end ? end : endDay(t)); d <= last; d = addDays(d, 1)) counts[iso(d)] = (counts[iso(d)] || 0) + 1;
        }
        miniHeat = {key, counts};
      })
      .catch(() => { miniHeat = {key, counts: {}}; })
      .finally(() => { miniFetch = ''; if (isActive()) renderMini(); });
  }

  function renderMini() {
    const first = new Date(state.mini.getFullYear(), state.mini.getMonth(), 1);
    const gridStart = startOfWeek(first);
    const names = Array.from({length: 7}, (_, i) => fmtDay(addDays(gridStart, i), {weekday: 'narrow'}));
    const rows = Math.ceil((diffDays(gridStart, new Date(first.getFullYear(), first.getMonth() + 1, 0)) + 1) / 7);
    const today = todayIso(), sel = iso(state.anchor);
    ensureMiniHeat(gridStart, rows);
    const heat = miniHeat.key === `${iso(gridStart)}|${iso(addDays(gridStart, rows * 7 - 1))}` ? miniHeat.counts : {};
    let html = `<div class="cal-mini-head"><span id="calMiniTitle" aria-live="polite">${esc(fmtDay(first, {month: 'long', year: 'numeric'}))}</span>
      <span><button type="button" class="cal-iconbtn sm" data-mini="-1" aria-label="Previous month"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14.5 6l-6 6 6 6"/></svg></button>
      <button type="button" class="cal-iconbtn sm" data-mini="1" aria-label="Next month"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9.5 6l6 6-6 6"/></svg></button></span></div>
      <div class="cal-mini-grid" role="grid" aria-labelledby="calMiniTitle"><div class="cal-mini-row" role="row">${names.map((n) => `<span role="columnheader">${esc(n)}</span>`).join('')}</div>`;
    for (let r = 0; r < rows; r++) {
      html += '<div class="cal-mini-row" role="row">';
      for (let c = 0; c < 7; c++) {
        const d = addDays(gridStart, r * 7 + c), key = iso(d);
        const count = heat[key] || 0;
        const cls = ['cal-mini-day', d.getMonth() !== first.getMonth() ? 'off' : '', key === today ? 'today' : '', key === sel ? 'sel' : '', count ? `h${heatLevel(count)}` : ''].join(' ');
        html += `<button type="button" role="gridcell" class="${cls}" data-date="${key}" title="${count ? `${count} task${count === 1 ? '' : 's'}` : 'No tasks'}" aria-label="${esc(fmtDay(d, {weekday: 'long', day: 'numeric', month: 'long', year: 'numeric'}))}${count ? `, ${count} task${count === 1 ? '' : 's'}` : ''}"${key === sel ? ' aria-selected="true"' : ''}>${d.getDate()}</button>`;
      }
      html += '</div>';
    }
    html += '</div><div class="cal-mini-legend" aria-hidden="true"><span>Fewer</span><i class="h1"></i><i class="h2"></i><i class="h3"></i><i class="h4"></i><span>More</span></div>';
    $('calMini').innerHTML = html;
    markButtons($('calMini'));   // this runs on its own after the heat arrives, so it marks its buttons itself
  }

  function renderCategories() {
    const box = $('calCatsBox');
    const names = state.categories.slice();
    const hasUncategorised = state.tasks.some((t) => !t.category);
    box.hidden = !names.length;
    if (!names.length) return;
    let html = '';
    for (const name of names) {
      html += `<label class="cal-check"><input type="checkbox" data-cat="${esc(name)}"${state.filters.hiddenCategories.has(name) ? '' : ' checked'} /><i class="cal-box" style="--c:hsl(${categoryHue(name)} 70% 62%)"></i><span>${esc(name)}</span></label>`;
    }
    if (hasUncategorised) html += `<label class="cal-check"><input type="checkbox" data-cat="" ${state.filters.hiddenCategories.has('') ? '' : 'checked'} /><i class="cal-box" style="--c:var(--muted)"></i><span>No category</span></label>`;
    $('calCats').innerHTML = html;
  }

  // ---------- chips ----------
  function chipHtml(t, extra) {
    const cls = ['cal-chip', prioClass(t), isTimed(t) && !isMulti(t) ? 'timed' : 'allday', isDone(t) ? 'is-done' : '', isLate(t) ? 'is-late' : '', extra && extra.cls || ''].join(' ');
    const time = isTimed(t) ? `<span class="cal-chip-time">${esc(fmtTime(t.start_time))}</span>` : '';
    return `<button type="button" class="${cls}" draggable="true" data-task="${t.id}" aria-label="${esc(ariaLabelFor(t))}" title="${esc(t.text)}"${extra && extra.style ? ` style="${extra.style}"` : ''}>${extra && extra.openL ? '<i class="cal-cont l" aria-hidden="true"></i>' : ''}<span class="cal-chip-dot" aria-hidden="true"></span>${time}<span class="cal-chip-text">${esc(t.text)}</span>${extra && extra.openR ? '<i class="cal-cont r" aria-hidden="true"></i>' : ''}</button>`;
  }

  // Lay tasks out on n day-columns starting at `first`: each task is a bar over the days it covers, in the
  // first free row, so a multi-day task keeps one row all the way across.
  function layoutBars(tasks, first, cols, maxRows) {
    const firstIso = iso(first), lastIso = iso(addDays(first, cols - 1));
    const segs = tasks.filter((t) => t.due_on <= lastIso && endDay(t) >= firstIso).map((t) => ({
      t,
      s: t.due_on < firstIso ? 0 : diffDays(first, parseIso(t.due_on)),
      e: endDay(t) > lastIso ? cols - 1 : diffDays(first, parseIso(endDay(t))),
      openL: t.due_on < firstIso,
      openR: endDay(t) > lastIso,
    }));
    segs.sort((a, b) => ((b.e - b.s) - (a.e - a.s)) || byTime(a.t, b.t));
    const rows = [];
    for (const seg of segs) {
      let r = 0;
      for (;; r++) {
        rows[r] = rows[r] || Array(cols).fill(false);
        if (rows[r].slice(seg.s, seg.e + 1).every((v) => !v)) break;
      }
      for (let i = seg.s; i <= seg.e; i++) rows[r][i] = true;
      seg.row = r;
    }
    const hidden = Array(cols).fill(0);
    let shown = segs;
    let limit = rows.length;
    if (maxRows && rows.length > maxRows) {
      limit = maxRows - 1;
      shown = [];
      for (const seg of segs) {
        if (seg.row >= limit) for (let i = seg.s; i <= seg.e; i++) hidden[i]++;
        else shown.push(seg);
      }
    }
    return {shown, hidden, rowCount: Math.max(limit, 0)};
  }

  function barsHtml(layout, first, cols, moreRow) {
    let html = '';
    for (const seg of layout.shown) {
      html += chipHtml(seg.t, {style: `grid-column:${seg.s + 1}/${seg.e + 2};grid-row:${seg.row + 1}`, openL: seg.openL, openR: seg.openR, cls: seg.e > seg.s ? 'span' : ''});
    }
    layout.hidden.forEach((n, i) => {
      if (n > 0) html += `<button type="button" class="cal-more" data-more="${iso(addDays(first, i))}" style="grid-column:${i + 1};grid-row:${moreRow}" aria-label="${n} more, show all tasks on ${esc(fmtDay(addDays(first, i), {weekday: 'long', day: 'numeric', month: 'long'}))}">+${n} more</button>`;
    });
    return html;
  }

  // ---------- month ----------
  function monthMaxRows(weeks) {
    const body = $('calStage');
    const h = body.clientHeight;
    if (!h) return 3;
    const cell = (h - 30) / weeks;
    return Math.max(2, Math.floor((cell - 32) / 25));
  }

  function renderMonth() {
    const {start, end} = rangeFor();
    const weeks = (diffDays(start, end) + 1) / 7;
    const tasks = state.tasks.filter(visible);
    const today = todayIso(), month = state.anchor.getMonth();
    const compact = isNarrow();
    const maxRows = compact ? 0 : monthMaxRows(weeks);
    let html = `<div class="cal-month${state.loaded ? '' : ' is-loading'}" style="--weeks:${weeks}"><div class="cal-dow" aria-hidden="true">`;
    for (let i = 0; i < 7; i++) html += `<span>${esc(fmtDay(addDays(start, i), {weekday: compact ? 'narrow' : 'short'}))}</span>`;
    html += '</div><div class="cal-weeks" role="grid" aria-label="Month of tasks">';
    for (let w = 0; w < weeks; w++) {
      const ws = addDays(start, w * 7);
      html += `<div class="cal-week" role="row" data-start="${iso(ws)}">`;
      for (let c = 0; c < 7; c++) {
        const d = addDays(ws, c), key = iso(d);
        const cls = ['cal-day', d.getMonth() !== month ? 'off' : '', key === today ? 'today' : '', key === state.selectedDay ? 'sel' : '', key < today ? 'past' : ''].join(' ');
        const label = d.getDate() === 1 ? fmtDay(d, {day: 'numeric', month: 'short'}) : String(d.getDate());
        const count = tasks.filter((t) => t.due_on <= key && endDay(t) >= key).length;
        html += `<div class="${cls}" role="gridcell" data-date="${key}"><button type="button" class="cal-date" data-date="${key}" tabindex="${key === iso(state.anchor) ? 0 : -1}" aria-label="${esc(fmtDay(d, {weekday: 'long', day: 'numeric', month: 'long', year: 'numeric'}))}${count ? `, ${count} task${count === 1 ? '' : 's'}` : ''}">${esc(label)}</button>`;
        if (compact && count) {
          const dots = tasks.filter((t) => t.due_on <= key && endDay(t) >= key).slice(0, 4).map((t) => `<i class="cal-dot ${prioClass(t)}${isDone(t) ? ' is-done' : ''}"></i>`).join('');
          html += `<span class="cal-dots" aria-hidden="true">${dots}</span>`;
        }
        html += '</div>';
      }
      if (!compact) {
        const layout = layoutBars(tasks, ws, 7, maxRows);
        html += `<div class="cal-lanes" style="grid-template-rows:repeat(${Math.max(maxRows, 1)},22px)">${barsHtml(layout, ws, 7, Math.max(maxRows, 1))}</div>`;
      }
      html += '</div>';
    }
    html += '</div></div>';
    $('calStage').innerHTML = html;
    $('calStage').dataset.maxRows = String(maxRows);
  }

  // ---------- week and day ----------
  function renderTimeGrid(cols) {
    const {start} = rangeFor();
    const first = cols === 1 ? state.anchor : start;
    const tasks = state.tasks.filter(visible);
    const today = todayIso();
    const barTasks = tasks.filter((t) => !isTimed(t) || isMulti(t));
    const layout = layoutBars(barTasks, first, cols, 4);
    const rowCount = Math.max(layout.rowCount, layout.hidden.some((n) => n) ? 4 : 0);
    let html = `<div class="cal-tg${state.loaded ? '' : ' is-loading'}" style="--cols:${cols}"><div class="cal-tg-scroll" id="calScroll"><div class="cal-tg-top"><div class="cal-tg-head"><span class="cal-gutter"></span>`;
    for (let i = 0; i < cols; i++) {
      const d = addDays(first, i), key = iso(d);
      html += `<button type="button" class="cal-colhead${key === today ? ' today' : ''}" data-date="${key}" aria-label="${esc(fmtDay(d, {weekday: 'long', day: 'numeric', month: 'long'}))}"><span>${esc(fmtDay(d, {weekday: 'short'}))}</span><b>${d.getDate()}</b></button>`;
    }
    html += `</div><div class="cal-tg-allday" data-start="${iso(first)}"><span class="cal-gutter cal-gutter-label">All day</span><div class="cal-adcells">`;
    for (let i = 0; i < cols; i++) html += `<span class="cal-adcell${iso(addDays(first, i)) === today ? ' today' : ''}" data-date="${iso(addDays(first, i))}"></span>`;
    html += `<div class="cal-lanes ad" style="grid-template-rows:repeat(${Math.max(rowCount, 1)},22px)">${barsHtml(layout, first, cols, Math.max(rowCount, 1))}</div></div></div></div>`;
    html += '<div class="cal-tg-inner"><div class="cal-hours" aria-hidden="true">';
    for (let h = 0; h < 24; h++) html += `<span style="top:${h * HOUR_PX}px">${h === 0 ? '' : esc(fmtTime(`${pad(h)}:00`))}</span>`;
    html += '</div>';
    for (let i = 0; i < cols; i++) {
      const d = addDays(first, i), key = iso(d);
      const items = tasks.filter((t) => isTimed(t) && !isMulti(t) && t.due_on === key).map((t) => {
        const s = toMin(t.start_time);
        let e = t.end_time ? toMin(t.end_time) : s + 60;
        e = Math.min(1440, Math.max(e, s + 15));
        return {t, s, e};
      });
      html += `<div class="cal-col${key === today ? ' today' : ''}" data-date="${key}" role="group" aria-label="${esc(fmtDay(d, {weekday: 'long', day: 'numeric', month: 'long'}))}">`;
      for (const it of packTimed(items)) {
        const t = it.t;
        const cls = ['cal-block', prioClass(t), isDone(t) ? 'is-done' : '', isLate(t) ? 'is-late' : '', it.e - it.s <= 30 ? 'short' : ''].join(' ');
        html += `<button type="button" class="${cls}" draggable="true" data-task="${t.id}" aria-label="${esc(ariaLabelFor(t))}" style="top:${it.s * HOUR_PX / 60}px;height:${Math.max(18, (it.e - it.s) * HOUR_PX / 60 - 2)}px;left:calc(${it.col / it.cols * 100}% + 2px);width:calc(${100 / it.cols}% - 5px)"><span class="cal-block-title">${esc(t.text)}</span><span class="cal-block-time">${esc(fmtTime(t.start_time))}${t.end_time ? ' – ' + esc(fmtTime(t.end_time)) : ''}</span><i class="cal-resize" data-resize="${t.id}" aria-hidden="true"></i></button>`;
      }
      html += '</div>';
    }
    html += '</div></div></div>';
    const keepScroll = $('calScroll') ? $('calScroll').scrollTop : null;
    $('calStage').innerHTML = html;
    const scroller = $('calScroll');
    scroller.scrollTop = keepScroll !== null ? keepScroll : Math.max(0, (new Date().getHours() - 2) * HOUR_PX);
    drawNowLine();
  }

  function packTimed(items) {
    items.sort((a, b) => a.s - b.s || b.e - a.e);
    const out = [];
    let cluster = [], clusterEnd = -1;
    const flush = () => {
      const cols = [];
      for (const it of cluster) {
        let c = 0;
        while (cols[c] !== undefined && cols[c] > it.s) c++;
        cols[c] = it.e; it.col = c;
      }
      cluster.forEach((it) => { it.cols = cols.length; });
      out.push(...cluster); cluster = [];
    };
    for (const it of items) {
      if (cluster.length && it.s >= clusterEnd) { flush(); clusterEnd = -1; }
      cluster.push(it); clusterEnd = Math.max(clusterEnd, it.e);
    }
    if (cluster.length) flush();
    return out;
  }

  function drawNowLine() {
    view.querySelectorAll('.cal-now').forEach((n) => n.remove());
    const col = view.querySelector(`.cal-col[data-date="${todayIso()}"]`);
    if (!col) return;
    const now = new Date();
    const line = document.createElement('i');
    line.className = 'cal-now';
    line.style.top = `${(now.getHours() * 60 + now.getMinutes()) * HOUR_PX / 60}px`;
    line.setAttribute('aria-hidden', 'true');
    col.append(line);
  }
  setInterval(() => { if (isActive()) drawNowLine(); }, 60000);

  // ---------- agenda ----------
  function renderAgenda() {
    const {start, end} = rangeFor();
    const tasks = state.tasks.filter(visible);
    const groups = new Map();
    const startIso = iso(start);
    for (const t of tasks) {
      const key = t.due_on < startIso ? startIso : t.due_on;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(t);
    }
    const days = [...groups.keys()].sort();
    let html = `<div class="cal-agenda${state.loaded ? '' : ' is-loading'}">`;
    if (!days.length && state.loaded) {
      html += `<div class="cal-empty"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3.5" y="5" width="17" height="15.5" rx="3.2"/><path d="M3.5 10h17M8 3v4M16 3v4"/></svg><h3>Nothing scheduled</h3><p>No tasks between ${esc(fmtDay(start, {day: 'numeric', month: 'short'}))} and ${esc(fmtDay(end, {day: 'numeric', month: 'short', year: 'numeric'}))}.</p><button type="button" class="cal-primary" data-create-on="${todayIso() > startIso ? todayIso() : startIso}">Add a task</button></div>`;
    }
    for (const key of days) {
      const d = parseIso(key);
      const isToday = key === todayIso();
      html += `<section class="cal-agenda-day${isToday ? ' today' : ''}" aria-label="${esc(fmtDay(d, {weekday: 'long', day: 'numeric', month: 'long'}))}"><h3><button type="button" class="cal-agenda-date" data-date="${key}"><b>${d.getDate()}</b><span>${esc(fmtDay(d, {month: 'short', weekday: 'short'}))}</span></button>${isToday ? '<em>Today</em>' : ''}</h3><ul>`;
      for (const t of groups.get(key).sort(byTime)) {
        const when = isTimed(t) ? `${fmtTime(t.start_time)}${t.end_time ? ' – ' + fmtTime(t.end_time) : ''}` : 'All day';
        const until = isMulti(t) ? ` · until ${fmtDay(parseIso(t.due_end_on), {day: 'numeric', month: 'short'})}` : '';
        html += `<li><button type="button" class="cal-tick${isDone(t) ? ' on' : ''}" data-toggle="${t.id}" role="checkbox" aria-checked="${isDone(t)}" aria-label="${isDone(t) ? 'Mark as not done' : 'Mark as done'}: ${esc(t.text)}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.2 4.2L19 7"/></svg></button>
          <button type="button" class="cal-agenda-row ${prioClass(t)}${isDone(t) ? ' is-done' : ''}${isLate(t) ? ' is-late' : ''}" data-task="${t.id}" aria-label="${esc(ariaLabelFor(t))}">
            <span class="cal-agenda-when">${esc(when)}</span><span class="cal-agenda-title">${esc(t.text)}</span>
            <span class="cal-agenda-meta">${isLate(t) ? '<b class="late">Overdue</b>' : ''}${t.category ? `<span class="cal-tag" style="--c:hsl(${categoryHue(t.category)} 70% 62%)">${esc(t.category)}</span>` : ''}<span class="cal-prio ${prioClass(t)}">${esc(t.priority)}</span>${esc(until)}</span></button></li>`;
      }
      html += '</ul></section>';
    }
    if (days.length || !state.loaded) html += `<button type="button" class="cal-ghost" id="calAgendaMore">Show ${AGENDA_STEP} more days</button>`;
    $('calStage').innerHTML = html + '</div>';
  }

  // ---------- tasks mode: every task, with or without a date (like the Tasks panel in Google Calendar) ----------
  function taskRowHtml(t) {
    const day = t.due_on ? fmtDay(parseIso(t.due_on), {day: 'numeric', month: 'short'}) : 'No date';
    const when = t.due_on && isTimed(t) ? `${day}, ${fmtTime(t.start_time)}` : day;
    return `<li><button type="button" class="cal-tick${isDone(t) ? ' on' : ''}" data-toggle="${t.id}" role="checkbox" aria-checked="${isDone(t)}" aria-label="${isDone(t) ? 'Mark as not done' : 'Mark as done'}: ${esc(t.text)}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.2 4.2L19 7"/></svg></button>
      <button type="button" class="cal-agenda-row ${prioClass(t)}${isDone(t) ? ' is-done' : ''}${isLate(t) ? ' is-late' : ''}" data-task="${t.id}" aria-label="${esc(t.due_on ? ariaLabelFor(t) : `${t.text}, no date, ${t.priority} priority`)}">
        <span class="cal-agenda-when">${esc(when)}</span><span class="cal-agenda-title">${esc(t.text)}</span>
        <span class="cal-agenda-meta">${isLate(t) ? '<b class="late">Overdue</b>' : ''}${t.category ? `<span class="cal-tag" style="--c:hsl(${categoryHue(t.category)} 70% 62%)">${esc(t.category)}</span>` : ''}<span class="cal-prio ${prioClass(t)}">${esc(t.priority)}</span></span></button></li>`;
  }

  function renderTaskList() {
    const today = todayIso();
    const all = state.tasks.filter(visible);
    const open = all.filter((t) => !isDone(t));
    const byDate = (a, b) => String(a.due_on).localeCompare(String(b.due_on)) || byTime(a, b);
    const groups = [
      ['Overdue', open.filter((t) => t.due_on && endDay(t) < today).sort(byDate), 'late'],
      ['Today', open.filter((t) => t.due_on && t.due_on <= today && endDay(t) >= today).sort(byTime), ''],
      ['Upcoming', open.filter((t) => t.due_on && t.due_on > today).sort(byDate), ''],
      ['No date', open.filter((t) => !t.due_on).sort((a, b) => a.id - b.id), ''],
      ['Completed', all.filter(isDone).sort((a, b) => String(b.updated_at).localeCompare(String(a.updated_at))).slice(0, 30), 'done'],
    ].filter(([, list]) => list.length);
    let html = `<div class="cal-agenda cal-tasklist${state.loaded ? '' : ' is-loading'}">
      <form class="cal-quickadd" autocomplete="off"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>
        <input name="text" maxlength="200" placeholder="Add a task" aria-label="Add a task" /><button type="submit" class="cal-primary">Add</button></form>`;
    if (!groups.length && state.loaded) html += '<div class="cal-empty"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8.5"/><path d="M8.3 12.4l2.5 2.5 4.9-5.3"/></svg><h3>All clear</h3><p>No tasks match what you are showing. Add one above.</p></div>';
    for (const [name, list, tone] of groups) {
      html += `<section class="cal-agenda-day cal-group ${tone}" aria-label="${name}"><h3><span class="cal-group-name">${name}</span><em>${list.length}</em></h3><ul>${list.map(taskRowHtml).join('')}</ul></section>`;
    }
    $('calStage').innerHTML = html + '</div>';
  }

  // Mobile month: tapping a day lists its tasks under the grid.
  function renderDayList() {
    const box = $('calDayList');
    const show = state.view === 'month' && isNarrow() && state.selectedDay;
    box.hidden = !show;
    if (!show) return;
    const d = parseIso(state.selectedDay);
    const list = state.tasks.filter(visible).filter((t) => t.due_on <= state.selectedDay && endDay(t) >= state.selectedDay).sort(byTime);
    let html = `<div class="cal-daylist-head"><b>${esc(fmtDay(d, {weekday: 'long', day: 'numeric', month: 'long'}))}</b><button type="button" class="cal-link" data-create-on="${state.selectedDay}">+ Add</button></div>`;
    html += list.length ? '<ul>' + list.map((t) => `<li><button type="button" class="cal-agenda-row ${prioClass(t)}${isDone(t) ? ' is-done' : ''}" data-task="${t.id}"><span class="cal-agenda-when">${esc(isTimed(t) ? fmtTime(t.start_time) : 'All day')}</span><span class="cal-agenda-title">${esc(t.text)}</span></button></li>`).join('') + '</ul>' : '<p class="cal-muted">Nothing scheduled.</p>';
    box.innerHTML = html;
  }

  // ---------- render ----------
  let lastFocus = null;
  // A refresh (the tab regains focus, another screen changed a task) redraws the list. In the same view it must not
  // jump back to the top, so the scroll position is kept across the redraw.
  let lastRenderKey = '';
  const stageScroller = () => $('calStage').querySelector('.cal-tasklist, .cal-agenda, .cal-tg-scroll');
  function render() {
    if (!isActive()) return;
    const renderKey = `${state.mode}|${state.view}|${iso(state.anchor)}`;
    const before = stageScroller();
    const keepScroll = before && lastRenderKey === renderKey ? before.scrollTop : 0;
    renderHeader();
    renderMini();
    renderCategories();
    if (state.mode === 'tasks') renderTaskList();
    else if (state.view === 'month') renderMonth();
    else if (state.view === 'week') renderTimeGrid(7);
    else if (state.view === 'day') renderTimeGrid(1);
    else renderAgenda();
    renderDayList();
    markButtons(view);
    lastRenderKey = renderKey;
    if (keepScroll) { const after = stageScroller(); if (after) after.scrollTop = keepScroll; }
    $('calStage').setAttribute('aria-busy', String(!state.loaded));
    const banner = $('calBanner');
    if (state.error) {
      banner.innerHTML = `<span>${esc(state.error)}</span><button type="button" class="cal-link" id="calRetry">Try again</button>`;
      markButtons(banner);
      banner.hidden = false;
      $('calRetry').onclick = () => { state.error = ''; banner.hidden = true; load(); };
    } else if (!banner.querySelector('#calBannerClose')) banner.hidden = true;
    if (lastFocus) {
      const target = lastFocus.task ? view.querySelector(`[data-task="${lastFocus.task}"]`) : view.querySelector(`.cal-date[data-date="${lastFocus.date}"]`);
      lastFocus = null;
      if (target) target.focus({preventScroll: true});
    }
  }

  function fitHeight() {
    if (!isActive()) return;
    const cal = $('cal');
    if (window.matchMedia('(min-width: 961px)').matches) {
      let top = 0;
      for (let el = cal; el; el = el.offsetParent) top += el.offsetTop;
      cal.style.setProperty('--cal-top', `${Math.round(top)}px`);
    } else cal.style.removeProperty('--cal-top');
  }

  // ---------- navigation ----------
  function goto(date, opts) {
    state.anchor = new Date(date.getFullYear(), date.getMonth(), date.getDate());
    state.mini = new Date(state.anchor.getFullYear(), state.anchor.getMonth(), 1);
    state.agendaDays = AGENDA_STEP;
    render();
    load();
    if (!(opts && opts.quiet)) live(titleText());
  }
  function step(dir) {
    const a = state.anchor;
    if (state.view === 'month') goto(new Date(a.getFullYear(), a.getMonth() + dir, 1));
    else if (state.view === 'week') goto(addDays(a, 7 * dir));
    else if (state.view === 'day') goto(addDays(a, dir));
    else goto(addDays(a, AGENDA_STEP * dir));
  }
  function setView(name) {
    if (!VIEWS.includes(name)) return;
    state.view = name;
    store.set('view', name);
    closePop();
    state.agendaDays = AGENDA_STEP;
    render();
    load();
    live(`${name === 'agenda' ? 'Schedule' : name[0].toUpperCase() + name.slice(1)} view, ${titleText()}`);
  }

  // ---------- popovers ----------
  let pop = null;
  function closePop(restoreFocus) {
    if (!pop) return;
    const {el, trigger} = pop;
    pop = null;
    el.remove();
    document.removeEventListener('pointerdown', onOutside, true);
    if (restoreFocus && trigger && document.contains(trigger)) trigger.focus({preventScroll: true});
    else if (restoreFocus && lastFocus === null && trigger && trigger.dataset) lastFocus = trigger.dataset.task ? {task: trigger.dataset.task} : (trigger.dataset.date ? {date: trigger.dataset.date} : null);
  }
  function onOutside(e) {
    if (!pop || pop.el.contains(e.target)) return;
    if (pop.trigger && pop.trigger.contains && pop.trigger.contains(e.target) && pop.kind === 'day') return;
    closePop(false);
  }
  function openPop(kind, label, trigger, fill, anchorRect) {
    closePop(false);
    const el = document.createElement('div');
    el.className = `cal-pop cal-pop-${kind}`;
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-label', label);
    el.tabIndex = -1;
    fill(el);
    markButtons(el);
    document.body.append(el);
    pop = {el, trigger, kind};
    place(el, anchorRect || (trigger && trigger.getBoundingClientRect()));
    document.addEventListener('pointerdown', onOutside, true);
    el.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') { e.stopPropagation(); closePop(true); }
      if (e.key === 'Tab') {
        const f = [...el.querySelectorAll('button:not([disabled]), input:not([disabled]):not([type="hidden"]), select, textarea, [href]')].filter((n) => n.offsetParent !== null);
        if (!f.length) return;
        if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
        else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
      }
    });
    return el;
  }
  function place(el, rect) {
    const z = zf();
    if (isNarrow()) { el.classList.add('sheet'); el.style.left = el.style.top = ''; return; }
    el.classList.remove('sheet');
    const vw = window.innerWidth / z, vh = window.innerHeight / z;
    const w = el.offsetWidth, h = el.offsetHeight, gap = 8;
    const r = rect ? {left: rect.left / z, right: rect.right / z, top: rect.top / z, bottom: rect.bottom / z} : {left: vw / 2, right: vw / 2, top: vh / 3, bottom: vh / 3};
    let x = r.right + gap;
    if (x + w > vw - 12) x = r.left - w - gap;
    if (x < 12) x = Math.min(Math.max(12, r.left), vw - w - 12);
    let y = r.top;
    if (y + h > vh - 12) y = vh - h - 12;
    el.style.left = `${Math.max(12, x)}px`;
    el.style.top = `${Math.max(12, y)}px`;
  }
  window.addEventListener('resize', () => { if (pop) place(pop.el, pop.trigger && document.contains(pop.trigger) ? pop.trigger.getBoundingClientRect() : null); fitHeight(); });

  const ICON = {
    close: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>',
    edit: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 20h8"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>',
    trash: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6.5 7l1 13h9l1-13"/></svg>',
    copy: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="8" y="8" width="12" height="12" rx="2.5"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/></svg>',
    check: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.2 4.2L19 7"/></svg>',
  };

  // Task details
  function openDetails(task, trigger) {
    const el = openPop('details', `Task: ${task.text}`, trigger, (box) => {
      const rem = task.reminder_at ? reminderDate(task.reminder_at).toLocaleString([], {weekday: 'short', day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit'}) : '';
      const sources = (task.sources || []).map((s) => esc(s.label)).join(', ');
      const status = isDone(task) ? 'Completed' : (isLate(task) ? 'Overdue' : 'Open');
      box.innerHTML = `<div class="cal-pop-bar"><span class="cal-bar-actions">
          <button type="button" class="cal-iconbtn sm" data-act="edit" aria-label="Edit task" title="Edit">${ICON.edit}</button>
          <button type="button" class="cal-iconbtn sm" data-act="dup" aria-label="Duplicate task" title="Duplicate">${ICON.copy}</button>
          <button type="button" class="cal-iconbtn sm cal-del" data-act="delete" aria-label="Delete task" title="Delete">${ICON.trash}</button>
          <button type="button" class="cal-iconbtn sm" data-act="close" aria-label="Close" title="Close">${ICON.close}</button></span></div>
        <h3 class="cal-pop-title ${prioClass(task)}${isDone(task) ? ' is-done' : ''}">${esc(task.text)}</h3>
        <p class="cal-pop-when">${esc(whenText(task))}</p>
        <dl class="cal-facts">
          <dt>Status</dt><dd><span class="cal-status ${isDone(task) ? 'done' : (isLate(task) ? 'late' : '')}">${status}</span></dd>
          <dt>Priority</dt><dd><span class="cal-prio ${prioClass(task)}">${esc(task.priority)}</span></dd>
          ${task.category ? `<dt>Category</dt><dd><span class="cal-tag" style="--c:hsl(${categoryHue(task.category)} 70% 62%)">${esc(task.category)}</span></dd>` : ''}
          ${rem ? `<dt>Reminder</dt><dd>${esc(rem)}</dd>` : ''}
          ${sources ? `<dt>From</dt><dd>${sources}</dd>` : ''}
        </dl>
        ${task.description ? `<p class="cal-pop-notes">${esc(task.description)}</p>` : ''}
        <div class="cal-pop-foot">
          <button type="button" class="cal-primary" data-act="done">${isDone(task) ? 'Mark as not done' : 'Mark complete'}</button>
          <button type="button" class="cal-ghost" data-act="reschedule">Reschedule</button>
        </div>`;
      box.addEventListener('click', async (e) => {
        const b = e.target.closest('[data-act]');
        if (!b) return;
        const act = b.dataset.act;
        if (act === 'close') closePop(true);
        else if (act === 'edit') openForm({task}, trigger);
        else if (act === 'reschedule') openForm({task, focus: 'due_on'}, trigger);
        else if (act === 'done') { closePop(true); setDone(task, !isDone(task)); }
        else if (act === 'dup') { closePop(true); duplicate(task); }
        else if (act === 'delete') {
          if (b.dataset.armed !== '1') { b.dataset.armed = '1'; b.classList.add('armed'); b.setAttribute('aria-label', 'Confirm delete'); b.title = 'Click again to delete'; live('Press delete again to confirm.'); return; }
          closePop(false); deleteTask(task);
        }
      });
    });
    el.querySelector('[data-act="done"]').focus();
  }

  async function duplicate(task) {
    const body = {text: `${task.text} (copy)`.slice(0, 200), priority: task.priority, due_on: task.due_on, due_end_on: task.due_end_on, start_time: task.start_time, end_time: task.end_time, category: task.category, description: task.description};
    if (task.reminder_at) Object.assign(body, {reminder_at: task.reminder_at});
    try { await createTask(body); toast('Task duplicated.'); } catch (err) { showError(err.message || 'Could not duplicate that task.'); }
    render();
    load();
  }

  // Create / edit form: compact first, "More options" for the rest.
  function openForm({task, date, start, end, focus}, trigger, anchorRect) {
    const editing = Boolean(task);
    const base = task || {text: '', priority: 'Medium', due_on: date || iso(state.anchor), due_end_on: null, start_time: start || null, end_time: end || null, category: '', description: '', reminder_at: null, status: 'open'};
    const allDay = !base.start_time;
    const el = openPop('form', editing ? 'Edit task' : 'New task', trigger, (box) => {
      box.innerHTML = `<form class="cal-form" novalidate>
        <div class="cal-pop-bar"><span></span><button type="button" class="cal-iconbtn sm" data-act="close" aria-label="Close">${ICON.close}</button></div>
        <input class="cal-title-input" name="text" placeholder="Add title" aria-label="Title" maxlength="200" value="${esc(base.text)}" required />
        <div class="cal-row"><label class="cal-field"><span>Date</span><input type="date" name="due_on" value="${esc(base.due_on || '')}" required /></label>
          <label class="cal-switch"><input type="checkbox" name="allday" ${allDay ? 'checked' : ''} /><i aria-hidden="true"></i><span>All day</span></label></div>
        <div class="cal-row cal-times" ${allDay ? 'hidden' : ''}><label class="cal-field"><span>Starts</span><input type="time" name="start_time" value="${esc(base.start_time || '09:00')}" step="300" /></label>
          <label class="cal-field"><span>Ends</span><input type="time" name="end_time" value="${esc(base.end_time || (base.start_time ? '' : '10:00'))}" step="300" /></label></div>
        <div class="cal-field"><span id="calPrioLabel">Priority</span><div class="cal-seg" role="radiogroup" aria-labelledby="calPrioLabel">${PRIORITIES.map((p) => `<label class="${p.toLowerCase()}"><input type="radio" name="priority" value="${p}" ${base.priority === p ? 'checked' : ''} /><span>${p}</span></label>`).join('')}</div></div>
        <button type="button" class="cal-link cal-morebtn" aria-expanded="false">More options</button>
        <div class="cal-adv" hidden>
          <label class="cal-field"><span>Ends on (for multi-day)</span><input type="date" name="due_end_on" value="${esc(base.due_end_on || '')}" /></label>
          <label class="cal-field"><span>Category</span><input name="category" list="calCatList" maxlength="40" placeholder="e.g. Work, Personal" value="${esc(base.category || '')}" /><datalist id="calCatList">${state.categories.map((c) => `<option value="${esc(c)}"></option>`).join('')}</datalist></label>
          <label class="cal-field"><span>Reminder</span><select name="reminder">${REMINDERS.map((r) => `<option value="${r.value}">${esc(r.label)}</option>`).join('')}${base.reminder_at && reminderOffset(base) === 'custom' ? '<option value="custom">Keep current reminder</option>' : ''}</select></label>
          ${editing ? `<label class="cal-field"><span>Status</span><select name="status"><option value="open">Open</option><option value="completed">Completed</option></select></label>` : ''}
          <label class="cal-field"><span>Notes</span><textarea name="description" rows="3" maxlength="4000" placeholder="Add details">${esc(base.description || '')}</textarea></label>
          <p class="cal-hint">Recurring tasks are not available yet.</p>
        </div>
        <p class="cal-error" role="alert" hidden></p>
        <div class="cal-pop-foot"><button type="submit" class="cal-primary">${editing ? 'Save' : 'Create'}</button><button type="button" class="cal-ghost" data-act="close">Cancel</button>${editing ? '<button type="button" class="cal-ghost cal-del" data-act="delete">Delete</button>' : ''}</div>
      </form>`;
    }, anchorRect);
    const form = el.querySelector('form');
    form.reminder.value = reminderOffset(base) === '' ? '' : reminderOffset(base);
    if (editing && form.status) form.status.value = isDone(base) ? 'completed' : 'open';
    const err = el.querySelector('.cal-error');
    const showErr = (m) => { err.textContent = m; err.hidden = !m; };
    form.allday.addEventListener('change', () => {
      el.querySelector('.cal-times').hidden = form.allday.checked;
      if (!form.allday.checked && !form.start_time.value) form.start_time.value = '09:00';
      if (!form.allday.checked && !form.end_time.value) form.end_time.value = fromMin(Math.min(1439, toMin(form.start_time.value || '09:00') + 60));
    });
    el.querySelector('.cal-morebtn').addEventListener('click', (e) => {
      const adv = el.querySelector('.cal-adv');
      adv.hidden = !adv.hidden;
      e.currentTarget.setAttribute('aria-expanded', String(!adv.hidden));
      e.currentTarget.textContent = adv.hidden ? 'More options' : 'Fewer options';
      place(el, trigger && document.contains(trigger) ? trigger.getBoundingClientRect() : anchorRect);
    });
    const hasAdvanced = Boolean(base.due_end_on || base.category || base.description || base.reminder_at);
    if (editing && hasAdvanced) el.querySelector('.cal-morebtn').click();
    el.addEventListener('click', (e) => {
      const b = e.target.closest('[data-act]');
      if (!b) return;
      if (b.dataset.act === 'close') closePop(true);
      if (b.dataset.act === 'delete') {
        if (b.dataset.armed !== '1') { b.dataset.armed = '1'; b.textContent = 'Click again to delete'; return; }
        closePop(false); deleteTask(task);
      }
    });
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      showErr('');
      const text = form.text.value.trim();
      if (!text) { showErr('Give the task a title.'); form.text.focus(); return; }
      if (!form.due_on.value && !editing) { showErr('Pick a date for it.'); form.due_on.focus(); return; }
      const timed = !form.allday.checked;
      const dueOn = form.due_on.value || null;
      const fields = {
        text,
        priority: form.priority.value || 'Medium',
        due_on: dueOn,
        due_end_on: form.due_end_on.value && form.due_end_on.value !== dueOn ? form.due_end_on.value : null,
        start_time: timed ? form.start_time.value || null : null,
        end_time: timed ? form.end_time.value || null : null,
        category: form.category.value.trim() || null,
        description: form.description.value.trim() || null,
      };
      const choice = form.reminder.value;
      if (choice === 'custom') { /* leave reminder_at as it is, unless the task moved */ if (task && (task.due_on !== dueOn || task.start_time !== fields.start_time)) Object.assign(fields, movedReminder(task, dueOn, fields.start_time)); }
      else fields.reminder_at = reminderFor(dueOn, fields.start_time, choice);
      const submit = form.querySelector('[type="submit"]');
      submit.disabled = true;
      try {
        if (editing) {
          const wantsDone = form.status ? form.status.value === 'completed' : isDone(task);
          pending++; mutationSeq++;
          try {
            let saved = await api(`/api/tasks/${task.id}`, 'PATCH', fields);
            if (wantsDone !== (saved.status === 'completed')) saved = await api(`/api/tasks/${task.id}/${wantsDone ? 'complete' : 'reopen'}`, 'POST');
            Object.assign(task, saved);
            announceChange();
          } finally { pending--; }
        } else {
          await createTask(fields);
          toast('Task created.');
        }
        closePop(false);
        if (dueOn) { const d = parseIso(dueOn); const r = rangeFor(); if (d < r.start || d > r.end) { /* it exists; show it if the person navigates */ } }
        render();
        load();
      } catch (ex) {
        showErr(ex.message || 'Could not save the task.');
        submit.disabled = false;
      }
    });
    (form[focus] || form.text).focus();
    return el;
  }

  // All the tasks of one day
  function openDay(dateKey, trigger) {
    const d = parseIso(dateKey);
    const list = state.tasks.filter(visible).filter((t) => t.due_on <= dateKey && endDay(t) >= dateKey).sort(byTime);
    const el = openPop('day', `Tasks on ${fmtDay(d, {weekday: 'long', day: 'numeric', month: 'long'})}`, trigger, (box) => {
      box.innerHTML = `<div class="cal-pop-bar"><b>${esc(fmtDay(d, {weekday: 'long', day: 'numeric', month: 'long'}))}</b><button type="button" class="cal-iconbtn sm" data-act="close" aria-label="Close">${ICON.close}</button></div>
        ${list.length ? '<ul class="cal-daytasks">' + list.map((t) => `<li><button type="button" class="cal-agenda-row ${prioClass(t)}${isDone(t) ? ' is-done' : ''}${isLate(t) ? ' is-late' : ''}" data-task="${t.id}"><span class="cal-agenda-when">${esc(isTimed(t) ? fmtTime(t.start_time) : 'All day')}</span><span class="cal-agenda-title">${esc(t.text)}</span></button></li>`).join('') + '</ul>' : '<p class="cal-muted">Nothing scheduled.</p>'}
        <div class="cal-pop-foot"><button type="button" class="cal-primary" data-act="add">Add a task</button></div>`;
      box.addEventListener('click', (e) => {
        const row = e.target.closest('[data-task]');
        if (row) { const t = state.tasks.find((x) => String(x.id) === row.dataset.task); if (t) openDetails(t, row); return; }
        const b = e.target.closest('[data-act]');
        if (!b) return;
        if (b.dataset.act === 'close') closePop(true);
        if (b.dataset.act === 'add') openForm({date: dateKey}, trigger);
      });
    });
    (el.querySelector('[data-act="add"]') || el).focus();
  }

  // ---------- search across every task ----------
  let searchTimer = null;
  async function allTasks() {
    if (allTasksCache && Date.now() - allTasksCache.at < 15000) return allTasksCache.list;
    const list = await fetchJson('/api/tasks?status=all', undefined, 'Could not search your tasks.');
    allTasksCache = {at: Date.now(), list};
    return list;
  }
  async function runSearch() {
    const q = $('calSearch').value.trim().toLowerCase();
    const box = $('calSearchResults');
    if (!q) { box.hidden = true; box.innerHTML = ''; return; }
    let list;
    try { list = await allTasks(); } catch (err) { box.innerHTML = `<p class="cal-muted">${esc(err.message)}</p>`; box.hidden = false; return; }
    if ($('calSearch').value.trim().toLowerCase() !== q) return;
    const found = list.filter((t) => t.status !== 'dismissed' && [t.text, t.category, t.description].some((v) => v && String(v).toLowerCase().includes(q))).slice(0, 8);
    box.innerHTML = found.length ? found.map((t) => `<button type="button" role="option" class="cal-result ${prioClass(t)}${isDone(t) ? ' is-done' : ''}" data-found="${t.id}"><span class="cal-result-title">${esc(t.text)}</span><span class="cal-result-when">${t.due_on ? esc(fmtDay(parseIso(t.due_on), {day: 'numeric', month: 'short', year: 'numeric'})) + (t.start_time ? ' · ' + esc(fmtTime(t.start_time)) : '') : 'No date'}</span></button>`).join('') : '<p class="cal-muted">No matching tasks.</p>';
    markButtons(box);
    box.hidden = false;
    box.dataset.tasks = JSON.stringify(found.map((t) => t.id));
    box._found = found;
  }
  async function jumpToTask(t) {
    $('calSearchResults').hidden = true;
    if (!t.due_on) { openForm({task: t, focus: 'due_on'}, $('calSearch')); return; }
    goto(parseIso(t.due_on));
    await load();
    const chip = view.querySelector(`[data-task="${t.id}"]`);
    const task = state.tasks.find((x) => x.id === t.id) || t;
    openDetails(task, chip || $('calSearch'));
  }

  // ---------- settings ----------
  function openSettings() {
    const el = openPop('settings', 'Calendar settings', $('calSettings'), (box) => {
      box.innerHTML = `<div class="cal-pop-bar"><b>Calendar settings</b><button type="button" class="cal-iconbtn sm" data-act="close" aria-label="Close">${ICON.close}</button></div>
        <label class="cal-field"><span>Week starts on</span><select id="calWeekStart"><option value="0">Sunday</option><option value="1">Monday</option></select></label>
        <p class="cal-hint">Times are shown as you set them, in your own time zone. Reminders use your browser's clock.</p>`;
    });
    const sel = el.querySelector('#calWeekStart');
    sel.value = String(state.weekStart);
    sel.addEventListener('change', () => { state.weekStart = Number(sel.value); store.set('weekStart', sel.value); render(); load(); });
    el.querySelector('[data-act="close"]').addEventListener('click', () => closePop(true));
    sel.focus();
  }

  // ---------- drag and drop, resize, drag-to-create ----------
  let drag = null;
  const taskById = (id) => state.tasks.find((t) => String(t.id) === String(id));
  const colIndex = (container, x, n) => { const r = container.getBoundingClientRect(); return Math.max(0, Math.min(n - 1, Math.floor((x - r.left) / r.width * n))); };
  const snap = (m) => Math.round(m / SNAP) * SNAP;
  const minutesAt = (col, clientY) => (clientY - col.getBoundingClientRect().top) / (HOUR_PX / 60);

  function applyMove(task, dateKey, startMin) {
    const length = isMulti(task) ? diffDays(parseIso(task.due_on), parseIso(task.due_end_on)) : 0;
    const patch = {due_on: dateKey, due_end_on: length ? iso(addDays(parseIso(dateKey), length)) : null};
    if (startMin === 'clear') { patch.start_time = null; patch.end_time = null; }
    else if (typeof startMin === 'number') {
      const duration = task.start_time && task.end_time ? toMin(task.end_time) - toMin(task.start_time) : 60;
      const s = Math.max(0, Math.min(1439 - 15, startMin));
      patch.start_time = fromMin(s);
      patch.end_time = fromMin(Math.min(1439, s + Math.max(15, duration)));
    }
    Object.assign(patch, movedReminder(task, dateKey, 'start_time' in patch ? patch.start_time : task.start_time));
    if (patch.due_on === task.due_on && (patch.start_time === undefined || patch.start_time === task.start_time) && (patch.due_end_on || null) === (task.due_end_on || null)) return;
    updateTask(task, patch, `Moved: ${task.text}`);
  }

  const stage = $('calStage');
  stage.addEventListener('dragstart', (e) => {
    const el = e.target.closest('[data-task]');
    const task = el && taskById(el.dataset.task);
    if (!task) return;
    closePop(false);
    drag = {id: task.id, grabDate: null, grabMin: 0};
    const week = el.closest('.cal-week');
    const ad = el.closest('.cal-tg-allday');
    if (week) drag.grabDate = iso(addDays(parseIso(week.dataset.start), colIndex(week, e.clientX, 7)));
    else if (ad) { const cols = ad.querySelectorAll('.cal-adcell').length; drag.grabDate = iso(addDays(parseIso(ad.dataset.start), colIndex(ad.querySelector('.cal-adcells'), e.clientX, cols))); }
    else if (el.classList.contains('cal-block')) drag.grabMin = (e.clientY - el.getBoundingClientRect().top) / (HOUR_PX / 60);
    e.dataTransfer.effectAllowed = 'move';
    try { e.dataTransfer.setData('text/plain', String(task.id)); } catch { /* some browsers insist */ }
    el.classList.add('dragging');
  });
  stage.addEventListener('dragend', () => { drag = null; stage.querySelectorAll('.dragging,.is-drop,.cal-drop-line').forEach((n) => { n.classList.remove('dragging', 'is-drop'); if (n.classList.contains('cal-drop-line')) n.remove(); }); });
  stage.addEventListener('dragover', (e) => {
    if (!drag) return;
    const week = e.target.closest('.cal-week'), col = e.target.closest('.cal-col'), ad = e.target.closest('.cal-tg-allday');
    if (!week && !col && !ad) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    stage.querySelectorAll('.is-drop').forEach((n) => n.classList.remove('is-drop'));
    if (week) week.children[colIndex(week, e.clientX, 7)].classList.add('is-drop');
    else if (ad) { const cells = ad.querySelectorAll('.cal-adcell'); cells[colIndex(ad.querySelector('.cal-adcells'), e.clientX, cells.length)].classList.add('is-drop'); }
    else {
      let line = col.querySelector('.cal-drop-line');
      stage.querySelectorAll('.cal-drop-line').forEach((n) => { if (n !== line) n.remove(); });
      if (!line) { line = document.createElement('i'); line.className = 'cal-drop-line'; col.append(line); }
      line.style.top = `${Math.max(0, snap(minutesAt(col, e.clientY) - drag.grabMin)) * HOUR_PX / 60}px`;
    }
  });
  stage.addEventListener('drop', (e) => {
    if (!drag) return;
    const task = taskById(drag.id);
    const week = e.target.closest('.cal-week'), col = e.target.closest('.cal-col'), ad = e.target.closest('.cal-tg-allday');
    const info = drag;
    drag = null;
    if (!task || (!week && !col && !ad)) return;
    e.preventDefault();
    if (col) {
      const grab = task.start_time ? info.grabMin : 0;
      applyMove(task, col.dataset.date, snap(minutesAt(col, e.clientY) - grab));
    } else {
      let target;
      if (week) target = addDays(parseIso(week.dataset.start), colIndex(week, e.clientX, 7));
      else { const cells = ad.querySelectorAll('.cal-adcell'); target = addDays(parseIso(ad.dataset.start), colIndex(ad.querySelector('.cal-adcells'), e.clientX, cells.length)); }
      const delta = info.grabDate ? diffDays(parseIso(info.grabDate), target) : diffDays(parseIso(task.due_on), target);
      const newDate = iso(addDays(parseIso(task.due_on), info.grabDate ? delta : delta));
      applyMove(task, info.grabDate ? newDate : iso(target), ad ? 'clear' : undefined);
    }
  });

  // Resize a timed block by its bottom edge; or drag across empty time to create.
  stage.addEventListener('pointerdown', (e) => {
    const handle = e.target.closest('[data-resize]');
    if (handle) {
      const block = handle.closest('.cal-block'), task = taskById(handle.dataset.resize);
      if (!task) return;
      e.preventDefault(); e.stopPropagation();
      block.draggable = false;
      const top = block.getBoundingClientRect().top;
      const startMin = toMin(task.start_time);
      let endMin = task.end_time ? toMin(task.end_time) : startMin + 60;
      const move = (ev) => {
        endMin = Math.max(startMin + SNAP, Math.min(1439, snap(startMin + (ev.clientY - top) / (HOUR_PX / 60))));
        block.style.height = `${Math.max(18, (endMin - startMin) * HOUR_PX / 60 - 2)}px`;
        block.querySelector('.cal-block-time').textContent = `${fmtTime(task.start_time)} – ${fmtTime(fromMin(endMin))}`;
      };
      const up = () => {
        document.removeEventListener('pointermove', move); document.removeEventListener('pointerup', up);
        block.draggable = true;
        stage.dataset.justResized = '1'; setTimeout(() => { delete stage.dataset.justResized; }, 50);
        const next = fromMin(endMin);
        if (next !== task.end_time) updateTask(task, {end_time: next}, `Changed the length of: ${task.text}`);
      };
      document.addEventListener('pointermove', move); document.addEventListener('pointerup', up);
      return;
    }
    const col = e.target.closest('.cal-col');
    if (!col || e.target.closest('[data-task]') || e.button > 0) return;
    const startY = e.clientY;
    const anchorMin = Math.max(0, Math.floor(minutesAt(col, e.clientY) / SNAP) * SNAP);
    let dragged = false, box = null, endMin = anchorMin + 60;
    const move = (ev) => {
      if (!dragged && Math.abs(ev.clientY - startY) < 6) return;
      dragged = true;
      const cur = Math.max(0, Math.min(1440, snap(minutesAt(col, ev.clientY))));
      const lo = Math.min(anchorMin, cur), hi = Math.max(anchorMin + SNAP, cur, lo + SNAP);
      endMin = Math.min(1440, hi);
      if (!box) { box = document.createElement('i'); box.className = 'cal-select'; col.append(box); }
      box.style.top = `${lo * HOUR_PX / 60}px`; box.style.height = `${(endMin - lo) * HOUR_PX / 60}px`;
      box._lo = lo;
    };
    const up = (ev) => {
      document.removeEventListener('pointermove', move); document.removeEventListener('pointerup', up);
      const lo = dragged && box ? box._lo : anchorMin;
      const hi = dragged ? endMin : Math.min(1439, anchorMin + 60);
      const rect = box ? box.getBoundingClientRect() : {left: ev.clientX, right: ev.clientX, top: ev.clientY, bottom: ev.clientY};
      openForm({date: col.dataset.date, start: fromMin(lo), end: fromMin(Math.min(1439, hi))}, null, rect);
      if (box) setTimeout(() => box.remove(), 0);
    };
    document.addEventListener('pointermove', move); document.addEventListener('pointerup', up);
  });

  // ---------- clicks ----------
  stage.addEventListener('click', (e) => {
    if (stage.dataset.justResized) return;
    const toggle = e.target.closest('[data-toggle]');
    if (toggle) { const t = taskById(toggle.dataset.toggle); if (t) setDone(t, !isDone(t)); return; }
    const chip = e.target.closest('[data-task]');
    if (chip) { const t = taskById(chip.dataset.task); if (t) openDetails(t, chip); return; }
    const more = e.target.closest('[data-more]');
    if (more) { openDay(more.dataset.more, more); return; }
    const create = e.target.closest('[data-create-on]');
    if (create) { openForm({date: create.dataset.createOn}, create); return; }
    if (e.target.closest('#calAgendaMore')) { state.agendaDays += AGENDA_STEP; render(); load(); return; }
    const dateBtn = e.target.closest('.cal-date, .cal-agenda-date');
    if (dateBtn) {
      if (isNarrow() && state.view === 'month') { state.selectedDay = dateBtn.dataset.date; state.anchor = parseIso(dateBtn.dataset.date); render(); return; }
      state.anchor = parseIso(dateBtn.dataset.date);
      openDay(dateBtn.dataset.date, dateBtn);
      return;
    }
    const head = e.target.closest('.cal-colhead');
    if (head) { goto(parseIso(head.dataset.date)); setView('day'); return; }
    const week = e.target.closest('.cal-week');
    if (week) {
      const key = iso(addDays(parseIso(week.dataset.start), colIndex(week, e.clientX, 7)));
      if (isNarrow()) { state.selectedDay = key; state.anchor = parseIso(key); render(); return; }
      openForm({date: key}, null, {left: e.clientX * 1, right: e.clientX, top: e.clientY, bottom: e.clientY});
      return;
    }
    const adcell = e.target.closest('.cal-tg-allday');
    if (adcell && !e.target.closest('.cal-chip')) {
      const cells = adcell.querySelectorAll('.cal-adcell');
      const key = iso(addDays(parseIso(adcell.dataset.start), colIndex(adcell.querySelector('.cal-adcells'), e.clientX, cells.length)));
      openForm({date: key}, null, {left: e.clientX, right: e.clientX, top: e.clientY, bottom: e.clientY});
    }
  });
  $('calDayList').addEventListener('click', (e) => {
    const row = e.target.closest('[data-task]');
    if (row) { const t = taskById(row.dataset.task); if (t) openDetails(t, row); return; }
    const create = e.target.closest('[data-create-on]');
    if (create) openForm({date: create.dataset.createOn}, create);
  });

  stage.addEventListener('submit', async (e) => {
    const form = e.target.closest('.cal-quickadd');
    if (!form) return;
    e.preventDefault();
    const text = form.text.value.trim();
    if (!text) return;
    form.text.disabled = true;
    try { await createTask({text}); live(`Added: ${text}`); toast('Task added.'); }
    catch (err) { showError(err.message || 'Could not add that task.'); }
    render();
    const input = stage.querySelector('.cal-quickadd input');
    if (input) input.focus();
  });

  // Arrow keys move between days in the month grid.
  stage.addEventListener('keydown', (e) => {
    const btn = e.target.closest('.cal-date');
    if (!btn || !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(e.key)) return;
    e.preventDefault();
    const delta = {ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7}[e.key];
    const next = addDays(parseIso(btn.dataset.date), delta);
    const {start, end} = rangeFor();
    state.anchor = next;
    lastFocus = {date: iso(next)};
    if (next < start || next > end) { goto(next, {quiet: true}); return; }
    state.mini = new Date(next.getFullYear(), next.getMonth(), 1);
    stage.querySelectorAll('.cal-date').forEach((b) => { b.tabIndex = b.dataset.date === iso(next) ? 0 : -1; });
    stage.querySelector(`.cal-date[data-date="${iso(next)}"]`).focus();
    lastFocus = null;
  });

  // ---------- header and sidebar controls ----------
  $('calToday').addEventListener('click', () => { goto(new Date()); });
  $('calPrev').addEventListener('click', () => step(-1));
  $('calNext').addEventListener('click', () => step(1));
  function setMode(mode) {
    if (mode === state.mode) return;
    state.mode = mode;
    store.set('mode', mode);
    closePop(false);
    state.loaded = false;
    state.tasks = [];
    render();
    load();
    live(mode === 'tasks' ? 'Showing your task list' : `Calendar, ${titleText()}`);
  }
  $('calMode').addEventListener('click', (e) => { const b = e.target.closest('[data-cal-mode]'); if (b) setMode(b.dataset.calMode); });
  $('calViews').addEventListener('click', (e) => { const b = e.target.closest('[data-cal-view]'); if (b) setView(b.dataset.calView); });
  $('calViewSelect').addEventListener('change', (e) => setView(e.target.value));
  $('calSettings').addEventListener('click', () => { if (pop && pop.kind === 'settings') closePop(true); else openSettings(); });
  const createFromHeader = (trigger) => () => openForm({date: iso(state.anchor)}, trigger);
  $('calCreate').addEventListener('click', createFromHeader($('calCreate')));
  $('calCreateTop').addEventListener('click', createFromHeader($('calCreateTop')));
  $('calSideToggle').addEventListener('click', () => {
    state.sideOpen = !state.sideOpen;
    store.set('side', state.sideOpen ? 'open' : 'closed');
    view.classList.toggle('side-closed', !state.sideOpen);
    $('calBackdrop').hidden = !(state.sideOpen && isNarrowOrTablet());
    renderHeader();
    setTimeout(render, reduceMotion() ? 0 : 260);
  });
  const isNarrowOrTablet = () => window.matchMedia('(max-width: 960px)').matches;
  $('calBackdrop').addEventListener('click', () => { state.sideOpen = false; $('calBackdrop').hidden = true; render(); });
  $('calMini').addEventListener('click', (e) => {
    const nav = e.target.closest('[data-mini]');
    if (nav) { state.mini = new Date(state.mini.getFullYear(), state.mini.getMonth() + Number(nav.dataset.mini), 1); renderMini(); return; }
    const day = e.target.closest('[data-date]');
    if (day) { goto(parseIso(day.dataset.date)); if (isNarrowOrTablet()) { state.sideOpen = false; $('calBackdrop').hidden = true; render(); } }
  });
  view.querySelector('.cal-side').addEventListener('change', (e) => {
    const t = e.target;
    if (t.dataset.filter === 'pending') state.filters.pending = t.checked;
    else if (t.dataset.filter === 'completed') state.filters.completed = t.checked;
    else if (t.dataset.filter === 'overdue') state.filters.overdueOnly = t.checked;
    else if (t.dataset.prio) { t.checked ? state.filters.priorities.add(t.dataset.prio) : state.filters.priorities.delete(t.dataset.prio); }
    else if (t.dataset.cat !== undefined) { t.checked ? state.filters.hiddenCategories.delete(t.dataset.cat) : state.filters.hiddenCategories.add(t.dataset.cat); }
    render();
  });
  $('calSearch').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(runSearch, 160); });
  $('calSearch').addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { $('calSearch').value = ''; $('calSearchResults').hidden = true; }
    if (e.key === 'Enter') { const first = $('calSearchResults')._found && $('calSearchResults')._found[0]; if (first) jumpToTask(first); }
    if (e.key === 'ArrowDown') { const f = $('calSearchResults').querySelector('.cal-result'); if (f) { e.preventDefault(); f.focus(); } }
  });
  $('calSearchResults').addEventListener('click', (e) => { const b = e.target.closest('[data-found]'); if (!b) return; const t = ($('calSearchResults')._found || []).find((x) => String(x.id) === b.dataset.found); if (t) jumpToTask(t); });
  $('calSearchResults').addEventListener('keydown', (e) => {
    const items = [...$('calSearchResults').querySelectorAll('.cal-result')], i = items.indexOf(document.activeElement);
    if (e.key === 'ArrowDown' && items[i + 1]) { e.preventDefault(); items[i + 1].focus(); }
    if (e.key === 'ArrowUp') { e.preventDefault(); (items[i - 1] || $('calSearch')).focus(); }
    if (e.key === 'Escape') { $('calSearchResults').hidden = true; $('calSearch').focus(); }
  });
  document.addEventListener('pointerdown', (e) => { if (!e.target.closest('.cal-search')) $('calSearchResults').hidden = true; });

  // ---------- keyboard shortcuts ----------
  document.addEventListener('keydown', (e) => {
    if (!isActive() || e.metaKey || e.ctrlKey || e.altKey) return;
    const tag = (e.target.tagName || '').toLowerCase();
    if (['input', 'textarea', 'select'].includes(tag) || e.target.isContentEditable) return;
    if (pop && pop.kind === 'form') return;
    const k = e.key.toLowerCase();
    if (state.mode === 'tasks' && 'tnjpkmwda'.includes(k) && k.length === 1) return;
    const map = {t: () => goto(new Date()), n: () => step(1), j: () => step(1), p: () => step(-1), k: () => step(-1), m: () => setView('month'), w: () => setView('week'), d: () => setView('day'), a: () => setView('agenda'), c: () => openForm({date: iso(state.anchor)}, $('calCreateTop')), '/': () => $('calSearch').focus()};
    if (map[k]) { e.preventDefault(); map[k](); }
  });

  // ---------- staying in step with the Tasks page ----------
  let refreshTimer = null;
  function refreshSoon() { clearTimeout(refreshTimer); refreshTimer = setTimeout(() => { if (isActive() && pending === 0) load(); }, 350); }
  // The Tasks page announces counts after every load; a change made elsewhere shows up here too.
  document.addEventListener('tasks:counts', () => { if (Date.now() - lastOwnChange > 2500) { allTasksCache = null; refreshSoon(); } });
  window.addEventListener('storage', (e) => { if (e.key === 'lifeInboxTasksSync') { allTasksCache = null; refreshSoon(); } });
  // a change made on Overview, Tasks or Organize in this tab
  document.addEventListener('tasks:changed', (e) => { if (e.detail && e.detail.source === 'app') { allTasksCache = null; miniHeat = {key: '', counts: {}}; refreshSoon(); } });
  window.addEventListener('focus', refreshSoon);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshSoon(); });

  let lastActive = false;
  function onViewChange() {
    const active = isActive();
    if (active && !lastActive) {
      state.selectedDay = state.selectedDay || null;
      render();
      fitHeight();
      requestAnimationFrame(() => { fitHeight(); render(); });
      load();
    } else if (!active) closePop(false);
    lastActive = active;
  }
  new MutationObserver(onViewChange).observe(view, {attributes: true, attributeFilter: ['hidden']});
  window.addEventListener('hashchange', () => setTimeout(onViewChange, 0));

  let resizeTimer = null;
  const ro = new ResizeObserver(() => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      if (!isActive() || state.view !== 'month') return;
      const weeks = (diffDays(rangeFor().start, rangeFor().end) + 1) / 7;
      if (String(isNarrow() ? 0 : monthMaxRows(weeks)) !== stage.dataset.maxRows) render();
    }, 120);
  });
  ro.observe(stage);
  window.matchMedia('(max-width: 720px)').addEventListener('change', () => render());
  if (isNarrowOrTablet()) state.sideOpen = false;
  // Crossing between a phone/tablet and a desktop width: the sidebar is a drawer on small screens, a column on wide ones.
  window.matchMedia('(max-width: 960px)').addEventListener('change', () => {
    state.sideOpen = isNarrowOrTablet() ? false : store.get('side', 'open') !== 'closed';
    $('calBackdrop').hidden = true;
    render();
  });

  markButtons(view);
  onViewChange();
})();
