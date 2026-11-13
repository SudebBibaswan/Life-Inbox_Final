(function () {
  const gate = document.getElementById('authGate');
  const form = document.getElementById('authForm');
  const error = document.getElementById('gateError');
  const submit = document.getElementById('gateSubmit');
  const title = document.getElementById('gateTitle');
  const sub = document.getElementById('gateSub');
  const close = document.getElementById('gateClose');
  const tabs = gate.querySelectorAll('[data-gate]');
  const registerOnly = gate.querySelectorAll('[data-only="register"]');
  const password = document.getElementById('gatePassword');
  const openButton = document.getElementById('openAuthButton');
  const signOutButton = document.getElementById('signOutButton');
  let mode = 'login';
  let holdOpen = false;

  function setMode(next) {
    mode = next;
    tabs.forEach(function (t) {
      const on = t.dataset.gate === mode;
      t.classList.toggle('is-active', on);
      t.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    registerOnly.forEach(function (el) { el.hidden = mode !== 'register'; });
    title.textContent = mode === 'login' ? 'Welcome back' : 'Create your inbox';
    sub.textContent = mode === 'login' ? 'Sign in to open your inbox.' : 'One account keeps your notes private to you. Use a password of at least 10 characters.';
    submit.textContent = mode === 'login' ? 'Sign in' : 'Create account';
    password.autocomplete = mode === 'login' ? 'current-password' : 'new-password';
    error.textContent = '';
  }

  function openGate(dismissable) {
    gate.hidden = false;
    close.hidden = !dismissable;
    document.body.classList.add('gated');
    setTimeout(function () { document.getElementById('gateEmail').focus(); }, 50);
  }

  function closeGate() {
    holdOpen = false;
    gate.hidden = true;
    document.body.classList.remove('gated');
  }

  tabs.forEach(function (t) { t.addEventListener('click', function () { setMode(t.dataset.gate); }); });
  close.addEventListener('click', closeGate);
  openButton.addEventListener('click', function () { openGate(true); });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && !gate.hidden && !close.hidden) closeGate();
  });

  form.addEventListener('submit', async function (e) {
    e.preventDefault();
    error.textContent = '';
    const body = {
      email: document.getElementById('gateEmail').value.trim(),
      password: password.value
    };
    if (mode === 'register') body.display_name = document.getElementById('gateName').value.trim();
    // Catch simple mistakes here, so they never count as a failed attempt on the server.
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(body.email)) {
      error.textContent = 'Enter a valid email address, like you@example.com.';
      document.getElementById('gateEmail').focus();
      return;
    }
    if (!body.password) {
      error.textContent = 'Enter your password.';
      password.focus();
      return;
    }
    if (mode === 'register' && body.password.length < 10) {
      error.textContent = 'Use a password of at least 10 characters (' + body.password.length + ' so far).';
      password.focus();
      return;
    }
    submit.disabled = true;
    try {
      const res = await fetch('/api/auth/' + mode, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(body)
      });
      if (!res.ok) {
        let detail = 'Something went wrong. Please try again.';
        try {
          const data = await res.json();
          if (typeof data.detail === 'string') detail = data.detail;
        } catch (_) { /* keep default */ }
        if (res.status === 401 && mode === 'login') {
          detail = 'Wrong email or password. New here? Choose “Create account” above.';
        } else if (res.status === 409) {
          detail = 'An account with this email already exists. Choose “Sign in” above.';
        }
        error.textContent = detail;
        return;
      }
      password.value = '';
      location.hash = '#capture';
      location.reload();
    } catch (_) {
      error.textContent = 'Could not reach the server. Check your connection.';
    } finally {
      submit.disabled = false;
    }
  });

  signOutButton.addEventListener('click', async function () {
    try { await fetch('/api/auth/logout', {method: 'POST'}); } catch (_) { /* reload anyway */ }
    location.reload();
  });

  // Reacting to the session check that app.js already makes.
  function showAnonymous() {
    openButton.hidden = true;
    signOutButton.hidden = true;
    openGate(false);
  }
  function showUser(user) {
    const isLocalOwner = user.email === 'local@life-inbox.local';
    openButton.hidden = !isLocalOwner;
    signOutButton.hidden = isLocalOwner;
    if (!holdOpen) closeGate();
  }
  document.addEventListener('auth:anonymous', showAnonymous);
  document.addEventListener('auth:user', function (e) { showUser(e.detail); });
  // The session check can finish before this script loads; apply its answer if we missed the event.
  const known = window.lifeInboxAuthState;
  if (known) { if (known.user) showUser(known.user); else showAnonymous(); }

  setMode('login');

  // Developer account: one click into the sample workspace (only when the server allows developer sign-in).
  (function developerAccount() {
    const button = document.getElementById('developerAccountButton');
    const hint = document.getElementById('developerAccountHint');
    const note = document.getElementById('developerAccountStatus');
    if (!button) return;
    const DEV_EMAIL = 'dev@life-inbox.test';
    function mark(user) {
      const current = Boolean(user && user.email === DEV_EMAIL);
      button.classList.toggle('is-current', current);
      if (current) button.setAttribute('aria-current', 'true'); else button.removeAttribute('aria-current');
      hint.textContent = current ? 'current' : 'with data';
    }
    document.addEventListener('auth:user', function (e) { mark(e.detail); });
    if (window.lifeInboxAuthState) mark(window.lifeInboxAuthState.user);
    button.addEventListener('click', async function () {
      if (button.classList.contains('is-current')) { location.hash = '#overview'; return; }
      button.disabled = true;
      note.textContent = 'Opening the Developer account\u2026';
      try {
        const r = await fetch('/api/auth/dev-login', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({email: DEV_EMAIL, display_name: 'Developer'})});
        if (!r.ok) throw new Error('Could not open the Developer account.');
        const state = await fetch('/api/demo-workspace').then(function (x) { return x.ok ? x.json() : null; }).catch(function () { return null; });
        if (state && !state.loaded) {
          note.textContent = 'Adding the sample data\u2026';
          await fetch('/api/demo-workspace/load?size=lite', {method: 'POST', headers: {'X-Life-Inbox-Demo': '1'}});
        }
        location.hash = '#overview';
        location.reload();
      } catch (err) {
        note.textContent = err.message || 'Could not open the Developer account.';
        button.disabled = false;
      }
    });
  })();

  // One-click account switch (local Dev Login only: no password): the Developer account has sample data,
  // the Normal user account starts empty. Each click signs in as that account and reloads the page.
  (function quickAccounts() {
    const box = document.getElementById('quickAccounts');
    const note = document.getElementById('quickAccountStatus');
    if (!box) return;
    const buttons = Array.from(box.querySelectorAll('[data-account-email]'));
    function mark(email) {
      buttons.forEach(function (b) {
        const on = b.dataset.accountEmail === (email || '').toLowerCase();
        b.classList.toggle('is-current', on);
        if (on) b.setAttribute('aria-current', 'true'); else b.removeAttribute('aria-current');
      });
    }
    const emailNow = function () { return ((document.getElementById('authEmail') || {}).textContent || '').trim().toLowerCase(); };
    document.addEventListener('auth:user', function (e) { mark(e.detail && e.detail.email); });
    // the signed-in event can fire before this script is ready, so also read the shown email when the menu opens
    const toggle = document.getElementById('accountToggle');
    if (toggle) toggle.addEventListener('click', function () { mark(emailNow()); });
    mark(emailNow());
    buttons.forEach(function (b) {
      b.addEventListener('click', async function () {
        if (b.classList.contains('is-current')) return;
        buttons.forEach(function (x) { x.disabled = true; });
        note.textContent = 'Switching to ' + b.dataset.accountName + '…';
        try {
          const r = await fetch('/api/auth/dev-login', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({email: b.dataset.accountEmail, display_name: b.dataset.accountName})
          });
          if (!r.ok) throw new Error('Could not switch account.');
          location.hash = '#capture';
          location.reload();
        } catch (err) {
          note.textContent = err.message || 'Could not switch account.';
          buttons.forEach(function (x) { x.disabled = false; });
        }
      });
    });
  })();

  // Developer sign-in and Google sign-in are only offered when the server has them on.
  let googleReady = false;
  fetch('/api/health').then(function (r) { return r.json(); }).then(function (h) {
    const devMenu = document.getElementById('developerAccountMenu');
    if (devMenu) devMenu.hidden = !h.dev_login_enabled;
    googleReady = Boolean(h.google_login_enabled);
  }).catch(function () { /* leave hidden */ });

  document.getElementById('googleButton').addEventListener('click', function (e) {
    if (googleReady) return;
    e.preventDefault();
    error.textContent = 'Google sign-in isn\u2019t set up on this server yet. Add the Google client ID and secret to turn it on.';
  });

  // Coming back from Google with a problem: say what happened.
  const AUTH_ERRORS = {
    google_denied: 'Google sign-in was cancelled.',
    google_state: 'That sign-in link expired. Please try again.',
    google_email: 'Google could not confirm your email address.',
    google_exists: 'An account with this email already exists. Sign in with your password instead.',
    google_failed: 'Google sign-in failed. Please try again.',
    google_off: 'Google sign-in isn\u2019t set up on this server yet.'
  };
  const problem = new URLSearchParams(location.search).get('auth_error');
  if (problem) {
    history.replaceState(null, '', location.pathname + location.hash);
    holdOpen = true;
    openGate(true);
    error.textContent = AUTH_ERRORS[problem] || 'Sign-in failed. Please try again.';
  }

})();
