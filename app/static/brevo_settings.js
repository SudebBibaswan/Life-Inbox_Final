'use strict';
function renderBrevoSettings(result) {
  const root = openDialog('Email reminders · Brevo');
  const prefs = result.preferences || {};
  root.append(el('p', 'ai-settings-copy', 'Server-managed configuration: set BREVO_API_KEY, BREVO_SENDER_EMAIL and optionally BREVO_SENDER_NAME in the project-root .env or server environment, then restart the server and any separate worker. Recipient settings below do not configure the API key.'));
  root.append(el('p', 'ai-settings-copy', 'Send approved session reminders and timed task reminders through Brevo. Keep the server running; your browser can be closed. Overdue pending reminders catch up after downtime.'));
  if (result.setup_error) root.append(el('p', 'error', result.setup_error));
  if (result.configuration && !result.configuration.env_file_exists) root.append(el('p', 'muted', 'No .env file was found beside README.md. The server environment must supply the credentials, or create that file privately and restart.'));
  if (result.configuration && !result.configuration.dotenv_enabled) root.append(el('p', 'error', 'This server has disabled .env loading with PYTHON_DOTENV_DISABLED. Use server environment variables or remove that flag and restart.'));
  if (result.worker) root.append(el('p', 'muted', result.worker.embedded_running ?
    'The embedded reminder worker is running. The browser can be closed; keep the server awake.' :
    'The embedded worker is not running. Start a separate reminder worker, or enable LIFE_INBOX_EMAIL_WORKER_ENABLED and restart. A separate worker cannot be detected from this screen.'));
  const form = el('form', 'edit-form');
  const address = el('input'); address.type = 'email'; address.required = true; address.maxLength = 200; address.value = prefs.address || '';
  const zone = el('input'); zone.required = true; zone.maxLength = 80; zone.value = prefs.timezone_name || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  const titles = el('input'); titles.type = 'checkbox'; titles.checked = !!prefs.include_titles;
  const consent = el('input'); consent.type = 'checkbox'; consent.required = true;
  const label = (text, control) => { const node = el('label', '', text); node.append(control); return node; };
  const status = el('p', 'error'); status.setAttribute('role', 'status');
  if (result.verification?.state === 'valid') status.textContent = 'Brevo verified and reminder preferences saved. No test email was sent.';
  root.append(button('Verify Brevo Configuration', 'secondary', async event => {
    const control = event.currentTarget; control.disabled = true; status.textContent = 'Checking Brevo configuration…';
    try { const checked = await api('/api/alerts/email/verify', jsonOptions('POST', {})); status.textContent = checked.message; }
    catch (error) { status.textContent = error.message; }
    finally { control.disabled = false; }
  }));
  const save = el('button', 'primary', 'Enable Brevo reminders'); save.type = 'submit';
  form.append(label('Authorized recipient email', address), label('Reminder timezone', zone),
    label('Include reminder titles and explicit session first steps in email', titles),
    label('I authorize emails for timed task reminders and sessions I mark for email to this recipient', consent), status, save);
  form.addEventListener('submit', async event => {
    event.preventDefault(); if (save.disabled) return;
    save.disabled = true; status.textContent = 'Verifying Brevo before enabling reminders…';
    try {
      renderBrevoSettings(await api('/api/alerts/email/settings', jsonOptions('POST', {provider: 'brevo', address: address.value,
        timezone_name: zone.value, daily_hour: 9, include_titles: titles.checked, consent: consent.checked})));
    } catch (error) { status.textContent = error.message; }
    finally { save.disabled = false; }
  });
  root.append(form);
  if (prefs.provider === 'brevo' && prefs.enabled) {
    const actions = el('div', 'dialog-actions');
    const key = crypto.randomUUID();
    actions.append(button('Send Test Email', 'secondary', async event => {
      const control = event.currentTarget; control.disabled = true; status.textContent = 'Sending the requested test…';
      try { const response = await api('/api/alerts/email/test', jsonOptions('POST', {confirm: true, request_key: key})); status.textContent = response.message; }
      catch (error) { status.textContent = error.message; }
      finally { control.disabled = false; }
    }), button('Pause email reminders', 'secondary', async () => {
      try { renderBrevoSettings(await api('/api/alerts/email/settings', {method: 'DELETE'})); }
      catch (error) { status.textContent = error.message; }
    }));
    root.append(actions);
  }
  root.append(button('Refresh delivery status', 'secondary', async () => {
    try { renderBrevoSettings(await api('/api/alerts/email/settings')); }
    catch (error) { status.textContent = error.message; }
  }));
  for (const entry of result.history || []) {
    root.append(el('p', 'muted', `${entry.kind} · ${entry.state} · attempts ${entry.attempts || 0}${entry.error_code ? ' · ' + entry.error_code : ''}`));
    const times = el('dl', 'delivery-times');
    for (const [title, value] of [['Queued', entry.created_at], ['Due', entry.due_at], ['Attempt started', entry.last_attempt_at],
      ['Provider accepted', entry.accepted_at], ['Next attempt', entry.next_attempt_at]]) {
      if (value || title === 'Queued') { const valueNode = el('dd'); valueNode.append(eventTime(value)); times.append(el('dt', '', title), valueNode); }
    }
    times.append(el('dt', '', 'Inbox delivery'), el('dd', '', entry.delivered_at ? timeLabel(entry.delivered_at) : 'Not confirmed'));
    root.append(times);
    if (entry.provider === 'brevo' && entry.state === 'failed' && entry.attempts < 5) root.append(button('Retry failed email', 'secondary', async () => {
      try { const response = await api(`/api/alerts/email/deliveries/${entry.id}/retry`, jsonOptions('POST', {confirm: true})); status.textContent = response.message; }
      catch (error) { status.textContent = error.message; }
    }));
  }
  root.append(el('p', 'muted', 'Sent means Brevo accepted the request, not confirmed delivery. Uncertain attempts require checking Brevo before rescheduling. Pending sends stop when reminders are paused or their source is cancelled; a send in progress cannot be recalled. Date-only commitments remain in My Day and do not trigger email.'));
}
