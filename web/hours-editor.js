/* Usual weekly hours editor, shared by the astrologer dashboard (connect.js) and /join. */
(function () {
  'use strict';
  const DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
  const EN = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  const HI = ['सोम', 'मंगल', 'बुध', 'गुरु', 'शुक्र', 'शनि', 'रवि'];
  const ZONES = ['Asia/Kolkata', 'Asia/Kathmandu', 'Asia/Dubai', 'Asia/Singapore', 'Europe/London',
    'America/New_York', 'America/Chicago', 'America/Los_Angeles', 'America/Toronto', 'Australia/Sydney'];
  const MAX = 3;
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  function browserZone() {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (e) { return ''; }
  }
  function clean(hours) {
    const out = {tz: (hours && hours.tz) || 'Asia/Kolkata', days: {}};
    const days = (hours && hours.days) || {};
    DAYS.forEach(d => { if (Array.isArray(days[d]) && days[d].length) out.days[d] = days[d].map(r => [String(r[0] || ''), String(r[1] || '')]); });
    return out;
  }
  // container: an element to fill. opts: {tr(en, hi), save(hours) -> Promise<{hours_label, hours_label_hi}>, label, labelHi}
  function mount(container, hours, opts) {
    const tr = opts.tr || ((en) => en);
    const names = tr('en', 'hi') === 'hi' ? HI : EN;
    let state = clean(hours);
    let label = [opts.label || '', opts.labelHi || ''];
    function zones() {
      const list = [];
      [state.tz, 'Asia/Kolkata', browserZone()].concat(ZONES).forEach(z => { if (z && list.indexOf(z) < 0) list.push(z); });
      return list;
    }
    function paint() {
      const rows = DAYS.map((d, i) => {
        const ranges = state.days[d] || [];
        const items = ranges.map((r, j) => `<span class="hours-range">
            <input type="time" class="input" data-day="${d}" data-i="${j}" data-end="0" value="${esc(r[0])}" aria-label="${esc(names[i])} ${tr('from', 'से')}">
            <span>–</span>
            <input type="time" class="input" data-day="${d}" data-i="${j}" data-end="1" value="${esc(r[1])}" aria-label="${esc(names[i])} ${tr('until', 'तक')}">
            <button type="button" class="iconbtn" data-drop="${d}" data-i="${j}" aria-label="${tr('Remove', 'हटाएँ')}">×</button></span>`).join('');
        return `<div class="hours-day"><b>${esc(names[i])}</b><div class="hours-ranges">${items || `<span class="sub">${tr('Off', 'बंद')}</span>`}
          ${ranges.length < MAX ? `<button type="button" class="btn quiet hours-add" data-add="${d}">+ ${tr('Add hours', 'समय जोड़ें')}</button>` : ''}</div></div>`;
      }).join('');
      container.innerHTML = `<div class="card hours-card" id="hoursCard"><h3>${tr('Usual hours', 'सामान्य समय')}</h3>
        <p class="sub">${tr('Customers see these on your card, in their own time zone, while you are offline.', 'आपके ऑफ़लाइन रहने पर ग्राहक आपके कार्ड पर ये समय अपने समय क्षेत्र में देखते हैं।')}</p>
        <label class="hours-tz">${tr('Time zone', 'समय क्षेत्र')}
          <select class="input" id="hoursTz">${zones().map(z => `<option value="${esc(z)}"${z === state.tz ? ' selected' : ''}>${esc(z.replace(/_/g, ' '))}</option>`).join('')}</select></label>
        ${rows}
        <button type="button" class="btn quiet" id="hoursCopy">${tr('Copy Monday to Tue–Fri', 'सोमवार का समय मंगल–शुक्र में लगाएँ')}</button>
        <p class="hours-preview" id="hoursPreview">${esc(tr(label[0], label[1] || label[0]) || tr('No usual hours yet.', 'अभी कोई सामान्य समय नहीं।'))}</p>
        <button type="button" class="btn" id="hoursSave">${tr('Save hours', 'समय सहेजें')}</button></div>`;
      container.querySelectorAll('input[type=time]').forEach(inp => inp.onchange = () => {
        const r = state.days[inp.dataset.day][Number(inp.dataset.i)];
        r[Number(inp.dataset.end)] = inp.value;
      });
      container.querySelectorAll('[data-add]').forEach(b => b.onclick = () => {
        const d = b.dataset.add;
        const list = state.days[d] || (state.days[d] = []);
        const last = list[list.length - 1];
        list.push(last ? [last[1], last[1] < '23:00' ? String(Number(last[1].slice(0, 2)) + 1).padStart(2, '0') + last[1].slice(2) : '23:59'] : ['19:00', '22:00']);
        paint();
      });
      container.querySelectorAll('[data-drop]').forEach(b => b.onclick = () => {
        const d = b.dataset.drop;
        state.days[d].splice(Number(b.dataset.i), 1);
        if (!state.days[d].length) delete state.days[d];
        paint();
      });
      container.querySelector('#hoursTz').onchange = e => { state.tz = e.target.value; };
      container.querySelector('#hoursCopy').onclick = () => {
        const mon = state.days.mon || [];
        ['tue', 'wed', 'thu', 'fri'].forEach(d => {
          if (mon.length) state.days[d] = mon.map(r => r.slice());
          else delete state.days[d];
        });
        paint();
      };
      container.querySelector('#hoursSave').onclick = () => {
        const bad = Object.keys(state.days).some(d => state.days[d].some(r => !r[0] || !r[1] || r[0] === r[1]));
        const preview = container.querySelector('#hoursPreview');
        if (bad) {
          preview.textContent = tr('Each range needs a start and an end time that differ.', 'हर समय में अलग शुरू और समाप्ति समय चाहिए।');
          return;
        }
        Promise.resolve(opts.save(clean(state))).then(view => {
          label = [(view && view.hours_label) || '', (view && view.hours_label_hi) || ''];
          state = clean((view && view.hours) || state);
          paint();
          if (window.toast) toast(tr('Hours saved', 'समय सहेजा गया'));
        }).catch(err => {
          const p = container.querySelector('#hoursPreview');
          if (p) p.textContent = tr('Could not save hours. Check the times and try again.', 'समय सहेजा नहीं जा सका। समय जाँचें और फिर कोशिश करें।');
          if (opts.onError) opts.onError(err);
        });
      };
    }
    paint();
    return {get: () => clean(state)};
  }
  window.DrishtiHoursEditor = {mount: mount, days: DAYS};
})();
