"""On-device alerts. No email, push service, external script or server-side permission."""

import re
from hashlib import sha256
from time import time

import streamlit as st

_HTML = """
<section hidden>
  <div>
    <button type="button" id="switch">Enable on this computer</button>
    <button type="button" id="test">Test notification</button>
  </div>
  <p role="status" aria-live="polite"></p>
</section>
"""

_CSS = """
div{display:flex;flex-wrap:wrap;gap:.5rem}
button{font:inherit;border:1px solid #b5ceca;border-radius:10px;min-height:2.55rem;
       background:#fff;color:#124c48;padding:.36rem .86rem;cursor:pointer}
button:hover{border-color:#006d66;background:#f1f7f6}
button#switch[data-active="false"]{background:#006d66;color:#fff}
button:disabled{cursor:default;opacity:.62}
button:focus-visible{outline:3px solid #107d75;outline-offset:2px}
p{margin:.4rem 0 0;font-size:.88rem;color:#4b6767;line-height:1.5}
"""

_JS = r"""
export default function({parentElement: root, data}) {
  const section = root.querySelector('section');
  section.hidden = !data.controls || !data.scope;
  if (!data.scope) return;
  const toggle = root.querySelector('#switch');
  const test = root.querySelector('#test');
  const status = root.querySelector('p');
  const prefix = 'milimeter.v3.alerts.';
  const opt = prefix + 'on.' + data.scope;
  const seen = prefix + 'seen.';
  const started = Date.now();
  const now = () => data.server + Math.floor((Date.now() - started) / 1000);
  const fallback = 'For closed tabs, save the calendar reminders instead.';
  const blocked = 'Notifications are blocked. Check this site’s notification permission or use calendar reminders.';
  const failed = 'Could not show a notification. Check site permissions and your computer’s notification settings or use the calendar.';
  const supported = window.isSecureContext && 'Notification' in window
                    && typeof Notification.requestPermission === 'function';
  let live = true;
  let message = '';
  let storageOK = true;
  const active = () => live && section.isConnected;
  function enabled() {
    try { return Number(localStorage.getItem(opt)) || 0; }
    catch { storageOK = false; return 0; }
  }
  function display() {
    if (!active()) return;
    const on = !!enabled();
    const denied = supported && Notification.permission === 'denied';
    const ready = supported && !denied && storageOK;
    toggle.dataset.active = String(on);
    toggle.textContent = on ? 'Pause reminders' : 'Enable on this computer';
    toggle.disabled = !ready && !on;
    test.disabled = !ready;
    status.textContent = !supported ? 'Open the tracker directly in a secure desktop browser or use calendar reminders.'
      : !storageOK ? 'Allow site storage to save reminder choices here or use calendar reminders.'
      : denied ? blocked
      : message || (on && Notification.permission === 'granted'
        ? 'On in this browser while the tracker stays open and connected. ' + fallback
        : on ? 'Site permission changed. Pause and enable again or use the calendar.'
        : 'Off in this browser. ' + fallback);
  }
  function notify(title, body, tag) {
    const alert = new Notification(title, {body, tag});
    alert.onclick = () => { window.focus(); alert.close(); };
    alert.onerror = () => { message = failed; display(); };
  }
  async function click(isTest) {
    try {
      if (!isTest && enabled()) {
        localStorage.removeItem(opt);
        message = 'Paused in this browser. Imported calendar reminders are separate.';
      } else {
        // Request only within an explicit click. Testing never enrolls the user.
        const permission = Notification.permission === 'granted' ? 'granted'
          : await Notification.requestPermission();
        if (!active()) return;
        if (permission !== 'granted') {
          message = 'No permission granted. Choose Allow to use browser reminders or use the calendar.';
        } else if (isTest) {
          notify('(MIL)IMETER · Test', 'Computer notification test. No action needed.', prefix + 'test');
          message = 'Test requested. If no alert appears, check browser and system notifications and Do Not Disturb. '
                    + (enabled() ? 'Reminders are on.' : 'Reminders are still off.');
        } else {
          localStorage.setItem(opt, String(now()));
          message = '';
          tick();
        }
      }
    } catch { message = failed; }
    display();
  }
  const fresh = () => active() && navigator.onLine !== false && Date.now() - started < 180000;
  function deliver(e, token) {
    const since = enabled();
    const age = now() - e.when;
    if (!fresh() || !since || e.when < since || age < 0 || age > 3600 ||
        Notification.permission !== 'granted' || localStorage.getItem(token)) return;
    localStorage.setItem(token, String(now()));
    try {
      notify('(MIL)IMETER · ' + e.category, 'Due ' + e.due + ' · Search the tracker for ' + e.ref, token);
    } catch (err) {
      localStorage.removeItem(token);
      throw err;
    }
  }
  async function tick() {
    if (!active()) return;
    if (!fresh()) {
      status.textContent = 'Waiting for a tracker connection. Reopen the app or use calendar reminders.';
      return;
    }
    display();
    if (!supported || !enabled() || Notification.permission !== 'granted') return;
    try {
      for (const e of data.events) {
        if (e.when > now()) break;
        if (now() - e.when > 3600) continue;
        const token = seen + data.scope + '.' + e.id;
        if (navigator.locks) await navigator.locks.request(token, () => deliver(e, token));
        else deliver(e, token);
      }
    } catch { message = failed; display(); }
  }
  // Only the opt-in time and opaque, temporary suppression keys persist.
  try {
    for (let i = localStorage.length - 1; i >= 0; i--) {
      const k = localStorage.key(i);
      if (k?.startsWith(seen) && Number(localStorage.getItem(k)) < now() - 86400)
        localStorage.removeItem(k);
    }
  } catch { storageOK = false; }
  toggle.onclick = () => click(false);
  test.onclick = () => click(true);
  const changed = event => { if (event.key === opt || !event.key) { message = ''; tick(); } };
  window.addEventListener('storage', changed);
  window.addEventListener('focus', tick);
  const timer = setInterval(tick, 5000);
  tick();
  return () => {
    live = false;
    clearInterval(timer);
    window.removeEventListener('storage', changed);
    window.removeEventListener('focus', tick);
    toggle.onclick = test.onclick = null;
  };
}
"""

_widget = st.components.v2.component("milimeter_desktop_alerts", html=_HTML, css=_CSS, js=_JS)


def render_alerts(events, scope, *, key="desktop_alerts", controls=True):
    """Keep mounted in a periodically refreshed fragment, including on non-tracker pages."""
    safe = [
        {k: event[k] for k in ("id", "when", "category", "due", "ref")}
        for event in events
        if scope
        and event.get("category") in ("Paper deadline", "Feedback deadline")
        and isinstance(event.get("when"), int)
        and re.fullmatch(r"[0-9a-fA-F]{1,128}", event.get("id") or "")
        and re.fullmatch(r"[0-9a-fA-F]{8}", event.get("ref") or "")
        and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", event.get("due") or "")
    ]
    _widget(
        key=key,
        data={
            "scope": sha256(str(scope).encode()).hexdigest() if scope else "",
            "server": int(time()),
            "events": sorted(safe, key=lambda event: event["when"]),
            "controls": controls,
        },
    )
