// The Focus Capsule's task picker: a styled dropdown that sits on top of the real <select>.
// The <select> stays in the page (app.js reads and writes it), so this only mirrors it:
// it re-draws when the options, the value or the disabled flag change.
(function () {
  'use strict';
  const select = document.getElementById('focusTaskSelect');
  const wrap = document.getElementById('focusSelectWrap');
  const trigger = document.getElementById('focusSelectTrigger');
  const menu = document.getElementById('focusSelectMenu');
  const valueEl = document.getElementById('focusSelectValue');
  if (!select || !wrap || !trigger || !menu || !valueEl) return;

  const CHECK = '<svg class="fs-check" viewBox="0 0 20 20" aria-hidden="true"><path d="m4.5 10.5 3.5 3.5 7.5-8"/></svg>';
  let isOpen = false;
  let active = -1;
  let closeTimer = null;

  function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, function (c) { return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]; });
  }
  function entries() {
    return Array.prototype.map.call(select.options, function (o) {
      return {value: o.value, text: o.dataset.text || o.textContent, due: o.dataset.due || ''};
    });
  }
  // "31 Oct", "Today", "Tomorrow"; late ones are flagged
  function dueInfo(iso) {
    if (!iso) return null;
    const day = new Date(String(iso).slice(0, 10) + 'T12:00:00');
    if (isNaN(day)) return null;
    const today = new Date(); today.setHours(12, 0, 0, 0);
    const diff = Math.round((day - today) / 86400000);
    if (diff === 0) return {label: 'Today', late: false};
    if (diff === 1) return {label: 'Tomorrow', late: false};
    return {label: day.toLocaleDateString([], {day: 'numeric', month: 'short'}), late: diff < 0};
  }

  function render() {
    const list = entries();
    const selected = select.selectedIndex < 0 ? 0 : select.selectedIndex;
    const current = list[selected];
    valueEl.textContent = current ? current.text : 'General focus';
    valueEl.classList.toggle('is-general', !current || current.value === '');
    trigger.disabled = select.disabled;
    wrap.classList.toggle('is-disabled', select.disabled);
    menu.innerHTML = list.map(function (item, i) {
      const due = dueInfo(item.due);
      const general = item.value === '';
      return '<div class="fs-item' + (i === selected ? ' is-selected' : '') + (general ? ' is-general' : '') + '" role="option" id="fs-opt-' + i + '" data-i="' + i + '" aria-selected="' + (i === selected) + '">'
        + CHECK + '<span class="fs-text">' + escapeHtml(item.text) + '</span>'
        + (due ? '<span class="fs-due' + (due.late ? ' is-late' : '') + '">' + escapeHtml(due.label) + '</span>' : '') + '</div>';
    }).join('');
    if (isOpen) highlight(active >= 0 ? active : selected, false);
  }

  function highlight(i, scroll) {
    const items = menu.querySelectorAll('.fs-item');
    if (!items.length) return;
    active = Math.max(0, Math.min(items.length - 1, i));
    items.forEach(function (el, n) { el.classList.toggle('is-active', n === active); });
    trigger.setAttribute('aria-activedescendant', 'fs-opt-' + active);
    if (scroll !== false) items[active].scrollIntoView({block: 'nearest'});
  }

  function open() {
    if (isOpen || select.disabled) return;
    clearTimeout(closeTimer);
    isOpen = true;
    menu.hidden = false;
    // Open upward when the space below is tight
    const rect = trigger.getBoundingClientRect();
    const need = Math.min(menu.scrollHeight, 288) + 16;
    wrap.classList.toggle('opens-up', window.innerHeight - rect.bottom < need && rect.top > window.innerHeight - rect.bottom);
    trigger.setAttribute('aria-expanded', 'true');
    void menu.offsetWidth;
    menu.classList.add('is-open');
    highlight(select.selectedIndex < 0 ? 0 : select.selectedIndex);
  }
  function close(returnFocus) {
    if (!isOpen) return;
    isOpen = false;
    menu.classList.remove('is-open');
    trigger.setAttribute('aria-expanded', 'false');
    trigger.removeAttribute('aria-activedescendant');
    closeTimer = setTimeout(function () { menu.hidden = true; }, 260);
    if (returnFocus) trigger.focus({preventScroll: true});
  }
  function choose(i) {
    if (i < 0 || i >= select.options.length) return;
    const changed = select.selectedIndex !== i;
    select.selectedIndex = i;
    render();
    if (changed) select.dispatchEvent(new Event('change', {bubbles: true}));
    close(true);
  }

  trigger.addEventListener('click', function () { isOpen ? close(false) : open(); });
  trigger.addEventListener('keydown', function (e) {
    const last = select.options.length - 1;
    if (!isOpen) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); open(); }
      return;
    }
    if (e.key === 'ArrowDown') { e.preventDefault(); highlight(active + 1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); highlight(active - 1); }
    else if (e.key === 'Home') { e.preventDefault(); highlight(0); }
    else if (e.key === 'End') { e.preventDefault(); highlight(last); }
    else if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); choose(active); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(true); }
    else if (e.key === 'Tab') { close(false); }
  });
  menu.addEventListener('mousemove', function (e) {
    const item = e.target.closest('.fs-item');
    if (item && Number(item.dataset.i) !== active) highlight(Number(item.dataset.i), false);
  });
  menu.addEventListener('click', function (e) {
    const item = e.target.closest('.fs-item');
    if (item) choose(Number(item.dataset.i));
  });
  menu.addEventListener('mousedown', function (e) { e.preventDefault(); }); // keep focus on the button
  document.addEventListener('pointerdown', function (e) { if (isOpen && !wrap.contains(e.target)) close(false); });
  window.addEventListener('hashchange', function () { close(false); });

  // Mirror the <select>: app.js sets .value / .disabled directly and replaces the options
  ['value', 'disabled'].forEach(function (prop) {
    const desc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, prop);
    if (!desc || !desc.set) return;
    Object.defineProperty(select, prop, {
      configurable: true,
      get: function () { return desc.get.call(select); },
      set: function (v) { desc.set.call(select, v); render(); }
    });
  });
  new MutationObserver(render).observe(select, {childList: true});
  select.addEventListener('change', render);
  render();
})();
