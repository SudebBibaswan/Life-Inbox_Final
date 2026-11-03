// ---- Help while writing a note ----
// * The next word, in soft grey after the cursor, from words you have written before. Tab (or →) takes it.
// * Autocorrect for clear typos only (spelling.js decides); Backspace right after puts your word back, and
//   that word is left alone from then on, on every device. Names and Hinglish are never changed.
// Everything comes from /api/writing (your own notes) and a word list; nothing is sent while you type.
(() => {
  const WORD_AT_END = /([A-Za-z][A-Za-z']*)$/;
  const BOUNDARY = /^[ .,!?;:)]$/;
  const STALE_MS = 30000;
  let model = null;
  let loadedAt = 0;
  let dictionary = null;  // real English words (words-en.txt), fetched once

  const loadDictionary = () => dictionary || (dictionary = fetch('/static/words-en.txt')
    .then(r => (r.ok ? r.text() : ''))
    .then(text => window.LifeInboxSpelling.parseWordList(text))
    .catch(() => new Map()));

  async function load() {
    loadedAt = Date.now();
    try {
      const [r, dict] = await Promise.all([fetch('/api/writing'), loadDictionary()]);
      if (!r.ok) return;
      const d = await r.json();
      const words = new Map(d.words.map(([w, n]) => [w.toLowerCase(), {form: w, n}]));
      model = {
        suggest: d.suggest, autocorrect: d.autocorrect, next: d.next, words,
        speller: window.LifeInboxSpelling.createSpeller({dict, mine: words, next: d.next, fixes: d.fixes, keep: d.keep}),
        list: [...words.entries()].map(([low, v]) => ({low, form: v.form, score: v.n * 3}))
          .concat(d.common.filter(w => !words.has(w)).map(w => ({low: w, form: w, score: 1, common: true}))),
      };
    } catch { /* writing help is optional */ }
  }
  window.reloadWritingHelp = load;

  // A word you put back is kept as you wrote it, here and next time
  const keepWord = word => {
    model.speller.keep(word);
    fetch('/api/writing', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({keep: word})}).catch(() => {});
  };

  // What to show after the cursor: the rest of the word being typed, or the word that usually comes next
  function suggestion(text) {
    if (!model || !model.suggest || !text) return '';
    const partial = text.match(WORD_AT_END);
    const before = partial ? text.slice(0, -partial[0].length) : text;
    const prev = (before.match(/([A-Za-z][A-Za-z']*)[ \t]*$/) || [])[1];
    const after = prev ? model.next[prev.toLowerCase()] || [] : [];
    if (partial) {
      const typed = partial[1];
      const low = typed.toLowerCase();
      if (typed.length < 2) return '';
      let best = null;
      let bestScore = 0;
      for (const c of model.list) {
        if (c.low.length <= low.length || !c.low.startsWith(low) || (c.common && low.length < 3)) continue;
        const follows = after.find(([w]) => w.toLowerCase() === c.low);
        const score = c.score + (follows ? follows[1] * 20 : 0);
        if (score > bestScore) { best = c; bestScore = score; }
      }
      if (!best) return '';
      if (best.form !== best.low) return best.form.slice(typed.length);  // a name keeps its capital
      return typed === typed.toUpperCase() && typed.length > 1 ? best.low.slice(low.length).toUpperCase() : best.low.slice(low.length);
    }
    return / $/.test(text) && !/ {2}$/.test(text) && after.length ? after[0][0] : '';
  }

  const escHtml = s => s.replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
  const COPY = ['fontFamily', 'fontSize', 'fontWeight', 'fontStyle', 'letterSpacing', 'wordSpacing', 'lineHeight', 'textTransform',
    'textIndent', 'tabSize', 'paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft', 'borderTopWidth', 'borderRightWidth',
    'borderBottomWidth', 'borderLeftWidth', 'boxSizing'];

  function attach(ta) {
    if (ta.dataset.writing) return;
    ta.dataset.writing = '1';
    ta.setAttribute('autocorrect', 'off');  // ours is gentler; two at once would fight
    const host = ta.parentElement;
    if (getComputedStyle(host).position === 'static') host.style.position = 'relative';
    const mirror = document.createElement('div');
    mirror.className = 'wr-mirror';
    mirror.setAttribute('aria-hidden', 'true');
    const note = document.createElement('div');
    note.className = 'wr-note';
    note.setAttribute('aria-live', 'polite');
    host.append(mirror, note);
    let ghost = '';
    let dismissed = false;
    let last = null;      // the last correction, while Backspace can still undo it
    let busy = false;
    let flashed = null;   // {start, end} of a word just corrected, underlined for a moment
    let noteTimer = 0;

    const place = () => {
      const cs = getComputedStyle(ta);
      for (const k of COPY) mirror.style[k] = cs[k];
      const bars = ta.offsetWidth - ta.clientWidth - parseFloat(cs.borderLeftWidth) - parseFloat(cs.borderRightWidth);
      mirror.style.paddingRight = `${parseFloat(cs.paddingRight) + Math.max(0, bars)}px`;
      Object.assign(mirror.style, {top: `${ta.offsetTop}px`, left: `${ta.offsetLeft}px`, width: `${ta.offsetWidth}px`, height: `${ta.offsetHeight}px`});
      note.style.top = `${ta.offsetTop + ta.offsetHeight - 26}px`;
      note.style.right = `${host.clientWidth - ta.offsetLeft - ta.offsetWidth + 8}px`;
    };

    const render = () => {
      const text = ta.value;
      const atEnd = document.activeElement === ta && ta.selectionStart === ta.selectionEnd && ta.selectionEnd === text.length;
      ghost = atEnd && !dismissed ? suggestion(text) : '';
      if (!ghost && !flashed) { mirror.innerHTML = ''; mirror.hidden = true; return; }
      place();
      let body = escHtml(text);
      if (flashed) body = escHtml(text.slice(0, flashed.start)) + `<span class="wr-fixed">${escHtml(text.slice(flashed.start, flashed.end))}</span>` + escHtml(text.slice(flashed.end));
      mirror.innerHTML = body + (ghost ? `<span class="wr-ghost">${escHtml(ghost)}</span><span class="wr-key">tab</span>` : '');
      mirror.hidden = false;
      mirror.scrollTop = ta.scrollTop;
    };

    const say = text => {
      clearTimeout(noteTimer);
      place();
      note.textContent = text;
      note.classList.add('is-on');
      noteTimer = setTimeout(() => { note.classList.remove('is-on'); flashed = null; render(); }, 2200);
    };

    const replace = (start, end, text) => {
      busy = true;
      ta.setSelectionRange(start, end);
      if (!document.execCommand('insertText', false, text)) ta.setRangeText(text, start, end, 'end');  // execCommand keeps Cmd+Z
      busy = false;
    };

    ta.addEventListener('input', event => {
      if (busy) return;
      dismissed = false;
      last = null;
      const typedBoundary = event.inputType === 'insertLineBreak' || (event.inputType === 'insertText' && BOUNDARY.test(event.data || ''));
      if (typedBoundary && model && model.autocorrect && !event.isComposing) {
        const pos = ta.selectionStart;
        const head = ta.value.slice(0, pos - 1);
        const m = head.match(WORD_AT_END);
        const lead = m ? head[head.length - m[0].length - 1] : '';
        if (m && !/[\w@/.\-#]/.test(lead || '')) {  // not inside a link, an email or a #tag
          const word = m[1];
          const start = pos - 1 - word.length;
          const before = head.slice(0, start);
          const prevMatch = before.match(/([A-Za-z][A-Za-z']*)([ \t]*)$/);
          const prev = prevMatch && prevMatch[2] ? prevMatch[1] : '';
          const boundary = ta.value[pos - 1];
          if (prev && boundary === ' ' && model.speller.isDoubled(word, prev)) {
            // "the the" -> "the": the second one goes (Backspace brings it back)
            const from = start - (before.length - before.replace(/[ \t]+$/, '').length);
            replace(from, pos - 1, '');
            const caret = from + 1;
            ta.setSelectionRange(caret, caret);
            last = {start: from, original: head.slice(from), fixed: '', boundary, doubled: true};
            say(`Removed the second “${word}” · Backspace to undo`);
          } else {
            // Worked out just after this keystroke is drawn, so typing never waits on it. It is applied only if
            // the word is still there as typed; anything typed meanwhile stays, and the cursor moves with it.
            const sentenceStart = !before.trim() || /[.!?\n]\s*$/.test(before);
            setTimeout(() => {
              const fixed = model.speller.correct(word, {prev, sentenceStart});
              if (!fixed || ta.value.slice(start, start + word.length + 1) !== word + boundary) return;
              const caretWas = ta.selectionStart, endWas = ta.selectionEnd;
              const shift = fixed.length - word.length;
              replace(start, start + word.length, fixed);
              const at = c => (c > start + word.length ? c + shift : c);
              ta.setSelectionRange(at(caretWas), at(endWas));
              last = {start, original: word, fixed, boundary};
              flashed = {start, end: start + fixed.length};
              say(`“${word}” → “${fixed}” · Backspace to undo`);
              render();
            }, 0);
          }
        }
      }
      render();
    });

    ta.addEventListener('keydown', event => {
      if (event.isComposing) return;
      if (event.key === 'Backspace' && last && ta.selectionStart === ta.selectionEnd) {
        const end = last.start + last.fixed.length + 1;
        if (ta.selectionStart === end && ta.value.slice(last.start, end) === last.fixed + last.boundary) {
          event.preventDefault();
          replace(last.start, last.start + last.fixed.length, last.original);
          const caret = last.start + last.original.length + 1;
          ta.setSelectionRange(caret, caret);
          if (last.doubled) say('Put it back');
          else { keepWord(last.original); say(`Kept “${last.original}”`); }
          last = null;
          flashed = null;
          render();
          return;
        }
      }
      if (!['Shift', 'Alt', 'Meta', 'Control'].includes(event.key)) last = null;
      if (!ghost || event.metaKey || event.ctrlKey || event.altKey) return;
      if (event.key === 'Tab' && !event.shiftKey || event.key === 'ArrowRight' && ta.selectionStart === ta.value.length) {
        event.preventDefault();
        const at = ta.value.length;
        replace(at, at, ghost);
        dismissed = false;
        render();
      } else if (event.key === 'Escape') {
        event.stopPropagation();
        dismissed = true;
        render();
      }
    });

    ['keyup', 'mouseup', 'focus'].forEach(type => ta.addEventListener(type, event => {
      if (type === 'focus' && Date.now() - loadedAt > STALE_MS) load().then(render);
      if (type !== 'keyup' || !['Tab', 'Escape'].includes(event.key)) render();
    }));
    ta.addEventListener('blur', () => { last = null; ghost = ''; mirror.hidden = true; });
    ta.addEventListener('scroll', () => { mirror.scrollTop = ta.scrollTop; });
    if (window.ResizeObserver) new ResizeObserver(() => { if (!mirror.hidden) place(); }).observe(ta);
    mirror.hidden = true;
  }

  // The capture note, and a note being edited in the Library
  document.addEventListener('focusin', event => {
    const ta = event.target;
    if (ta instanceof HTMLTextAreaElement && (ta.id === 'noteText' || ta.classList.contains('note-edit-input'))) {
      attach(ta);
      if (!model && !loadedAt) load();
    }
  });
  const first = document.getElementById('noteText');
  if (first) attach(first);
  load();
})();
