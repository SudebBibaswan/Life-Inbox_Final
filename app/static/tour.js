// Front page scroll tour. Scrolling down walks through the app one chapter at a time (Library, Ask,
// Organize, Today, Tasks), each staged in 3D with your own notes. The scroll position drives every
// frame, so it moves exactly with your hand; where the browser has scroll timelines it runs off the
// main thread. The navbar pill follows the chapter on screen, and each chapter's button opens that page.
(function () {
  const tour = document.getElementById('tour');
  if (!tour || !tour.animate) return;
  const wide = window.matchMedia('(min-width: 821px)');
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)');
  let useTimeline = typeof window.ViewTimeline === 'function';

  const KIND = {text: ['Note', '#8b5cf6'], url: ['Link', '#06b6d4'], pdf: ['PDF', '#f59e0b'], image: ['Image', '#ec4899'], voice: ['Voice', '#10b981']};
  const PRIORITY = {High: '#f87171', Medium: '#fbbf24', Low: '#34d399'};
  const COLUMN = ['#8b5cf6', '#06b6d4', '#10b981'];
  const GLIDE = 'cubic-bezier(0.2, 0.7, 0.2, 1)';
  const SWING = 'cubic-bezier(0.45, 0, 0.55, 1)';
  const AWAY = 'cubic-bezier(0.55, 0, 0.75, 0.35)';
  const SPARK = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/></svg>';
  const SEARCH = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="6.5"/><path d="M20 20l-3.5-3.5"/></svg>';
  // Shown in a chapter until there is enough of your own to show there
  function dayFromNow(n) { return new Date(Date.now() + n * 864e5).toISOString(); }
  const SAMPLE = {
    items: [
      {kind: 'text', title: 'Met Rohan, he recommended Atomic Habits', at: dayFromNow(0)},
      {kind: 'url', title: 'A 3-day trip plan for Jaipur', at: dayFromNow(-1)},
      {kind: 'pdf', title: 'Health insurance options for parents', at: dayFromNow(-1)},
      {kind: 'voice', title: 'Ideas for the weekend', at: dayFromNow(-2)},
      {kind: 'text', title: 'Groceries: curd, milk, bread, bananas', at: dayFromNow(-2)},
      {kind: 'image', title: 'Whiteboard from the design review', at: dayFromNow(-3)},
      {kind: 'text', title: 'Renew the domain before it expires', at: dayFromNow(-4)},
      {kind: 'url', title: 'An article on vector databases', at: dayFromNow(-5)}
    ],
    buckets: [
      {name: 'Work', count: 4, titles: ['Send the meeting summary', 'Prep interview questions', 'Reply to the recruiter', 'Book the team offsite']},
      {name: 'Money & Admin', count: 4, titles: ['Renew car insurance by Nov 15', 'Pay the electricity bill', 'Send reimbursement documents', 'File the tax receipt']},
      {name: 'Learning', count: 4, titles: ['Read Atomic Habits', 'Watch the system design talk', 'Try the vector database article', 'Finish the SQL course']}
    ],
    tasks: [
      {text: 'Renew car insurance', priority: 'High', due_on: dayFromNow(-1)},
      {text: 'Pay the electricity bill', priority: 'High', due_on: dayFromNow(0)},
      {text: 'Send the meeting summary', priority: 'Medium', due_on: dayFromNow(0)},
      {text: 'Call Papa about the property tax', priority: 'Medium', due_on: dayFromNow(1)},
      {text: 'Book the weekend trip', priority: 'Low', due_on: dayFromNow(3)},
      {text: 'Order Atomic Habits', priority: 'Low', due_on: null},
      {text: 'Finish the SQL course', priority: 'Low', due_on: null}
    ]
  };

  const runs = Array.from(tour.querySelectorAll('.tour-ch')).map(function (ch) {
    return {
      ch: ch, view: ch.dataset.view, stage: ch.querySelector('.tour-stage'), frame: ch.querySelector('.tour-frame'),
      copy: ch.querySelector('.tour-copy'), scene: ch.querySelector('.tour-scene'), cta: ch.querySelector('.tour-cta'),
      anims: [], timeline: null
    };
  });
  let data = SAMPLE;
  let builtKey = '';

  // ---------- small helpers ----------
  function seeded(a) {
    return function () {
      a = (a + 0x6d2b79f5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  function at(x, y, z, rx, ry, rz, sc) {
    return 'translate3d(' + x.toFixed(1) + 'px,' + y.toFixed(1) + 'px,' + z.toFixed(1) + 'px) rotateX(' + rx.toFixed(2) +
      'deg) rotateY(' + ry.toFixed(2) + 'deg) rotateZ(' + rz.toFixed(2) + 'deg) scale(' + (sc == null ? 1 : sc).toFixed(3) + ')';
  }
  function make(cls, html) {
    const node = document.createElement('div');
    node.className = cls;
    node.innerHTML = html;
    return node;
  }
  function firstLine(text) { return String(text || '').split('\n')[0].trim(); }
  function clip(text, max) {
    const plain = String(text).replace(/(\.\.\.|…)$/, '').trim();
    if (plain.length <= max) return plain;
    return plain.slice(0, max).replace(/\s+\S*$/, '').replace(/[,.;:]$/, '') + '…';
  }
  function shortDay(iso) {
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString(undefined, {day: 'numeric', month: 'short'});
  }
  function dueLabel(task) {
    if (!task.due_on) return ['No date', 'var(--muted)'];
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    const day = new Date(String(task.due_on).slice(0, 10) + 'T00:00:00');
    const diff = Math.round((day - today) / 864e5);
    if (diff < 0) return ['Overdue', '#f87171'];
    if (diff === 0) return ['Today', '#a78bfa'];
    if (diff === 1) return ['Tomorrow', '#67e8f9'];
    return [day.toLocaleDateString(undefined, {weekday: 'short', day: 'numeric', month: 'short'}), 'var(--muted)'];
  }
  function byNext(a, b) {
    const rank = {High: 0, Medium: 1, Low: 2};
    const da = a.due_on ? String(a.due_on).slice(0, 10) : '9999';
    const db = b.due_on ? String(b.due_on).slice(0, 10) : '9999';
    return da < db ? -1 : da > db ? 1 : (rank[a.priority] || 1) - (rank[b.priority] || 1);
  }

  // ---------- your data (read only) ----------
  async function getJson(url) {
    try {
      const res = await fetch(url, {credentials: 'same-origin'});
      return res.status === 200 ? await res.json() : null;
    } catch (e) {
      return null;
    }
  }
  async function loadData() {
    const got = await Promise.all([getJson('/api/items?limit=12&sort=newest'), getJson('/api/analyze/latest'), getJson('/api/tasks?status=open')]);
    const items = (got[0] || []).filter(function (it) { return it.processing_status === 'ready'; }).map(function (it) {
      const named = firstLine(it.title);
      const fileLike = /\.(webm|wav|mp3|m4a|ogg|pdf|png|jpe?g|gif|webp)$/i.test(named);
      const title = (!fileLike && named) || firstLine(it.raw_text) || firstLine(it.extracted_text) || (KIND[it.item_type] || ['Item'])[0];
      return {kind: it.item_type, title: title, at: it.created_at};
    });
    const buckets = ((got[1] && got[1].buckets) || [])
      .map(function (b) { return {name: b.name, notes: (b.notes || []).filter(function (n) { return firstLine(n.title); })}; })
      .filter(function (b) { return b.notes.length; })
      .sort(function (a, b) { return b.notes.length - a.notes.length; })
      .slice(0, 3)
      .map(function (b) { return {name: b.name, count: b.notes.length, titles: b.notes.slice(0, 4).map(function (n) { return firstLine(n.title); })}; });
    const tasks = (got[2] || []).slice().sort(byNext);
    const shown = buckets.reduce(function (n, b) { return n + b.titles.length; }, 0);
    return {
      items: items.length >= 4 ? items : SAMPLE.items,
      buckets: buckets.length === 3 && shown >= 6 ? buckets : SAMPLE.buckets,
      tasks: tasks.length >= 3 ? tasks : SAMPLE.tasks
    };
  }

  // ---------- timing: one scroll timeline per chapter, across the whole time it is on screen ----------
  // e = where the chapter finishes coming in (and pins), c = where it starts to leave.
  function phases(run, still) {
    const mk = function (e, c) {
      return {e: e, c: c, E: function (x) { return x * e; }, M: function (x) { return e + x * (c - e); }, X: function (x) { return c + x * (1 - c); }};
    };
    if (still) return mk(0.25, 0.75);
    const V = window.innerHeight, SH = run.ch.offsetHeight;
    return mk(V / (SH + V), SH / (SH + V));
  }
  function timing(run) {
    if (run.still || !useTimeline) return {duration: 1000, fill: 'both', easing: 'linear'};
    if (!run.timeline) run.timeline = new ViewTimeline({subject: run.ch, axis: 'block'});
    return {timeline: run.timeline, rangeStart: 'cover 0%', rangeEnd: 'cover 100%', fill: 'both', easing: 'linear'};
  }
  function play(run, node, frames, extra) {
    let a;
    try {
      a = node.animate(frames, Object.assign(timing(run), extra));
    } catch (e) {
      useTimeline = false;
      a = node.animate(frames, Object.assign(timing(run), extra));
    }
    if (run.still) { a.pause(); a.currentTime = run.P.M(1) * 1000; }
    else if (!useTimeline) a.pause();
    run.anims.push(a);
  }

  // Every chapter rises in tilted back like a page lifting off the desk, and falls away the same way
  function frameMotion(run) {
    const P = run.P;
    play(run, run.frame, [
      {offset: 0, transform: 'translateZ(-260px) rotateX(24deg)', easing: GLIDE},
      {offset: P.E(1), transform: 'translateZ(0px) rotateX(0deg)'},
      {offset: P.X(0), transform: 'translateZ(0px) rotateX(0deg)', easing: AWAY},
      {offset: 1, transform: 'translateZ(-320px) rotateX(-20deg)'}
    ]);
    // the whole scene fades in as the chapter arrives and out as it leaves, so two chapters
    // that overlap on screen for a moment never show on top of each other
    // (Library fades its stage instead: an opacity on the scene would flatten its 3D box)
    play(run, run.view === 'library' ? run.stage : run.scene, [
      {offset: 0, opacity: 0},
      {offset: P.E(0.8), opacity: 0, easing: GLIDE},
      {offset: P.E(1), opacity: 1},
      {offset: P.X(0), opacity: 1},
      {offset: P.X(0.35), opacity: 0},
      {offset: 1, opacity: 0}
    ]);
    play(run, run.copy, [
      {offset: 0, opacity: 0, transform: 'translateY(40px)'},
      {offset: P.E(0.8), opacity: 0, transform: 'translateY(40px)', easing: GLIDE},
      {offset: P.E(1), opacity: 1, transform: 'translateY(0px)'},
      {offset: P.X(0), opacity: 1, transform: 'translateY(0px)'},
      {offset: P.X(0.3), opacity: 0, transform: 'translateY(-30px)'},
      {offset: 1, opacity: 0, transform: 'translateY(-30px)'}
    ]);
    play(run, run.cta, [
      {offset: 0, opacity: 0, transform: 'translateY(14px)'},
      {offset: P.M(0.62), opacity: 0, transform: 'translateY(14px)', easing: GLIDE},
      {offset: P.M(0.76), opacity: 1, transform: 'translateY(0px)'},
      {offset: P.X(0.2), opacity: 1, transform: 'translateY(0px)'},
      {offset: P.X(0.45), opacity: 0, transform: 'translateY(-10px)'},
      {offset: 1, opacity: 0, transform: 'translateY(-10px)'}
    ]);
    // Visibility (so the button cannot be clicked or focused while it is invisible) runs as its own
    // animation: mixing it into the one above would pull that motion off the compositor.
    play(run, run.cta, [
      {offset: 0, visibility: 'hidden'}, {offset: P.M(0.62), visibility: 'hidden'},
      {offset: P.M(0.63), visibility: 'visible'}, {offset: P.X(0.44), visibility: 'visible'},
      {offset: P.X(0.45), visibility: 'hidden'}, {offset: 1, visibility: 'hidden'}
    ]);
  }

  // ---------- 02 Library: your latest captures stand like books on a shelf, spines out. One by one each is
  // pulled off the shelf, turns to show its cover (the note itself) and lands in its place in the grid above. ----------
  function buildLibrary(run, W, H, rnd) {
    const P = run.P;
    const cols = W >= 1180 ? 4 : 3;
    const n = Math.min(data.items.length, cols * 2);
    const CW = 236, CH = 124, GX = 18, GY = 16;
    const gridW = cols * CW + (cols - 1) * GX, gridH = 2 * CH + GY;
    const top = run.top;

    // the bookcase: one open cell in 3D (back, shelf, sides and a top board), seen a little from above
    const SW = 420, SH = 150, SD = 230;
    const floorY = top + gridH + 172;
    const cy = floorY - SH / 2, cz = -110;
    const shelf = make('t-case',
      '<i class="t-cs t-cs-back"><i></i></i><i class="t-cs t-cs-floor"></i><i class="t-cs t-cs-top"></i>' +
      '<i class="t-cs t-cs-left"></i><i class="t-cs t-cs-right"></i><i class="t-cs t-cs-lip"></i>');
    shelf.style.setProperty('--sw', SW + 'px');
    shelf.style.setProperty('--sh', SH + 'px');
    shelf.style.setProperty('--sd', SD + 'px');
    run.scene.append(shelf);

    // once the last book is off the shelf, the bookcase slides back and fades away, leaving just the grid
    const gone0 = 0.05 + (n - 1) * 0.055 + 0.07, gone1 = gone0 + 0.1;
    const RISE = 70;
    play(run, shelf, [
      {offset: 0, transform: at(0, cy + RISE, cz, 0, 0, 0, 0.94), easing: GLIDE},
      {offset: P.E(1), transform: at(0, cy, cz, 0, 0, 0, 1)},
      {offset: P.M(gone0), transform: at(0, cy, cz, 0, 0, 0, 1), easing: SWING},
      {offset: P.M(gone1), transform: at(0, cy + 40, cz - 90, 6, 0, 0, 0.9)},
      {offset: 1, transform: at(0, cy + 40, cz - 90, 6, 0, 0, 0.9)}
    ]);
    // each board fades on its own (fading the whole case would flatten it)
    shelf.querySelectorAll('.t-cs').forEach(function (board) {
      play(run, board, [
        {offset: 0, opacity: 0}, {offset: P.E(0.75), opacity: 0, easing: GLIDE}, {offset: P.E(1), opacity: 1},
        {offset: P.M(gone0), opacity: 1, easing: SWING}, {offset: P.M(gone1), opacity: 0}, {offset: 1, opacity: 0}
      ]);
    });
    // a reading light comes up on the back of the case while the books come off it
    play(run, shelf.querySelector('.t-cs-back i'), [
      {offset: 0, opacity: 0}, {offset: P.M(0.02), opacity: 0, easing: GLIDE}, {offset: P.M(0.1), opacity: 1}, {offset: 1, opacity: 1}
    ]);
    // the button sits right under the grid, since the bookcase is gone by the time it shows
    run.cta.style.top = (H / 2 + top + gridH + 44).toFixed(0) + 'px';

    // books of slightly different heights and thicknesses, standing side by side in the middle of the shelf
    const books = [];
    let rowW = 0;
    for (let i = 0; i < n; i++) {
      const sc = 0.76 + rnd() * 0.14, t = 30 + Math.round(rnd() * 16);
      books.push({sc: sc, t: t});
      rowW += t * sc + (i ? 3 : 0);
    }
    const front = cz + SD / 2 - 10;
    let x = -rowW / 2;
    for (let i = 0; i < n; i++) {
      const it = data.items[i];
      const kind = KIND[it.kind] || KIND.text;
      const col = i % cols, row = Math.floor(i / cols);
      const tx = -gridW / 2 + CW / 2 + col * (CW + GX);
      const ty = top + CH / 2 + row * (CH + GY);
      const b = books[i];
      const card = make('t-card t-book',
        '<div class="t-face t-front"><span class="t-kind"><i class="t-dot"></i><span></span></span><strong></strong><small></small></div>' +
        '<div class="t-face t-back"></div><i class="t-spine"></i><i class="t-pages"></i>');
      card.style.setProperty('--c', kind[1]);
      card.style.setProperty('--t', b.t + 'px');
      card.querySelector('.t-kind span').textContent = kind[0];
      card.querySelector('strong').textContent = it.title;
      card.querySelector('small').textContent = shortDay(it.at);
      run.scene.append(card);

      // turned side-on so only the spine faces you: it covers x .. x + thickness, its spine at the shelf's front
      const bx = x, by = floorY - CH * b.sc / 2, bz = front - CW * b.sc / 2;
      x += b.t * b.sc + 3;
      const shelved = at(bx, by, bz, 0, -90, 0, b.sc);
      const s0 = 0.05 + i * 0.055, s1 = s0 + 0.15, s2 = s0 + 0.3;
      const side = tx < 0 ? -1 : 1;
      play(run, card, [
        {offset: 0, transform: at(bx, by + RISE, bz, 0, -90, 0, b.sc), easing: GLIDE},
        {offset: P.E(1), transform: shelved},
        {offset: P.M(s0), transform: shelved, easing: SWING},
        // pulled forward off the shelf by its spine
        {offset: P.M(s0 + 0.05), transform: at(bx, by - 46, bz + 80, -4, -90, 0, b.sc + 0.04), easing: SWING},
        // turning to show its cover on the way up
        {offset: P.M(s1), transform: at(bx + (tx - bx) * 0.5, (by + ty) / 2 - 30, 150, 6, -45, 0, 0.88), easing: GLIDE},
        {offset: P.M(s2 - 0.03), transform: at(tx, ty - 6, 20, 0, -5 * side, 0, 1.02), easing: 'ease-out'},
        {offset: P.M(s2), transform: at(tx, ty, 0, 0, 0, 0, 1)},
        {offset: 1, transform: at(tx, ty, 0, 0, 0, 0, 1)}
      ]);
      // once it shows its cover it is a note again: the spine and page edges fade off
      [card.querySelector('.t-spine'), card.querySelector('.t-pages')].forEach(function (edge) {
        play(run, edge, [
          {offset: 0, opacity: 1}, {offset: P.M(s1 - 0.04), opacity: 1}, {offset: P.M(s2 - 0.04), opacity: 0}, {offset: 1, opacity: 0}
        ]);
      });
    }
  }

  // ---------- 03 Ask: a conversation, as on the Ask page. A question is typed into the field at the bottom,
  // "Ask" is pressed and it rises into the thread as your bubble; a few quiet words say what it understood and
  // the answer writes itself with its sources. Then a second message: the thread scrolls up, it suggests a task,
  // "Create task" is pressed and it is added. ----------
  function buildAsk(run) {
    const P = run.P;
    const TW = 580;
    const b = data.buckets[0];
    // a short, plain to-do reads best as "I should …"; it is a fresh suggestion, so a past date shows as no date
    const doable = function (t) { return /^(call|book|buy|send|pay|renew|order)\b/i.test(t.text) && t.text.length <= 40; };
    const task = data.tasks.find(doable) || SAMPLE.tasks.find(doable);
    const taskText = task.text.replace(/[.!]+$/, '');
    const q1 = 'What’s in my ' + b.name + ' notes?';
    const q2 = 'I should ' + taskText.charAt(0).toLowerCase() + taskText.slice(1) + '.';
    const fieldTop = run.top + run.h - 58;

    // the field, with a placeholder and the two questions laid over each other
    const field = make('t-field t-afield', '<i class="t-fring"></i><span class="t-qs"><span class="t-ph">Ask or tell it anything…</span><span class="t-q"></span><span class="t-q"></span></span><button type="button" class="btn-shiny t-abtn" tabindex="-1">Ask</button>');
    run.scene.append(field);
    const fieldAt = function (dy, z, rx) { return at(0, fieldTop + 29 + dy, z, rx, 0, 0); };
    play(run, field, [
      {offset: 0, opacity: 0, transform: fieldAt(50, -220, 38), easing: GLIDE},
      {offset: P.M(0), opacity: 1, transform: fieldAt(0, 0, 0)},
      {offset: 1, opacity: 1, transform: fieldAt(0, 0, 0)}
    ]);
    const qs = field.querySelectorAll('.t-q');
    // the field glows while it is being typed in
    play(run, field.querySelector('.t-fring'), [
      {offset: 0, opacity: 0}, {offset: P.M(0.02), opacity: 1}, {offset: P.M(0.22), opacity: 1}, {offset: P.M(0.25), opacity: 0},
      {offset: P.M(0.5), opacity: 0}, {offset: P.M(0.52), opacity: 1}, {offset: P.M(0.64), opacity: 1}, {offset: P.M(0.67), opacity: 0}, {offset: 1, opacity: 0}
    ]);
    play(run, field.querySelector('.t-ph'), [
      {offset: 0, opacity: 1}, {offset: P.M(0.03), opacity: 1}, {offset: P.M(0.05), opacity: 0}, {offset: P.M(0.27), opacity: 0},
      {offset: P.M(0.3), opacity: 1}, {offset: P.M(0.5), opacity: 1}, {offset: P.M(0.52), opacity: 0}, {offset: P.M(0.69), opacity: 0},
      {offset: P.M(0.72), opacity: 1}, {offset: 1, opacity: 1}
    ]);
    typeInto(run, qs[0], q1, 0.04, 0.22, 0.25);
    typeInto(run, qs[1], q2, 0.52, 0.64, 0.67);
    // "Ask" is pressed, twice
    play(run, field.querySelector('.t-abtn'), [
      {offset: 0, transform: 'scale(1)'}, {offset: P.M(0.225), transform: 'scale(1)', easing: 'ease-out'}, {offset: P.M(0.24), transform: 'scale(0.9)', easing: 'ease-out'},
      {offset: P.M(0.26), transform: 'scale(1)'}, {offset: P.M(0.645), transform: 'scale(1)', easing: 'ease-out'}, {offset: P.M(0.66), transform: 'scale(0.9)', easing: 'ease-out'},
      {offset: P.M(0.68), transform: 'scale(1)'}, {offset: 1, transform: 'scale(1)'}
    ]);

    // One row of the thread: it fades up into place at `inAt`, and (for the first turn) scrolls away at `outAt`.
    function row(cls, html, y, inAt, outAt, lift) {
      const node = make('t-arow ' + cls, html);
      run.scene.append(node);
      const frames = [
        {offset: 0, opacity: 0, transform: at(0, y + 10, 0, 0, 0, 0)},
        {offset: P.M(inAt), opacity: 0, transform: at(0, y + 10, 0, 0, 0, 0), easing: GLIDE},
        {offset: P.M(inAt + 0.04), opacity: 1, transform: at(0, y, 0, 0, 0, 0)}
      ];
      if (outAt) {
        frames.push({offset: P.M(outAt), opacity: 1, transform: at(0, y, 0, 0, 0, 0), easing: SWING});
        frames.push({offset: P.M(outAt + 0.05), opacity: 0, transform: at(0, y - lift, 0, 0, 0, 0)});
        frames.push({offset: 1, opacity: 0, transform: at(0, y - lift, 0, 0, 0, 0)});
      } else {
        frames.push({offset: 1, opacity: 1, transform: at(0, y, 0, 0, 0, 0)});
      }
      play(run, node, frames);
      return node;
    }
    // your message leaves the field and rises into the thread as a bubble
    function bubble(text, y, sentAt, outAt, lift) {
      const node = make('t-arow t-ayou', '<span class="t-bubble"></span>');
      node.querySelector('.t-bubble').textContent = text;
      run.scene.append(node);
      const frames = [
        {offset: 0, opacity: 0, transform: at(0, fieldTop + 6, 0, 0, 0, 0, 0.96)},
        {offset: P.M(sentAt), opacity: 0, transform: at(0, fieldTop + 6, 0, 0, 0, 0, 0.96), easing: GLIDE},
        {offset: P.M(sentAt + 0.015), opacity: 1, transform: at(0, fieldTop - 8, 0, 0, 0, 0, 0.98), easing: GLIDE},
        {offset: P.M(sentAt + 0.06), opacity: 1, transform: at(0, y, 0, 0, 0, 0, 1)}
      ];
      if (outAt) {
        frames.push({offset: P.M(outAt), opacity: 1, transform: at(0, y, 0, 0, 0, 0, 1), easing: SWING});
        frames.push({offset: P.M(outAt + 0.05), opacity: 0, transform: at(0, y - lift, 0, 0, 0, 0, 1)});
        frames.push({offset: 1, opacity: 0, transform: at(0, y - lift, 0, 0, 0, 0, 1)});
      } else {
        frames.push({offset: 1, opacity: 1, transform: at(0, y, 0, 0, 0, 0, 1)});
      }
      play(run, node, frames);
      return node;
    }

    // ---- turn 1: a question about your notes ----
    const LIFT = 150;
    let y = run.top;
    const you1 = bubble(q1, y, 0.24, 0.665, LIFT);
    y += you1.offsetHeight + 16;
    const think = row('t-athink', '<span><i></i><i></i><i></i></span>', y, 0.28, 0, 0);
    play(run, think.firstChild, [{offset: 0, opacity: 1}, {offset: P.M(0.31), opacity: 1}, {offset: P.M(0.32), opacity: 0}, {offset: 1, opacity: 0}]);
    row('t-aintent', '<i></i>Memory question', y, 0.315, 0.665, LIFT);
    y += 26;
    const ans = row('t-aans', '<p></p>', y, 0.33, 0.665, LIFT);
    const para = ans.querySelector('p');
    const parts = [{t: b.count + ' notes in ' + b.name + '. Including '}, {t: '“' + clip(b.titles[0], 34) + '”', mark: true}];
    if (b.titles[1]) { parts.push({t: ' and '}); parts.push({t: '“' + clip(b.titles[1], 34) + '”', mark: true}); }
    parts.push({t: '.'});
    const words = [];
    parts.forEach(function (part) {
      const host = part.mark ? document.createElement('span') : para;
      if (part.mark) { host.className = 't-mark'; para.append(host); }
      part.t.split(/(\s+)/).forEach(function (piece) {
        if (!piece) return;
        if (/^\s+$/.test(piece)) { host.append(document.createTextNode(' ')); return; }
        const sp = document.createElement('span');
        sp.className = 't-w';
        sp.textContent = piece;
        host.append(sp);
        words.push(sp);
      });
    });
    words.forEach(function (w, k) {
      const w0 = 0.34 + k * (0.1 / words.length);
      play(run, w, [
        {offset: 0, opacity: 0, transform: 'translateY(6px)'}, {offset: P.M(w0), opacity: 0, transform: 'translateY(6px)'},
        {offset: P.M(w0 + 0.025), opacity: 1, transform: 'translateY(0px)'}, {offset: 1, opacity: 1, transform: 'translateY(0px)'}
      ]);
    });
    y += ans.offsetHeight + 12;
    // the notes it came from: a quiet "Sources" label, then each note with its kind's colour
    const srcs = row('t-asrcs', '<span class="t-slabel">Sources</span>', y, 0.45, 0.665, LIFT);
    b.titles.slice(0, 2).forEach(function (t, j) {
      const hit = data.items.find(function (it) { return it.title && (it.title.indexOf(t.slice(0, 12)) === 0 || t.indexOf(it.title.slice(0, 12)) === 0); });
      const chip = make('t-schip', '<i class="t-dot"></i><span></span>');
      chip.style.setProperty('--c', (KIND[hit ? hit.kind : 'text'] || KIND.text)[1]);
      chip.querySelector('span').textContent = clip(t, 26);
      srcs.append(chip);
      play(run, chip, [
        {offset: 0, opacity: 0, transform: 'translateY(8px) scale(0.96)'}, {offset: P.M(0.45 + j * 0.03), opacity: 0, transform: 'translateY(8px) scale(0.96)', easing: GLIDE},
        {offset: P.M(0.49 + j * 0.03), opacity: 1, transform: 'translateY(0px) scale(1)'}, {offset: 1, opacity: 1, transform: 'translateY(0px) scale(1)'}
      ]);
    });

    // ---- turn 2: something to do. The thread scrolls up and a task is suggested ----
    y = run.top;
    const you2 = bubble(q2, y, 0.665, 0, 0);
    y += you2.offsetHeight + 16;
    const think2 = row('t-athink', '<span><i></i><i></i><i></i></span>', y, 0.71, 0, 0);
    play(run, think2.firstChild, [{offset: 0, opacity: 1}, {offset: P.M(0.74), opacity: 1}, {offset: P.M(0.75), opacity: 0}, {offset: 1, opacity: 0}]);
    row('t-aintent', '<i></i>Tentative plan', y, 0.745, 0, 0);
    y += 28;
    const due = dueLabel(task)[0] === 'Overdue' ? 'No date' : dueLabel(task)[0];
    const card = row('t-asugg', '<div class="t-scard"><small>Suggested task</small><strong></strong><span class="t-smeta"></span>' +
      '<div class="t-sacts"><button type="button" class="btn-shiny t-sbtn" tabindex="-1">Create task</button><button type="button" class="secondary t-sno" tabindex="-1">Not now</button></div><div class="t-sdone">✓ Added to Tasks</div></div>', y, 0.755, 0, 0);
    card.querySelector('strong').textContent = taskText;
    card.querySelector('.t-smeta').textContent = due + ' · ' + task.priority;
    const box = card.querySelector('.t-scard');
    play(run, box, [
      {offset: 0, transform: 'perspective(900px) rotateX(-28deg)', easing: GLIDE}, {offset: P.M(0.755), transform: 'perspective(900px) rotateX(-28deg)', easing: GLIDE},
      {offset: P.M(0.81), transform: 'perspective(900px) rotateX(0deg)'}, {offset: 1, transform: 'perspective(900px) rotateX(0deg)'}
    ]);
    // "Create task" is pressed, and the buttons give way to the confirmation
    play(run, card.querySelector('.t-sbtn'), [
      {offset: 0, transform: 'scale(1)'}, {offset: P.M(0.83), transform: 'scale(1)', easing: 'ease-out'},
      {offset: P.M(0.845), transform: 'scale(0.92)', easing: 'ease-out'}, {offset: P.M(0.86), transform: 'scale(1)'}, {offset: 1, transform: 'scale(1)'}
    ]);
    play(run, card.querySelector('.t-sacts'), [
      {offset: 0, opacity: 1}, {offset: P.M(0.865), opacity: 1}, {offset: P.M(0.88), opacity: 0}, {offset: 1, opacity: 0}
    ]);
    play(run, card.querySelector('.t-sdone'), [
      {offset: 0, opacity: 0, transform: 'translateY(6px)'}, {offset: P.M(0.875), opacity: 0, transform: 'translateY(6px)', easing: GLIDE},
      {offset: P.M(0.9), opacity: 1, transform: 'translateY(0px)'}, {offset: 1, opacity: 1, transform: 'translateY(0px)'}
    ]);
  }

  // A question typed into the field letter by letter between t0 and t1 (with a caret), then sent at `gone`.
  function typeInto(run, q, text, t0, t1, gone) {
    const P = run.P;
    const letters = Array.from(text).map(function (ch) {
      const sp = document.createElement('span');
      sp.textContent = ch === ' ' ? ' ' : ch;
      q.append(sp);
      return sp;
    });
    const caret = make('t-caret', '<i></i>');
    q.append(caret);
    const step = (t1 - t0) / letters.length;
    letters.forEach(function (sp, k) {
      const t = t0 + k * step;
      play(run, sp, [
        {offset: 0, opacity: 0, transform: 'translateY(5px)'}, {offset: P.M(t), opacity: 0, transform: 'translateY(5px)'},
        {offset: P.M(t + step * 1.6), opacity: 1, transform: 'translateY(0px)'}, {offset: 1, opacity: 1, transform: 'translateY(0px)'}
      ]);
    });
    const frames = [{offset: 0, opacity: 0, transform: 'translate3d(0px,-50%,0px)'}];
    letters.forEach(function (sp, k) {
      frames.push({offset: P.M(t0 + k * step), opacity: 1, transform: 'translate3d(' + (sp.offsetLeft - 1) + 'px,-50%,0px)'});
    });
    const last = letters[letters.length - 1];
    const endX = last ? last.offsetLeft + last.offsetWidth : 0;
    frames.push({offset: P.M(t1 + 0.01), opacity: 1, transform: 'translate3d(' + endX + 'px,-50%,0px)'});
    frames.push({offset: P.M(gone - 0.005), opacity: 0, transform: 'translate3d(' + endX + 'px,-50%,0px)'});
    frames.push({offset: 1, opacity: 0, transform: 'translate3d(' + endX + 'px,-50%,0px)'});
    play(run, caret, frames);
    // sent: the typed words leave the field
    play(run, q, [
      {offset: 0, opacity: 1}, {offset: P.M(gone - 0.01), opacity: 1}, {offset: P.M(gone + 0.005), opacity: 0}, {offset: 1, opacity: 0}
    ]);
  }

  // ---------- 04 Organize: the mess flies into topic columns ----------
  function buildOrganize(run, W, H, rnd) {
    const P = run.P;
    const TW = 232, TH = 58, GX = 28, GY = 10, HH = 34;
    const groups = data.buckets;
    const rows = Math.max.apply(null, groups.map(function (g) { return g.titles.length; }));
    const blockW = groups.length * TW + (groups.length - 1) * GX;
    const top = run.cy - (HH + rows * TH + (rows - 1) * GY) / 2;
    let order = 0;
    // the mess, kept tidy: every note sits smaller, one per cell of a compact even grid, each tilted the same
    // gentle amount (never dead straight), so it reads as scattered without gaps, heaps or touching
    const total = groups.reduce(function (n, g) { return n + g.titles.length; }, 0);
    const SMALL = 0.78;
    const gc = total <= 12 ? 4 : total <= 15 ? 5 : 6, gr = Math.ceil(total / gc);
    const cellW = TW * SMALL + 56, cellH = TH * SMALL + 44;
    const areaW = gc * cellW, areaH = gr * cellH;
    const areaTop = run.top + (run.h - areaH) / 2;
    const spots = [];
    for (let q = 0; q < gc * gr; q++) {
      const lastRow = Math.floor(q / gc) === gr - 1;
      const inLast = total - (gr - 1) * gc;                      // a short last row is centred
      const col = q % gc + (lastRow && inLast < gc ? (gc - inLast) / 2 : 0);
      spots.push({
        x: -areaW / 2 + cellW * (col + 0.5) + (rnd() - 0.5) * 12,
        y: areaTop + cellH * (Math.floor(q / gc) + 0.5) + (rnd() - 0.5) * 8,
        par: (q % gc + Math.floor(q / gc)) % 2
      });
    }
    spots.length = total;
    // which note takes which cell is shuffled, so colours never line up
    for (let q = spots.length - 1; q > 0; q--) { const w = Math.floor(rnd() * (q + 1)); const t = spots[q]; spots[q] = spots[w]; spots[w] = t; }
    // a really messy desk: half the notes lean left and half lean right, in varied amounts, and their 3D turn
    // goes either way too, so no two neighbours agree
    // like a chessboard: neighbours always lean opposite ways (so the left column leans left as often as right),
    // with the odd one flipped for good measure
    const lean = [], turn = [];
    for (let q = 0; q < total; q++) {
      const flip = rnd() < 0.14 ? -1 : 1;
      lean.push((spots[q].par ? 1 : -1) * flip);
      turn.push((spots[q].par ? -1 : 1) * (rnd() < 0.3 ? -1 : 1));
    }
    groups.forEach(function (g, c) {
      const color = COLUMN[c % COLUMN.length];
      const cx = -blockW / 2 + TW / 2 + c * (TW + GX);
      const head = make('t-head', '<i class="t-dot"></i><span></span><b></b>');
      head.style.setProperty('--c', color);
      head.children[1].textContent = g.name;
      head.children[2].textContent = g.count;
      run.scene.append(head);
      const hy = top + HH / 2;
      play(run, head, [
        {offset: 0, opacity: 0, transform: at(cx, hy + 12, 0, 0, 0, 0)},
        {offset: P.M(0.5), opacity: 0, transform: at(cx, hy + 12, 0, 0, 0, 0), easing: GLIDE},
        {offset: P.M(0.62), opacity: 1, transform: at(cx, hy, 0, 0, 0, 0)},
        {offset: 1, opacity: 1, transform: at(cx, hy, 0, 0, 0, 0)}
      ]);
      g.titles.forEach(function (title, r) {
        const k = order++;
        const tile = make('t-tile', '<i class="t-dot"></i><span></span>');
        tile.style.setProperty('--c', color);
        tile.lastChild.textContent = title;
        run.scene.append(tile);
        const tx = cx, ty = top + HH + r * (TH + GY) + TH / 2;
        const cell = spots[k];
        const sx = cell.x, sy = cell.y;
        const sz = -10 + (rnd() - 0.5) * 24;
        const rz = lean[k] * (3 + rnd() * 8), ry = turn[k] * (2 + rnd() * 7), rx = (rnd() - 0.5) * 8;
        const sc = SMALL + (rnd() - 0.5) * 0.08;
        const o = 0.92;
        const dx = sx, dy = sy - 22, dz = sz + 70;
        // one after another, so only a few are ever in the air at once and none pile up
        const land = 0.34 + k * 0.034;
        const depart = land - 0.2;
        play(run, tile, [
          {offset: 0, opacity: 0, transform: at(sx, sy + 40, sz - 120, rx, ry, rz, sc)},
          {offset: P.E(0.7), opacity: o, transform: at(sx, sy, sz, rx, ry, rz, sc)},
          // it drifts a little to its own side while it waits
          {offset: P.M(depart / 2), opacity: o, transform: at(sx + lean[k] * 7, sy + (k % 3 - 1) * 4, sz + 10, rx, ry, rz * 1.3, sc), easing: SWING},
          {offset: P.M(depart), opacity: o, transform: at(sx, sy, sz, rx, ry, rz, sc), easing: SWING},
          {offset: P.M(depart + 0.04), opacity: 1, transform: at(dx, dy, dz, rx * 0.6, ry * 0.6, rz * 0.6, sc + 0.08), easing: SWING},
          {offset: P.M((depart + land) / 2 + 0.02), opacity: 1, transform: at(dx + (tx - dx) * 0.55, dy + (ty - dy) * 0.55 - 16, 40 + (k % 4) * 18, rx * 0.15, ry * 0.15, rz * 0.2, 0.94), easing: GLIDE},
          {offset: P.M(land - 0.03), opacity: 1, transform: at(tx, ty - 7, 22, 0, 0, 0, 1.01), easing: 'ease-out'},
          {offset: P.M(land), opacity: 1, transform: at(tx, ty, 0, 0, 0, 0, 1)},
          {offset: 1, opacity: 1, transform: at(tx, ty, 0, 0, 0, 0, 1)}
        ]);
        // its coloured dot gives a small pulse as the note lands
        play(run, tile.querySelector('.t-dot'), [
          {offset: 0, transform: 'scale(1)'}, {offset: P.M(land - 0.01), transform: 'scale(1)', easing: 'ease-out'},
          {offset: P.M(land + 0.02), transform: 'scale(1.7)', easing: 'ease-in-out'}, {offset: P.M(land + 0.06), transform: 'scale(1)'}, {offset: 1, transform: 'scale(1)'}
        ]);
      });
    });
    const glow = make('t-glow', '');
    run.scene.append(glow);
    play(run, glow, [
      {offset: 0, opacity: 0, transform: 'translateY(' + (H * 0.14 + H * 0.2).toFixed(0) + 'px) scale(0.92)'},
      {offset: P.M(0.4), opacity: 0, transform: 'translateY(' + (H * 0.14 + H * 0.2).toFixed(0) + 'px) scale(0.92)', easing: GLIDE},
      {offset: P.M(0.85), opacity: 1, transform: 'translateY(' + (H * 0.14).toFixed(0) + 'px) scale(1)'},
      {offset: 1, opacity: 1, transform: 'translateY(' + (H * 0.14).toFixed(0) + 'px) scale(1)'}
    ]);
    // the heading itself changes its mind: "Life is messy." becomes "Your inbox, sorted."
    const a = run.copy.querySelector('.tt-a'), b = run.copy.querySelector('.tt-b');
    play(run, a, [
      {offset: 0, opacity: 1, transform: 'translateY(0px)'}, {offset: P.M(0.22), opacity: 1, transform: 'translateY(0px)'},
      {offset: P.M(0.32), opacity: 0, transform: 'translateY(-16px)'}, {offset: 1, opacity: 0, transform: 'translateY(-16px)'}
    ]);
    play(run, b, [
      {offset: 0, opacity: 0, transform: 'translateY(16px)'}, {offset: P.M(0.34), opacity: 0, transform: 'translateY(16px)'},
      {offset: P.M(0.44), opacity: 1, transform: 'translateY(0px)'}, {offset: 1, opacity: 1, transform: 'translateY(0px)'}
    ]);
  }

  // ---------- 05 Today: the Day Rise sun comes up while the day's first things are dealt in ----------
  function buildToday(run) {
    const P = run.P;
    const list = data.tasks.slice(0, 3);
    const leftW = 360, rightW = 320, GAP = 56;
    const total = leftW + GAP + rightW;
    const leftX = -total / 2 + leftW / 2, rightX = total / 2 - rightW / 2;
    const horizonY = run.cy + 60;

    const box = make('t-sunbox', '<div class="t-sun"></div><i class="t-ray"></i><i class="t-ray"></i><i class="t-ray"></i>');
    run.scene.append(box);
    box.style.transform = at(leftX, horizonY, 0, 0, 0, 0);
    play(run, box.querySelector('.t-sun'), [
      {offset: 0, transform: 'translateY(210px)'}, {offset: P.M(0), transform: 'translateY(210px)', easing: GLIDE},
      {offset: P.M(0.4), transform: 'translateY(84px)'}, {offset: 1, transform: 'translateY(84px)'}
    ]);
    Array.from(box.querySelectorAll('.t-ray')).forEach(function (ray, j) {
      const angle = (j - 1) * 45;
      const base = 'rotate(' + angle + 'deg) translateY(-92px)';
      ray.style.top = (84 + 75 - 26) + 'px';   // its foot sits on the sun's centre
      const s0 = 0.4 + j * 0.04;
      play(run, ray, [
        {offset: 0, opacity: 0, transform: base + ' scaleY(0)'}, {offset: P.M(s0), opacity: 0, transform: base + ' scaleY(0)', easing: GLIDE},
        {offset: P.M(s0 + 0.1), opacity: 1, transform: base + ' scaleY(1)'}, {offset: 1, opacity: 1, transform: base + ' scaleY(1)'}
      ]);
    });
    const line = make('t-horizon', '');
    run.scene.append(line);
    play(run, line, [
      {offset: 0, opacity: 0, transform: at(leftX, horizonY, 0, 0, 0, 0) + ' scaleX(0)'},
      {offset: P.E(0.5), opacity: 0, transform: at(leftX, horizonY, 0, 0, 0, 0) + ' scaleX(0)', easing: GLIDE},
      {offset: P.M(0.1), opacity: 1, transform: at(leftX, horizonY, 0, 0, 0, 0) + ' scaleX(1)'},
      {offset: 1, opacity: 1, transform: at(leftX, horizonY, 0, 0, 0, 0) + ' scaleX(1)'}
    ]);

    const CH = 84, GY = 12;
    const top = run.cy - (list.length * CH + (list.length - 1) * GY) / 2;
    list.forEach(function (t, j) {
      const due = dueLabel(t);
      const card = make('t-focus', '<em><i class="t-dot"></i><span></span></em><strong></strong>');
      // tinted by priority, like the cards on the Today page; the day itself keeps its own colour
      card.style.setProperty('--c', PRIORITY[t.priority] || PRIORITY.Medium);
      card.style.setProperty('--due', due[1]);
      // a soft wash of the task's priority colour: High is red, Medium amber, Low green
      card.style.setProperty('--tint', PRIORITY[t.priority] || PRIORITY.Medium);
      card.querySelector('em span').textContent = due[0] + ' · ' + (t.priority || 'Medium') + ' priority';
      card.querySelector('strong').textContent = t.text;
      run.scene.append(card);
      const y = top + CH / 2 + j * (CH + GY);
      const s0 = 0.3 + j * 0.08;
      play(run, card, [
        {offset: 0, opacity: 0, transform: at(rightX + 240, y, -240, 0, -50, 0)},
        {offset: P.M(s0), opacity: 0, transform: at(rightX + 240, y, -240, 0, -50, 0), easing: GLIDE},
        {offset: P.M(s0 + 0.17), opacity: 1, transform: at(rightX - 10, y, 14, 0, 4, 0), easing: 'ease-out'},
        {offset: P.M(s0 + 0.2), opacity: 1, transform: at(rightX, y, 0, 0, 0, 0)},
        {offset: 1, opacity: 1, transform: at(rightX, y, 0, 0, 0, 0)}
      ]);
    });
  }

  // ---------- 06 Tasks: your list is dealt in, the first two are ticked off one after another (the box fills,
  // the check pops, the text is struck through, the row eases away), the rest glide up, and the next task is marked ----------
  function buildTasks(run) {
    const P = run.P;
    const SMOOTH = 'cubic-bezier(0.4, 0, 0.2, 1)';
    const list = data.tasks.slice(0, 4);
    const RH = 52, GAP = 8, HEAD = 64, DONE = 2;
    const top = run.top;
    const rowY = function (slot) { return top + HEAD + RH / 2 + slot * (RH + GAP); };
    const done = [0.3, 0.56];             // when each of the first two is completed

    // a header with the running count and a progress bar
    const head = make('t-prog', '<div class="t-prog-top"><span>Your tasks</span><b></b></div><div class="t-prog-bar"><i></i></div>');
    const counts = [];
    for (let n = 0; n <= DONE; n++) {
      const sp = document.createElement('span');
      sp.textContent = n + ' of ' + list.length + ' done';
      head.querySelector('b').append(sp);
      counts.push(sp);
    }
    run.scene.append(head);
    const headAt = function (dy) { return at(0, top + 18 + dy, 0, 0, 0, 0); };
    play(run, head, [
      {offset: 0, opacity: 0, transform: headAt(20)}, {offset: P.E(1), opacity: 0, transform: headAt(20), easing: GLIDE},
      {offset: P.M(0.08), opacity: 1, transform: headAt(0)}, {offset: 1, opacity: 1, transform: headAt(0)}
    ]);
    // the count: each number crossfades into the next
    counts.forEach(function (sp, n) {
      const frames = [{offset: 0, opacity: n === 0 ? 1 : 0}];
      if (n > 0) { frames.push({offset: P.M(done[n - 1] + 0.07), opacity: 0, easing: SMOOTH}, {offset: P.M(done[n - 1] + 0.12), opacity: 1}); }
      if (n < DONE) { frames.push({offset: P.M(done[n] + 0.07), opacity: 1, easing: SMOOTH}, {offset: P.M(done[n] + 0.12), opacity: 0}); }
      frames.push({offset: 1, opacity: frames[frames.length - 1].opacity});
      play(run, sp, frames);
    });
    const fill = head.querySelector('.t-prog-bar i');
    const bar = function (f) { return 'scaleX(' + f + ')'; };
    play(run, fill, [
      {offset: 0, transform: bar(0)},
      {offset: P.M(done[0] + 0.05), transform: bar(0), easing: SMOOTH}, {offset: P.M(done[0] + 0.16), transform: bar(1 / list.length)},
      {offset: P.M(done[1] + 0.05), transform: bar(1 / list.length), easing: SMOOTH}, {offset: P.M(done[1] + 0.16), transform: bar(2 / list.length)},
      {offset: 1, transform: bar(2 / list.length)}
    ]);

    list.forEach(function (t, i) {
      const row = make('t-row', '<i class="t-box"><i class="t-fillc"></i><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.2 4.2L19 7"/></svg></i><span class="t-rt"></span><b></b><i class="t-strike"></i>' +
        (i === DONE ? '<i class="t-ring"></i><i class="t-tag">' + SPARK + '</i>' : ''));
      row.style.setProperty('--c', PRIORITY[t.priority] || PRIORITY.Medium);
      row.querySelector('.t-rt').textContent = t.text;
      row.querySelector('b').textContent = t.priority || 'Medium';
      run.scene.append(row);

      // dealt in from the depth, one after another
      const en0 = 0.03 + i * 0.04, en1 = en0 + 0.14;
      let cur = {o: 0, x: 0, slot: i, dy: 46, z: -320, rx: 34};
      const tf = function (c) { return at(c.x, rowY(c.slot) + c.dy, c.z, c.rx, 0, 0); };
      const frames = [{offset: 0, opacity: cur.o, transform: tf(cur)}];
      // every move is a hold up to its start, then a smooth glide to the next state
      const move = function (t0, t1, next, ease) {
        frames.push({offset: P.M(t0), opacity: cur.o, transform: tf(cur), easing: ease || SMOOTH});
        cur = Object.assign({}, cur, next);
        frames.push({offset: P.M(t1), opacity: cur.o, transform: tf(cur)});
      };
      move(en0, en1, {o: 1, dy: 0, z: 0, rx: 0}, GLIDE);
      for (let j = 0; j < DONE; j++) {
        if (i === j) {
          // completed: it dims, then eases away to the left
          move(done[j] + 0.06, done[j] + 0.12, {o: 0.5, z: -10}, 'ease-out');
          move(done[j] + 0.13, done[j] + 0.25, {o: 0, x: -64, z: -50}, SMOOTH);
        } else if (i > j) {
          // the rows below glide up to close the gap
          move(done[j] + 0.13, done[j] + 0.27, {slot: cur.slot - 1}, SMOOTH);
        }
      }
      frames.push({offset: 1, opacity: cur.o, transform: tf(cur)});
      play(run, row, frames);

      if (i < DONE) {
        const c = done[i];
        const POP = 'cubic-bezier(0.2, 0.9, 0.3, 1.35)';
        play(run, row.querySelector('.t-fillc'), [
          {offset: 0, transform: 'scale(0)'}, {offset: P.M(c), transform: 'scale(0)', easing: POP},
          {offset: P.M(c + 0.06), transform: 'scale(1)'}, {offset: 1, transform: 'scale(1)'}
        ]);
        play(run, row.querySelector('.t-box svg'), [
          {offset: 0, transform: 'scale(0)'}, {offset: P.M(c + 0.025), transform: 'scale(0)', easing: POP},
          {offset: P.M(c + 0.085), transform: 'scale(1)'}, {offset: 1, transform: 'scale(1)'}
        ]);
        play(run, row.querySelector('.t-strike'), [
          {offset: 0, transform: 'scaleX(0)'}, {offset: P.M(c + 0.05), transform: 'scaleX(0)', easing: SMOOTH},
          {offset: P.M(c + 0.13), transform: 'scaleX(1)'}, {offset: 1, transform: 'scaleX(1)'}
        ]);
      }
      if (i === DONE) {
        const lit = done[DONE - 1] + 0.2;
        play(run, row.querySelector('.t-ring'), [
          {offset: 0, opacity: 0}, {offset: P.M(lit), opacity: 0, easing: SMOOTH}, {offset: P.M(lit + 0.1), opacity: 1}, {offset: 1, opacity: 1}
        ]);
        play(run, row.querySelector('.t-tag'), [
          {offset: 0, opacity: 0, transform: 'scale(0.4)'}, {offset: P.M(lit + 0.02), opacity: 0, transform: 'scale(0.4)', easing: 'cubic-bezier(0.2, 0.9, 0.3, 1.4)'},
          {offset: P.M(lit + 0.1), opacity: 1, transform: 'scale(1)'}, {offset: 1, opacity: 1, transform: 'scale(1)'}
        ]);
      }
    });
  }

  const BUILD = {library: buildLibrary, ask: buildAsk, organize: buildOrganize, today: buildToday, tasks: buildTasks};

  // Heading, scene and button sit as one group in the middle of the screen with even gaps,
  // so a tall window never opens a hole between the words and the moving cards.
  const CONTENT_H = {library: 410, ask: 360, organize: 296, today: 276, tasks: 296};
  const GAP_TOP = 52, GAP_BOTTOM = 40, NAV_CLEAR = 88;
  function layout(run, H) {
    const copyH = run.copy.offsetHeight;
    const ctaH = run.cta.offsetHeight || 46;
    const h = CONTENT_H[run.view];
    const start = Math.max(NAV_CLEAR, (H - (copyH + GAP_TOP + h + GAP_BOTTOM + ctaH)) / 2);
    run.copy.style.top = start.toFixed(0) + 'px';
    run.cta.style.top = (start + copyH + GAP_TOP + h + GAP_BOTTOM).toFixed(0) + 'px';
    run.cta.style.bottom = 'auto';
    run.top = start + copyH + GAP_TOP - H / 2;   // top of the scene, measured from the stage's middle
    run.h = h;
    run.cy = run.top + h / 2;
    run.avail = h + 140;
  }

  function buildAll() {
    const still = calm.matches;
    tour.classList.toggle('is-still', still);
    runs.forEach(function (run) {
      run.anims.forEach(function (a) { a.cancel(); });
      run.anims = [];
      run.scene.replaceChildren();
    });
    const W = runs[0].stage.clientWidth, H = runs[0].stage.clientHeight;
    if (!W || !H) return;
    runs.forEach(function (run, i) {
      run.still = still;
      run.P = phases(run, still);
      layout(run, H);
      frameMotion(run);
      BUILD[run.view](run, W, H, seeded(7 + i));
    });
    if (!useTimeline && !still) drive();
  }

  // Without scroll timelines: one update per frame while scrolling
  let ticking = false;
  function drive() {
    ticking = false;
    const V = window.innerHeight;
    runs.forEach(function (run) {
      const r = run.ch.getBoundingClientRect();
      const p = (V - r.top) / (r.height + V);
      if (p < -0.1 || p > 1.1) return;
      const t = Math.min(1, Math.max(0, p)) * 1000;
      run.anims.forEach(function (a) { a.currentTime = t; });
    });
  }
  window.addEventListener('scroll', function () {
    if (useTimeline || ticking || tour.hidden || calm.matches) return;
    ticking = true;
    requestAnimationFrame(drive);
  }, {passive: true});

  // The navbar pill follows whichever chapter is in the middle of the screen
  if ('IntersectionObserver' in window) {
    const onScreen = new Set();
    const spy = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) { if (e.isIntersecting) onScreen.add(e.target); else onScreen.delete(e.target); });
      const current = runs.find(function (run) { return onScreen.has(run.ch); });
      if (window.lifeInboxSpy) window.lifeInboxSpy(current && !tour.hidden ? current.view : null);
    }, {rootMargin: '-50% 0px -50% 0px'});
    runs.forEach(function (run) { spy.observe(run.ch); });
  }

  // The whole scene leans a little toward the pointer, so the depth is felt even while still
  let pointer = null;
  tour.addEventListener('pointermove', function (e) {
    if (calm.matches) return;
    const queued = pointer;
    pointer = e;
    if (queued) return;
    requestAnimationFrame(function () {
      tour.style.setProperty('--mx', (pointer.clientX / window.innerWidth - 0.5).toFixed(3));
      tour.style.setProperty('--my', (pointer.clientY / window.innerHeight - 0.5).toFixed(3));
      pointer = null;
    });
  }, {passive: true});
  tour.addEventListener('pointerleave', function () {
    tour.style.setProperty('--mx', '0');
    tour.style.setProperty('--my', '0');
  });

  const back = document.getElementById('tourTop');
  if (back) back.addEventListener('click', function () {
    window.scrollTo({top: 0, behavior: calm.matches ? 'auto' : 'smooth'});
    setTimeout(function () {
      const note = document.getElementById('noteText');
      if (note) note.focus({preventScroll: true});
    }, calm.matches ? 0 : 700);
  });

  // The tour spans the whole window, not just the 780px column it sits in
  function fit() {
    const column = tour.parentElement.getBoundingClientRect();
    tour.style.setProperty('--tw', document.documentElement.clientWidth + 'px');
    tour.style.setProperty('--tml', (-column.left).toFixed(1) + 'px');
  }
  let pending = 0;
  function schedule() {
    clearTimeout(pending);
    pending = setTimeout(function () {
      if (tour.hidden || !runs[0].stage.clientWidth) return;
      fit();
      const key = [runs[0].stage.clientWidth, runs[0].stage.clientHeight, window.innerHeight, calm.matches, JSON.stringify(data)].join('|');
      if (key === builtKey) return;
      builtKey = key;
      buildAll();
    }, 120);
  }
  async function refresh() {
    tour.hidden = !wide.matches;
    if (tour.hidden) return;
    data = await loadData();
    schedule();
  }

  wide.addEventListener('change', refresh);
  calm.addEventListener('change', schedule);
  window.addEventListener('resize', schedule);
  if ('ResizeObserver' in window) new ResizeObserver(schedule).observe(runs[0].stage);
  // Coming back to Capture picks up anything new
  window.addEventListener('hashchange', function () {
    if (!location.hash || location.hash === '#capture') refresh();
  });
  refresh();
})();
