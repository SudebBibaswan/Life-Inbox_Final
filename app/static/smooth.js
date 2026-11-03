// Buttery scrolling on desktop. The mouse wheel and trackpad glide to where you scrolled instead of
// jumping in steps, so everything tied to the scroll (the front page tour, the heading, the navbar pill)
// eases along with it. Keys, the scrollbar, links and screen changes keep the browser's own scrolling,
// and anything that scrolls on its own inside the page (menus, the editor, a long text box) keeps its wheel.
(function () {
  const fine = window.matchMedia('(hover: hover) and (pointer: fine)');
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)');
  const page = document.scrollingElement || document.documentElement;
  const EASE = 0.1;    // share of the remaining distance covered per 60 Hz frame
  let target = window.scrollY;
  let current = target;
  let running = false;
  let last = 0;

  function maxScroll() { return Math.max(0, page.scrollHeight - window.innerHeight); }

  // Does something under the pointer want this wheel for itself?
  function ownsWheel(node, dy) {
    for (let el = node; el && el.nodeType === 1 && el !== document.body && el !== document.documentElement; el = el.parentElement) {
      if (el.scrollHeight <= el.clientHeight + 1) continue;
      if (!/(auto|scroll|overlay)/.test(getComputedStyle(el).overflowY)) continue;
      if (dy < 0 ? el.scrollTop > 0 : el.scrollTop + el.clientHeight < el.scrollHeight - 1) return true;
    }
    return false;
  }
  function leaveAlone(e) {
    return e.defaultPrevented || e.ctrlKey || e.metaKey || !fine.matches || calm.matches ||
      Math.abs(e.deltaX) > Math.abs(e.deltaY) ||
      document.documentElement.classList.contains('editor-open') ||
      document.body.classList.contains('palette-open') ||
      ownsWheel(e.target, e.deltaY);
  }

  function step(now) {
    const dt = Math.min(64, now - last);
    last = now;
    // the same glide at 60 Hz and at 120 Hz
    current += (target - current) * (1 - Math.pow(1 - EASE, dt / 16.667));
    if (Math.abs(target - current) < 0.35) current = target;
    window.scrollTo({top: current, behavior: 'instant'});
    if (current === target) { running = false; return; }
    requestAnimationFrame(step);
  }

  window.addEventListener('wheel', function (e) {
    if (leaveAlone(e)) return;
    e.preventDefault();
    const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? window.innerHeight : 1;
    if (!running) current = target = window.scrollY;
    target = Math.max(0, Math.min(maxScroll(), target + e.deltaY * unit));
    if (!running && target !== current) {
      running = true;
      last = performance.now();
      requestAnimationFrame(step);
    }
  }, {passive: false});

  // ---- The same glide inside small scrolling panels (notifications, the copilot, the chats list).
  // It runs before the page's wheel guards, and only while the list can still move that way; at an end the
  // wheel is left to them (so the page behind never scrolls).
  const INNER = '.bp-list, .cop-body, .ask-side-list';
  const INNER_EASE = 0.16;
  const glides = new WeakMap();
  function glide(box, g) {
    const now = performance.now();
    const dt = Math.min(64, now - g.last);
    g.last = now;
    g.current += (g.target - g.current) * (1 - Math.pow(1 - INNER_EASE, dt / 16.667));
    if (Math.abs(g.target - g.current) < 0.35) g.current = g.target;
    box.scrollTop = g.current;
    if (g.current === g.target) { g.running = false; return; }
    requestAnimationFrame(() => glide(box, g));
  }
  window.addEventListener('wheel', function (e) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || !fine.matches || calm.matches || Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;
    const box = e.target.closest && e.target.closest(INNER);
    if (!box || box.scrollHeight <= box.clientHeight + 1) return;
    let g = glides.get(box);
    if (!g) { g = {current: box.scrollTop, target: box.scrollTop, running: false, last: 0}; glides.set(box, g); }
    if (!g.running) g.current = g.target = box.scrollTop;
    const max = box.scrollHeight - box.clientHeight;
    const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? box.clientHeight : 1;
    const next = Math.max(0, Math.min(max, g.target + e.deltaY * unit));
    if (next === g.target && !g.running) return;  // at the end already: the page's guard keeps the page still
    e.preventDefault();
    e.stopImmediatePropagation();
    g.target = next;
    if (!g.running) { g.running = true; g.last = performance.now(); requestAnimationFrame(() => glide(box, g)); }
  }, {passive: false, capture: true});

  // Anything else that moves the page (keys, scrollbar, a link, switching screens) takes over at once
  window.addEventListener('scroll', function () {
    if (!running) { current = target = window.scrollY; return; }
    if (Math.abs(window.scrollY - current) > 3) { running = false; current = target = window.scrollY; }
  }, {passive: true});
})();
