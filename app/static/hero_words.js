/* Home headline: "<Word> it. <Word> it." where each word slides out and the next slides in,
 * like Superdesign's hero. Each slot glides to the width of its current word, so the line stays tight.
 * Respects reduced motion (shows the first pair and stays still) and pauses while the tab or page is hidden. */
(function heroWords() {
  'use strict';
  const h1 = document.getElementById('t-capture');
  if (!h1 || !h1.hasAttribute('data-swap')) return;
  function fit(entry) { entry.slot.style.width = entry.sizer.offsetWidth + 'px'; }
  const slots = Array.from(h1.querySelectorAll('.swap-slot')).map(function (slot) {
    const words = slot.dataset.words.split(',');
    // The first words are already in the page's HTML, so the whole headline is there from the first paint.
    let sizer = slot.querySelector('.swap-size');   // invisible, in the flow: it is what the slot measures
    if (!sizer) { sizer = document.createElement('span'); sizer.className = 'swap-size'; sizer.textContent = words[0]; slot.append(sizer); }
    let first = slot.querySelector('.swap-word');
    if (!first) {
      first = document.createElement('span');
      first.className = 'swap-word' + (slot.dataset.shimmer !== undefined ? ' shimmer' : '');
      first.textContent = words[0];
      slot.append(first);
    }
    const entry = { slot: slot, words: words, current: first, sizer: sizer };
    fit(entry);
    return entry;
  });
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(function () { slots.forEach(fit); });
  // The headline is sized with the window, so the slots are re-measured when it changes
  let refitTimer = 0;
  window.addEventListener('resize', function () { clearTimeout(refitTimer); refitTimer = setTimeout(function () { slots.forEach(fit); }, 120); });
  // The floor grid starts exactly where the writing box ends, whatever size the box is
  const view = document.getElementById('view-capture');
  const box = view && view.querySelector('.composer');
  function placeFloor() {
    if (!view || !box || view.hidden) return;
    const z = parseFloat(getComputedStyle(document.documentElement).zoom) || 1;
    const bottom = (box.getBoundingClientRect().bottom - view.getBoundingClientRect().top) / z;
    view.style.setProperty('--hp-floor', Math.round(bottom + 5) + 'px');
  }
  if (box && window.ResizeObserver) new ResizeObserver(placeFloor).observe(box);
  window.addEventListener('resize', placeFloor);
  window.addEventListener('hashchange', function () { setTimeout(placeFloor, 60); });
  document.fonts && document.fonts.ready && document.fonts.ready.then(placeFloor);
  placeFloor();
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (reduced || !slots.length) return;

  let index = 0;
  function swap(entry, word) {
    const next = document.createElement('span');
    next.className = entry.current.className + ' is-in';
    next.textContent = word;
    entry.slot.append(next);
    const old = entry.current;
    entry.current = next;
    entry.sizer.textContent = word;
    entry.slot.style.width = entry.sizer.offsetWidth + 'px';   // the slot glides to the new word's width
    void next.offsetWidth;                                      // start from the "below" position, then glide up
    next.classList.remove('is-in');
    old.classList.add('is-out');
    setTimeout(function () { old.remove(); }, 400);
  }
  function tick() {
    const view = document.getElementById('view-capture');
    if (document.hidden || (view && view.hidden)) return;
    index += 1;
    // both words change in the same frame, so the second one never trails behind
    slots.forEach(function (entry) { swap(entry, entry.words[index % entry.words.length]); });
  }
  setInterval(tick, 3400);
})();
