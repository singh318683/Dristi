/* Usual weekly hours editor, shared by the astrologer dashboard (connect.js) and /join. */
(function () {
  'use strict';
  const DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
  const EN = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  const HI = ['सोम', 'मंगल', 'बुध', 'गुरु', 'शुक्र', 'शनि', 'रवि'];
  const ZONES = ['Asia/Kolkata', 'Asia/Kathmandu', 'Asia/Dubai', 'Asia/Singapore', 'Europe/London',
    'America/New_York', 'America/Chicago', 'America/Los_Angeles', 'America/Toronto', 'Australia/Sydney'];
  const MAX = 3;
  const TIME = /^([01]\d|2[0-3]):([0-5]\d)(?::[0-5]\d(?:\.\d+)?)?$/;
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  function browserZone() {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (e) { return ''; }
  }
  // iPhone time inputs sometimes keep seconds ("13:00:00"). Store HH:MM either way.
  function normTime(value) {
    const match = TIME.exec(String(value || '').trim());
    return match ? match[1] + ':' + match[2] : '';
  }
  function clean(hours) {
    const out = {tz: (hours && hours.tz) || 'Asia/Kolkata', days: {}};
    const days = (hours && hours.days) || {};
    DAYS.forEach(d => {
      if (Array.isArray(days[d]) && days[d].length) {
        out.days[d] = days[d].map(r => [normTime(r && r[0]) || String((r && r[0]) || ''), normTime(r && r[1]) || String((r && r[1]) || '')]);
      }
    });
    return out;
  }
  function errorText(err, tr) {
    const code = (err && (err.code || err.message)) || '';
    if (code === 'bad_time' || code === 'bad_range' || code === 'bad_hours') {
      return tr('Could not save hours. Check the times and try again.', 'समय सहेजा नहीं जा सका। समय जाँचें और फिर कोशिश करें।');
    }
    if (code === 'bad_timezone') return tr('Choose a valid time zone and try again.', 'सही समय क्षेत्र चुनें और फिर कोशिश करें।');
    if (code === 'unauthorized' || (err && err.status === 401)) {
      return tr('Sign in again, then save your hours.', 'फिर साइन इन करें, फिर समय सहेजें।');
    }
    if (!err || err.status == null || err.name === 'TypeError' || /failed to fetch|network|load failed/i.test(String(err.message || ''))) {
      return tr('Could not reach the server. Check your connection and try again.', 'सर्वर से संपर्क नहीं हो सका। कनेक्शन जाँचें और फिर कोशिश करें।');
    }
    return tr('Could not save hours. Check the times and try again.', 'समय सहेजा नहीं जा सका। समय जाँचें और फिर कोशिश करें।');
  }
  // container: an element to fill. opts: {tr(en, hi), save(hours) -> Promise<{hours_label, hours_label_hi}>, label, labelHi}
  function mount(container, hours, opts) {
    const tr = opts.tr || ((en) => en);
    const names = tr('en', 'hi') === 'hi' ? HI : EN;
    let state = clean(hours);
    let label = [opts.label || '', opts.labelHi || ''];
    let status = {kind: '', text: ''};
    let saving = false;
    function zones() {
      const list = [];
      [state.tz, 'Asia/Kolkata', browserZone()].concat(ZONES).forEach(z => { if (z && list.indexOf(z) < 0) list.push(z); });
      return list;
    }
    function setStatus(kind, text) {
      status = {kind: kind || '', text: text || ''};
      const el = container.querySelector('#hoursStatus');
      if (!el) return;
      el.className = 'hours-status' + (status.kind ? ' ' + status.kind : '');
      el.textContent = status.text;
      el.hidden = !status.text;
    }
    function readDom() {
      container.querySelectorAll('input[type=time]').forEach(inp => {
        const list = state.days[inp.dataset.day];
        const row = list && list[Number(inp.dataset.i)];
        if (!row) return;
        row[Number(inp.dataset.end)] = normTime(inp.value) || String(inp.value || '');
      });
      const tz = container.querySelector('#hoursTz');
      if (tz && tz.value) state.tz = tz.value;
    }
    function paint() {
      const rows = DAYS.map((d, i) => {
        const ranges = state.days[d] || [];
        const items = ranges.map((r, j) => `<span class="hours-range">
            <input type="time" class="input" data-day="${d}" data-i="${j}" data-end="0" value="${esc(normTime(r[0]) || r[0])}" aria-label="${esc(names[i])} ${tr('from', 'से')}">
            <span>–</span>
            <input type="time" class="input" data-day="${d}" data-i="${j}" data-end="1" value="${esc(normTime(r[1]) || r[1])}" aria-label="${esc(names[i])} ${tr('until', 'तक')}">
            <button type="button" class="iconbtn" data-drop="${d}" data-i="${j}" aria-label="${tr('Remove', 'हटाएँ')}">×</button></span>`).join('');
        return `<div class="hours-day"><b>${esc(names[i])}</b><div class="hours-ranges">${items || `<span class="sub">${tr('Off', 'बंद')}</span>`}
          ${ranges.length < MAX ? `<button type="button" class="btn quiet hours-add" data-add="${d}">+ ${tr('Add hours', 'समय जोड़ें')}</button>` : ''}</div></div>`;
      }).join('');
      container.innerHTML = `<div class="card hours-card" id="hoursCard"><h3>${tr('Usual hours', 'सामान्य समय')}</h3>
        <p class="sub">${tr('Customers see these on your card, in their own time zone, while you are offline. Overnight hours such as 1:00 PM–2:00 AM are fine.', 'आपके ऑफ़लाइन रहने पर ग्राहक आपके कार्ड पर ये समय अपने समय क्षेत्र में देखते हैं। 1:00 PM–2:00 AM जैसे रात भर के समय भी चलते हैं।')}</p>
        <label class="hours-tz">${tr('Time zone', 'समय क्षेत्र')}
          <select class="input" id="hoursTz">${zones().map(z => `<option value="${esc(z)}"${z === state.tz ? ' selected' : ''}>${esc(z.replace(/_/g, ' '))}</option>`).join('')}</select></label>
        ${rows}
        <button type="button" class="btn quiet" id="hoursCopy">${tr('Copy Monday to Tue–Fri', 'सोमवार का समय मंगल–शुक्र में लगाएँ')}</button>
        <p class="hours-preview" id="hoursPreview">${esc(tr(label[0], label[1] || label[0]) || tr('No usual hours yet.', 'अभी कोई सामान्य समय नहीं।'))}</p>
        <p class="hours-status${status.kind ? ' ' + status.kind : ''}" id="hoursStatus" role="status"${status.text ? '' : ' hidden'}>${esc(status.text)}</p>
        <button type="button" class="btn" id="hoursSave"${saving ? ' disabled' : ''}>${saving ? tr('Saving…', 'सहेजा जा रहा है…') : tr('Save hours', 'समय सहेजें')}</button></div>`;
      const sync = inp => {
        const list = state.days[inp.dataset.day];
        const row = list && list[Number(inp.dataset.i)];
        if (!row) return;
        row[Number(inp.dataset.end)] = normTime(inp.value) || String(inp.value || '');
        if (status.kind === 'ok') setStatus('', '');
      };
      container.querySelectorAll('input[type=time]').forEach(inp => {
        inp.oninput = () => sync(inp);
        inp.onchange = () => sync(inp);
      });
      container.querySelectorAll('[data-add]').forEach(b => b.onclick = () => {
        readDom();
        const d = b.dataset.add;
        const list = state.days[d] || (state.days[d] = []);
        const last = list[list.length - 1];
        const lastEnd = last ? (normTime(last[1]) || last[1]) : '';
        list.push(last ? [lastEnd, lastEnd && lastEnd < '23:00' ? String(Number(lastEnd.slice(0, 2)) + 1).padStart(2, '0') + lastEnd.slice(2) : '23:59'] : ['19:00', '22:00']);
        status = {kind: '', text: ''};
        paint();
      });
      container.querySelectorAll('[data-drop]').forEach(b => b.onclick = () => {
        readDom();
        const d = b.dataset.drop;
        state.days[d].splice(Number(b.dataset.i), 1);
        if (!state.days[d].length) delete state.days[d];
        status = {kind: '', text: ''};
        paint();
      });
      container.querySelector('#hoursTz').onchange = e => { state.tz = e.target.value; if (status.kind === 'ok') setStatus('', ''); };
      container.querySelector('#hoursCopy').onclick = () => {
        readDom();
        const mon = state.days.mon || [];
        ['tue', 'wed', 'thu', 'fri'].forEach(d => {
          if (mon.length) state.days[d] = mon.map(r => r.slice());
          else delete state.days[d];
        });
        status = {kind: '', text: ''};
        paint();
      };
      container.querySelector('#hoursSave').onclick = () => {
        if (saving) return;
        readDom();
        const bad = Object.keys(state.days).some(d => state.days[d].some(r => {
          const start = normTime(r[0]), end = normTime(r[1]);
          return !start || !end || start === end;
        }));
        if (bad) {
          setStatus('bad', tr('Each range needs a start and an end time that differ. Overnight hours such as 1:00 PM–2:00 AM are fine.', 'हर समय में अलग शुरू और समाप्ति समय चाहिए। 1:00 PM–2:00 AM जैसे रात भर के समय चलते हैं।'));
          return;
        }
        saving = true;
        const btn = container.querySelector('#hoursSave');
        if (btn) { btn.disabled = true; btn.textContent = tr('Saving…', 'सहेजा जा रहा है…'); }
        setStatus('', tr('Saving…', 'सहेजा जा रहा है…'));
        Promise.resolve(opts.save(clean(state))).then(view => {
          saving = false;
          label = [(view && view.hours_label) || '', (view && view.hours_label_hi) || ''];
          state = clean((view && view.hours) || state);
          status = {kind: 'ok', text: tr('Hours saved', 'समय सहेजा गया')};
          paint();
          const saved = container.querySelector('#hoursStatus');
          if (saved && saved.scrollIntoView) saved.scrollIntoView({block: 'nearest'});
          if (window.toast) toast(tr('Hours saved', 'समय सहेजा गया'));
        }).catch(err => {
          saving = false;
          const button = container.querySelector('#hoursSave');
          if (button) { button.disabled = false; button.textContent = tr('Save hours', 'समय सहेजें'); }
          setStatus('bad', errorText(err, tr));
          const failed = container.querySelector('#hoursStatus');
          if (failed && failed.scrollIntoView) failed.scrollIntoView({block: 'nearest'});
          if (opts.onError) opts.onError(err);
        });
      };
    }
    paint();
    return {get: () => { readDom(); return clean(state); }};
  }
  window.DrishtiHoursEditor = {mount: mount, days: DAYS, normTime: normTime};
})();
