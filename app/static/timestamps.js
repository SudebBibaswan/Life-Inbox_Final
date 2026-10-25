/* Shared UTC-instant display. All-day dates never pass through a local timezone. */
(function (root) {
  'use strict';
  let zone = 'UTC';
  const cache = new Map();
  function validDate(value) {
    if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
    const result = new Date(value + 'T00:00:00Z');
    return !Number.isNaN(result.getTime()) && result.toISOString().slice(0, 10) === value ? result : null;
  }
  function instant(value) {
    if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})$/.test(value)) return null;
    if (!validDate(value.slice(0, 10))) return null;
    const result = new Date(value);
    return Number.isNaN(result.getTime()) || Number(value.slice(11, 13)) > 23 ? null : result;
  }
  function formatter(name, kind) {
    const key = name + ':' + kind;
    if (!cache.has(key)) cache.set(key, new Intl.DateTimeFormat('en-US', kind === 'date' ?
      {timeZone: name, month: 'short', day: 'numeric', year: 'numeric'} :
      {timeZone: name, hour: 'numeric', minute: '2-digit', hour12: true}));
    return cache.get(key);
  }
  function date(value) {
    const day = validDate(value);
    if (day) return formatter('UTC', 'date').format(day);
    const moment = instant(value);
    return moment ? formatter(zone, 'date').format(moment) : 'Date unavailable';
  }
  function format(value, override) {
    const day = validDate(value);
    if (day) return date(value) + ' · time not recorded';
    const moment = instant(value);
    if (!moment) return 'Time not recorded';
    let chosen = override || zone;
    try { formatter(chosen, 'date'); } catch { chosen = zone; }
    return formatter(chosen, 'date').format(moment) + ' · ' + formatter(chosen, 'time').format(moment);
  }
  function element(value) {
    const node = root.document.createElement('time');
    node.dataset.eventTime = typeof value === 'string' ? value : '';
    if (instant(value) || validDate(value)) node.dateTime = value;
    node.textContent = format(value); node.title = 'Display timezone: ' + zone;
    return node;
  }
  function setTimezone(name) {
    try { formatter(name || 'UTC', 'date'); } catch { name = 'UTC'; }
    const changed = zone !== (name || 'UTC'); zone = name || 'UTC';
    root.document?.querySelectorAll('[data-event-time]').forEach(node => {
      node.textContent = format(node.dataset.eventTime); node.title = 'Display timezone: ' + zone;
    });
    if (changed && root.document) root.document.dispatchEvent(new root.Event('lifeInbox:timezone'));
    return zone;
  }
  const api = {date, format, element, setTimezone, instant, get timezone() { return zone; }};
  root.LifeInboxTime = api;
  if (typeof module !== 'undefined') module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);
