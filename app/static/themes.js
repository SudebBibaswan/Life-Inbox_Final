/* ==========================================================================
   Life Inbox — Theme Visual Identity Hydrator (Cosmic Stardust & Cutie Patootie)
   Cleanly attaches and tears down lightweight atmospheric layers, quote badge,
   companion SVG slots, empty/loading illustrations, and micro-celebrations
   based on `document.documentElement.dataset.workspaceTheme`.
   ========================================================================== */
(function () {
  'use strict';

  const SLOT_ASSETS = {
    // Character asset slots (drop-in replacements supported; see ASSET_SLOTS.md)
    doraemon: '/static/assets/themes/cutie/doraemon-slot.svg',
    shinchan: '/static/assets/themes/cutie/shinchan-slot.svg'
  };

  const CUTIE_ASSETS = {
    teddyWaving: '/static/assets/themes/cutie/teddy-waving.svg',
    teddySitting: '/static/assets/themes/cutie/teddy-sitting.svg',
    teddyBook: '/static/assets/themes/cutie/teddy-book.svg',
    teddySleeping: '/static/assets/themes/cutie/teddy-sleeping.svg',
    teddyStar: '/static/assets/themes/cutie/teddy-star.svg',
    teddyHeart: '/static/assets/themes/cutie/teddy-heart.svg',
    doraemonSlot: SLOT_ASSETS.doraemon,
    shinchanSlot: SLOT_ASSETS.shinchan
  };

  window.LIFE_INBOX_THEME_ASSETS = {
    slots: SLOT_ASSETS,
    cutie: CUTIE_ASSETS
  };

  const reducedMotionQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
  function prefersReducedMotion() {
    return Boolean(reducedMotionQuery && reducedMotionQuery.matches);
  }

  function currentTheme() {
    return document.documentElement.dataset.workspaceTheme || 'classic';
  }

  function clearThemeDecorNodes() {
    document.querySelectorAll('[data-theme-decor="true"]').forEach(el => el.remove());
    document.querySelectorAll('[data-theme-hydrated]').forEach(el => {
      delete el.dataset.themeHydrated;
    });
  }

  function makeSvgEl(tag, attrs = {}) {
    const el = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
    return el;
  }

  function createCosmicConstellationSvg() {
    const svg = makeSvgEl('svg', {
      class: 'cosmic-constellations',
      viewBox: '0 0 1200 800',
      preserveAspectRatio: 'xMidYMid slice',
      'aria-hidden': 'true'
    });
    const pathAttrs = {
      fill: 'none',
      stroke: 'rgba(197, 182, 255, 0.22)',
      'stroke-width': '1',
      'stroke-dasharray': '3 5'
    };
    // Delicate upper-right celestial constellation
    svg.appendChild(makeSvgEl('path', Object.assign({ d: 'M890 120 L955 155 L1035 128 L1095 192 L1018 242 L955 155' }, pathAttrs)));
    // Quiet lower-left constellation
    svg.appendChild(makeSvgEl('path', Object.assign({ d: 'M120 620 L195 575 L270 612 L335 552' }, pathAttrs)));

    const stars = [
      [890, 120, 2.2], [955, 155, 2.8], [1035, 128, 2.1], [1095, 192, 2.5], [1018, 242, 2.0],
      [120, 620, 2.0], [195, 575, 2.6], [270, 612, 2.1], [335, 552, 2.5]
    ];
    for (const [cx, cy, r] of stars) {
      svg.appendChild(makeSvgEl('circle', { cx, cy, r: r * 2.5, fill: 'rgba(147, 126, 249, 0.24)' }));
      svg.appendChild(makeSvgEl('circle', { cx, cy, r, fill: '#f3f0ff' }));
    }
    return svg;
  }

  function createCosmicEmptySvg() {
    const svg = makeSvgEl('svg', { viewBox: '0 0 96 72', fill: 'none', 'aria-hidden': 'true' });
    svg.appendChild(makeSvgEl('path', {
      d: 'M16 44 L36 24 L56 36 L78 18',
      stroke: 'rgba(197, 182, 255, 0.5)',
      'stroke-width': '1.4',
      'stroke-dasharray': '3 3',
      'stroke-linecap': 'round'
    }));
    [[16, 44, 2.5], [36, 24, 3.2], [56, 36, 2.6], [78, 18, 3.4]].forEach(([cx, cy, r]) => {
      svg.appendChild(makeSvgEl('circle', { cx, cy, r: r + 3, fill: 'rgba(147, 126, 249, 0.2)' }));
      svg.appendChild(makeSvgEl('circle', { cx, cy, r, fill: '#e9e4ff' }));
    });
    svg.appendChild(makeSvgEl('path', {
      d: 'M64 52 L65.5 55.5 L69 57 L65.5 58.5 L64 62 L62.5 58.5 L59 57 L62.5 55.5 Z',
      fill: '#7de2f4'
    }));
    return svg;
  }

  function makeCompanion(src, alt, extraClass = '', slotName = null) {
    const wrap = document.createElement('span');
    wrap.className = `cutie-companion ${extraClass}`.trim();
    wrap.dataset.themeDecor = 'true';
    wrap.setAttribute('aria-hidden', alt ? 'false' : 'true');
    if (slotName) wrap.dataset.assetSlot = slotName;
    const img = document.createElement('img');
    img.src = src;
    img.alt = alt || '';
    img.loading = 'lazy';
    img.decoding = 'async';
    wrap.appendChild(img);
    return wrap;
  }

  function syncAtmosphericLayer(theme) {
    const existing = document.getElementById('themeAtmoLayer');
    if (existing) existing.remove();
    if (theme === 'classic') return;

    const layer = document.createElement('div');
    layer.id = 'themeAtmoLayer';
    layer.setAttribute('aria-hidden', 'true');
    layer.dataset.themeDecor = 'true';

    if (theme === 'cosmic') {
      layer.className = 'theme-atmo-layer cosmic-sky';
      layer.innerHTML =
        '<div class="cosmic-nebula cosmic-nebula-1"></div>' +
        '<div class="cosmic-nebula cosmic-nebula-2"></div>' +
        '<div class="cosmic-stars cosmic-stars-far"></div>' +
        '<div class="cosmic-stars cosmic-stars-mid"></div>' +
        '<div class="cosmic-stars cosmic-stars-near"></div>';
      layer.appendChild(createCosmicConstellationSvg());
      if (!prefersReducedMotion()) {
        const m1 = document.createElement('div');
        m1.className = 'cosmic-shooting-star m1';
        const m2 = document.createElement('div');
        m2.className = 'cosmic-shooting-star m2';
        layer.append(m1, m2);
      }
    } else if (theme === 'cutie') {
      layer.className = 'theme-atmo-layer cutie-sky';
      layer.innerHTML =
        '<div class="cutie-pastel-sparkles"></div>' +
        '<div class="cutie-cloud c1"></div>' +
        '<div class="cutie-cloud c2"></div>';
    }

    document.body.prepend(layer);
  }

  function syncHomeSlots(theme) {
    const homeHeader = document.querySelector('#view-home .home-header');
    const captureCta = homeHeader ? homeHeader.querySelector('.home-capture-cta') : null;

    const oldQuote = document.getElementById('cosmicQuote');
    if (oldQuote) oldQuote.remove();
    homeHeader?.querySelector('.cutie-home-companions')?.remove();
    document.querySelector('.home-quick-card .cutie-quick-badge')?.remove();

    if (theme === 'cosmic') {
      if (homeHeader) {
        const quote = document.createElement('figure');
        quote.id = 'cosmicQuote';
        quote.className = 'cosmic-quote cosmic-marquee';
        quote.dataset.themeDecor = 'true';
        quote.innerHTML =
          '<div class="cosmic-marquee-stars" aria-hidden="true"></div>' +
          '<blockquote class="cosmic-marquee-text">' +
          '<span class="cosmic-quote-star" aria-hidden="true">✦</span>' +
          '<span>We are made of stardust</span>' +
          '<span class="cosmic-quote-star" aria-hidden="true">✦</span>' +
          '</blockquote>' +
          '<figcaption class="cosmic-marquee-author">~ Carl Sagan</figcaption>';
        homeHeader.insertAdjacentElement('afterend', quote);
      }
    } else if (theme === 'cutie') {
      if (homeHeader && captureCta) {
        const buddies = document.createElement('div');
        buddies.className = 'cutie-home-companions';
        buddies.dataset.themeDecor = 'true';
        buddies.setAttribute('aria-hidden', 'true');
        buddies.appendChild(makeCompanion(CUTIE_ASSETS.teddyWaving, '', 'cutie-companion-wave'));
        buddies.appendChild(makeCompanion(CUTIE_ASSETS.doraemonSlot, '', 'cutie-slot-doraemon', 'doraemon'));
        homeHeader.insertBefore(buddies, captureCta);
      }
      const quickHead = document.querySelector('.home-quick-card .home-card-head');
      const quickIcon = quickHead?.querySelector('.home-card-icon');
      if (quickHead && quickIcon) {
        const quickBuddy = makeCompanion(CUTIE_ASSETS.doraemonSlot, '', 'cutie-quick-badge', 'doraemon');
        quickIcon.insertAdjacentElement('beforebegin', quickBuddy);
      }
    }
  }

  function syncFocusCapsule(theme) {
    const card = document.querySelector('.focus-capsule-card');
    if (!card) return;

    const isDone = (document.getElementById('focusStatus')?.textContent || '').includes('complete');
    const desiredState = theme === 'cutie' ? `cutie:${isDone ? 'done' : 'idle'}` : theme;
    if (card.dataset.themeCapsuleState === desiredState) return;
    card.dataset.themeCapsuleState = desiredState;

    card.querySelector('.cosmic-capsule-stars')?.remove();
    card.querySelector('.cutie-focus-buddies')?.remove();

    if (theme === 'cosmic') {
      const stars = document.createElement('div');
      stars.className = 'cosmic-capsule-stars';
      stars.dataset.themeDecor = 'true';
      stars.setAttribute('aria-hidden', 'true');
      card.prepend(stars);
    } else if (theme === 'cutie') {
      const head = card.querySelector('.home-card-head');
      if (head) {
        const buddies = document.createElement('div');
        buddies.className = 'cutie-focus-buddies';
        buddies.dataset.themeDecor = 'true';
        buddies.setAttribute('aria-hidden', 'true');
        buddies.appendChild(makeCompanion(isDone ? CUTIE_ASSETS.teddyStar : CUTIE_ASSETS.teddySleeping, '', ''));
        buddies.appendChild(makeCompanion(CUTIE_ASSETS.doraemonSlot, '', 'cutie-slot-doraemon', 'doraemon'));
        head.appendChild(buddies);
      }
    }
  }

  function syncCaptureAndAsk(theme) {
    document.querySelector('#view-capture .cutie-capture-companions')?.remove();
    document.querySelector('#askHello .cutie-ask-buddies')?.remove();

    if (theme === 'cutie') {
      const capHead = document.querySelector('#view-capture .view-head p');
      if (capHead) {
        const buddies = document.createElement('span');
        buddies.className = 'cutie-capture-companions';
        buddies.dataset.themeDecor = 'true';
        buddies.setAttribute('aria-hidden', 'true');
        buddies.appendChild(makeCompanion(CUTIE_ASSETS.shinchanSlot, '', 'cutie-slot-shinchan', 'shinchan'));
        buddies.appendChild(makeCompanion(CUTIE_ASSETS.teddyHeart, '', ''));
        capHead.appendChild(buddies);
      }

      const askHello = document.getElementById('askHello');
      const askTitle = document.getElementById('t-ask');
      if (askHello && askTitle) {
        const buddies = document.createElement('div');
        buddies.className = 'cutie-empty-scene cutie-ask-buddies';
        buddies.dataset.themeDecor = 'true';
        buddies.setAttribute('aria-hidden', 'true');
        buddies.appendChild(makeCompanion(CUTIE_ASSETS.teddyHeart, '', ''));
        buddies.appendChild(makeCompanion(CUTIE_ASSETS.shinchanSlot, '', 'is-buddy cutie-slot-shinchan', 'shinchan'));
        askTitle.insertAdjacentElement('beforebegin', buddies);
      }
    }
  }

  function hydrateEmptyAndLoadingContainers(theme) {
    if (theme === 'classic') return;

    const hydrateLargeEmpty = (container, primaryAsset, buddySlot = null, slotName = null) => {
      if (!container || container.dataset.themeHydrated === theme) return;
      container.dataset.themeHydrated = theme;
      const old = container.querySelector('[data-theme-decor="true"]');
      if (old) old.remove();

      if (theme === 'cosmic') {
        const wrap = document.createElement('div');
        wrap.className = 'theme-empty-graphic';
        wrap.dataset.themeDecor = 'true';
        wrap.appendChild(createCosmicEmptySvg());
        container.prepend(wrap);
      } else if (theme === 'cutie') {
        const wrap = document.createElement('div');
        wrap.className = 'cutie-empty-scene';
        wrap.dataset.themeDecor = 'true';
        wrap.setAttribute('aria-hidden', 'true');
        wrap.appendChild(makeCompanion(primaryAsset, '', ''));
        if (buddySlot) {
          wrap.appendChild(makeCompanion(buddySlot, '', 'is-buddy', slotName));
        }
        container.prepend(wrap);
      }
    };

    const notesRoot = document.getElementById('notes');
    if (notesRoot) {
      const emptyEl = notesRoot.querySelector('.panel.muted, .empty-card');
      if (emptyEl) hydrateLargeEmpty(emptyEl, CUTIE_ASSETS.teddyBook, CUTIE_ASSETS.doraemonSlot, 'doraemon');

      const hasSkel = notesRoot.querySelector('.skel-card');
      const existingLoad = notesRoot.querySelector('.cutie-loading-banner');
      if (hasSkel && theme === 'cutie' && !existingLoad) {
        const banner = document.createElement('div');
        banner.className = 'cutie-loading-banner';
        banner.dataset.themeDecor = 'true';
        banner.innerHTML = `<img src="${CUTIE_ASSETS.teddySleeping}" alt="" aria-hidden="true" /><span>Gathering your cozy notes…</span>`;
        notesRoot.prepend(banner);
      } else if ((!hasSkel || theme !== 'cutie') && existingLoad) {
        existingLoad.remove();
      }
    }

    const tasksRoot = document.getElementById('tasks');
    if (tasksRoot) {
      const emptyEl = tasksRoot.querySelector('.panel.muted, .empty-card');
      if (emptyEl) hydrateLargeEmpty(emptyEl, CUTIE_ASSETS.teddyStar);

      const hasSkel = tasksRoot.querySelector('.skel-card');
      const existingLoad = tasksRoot.querySelector('.cutie-loading-banner');
      if (hasSkel && theme === 'cutie' && !existingLoad) {
        const banner = document.createElement('div');
        banner.className = 'cutie-loading-banner';
        banner.dataset.themeDecor = 'true';
        banner.innerHTML = `<img src="${CUTIE_ASSETS.teddyStar}" alt="" aria-hidden="true" /><span>Checking your to-dos…</span>`;
        tasksRoot.prepend(banner);
      } else if ((!hasSkel || theme !== 'cutie') && existingLoad) {
        existingLoad.remove();
      }
    }

    document.querySelectorAll('#orgGroups .empty-card, #focusList .empty-card, #upcomingList .empty-card, #parkedList .empty-card').forEach(el => {
      hydrateLargeEmpty(el, CUTIE_ASSETS.teddySitting);
    });

    if (theme === 'cutie') {
      document.querySelectorAll('.home-empty').forEach(el => {
        if (el.dataset.themeHydrated === 'cutie') return;
        const txt = (el.textContent || '').trim();
        if (!txt || txt.startsWith('Ideas don')) return;
        el.dataset.themeHydrated = 'cutie';
        const mini = document.createElement('span');
        mini.className = 'cutie-mini-empty';
        mini.dataset.themeDecor = 'true';
        mini.setAttribute('aria-hidden', 'true');
        const img = document.createElement('img');
        img.src = txt.includes('Loading') ? CUTIE_ASSETS.teddySleeping : CUTIE_ASSETS.teddySitting;
        img.alt = '';
        mini.appendChild(img);
        el.prepend(mini);
      });
    }
  }

  function burstFromElement(targetEl, colors) {
    if (!targetEl || prefersReducedMotion()) return;
    const rect = targetEl.getBoundingClientRect();
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    for (let i = 0; i < 12; i++) {
      const dot = document.createElement('span');
      dot.className = 'cosmic-spark-dot';
      dot.style.left = `${cx}px`;
      dot.style.top = `${cy}px`;
      dot.style.background = colors[i % colors.length];
      dot.style.boxShadow = `0 0 8px ${colors[i % colors.length]}`;
      const angle = (i / 12) * Math.PI * 2 + (Math.random() - 0.5) * 0.35;
      const dist = 26 + Math.random() * 28;
      dot.style.setProperty('--dx', `${Math.cos(angle) * dist}px`);
      dot.style.setProperty('--dy', `${Math.sin(angle) * dist}px`);
      document.body.appendChild(dot);
      setTimeout(() => dot.remove(), 900);
    }
  }

  function triggerCaptureCelebration(sourceBtn) {
    const theme = currentTheme();
    if (theme === 'classic') return;

    const targetBox = sourceBtn?.closest?.('.composer, .home-quick-card') || sourceBtn;
    if (theme === 'cosmic') {
      targetBox?.classList.remove('cosmic-capture-flash');
      void targetBox?.offsetWidth;
      targetBox?.classList.add('cosmic-capture-flash');
      burstFromElement(sourceBtn || targetBox, ['#c5b6ff', '#7de2f4', '#fde68a', '#ffffff']);
    } else if (theme === 'cutie') {
      targetBox?.classList.remove('cutie-capture-pop');
      void targetBox?.offsetWidth;
      targetBox?.classList.add('cutie-capture-pop');
      burstFromElement(sourceBtn || targetBox, ['#f48fb1', '#a678d6', '#6ecde0', '#ffd166', '#98e6c8']);
    }
  }

  function wireCelebrationObservers() {
    // Watch completion feedback on tasks and Home checklists
    document.addEventListener('click', event => {
      const theme = currentTheme();
      if (theme === 'classic') return;
      const box = event.target.closest?.('.task .check, .focus-card .check, .home-task-mark');
      if (!box) return;
      const colors = theme === 'cosmic'
        ? ['#c5b6ff', '#7de2f4', '#fde68a', '#ffffff']
        : ['#f48fb1', '#b69bd7', '#7dd3fc', '#ffd166', '#86efac'];
      burstFromElement(box, colors);
    }, { passive: true });

    // Watch Save Note button flash text & Home status updates
    const noteStatusEl = document.getElementById('noteStatus');
    const homeStatusEl = document.getElementById('homeStatus');
    const addNoteBtn = document.getElementById('addNoteButton');
    const homeCaptureBtn = document.getElementById('homeCaptureButton');

    const statusObserver = new MutationObserver(mutations => {
      for (const m of mutations) {
        const text = (m.target.textContent || '').trim();
        if (!text) continue;
        if (m.target === homeStatusEl && text.includes('Saved')) {
          triggerCaptureCelebration(homeCaptureBtn);
        } else if (m.target === noteStatusEl && (text.includes('Saved') || text.includes('Updated'))) {
          triggerCaptureCelebration(addNoteBtn);
        }
      }
    });
    if (noteStatusEl) statusObserver.observe(noteStatusEl, { childList: true, characterData: true, subtree: true });
    if (homeStatusEl) statusObserver.observe(homeStatusEl, { childList: true, characterData: true, subtree: true });

    if (addNoteBtn) {
      const btnObs = new MutationObserver(() => {
        if ((addNoteBtn.textContent || '').includes('Saved ✓') || (addNoteBtn.textContent || '').includes('Updated ✓')) {
          triggerCaptureCelebration(addNoteBtn);
        }
      });
      btnObs.observe(addNoteBtn, { childList: true, characterData: true, subtree: true });
    }

    // Scoped container observer for empty states, skeletons, and Focus Capsule updates
    let scheduled = false;
    const scheduleHydrate = () => {
      if (scheduled) return;
      scheduled = true;
      requestAnimationFrame(() => {
        scheduled = false;
        const theme = currentTheme();
        hydrateEmptyAndLoadingContainers(theme);
        if (theme === 'cutie') syncFocusCapsule('cutie');
      });
    };

    const listObserver = new MutationObserver(scheduleHydrate);
    ['notes', 'tasks', 'orgGroups', 'focusList', 'upcomingList', 'parkedList', 'homeFocus', 'homeUpcoming', 'homeRecent', 'homeTopics', 'homeParkingItems', 'bellList', 'focusStatus'].forEach(id => {
      const el = document.getElementById(id);
      if (el) listObserver.observe(el, { childList: true });
    });
  }

  let initialApplied = false;
  let lastTheme = null;

  function applyThemeDecorations(explicitChange = false) {
    const theme = currentTheme();
    clearThemeDecorNodes();
    syncAtmosphericLayer(theme);
    syncHomeSlots(theme);
    syncFocusCapsule(theme);
    syncCaptureAndAsk(theme);
    hydrateEmptyAndLoadingContainers(theme);

    if (explicitChange && initialApplied && theme !== lastTheme) {
      if (theme === 'cosmic' && window.lifeInboxToast) {
        window.lifeInboxToast('We are made of stardust ~ Carl Sagan ✦', 'success');
        const lastToast = document.querySelector('#toasts .toast:last-child');
        if (lastToast) lastToast.classList.add('cosmic-intro-toast');
      } else if (theme === 'cutie' && window.lifeInboxToast) {
        window.lifeInboxToast('Cutie Patootie mode activated — say hi to your cozy companions!', 'success');
      }
    }
    initialApplied = true;
    lastTheme = theme;
  }

  document.addEventListener('appearance:changed', () => {
    applyThemeDecorations(true);
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => {
      wireCelebrationObservers();
      applyThemeDecorations(false);
    });
  } else {
    wireCelebrationObservers();
    applyThemeDecorations(false);
  }
})();
