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
  const VIEWS = ['capture', 'library', 'ask', 'organize', 'today', 'tasks', 'overview', 'settings', 'calendar'];
  const views = document.querySelectorAll('.view');
  const links = document.querySelectorAll('#nav a');

  const navEl = document.getElementById('nav');
  const navIndicator = document.getElementById('navIndicator');
  // On Capture the scroll tour can point the pill at the part of the app on screen ("spy"),
  // without leaving the page. The real page stays the one in the address bar.
  let spyView = null;
  function moveNavIndicator() {
    const active = (spyView && navEl.querySelector('a[data-view="' + spyView + '"]')) || navEl.querySelector('a.is-active');
    if (!active) { navIndicator.style.opacity = '0'; return; }  // a page with no tab (Settings): no pill
    if (!active.offsetWidth) return;
    // offset* ignores transforms (the press-scale and hover lift on links) and CSS zoom, so the
    // pill always lands exactly on the tab with equal space on every side.
    navIndicator.style.width = active.offsetWidth + 'px';
    navIndicator.style.height = active.offsetHeight + 'px';
    navIndicator.style.top = active.offsetTop + 'px';
    navIndicator.style.transform = 'translateX(' + active.offsetLeft + 'px)';
    navIndicator.style.opacity = '1';
    // The first placement should not slide in from the corner.
    if (!navIndicator.classList.contains('ready')) {
      requestAnimationFrame(function () { navIndicator.classList.add('ready'); });
    }
  }

  window.lifeInboxSpy = function (view) {
    if (view === spyView) return;
    spyView = view;
    navEl.classList.toggle('is-spying', !!view);
    links.forEach(function (a) { a.classList.toggle('is-spied', a.dataset.view === view); });
    moveNavIndicator();
  };

  function currentView() {
    const name = location.hash.replace('#', '');
    return VIEWS.includes(name) ? name : 'capture';
  }

  const TITLES = { overview: 'Overview', capture: 'Home', library: 'Library', ask: 'Ask', organize: 'Organize', today: 'Today', tasks: 'Tasks', settings: 'Settings', calendar: 'Calendar' };
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  let firstView = true;

  function applyView(name, animateIn) {
    document.documentElement.dataset.view = name;
    spyView = null;
    navEl.classList.remove('is-spying');
    links.forEach(function (a) { a.classList.remove('is-spied'); });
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
    const calLink = document.getElementById('calendarIconLink');
    if (calLink) { calLink.classList.toggle('is-active', name === 'calendar'); if (name === 'calendar') calLink.setAttribute('aria-current', 'page'); else calLink.removeAttribute('aria-current'); }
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
  // Only the composer's own tabs: the sign-in dialog reuses the .mode style for its Sign in / Create account
  // tabs, and clicking those used to switch every composer panel off.
  const modes = document.querySelectorAll('.composer .mode');
  const panels = document.querySelectorAll('.composer .mode-panel');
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
    // On the row's bottom line, unless the controls beside the tabs wrapped onto a line of their own:
    // then right under the tab, so it never sits under "Select"
    const below = active.offsetTop + active.offsetHeight;
    const wrapped = Array.prototype.some.call(active.parentElement.children, function (el) {
      return el !== tabInk && el.offsetWidth && el.offsetTop >= below;
    });
    tabInk.style.top = wrapped ? (below - tabInk.offsetHeight) + 'px' : '';
    tabInk.style.bottom = wrapped ? 'auto' : '';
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
  // app.js starts loading tasks before this script runs; if that finished first, its count
  // event was missed and the badge stayed empty. Ask for the counts once more.
  if (typeof refreshTaskCounts === 'function') refreshTaskCounts();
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

  // Classic retains its light/dark switch; the workspace themes have their own complete palette.
  const themeToggle = document.getElementById('themeToggle');
  function paintThemeToggle() {
    const root = document.documentElement;
    const classic = (root.dataset.workspaceTheme || 'classic') === 'classic';
    const light = root.dataset.colorMode === 'light';
    themeToggle.hidden = !classic;
    themeToggle.setAttribute('aria-label', light ? 'Switch to dark theme' : 'Switch to light theme');
    themeToggle.title = light ? 'Switch to dark theme' : 'Switch to light theme';
  }
  document.addEventListener('appearance:changed', paintThemeToggle);
  themeToggle.addEventListener('click', function () {
    if ((document.documentElement.dataset.workspaceTheme || 'classic') !== 'classic') return;
    const nextMode = document.documentElement.dataset.colorMode === 'light' ? 'dark' : 'light';
    window.saveLifeInboxAppearance?.('classic', nextMode).catch(() => {});
  });
  paintThemeToggle();

  // Scroll polish: the bar stays fixed; a thin progress line follows the page.
  // While the page is moving, the looping ambient effects pause (see "is-scrolling" in the CSS),
  // so every frame goes to scrolling and nothing else.
  const root = document.documentElement;
  const pill = document.querySelector('.sidebar');
  const topFade = document.getElementById('topFade');
  const progress = document.getElementById('scrollProgress');
  let ticking = false;
  let scrollEnd = 0;
  let maxScroll = 0;
  function measureScroll() { maxScroll = Math.max(0, root.scrollHeight - window.innerHeight); }
  measureScroll();
  window.addEventListener('resize', measureScroll);
  if ('ResizeObserver' in window) new ResizeObserver(measureScroll).observe(document.body);
  function onScroll() {
    const y = window.scrollY;
    // The navbar looks the same at the top and when scrolled: nothing about it changes with the scroll position.
    topFade.classList.toggle('on', y > 8);
    progress.classList.toggle('on', y > 8);
    progress.style.setProperty('--p', maxScroll > 0 ? Math.min(1, y / maxScroll).toFixed(4) : '0');
    ticking = false;
  }
  window.addEventListener('scroll', function () {
    if (!root.classList.contains('is-scrolling')) root.classList.add('is-scrolling');
    clearTimeout(scrollEnd);
    scrollEnd = setTimeout(function () { root.classList.remove('is-scrolling'); }, 160);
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
    if (!h1 || h1.hasAttribute('data-swap')) return;
    if (!root.classList.contains('hero-intro')) return;
    h1.setAttribute('aria-label', h1.textContent.trim());
    const originalHtml = h1.innerHTML;  // put back when typing is done, so "mind?" is one word again and its colour flows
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
        setTimeout(function () { caret.classList.remove('show'); h1.innerHTML = originalHtml; h1.classList.add('typed'); root.classList.remove('hero-intro'); }, 1500);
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
  // The profile is a real popup: a centred dialog over a dimmed, blurred page. It lives on <body> (the top bar has a
  // transform, which would make a "fixed" popup position itself against the bar instead of the screen).
  const accountBackdrop = document.createElement('div');
  accountBackdrop.className = 'account-backdrop';
  accountBackdrop.hidden = true;
  document.body.append(accountBackdrop, accountPop);
  accountPop.setAttribute('role', 'dialog');
  accountPop.setAttribute('aria-modal', 'true');
  accountPop.setAttribute('aria-label', 'Your profile');
  accountPop.tabIndex = -1;
  function setPop(open) {
    accountPop.hidden = !open;
    accountBackdrop.hidden = !open;
    accountToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) {
      document.dispatchEvent(new CustomEvent('popup:open', {detail: 'account'}));  // one menu at a time
      accountPop.scrollTop = 0;
      accountPop.focus({preventScroll: true});
    }
  }
  document.getElementById('accountClose').addEventListener('click', function () { setPop(false); accountToggle.focus(); });
  // Settings is linked from inside this dialog.  Hiding only the dialog leaves its
  // full-screen backdrop in place, which makes the newly opened Settings page
  // appear frozen because the backdrop receives every click.
  document.getElementById('openSettingsButton').addEventListener('click', function () { setPop(false); });
  document.addEventListener('popup:open', function (e) { if (e.detail !== 'account' && !accountPop.hidden) setPop(false); });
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
  refreshTicker();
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
    if (active > 0 && morePanel.hidden) setMore(true, false);
  }
  // The panel glides open and shut (height, fade and a small drop) with the same easing as the rest of the app
  const calmMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const GLIDE = 'cubic-bezier(0.22, 0.61, 0.36, 1)';
  let moreAnim = null;
  function setMore(open, animate) {
    const was = !morePanel.hidden;
    moreButton.setAttribute('aria-expanded', open ? 'true' : 'false');
    moreButton.classList.toggle('is-open', open);
    if (moreAnim) { moreAnim.cancel(); moreAnim = null; }
    if (open === was) return;
    if (animate === false || calmMotion || !morePanel.animate) { morePanel.hidden = !open; return; }
    morePanel.style.animation = 'none';
    morePanel.hidden = false;
    const full = morePanel.offsetHeight;
    const shut = {height: '0px', opacity: 0, transform: 'translateY(-8px)', paddingTop: '0px', paddingBottom: '0px', borderWidth: '0px'};
    const shown = {height: full + 'px', opacity: 1, transform: 'none', paddingTop: '18px', paddingBottom: '18px', borderWidth: '1px'};
    morePanel.style.overflow = 'hidden';
    moreAnim = morePanel.animate(open ? [shut, shown] : [shown, shut], {duration: open ? 480 : 340, easing: GLIDE, fill: 'both'});
    moreAnim.onfinish = function () {
      moreAnim = null;
      morePanel.style.overflow = '';
      if (!open) morePanel.hidden = true;
      morePanel.getAnimations().forEach(function (an) { an.cancel(); });
    };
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
  moreButton.addEventListener('click', function () { setMore(morePanel.hidden, true); });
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
  const CARD_SELECTOR = '.cluster, .note, .feature, .focus-card, .task, .ins-card, .source, .insight, #view-today .hu, #reminderList > .suggest-row, #suggestList > .suggest-row, .parked-row';
  const TILT_SELECTOR = '.note, .cluster, .focus-card';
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
    if (canTilt && card.matches(TILT_SELECTOR)) {
      // The card leans toward the pointer. Wide cards lean less, so a long row never swings like a door.
      const k = Math.min(1, 300 / (r.width / z));
      card.style.setProperty('--rx', ((0.5 - y / (r.height / z)) * 7 * k).toFixed(2) + 'deg');
      card.style.setProperty('--ry', ((x / (r.width / z) - 0.5) * 8 * k).toFixed(2) + 'deg');
    }
  }
  document.addEventListener('pointerleave', function () { resetTilt(activeCard); activeCard = null; });
})();


