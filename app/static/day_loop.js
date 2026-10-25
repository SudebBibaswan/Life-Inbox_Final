'use strict';
(() => {
  const byId = (id) => document.getElementById(id);
  let data = {sessions: [], email: {}}, loading = false;
  function node(tag, text, className) {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  }
  function action(text, fn, className = 'secondary') {
    const element = node('button', text, className); element.type = 'button'; element.addEventListener('click', fn); return element;
  }
  function field(text, input) { const label = node('label', text, 'focus-field'); label.append(input); return label; }
  function input(type, value, max) { const element = node('input'); element.type = type; element.value = value; if (max) element.maxLength = max; return element; }
  function tell(message) { byId('dayLoopStatus').textContent = message; }
  async function request(path, method = 'GET', body) {
    const response = await fetch('/api/day' + path, {method, ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {})});
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Check the times, lengths and fields, then try again.');
    return result;
  }
  function dateInput(date) { return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`; }
  function clockInput(date) { return `${String(date.getHours()).padStart(2, '0')}:${String(date.getMinutes()).padStart(2, '0')}`; }
  function displayTime(value, zone) {
    return LifeInboxTime.format(value, zone);
  }
  async function refresh(forceRender = false) {
    if (loading) return;
    loading = true;
    try {
      data = await request('');
      if (forceRender === true || !byId('workSessions').querySelector('.session-editor')) renderSessions();
      const email = data.email;
      byId('dayDeliveryStatus').textContent = email.provider === 'brevo' ?
        (email.server_configured && email.enabled ? 'Brevo reminders enabled · verify the provider in Email reminders. Approve email per session; the server must stay running.' : 'Brevo is paused or needs configuration. Open Email reminders.') :
        'Session reminders are in-app. Set up Brevo in Email reminders for optional emails, or export a calendar alarm. Nothing is sent just by planning.';
    } catch (error) { tell(error.message); }
    finally { loading = false; }
  }
  function openPlanner() {
    const root = byId('dayPlanEditor'); root.hidden = false; root.replaceChildren(); tell('');
    const form = node('form'); form.id = 'dayPlanForm';
    const next = new Date(Date.now() + 15 * 60000);
    const date = input('date', dateInput(next)); date.required = true;
    const time = input('time', clockInput(next)); time.required = true;
    const zone = input('text', Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC', 80); zone.required = true;
    const minutes = input('number', byId('dailyLoop').dataset.defaultMinutes || '30'); minutes.min = '10'; minutes.max = '180'; minutes.required = true;
    const energy = node('select');
    for (const [value, title] of [['low', 'Low · small starts'], ['steady', 'Steady'], ['high', 'Plenty of energy']]) { const option = node('option', title); option.value = value; energy.append(option); }
    energy.value = byId('dailyLoop').dataset.defaultEnergy || 'steady';
    const context = node('textarea'); context.rows = 2; context.maxLength = 700; context.placeholder = 'Classes until 4, tired today. I want to make progress on the assignment.';
    context.value = byId('dailyLoop').dataset.priorityNote || '';
    form.append(field('Date', date), field('Start of my free window', time), field('Timezone', zone), field('Minutes I actually have', minutes), field('My energy', energy), field('Anything to keep in mind? (optional)', context),
      node('p', 'Set your free time explicitly above. Context helps AI suggest steps when connected; it does not read your calendar or automatically detect busy times.', 'muted'));
    const preview = node('button', 'Suggest a small plan', 'primary'); preview.type = 'submit';
    const output = node('div'); output.id = 'dayPlanPreview';
    const controls = node('div', undefined, 'card-actions'); controls.append(preview, action('Close planner', () => { root.hidden = true; root.replaceChildren(); })); form.append(controls);
    // Changing the window invalidates the previous preview.
    form.addEventListener('input', () => output.replaceChildren());
    form.addEventListener('submit', async (event) => {
      event.preventDefault(); preview.disabled = true; output.replaceChildren(node('p', 'Preparing an editable plan…')); tell('');
      try {
        const result = await request('/preview', 'POST', {day: date.value, start_time: time.value,
          timezone_name: zone.value, available_minutes: Number(minutes.value), energy: energy.value, context: context.value});
        renderPreview(output, result);
      } catch (error) { output.replaceChildren(node('p', error.message, 'error')); }
      finally { preview.disabled = false; }
    });
    root.append(form, output); date.focus();
  }
  function renderPreview(root, plan) {
    root.replaceChildren(node('p', plan.notice, 'muted'));
    if (!plan.blocks.length) {
      root.append(node('p', 'No ready, unscheduled commitments. Confirm a suggestion first. If a session slipped, move it below. Waiting and blocked plans are left out.'),
        action('Review my commitments', () => { document.querySelector('[data-filter="proposed"]').click(); byId('dayPlanEditor').hidden = true; })); return;
    }
    const editors = [];
    for (const block of plan.blocks) {
      const card = node('article', undefined, 'session-card');
      const include = input('checkbox', ''); include.checked = true;
      const chosen = node('label', undefined, 'consent-label'); chosen.append(include, document.createTextNode(block.title));
      const first = node('textarea'); first.value = block.first_step; first.maxLength = 500; first.rows = 2; first.required = true;
      const length = input('number', block.minutes); length.min = '5'; length.max = '90'; length.required = true;
      const resource = input('url', block.resource_url || '', 2000); resource.placeholder = 'https://…';
      const stamp = node('p', undefined, 'muted');
      const email = input('checkbox', '');
      const consent = node('label', undefined, 'consent-label'); consent.append(email, document.createTextNode('Email me at this session time (optional). Uses my configured email provider and privacy setting.'));
      const details = node('details'); details.append(node('summary', 'Suggested steps'));
      const list = node('ol'); for (const step of block.steps) list.append(node('li', step)); details.append(list);
      card.append(chosen, stamp, field('A first step I can actually start', first), field('Minutes for this session', length),
        field('Link to the material (optional)', resource), details, consent);
      if (block.resume.next_step) card.append(node('p', 'Resuming from your saved next step. Your words take priority.', 'muted'));
      root.append(card); editors.push({block, include, first, length, email, stamp, resource});
    }
    const total = node('p', undefined, 'muted');
    function collect() {
      let cursor = new Date(plan.window_start).getTime(); const blocks = [];
      for (const editor of editors) {
        editor.stamp.textContent = editor.include.checked ? `${displayTime(cursor, plan.timezone_name)} · ${plan.timezone_name}` : 'Not included';
        if (!editor.include.checked) continue;
        const minutes = Number(editor.length.value);
        blocks.push({commitment_id: editor.block.commitment_id, starts_at: new Date(cursor).toISOString(), minutes,
          first_step: editor.first.value, email_reminder: editor.email.checked, resource_url: editor.resource.value});
        cursor += ((Number.isFinite(minutes) && minutes >= 5 && minutes <= 90 ? minutes : 0) + 5) * 60000;
      }
      const used = blocks.length ? (cursor - new Date(plan.window_start).getTime()) / 60000 - 5 : 0;
      total.textContent = `${used} of ${plan.available_minutes} minutes, including five-minute gaps. Deadlines do not change. Nothing is saved or sent until you approve.`;
      return blocks;
    }
    root.addEventListener('input', collect); collect();
    const approve = action('Approve these sessions', async () => {
      approve.disabled = true; tell('');
      try {
        const saved = await request('/confirm', 'POST', {window_start: plan.window_start, timezone_name: plan.timezone_name,
            available_minutes: plan.available_minutes, blocks: collect()});
        if (saved.verification && saved.verification.status !== 'verified') throw new Error(saved.verification.reason);
        byId('dayPlanEditor').hidden = true; byId('dayPlanEditor').replaceChildren();
        tell('Sessions saved. Start one below, or export its calendar reminder.'); await refresh();
      } catch (error) { tell(error.message); approve.disabled = false; }
    }, 'primary');
    root.append(total, approve);
  }
  function renderSessions() {
    const root = byId('workSessions'); root.replaceChildren();
    const open = data.sessions.filter((s) => !['done', 'skipped'].includes(s.state) && s.commitment_status === 'open')
      .sort((a, b) => a.starts_at.localeCompare(b.starts_at));
    if (!open.length) { root.append(node('p', 'No work sessions waiting. Plan a small window when it would help.', 'muted')); return; }
    for (const session of open) {
      const card = node('article', undefined, 'session-card'); card.dataset.sessionId = session.id;
      const late = session.state === 'planned' && new Date(session.starts_at) < new Date(data.now);
      const note = session.progress || {};
      card.append(node('p', `${session.state === 'active' ? 'Working' : session.state === 'paused' ? 'Ready to resume' : late ? 'Time passed · make a new plan' : 'Planned'} · ${displayTime(session.starts_at, session.timezone_name)} · ${session.timezone_name} · ${session.minutes} min`, 'muted'),
        node('h3', session.title), node('p', 'Next: ' + (note.next_step || session.first_step)));
      if (note.stopped_after) card.append(node('p', 'Last time: ' + note.stopped_after, 'muted'));
      if (note.updated_at) card.append(node('p', 'Progress saved · ' + LifeInboxTime.format(note.updated_at), 'muted'));
      if (note.resource_url) { const link = node('a', 'Open my saved material ↗', 'source-link'); link.href = note.resource_url; link.target = '_blank'; link.rel = 'noopener noreferrer'; card.append(link); }
      card.append(node('p', !session.ready ? 'This commitment is now blocked. Review it before starting.' : session.email_reminder ?
        (data.email.provider === 'brevo' ? 'Email requested · Brevo sends when due or catches up after server downtime. Check Email reminders for status.' : 'Email requested · enable Brevo in Email reminders before scheduled emails can send.') :
        'In-app session · email not requested. Calendar export is available.', 'muted'));
      const controls = node('div', undefined, 'card-actions');
      if (session.ready && session.state !== 'active') controls.append(action('Start this step', () => changeSession(session, 'start'), 'primary'));
      controls.append(action('Save where I stopped', () => checkpoint(card, session)),
        action('Move / shorten session', () => moveSession(card, session)),
        action('Mark whole plan done', () => finishSession(card, session)),
        action('Skip session', () => changeSession(session, 'skip')));
      if (session.source_item_id) controls.append(action('View original thought', () => document.dispatchEvent(new CustomEvent('lifeInbox:source', {detail: session.source_item_id}))));
      const calendar = node('a', 'Download calendar alarm', 'source-link'); calendar.href = `/api/day/sessions/${session.id}/calendar`; calendar.download = `life-work-${session.id}.ics`;
      controls.append(calendar); card.append(controls, node('p', 'Calendar file only: import it and check notifications. Moving this session will not update an imported event.', 'muted'));
      root.append(card);
    }
  }
  async function changeSession(session, actionName, extra = {}) {
    try {
      const saved = await request(`/sessions/${session.id}`, 'PATCH', {action: actionName, expected_version: session.updated_at, ...extra});
      if (saved.verification && saved.verification.status !== 'verified') throw new Error(saved.verification.reason);
      tell(actionName === 'done' ? 'Plan completed. Your progress note is saved.' : actionName === 'start' ? 'Ready. Work on the next step above; save where you stop.' : 'Saved. Your deadline has not changed.');
      await refresh(true); document.dispatchEvent(new Event('lifeInbox:workChanged')); return true;
    } catch (error) { tell(error.message); return false; }
  }
  function checkpoint(card, session) {
    card.querySelector('.session-editor')?.remove();
    const form = node('form', undefined, 'session-editor'); const note = session.progress || {};
    const stopped = node('textarea'); stopped.maxLength = 1000; stopped.value = note.stopped_after || ''; stopped.rows = 2;
    const next = node('textarea'); next.maxLength = 500; next.value = note.next_step || session.first_step; next.rows = 2; next.required = true;
    const link = input('url', note.resource_url || '', 2000); link.placeholder = 'https://…';
    const save = node('button', 'Save & pause session', 'primary'); save.type = 'submit';
    form.append(field('What did I finish?', stopped), field('Exactly what should I do next?', next), field('Link to the material (optional)', link), save);
    form.addEventListener('submit', async (event) => { event.preventDefault(); save.disabled = true;
      const saved = await changeSession(session, 'pause', {progress: {stopped_after: stopped.value, next_step: next.value, resource_url: link.value}});
      if (!saved) save.disabled = false;
    }); card.append(form); stopped.focus();
  }
  function finishSession(card, session) {
    card.querySelector('.session-editor')?.remove();
    const review = node('div', undefined, 'session-editor');
    review.append(node('p', 'This completes the whole commitment, not just this work session. Any unsaved text in this card will not be saved.'),
      action('Yes, the whole plan is finished', () => changeSession(session, 'done'), 'primary'), action('Keep working', () => review.remove())); card.append(review);
  }
  function moveSession(card, session) {
    card.querySelector('.session-editor')?.remove();
    const form = node('form', undefined, 'session-editor');
    const next = new Date(Date.now() + 30 * 60000);
    const when = input('datetime-local', dateInput(next) + 'T' + clockInput(next)); when.required = true;
    const minutes = input('number', Math.min(10, session.minutes)); minutes.min = '5'; minutes.max = '90'; minutes.required = true;
    const save = node('button', 'Save new session time', 'primary'); save.type = 'submit';
    form.append(field('New time in this browser’s timezone', when), field('Minutes I can manage', minutes),
      node('p', `Browser timezone: ${Intl.DateTimeFormat().resolvedOptions().timeZone}. Moving changes this session only. Its existing email opt-in stays in place.`, 'muted'), save);
    form.addEventListener('submit', async (event) => { event.preventDefault(); save.disabled = true;
      const saved = await changeSession(session, 'move', {starts_at: new Date(when.value).toISOString(), minutes: Number(minutes.value)});
      if (!saved) save.disabled = false;
    }); card.append(form); when.focus();
  }
  byId('openDayPlan').addEventListener('click', openPlanner);
  document.addEventListener('lifeInbox:commitments', refresh);
})();
