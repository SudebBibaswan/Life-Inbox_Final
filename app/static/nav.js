(function () {
  // A reload must open at the top. Browsers restore the old scroll position after scripts run, so take that over
  // and re-assert the top once the page has loaded, unless the person has already started scrolling.
  try { if ('scrollRestoration' in history) history.scrollRestoration = 'manual'; } catch (e) { /* ignore */ }
  let touchedScroll = false;
  ['wheel', 'touchstart', 'keydown', 'mousedown'].forEach(function (ev) {
    window.addEventListener(ev, function () { touchedScroll = true; }, { passive: true, once: true });
  });
  function stayAtTop() { if (!touchedScroll && window.scrollY > 0) window.scrollTo({ top: 0, behavior: 'instant' }); }
  window.addEventListener('load', function () { stayAtTop(); setTimeout(stayAtTop, 250); setTimeout(stayAtTop, 900); });
  window.addEventListener('pageshow', function (e) { if (e.persisted) stayAtTop(); });

  // The page is drawn at 90% on large screens (CSS zoom); measured pixels have to be mapped back
  function zf() { const z = parseFloat(getComputedStyle(document.documentElement).zoom); return z > 0 ? z : 1; }
  const VIEWS = ['capture', 'library', 'ask', 'organize', 'today', 'tasks'];
  const views = document.querySelectorAll('.view');
  const links = document.querySelectorAll('#nav a');

  const navEl = document.getElementById('nav');
  const navIndicator = document.getElementById('navIndicator');
  function moveNavIndicator() {
    const active = navEl.querySelector('a.is-active');
    if (!active || !active.offsetWidth) return;
    const box = navEl.getBoundingClientRect();
    const rect = active.getBoundingClientRect();
    const z = zf();
    navIndicator.style.width = (rect.width / z) + 'px';
    navIndicator.style.height = (rect.height / z) + 'px';
    navIndicator.style.top = ((rect.top - box.top) / z) + 'px';
    navIndicator.style.transform = 'translateX(' + ((rect.left - box.left) / z) + 'px)';
    navIndicator.style.opacity = '1';
    // The first placement should not slide in from the corner.
    if (!navIndicator.classList.contains('ready')) {
      requestAnimationFrame(function () { navIndicator.classList.add('ready'); });
    }
  }

  function currentView() {
    const name = location.hash.replace('#', '');
    return VIEWS.includes(name) ? name : 'capture';
  }

  const TITLES = { capture: 'Capture', library: 'Library', ask: 'Ask', organize: 'Organize', today: 'Today', tasks: 'Tasks' };
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  let firstView = true;

  function applyView(name, animateIn) {
    document.documentElement.dataset.view = name;
    views.forEach(function (v) {
      const active = v.dataset.view === name;
      v.hidden = !active;
      if (active && animateIn) {
        v.classList.remove('enter');
        void v.offsetWidth;
        v.classList.add('enter');
      }
    });
    links.forEach(function (a) {
      const active = a.dataset.view === name;
      a.classList.toggle('is-active', active);
      if (active) a.setAttribute('aria-current', 'page');
      else a.removeAttribute('aria-current');
    });
    moveNavIndicator();
    window.scrollTo({ top: 0, behavior: 'instant' });
    document.title = (TITLES[name] || 'Life Inbox') + ' \u00b7 Life Inbox';
    try { sessionStorage.setItem('lifeInboxView', name); } catch (e) { /* ignore */ }
  }

  // Screens cross-fade with the browser's View Transitions when it has them.
  function show(name) {
    const canMorph = !firstView && !reducedMotion && typeof document.startViewTransition === 'function';
    firstView = false;
    if (canMorph) {
      try {
        const t = document.startViewTransition(function () { applyView(name, false); });
        // The browser can abandon a transition (tab hidden, quick clicks); the screen still switches
        ['ready', 'finished', 'updateCallbackDone'].forEach(function (k) { if (t && t[k] && t[k].catch) t[k].catch(function () {}); });
      } catch (e) { applyView(name, false); }
    }
    else applyView(name, true);
  }

  window.addEventListener('hashchange', function () { show(currentView()); });
  if (!location.hash) {
    let saved = null;
    try { saved = sessionStorage.getItem('lifeInboxView'); } catch (e) { /* ignore */ }
    if (VIEWS.includes(saved)) history.replaceState(null, '', '#' + saved);
  }
  show(currentView());

  // Capture type switcher
  const modes = document.querySelectorAll('.mode');
  const panels = document.querySelectorAll('.mode-panel');
  modes.forEach(function (btn) {
    btn.addEventListener('click', function () {
      const mode = btn.dataset.mode;
      modes.forEach(function (m) {
        const on = m === btn;
        m.classList.toggle('is-active', on);
        m.setAttribute('aria-selected', on ? 'true' : 'false');
      });
      panels.forEach(function (p) { p.classList.toggle('is-active', p.dataset.mode === mode); });
      const focusable = document.querySelector('.mode-panel.is-active textarea, .mode-panel.is-active input:not([type=file])');
      if (focusable) focusable.focus();
    });
  });

  // Tasks: underline tabs, counts, and the badge on the Tasks link
  const tasksLink = document.querySelector('#nav a[data-view="tasks"]');
  const badge = document.createElement('span');
  badge.className = 'badge';
  badge.hidden = true;
  tasksLink.appendChild(badge);
  const taskFilter = document.getElementById('taskStatusFilter');
  const taskTabs = document.querySelectorAll('#taskTabs .utab');
  const tabInk = document.querySelector('#taskTabs .utab-ink');
  function moveTabInk() {
    const active = document.querySelector('#taskTabs .utab.is-active');
    if (!tabInk || !active || !active.offsetWidth) return;
    const first = !tabInk.dataset.placed;
    if (first) tabInk.style.transition = 'none';
    tabInk.style.width = active.offsetWidth + 'px';
    tabInk.style.transform = 'translateX(' + active.offsetLeft + 'px)';
    if (first) { tabInk.dataset.placed = '1'; void tabInk.offsetWidth; tabInk.style.transition = ''; }
  }
  function paintTaskTabs() {
    taskTabs.forEach(function (tab) {
      const on = tab.dataset.status === taskFilter.value;
      tab.classList.toggle('is-active', on);
      tab.setAttribute('aria-selected', on ? 'true' : 'false');
      tab.tabIndex = on ? 0 : -1;
    });
    moveTabInk();
  }
  // Arrow keys move between the tabs, like a native tab list
  document.getElementById('taskTabs').addEventListener('keydown', function (e) {
    if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft' && e.key !== 'Home' && e.key !== 'End') return;
    const list = Array.prototype.slice.call(taskTabs);
    const i = list.indexOf(document.activeElement);
    if (i < 0) return;
    e.preventDefault();
    const next = e.key === 'Home' ? 0 : e.key === 'End' ? list.length - 1 : (i + (e.key === 'ArrowRight' ? 1 : -1) + list.length) % list.length;
    list[next].focus();
    list[next].click();
  });
  window.addEventListener('resize', moveTabInk);
  window.addEventListener('hashchange', function () { setTimeout(moveTabInk, 60); });
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(moveTabInk);
  window.paintTaskTabs = paintTaskTabs;
  taskTabs.forEach(function (tab) {
    tab.addEventListener('click', function () {
      taskFilter.value = tab.dataset.status;
      paintTaskTabs();
      changeTaskStatusFilter();
    });
  });
  document.addEventListener('tasks:counts', function (e) {
    const counts = e.detail;
    document.querySelectorAll('#taskTabs .tab-count').forEach(function (el) {
      const next = Number(counts[el.dataset.countFor]);
      const prev = el.textContent === '' ? null : Number(el.textContent);
      if (prev === next) return;
      if (prev === null) {
        // first paint: count up from zero so the numbers feel alive
        const t0 = performance.now(), dur = 700;
        (function frame(now) {
          const k = Math.min(1, (now - t0) / dur);
          el.textContent = Math.round(next * (1 - Math.pow(1 - k, 3)));
          if (k < 1) requestAnimationFrame(frame);
        })(t0);
      } else {
        el.textContent = next;
        el.classList.remove('bump'); void el.offsetWidth; el.classList.add('bump');
      }
    });
    setTimeout(moveTabInk, 0);
    badge.textContent = counts.open;
    badge.hidden = counts.open === 0;
  });
  window.addEventListener('popstate', function () { setTimeout(paintTaskTabs, 0); });
  paintTaskTabs();

  // Quick keys: "n" opens a new note, "/" jumps to Ask
  document.addEventListener('keydown', function (e) {
    const t = e.target;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
    if (e.key === 'n') { e.preventDefault(); location.hash = '#capture'; setTimeout(function () { document.getElementById('noteText').focus(); }, 50); }
    if (e.key === '/') { e.preventDefault(); location.hash = '#ask'; setTimeout(function () { document.getElementById('askQuestion').focus(); }, 50); }
  });

  // Theme: dark (Synapse, default) or light
  const themeToggle = document.getElementById('themeToggle');
  function paintThemeToggle() {
    const light = document.documentElement.dataset.theme === 'light';
    themeToggle.setAttribute('aria-label', light ? 'Switch to dark theme' : 'Switch to light theme');
    themeToggle.title = light ? 'Switch to dark theme' : 'Switch to light theme';
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', light ? '#f6f5f2' : '#030303');
  }
  themeToggle.addEventListener('click', function () {
    const light = document.documentElement.dataset.theme === 'light';
    if (light) delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = 'light';
    try { localStorage.setItem('lifeInboxTheme', light ? 'dark' : 'light'); } catch (e) { /* not saved */ }
    paintThemeToggle();
  });
  paintThemeToggle();

  // Scroll polish: condense the pill, hide it while reading down, show progress
  const pill = document.querySelector('.sidebar');
  const topFade = document.getElementById('topFade');
  const progress = document.getElementById('scrollProgress');
  let lastY = window.scrollY;
  let ticking = false;
  function onScroll() {
    const y = window.scrollY;
    const max = document.documentElement.scrollHeight - window.innerHeight;
    const dy = y - lastY;
    const desktop = window.innerWidth > 820;
    pill.classList.toggle('scrolled', y > 16);
    topFade.classList.toggle('on', y > 8);
    progress.classList.toggle('on', y > 8);
    progress.style.setProperty('--p', max > 0 ? Math.min(1, y / max).toFixed(4) : '0');
    const busy = !document.getElementById('accountPop').hidden || pill.matches(':focus-within');
    if (desktop && !busy) {
      if (y > 260 && dy > 6) pill.classList.add('is-hidden');
      else if (dy < -6 || y <= 260) pill.classList.remove('is-hidden');
    } else {
      pill.classList.remove('is-hidden');
    }
    lastY = y;
    ticking = false;
  }
  window.addEventListener('scroll', function () {
    if (!ticking) { ticking = true; requestAnimationFrame(onScroll); }
  }, { passive: true });
  window.addEventListener('resize', moveNavIndicator);
  window.addEventListener('load', moveNavIndicator);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(moveNavIndicator);
  // Links shift when the Tasks badge appears, so follow every link's size.
  if ('ResizeObserver' in window) {
    const followLinks = new ResizeObserver(moveNavIndicator);
    navEl.querySelectorAll('a').forEach(function (a) { followLinks.observe(a); });
    followLinks.observe(navEl);
  }
  pill.addEventListener('transitionend', function (e) {
    if (e.target === pill) moveNavIndicator();
  });
  setTimeout(moveNavIndicator, 0);
  onScroll();

  // Logo: the sun rises out of the tray and its rays light up, once on load and again on hover
  (function () {
    const mark = document.querySelector('.sidebar .brand-mark');
    const brand = mark && mark.closest('.brand');
    if (!mark || !brand) return;
    function play() {
      if (mark.classList.contains('lm-play')) return;
      mark.classList.add('lm-play');
      setTimeout(function () { mark.classList.remove('lm-play'); }, 1450);
    }
    setTimeout(play, 250);
    brand.addEventListener('mouseenter', play);
  })();

  // Capture heading: types itself out on every load. A soft wipe reveals it, a caret glides along.
  (function () {
    const h1 = document.getElementById('t-capture');
    const root = document.documentElement;
    if (!h1) return;
    if (!root.classList.contains('hero-intro')) return;
    h1.setAttribute('aria-label', h1.textContent.trim());
    const chars = [];
    (function wrap(node) {
      Array.from(node.childNodes).forEach(function (child) {
        if (child.nodeType === 3) {
          const frag = document.createDocumentFragment();
          Array.from(child.textContent).forEach(function (ch) {
            const s = document.createElement('span');
            s.className = 'ty'; s.setAttribute('aria-hidden', 'true'); s.textContent = ch;
            chars.push(s); frag.appendChild(s);
          });
          child.replaceWith(frag);
        } else if (child.nodeType === 1) {
          wrap(child);
        }
      });
    })(h1);
    const host = h1.parentNode;
    if (getComputedStyle(host).position === 'static') host.style.position = 'relative';
    const caret = document.createElement('i');
    caret.className = 'hero-caret'; caret.setAttribute('aria-hidden', 'true');
    host.appendChild(caret);
    function place(el, last) {
      const hr = h1.getBoundingClientRect();
      const r = el.getBoundingClientRect();
      const edge = last ? r.right : r.right;
      h1.style.setProperty('--p', ((edge - hr.left) / hr.width * 100).toFixed(2) + '%');
      const z = zf();
      caret.style.transform = 'translate(' + (h1.offsetLeft + (edge - hr.left) / z + 6).toFixed(1) + 'px,' + (h1.offsetTop + (r.top - hr.top) / z + r.height / z * 0.14).toFixed(1) + 'px)';
      caret.style.height = (r.height / z * 0.72).toFixed(1) + 'px';
    }
    h1.classList.add('split');
    // start the caret at the first letter
    place(chars[0], false);
    h1.style.setProperty('--p', '-10%');
    caret.classList.add('show');
    let i = 0;
    function step() {
      if (i >= chars.length) {
        h1.style.setProperty('--p', '130%');
        setTimeout(function () { caret.classList.remove('show'); h1.classList.add('typed'); root.classList.remove('hero-intro'); }, 1500);
        setTimeout(function () { caret.remove(); }, 2200);
        return;
      }
      const el = chars[i++];
      place(el, i === chars.length);
      const ch = el.textContent;
      setTimeout(step, ch === ' ' ? 60 : 78 + Math.random() * 26);
    }
    setTimeout(step, 600);
  })();

  // Account popover
  const accountToggle = document.getElementById('accountToggle');
  const accountPop = document.getElementById('accountPop');
  function setPop(open) {
    accountPop.hidden = !open;
    accountToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
  }
  accountToggle.addEventListener('click', function (e) { e.stopPropagation(); setPop(accountPop.hidden); });
  document.addEventListener('click', function (e) {
    if (!accountPop.hidden && !accountPop.contains(e.target)) setPop(false);
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && !accountPop.hidden) { setPop(false); accountToggle.focus(); }
  });
  ['openAuthButton', 'signOutButton'].forEach(function (id) {
    document.getElementById(id).addEventListener('click', function () { setPop(false); });
  });

  // Scroll reveal for the feature cards
  const revealEls = document.querySelectorAll('.reveal');
  if ('IntersectionObserver' in window) {
    const io = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) { entry.target.classList.add('in'); io.unobserve(entry.target); }
      });
    }, { threshold: 0.15 });
    revealEls.forEach(function (el) { io.observe(el); });
  } else {
    revealEls.forEach(function (el) { el.classList.add('in'); });
  }

  // Live numbers: the ticker on Capture and the status line in the footer
  const TICK_COLORS = {violet: '#8b5cf6', cyan: '#06b6d4', ok: '#10b981', amber: '#fbbf24', rose: '#f87171'};
  function tickHtml(label, value, tone, view) {
    return '<span class="tick" style="--c:' + (TICK_COLORS[tone] || TICK_COLORS.violet) + '"><i class="tick-dot"></i><span class="tick-label">' + label + '</span><span class="tick-value" data-n="' + value + '">' + value + '</span></span>';
  }
  async function refreshTicker() {
    const ticker = document.getElementById('ticker');
    const track = document.getElementById('tickerTrack');
    try {
      const responses = await Promise.all([
        fetch('/api/items?limit=500'), fetch('/api/dashboard'), fetch('/api/briefing'), fetch('/api/tasks?status=all')
      ]);
      if (responses.some(function (r) { return !r.ok; })) throw new Error('not signed in');
      const [items, dash, brief, tasks] = await Promise.all(responses.map(function (r) { return r.json(); }));
      const count = function (list) { return list ? list.length : 0; };
      const done = tasks.filter(function (t) { return t.status === 'completed'; }).length;
      const open = tasks.filter(function (t) { return t.status === 'open'; }).length;
      const topicsInUse = (dash.topics || []).filter(function (t) { return t.item_count > 0; }).length;
      const once = [
        tickHtml('Items', items.length >= 500 ? '500+' : items.length, 'violet', 'library'),
        tickHtml('Open tasks', open, 'cyan', 'tasks'),
        tickHtml('Due today', brief.counts.today, 'amber', 'today'),
        tickHtml('Overdue', brief.counts.overdue, 'rose', 'today'),
        tickHtml('Completed', done, 'ok', 'tasks'),
        tickHtml('Topics in use', topicsInUse, 'violet', 'organize'),
        tickHtml('High priority', count(dash.high_priority), 'rose', 'tasks'),
        tickHtml('Needs review', count(dash.needs_review), 'amber', 'organize'),
        tickHtml('Related pairs', count(dash.related_items), 'cyan', 'organize')
      ].join('');
      ticker.hidden = false;
      if (track.dataset.sig === once) return;
      // Same items already on screen: only swap the numbers, so the strip keeps scrolling without a restart
      const fresh = document.createElement('div');
      fresh.innerHTML = once + once;
      const next = fresh.querySelectorAll('.tick-value');
      const shown = track.querySelectorAll('.tick-value');
      if (shown.length && shown.length === next.length) {
        next.forEach(function (n, i) {
          if (shown[i].textContent !== n.textContent) { shown[i].textContent = n.textContent; shown[i].dataset.n = n.dataset.n; }
        });
      } else {
        track.innerHTML = once + once;
      }
      track.dataset.sig = once;
    } catch (e) {
      if (!track.children.length) ticker.hidden = true;
    }
  }
  async function refreshStatus() {
    const dot = document.getElementById('footDot');
    const text = document.getElementById('footText');
    try {
      const res = await fetch('/api/health');
      const h = await res.json();
      const ok = h.status === 'ok';
      dot.classList.toggle('warn', !ok);
      text.textContent = ok ? 'All systems operational · ' + h.environment + ' · ' + h.database : 'Degraded';
    } catch (e) {
      dot.classList.add('warn');
      text.textContent = 'Offline';
    }
  }
  refreshTicker();
  refreshStatus();
  window.addEventListener('hashchange', function () { if (currentView() === 'capture') refreshTicker(); });
  window.addEventListener('focus', refreshTicker);

  // Library: type chips + collapsible "More filters"
  const typeSelect = document.getElementById('itemTypeFilter');
  const libForm = document.getElementById('itemSearchForm');
  const chips = document.querySelectorAll('#typeChips .fchip[data-type]');
  const moreButton = document.getElementById('moreFiltersButton');
  const morePanel = document.getElementById('moreFilters');
  const moreCount = document.getElementById('moreCount');
  function paintLibraryFilters() {
    chips.forEach(function (chip) {
      chip.classList.toggle('is-active', chip.dataset.type === typeSelect.value);
    });
    const active = ['categoryFilter', 'priorityFilter', 'processingStatusFilter']
      .filter(function (id) { return document.getElementById(id).value; }).length;
    moreCount.textContent = active;
    moreCount.hidden = active === 0;
    moreButton.classList.toggle('is-active', active > 0);
    if (active > 0 && morePanel.hidden) setMore(true);
  }
  function setMore(open) {
    morePanel.hidden = !open;
    moreButton.setAttribute('aria-expanded', open ? 'true' : 'false');
  }
  window.paintLibraryFilters = paintLibraryFilters;
  chips.forEach(function (chip) {
    chip.addEventListener('click', function () {
      typeSelect.value = chip.dataset.type;
      paintLibraryFilters();
      libForm.requestSubmit();
    });
  });
  const pinnedChip = document.getElementById('pinnedChip');
  if (pinnedChip) pinnedChip.addEventListener('click', function () {
    const field = document.getElementById('pinnedFilter');
    field.value = field.value ? '' : 'true';
    if (window.paintSmartChips) window.paintSmartChips();
    libForm.requestSubmit();
  });
  moreButton.addEventListener('click', function () { setMore(morePanel.hidden); });
  document.getElementById('clearFiltersButton').addEventListener('click', function () { setTimeout(paintLibraryFilters, 0); });
  window.addEventListener('popstate', function () { setTimeout(paintLibraryFilters, 0); });
  paintLibraryFilters();

  // Title: Enter jumps to the content. Cmd/Ctrl+Enter saves from either field.
  const note = document.getElementById('noteText');
  const noteTitle = document.getElementById('noteTitle');
  function saveOnShortcut(e) {
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
      e.preventDefault();
      document.getElementById('addNoteButton').click();
    }
  }
  if (note) note.addEventListener('keydown', saveOnShortcut);
  if (noteTitle) {
    noteTitle.addEventListener('keydown', function (e) {
      saveOnShortcut(e);
      if (e.key === 'Enter' && !e.metaKey && !e.ctrlKey) {
        e.preventDefault();
        note.focus();
      }
    });
  }

  // Typewriter placeholders: types an example note, erases it, types the next.
  // It pauses whenever you focus or type in the fields, or leave this screen.
  (function typewriter() {
    if (!note || !noteTitle) return;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const STATIC_TITLE = noteTitle.placeholder;
    const STATIC_BODY = note.placeholder;
    const captureView = document.getElementById('view-capture');
    const samples = [
      {title: 'Reading list', body: 'Met Rohan yesterday. He recommended Atomic Habits. Need to order it this weekend.'},
      {title: 'Insurance', body: 'Renew car insurance by Nov 15. Compare two quotes before paying.'},
      {title: 'Weekly review', body: 'Every Sunday evening: plan the week, clear the inbox, pick three priorities.'},
      {title: 'Dinner plan', body: 'Book that Gurgaon place Rohan mentioned for Friday night, table for four.'},
      {title: 'Home', body: 'Call the plumber about the kitchen tap tomorrow morning.'},
      {title: 'Idea', body: 'What if my notes could remind me before things are due?'}
    ];
    const sleep = function (ms) { return new Promise(function (r) { setTimeout(r, ms); }); };
    function active() {
      const panel = document.querySelector('.mode-panel.is-active');
      return !document.hidden && !captureView.hidden
        && panel && panel.dataset.mode === 'note'
        && !noteTitle.value && !note.value
        && document.activeElement !== noteTitle && document.activeElement !== note;
    }
    function show(el, text, caret) { el.placeholder = text + (caret ? '|' : ''); }
    function restore() { noteTitle.placeholder = STATIC_TITLE; note.placeholder = STATIC_BODY; }
    async function type(el, text) {
      for (let i = 1; i <= text.length; i++) {
        if (!active()) return false;
        show(el, text.slice(0, i), true);
        await sleep(26 + Math.random() * 38);
      }
      return true;
    }
    async function erase(el, text) {
      for (let i = text.length; i >= 0; i--) {
        if (!active()) return false;
        show(el, text.slice(0, i), true);
        await sleep(12);
      }
      show(el, '', false);
      return true;
    }
    async function hold(el, text, ms) {
      for (let t = 0; t < ms; t += 450) {
        if (!active()) return false;
        show(el, text, (t / 450) % 2 === 0);
        await sleep(450);
      }
      return true;
    }
    (async function loop() {
      let i = 0;
      for (;;) {
        if (!active()) {
          restore();
          while (!active()) await sleep(500);
          await sleep(700);
        }
        const s = samples[i++ % samples.length];
        noteTitle.placeholder = ''; note.placeholder = '';
        if (!(await type(noteTitle, s.title))) continue;
        show(noteTitle, s.title, false);
        if (!(await type(note, s.body))) continue;
        if (!(await hold(note, s.body, 2300))) continue;
        if (!(await erase(note, s.body))) continue;
        if (!(await erase(noteTitle, s.title))) continue;
        await sleep(350);
      }
    })();
  })();

  // Cards: a spotlight and a lit border follow the pointer; big cards tilt a little
  const CARD_SELECTOR = '.cluster, .note, .feature, .focus-card, .task, .ins-card, .source, .insight';
  const TILT_SELECTOR = '.note, .cluster, .feature';
  const canTilt = window.matchMedia('(hover: hover) and (pointer: fine)').matches
    && !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  let activeCard = null;
  function resetTilt(card) {
    if (!card) return;
    card.style.setProperty('--rx', '0deg');
    card.style.setProperty('--ry', '0deg');
  }
  let queuedMove = null;
  document.addEventListener('pointermove', function (e) {
    // One style update per frame, however fast the pointer moves
    if (queuedMove) { queuedMove = e; return; }
    queuedMove = e;
    requestAnimationFrame(function () { const ev = queuedMove; queuedMove = null; handlePointerMove(ev); });
  }, { passive: true });
  function handlePointerMove(e) {
    const card = e.target.closest && e.target.closest(CARD_SELECTOR);
    if (activeCard && activeCard !== card) resetTilt(activeCard);
    activeCard = card || null;
    if (!card) return;
    const r = card.getBoundingClientRect();
    const z = zf();
    const x = (e.clientX - r.left) / z;
    const y = (e.clientY - r.top) / z;
    card.style.setProperty('--mx', x + 'px');
    card.style.setProperty('--my', y + 'px');
    if (false && canTilt && card.matches(TILT_SELECTOR)) {
      card.style.setProperty('--rx', ((0.5 - y / r.height) * 5).toFixed(2) + 'deg');
      card.style.setProperty('--ry', ((x / r.width - 0.5) * 6).toFixed(2) + 'deg');
    }
  }
  document.addEventListener('pointerleave', function () { resetTilt(activeCard); activeCard = null; });
})();
