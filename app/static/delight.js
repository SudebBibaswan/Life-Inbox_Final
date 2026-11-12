/* Small touches that make the app feel alive: haptics, toasts, count-up, and a command menu. */
(function () {
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const touch = window.matchMedia('(pointer: coarse)').matches;

  // Show Ctrl instead of the Command symbol on Windows and Linux
  if (!/Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent)) {
    document.querySelectorAll('kbd.mod').forEach(function (k) { k.textContent = 'Ctrl'; });
  }

  // ---------- Haptics (phones that support vibration; silent elsewhere) ----------
  const PATTERNS = { tap: 6, soft: 10, success: [8, 40, 16], error: [26, 40, 26] };
  function haptic(kind) {
    if (reduced || !touch || !navigator.vibrate) return;
    try { navigator.vibrate(PATTERNS[kind] || PATTERNS.tap); } catch (e) { /* ignore */ }
  }
  window.lifeInboxHaptic = haptic;
  document.addEventListener('click', function (e) {
    const target = e.target.closest && e.target.closest('button, a.feature, .nav a, .fchip, .utab, .google-btn, .icon-btn');
    if (target && !target.disabled) haptic('tap');
  }, { passive: true });

  // ---------- A small burst of dots when something is finished ----------
  const BURST_COLORS = ['#8b5cf6', '#06b6d4', '#10b981', '#fbbf24'];
  window.lifeInboxBurst = function (el) {
    if (reduced || !el) return;
    const count = 10;
    for (let i = 0; i < count; i++) {
      const dot = document.createElement('i');
      dot.className = 'burst-dot';
      const angle = (i / count) * Math.PI * 2 + Math.random() * 0.5;
      const reach = 24 + Math.random() * 20;
      dot.style.setProperty('--dx', Math.cos(angle) * reach + 'px');
      dot.style.setProperty('--dy', Math.sin(angle) * reach + 'px');
      dot.style.setProperty('--c', BURST_COLORS[i % BURST_COLORS.length]);
      el.appendChild(dot);
      setTimeout(function () { dot.remove(); }, 900);
    }
  };

  // ---------- Toasts (an optional Undo button with a countdown line) ----------
  const toasts = document.getElementById('toasts');
  const ICONS = {
    success: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.2 4.2L19 7"/></svg>',
    error: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 8v5M12 16.5v.01"/><circle cx="12" cy="12" r="9"/></svg>',
    reminder: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 16v-5a6 6 0 1 1 12 0v5l1.5 2h-15L6 16zM10 20a2 2 0 0 0 4 0"/></svg>'
  };
  const undoable = [];   // newest last: what Ctrl/Cmd+Z will undo
  function toast(message, kind, opts) {
    if (!toasts || !message) return;
    kind = kind === 'error' ? 'error' : kind === 'reminder' ? 'reminder' : 'success';
    opts = opts || {};
    const hasAction = Boolean(opts.actionLabel && opts.onAction);
    haptic(kind);
    while (toasts.children.length >= 3) { const old = toasts.firstElementChild; if (old._close) old._close(); else old.remove(); if (toasts.firstElementChild === old) old.remove(); }
    const el = document.createElement('div');
    el.className = 'toast ' + kind + (hasAction ? ' has-action' : '');
    el.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    el.innerHTML = '<span class="toast-icon">' + ICONS[kind] + '</span><span class="toast-text"></span>' +
      (hasAction ? '<button type="button" class="toast-action"></button><span class="toast-timer"></span>' : '');
    el.querySelector('.toast-text').textContent = message;
    const life = hasAction ? (opts.duration || 4500) : (kind === 'error' ? 5200 : 3000);
    let closed = false;
    let acted = false;
    let timer = setTimeout(close, life);
    el._close = close;
    function close() {
      if (closed) return;
      closed = true;
      clearTimeout(timer);
      if (hasAction && !acted && opts.onClose) opts.onClose();
      const at = undoable.indexOf(fire);
      if (at >= 0) undoable.splice(at, 1);
      el.classList.add('out');
      setTimeout(function () { el.remove(); }, 240);
    }
    function fire() {
      if (closed) return;
      acted = true;
      haptic('soft');
      close();
      opts.onAction();
    }
    if (hasAction) {
      const btn = el.querySelector('.toast-action');
      btn.textContent = opts.actionLabel;
      btn.addEventListener('click', function (e) { e.stopPropagation(); fire(); });
      el.querySelector('.toast-timer').style.animationDuration = life + 'ms';
      if (opts.undoable !== false) undoable.push(fire); // only real Undo offers answer Cmd/Ctrl+Z
      // Hovering keeps the toast open so there is time to reach the button
      el.addEventListener('mouseenter', function () { clearTimeout(timer); el.classList.add('paused'); });
      el.addEventListener('mouseleave', function () { el.classList.remove('paused'); timer = setTimeout(close, 1200); });
    } else {
      el.addEventListener('click', close);
    }
    toasts.appendChild(el);
    return { close: close };
  }
  // Ctrl/Cmd+Z undoes the most recent offer, unless you are typing somewhere
  document.addEventListener('keydown', function (e) {
    if (!(e.metaKey || e.ctrlKey) || e.shiftKey || e.key.toLowerCase() !== 'z' || !undoable.length) return;
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
    e.preventDefault();
    undoable[undoable.length - 1]();
  });
  window.lifeInboxToast = toast;

  // ---------- Count-up for the numbers in the ticker ----------
  function countUp(el) {
    const target = Number(el.dataset.n);
    if (!Number.isFinite(target) || reduced) { el.textContent = el.dataset.n; return; }
    const started = performance.now();
    (function tick(now) {
      const t = Math.min(1, (now - started) / 900);
      el.textContent = Math.round(target * (1 - Math.pow(1 - t, 3)));
      if (t < 1) requestAnimationFrame(tick);
    })(started);
  }
  const track = document.getElementById('tickerTrack');
  if (track) {
    new MutationObserver(function () {
      track.querySelectorAll('.tick-value[data-n]').forEach(countUp);
    }).observe(track, { childList: true });
  }

  // ---------- Placeholder skeletons never get stuck ----------
  setTimeout(function () {
    document.querySelectorAll('.skel-card').forEach(function (el) { el.remove(); });
  }, 7000);

  // ---------- Command menu (Cmd/Ctrl+K) ----------
  const palette = document.getElementById('palette');
  const input = document.getElementById('paletteInput');
  const list = document.getElementById('paletteList');
  if (!palette || !input || !list) return;

  const svg = function (inner) { return '<svg viewBox="0 0 24 24" aria-hidden="true">' + inner + '</svg>'; };
  const I = {
    plus: svg('<path d="M12 5v14M5 12h14"/>'),
    list: svg('<path d="M4 6h16M4 12h16M4 18h10"/>'),
    chat: svg('<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/>'),
    spark: svg('<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/>'),
    clock: svg('<circle cx="12" cy="12" r="8"/><path d="M12 8v4l3 2"/>'),
    check: svg('<path d="M5 12.5l4.2 4.2L19 7"/>'),
    theme: svg('<path d="M20 14.5A8 8 0 0 1 9.5 4 8 8 0 1 0 20 14.5z"/>'),
    search: svg('<circle cx="11" cy="11" r="6.5"/><path d="M20 20l-3.5-3.5"/>')
  };
  function go(view, after) {
    return function () {
      location.hash = '#' + view;
      if (after) setTimeout(after, 120);
    };
  }
  const base = [
    { label: 'New note', hint: 'N', icon: I.plus, run: go('capture', function () { document.getElementById('noteTitle').focus(); }) },
    { label: 'Ask your inbox', hint: '/', icon: I.chat, run: go('ask', function () { document.getElementById('askQuestion').focus(); }) },
    { label: 'Go to Capture', icon: I.plus, run: go('capture') },
    { label: 'Go to Library', icon: I.list, run: go('library') },
    { label: 'Go to Organize', icon: I.spark, run: go('organize') },
    { label: 'Go to Today', icon: I.clock, run: go('today') },
    { label: 'Go to Tasks', icon: I.check, run: go('tasks') },
    { label: 'Analyze my inbox', icon: I.spark, run: go('organize', function () { if (window.analyzeInbox) window.analyzeInbox(); }) },
    { label: 'Appearance & Themes', icon: I.theme, run: function () { location.hash = '#settings'; setTimeout(function () { document.getElementById('appearanceThemeTitle')?.scrollIntoView({behavior: 'smooth', block: 'center'}); }, 100); } }
  ];
  let items = [];
  let active = 0;

  function build(query) {
    const q = query.trim();
    const needle = q.toLowerCase();
    let out = base.filter(function (c) { return !needle || c.label.toLowerCase().includes(needle); });
    if (q.length >= 2) {
      out = [
        { label: 'Ask: “' + q + '”', icon: I.chat, run: go('ask', function () {
          document.getElementById('askQuestion').value = q;
          if (window.askInbox) window.askInbox({ preventDefault: function () {} });
        }) },
        { label: 'Search the library for “' + q + '”', icon: I.search, run: go('library', function () {
          document.getElementById('itemSearch').value = q;
          document.getElementById('itemSearchForm').requestSubmit();
        }) },
        { label: 'Save as a new note: “' + q + '”', icon: I.plus, run: go('capture', function () {
          document.getElementById('noteText').value = q;
          document.getElementById('noteText').focus();
        }) }
      ].concat(out);
    }
    return out;
  }
  function render() {
    list.innerHTML = '';
    items.forEach(function (c, i) {
      const li = document.createElement('li');
      li.className = 'palette-item' + (i === active ? ' is-active' : '');
      li.setAttribute('role', 'option');
      li.innerHTML = '<span class="p-icon">' + c.icon + '</span><span class="p-label"></span>' + (c.hint ? '<kbd></kbd>' : '');
      li.querySelector('.p-label').textContent = c.label;
      if (c.hint) li.querySelector('kbd').textContent = c.hint;
      li.addEventListener('mousemove', function () { active = i; highlight(); });
      li.addEventListener('click', function () { run(i); });
      list.appendChild(li);
    });
    if (!items.length) list.innerHTML = '<li class="palette-empty">Nothing matches. Try another word.</li>';
  }
  function highlight() {
    list.querySelectorAll('.palette-item').forEach(function (el, i) {
      el.classList.toggle('is-active', i === active);
      if (i === active) el.scrollIntoView({ block: 'nearest' });
    });
  }
  function run(i) {
    const c = items[i];
    if (!c) return;
    haptic('soft');
    close();
    c.run();
  }
  function open() {
    palette.hidden = false;
    document.body.classList.add('palette-open');
    input.value = '';
    items = build('');
    active = 0;
    render();
    haptic('soft');
    setTimeout(function () { input.focus(); }, 30);
  }
  function close() {
    palette.hidden = true;
    document.body.classList.remove('palette-open');
  }
  input.addEventListener('input', function () { items = build(input.value); active = 0; render(); });
  input.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowDown') { e.preventDefault(); active = Math.min(items.length - 1, active + 1); highlight(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); active = Math.max(0, active - 1); highlight(); }
    else if (e.key === 'Enter') { e.preventDefault(); run(active); }
  });
  palette.addEventListener('mousedown', function (e) { if (e.target === palette) close(); });
  document.addEventListener('keydown', function (e) {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      if (palette.hidden) open(); else close();
    } else if (e.key === 'Escape' && !palette.hidden) {
      close();
    }
  });
  const button = document.getElementById('paletteButton');
  if (button) button.addEventListener('click', open);
})();
