// ---- Copilot: say (or type) what you want, and it is done ----
// "Kal badminton khelne jana hai, iska note aur task banao", "Remind me at 5pm to call Papa",
// "Mera Goa ka note kholo", "Tasks kholo", or any question for Ask. The server understands and acts
// (/api/copilot); this file listens, shows what was heard, and shows what was done (with Undo).
(() => {
  const orb = document.getElementById('copOrb');
  const panel = document.getElementById('copPanel');
  if (!orb || !panel) return;
  const log = document.getElementById('copLog');
  const body = document.getElementById('copBody');
  const hello = document.getElementById('copHello');
  const live = document.getElementById('copLive');
  const heard = document.getElementById('copHeard');
  const form = document.getElementById('copForm');
  const input = document.getElementById('copText');
  const mic = document.getElementById('copMic');
  const speakToggle = document.getElementById('copSpeak');
  const history = [];  // the conversation so far, so "move that to Friday" knows what "that" is
  let listening = false;
  let busy = false;
  let closing = 0;

  const safe = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const remember = (role, text, ref) => {
    history.push(ref ? {role, text: String(text).slice(0, 600), ref} : {role, text: String(text).slice(0, 600)});
    while (history.length > 12) history.shift();
  };
  const store = (key, value) => { try { localStorage.setItem(key, value); } catch { /* not kept */ } };
  const read = key => { try { return localStorage.getItem(key); } catch { return null; } };

  // Read replies aloud (on unless turned off); only for things you said, not things you typed
  let speakOn = read('lifeInboxCopilotSpeak') !== '0';
  const paintSpeak = () => { speakToggle.setAttribute('aria-pressed', String(speakOn)); speakToggle.classList.toggle('is-off', !speakOn); };
  paintSpeak();
  speakToggle.addEventListener('click', () => { speakOn = !speakOn; store('lifeInboxCopilotSpeak', speakOn ? '1' : '0'); paintSpeak(); if (!speakOn) window.speechSynthesis?.cancel(); });
  const speak = text => {
    if (!speakOn || !window.speechSynthesis || !text) return;
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(String(text).replace(/[“”"]/g, ''));
    u.lang = 'en-IN'; u.rate = 1.02; u.pitch = 1;
    window.speechSynthesis.speak(u);
  };

  // ---- Open and close: the panel grows out of the orb, and listening starts at once ----
  function open({listen = true} = {}) {
    clearTimeout(closing);
    panel.hidden = false;
    panel.classList.remove('is-leaving');
    void panel.offsetWidth;
    panel.classList.add('is-open');
    orb.classList.add('is-hidden');
    orb.setAttribute('aria-expanded', 'true');
    greet();
    input.placeholder = PLACEHOLDERS[Math.floor(Math.random() * PLACEHOLDERS.length)];
    if (!panel.classList.contains('has-turns')) paintQuick();
    if (listen) startListening(); else input.focus({preventScroll: true});
  }
  function close() {
    stopListening(true);
    window.speechSynthesis?.cancel();
    panel.classList.remove('is-open');
    panel.classList.add('is-leaving');
    orb.classList.remove('is-hidden');
    orb.setAttribute('aria-expanded', 'false');
    closing = setTimeout(() => {
      panel.hidden = true;
      panel.classList.remove('is-leaving');
      // The quick bar starts clean next time; the full view keeps its conversation
      if (!panel.classList.contains('is-expanded')) { log.innerHTML = ''; panel.classList.remove('has-turns'); hello.hidden = false; }
    }, 260);
  }
  const isOpen = () => !panel.hidden && panel.classList.contains('is-open');
  orb.addEventListener('click', () => open());
  document.getElementById('copClose').addEventListener('click', close);
  document.addEventListener('keydown', event => {
    if ((event.metaKey || event.ctrlKey) && !event.shiftKey && !event.altKey && event.key.toLowerCase() === 'j') {
      event.preventDefault();
      isOpen() ? close() : open();
    } else if (event.key === 'Escape' && isOpen() && !document.querySelector('.note-sheet, .pick-layer')) {
      close();
    }
  });

  async function greet() {
    if (log.children.length) return;
    try {
      const me = await fetch('/api/auth/me').then(r => (r.ok ? r.json() : null));
      const name = String((me && me.display_name) || '').trim();
      const first = name && name !== 'Local Owner' ? name.split(/\s+/)[0] : '';
      document.getElementById('copHi').textContent = first ? `Hi ${first}, how can I help?` : 'How can I help?';
    } catch { /* the plain greeting stays */ }
  }

  // ---- Listening (voice.js does the work; you decide when you're done) ----
  const V = window.LifeInboxVoice;
  const foot = document.getElementById('copFoot');
  const bars = [...panel.querySelectorAll('.cop-bars i')];
  const clock = document.getElementById('copClock');
  const paintClock = ms => { const t = Math.floor(ms / 1000); clock.textContent = `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`; };
  let session = null;
  V.ready.then(() => {
    const m = V.mode();
    if (!m) { mic.disabled = true; mic.title = 'Voice is not available here. Type instead.'; foot.textContent = 'Voice is not set up here. Typing works.'; }
    else if (m === 'server') foot.textContent = V.engine() === 'local' ? 'Your voice stays on this computer.' : 'Voice is turned into text by OpenAI, then deleted.';
    else foot.textContent = 'Your browser turns voice into text.';
  });

  function setListening(on) {
    listening = on;
    panel.classList.toggle('is-listening', on);
    mic.classList.toggle('is-on', on);
    mic.setAttribute('aria-label', on ? 'Done speaking' : 'Speak');
    if (!on) { bars.forEach(b => { b.style.transform = ''; }); panel.classList.remove('is-css-bars'); }
  }
  async function startListening() {
    if (listening || busy || session) return;
    await V.ready;
    if (!V.mode()) { input.focus({preventScroll: true}); return; }
    window.speechSynthesis?.cancel();
    heard.textContent = 'Listening…';
    paintClock(0);
    setListening(true);
    try {
      session = await V.start({
        silenceMs: 1500,  // you pause, it understands: no Done button needed
        onLevel: level => bars.forEach((b, i) => { b.style.transform = `scaleY(${(0.22 + level * [0.55, 0.85, 1, 0.85, 0.55][i] * 0.78).toFixed(3)})`; }),
        onTime: (ms, heardAny) => { paintClock(ms); if (!heardAny && ms > 8000) heard.textContent = 'Can’t hear you. Check your mic.'; else if (V.mode() === 'server') heard.textContent = 'Listening…'; },
        onWords: (finalText, interim) => { heard.innerHTML = finalText || interim ? `${safe(finalText)}<span class="cop-interim">${safe(interim)}</span>` : 'Listening…'; },
        onWorking: () => { setListening(false); panel.classList.add('is-understanding'); heard.textContent = 'Understanding…'; },
        onError: message => note(message),
      });
      if (session.mode === 'browser') panel.classList.add('is-css-bars');
    } catch (err) {
      session = null;
      setListening(false);
      note(err.message);
      return;
    }
    const words = await session.result;
    session = null;
    setListening(false);
    panel.classList.remove('is-understanding');
    if (words) send(words, {spoken: true});
    else if (words === '') note('I couldn’t make out the words. Try again, or type it.');
  }
  function stopListening(cancel) {
    if (!session) return;
    if (cancel) session.cancel(); else session.done();
  }
  mic.addEventListener('click', () => (listening ? stopListening(false) : startListening()));
  // You decide when you are done: Done works out what you said; × throws it away
  document.getElementById('copDone').addEventListener('click', () => stopListening(false));
  document.getElementById('copCancel').addEventListener('click', () => { stopListening(true); heard.textContent = ''; });

  // ---- The quick bar: small by default (one line to write or say), the full conversation one tap away ----
  const quick = document.getElementById('copQuick');
  const expandBtn = document.getElementById('copExpand');
  const PLACEHOLDERS = ['Write or say anything…', 'Remind me at 5pm to call Papa', 'Add a task for tomorrow', 'What is due today?', 'Open my Goa notes'];
  const setExpanded = on => {
    panel.classList.toggle('is-expanded', on);
    expandBtn.setAttribute('aria-pressed', String(on));
    expandBtn.setAttribute('aria-label', on ? 'Back to the quick bar' : 'Show the full conversation');
    if (on) scrollDown();
  };
  expandBtn.addEventListener('click', () => setExpanded(!panel.classList.contains('is-expanded')));

  // Suggestions that come from your own day, not a fixed list
  async function paintQuick() {
    const chips = [];
    try {
      const w = await fetch('/api/home/workload').then(r => (r.ok ? r.json() : null));
      const c = (w && w.briefing && w.briefing.counts) || {};
      const next = ((w && w.briefing && w.briefing.focus) || [])[0];
      if (c.overdue) chips.push(`Reschedule my ${c.overdue} overdue ${c.overdue === 1 ? 'task' : 'tasks'}`);
      if (c.today) chips.push('What is due today?');
      else if (next) chips.push(`I finished ${next.text}`.slice(0, 60));
      chips.push('Plan my day');
    } catch { /* the fixed suggestions below are enough */ }
    if (chips.length < 2) chips.push('Remind me at 5pm to call Papa');
    quick.innerHTML = chips.slice(0, 3).map(c => `<button type="button" class="ghost cop-chip">${safe(c)}</button>`).join('');
  }
  quick.addEventListener('click', event => {
    const chip = event.target.closest('.cop-chip');
    if (chip) send(chip.textContent.trim(), {spoken: false});
  });

  // Typing means you want to type: stop listening
  input.addEventListener('input', () => { if (listening) stopListening(true); });
  // Up arrow brings back what you last said, to fix it or send it again
  let lastSent = read('lifeInboxCopilotLast') || '';
  input.addEventListener('keydown', event => {
    if (event.key === 'ArrowUp' && !input.value && lastSent) { event.preventDefault(); input.value = lastSent; input.setSelectionRange(lastSent.length, lastSent.length); }
  });
  // Outside click puts the quick bar away (never while it is listening or working, never in the full view)
  document.addEventListener('pointerdown', event => {
    if (!isOpen() || panel.classList.contains('is-expanded') || listening || busy) return;
    if (panel.contains(event.target) || orb.contains(event.target) || event.target.closest('.note-sheet, .pick-layer')) return;
    close();
  }, true);

  // ---- Sending, and showing what happened ----
  form.addEventListener('submit', event => {
    event.preventDefault();
    const text = input.value.trim();
    if (text.length < 2) return;
    input.value = '';
    send(text, {spoken: false});
  });
  document.getElementById('copTry').addEventListener('click', event => {
    const chip = event.target.closest('.cop-chip');
    if (chip) send(chip.textContent.trim(), {spoken: false});
  });

  const scrollDown = () => requestAnimationFrame(() => body.scrollTo({top: body.scrollHeight, behavior: 'smooth'}));
  function note(text) {
    const row = document.createElement('div');
    row.className = 'cop-turn cop-note';
    row.textContent = text;
    log.append(row);  // a short note (mic blocked, nothing heard) leaves the suggestions in place
    scrollDown();
  }

  async function send(text, {spoken}) {
    if (busy) return;
    busy = true;
    hello.hidden = true;
    panel.classList.add('has-turns');
    lastSent = text; store('lifeInboxCopilotLast', text);
    const you = document.createElement('div');
    you.className = 'cop-turn cop-you';
    you.textContent = text;
    const reply = document.createElement('div');
    reply.className = 'cop-turn cop-reply is-thinking';
    reply.innerHTML = '<span class="cop-dots" aria-label="Thinking"><i></i><i></i><i></i></span>';
    log.append(you, reply);
    scrollDown();
    const turnHistory = history.slice();
    remember('user', text);
    try {
      const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
      const request_id = `cop-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
      const response = await fetch('/api/copilot', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({message: text, history: turnHistory, tz, request_id}),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || 'Something went wrong. Nothing was changed.');
      show(reply, data);
      if (spoken) speak(data.reply);
    } catch (err) {
      reply.classList.remove('is-thinking');
      reply.innerHTML = `<p class="cop-text is-error">${safe(err.message)}</p>`;
    } finally {
      busy = false;
      scrollDown();
      if (!spoken) input.focus({preventScroll: true});
    }
  }

  const TICK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.2 4.2L19 7"/></svg>';
  const NOTE_IC = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 4h7l4 4v12H7z"/><path d="M14 4v4h4M10 13h5M10 16.5h5"/></svg>';
  const TASK_IC = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="4.5" y="4.5" width="15" height="15" rx="4"/><path d="M8.5 12.2l2.4 2.4 4.6-5"/></svg>';

  function show(reply, data) {
    reply.classList.remove('is-thinking');
    const a = data.assistant;
    let html = `<p class="cop-text">${safe(data.reply)}</p>`;
    if (data.done && data.done.length) {
      html += `<div class="cop-cards">${data.done.map(d => d.kind === 'note'
        ? `<button type="button" class="ghost cop-card" data-item="${Number(d.id)}"><span class="cop-ic">${NOTE_IC}</span><span class="cop-card-text"><b>${safe(d.label)}</b><small>Note saved</small></span><span class="cop-ok">${TICK}</span></button>`
        : `<button type="button" class="ghost cop-card" data-go="tasks"><span class="cop-ic">${TASK_IC}</span><span class="cop-card-text"><b>${safe(d.text)}</b><small>${safe(d.reminder_at ? `Reminder ${d.when}` : d.when ? `Task · ${d.when}` : 'Task added')}</small></span><span class="cop-ok">${TICK}</span></button>`).join('')}</div>`;
      if (data.undo) html += '<div class="cop-actions"><button type="button" class="ghost cop-btn" data-undo>Undo</button></div>';
    }
    if (data.results && data.results.length) {
      html += `<div class="cop-cards">${data.results.map(r => `<button type="button" class="ghost cop-card" data-item="${Number(r.id)}"><span class="cop-ic">${NOTE_IC}</span><span class="cop-card-text"><b>${safe(r.title)}</b><small>${safe(r.preview || friendlyDate(r.created_at))}</small></span></button>`).join('')}</div>`;
    }
    if (a && a.answer && (a.answer.citations || []).length) {
      html += `<div class="cop-cards">${a.answer.citations.slice(0, 3).map(c => `<button type="button" class="ghost cop-card" data-item="${Number(c.item_id)}"><span class="cop-ic">${NOTE_IC}</span><span class="cop-card-text"><b>${safe(c.title)}</b><small>${safe(friendlyDate(c.created_at))}</small></span></button>`).join('')}</div>`;
    }
    reply.innerHTML = html;

    // What Ask proposes (move a task, mark it done, a suggested task) still waits for your yes
    if (a && (a.proposal || (a.options || []).length)) {
      const actions = document.createElement('div');
      actions.className = 'cop-actions';
      const choices = a.proposal ? [{label: CONFIRM_LABELS_COP[a.proposal.type] || 'Yes', proposal: a.proposal}, {label: 'Not now', proposal: {type: 'ack', text: 'Okay, nothing changed.'}}] : a.options.filter(o => o.proposal);
      for (const c of choices) {
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'ghost cop-btn'; b.textContent = c.label;
        b.addEventListener('click', async () => { if (await confirmProposal(c.proposal, actions)) refresh(); });
        actions.append(b);
      }
      reply.append(actions);
    }
    remember('assistant', data.reply, data.done && data.done.find(d => d.kind === 'task') ? {task_id: data.done.find(d => d.kind === 'task').id}
      : a && a.resolved && a.resolved.that ? {task_id: a.resolved.that.task_id} : null);

    reply.querySelectorAll('[data-item]').forEach(b => b.addEventListener('click', () => openNoteById(Number(b.dataset.item), b)));
    reply.querySelectorAll('[data-go]').forEach(b => b.addEventListener('click', () => { location.hash = `#${b.dataset.go}`; }));
    reply.querySelector('[data-undo]')?.addEventListener('click', async event => {
      const button = event.currentTarget;
      button.disabled = true;
      try {
        const r = await fetch('/api/copilot/undo', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data.undo)});
        if (!r.ok) throw new Error();
        reply.querySelectorAll('.cop-card').forEach(c => c.classList.add('is-undone'));
        button.replaceWith(Object.assign(document.createElement('span'), {className: 'cop-mini', textContent: 'Undone. Nothing was kept.'}));
        refresh();
      } catch { button.disabled = false; }
    });

    if (data.done && data.done.length) refresh();
    if (data.navigate) setTimeout(() => { location.hash = `#${data.navigate}`; }, 350);
    if (data.results && data.results.length === 1) setTimeout(() => openNoteById(data.results[0].id, reply.querySelector('[data-item]')), 450);
  }
  const CONFIRM_LABELS_COP = {create_task: 'Add task', task_from_note: 'Make it a task', reschedule: 'Move it', complete: 'Mark done', save_note: 'Save note', save_preference: 'Remember'};

  // What was made shows up everywhere at once
  function refresh() {
    try { loadTasks({quiet: true}); } catch { /* the page refreshes later */ }
    try { loadAttention({quiet: true}); } catch { /* idem */ }
    try { loadNotes(); } catch { /* idem */ }
    try { loadAlerts(); } catch { /* idem */ }
  }
})();

// ---- The Ask composer's microphone: speak, and the words land in the box (you read them, then press Ask) ----
(() => {
  const mic = document.getElementById('askMic');
  const input = document.getElementById('askQuestion');
  const form = document.getElementById('askForm');
  const voice = document.getElementById('askVoice');
  if (!mic || !input || !form || !voice || !window.LifeInboxVoice) return;
  const text = document.getElementById('askVoiceText');
  const time = document.getElementById('askVoiceTime');
  const bars = [...voice.querySelectorAll('.av-bars i')];
  let session = null;

  window.LifeInboxVoice.ready.then(() => { mic.hidden = !window.LifeInboxVoice.mode(); });
  const clock = ms => { const t = Math.floor(ms / 1000); return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`; };
  const paint = state => {
    form.classList.toggle('is-voice', state !== 'idle');
    form.classList.toggle('is-voice-working', state === 'working');
    mic.classList.toggle('is-on', state === 'listening');
    mic.setAttribute('aria-label', state === 'listening' ? 'Done speaking' : 'Speak');
    mic.title = state === 'listening' ? 'Done' : 'Speak';
    if (state !== 'listening') bars.forEach(b => { b.style.transform = ''; });
  };

  async function start() {
    if (session) return;
    text.textContent = 'Listening…';
    time.textContent = '0:00';
    paint('listening');
    try {
      session = await window.LifeInboxVoice.start({
        onLevel: level => bars.forEach((b, i) => { b.style.transform = `scaleY(${(0.22 + level * [0.55, 0.85, 1, 0.85, 0.55][i] * 0.78).toFixed(3)})`; }),
        onTime: (ms, heard) => { time.textContent = clock(ms); if (!heard && ms > 8000) text.textContent = 'Can’t hear you. Check your mic.'; },
        onWords: (finalText, interim) => { text.textContent = `${finalText}${interim}`.trim() || 'Listening…'; },
        onWorking: () => { paint('working'); text.textContent = 'Turning speech into text…'; },
        onError: message => setStatus('askStatus', message, true),
      });
      if (window.LifeInboxVoice.mode() === 'browser') form.classList.add('is-voice-css');
    } catch (err) {
      session = null;
      paint('idle');
      setStatus('askStatus', err.message, true);
      return;
    }
    const words = await session.result;
    session = null;
    form.classList.remove('is-voice-css');
    paint('idle');
    if (words) {
      input.value = `${input.value.trim()} ${words}`.trim();
      input.focus({preventScroll: true});
      input.setSelectionRange(input.value.length, input.value.length);
    }
  }
  mic.addEventListener('click', () => (session ? session.done() : start()));
  document.getElementById('askVoiceCancel').addEventListener('click', () => session && session.cancel());
  input.addEventListener('keydown', e => { if (e.key === 'Escape' && session) { e.preventDefault(); session.cancel(); } });
  form.addEventListener('submit', () => session && session.cancel(), true);
})();
