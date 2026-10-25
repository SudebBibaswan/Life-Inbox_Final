'use strict';
(() => {
  const $ = id => document.getElementById(id), text = $('messageText'), help = $('writingHelp');
  let timer, generation = 0, controller, composing = false, lastLive = 0, undo = null, loadingHome = false;
  const categories = [['work', 'Work'], ['study', 'Study'], ['personal', 'Personal'], ['ideas', 'Ideas'], ['admin', 'Life admin']];
  function el(tag, value, cls) { const n = document.createElement(tag); if (value !== undefined) n.textContent = value; if (cls) n.className = cls; return n; }
  function button(label, action, cls = 'secondary') { const n = el('button', label, cls); n.type = 'button'; n.addEventListener('click', action); return n; }
  function label(title, input) { const n = el('label', title, 'focus-field'); n.append(input); return n; }
  function say(message) { help.hidden = false; help.replaceChildren(el('p', message, 'muted')); }
  async function api(path, method = 'GET', body, signal) {
    const response = await fetch('/api/writing' + path, {method, signal, ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {})});
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Check the fields and try again.');
    return result;
  }
  function dialog(title) { $('dialogTitle').textContent = title; const root = $('dialogContent'); root.replaceChildren(); if (!$('detailDialog').open) $('detailDialog').showModal(); return root; }
  function changeDraft(snapshot, updated) {
    if (text.value !== snapshot) { say('Your draft changed. Check it again for fresh suggestions.'); return; }
    undo = {before: snapshot, after: updated}; text.value = updated;
    text.dispatchEvent(new Event('input')); text.focus();
    say('Applied to your draft only. Nothing has been saved.'); addUndo();
  }
  function addUndo() {
    if (undo && text.value === undo.after) help.append(button('Undo writing change', () => {
      const previous = undo.before; undo = null; text.value = previous; text.dispatchEvent(new Event('input')); text.focus(); say('Restored your previous wording.');
    }));
  }
  function render(result, snapshot) {
    help.hidden = false; help.replaceChildren(el('p', result.notice, 'muted'));
    for (const issue of result.issues) {
      const row = el('div', undefined, 'writing-issue');
      row.append(el('p', `${issue.original} → ${issue.replacement}`), el('small', issue.explanation),
        button('Use this correction', () => changeDraft(snapshot, snapshot.replace(issue.original, issue.replacement)))); help.append(row);
    }
    if (result.rewrite && result.rewrite !== snapshot) {
      const detail = el('details'); detail.append(el('summary', 'A clearer version to review'), el('p', result.rewrite),
        button('Use this version', () => changeDraft(snapshot, result.rewrite))); help.append(detail);
    }
    if (result.continuation) {
      const row = el('div', undefined, 'writing-issue'); row.append(el('p', 'Possible continuation: ' + result.continuation),
        button('Add this wording', () => changeDraft(snapshot, snapshot + result.continuation))); help.append(row);
    }
    if (!$('captureCategoryField').hidden) {
      help.append(el('p', result.category_reason, 'muted'));
      if (result.category) help.append(button(`Choose ${categories.find(([key]) => key === result.category)?.[1] || result.category}`, () => {
        if (text.value !== snapshot) { say('Your draft changed. Check again before choosing a category.'); return; }
        $('captureCategory').value = result.category;
        say(`Selected ${result.category}. Save the thought when ready, or change the category above.`);
      }));
    }
    if (result.question) help.append(el('p', result.question, 'writing-question'));
    for (const note of result.related) help.append(button('Possibly related: ' + note.excerpt.slice(0, 90), () => {
      document.dispatchEvent(new CustomEvent('lifeInbox:source', {detail: note.item_id}));
    }, 'source-link'));
    addUndo();
    help.append(button('Dismiss hints', () => { help.hidden = true; generation++; controller?.abort(); }));
  }
  async function check(live = false) {
    clearTimeout(timer);
    const snapshot = text.value;
    if (snapshot.trim().length < 3 || composing) { help.hidden = true; return; }
    const version = ++generation; controller?.abort(); controller = new AbortController();
    if (live) { lastLive = Date.now(); say('Reviewing your draft with AI…'); }
    try {
      const result = await api('/check', 'POST', {text: snapshot, live, consent: live}, controller.signal);
      if (version !== generation || text.value !== snapshot) return;
      render(result, snapshot);
    } catch (error) { if (error.name !== 'AbortError' && version === generation) say(error.message); }
  }
  function inputChanged() {
    clearTimeout(timer); generation++; controller?.abort(); help.hidden = true;
    if (undo && text.value !== undo.after) undo = null;
    if (composing || text.value.trim().length < 3 || text.value.length > 2000) return;
    timer = setTimeout(() => check($('autoWriting').checked && Date.now() - lastLive >= 5000), $('autoWriting').checked ? 1600 : 700);
  }
  text.addEventListener('input', inputChanged);
  text.addEventListener('compositionstart', () => { composing = true; clearTimeout(timer); generation++; controller?.abort(); });
  text.addEventListener('compositionend', () => { composing = false; inputChanged(); });
  $('autoWriting').addEventListener('change', inputChanged);
  $('checkWriting').addEventListener('click', () => {
    if ($('autoWriting').checked) { check(true); return; }
    const root = dialog('Review this draft with AI?');
    root.append(el('p', 'This sends the current unsaved draft, your selected preferences and up to two related saved excerpts to your connected AI provider. API use may be billed. Nothing is saved or changed automatically.'),
      button('Allow this writing check', () => { $('detailDialog').close(); check(true); }, 'primary'),
      button('Keep it local', () => { $('detailDialog').close(); check(false); }));
  });
  document.addEventListener('lifeInbox:draftSaved', () => { clearTimeout(timer); generation++; controller?.abort(); help.hidden = true; undo = null; });
  document.addEventListener('lifeInbox:intent', () => { generation++; controller?.abort(); help.hidden = true; });
  document.addEventListener('lifeInbox:category', event => {
    const {itemId, category} = event.detail, root = dialog('Where would you look for this note?');
    const select = el('select');
    for (const [value, title] of categories) { const option = el('option', title); option.value = value; select.append(option); }
    select.value = category || 'personal';
    root.append(el('p', 'Your category is kept separate from AI analysis. Similar confirmed choices can help future suggestions when category learning is enabled.'), label('My category', select));
    const status = el('p'); status.setAttribute('role', 'status');
    const save = button('Save my category', async () => {
      save.disabled = true;
      try {
        const result = await api(`/notes/${itemId}/category`, 'PUT', {category: select.value});
        document.dispatchEvent(new CustomEvent('lifeInbox:categorySaved', {detail: result})); $('detailDialog').close();
      } catch (error) { status.textContent = error.message; save.disabled = false; }
    }, 'primary'); root.append(status, save);
  });
  function setDefaults(profile) {
    const prefs = profile.preferences;
    $('dailyLoop').dataset.defaultMinutes = prefs.default_minutes; $('dailyLoop').dataset.defaultEnergy = prefs.default_energy;
    $('dailyLoop').dataset.priorityNote = prefs.priority_note;
    if (prefs.display_timezone) LifeInboxTime.setTimezone(prefs.display_timezone);
  }
  async function openProfile() {
    const root = dialog('What helps me'); root.append(el('p', 'Loading your choices…'));
    try {
      const profile = await api('/profile'), prefs = profile.preferences; root.replaceChildren(el('p', profile.explanation, 'muted'));
      const form = el('form'); form.id = 'personalizationForm';
      const minutes = el('input'); minutes.type = 'number'; minutes.min = 10; minutes.max = 180; minutes.value = prefs.default_minutes; minutes.required = true;
      const energy = el('select'), style = el('select');
      for (const value of ['low', 'steady', 'high']) { const option = el('option', value); option.value = value; energy.append(option); } energy.value = prefs.default_energy;
      for (const value of ['plain', 'concise', 'warm']) { const option = el('option', value); option.value = value; style.append(option); } style.value = prefs.writing_style;
      const goal = el('textarea'); goal.maxLength = 500; goal.value = prefs.priority_note; goal.rows = 2;
      const zone = el('input'); zone.value = prefs.display_timezone || ''; zone.maxLength = 80; zone.placeholder = 'Workspace default (UTC unless configured)';
      const learn = el('input'); learn.type = 'checkbox'; learn.checked = prefs.learn_categories;
      const learnLabel = el('label', undefined, 'consent-label'); learnLabel.append(learn, document.createTextNode('Suggest categories from similar notes I classified.'));
      const status = el('p'); status.setAttribute('role', 'status');
      const save = el('button', 'Save my preferences', 'primary'); save.type = 'submit';
      form.append(label('Usual free-window minutes', minutes), label('Default energy (change it any day)', energy), label('AI writing style', style), label('What should planning keep in mind?', goal), label('Display timezone (e.g. Asia/Kolkata)', zone), learnLabel, status, save);
      if (profile.pattern) form.append(el('p', profile.pattern.reason, 'muted'), button(`Try ${profile.pattern.suggested_minutes} minutes as my default`, () => { minutes.value = profile.pattern.suggested_minutes; status.textContent = 'Selected. Save to make it your default.'; }));
      form.addEventListener('submit', async event => {
        event.preventDefault(); save.disabled = true;
        try { const result = await api('/profile', 'PUT', {default_minutes: Number(minutes.value), default_energy: energy.value,
          writing_style: style.value, priority_note: goal.value, learn_categories: learn.checked, display_timezone: zone.value.trim() || null});
          const settings = await fetch('/api/assistant/settings').then(r => r.json());
          LifeInboxTime.setTimezone(settings.display_timezone || settings.timezone); setDefaults(result); status.textContent = 'Saved. These are defaults, not rules about you.'; }
        catch (error) { status.textContent = error.message; }
        finally { save.disabled = false; }
      });
      root.append(form, el('p', `${profile.category_examples} recent category examples. No personality or health profile is created.`, 'muted'),
        button('Reset preferences and category learning', () => {
          const confirm = el('div', undefined, 'dialog-warning');
          confirm.append(el('p', 'This removes your preferences and confirmed category labels. Your notes, commitments and resume notes remain.'),
            button('Yes, reset these choices', async () => { try { setDefaults(await api('/profile', 'DELETE')); await openProfile(); } catch (error) { status.textContent = error.message; } })); root.append(confirm);
        }));
    } catch (error) { root.replaceChildren(el('p', error.message)); }
  }
  $('openPersonalization').addEventListener('click', openProfile);
  async function refreshHome() {
    if (loadingHome) return; loadingHome = true;
    const results = await Promise.allSettled([api('/next'), api('/profile')]);
    if (results[1].status === 'fulfilled') setDefaults(results[1].value);
    if (results[0].status === 'fulfilled') {
      const next = results[0].value, root = $('nextAction'); root.hidden = false;
      root.closest('.next-action-details').hidden = false;
      root.replaceChildren(el('p', 'A USEFUL PLACE TO PICK UP', 'eyebrow'), el('h2', next.title), el('p', next.next_step), el('p', next.reason, 'muted'), button(next.label, () => {
        if (next.action === 'capture') { text.focus(); return; }
        location.hash = 'today';
        if (next.action === 'plan') $('openDayPlan').click();
        else setTimeout(() => document.querySelector(`[data-session-id="${Number(next.session_id)}"]`)?.scrollIntoView({block: 'center'}), 0);
      }, 'primary'), button('What helps me', openProfile, 'source-link'));
    }
    loadingHome = false;
  }
  document.addEventListener('lifeInbox:commitments', refreshHome);
})();