// Sort menus: the native dropdown is replaced by a small glass menu that opens and closes smoothly.
// The real <select> stays in the page (hidden), so saving and loading the choice works as before.
(function () {
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const CHEV = '<svg class="sp-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="M7 10l5 5 5-5"/></svg>';
  const TICK = '<svg class="sp-tick" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.2 4.2L19 7"/></svg>';
  let openMenu = null;

  function closeAll(except) {
    if (openMenu && openMenu !== except) { openMenu.close(); }
  }
  document.addEventListener('mousedown', function (e) {
    if (openMenu && !openMenu.root.contains(e.target)) openMenu.close();
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && openMenu) { const m = openMenu; m.close(); m.button.focus(); }
  });

  document.querySelectorAll('.sort-pick').forEach(function (root) {
    const select = root.querySelector('select');
    if (!select) return;
    root.classList.add('is-custom');
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'sp-btn';
    button.setAttribute('aria-haspopup', 'listbox');
    button.setAttribute('aria-expanded', 'false');
    button.setAttribute('aria-label', select.getAttribute('aria-label') || 'Sort');
    button.innerHTML = '<span class="sp-label"></span>' + CHEV;
    const menu = document.createElement('div');
    menu.className = 'sp-menu';
    menu.setAttribute('role', 'listbox');
    menu.hidden = true;
    root.append(button, menu);
    select.addEventListener('change', function () { sync(); });  // also when code changes it

    function items() { return Array.from(menu.querySelectorAll('.sp-item')); }
    function sync() {
      const current = select.options[select.selectedIndex];
      // a short name on the button ("Oldest"), the full one in the menu ("Oldest first")
      button.querySelector('.sp-label').textContent = current ? (current.dataset.short || current.textContent) : '';
      root.dataset.value = select.value;
      items().forEach(function (it) {
        const on = it.dataset.value === select.value;
        it.setAttribute('aria-selected', on ? 'true' : 'false');
        it.classList.toggle('is-on', on);
      });
    }
    Array.from(select.options).forEach(function (opt) {
      const it = document.createElement('button');
      it.type = 'button';
      it.className = 'sp-item';
      it.setAttribute('role', 'option');
      it.dataset.value = opt.value;
      it.innerHTML = '<span></span>' + TICK;
      it.firstChild.textContent = opt.textContent;
      it.addEventListener('click', function (e) {
        e.preventDefault();
        e.stopPropagation();
        if (select.value !== opt.value) {
          select.value = opt.value;
          select.dispatchEvent(new Event('change', {bubbles: true}));
        }
        sync();
        api.close();
        button.focus();
      });
      menu.append(it);
    });

    const api = {
      root: root,
      button: button,
      open: function () {
        closeAll(api);
        sync();
        menu.hidden = false;
        void menu.offsetWidth;
        root.classList.add('is-open');
        button.setAttribute('aria-expanded', 'true');
        openMenu = api;
        const on = menu.querySelector('.sp-item.is-on') || items()[0];
        if (on) on.focus({preventScroll: true});
      },
      close: function () {
        if (!root.classList.contains('is-open')) return;
        root.classList.remove('is-open');
        button.setAttribute('aria-expanded', 'false');
        if (openMenu === api) openMenu = null;
        setTimeout(function () { if (!root.classList.contains('is-open')) menu.hidden = true; }, reduce ? 0 : 220);
      }
    };
    button.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      if (root.classList.contains('is-open')) api.close(); else api.open();
    });
    // The label would otherwise pass clicks on to the hidden select
    root.addEventListener('click', function (e) { e.preventDefault(); });
    menu.addEventListener('keydown', function (e) {
      const list = items();
      const i = list.indexOf(document.activeElement);
      if (e.key === 'ArrowDown') { e.preventDefault(); list[(i + 1) % list.length].focus(); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); list[(i - 1 + list.length) % list.length].focus(); }
    });
    button.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowDown' && !root.classList.contains('is-open')) { e.preventDefault(); api.open(); }
    });
    select.addEventListener('change', sync);
    sync();
    setTimeout(sync, 400);
    window.addEventListener('pageshow', sync);
  });
})();
