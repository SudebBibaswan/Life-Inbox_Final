// Overview motion: numbers count up, and the calendar slides when you change month.
// Pure polish: nothing here changes data, and with "reduce motion" on everything is set instantly.
(function () {
  'use strict';
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const ids = ['homeItemCount', 'homeOpenCount', 'homeDoneCount'];
  const easeOut = function (t) { return t >= 1 ? 1 : 1 - Math.pow(2, -10 * t); };

  function countTo(el, to) {
    const from = Number(el.dataset.last || 0);
    el.dataset.last = String(to);
    if (reduce || from === to) {
      el.dataset.counting = '1';                      // our own write: the observer must ignore it
      if (el.textContent !== String(to)) el.textContent = String(to);
      setTimeout(function () { el.dataset.counting = ''; }, 0);
      return;
    }
    const start = performance.now();
    const dur = Math.min(1100, 520 + Math.abs(to - from) * 14);
    const token = String(start);
    el.dataset.token = token;
    (function frame(now) {
      if (el.dataset.token !== token) return;       // a newer count took over
      const k = Math.min(1, (now - start) / dur);
      el.textContent = String(Math.round(from + (to - from) * easeOut(k)));
      if (k < 1) requestAnimationFrame(frame);
      else el.dataset.counting = '';
    })(start);
    el.dataset.counting = '1';
  }

  const observers = [];
  ids.forEach(function (id) {
    const el = document.getElementById(id);
    if (!el) return;
    const mo = new MutationObserver(function () {
      if (el.dataset.counting === '1') return;      // our own writes
      const value = parseInt(el.textContent, 10);
      if (isNaN(value)) return;
      if (String(value) === el.dataset.last && el.dataset.final === String(value)) return;   // nothing new
      el.dataset.final = String(value);
      countTo(el, value);
    });
    mo.observe(el, {childList: true, characterData: true, subtree: true});
    observers.push(mo);
  });

  // Coming back to Overview replays the count from zero
  window.addEventListener('hashchange', function () {
    if (location.hash !== '#overview') return;
    ids.forEach(function (id) {
      const el = document.getElementById(id);
      if (!el || !el.dataset.final) return;
      el.dataset.last = '0';
      el.dataset.counting = '';
      countTo(el, Number(el.dataset.final));
    });
  });

  // Month arrows: the grid glides in from the side you are heading to
  [['homeMonthPrev', 'slide-prev'], ['homeMonthNext', 'slide-next']].forEach(function (pair) {
    const btn = document.getElementById(pair[0]);
    const grid = document.getElementById('homeCalendarGrid');
    if (!btn || !grid || reduce) return;
    btn.addEventListener('click', function () {
      grid.classList.remove('slide-prev', 'slide-next');
      void grid.offsetWidth;
      grid.classList.add(pair[1]);
      const label = document.getElementById('homeMonthLabel');
      if (label) { label.classList.remove('swap'); void label.offsetWidth; label.classList.add('swap'); }
    });
    grid.addEventListener('animationend', function () { grid.classList.remove('slide-prev', 'slide-next'); });
  });
})();
