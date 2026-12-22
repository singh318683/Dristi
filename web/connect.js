/* Personal astrologers. The server turns this on with ASTROLOGER_CONNECT_ENABLED. */
(function () {
  'use strict';
  const $ = (s, root) => (root || document).querySelector(s);
  const $$ = (s, root) => (root || document).querySelectorAll(s);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const tr = (en, hi) => (typeof S !== 'undefined' && S.lang === 'hi') ? hi : en;
  let timer = 0;
  let clock = 0;
  let live = null;
  let keepCallMusic = false;
  const voiceDebugOn = /(?:\?|&)audiodebug=1(?:&|$)/.test(location.search) || (function () {
    try { return localStorage.getItem('dr-audiodebug') === '1'; } catch (e) { return false; }
  })();
  let portalPoll = 0;
  let titleFlash = 0;
  let beating = false;
  let sending = false;
  let generation = 0;
  let greetingCtx = null;
  const seenIncoming = {};
  let wakeLock = null;
  let wakeWanted = false;
  let astroCallMinimized = false;
  let astroTodayCache = null;

  const ASTRO_TOKEN_KEY = 'dr-astro-token';
  const ASTRO_MUST_CHANGE_KEY = 'dr-astro-must-change';
  const ASTRO_STATUS_KEY = 'dr-astro-status';
  function getAstroToken() {
    try {
      const v = localStorage.getItem(ASTRO_TOKEN_KEY);
      if (v) return v;
      const legacy = sessionStorage.getItem(ASTRO_TOKEN_KEY);
      if (legacy) { localStorage.setItem(ASTRO_TOKEN_KEY, legacy); sessionStorage.removeItem(ASTRO_TOKEN_KEY); return legacy; }
    } catch (e) {}
    return '';
  }
  function setAstroToken(token) {
    try {
      if (token) localStorage.setItem(ASTRO_TOKEN_KEY, token);
      else localStorage.removeItem(ASTRO_TOKEN_KEY);
      sessionStorage.removeItem(ASTRO_TOKEN_KEY);
    } catch (e) {}
  }
  function getAstroFlag(key) {
    try {
      const v = localStorage.getItem(key);
      if (v != null) return v;
      const legacy = sessionStorage.getItem(key);
      if (legacy != null) { localStorage.setItem(key, legacy); sessionStorage.removeItem(key); return legacy; }
    } catch (e) {}
    return '';
  }
  function setAstroFlag(key, value) {
    try {
      if (value) localStorage.setItem(key, value);
      else localStorage.removeItem(key);
      sessionStorage.removeItem(key);
    } catch (e) {}
  }
  function clearAstroAuth() {
    setAstroToken('');
    setAstroFlag(ASTRO_MUST_CHANGE_KEY, '');
    setAstroFlag(ASTRO_STATUS_KEY, '');
  }
  async function withBusy(btn, fn) {
    if (!btn) return fn();
    if (btn.disabled) return;
    const prev = btn.innerHTML;
    btn.disabled = true;
    btn.setAttribute('aria-busy', 'true');
    btn.innerHTML = '<span class="pay-spin" aria-hidden="true"></span> ' + prev;
    try { return await fn(); }
    finally {
      btn.disabled = false;
      btn.removeAttribute('aria-busy');
      btn.innerHTML = prev;
    }
  }
  function skelBlock(h) {
    return typeof skel === 'function' ? skel(h) : '<div class="skel" style="height:' + h + 'px;margin-bottom:10px"></div>';
  }

  function on() {
    return !!(typeof S !== 'undefined' && S.status && S.status.astrologer_connect);
  }
  function detailText(detail) {
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail)) {
      return detail.map(item => {
        if (!item || typeof item !== 'object') return item == null ? '' : String(item);
        const loc = Array.isArray(item.loc) && item.loc.length ? String(item.loc[item.loc.length - 1]) : '';
        const msg = typeof item.msg === 'string' ? item.msg : (typeof item.message === 'string' ? item.message : '');
        if (loc && msg) return loc + ': ' + msg;
        return msg || JSON.stringify(item);
      }).filter(Boolean).join('; ');
    }
    if (detail && typeof detail === 'object') {
      if (typeof detail.message === 'string' && detail.message) return detail.message;
      if (typeof detail.error === 'string' && detail.error) return detail.error;
      try { return JSON.stringify(detail); } catch (e) { return ''; }
    }
    return detail == null ? '' : String(detail);
  }
  function api(path, body, auth) {
    const headers = {'Content-Type': 'application/json'};
    if (auth) headers.Authorization = 'Bearer ' + auth;
    const shell = appShellName();
    if (shell) headers['X-Drishti-Shell'] = shell;
    return fetch((window.API || '') + path, {
      method: body ? 'POST' : 'GET',
      cache: 'no-store',
      headers: headers,
      body: body ? JSON.stringify(body) : undefined,
    }).then(async r => {
      const data = await r.json().catch(() => ({}));
      if (!r.ok) {
        const raw = data && data.detail;
        const text = detailText(raw);
        const err = new Error(text || ('HTTP ' + r.status));
        err.code = typeof raw === 'string' ? raw : (raw && typeof raw === 'object' && !Array.isArray(raw) && typeof raw.error === 'string' ? raw.error : '');
        err.status = r.status;
        err.body = data;
        throw err;
      }
      return data;
    });
  }
  function stop() {
    if (timer) clearInterval(timer);
    if (clock) clearInterval(clock);
    timer = 0;
    clock = 0;
    generation += 1;
    if (live && live.room && live.room.disconnect) live.room.disconnect();
    releaseScreen();
    if (!keepCallMusic) {
      const audio = document.getElementById('connectRemoteAudio');
      if (audio) audio.remove();
      const enable = document.getElementById('connectEnableAudio');
      if (enable) enable.remove();
      const voiceDebug = document.getElementById('voiceDebug');
      if (voiceDebug) voiceDebug.remove();
      releasePrimedMic();
      releaseDemoVoice();
    }
    const dock = document.getElementById('astroCallDock');
    if (dock) dock.remove();
    const uDock = document.getElementById('userCallDock');
    if (uDock) uDock.remove();
    const bar = document.getElementById('returnCallBar');
    if (bar) bar.remove();
    const overlay = document.getElementById('kundliOverlay');
    if (overlay) {
      if (overlay._onEsc) document.removeEventListener('keydown', overlay._onEsc);
      overlay.remove();
    }
    document.body.classList.remove('call-minimized');
    const sh = document.getElementById('sheet');
    if (!sh || sh.hidden) {
      document.body.classList.remove('sheet-lock', 'connect-open');
      const root = document.getElementById('root');
      if (root) root.removeAttribute('aria-hidden');
    }
    astroCallMinimized = false;
    live = null;
    beating = false;
  }
  function sheet(html, opts) {
    const sh = document.getElementById('sheet');
    if (!sh) return;
    sh.classList.add('as-bottom', 'connect-offer');
    sh.classList.toggle('connect-live', !!(opts && opts.live));
    sh.innerHTML = html;
    sh.hidden = false;
    document.body.classList.add('sheet-lock', 'connect-open');
    const root = document.getElementById('root');
    if (root) root.setAttribute('aria-hidden', 'true');
    sh.onclick = e => { if (e.target === sh && !(opts && opts.live) && window.closeSheet) closeSheet(); };
    const x = sh.querySelector('[data-x]');
    if (x) x.onclick = () => closeSheet();
    const dlg = sh.querySelector('.sheet');
    if (dlg && window.bindSheetSwipe) bindSheetSwipe(dlg);
  }
  function offer() {
    sheet(`<div class="sheet connect" role="dialog" aria-modal="true" aria-labelledby="connectTitle">
      <button type="button" class="sheet-handle" aria-label="${tr('Drag down to close', 'बंद करने के लिए नीचे खींचें')}"><i></i></button>
      <h3 id="connectTitle">${tr('Want deeper analysis?', 'और गहराई से समझना चाहेंगे?')}</h3>
      <p class="sub">${tr('Connect with a personal astrologer.', 'व्यक्तिगत ज्योतिषी से जुड़ें।')}</p>
      <button type="button" class="btn block" id="connectGo">${tr('Connect', 'जुड़ें')}</button>
      <button type="button" class="btn quiet block" id="connectLater">${tr('Maybe later', 'बाद में')}</button>
    </div>`);
    $('#connectGo').onclick = () => list().catch(showErr);
    $('#connectLater').onclick = () => closeSheet();
  }
  const PORTAL_ERRORS = {
    not_approved: ['Your application is waiting for approval. You can go online once it\'s approved.', 'आपका आवेदन स्वीकृति की प्रतीक्षा में है। स्वीकृति के बाद आप ऑनलाइन हो सकते हैं।'],
    stripe_not_configured: ['Payments are not set up on the server yet.', 'सर्वर पर भुगतान अभी सेट नहीं है।'],
    connect_not_enabled: ['Payouts are not switched on yet. Please try again later.', 'भुगतान अभी चालू नहीं हैं। बाद में फिर कोशिश करें।'],
    payout_setup_failed: ['Payout setup could not be completed. Please try again later.', 'भुगतान सेटअप पूरा नहीं हो सका। बाद में फिर कोशिश करें।'],
    no_billing_account: ['Choose a monthly or yearly plan to continue after the free trial.', 'निःशुल्क परीक्षण के बाद जारी रखने के लिए मासिक या वार्षिक योजना चुनें।'],
    trial_unavailable: ['The free trial is not available.', 'निःशुल्क परीक्षण उपलब्ध नहीं है।'],
    unauthorized: ['That sign-in was not accepted.', 'यह साइन-इन स्वीकार नहीं हुआ।'],
    invalid_rate: ['Enter a per-minute rate between $0.30 and $5.00.', 'प्रति मिनट दर $0.30 से $5.00 के बीच डालें।'],
    bad_rate: ['Enter a per-minute rate between $0.30 and $5.00.', 'प्रति मिनट दर $0.30 से $5.00 के बीच डालें।'],
    payment_pending: ['The payment is still pending. Your wallet will update when it clears.', 'भुगतान अभी लंबित है। पूरा होते ही वॉलेट अपडेट होगा।'],
    session_active: ['End the session first, then delete the account.', 'पहले सत्र समाप्त करें, फिर खाता हटाएँ।'],
    demo_protected: ['This shared review account cannot be changed.', 'यह साझा समीक्षा खाता बदला नहीं जा सकता।'],
    demo_unavailable: ['The review demo is not configured on the server yet.', 'समीक्षा डेमो सर्वर पर अभी सेट नहीं है।'],
    invite_required: ['Drishti is invite only for astrologers right now. Contact info@ikshana-solutions.com.', 'दृष्टि में ज्योतिषी बनना अभी केवल आमंत्रण पर है। info@ikshana-solutions.com पर संपर्क करें।'],
    invite_invalid: ['That invite code was not recognised. Check the code and try again.', 'यह आमंत्रण कोड पहचाना नहीं गया। कोड जाँचकर फिर कोशिश करें।'],
    invite_mismatch: ['This invite was sent to a different email address. A forwarded invite will not work.', 'यह आमंत्रण किसी और ईमेल पर भेजा गया था। आगे भेजा गया आमंत्रण काम नहीं करेगा।'],
    invite_expired: ['This invite has expired. It was valid for 14 days. Contact info@ikshana-solutions.com if you still need one.', 'इस आमंत्रण की अवधि समाप्त हो गई है। यह 14 दिन के लिए था। फिर चाहिए तो info@ikshana-solutions.com पर लिखें।'],
    invite_revoked: ['This invite is no longer valid. Contact info@ikshana-solutions.com.', 'यह आमंत्रण अब मान्य नहीं है। info@ikshana-solutions.com पर संपर्क करें।'],
    invite_used: ['This invite has already been used. If you applied, sign in instead.', 'यह आमंत्रण इस्तेमाल हो चुका है। आवेदन कर चुके हैं तो साइन इन करें।'],
    too_many_attempts: ['Too many attempts. Please wait a few minutes and try again.', 'बहुत अधिक कोशिशें। कुछ मिनट रुककर फिर कोशिश करें।'],
    bad_verification: ['That code is not right. Check the email and try again.', 'यह कोड सही नहीं है। ईमेल जाँचकर फिर कोशिश करें।'],
    verification_expired: ['That code has expired. Request a new one.', 'इस कोड की अवधि समाप्त हो गई। नया कोड माँगें।'],
    verification_locked: ['Too many wrong codes. Request a new one.', 'गलत कोड बहुत बार डाले गए। नया कोड माँगें।'],
    verification_unavailable: ['We could not send a verification email just now. Please try again later.', 'सत्यापन ईमेल अभी नहीं भेजा जा सका। बाद में फिर कोशिश करें।'],
    bad_email: ['Enter a valid email address.', 'सही ईमेल पता डालें।'],
    email_taken: ['An account with this email already exists.', 'इस ईमेल से एक खाता पहले से मौजूद है।'],
  };
  function friendly(code) {
    const row = PORTAL_ERRORS[code];
    return row ? tr(row[0], row[1]) : '';
  }
  function showErr(e) {
    const code = (e && e.code) || '';
    let msg = friendly(code);
    if (!msg) {
      msg = e && typeof e.message === 'string' ? e.message : '';
      if (!msg || msg === '[object Object]') msg = e && e.body ? detailText(e.body.detail) : detailText(e && e.message);
      msg = friendly(msg) || msg;
      if (msg && /^[a-z][a-z0-9_]*$/.test(msg)) msg = '';
    }
    if (!msg) msg = tr('Something went wrong. Please try again.', 'कुछ गड़बड़ हुई। फिर कोशिश करें।');
    if (window.toast) toast(String(msg).slice(0, 180));
  }
  // ---- Favourites, usual hours, and "notify me when online" ----
  function viewerTz() {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (e) { return ''; }
  }
  function hoursText(a) {
    return tr(a.hours_label || '', a.hours_label_hi || a.hours_label || '');
  }
  // Which app can receive pushes: 'ios' (Capacitor push plugin), 'android' (the app opened
  // the page with push=fcm), or '' for the web and for app builds without notifications.
  function pushKind() {
    try {
      if (appShellName() === 'ios' && window.Capacitor && typeof Capacitor.isPluginAvailable === 'function' && Capacitor.isPluginAvailable('PushNotifications')) return 'ios';
    } catch (e) { /* no plugin */ }
    if (androidShell()) {
      try {
        if (new URLSearchParams(location.search || '').get('push') === 'fcm') sessionStorage.setItem('dr-push', 'fcm');
        if (sessionStorage.getItem('dr-push') === 'fcm') return 'android';
      } catch (e) { /* private mode */ }
    }
    return '';
  }
  function pushPlugin() {
    try { return (window.Capacitor && Capacitor.Plugins && Capacitor.Plugins.PushNotifications) || null; } catch (e) { return null; }
  }
  function pushState(value) {
    try {
      if (value !== undefined) localStorage.setItem('dr-push-ok', value);
      return localStorage.getItem('dr-push-ok') || '';
    } catch (e) { return ''; }
  }
  function sendPushToken(platform, token) {
    if (!token) return Promise.resolve();
    pushState('granted');
    const lang = (typeof S !== 'undefined' && S.lang === 'hi') ? 'hi' : 'en';
    return api('/api/connect/push/register', {device: DEVICE, platform: platform, token: String(token), lang: lang}).catch(() => {});
  }
  let iosPushBound = false;
  function bindIosPush() {
    const P = pushPlugin();
    if (!P || iosPushBound) return P;
    iosPushBound = true;
    try {
      P.addListener('registration', t => { sendPushToken('ios', t && t.value); });
      P.addListener('pushNotificationActionPerformed', ev => {
        const data = (ev && ev.notification && ev.notification.data) || {};
        if (data.astrologer_id) openAstrologer(String(data.astrologer_id));
      });
    } catch (e) { /* older app build */ }
    return P;
  }
  function pushOffToast() {
    if (window.toast) toast(tr('Notifications are off for Drishti. Turn them on in your phone settings.', 'दृष्टि के लिए सूचनाएँ बंद हैं। फ़ोन की सेटिंग में इन्हें चालू करें।'));
  }
  // Ask for notification permission after a favourite or "notify me" tap. again: ask even
  // if the person said no before (the "notify me" switch), not just after a first favourite.
  async function askForPush(astroId, again) {
    const kind = pushKind();
    if (kind === 'ios') {
      const P = bindIosPush();
      if (!P) return;
      try {
        let perm = await P.checkPermissions();
        if (perm.receive === 'prompt' || perm.receive === 'prompt-with-rationale') perm = await P.requestPermissions();
        if (perm.receive === 'granted') await P.register();
        else { pushState('denied'); if (again) pushOffToast(); }
      } catch (e) { /* the app has no push entitlement yet */ }
    } else if (kind === 'android') {
      const known = pushState();
      if (known === 'granted' || (known === 'denied' && !again)) return;
      // The app asks Android for permission, then reopens this page with its token.
      location.href = 'intent://push?astro=' + encodeURIComponent(astroId || '') + '#Intent;scheme=drishti;package=com.ikshana.drishti;end';
    }
  }
  function astroRow(a, kind) {
    const online = a.online !== false;
    const hours = hoursText(a);
    const heart = `<button type="button" class="connect-fav${a.favorite ? ' on' : ''}" data-fav="${esc(a.id)}" data-on="${a.favorite ? '1' : '0'}" aria-pressed="${a.favorite ? 'true' : 'false'}" aria-label="${a.favorite ? tr('Remove from favourites', 'पसंदीदा से हटाएँ') : tr('Save to favourites', 'पसंदीदा में जोड़ें')}">${a.favorite ? '♥' : '♡'}</button>`;
    const status = online
      ? `<span class="connect-dot"></span>${tr('Online', 'ऑनलाइन')}`
      : `<span class="connect-dot off"></span>${tr('Offline', 'ऑफ़लाइन')}`;
    const actions = online
      ? `<div class="connect-actions">
          <button type="button" class="btn" data-mode="chat" data-id="${esc(a.id)}">${tr('Chat', 'चैट')}</button>
          <button type="button" class="btn quiet" data-mode="call" data-id="${esc(a.id)}">${tr('Call', 'कॉल')}</button>
        </div>`
      : (kind ? `<label class="connect-notify"><input type="checkbox" data-notify="${esc(a.id)}"${a.notify ? ' checked' : ''}> ${tr('Notify me when online', 'ऑनलाइन होने पर सूचना दें')}</label>` : '');
    return `<div class="connect-row${online ? '' : ' offline'}" data-row="${esc(a.id)}">
      <div class="connect-av" aria-hidden="true">${esc(a.initial)}</div>
      <div class="connect-main">
        <div class="spread"><b>${esc(a.name)}</b>${heart}</div>
        <p>${status} · ${esc(a.rate_label)} · ${esc(a.rating_label)} · ${a.years} ${tr('years', 'वर्ष')}</p>
        <p>${esc((a.specialties || []).join(', '))} · ${esc((a.languages || []).join(', '))}</p>
        ${hours ? `<p class="connect-hours">${esc(hours)}</p>` : ''}
        ${a.demo ? `<p>${tr('App Review demo. Not a real person.', 'ऐप समीक्षा डेमो। यह कोई वास्तविक व्यक्ति नहीं है।')}</p>
          <button type="button" class="btn quiet" id="demoCredit">${tr('Add review credit', 'समीक्षा क्रेडिट जोड़ें')}</button>` : ''}
        ${actions}
      </div>
    </div>`;
  }
  function pushNote(kind, favs) {
    if (kind || !favs.length) return '';
    if (nativeShell()) return `<p class="sub connect-note" id="pushSoon">${tr("We'll notify you when the app update with notifications is out.", 'सूचनाओं वाला ऐप अपडेट आने पर हम आपको बताएँगे।')}</p>`;
    return `<p class="sub connect-note" id="pushSoon">${tr('Alerts when a favourite comes online are coming to the Drishti app.', 'पसंदीदा ज्योतिषी के ऑनलाइन होने की सूचना दृष्टि ऐप में आ रही है।')}</p>`;
  }
  async function list(focusId) {
    const data = await api('/api/connect/astrologers?device=' + encodeURIComponent(DEVICE) + '&tz=' + encodeURIComponent(viewerTz()));
    const kind = pushKind();
    const favs = data.favorites || [];
    const favIds = {};
    favs.forEach(a => { favIds[a.id] = true; });
    const others = (data.astrologers || []).filter(a => !favIds[a.id]);
    const favSection = favs.length ? `<section class="connect-favs" id="connectFavs" aria-label="${tr('Favourites', 'पसंदीदा')}">
        <h4 class="connect-sec">♥ ${tr('Favourites', 'पसंदीदा')}</h4>
        ${favs.map(a => astroRow(a, kind)).join('')}
        ${pushNote(kind, favs)}
      </section>` : '';
    const rows = others.map(a => astroRow(a, kind)).join('');
    const empty = favs.length
      ? `<div class="connect-empty" id="connectEmpty"><p>${tr('No other astrologer is online right now.', 'अभी कोई और ज्योतिषी ऑनलाइन नहीं है।')}</p></div>`
      : `<div class="connect-empty" id="connectEmpty"><p>${tr('No astrologer is online right now.', 'अभी कोई ज्योतिषी ऑनलाइन नहीं है।')}</p><p class="sub">${tr('Check back in a little while.', 'थोड़ी देर बाद फिर देखें।')}</p></div>`;
    const codeBtn = data.demo_code ? `<button type="button" class="btn quiet block" id="demoCode">${tr('App Review code', 'ऐप समीक्षा कोड')}</button>` : '';
    sheet(`<div class="sheet connect" role="dialog" aria-modal="true" aria-label="${tr('Astrologers', 'ज्योतिषी')}">
      <button type="button" class="sheet-handle" aria-label="${tr('Drag down to close', 'बंद करने के लिए नीचे खींचें')}"><i></i></button>
      <div class="spread"><h3>${tr('Astrologers', 'ज्योतिषी')}</h3><button type="button" class="iconbtn" data-x aria-label="${tr('Close', 'बंद करें')}">×</button></div>
      ${favSection}
      ${favs.length && rows ? `<h4 class="connect-sec">${tr('Online now', 'अभी ऑनलाइन')}</h4>` : ''}
      ${rows || empty}
      ${codeBtn}
    </div>`);
    document.querySelectorAll('#sheet [data-mode]').forEach(b => b.onclick = () => checkout(b.dataset.id, b.dataset.mode).catch(showErr));
    document.querySelectorAll('#sheet [data-fav]').forEach(b => b.onclick = () => {
      const id = b.dataset.fav;
      const save = b.dataset.on !== '1';
      b.disabled = true;
      api('/api/connect/favorites', {device: DEVICE, astrologer_id: id, favorite: save}).then(() => {
        if (window.toast) toast(save ? tr('Saved to favourites', 'पसंदीदा में जोड़ा') : tr('Removed from favourites', 'पसंदीदा से हटाया'));
        if (save) askForPush(id, false);
        return list();
      }).catch(err => { b.disabled = false; showErr(err); });
    });
    document.querySelectorAll('#sheet [data-notify]').forEach(box => box.onchange = () => {
      const id = box.dataset.notify;
      const want = !!box.checked;
      api('/api/connect/notify', {device: DEVICE, astrologer_id: id, notify: want}).then(() => {
        if (want) askForPush(id, true);
      }).catch(err => { box.checked = !want; showErr(err); });
    });
    const credit = $('#demoCredit');
    if (credit) credit.onclick = () => addDemoCredit().then(() => list()).catch(showErr);
    const code = $('#demoCode');
    if (code) code.onclick = () => openDemoCode();
    if (focusId) {
      const row = document.querySelector('#sheet [data-row="' + String(focusId).replace(/["\\]/g, '') + '"]');
      if (row) {
        row.classList.add('focus');
        try { row.scrollIntoView({block: 'center'}); } catch (e) { /* old browser */ }
      } else if (window.toast) {
        toast(tr('That astrologer is not available right now.', 'वह ज्योतिषी अभी उपलब्ध नहीं हैं।'));
      }
    }
  }
  // A notification tap: open the list with that astrologer once the page knows the feature is on.
  function openAstrologer(id, tries) {
    const n = tries || 0;
    if (!on()) {
      if (n < 40) setTimeout(() => openAstrologer(id, n + 1), 250);
      return;
    }
    if (location.hash === '#astro' || location.hash === '#admin') return;
    list(id).catch(showErr);
  }
  // The Android app hands back its push token (and a tapped astrologer) in the address:
  // #dpush=TOKEN&perm=granted|denied&astro=ID, or #connect=ID after a notification tap.
  function takePushHash() {
    const hash = location.hash || '';
    if (hash.indexOf('#dpush=') !== 0 && hash.indexOf('#connect=') !== 0 && hash.indexOf('#perm=') !== 0) return;
    let params;
    try { params = new URLSearchParams(hash.slice(1)); } catch (e) { return; }
    try { history.replaceState(null, '', location.pathname + location.search); } catch (e) { /* old browser */ }
    const token = params.get('dpush') || '';
    const perm = params.get('perm') || '';
    const astro = params.get('connect') || params.get('astro') || '';
    if (androidShell()) {
      try { sessionStorage.setItem('dr-push', 'fcm'); } catch (e) { /* private mode */ }
      if (perm === 'denied') { pushState('denied'); pushOffToast(); }
      if (token && perm !== 'denied') sendPushToken('android', token);
    }
    if (astro) openAstrologer(astro);
  }
  function startPush() {
    try { takePushHash(); } catch (e) { /* never block the page */ }
    if (pushKind() !== 'ios') return;
    const P = bindIosPush();
    if (!P) return;
    // Refresh the token on each launch once the person has allowed notifications.
    P.checkPermissions().then(perm => { if (perm && perm.receive === 'granted') return P.register(); }).catch(() => {});
  }
  function openDemoCode() {
    sheet(`<div class="sheet connect" role="dialog" aria-modal="true" aria-labelledby="demoCodeTitle">
      <button type="button" class="sheet-handle" aria-label="${tr('Drag down to close', 'बंद करने के लिए नीचे खींचें')}"><i></i></button>
      <h3 id="demoCodeTitle">${tr('App Review code', 'ऐप समीक्षा कोड')}</h3>
      <p class="sub">${androidShell() ? tr('Enter the review code from the App access notes in Play Console. This shows the demo astrologer on this phone only.', 'Play Console के ऐप एक्सेस नोट्स का समीक्षा कोड डालें। इससे डेमो ज्योतिषी केवल इस फ़ोन पर दिखेगा।') : tr('Enter the code from App Store Connect. This shows the demo astrologer on this phone only.', 'ऐप स्टोर कनेक्ट का कोड डालें। इससे डेमो ज्योतिषी केवल इस फ़ोन पर दिखते हैं।')}</p>
      <input class="input" id="demoCodeWord" autocomplete="off" aria-label="${tr('App Review code', 'ऐप समीक्षा कोड')}">
      <button type="button" class="btn block" id="demoCodeGo">${tr('Continue', 'जारी रखें')}</button>
    </div>`);
    const go = $('#demoCodeGo');
    if (go) go.onclick = () => {
      const word = ($('#demoCodeWord') && $('#demoCodeWord').value) || '';
      api('/api/connect/demo/unlock', {device: DEVICE, code: word}).then(() => list()).catch(showErr);
    };
  }
  function addDemoCredit() {
    return api('/api/connect/demo/credit', {device: DEVICE}).then(view => {
      if (window.toast) toast(tr('Review credit added. No card was charged.', 'समीक्षा क्रेडिट जुड़ गया। कोई कार्ड नहीं कटा।'));
      paintWallet();
      return view;
    });
  }
  function questionForSession(draft, pending, history) {
    const typed = String(draft || '').trim();
    if (typed) return typed.slice(0, 500);
    const held = String(pending || '').trim();
    if (held) return held.slice(0, 500);
    const hist = Array.isArray(history) ? history : [];
    for (let i = hist.length - 1; i >= 0; i--) {
      const item = hist[i];
      if (!item || item.role !== 'user') continue;
      const text = String(item.content || item.text || '').trim();
      if (text) return text.slice(0, 500);
    }
    return '';
  }
  function lastQuestion() {
    let draft = '';
    let pending = '';
    let hist = [];
    try {
      const box = document.querySelector('#ci');
      draft = box && box.value || '';
    } catch (e) { draft = ''; }
    try { pending = (typeof S !== 'undefined' && S.pendingQ) || ''; } catch (e) { pending = ''; }
    try { hist = store.get(chatKey(), []); } catch (e) { hist = []; }
    return questionForSession(draft, pending, hist);
  }
  function coverPack(needCents) {
    const packs = [{id: 'wallet_5', cents: 500}, {id: 'wallet_10', cents: 1000}, {id: 'wallet_20', cents: 2000}];
    const need = Math.max(0, Number(needCents) || 0);
    const hit = packs.find(p => p.cents >= need);
    return (hit || packs[packs.length - 1]).id;
  }
  function dollars(cents) {
    return '$' + (Math.max(0, Number(cents) || 0) / 100).toFixed(2);
  }
  async function checkout(id, mode) {
    if (mode === 'call') preloadLiveKit();
    const q = await api('/api/connect/quote', {device: DEVICE, astrologer_id: id});
    const title = mode === 'call' ? tr('Voice call', 'वॉइस कॉल') : tr('Chat', 'चैट');
    const short = q.balance_cents < q.hold_cents;
    const need = Math.max(0, (q.hold_cents || 0) - (q.balance_cents || 0));
    const suggested = coverPack(need);
    const packBtn = (pid, label) => `<button type="button" class="btn pack${pid === suggested ? ' suggest' : ''}" data-pack="${pid}">${label}</button>`;
    const startLabel = short
      ? (q.demo ? tr('Add review credit', 'समीक्षा क्रेडिट जोड़ें') : tr('Add money to start', 'शुरू करने के लिए पैसे जोड़ें'))
      : (mode === 'call' ? tr('Start call', 'कॉल शुरू करें') : tr('Start chat', 'चैट शुरू करें'));
    sheet(`<div class="sheet connect" role="dialog" aria-modal="true" aria-labelledby="checkTitle">
      <button type="button" class="sheet-handle" aria-label="${tr('Drag down to close', 'बंद करने के लिए नीचे खींचें')}"><i></i></button>
      <h3 id="checkTitle">${esc(title)} · ${esc(q.name)}</h3>
      <p>${esc(q.rate_label)} · ${tr('the same rate for chat and call', 'चैट और कॉल दोनों का एक ही शुल्क')}</p>
      <p>${tr('A 5-minute hold', '5 मिनट की होल्ड')} · ${esc(q.hold_label)}. ${tr('Wallet balance', 'वॉलेट')} ${esc(q.balance_label)}.</p>
      <p class="sub">${tr('Your question and birth chart are shared with the astrologer. Billed per minute. End anytime. Unused hold returns to your wallet.', 'आपका प्रश्न और जन्म कुंडली ज्योतिषी के साथ साझा होती है। शुल्क प्रति मिनट। कभी भी समाप्त करें। बची होल्ड वॉलेट में लौटती है।')}</p>
      ${walletScopeNote()}
      <p class="sub">${tr('Guidance for reflection, not medical, legal or financial advice.', 'यह चिंतन हेतु मार्गदर्शन है, चिकित्सा, कानूनी या वित्तीय सलाह नहीं।')}</p>
      ${q.demo ? `<p class="sub">${tr('This is the App Review demo. Review credit is used. No card is charged.', 'यह ऐप समीक्षा डेमो है। समीक्षा क्रेडिट लगता है। कार्ड नहीं कटता।')}</p>` : ''}
      ${short && q.demo ? `<p class="sub" id="needMore">${tr('Add review credit to start. No card is needed.', 'शुरू करने के लिए समीक्षा क्रेडिट जोड़ें। कार्ड की ज़रूरत नहीं।')}</p>` : ''}
      ${short && !q.demo ? `<div class="connect-packs">${packBtn('wallet_5', '$5')}${packBtn('wallet_10', '$10')}${packBtn('wallet_20', '$20')}</div>
      <p class="sub" id="needMore">${tr('Add at least ' + dollars(need) + ' to start. Tap an amount above.', 'शुरू करने के लिए कम से कम ' + dollars(need) + ' जोड़ें। ऊपर कोई राशि चुनें।')}</p>` : ''}
      <button type="button" class="btn block" id="connectStart">${startLabel}</button>
      <p class="legal">${tr('By continuing you agree to the', 'जारी रखकर आप मानते हैं')} <a href="terms.html">${tr('Terms', 'नियम')}</a> ${tr('and', 'और')} <a href="privacy.html">${tr('Privacy', 'गोपनीयता')}</a>.</p>
    </div>`);
    document.querySelectorAll('#sheet [data-pack]').forEach(b => b.onclick = () => topup(b.dataset.pack).then(() => checkout(id, mode)).catch(showErr));
    const start = $('#connectStart');
    if (start) start.onclick = () => {
      if (short && q.demo) addDemoCredit().then(() => checkout(id, mode)).catch(showErr);
      else if (short) topup(suggested).then(() => checkout(id, mode)).catch(showErr);
      else {
        if (mode === 'call') {
          preloadLiveKit();
          primeCallAudio();
        }
        begin(id, mode).catch(showErr);
      }
    };
  }
  function clearPayForm() {
    const box = document.getElementById('stripePay');
    if (box) box.remove();
    const pay = document.getElementById('stripePayBtn');
    if (pay) pay.remove();
  }
  function payLog(step, err) {
    console.error('pay:' + step, err);
  }
  function withTimeout(promise, ms, step) {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        const err = new Error('timeout');
        err.code = 'timeout';
        err.step = step;
        payLog(step, err);
        reject(err);
      }, ms);
      Promise.resolve(promise).then(value => {
        clearTimeout(timer);
        resolve(value);
      }, err => {
        clearTimeout(timer);
        if (err) err.step = err.step || step;
        payLog(step, err);
        reject(err);
      });
    });
  }
  function sleep(ms) {
    return new Promise(resolve => setTimeout(resolve, ms));
  }
  async function waitForBalance(startCents, signal) {
    const deadline = Date.now() + 60000;
    while (Date.now() < deadline) {
      await sleep(3000);
      if (signal.done) return false;
      try {
        const view = await api('/api/connect/wallet?device=' + encodeURIComponent(DEVICE));
        if ((Number(view.balance_cents) || 0) > startCents) return true;
      } catch (err) {
        payLog('wallet-poll', err);
      }
    }
    return false;
  }
  function slowPayError() {
    return new Error(tr(
      'Payment is taking longer than usual. If your card was charged, your balance will update shortly.',
      'भुगतान में सामान्य से अधिक समय लग रहा है। अगर कार्ड से पैसे कट गए, तो बैलेंस जल्दी अपडेट हो जाएगा।'
    ));
  }
  function showPayBusy(pay) {
    pay.disabled = true;
    pay.setAttribute('aria-busy', 'true');
    pay.innerHTML = '<span class="pay-spin" aria-hidden="true"></span>' + tr('Processing…', 'प्रक्रिया जारी…');
  }
  function clearPayBusy(pay) {
    if (!pay || !pay.isConnected) return;
    pay.disabled = false;
    pay.removeAttribute('aria-busy');
    pay.textContent = tr('Pay', 'भुगतान');
  }
  function setPacksDisabled(disabled) {
    document.querySelectorAll('#sheet [data-pack], #connectStart').forEach(b => { b.disabled = !!disabled; });
  }
  async function topup(product) {
    clearPayForm();
    setPacksDisabled(true);
    try {
      const key = S.status && S.status.stripe_publishable_key;
      const intent = await api('/api/connect/wallet/intent', {device: DEVICE, product_id: product, idempotency_key: (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()))});
      if (!key || !intent.client_secret) throw new Error(tr('Card payments are not set up yet.', 'कार्ड भुगतान अभी सेट नहीं है।'));
      if (!window.Stripe) {
        await new Promise((resolve, reject) => {
          const s = document.createElement('script');
          s.src = 'https://js.stripe.com/v3/';
          s.onload = resolve;
          s.onerror = () => reject(new Error('stripe'));
          document.head.appendChild(s);
        });
      }
      clearPayForm();
      const stripe = window.Stripe(key);
      const elements = stripe.elements({clientSecret: intent.client_secret});
      const box = document.createElement('div');
      box.id = 'stripePay';
      const host = document.querySelector('#sheet .sheet');
      host.appendChild(box);
      const wallets = {applePay: 'never', googlePay: 'never'};
      // Google Pay only in the Android app, and only when the server flag is on.
      if (androidShell() && !!(S.status && S.status.stripe_google_pay)) wallets.googlePay = 'auto';
      elements.create('payment', {wallets: wallets}).mount('#stripePay');
      const pay = document.createElement('button');
      pay.type = 'button';
      pay.id = 'stripePayBtn';
      pay.className = 'btn block';
      pay.textContent = tr('Pay', 'भुगतान');
      host.appendChild(pay);
      const returnUrl = intent.return_url || (location.origin + '/#wallet');
      await new Promise((resolve, reject) => {
        pay.onclick = async () => {
          if (pay.disabled) return;
          showPayBusy(pay);
          const signal = {done: false};
          let settled = false;
          const finish = (err, value) => {
            if (settled) return;
            settled = true;
            signal.done = true;
            if (err) {
              clearPayBusy(pay);
              setPacksDisabled(false);
              reject(err);
            } else resolve(value);
          };
          let startCents = 0;
          try {
            const startView = await api('/api/connect/wallet?device=' + encodeURIComponent(DEVICE));
            startCents = Number(startView.balance_cents) || 0;
          } catch (err) {
            payLog('wallet-before', err);
          }
          const poll = waitForBalance(startCents, signal).then(ok => {
            if (ok) finish(null, {credited: true});
            return ok;
          }).catch(err => {
            payLog('wallet-poll', err);
            return false;
          });
          try {
            const result = await withTimeout(stripe.confirmPayment({
              elements: elements,
              redirect: 'if_required',
              confirmParams: {return_url: returnUrl},
            }), 30000, 'confirmPayment');
            if (settled) return;
            if (result.error) throw new Error(result.error.message);
            const pi = result.paymentIntent || {};
            if (!pi.id || (pi.status && pi.status !== 'succeeded')) {
              const err = new Error('payment_pending');
              err.code = 'payment_pending';
              throw err;
            }
            await withTimeout(api('/api/connect/wallet/confirm', {device: DEVICE, payment_intent: pi.id}), 30000, 'wallet-confirm');
            finish(null, result);
          } catch (err) {
            if (settled) return;
            const step = (err && err.step) || 'confirmPayment';
            payLog(step, err);
            if (err && err.code === 'timeout') {
              const ok = await poll;
              if (ok) { finish(null, {credited: true}); return; }
              finish(slowPayError());
              return;
            }
            finish(err);
          }
        };
      });
    } catch (err) {
      setPacksDisabled(false);
      throw err;
    }
  }
  async function begin(id, mode) {
    const key = crypto.randomUUID ? crypto.randomUUID() : String(Date.now());
    let profile = null;
    try { profile = profileBody(activeProfile()); } catch (e) { profile = null; }
    if (mode === 'call') await requireMic();
    let session;
    try {
      session = await api('/api/connect/sessions', {
        device: DEVICE, astrologer_id: id, mode: mode, question: lastQuestion(), profile: profile, idempotency_key: key,
      });
    } catch (err) {
      if (mode === 'call') releasePrimedMic();
      throw err;
    }
    if (mode === 'call') openCall(session);
    else openChat(session);
  }
  function clockReading(session, nowMs) {
    const now = typeof nowMs === 'number' ? nowMs : Date.now();
    if (!session || session.status !== 'active' || !session.started_at) {
      return {time: '00:00', cost: '$0.00', ticking: false};
    }
    if (session.media_state === 'pending') return {time: '00:00', cost: '$0.00', ticking: false};
    const start = Date.parse(session.media_state === 'live' && session.billing_started_at ? session.billing_started_at : session.started_at);
    if (isNaN(start)) return {time: '00:00', cost: '$0.00', ticking: false};
    const sec = Math.max(0, Math.floor((now - start) / 1000));
    const mm = String(Math.floor(sec / 60)).padStart(2, '0');
    const ss = String(sec % 60).padStart(2, '0');
    return {time: mm + ':' + ss, cost: session.cost_label || '$0.00', ticking: true};
  }
  function paintClock() {
    if (!live) return;
    const reading = clockReading(live.session);
    const node = $('#connectClock');
    const cost = $('#connectCost');
    if (node) node.textContent = reading.time;
    if (cost) cost.textContent = reading.cost;
    const barTime = document.getElementById('returnCallTime');
    if (barTime) barTime.textContent = reading.time;
    paintVoiceDebug(live.room);
  }
  function updateReturnBar(show, onReturn) {
    let bar = document.getElementById('returnCallBar');
    if (!show || !live) {
      if (bar) bar.remove();
      return;
    }
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'returnCallBar';
      bar.className = 'return-call-bar';
      document.body.appendChild(bar);
    }
    const reading = clockReading(live.session);
    const label = live.session && live.session.mode === 'call' ? tr('Call in progress', 'कॉल चल रही है') : tr('Session in progress', 'सत्र चल रहा है');
    bar.innerHTML = '<span>' + esc(label) + ' · <span id="returnCallTime">' + esc(reading.time) + '</span></span><button type="button" class="btn" id="returnCallBtn">' + tr('Return to call', 'कॉल पर लौटें') + '</button>';
    const btn = document.getElementById('returnCallBtn');
    if (btn) btn.onclick = () => { if (onReturn) onReturn(); };
  }
  function mountUserCallDock(html) {
    if (window.closeSheet) closeSheet({skipRate: true});
    let dock = document.getElementById('userCallDock');
    if (!dock) {
      dock = document.createElement('div');
      dock.id = 'userCallDock';
      dock.className = 'sheet-bg as-bottom connect-offer connect-live user-call-dock';
      document.body.appendChild(dock);
    }
    dock.innerHTML = html;
    dock.hidden = false;
    document.body.classList.add('sheet-lock', 'connect-open');
    document.body.classList.remove('call-minimized');
    const root = document.getElementById('root');
    if (root) root.setAttribute('aria-hidden', 'true');
    updateReturnBar(false);
    return dock;
  }
  function minimizeUserCall() {
    const dock = document.getElementById('userCallDock');
    if (!dock || !live || live.role === 'astrologer') return;
    dock.hidden = true;
    const sh = document.getElementById('sheet');
    if (!sh || sh.hidden) {
      document.body.classList.remove('sheet-lock', 'connect-open');
      const root = document.getElementById('root');
      if (root) root.removeAttribute('aria-hidden');
    }
    document.body.classList.add('call-minimized');
    updateReturnBar(true, restoreUserCall);
  }
  function restoreUserCall() {
    const dock = document.getElementById('userCallDock');
    if (!dock || !live || live.role === 'astrologer') { updateReturnBar(false); return; }
    dock.hidden = false;
    document.body.classList.add('sheet-lock', 'connect-open');
    document.body.classList.remove('call-minimized');
    const root = document.getElementById('root');
    if (root) root.setAttribute('aria-hidden', 'true');
    updateReturnBar(false);
  }
  function minimizeAstroCall() {
    const dock = document.getElementById('astroCallDock');
    if (!dock || !live || live.role !== 'astrologer') return;
    dock.hidden = true;
    astroCallMinimized = true;
    updateReturnBar(true, restoreAstroCall);
  }
  function restoreAstroCall() {
    const dock = document.getElementById('astroCallDock');
    if (!dock || !live || live.role !== 'astrologer') { updateReturnBar(false); return; }
    dock.hidden = false;
    astroCallMinimized = false;
    updateReturnBar(false);
  }
  function syncClock() {
    const ticking = !!(live && clockReading(live.session).ticking);
    if (!ticking) {
      if (clock) clearInterval(clock);
      clock = 0;
      paintClock();
      return;
    }
    paintClock();
    if (clock) return;
    clock = setInterval(paintClock, 1000);
  }
  function watch(session, role, token) {
    keepCallMusic = !!(session && session.mode === 'call');
    stop();
    keepCallMusic = false;
    live = {id: session.id, room: null, role: role || 'user', token: token || null, session: session, messages: [], gen: generation};
    syncClock();
    timer = setInterval(() => beat().catch(() => {}), 3000);
  }
  function mediaEndText(view) {
    if (view.end_reason === 'mic_blocked') {
      return tr('Microphone blocked. Allow it in settings, then call again. No charge was made.',
        'माइक्रोफ़ोन ब्लॉक है। सेटिंग्स में अनुमति दें, फिर दोबारा कॉल करें। कोई शुल्क नहीं लगा।');
    }
    return tr('The call ended because sound did not connect both ways. No charge was made.',
      'कॉल समाप्त हुई क्योंकि आवाज़ दोनों ओर नहीं जुड़ी। कोई शुल्क नहीं लगा।');
  }
  function paintMeter(view) {
    const fee = $('#connectFee');
    const net = $('#connectNet');
    if (fee) fee.textContent = view.fee_label || '';
    if (net) net.textContent = view.net_label || '';
  }
  async function beat() {
    if (!live || beating) return;
    beating = true;
    const gen = live.gen;
    const id = live.id;
    const astro = live.role === 'astrologer';
    const token = live.token;
    try {
      const body = astro ? {role: 'astrologer', device: ''} : {role: 'user', device: DEVICE};
      const view = await api('/api/connect/sessions/' + id + '/heartbeat', body, token);
      if (!live || live.gen !== gen) return;
      live.session = view;
      syncClock();
      paintMeter(view);
      if (view.status === 'ended') {
        stop();
        if (astro) {
          if (window.toast && (view.end_reason === 'no_media' || view.end_reason === 'mic_blocked')) toast(mediaEndText(view));
          showAstroSummary(view);
        } else {
          const missed = view.end_reason === 'unanswered';
          const silent = view.end_reason === 'no_media' || view.end_reason === 'mic_blocked';
          if (window.toast) toast(missed
            ? tr('No one accepted in time. Your hold was returned.', 'समय पर कोई स्वीकार नहीं किया। होल्ड लौटा दी गई।')
            : silent ? mediaEndText(view)
            : tr('Session ended', 'सत्र समाप्त') + ' · ' + (view.cost_label || ''));
          if (ratable(view)) openRating(view);
          else closeSheet();
        }
        return;
      }
      if (view.status === 'active' && view.mode === 'call') joinVoice();
      if ($('#connectLog')) {
        const q = (astro ? 'after=0' : ('device=' + encodeURIComponent(DEVICE) + '&after=0')) + '&t=' + Date.now();
        const msgs = await api('/api/connect/sessions/' + id + '/messages?' + q, null, token);
        if (!live || live.gen !== gen) return;
        showMessages(msgs && msgs.messages);
      }
    } finally {
      beating = false;
    }
  }
  function mergeById(current, incoming) {
    const map = new Map();
    (current || []).forEach(item => {
      if (!item || item.id == null || (item.sender !== 'user' && item.sender !== 'astrologer')) return;
      map.set(String(item.id), {id: String(item.id), sender: item.sender, body: String(item.body || '')});
    });
    (incoming || []).forEach(item => {
      if (!item || item.id == null || (item.sender !== 'user' && item.sender !== 'astrologer')) return;
      const id = String(item.id);
      const body = String(item.body || '');
      if (id.indexOf('tmp-') !== 0) {
        for (const [key, prev] of map) {
          if (key.indexOf('tmp-') === 0 && prev.sender === item.sender && prev.body === body) {
            map.delete(key);
            break;
          }
        }
      }
      map.set(id, {id: id, sender: item.sender, body: body});
    });
    return Array.from(map.values()).sort((a, b) => {
      const aTmp = a.id.indexOf('tmp-') === 0;
      const bTmp = b.id.indexOf('tmp-') === 0;
      if (aTmp !== bTmp) return aTmp ? 1 : -1;
      return (Number(a.id) || 0) - (Number(b.id) || 0);
    });
  }
  function showMessages(incoming, dropId) {
    if (!live) return;
    let next = mergeById(live.messages, incoming);
    if (dropId) next = next.filter(item => item.id !== String(dropId));
    live.messages = next;
    renderThread();
  }
  function mineRole() {
    return live && live.role === 'astrologer' ? 'astrologer' : 'user';
  }
  function otherName() {
    const session = (live && live.session) || {};
    if (live && live.role === 'astrologer') return seekerLabel(session);
    return session.astrologer_name || tr('Astrologer', 'ज्योतिषी');
  }
  function bubbleNode(m) {
    const node = document.createElement('div');
    const mine = m.sender === mineRole();
    node.className = 'bubble ' + (mine ? 'me' : 'them');
    node.setAttribute('data-id', String(m.id || ''));
    node.setAttribute('data-sender', m.sender || '');
    node.setAttribute('data-body', m.body || '');
    if (String(m.id || '').indexOf('tmp-') === 0) node.setAttribute('data-pending', '1');
    if (!mine) {
      const who = document.createElement('span');
      who.className = 'who';
      who.textContent = otherName();
      node.appendChild(who);
    }
    const p = document.createElement('p');
    p.textContent = m.body || '';
    node.appendChild(p);
    return node;
  }
  function renderThread() {
    const log = $('#connectLog');
    if (!log || !live) return;
    const frag = document.createDocumentFragment();
    const items = live.messages || [];
    if (!items.length && !(live.session && live.session.status === 'active')) {
      const wait = document.createElement('p');
      wait.className = 'them';
      wait.textContent = tr('Waiting for them to join.', 'उनके जुड़ने की प्रतीक्षा।');
      frag.appendChild(wait);
    }
    items.forEach(m => frag.appendChild(bubbleNode(m)));
    const nearEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 48;
    log.textContent = '';
    log.appendChild(frag);
    if (nearEnd) log.scrollTop = log.scrollHeight;
  }
  function openChat(session) {
    if (live && live.id === session.id && live.role !== 'astrologer' && $('#connectLog')) {
      live.session = session;
      syncClock();
      showMessages([]);
      return;
    }
    watch(session);
    const dock = mountUserCallDock(`<div class="sheet connect-live" role="dialog" aria-modal="true" aria-label="${esc(session.astrologer_name)}">
      <div class="connect-head">
        <div class="connect-av" aria-hidden="true">${esc((session.astrologer_name || '?').slice(0, 1))}</div>
        <div class="grow"><b>${esc(session.astrologer_name)}</b><span class="connect-meter"><span id="connectClock">00:00</span> · <span id="connectCost">${esc(session.cost_label)}</span></span></div>
        <button type="button" class="btn quiet" id="userMinimize" style="min-height:36px;padding:6px 10px;font-size:13px">${tr('Minimize', 'छोटा करें')}</button>
        <button type="button" class="btn quiet" id="connectEnd">${tr('End', 'समाप्त')}</button>
      </div>
      <div class="connect-log" id="connectLog"></div>
      <form id="connectForm" class="ask-bar"><textarea id="connectInput" rows="1" maxlength="2000" aria-label="${tr('Message', 'संदेश')}"></textarea>
        <button type="submit" class="btn" id="connectSend">${tr('Send', 'भेजें')}</button></form>
      <button type="button" class="btn quiet" id="connectReport">${tr('Report', 'रिपोर्ट')}</button>
      <button type="button" class="btn quiet" id="connectBlock">${tr('Block', 'ब्लॉक')}</button>
    </div>`);
    const minChat = $('#userMinimize', dock);
    if (minChat) minChat.onclick = minimizeUserCall;
    $('#connectEnd', dock).onclick = () => finish().catch(showErr);
    $('#connectForm', dock).onsubmit = e => { e.preventDefault(); send().catch(showErr); };
    $('#connectReport', dock).onclick = () => openReport(session, null);
    $('#connectBlock', dock).onclick = () => block(session).catch(showErr);
    paintClock();
    showMessages([]);
  }
  function lockSend(locked) {
    const btn = $('#connectSend');
    const input = $('#connectInput');
    if (btn) btn.disabled = locked;
    if (input) input.disabled = locked;
  }
  async function postChat(sender, token, device) {
    const input = $('#connectInput');
    const text = ((input && input.value) || '').trim();
    if (!text || !live || sending) return;
    sending = true;
    lockSend(true);
    const gen = live.gen;
    const sessionId = live.id;
    input.value = '';
    const tmp = 'tmp-' + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    showMessages([{id: tmp, sender: sender, body: text}]);
    try {
      const saved = await api('/api/connect/sessions/' + sessionId + '/messages', {sender: sender, body: text, device: device}, token);
      if (live && live.gen === gen && saved && saved.id != null) showMessages([{id: saved.id, sender: sender, body: text}]);
    } catch (err) {
      if (live && live.gen === gen) showMessages([], tmp);
      if (input && input.isConnected && !input.value) input.value = text;
      throw err;
    } finally {
      sending = false;
      lockSend(false);
    }
  }
  async function send() {
    await postChat('user', null, DEVICE);
  }
  function requireVoiceRoom() {
    const person = live && live.room && live.room.localParticipant;
    if (person) return person;
    setVoiceNote(tr('The voice room is not connected yet.', 'वॉइस रूम अभी जुड़ा नहीं है।'));
    return null;
  }
  function bindMute(button) {
    if (!button) return;
    button.onclick = ev => {
      const person = requireVoiceRoom();
      if (!person) return;
      const wasMuted = ev.currentTarget.getAttribute('aria-pressed') === 'true';
      const enableMic = wasMuted;
      ev.currentTarget.setAttribute('aria-pressed', enableMic ? 'false' : 'true');
      person.setMicrophoneEnabled(enableMic).catch(err => setVoiceNote(voiceErrorText(err)));
    };
  }
  function bindSpeaker(button) {
    if (!button) return;
    button.onclick = ev => {
      if (!requireVoiceRoom()) return;
      const pressed = ev.currentTarget.getAttribute('aria-pressed') !== 'true';
      ev.currentTarget.setAttribute('aria-pressed', pressed ? 'true' : 'false');
    };
  }
  function setVoiceNote(text) {
    const note = $('#connectVoice');
    if (note) note.textContent = text || '';
  }
  function voiceErrorText(err) {
    const code = (err && (err.code || err.name)) || '';
    const msg = (err && err.message) || '';
    if (code === 'call_unavailable') return tr('Voice is not set up on the server yet. Ending still stops the bill.', 'वॉइस सर्वर पर अभी सेट नहीं है। समाप्त करने पर शुल्क रुक जाता है।');
    if (code === 'call_not_ready') return tr('Waiting for the call to start.', 'कॉल शुरू होने की प्रतीक्षा।');
    if (code === 'NotAllowedError' || code === 'PermissionDeniedError' || code === 'SecurityError' || /not allowed|permission|microphone|setMutedState|getUserMedia/i.test(msg)) {
      return tr('Microphone blocked. Allow it in settings, then try again.', 'माइक्रोफ़ोन ब्लॉक है। सेटिंग्स में अनुमति दें, फिर कोशिश करें।');
    }
    return tr('The voice room could not be reached. Check your connection.', 'वॉइस रूम तक नहीं पहुँच सके। कनेक्शन जाँचें।');
  }
  let LiveKit = null;
  let primedRoom = null;
  let primedMic = null;
  let primedMicPromise = null;
  let primedMicError = null;
  function releasePrimedMic() {
    if (primedMic) {
      try { primedMic.getTracks().forEach(track => { try { track.stop(); } catch (e) { /* already stopped */ } }); } catch (e) { /* no tracks */ }
    }
    primedMic = null;
    primedMicPromise = null;
    primedMicError = null;
  }
  function primeMic() {
    if (primedMic || primedMicPromise || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
    primedMicError = null;
    primedMicPromise = navigator.mediaDevices.getUserMedia({audio: true}).then(stream => {
      primedMic = stream;
    }, err => {
      primedMicError = err;
    });
  }
  function micBlockedError() {
    const err = new Error(tr('Microphone blocked. Allow it in settings, then try again. You were not charged.',
      'माइक्रोफ़ोन ब्लॉक है। सेटिंग्स में अनुमति दें, फिर कोशिश करें। आपसे कोई शुल्क नहीं लिया गया।'));
    err.code = 'mic_blocked';
    return err;
  }
  // Ask for the microphone before anything is booked or accepted. A refusal stops the call here.
  async function requireMic() {
    primeMic();
    if (primedMicPromise) {
      try { await primedMicPromise; } catch (e) { /* the error is read below */ }
    }
    if (primedMic) return;
    releasePrimedMic();
    throw micBlockedError();
  }
  function preloadLiveKit() {
    if (LiveKit) return;
    import('https://cdn.jsdelivr.net/npm/livekit-client@2.9.0/+esm').then(mod => { LiveKit = mod; }).catch(() => {});
  }
  function ensureRemoteAudio() {
    let audio = document.getElementById('connectRemoteAudio');
    if (!audio) {
      audio = document.createElement('audio');
      audio.id = 'connectRemoteAudio';
      audio.autoplay = true;
      audio.playsInline = true;
      audio.setAttribute('playsinline', '');
      audio.setAttribute('webkit-playsinline', '');
      audio.setAttribute('autoplay', '');
    }
    if (audio.parentNode !== document.body) document.body.appendChild(audio);
    return audio;
  }
  function releaseDemoVoice() {
    if (live && live.demoRoom && live.demoRoom.disconnect) {
      try { live.demoRoom.disconnect(); } catch (e) { /* the review greeting room is already gone */ }
    }
    if (live) live.demoRoom = null;
    if (greetingCtx && greetingCtx.close) {
      try { greetingCtx.close(); } catch (e) { /* already closed */ }
    }
    greetingCtx = null;
  }
  function primeGreeting() {
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      if (!greetingCtx || greetingCtx.state === 'closed') greetingCtx = new AC();
      if (greetingCtx.resume) greetingCtx.resume();
    } catch (e) { /* the call still connects if the greeting context cannot start */ }
  }
  async function demoGreetingBuffer(ctx) {
    try {
      const res = await fetch('demo-greeting.wav');
      if (res.ok) return await ctx.decodeAudioData(await res.arrayBuffer());
    } catch (e) { /* a short tone is used if the file cannot be decoded */ }
    const rate = ctx.sampleRate;
    const length = Math.floor(rate * 1.6);
    const buffer = ctx.createBuffer(1, length, rate);
    const data = buffer.getChannelData(0);
    for (let i = 0; i < length; i++) {
      const t = i / rate;
      const env = Math.min(1, i / (rate * 0.04)) * Math.min(1, (length - i) / (rate * 0.08));
      data[i] = env * 0.25 * (Math.sin(2 * Math.PI * 220 * t) + 0.6 * Math.sin(2 * Math.PI * 330 * t));
    }
    return buffer;
  }
  async function startDemoVoice(session) {
    if (!live || !session || !session.demo || live.demoRoom || live.role === 'astrologer') return;
    const info = await api('/api/connect/sessions/' + session.id + '/demo-voice', {device: DEVICE});
    const mod = LiveKit || await import('https://cdn.jsdelivr.net/npm/livekit-client@2.9.0/+esm');
    LiveKit = mod;
    const room = new mod.Room();
    await room.connect(info.url, info.token);
    try {
      primeGreeting();
      const ctx = greetingCtx;
      if (!ctx) throw new Error('no_audio');
      if (ctx.resume) await ctx.resume();
      const buffer = await demoGreetingBuffer(ctx);
      const src = ctx.createBufferSource();
      src.buffer = buffer;
      src.loop = true;
      const dest = ctx.createMediaStreamDestination();
      src.connect(dest);
      src.start();
      const track = dest.stream.getAudioTracks()[0];
      await room.localParticipant.publishTrack(track, {source: mod.Track.Source.Microphone});
      if (live) live.demoRoom = room;
      else room.disconnect();
    } catch (err) {
      try { room.disconnect(); } catch (e) { /* already closed */ }
      throw err;
    }
  }
  function primeCallAudio() {
    const audio = ensureRemoteAudio();
    try { const played = audio.play(); if (played && played.catch) played.catch(() => {}); } catch (e) { /* the Accept tap retries */ }
    primeMic();
    primeGreeting();
    if (!LiveKit || !LiveKit.Room) return;
    if (!primedRoom) primedRoom = new LiveKit.Room();
    try {
      const started = primedRoom.startAudio && primedRoom.startAudio();
      if (started && started.catch) started.catch(() => {});
    } catch (e) { /* startAudio is tried again after the room connects */ }
  }
  function localMicLabel(room) {
    const person = room && room.localParticipant;
    if (!person || !person.trackPublications || !person.trackPublications.forEach) return 'unpublished · track no';
    let found = null;
    person.trackPublications.forEach(pub => {
      if (!pub) return;
      const source = pub.source || (pub.track && pub.track.source) || '';
      const kind = pub.kind || (pub.track && pub.track.kind) || '';
      if (source === 'microphone' || (kind === 'audio' && source !== 'screen_share_audio')) found = pub;
    });
    if (!found) return 'unpublished · track no';
    const track = found.track;
    const media = track && track.mediaStreamTrack;
    const present = !!(track && (!media || media.readyState === 'live'));
    const muted = found.isMuted === true || (track && track.isMuted === true) || (media && media.enabled === false);
    return (muted ? 'muted' : 'published') + ' · track ' + (present ? 'yes' : 'no');
  }
  function micDenied(err) {
    const code = (err && (err.name || err.code)) || '';
    const msg = (err && err.message) || '';
    return code === 'NotAllowedError' || code === 'PermissionDeniedError' || code === 'SecurityError' || /not allowed|permission|notreadable|getUserMedia/i.test(msg);
  }
  function countRemoteAudio(room) {
    let people = 0, tracks = 0;
    if (!room || !room.remoteParticipants || !room.remoteParticipants.forEach) return {people: 0, tracks: 0};
    room.remoteParticipants.forEach(person => {
      people += 1;
      if (!person.trackPublications || !person.trackPublications.forEach) return;
      person.trackPublications.forEach(pub => {
        const kind = pub && (pub.kind || (pub.track && pub.track.kind));
        if (kind === 'audio' && pub.isSubscribed !== false) tracks += 1;
      });
    });
    return {people: people, tracks: tracks};
  }
  function paintVoiceDebug(room) {
    if (!voiceDebugOn) return;
    let el = document.getElementById('voiceDebug');
    if (!el) {
      el = document.createElement('p');
      el.id = 'voiceDebug';
      el.className = 'sub';
    }
    const host = document.querySelector('.call-screen') || document.getElementById('astroSession') || document.body;
    if (el.parentNode !== host) host.appendChild(el);
    const counts = countRemoteAudio(room);
    const playback = room && typeof room.canPlaybackAudio !== 'undefined' ? String(room.canPlaybackAudio) : 'n/a';
    el.textContent = 'room ' + ((room && room.state) || 'none')
      + ' · remotes ' + counts.people
      + ' · audio ' + counts.tracks
      + ' · playback ' + playback
      + ' · mic ' + localMicLabel(room);
  }
  function attachRemoteAudio(track) {
    if (!track || track.kind !== 'audio' || !track.attach) return;
    const audio = ensureRemoteAudio();
    track.attach(audio);
    try { const played = audio.play(); if (played && played.catch) played.catch(() => {}); } catch (e) { /* Tap to enable audio retries playback */ }
    paintVoiceDebug(live && live.room);
  }
  function showTapAudio(room) {
    if (document.getElementById('connectEnableAudio')) return;
    const host = document.getElementById('connectVoice');
    const btn = document.createElement('button');
    btn.id = 'connectEnableAudio';
    btn.type = 'button';
    btn.className = 'btn';
    btn.textContent = tr('Tap to enable audio', 'आवाज़ चालू करने के लिए टैप करें');
    if (host && host.parentNode) host.parentNode.insertBefore(btn, host.nextSibling);
    else document.body.appendChild(btn);
    btn.onclick = async () => {
      try {
        if (room.startAudio) await room.startAudio();
        const audio = document.getElementById('connectRemoteAudio');
        if (audio && audio.play) audio.play().catch(() => {});
        await publishMic(room);
        btn.remove();
        setVoiceNote('');
        paintVoiceDebug(room);
      } catch (err) {
        setVoiceNote(voiceErrorText(err));
      }
    };
  }
  async function publishMic(room) {
    if (!room || !room.localParticipant) throw new Error('microphone not published');
    if (primedMicPromise) {
      try { await primedMicPromise; } catch (err) { primedMicError = err; }
    }
    if (primedMicError && !primedMic) throw primedMicError;
    let last = null;
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        if (primedMic) {
          const media = primedMic.getAudioTracks()[0];
          if (media && media.readyState === 'live' && media.muted !== true) {
            const pub = await room.localParticipant.publishTrack(media, {source: 'microphone'});
            if (pub && pub.isMuted && pub.unmute) await pub.unmute();
            primedMic = null;
            return;
          }
          primedMic = null;
        }
        const pub = await room.localParticipant.setMicrophoneEnabled(true);
        if (pub && pub.isMuted && pub.unmute) await pub.unmute();
        if (localMicLabel(room).indexOf('published') === 0 || (pub && pub.track)) return;
        last = new Error('microphone not published');
      } catch (err) {
        last = err;
        if (micDenied(err)) throw err;
      }
      if (attempt < 2) await sleep(400);
    }
    throw last || new Error('microphone not published');
  }
  function watchPlayback(room, mod) {
    const onPlayback = playing => {
      paintVoiceDebug(room);
      if (playing === false || room.canPlaybackAudio === false) showTapAudio(room);
      else {
        const btn = document.getElementById('connectEnableAudio');
        if (btn) btn.remove();
      }
    };
    const named = mod && mod.RoomEvent && mod.RoomEvent.AudioPlaybackStatusChanged;
    room.on(named || 'audioPlaybackStatusChanged', onPlayback);
  }
  async function reportMedia(flags) {
    if (!live) return null;
    const gen = live.gen;
    const astro = live.role === 'astrologer';
    const body = Object.assign({role: astro ? 'astrologer' : 'user', device: astro ? '' : DEVICE, sent: false, heard: false, blocked: false}, flags);
    const view = await api('/api/connect/sessions/' + live.id + '/media', body, live.token);
    if (live && live.gen === gen && view && view.status) {
      live.session = view;
      syncClock();
      paintMeter(view);
      if (view.status === 'ended') beat().catch(() => {});
    }
    return view;
  }
  function micTrackLive(room) {
    const person = room && room.localParticipant;
    let ok = false;
    if (person && person.trackPublications && person.trackPublications.forEach) {
      person.trackPublications.forEach(pub => {
        const track = pub && pub.track;
        if (!track || track.kind !== 'audio' || pub.isMuted === true) return;
        const media = track.mediaStreamTrack;
        if (!media || (media.readyState === 'live' && media.enabled !== false && media.muted !== true)) ok = true;
      });
    }
    return ok;
  }
  async function readFlow(room) {
    const flow = {micLive: micTrackLive(room), sentBytes: null, heardBytes: null, remoteTracks: 0, playbackOk: true};
    const person = room && room.localParticipant;
    if (person && person.trackPublications && person.trackPublications.forEach) {
      const mine = [];
      person.trackPublications.forEach(pub => { if (pub && pub.track && pub.track.kind === 'audio') mine.push(pub.track); });
      for (const track of mine) {
        if (typeof track.getSenderStats !== 'function') continue;
        try {
          const stats = await track.getSenderStats();
          if (stats && typeof stats.bytesSent === 'number') flow.sentBytes = (flow.sentBytes || 0) + stats.bytesSent;
        } catch (e) { /* stats are best effort */ }
      }
    }
    if (room && room.remoteParticipants && room.remoteParticipants.forEach) {
      const theirs = [];
      room.remoteParticipants.forEach(other => {
        if (!other.trackPublications || !other.trackPublications.forEach) return;
        other.trackPublications.forEach(pub => {
          if (pub && pub.track && pub.track.kind === 'audio') theirs.push(pub.track);
        });
      });
      flow.remoteTracks = theirs.length;
      for (const track of theirs) {
        if (typeof track.getReceiverStats !== 'function') continue;
        try {
          const stats = await track.getReceiverStats();
          if (stats && typeof stats.bytesReceived === 'number') flow.heardBytes = (flow.heardBytes || 0) + stats.bytesReceived;
        } catch (e) { /* stats are best effort */ }
      }
    }
    const audio = document.getElementById('connectRemoteAudio');
    flow.playbackOk = room.canPlaybackAudio !== false && !!audio && !audio.paused && !audio.muted;
    return flow;
  }
  // The clock and the bill start only when this side is sending sound and hearing the other side.
  function startMediaWatch(room) {
    if (!live || live.mediaWatch) return;
    live.mediaWatch = true;
    const gen = live.gen;
    const base = {sent: null, heard: null};
    const told = {sent: false, heard: false};
    let ticks = 0;
    const grew = (key, now) => {
      if (now === null) return null;
      if (base[key] === null) { base[key] = now; return false; }
      return now > base[key];
    };
    const step = async () => {
      if (!live || live.gen !== gen) return;
      if (live.session && live.session.media_state !== 'pending') {
        if (!live.micFailed) setVoiceNote('');
        return;
      }
      ticks += 1;
      let flow = null;
      try { flow = await readFlow(room); } catch (e) { flow = null; }
      if (!live || live.gen !== gen) return;
      if (flow) {
        const sentGrew = grew('sent', flow.sentBytes);
        const heardGrew = grew('heard', flow.heardBytes);
        const sent = flow.micLive && (sentGrew === null ? true : sentGrew);
        const heard = flow.remoteTracks > 0 && flow.playbackOk && (heardGrew === null ? true : heardGrew);
        if ((sent && !told.sent) || (heard && !told.heard)) {
          try {
            await reportMedia({sent: sent, heard: heard});
            if (sent) told.sent = true;
            if (heard) told.heard = true;
          } catch (e) { /* tried again on the next tick */ }
        }
        if (ticks >= 8 && live && live.session && live.session.media_state === 'pending') {
          if (!sent) {
            setVoiceNote(tr('Your microphone is not sending sound. Make sure it is not muted and that it is allowed in settings.',
              'आपका माइक्रोफ़ोन आवाज़ नहीं भेज रहा। जाँचें कि वह म्यूट नहीं है और सेटिंग्स में अनुमति है।'));
          } else if (flow.remoteTracks === 0) {
            setVoiceNote(tr('Waiting for the other side to connect sound. You are not charged yet.',
              'दूसरी ओर की आवाज़ जुड़ने की प्रतीक्षा। अभी कोई शुल्क नहीं।'));
          } else if (!heard) {
            if (!flow.playbackOk) showTapAudio(room);
            setVoiceNote(tr('You cannot hear the other side yet. Tap to enable audio and turn up the volume. You are not charged yet.',
              'आप दूसरी ओर को अभी सुन नहीं पा रहे। आवाज़ चालू करने के लिए टैप करें और वॉल्यूम बढ़ाएँ। अभी कोई शुल्क नहीं।'));
          }
        } else if (ticks < 8 && !live.micFailed) {
          setVoiceNote(tr('Connecting sound. Billing starts only when you can both hear each other.',
            'आवाज़ जुड़ रही है। शुल्क तभी शुरू होता है जब आप दोनों एक-दूसरे को सुन सकें।'));
        }
      }
      if (ticks < 75) setTimeout(step, 1000);
    };
    setTimeout(step, 1000);
  }
  async function attachVoice(info) {
    const mod = LiveKit || await import('https://cdn.jsdelivr.net/npm/livekit-client@2.9.0/+esm');
    LiveKit = mod;
    const room = primedRoom || new mod.Room();
    primedRoom = null;
    const onTrack = track => attachRemoteAudio(track);
    if (mod.RoomEvent && mod.RoomEvent.TrackSubscribed) room.on(mod.RoomEvent.TrackSubscribed, onTrack);
    else room.on('trackSubscribed', onTrack);
    const onDisconnect = () => {
      if (!live || live.room !== room) return;
      if (live.session && live.session.status === 'active') {
        live.voiceJoined = false;
        if (document.visibilityState === 'visible') {
          setTimeout(() => { if (live && live.session && live.session.status === 'active' && !live.voiceJoined) joinVoice(); }, 1500);
        }
      }
    };
    if (mod.RoomEvent && mod.RoomEvent.Disconnected) room.on(mod.RoomEvent.Disconnected, onDisconnect);
    else room.on('disconnected', onDisconnect);
    watchPlayback(room, mod);
    if (room.state !== 'connected') await room.connect(info.url, info.token);
    if (live) live.room = room;
    holdScreenOn();
    if (live && live.session && live.session.demo) {
      try { await startDemoVoice(live.session); }
      catch (err) { setVoiceNote(tr('The demo greeting could not start.', 'डेमो अभिवादन शुरू नहीं हो सका।')); }
    }
    ensureRemoteAudio();
    if (room.remoteParticipants && room.remoteParticipants.forEach) {
      room.remoteParticipants.forEach(person => {
        if (!person.trackPublications) return;
        person.trackPublications.forEach(pub => { if (pub && pub.track) attachRemoteAudio(pub.track); });
      });
    }
    paintVoiceDebug(room);
    let micReady = true;
    try {
      await publishMic(room);
    } catch (err) {
      micReady = false;
      if (live) live.micFailed = true;
      setVoiceNote(voiceErrorText(err));
      showTapAudio(room);
      // A blocked microphone ends the call here with no charge. The clock never started.
      if (micDenied(err)) reportMedia({blocked: true}).catch(() => {});
    }
    startMediaWatch(room);
    if (room.canPlaybackAudio === false) {
      showTapAudio(room);
      return;
    }
    if (room.startAudio) {
      try { await room.startAudio(); } catch (err) { showTapAudio(room); return; }
    }
    if (micReady && room.canPlaybackAudio !== false) setVoiceNote('');
    paintVoiceDebug(room);
  }
  async function joinVoice() {
    if (!live || live.voiceJoined || live.joining) return;
    if (!live.session || live.session.mode !== 'call' || live.session.status !== 'active') return;
    live.joining = true;
    setVoiceNote(tr('Connecting to the call.', 'कॉल से जुड़ रहे हैं।'));
    const gen = live.gen;
    const id = live.id;
    const astro = live.role === 'astrologer';
    const auth = astro ? live.token : null;
    let delay = 1000;
    try {
      for (let attempt = 0; attempt < 6; attempt++) {
        if (!live || live.gen !== gen) return;
        try {
          const info = await api('/api/connect/sessions/' + id + '/call-token', astro ? {device: ''} : {device: DEVICE}, auth);
          if (!live || live.gen !== gen) return;
          live.voiceJoined = true;
          await attachVoice(info);
          return;
        } catch (err) {
          if (err && err.code === 'call_not_ready' && attempt < 5) {
            setVoiceNote(voiceErrorText(err));
            await sleep(delay);
            delay = Math.min(delay * 2, 8000);
            continue;
          }
          setVoiceNote(voiceErrorText(err));
          return;
        }
      }
    } finally {
      if (live && live.gen === gen) live.joining = false;
    }
  }
  async function openCall(session) {
    watch(session);
    const dock = mountUserCallDock(`<div class="sheet connect-live" role="dialog" aria-modal="true" aria-label="${esc(session.astrologer_name)}">
      <div class="call-screen">
        <div class="connect-av" aria-hidden="true">${esc((session.astrologer_name || '?').slice(0, 1))}</div>
        <b>${esc(session.astrologer_name)}</b>
        <span class="connect-meter"><span id="connectClock">00:00</span> · <span id="connectCost">${esc(session.cost_label)}</span></span>
        <p class="sub" id="connectVoice">${tr('Waiting for the call to start.', 'कॉल शुरू होने की प्रतीक्षा।')}</p>
        ${keepOpenNote()}
        <div class="call-controls">
          <button type="button" class="btn quiet" id="connectMute" aria-pressed="false">${tr('Mute', 'म्यूट')}</button>
          <button type="button" class="btn quiet" id="connectSpeaker" aria-pressed="false">${tr('Speaker', 'स्पीकर')}</button>
          <button type="button" class="btn quiet" id="userMinimize">${tr('Minimize', 'छोटा करें')}</button>
          <button type="button" class="btn" id="connectEnd">${tr('End', 'समाप्त')}</button>
        </div>
        <div class="call-controls">
          <button type="button" class="btn quiet" id="connectReport">${tr('Report', 'रिपोर्ट')}</button>
          <button type="button" class="btn quiet" id="connectBlock">${tr('Block', 'ब्लॉक')}</button>
        </div>
      </div>
    </div>`);
    const minCall = $('#userMinimize', dock);
    if (minCall) minCall.onclick = minimizeUserCall;
    $('#connectEnd', dock).onclick = () => finish().catch(showErr);
    bindMute($('#connectMute', dock));
    bindSpeaker($('#connectSpeaker', dock));
    const reportCall = $('#connectReport', dock);
    if (reportCall) reportCall.onclick = () => openReport(session, null);
    const blockCall = $('#connectBlock', dock);
    if (blockCall) blockCall.onclick = () => block(session).catch(showErr);
    paintClock();
    if (session.status === 'active') joinVoice();
  }
  async function finish(opts) {
    if (!live) return;
    const id = live.id;
    stop();
    const view = await api('/api/connect/sessions/' + id + '/end', {device: DEVICE});
    if (!(opts && opts.rate === false) && ratable(view)) openRating(view);
    else closeSheet();
  }
  // Only a customer, only after the session really started, never the review demo.
  function ratable(view) {
    return !!(view && view.status === 'ended' && view.started_at && !view.demo
      && view.end_reason !== 'unanswered' && view.end_reason !== 'no_media' && view.end_reason !== 'mic_blocked'
      && view.device === DEVICE && view.astrologer_id);
  }
  function openRating(session) {
    const name = session.astrologer_name || tr('your astrologer', 'आपके ज्योतिषी');
    const labels = [
      tr('Poor', 'खराब'), tr('Fair', 'ठीक-ठाक'), tr('Good', 'अच्छा'), tr('Very good', 'बहुत अच्छा'), tr('Excellent', 'बहुत बढ़िया'),
    ];
    sheet(`<div class="sheet connect" role="dialog" aria-modal="true" aria-labelledby="rateTitleConnect">
      <button type="button" class="sheet-handle" aria-label="${tr('Drag down to close', 'बंद करने के लिए नीचे खींचें')}"><i></i></button>
      <h3 id="rateTitleConnect">${tr('How was your session?', 'आपका सत्र कैसा रहा?')}</h3>
      <p class="sub">${tr('Rate', 'रेटिंग दें')} ${esc(name)}</p>
      <div class="connect-stars" id="rateStars" role="radiogroup" aria-label="${tr('Stars', 'सितारे')}">${[1, 2, 3, 4, 5].map(n =>
        `<button type="button" role="radio" aria-checked="false" data-stars="${n}" aria-label="${n} ${tr('of 5', '/ 5')} · ${esc(labels[n - 1])}">★</button>`).join('')}</div>
      <p class="small muted connect-stars-note" id="rateNote" aria-live="polite">&nbsp;</p>
      <textarea class="input" id="rateComment" rows="3" maxlength="300" aria-label="${tr('Add a comment (optional)', 'टिप्पणी जोड़ें (वैकल्पिक)')}" placeholder="${tr('Add a comment (optional)', 'टिप्पणी जोड़ें (वैकल्पिक)')}"></textarea>
      <button type="button" class="btn block" id="rateSend" disabled>${tr('Submit', 'भेजें')}</button>
      <button type="button" class="btn quiet block" id="rateSkip">${tr('Skip', 'छोड़ें')}</button>
    </div>`);
    let picked = 0;
    const stars = Array.prototype.slice.call(document.querySelectorAll('#rateStars [data-stars]'));
    stars.forEach(b => b.onclick = () => {
      picked = Number(b.dataset.stars);
      stars.forEach(x => {
        const lit = Number(x.dataset.stars) <= picked;
        x.classList.toggle('on', lit);
        x.setAttribute('aria-checked', Number(x.dataset.stars) === picked ? 'true' : 'false');
      });
      $('#rateNote').textContent = labels[picked - 1];
      $('#rateSend').disabled = false;
    });
    $('#rateSkip').onclick = () => closeSheet();
    $('#rateSend').onclick = () => {
      if (!picked) return;
      const button = $('#rateSend');
      button.disabled = true;
      api('/api/connect/ratings', {
        device: DEVICE,
        session_id: session.id,
        stars: picked,
        comment: (($('#rateComment') && $('#rateComment').value) || '').trim().slice(0, 300),
      }).then(() => {
        closeSheet();
        if (window.toast) toast(tr('Thanks for your feedback', 'आपकी प्रतिक्रिया के लिए धन्यवाद'));
      }).catch(err => {
        if (err && err.code === 'already_rated') {
          closeSheet();
          if (window.toast) toast(tr('You already rated this session', 'आप इस सत्र को पहले ही रेटिंग दे चुके हैं'));
          return;
        }
        button.disabled = false;
        showErr(err);
      });
    };
  }
  function openReport(session, auth) {
    const choices = [
      [tr('Harassment', 'उत्पीड़न'), tr('Harassment', 'उत्पीड़न')],
      [tr('Sexual content', 'यौन सामग्री'), tr('Sexual content', 'यौन सामग्री')],
      [tr('Scam or payment', 'धोखा या भुगतान'), tr('Scam or payment', 'धोखा या भुगतान')],
    ];
    sheet(`<div class="sheet connect" role="dialog" aria-modal="true" aria-labelledby="reportTitle">
      <button type="button" class="sheet-handle" aria-label="${tr('Drag down to close', 'बंद करने के लिए नीचे खींचें')}"><i></i></button>
      <h3 id="reportTitle">${tr('Report', 'रिपोर्ट')}</h3>
      <div class="chips wrap" id="reportReasons">${choices.map((item, i) => `<button type="button" class="chip" data-reason="${i}">${esc(item[0])}</button>`).join('')}</div>
      <textarea class="input" id="reportText" rows="3" maxlength="300" aria-label="${tr('Or describe what happened', 'या बताएँ क्या हुआ')}" placeholder="${tr('Or describe what happened', 'या बताएँ क्या हुआ')}"></textarea>
      <button type="button" class="btn block" id="reportSend">${tr('Send report', 'रिपोर्ट भेजें')}</button>
    </div>`);
    let picked = '';
    document.querySelectorAll('#reportReasons [data-reason]').forEach(b => b.onclick = () => {
      picked = choices[Number(b.dataset.reason)][1];
      document.querySelectorAll('#reportReasons [data-reason]').forEach(x => x.setAttribute('aria-pressed', x === b ? 'true' : 'false'));
    });
    const send = $('#reportSend');
    if (send) send.onclick = () => {
      const typed = ($('#reportText') && $('#reportText').value || '').trim();
      const reason = typed || picked;
      if (reason.length < 3) {
        showErr(new Error(tr('Choose a reason or write a short note.', 'कोई कारण चुनें या छोटा नोट लिखें।')));
        return;
      }
      api('/api/connect/report', {
        device: (session && session.device) || DEVICE,
        astrologer_id: session.astrologer_id,
        session_id: session.id || '',
        reason: reason,
      }, auth || null).then(() => {
        if (window.closeSheet) closeSheet();
        if (window.toast) toast(tr('Report sent', 'रिपोर्ट भेज दी गई'));
      }).catch(showErr);
    };
  }
  async function block(session) {
    await api('/api/connect/block', {device: DEVICE, astrologer_id: session.astrologer_id});
    if (window.toast) toast(tr('Astrologer blocked', 'ज्योतिषी ब्लॉक हो गए'));
    finish({rate: false}).catch(showErr);
  }
  function portalRoot(title) {
    const root = document.getElementById('root');
    root.innerHTML = `<div class="portal"><div class="spread"><button type="button" class="btn quiet" id="portalBack">${tr('Back', 'वापस')}</button><b>${esc(title)}</b></div><div id="portalBody"></div></div>`;
    document.body.classList.remove('app-fit');
    const back = $('#portalBack');
    if (back) back.onclick = () => { if (location.hash) location.hash = ''; };
    return $('#portalBody');
  }
  // Inside the iOS or the Android app: sign-in only for astrologers, and no listing plan.
  function nativeShell() {
    return appShellName() !== '';
  }
  function appShellName() {
    try { if (typeof inIosApp === 'function' && inIosApp()) return 'ios'; } catch (e) { /* not iOS */ }
    try { if (typeof inAndroidApp === 'function' && inAndroidApp()) return 'android'; } catch (e) { /* not Android */ }
    return '';
  }
  function androidShell() {
    return appShellName() === 'android';
  }
  // Google Play: the wallet is US dollars for live sessions only. Acharya stays on Play billing.
  function walletScopeNote() {
    if (!androidShell()) return '';
    return `<p class="sub" id="walletScope">${tr('Your wallet is in US dollars and pays only for live chat or voice sessions with an astrologer. Acharya questions are paid separately through Google Play.', 'आपका वॉलेट US डॉलर में है और केवल ज्योतिषी के साथ लाइव चैट या वॉइस सत्र के लिए है। आचार्य प्रश्न का भुगतान अलग से Google Play से होता है।')}</p>`;
  }
  function keepOpenNote() {
    if (!androidShell()) return '';
    return `<p class="sub" id="keepOpen">${tr('Keep Drishti open and the screen on during the call. Android may pause the microphone if you switch apps or lock the phone.', 'कॉल के दौरान दृष्टि खुला और स्क्रीन चालू रखें। ऐप बदलने या फ़ोन लॉक करने पर Android माइक्रोफ़ोन रोक सकता है।')}</p>`;
  }
  // Screen Wake Lock during a voice call in the Android app, so the screen does not
  // turn off and Chrome does not mute the microphone.
  async function holdScreenOn() {
    if (!androidShell()) return;
    wakeWanted = true;
    try {
      if (!wakeLock && navigator.wakeLock && navigator.wakeLock.request && document.visibilityState === 'visible') {
        wakeLock = await navigator.wakeLock.request('screen');
        wakeLock.addEventListener('release', () => { wakeLock = null; });
      }
    } catch (e) { wakeLock = null; }
  }
  function releaseScreen() {
    wakeWanted = false;
    const held = wakeLock;
    wakeLock = null;
    if (held && held.release) { try { held.release(); } catch (e) { /* already released */ } }
  }
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible') return;
    if (wakeWanted) holdScreenOn();
    if (!live) return;
    beat().catch(() => {});
    if (live.session && live.session.mode === 'call' && live.session.status === 'active') {
      const state = live.room && live.room.state;
      if (!live.room || state === 'disconnected') {
        live.voiceJoined = false;
        live.joining = false;
        joinVoice();
      }
    }
  });
  function listingInactive(money) {
    const status = String((money && money.plan_status) || 'none');
    return status === 'none' || status === 'canceled' || status === '';
  }
  function planCards() {
    const days = (S.status && S.status.provider_trial_days) || 90;
    const month = (S.status && S.status.provider_monthly_label) || '$9.99';
    const year = (S.status && S.status.provider_yearly_label) || '$99';
    const low = (S.status && S.status.rate_min_cents) || 30;
    const high = (S.status && S.status.rate_max_cents) || 500;
    return {days, month, year, low, high};
  }
  function startPaidPlan(token, interval) {
    if (nativeShell()) return Promise.resolve();
    return api('/api/connect/astro/plan', {interval: interval}, token).then(d => { if (d.url) location.href = d.url; });
  }
  function bindPaidButtons(token, monthId, yearId) {
    const month = $(monthId || '#planMonth');
    const year = $(yearId || '#planYear');
    if (month) month.onclick = () => startPaidPlan(token, 'month').catch(showErr);
    if (year) year.onclick = () => startPaidPlan(token, 'year').catch(showErr);
  }
  function trialNote(money) {
    const until = money && money.renews_at ? String(money.renews_at).slice(0, 10) : '';
    if (!until) return tr('Choose a plan to keep your listing after the free trial ends.', 'निःशुल्क परीक्षण के बाद सूची बनाए रखने के लिए एक योजना चुनें।');
    return tr(
      'You\'re on the free trial until ' + until + '. Choose a plan to keep your listing after it ends.',
      'आप ' + until + ' तक निःशुल्क परीक्षण पर हैं। समाप्त होने के बाद सूची बनाए रखने के लिए एक योजना चुनें।'
    );
  }
  function paidPlanHtml(money) {
    const plans = planCards();
    return `<div class="card" id="paidPlans"><h3>${tr('Choose a plan', 'योजना चुनें')}</h3>
      <p class="sub">${esc(trialNote(money))}</p>
      <button type="button" class="btn block" id="paidMonth">${tr('Monthly', 'मासिक')} ${esc(plans.month)}</button>
      <button type="button" class="btn block" id="paidYear">${tr('Yearly', 'वार्षिक')} ${esc(plans.year)}</button>
      <p class="sub">${tr('A card is needed only for the paid plan. It starts when the free trial ends.', 'कार्ड केवल सशुल्क योजना के लिए चाहिए। यह निःशुल्क परीक्षण समाप्त होने पर शुरू होती है।')}</p></div>`;
  }
  function revealPaidPlans(money, token) {
    if (nativeShell() || $('#paidPlans')) return;
    const earn = $('#earnings');
    const html = paidPlanHtml(money);
    if (earn) earn.insertAdjacentHTML('beforebegin', html);
    else $('#portalBody').insertAdjacentHTML('beforeend', html);
    bindPaidButtons(token, '#paidMonth', '#paidYear');
  }
  const JOIN_PUBLIC_URL = 'https://drishti.ikshana-solutions.com/join';
  let signupPayload = null;
  function inviteCodeFromUrl() {
    try { return (new URLSearchParams(location.search).get('code') || '').trim(); }
    catch (e) { return ''; }
  }
  function paintInviteLink() {
    const link = document.getElementById('inviteJoinLink');
    if (!link) return;
    api('/api/connect/invite/config').then(cfg => {
      if (!cfg || !cfg.join_url || !link.isConnected) return;
      link.href = cfg.join_url;
      link.textContent = cfg.join_url;
    }).catch(() => {});
  }
  function inviteGateForm(prefill) {
    return `<form class="card" id="inviteGate"><h3>${tr('Invite only', 'केवल आमंत्रण')}</h3>
      <p class="sub">${tr('Drishti is invite only for astrologers right now. Contact info@ikshana-solutions.com.', 'दृष्टि में ज्योतिषी बनना अभी केवल आमंत्रण पर है। info@ikshana-solutions.com पर संपर्क करें।')}</p>
      <p class="sub">${tr('The join page is', 'पंजीकरण पेज है')} <a id="inviteJoinLink" href="${JOIN_PUBLIC_URL}">${JOIN_PUBLIC_URL}</a>.</p>
      <input class="input" id="gateEmail" type="email" autocomplete="username" aria-label="${tr('Email the invite was sent to', 'जिस ईमेल पर आमंत्रण भेजा गया')}" placeholder="${tr('Email the invite was sent to', 'जिस ईमेल पर आमंत्रण भेजा गया')}">
      <input class="input" id="gateCode" autocomplete="off" autocapitalize="characters" aria-label="${tr('Invite code', 'आमंत्रण कोड')}" placeholder="DRS-4821" value="${esc(prefill)}">
      <p class="sub">${tr('Type the code from your email. You do not have to open the link.', 'ईमेल का कोड लिखें। लिंक खोलना ज़रूरी नहीं।')}</p>
      <button class="btn block" type="submit">${tr('Continue', 'आगे बढ़ें')}</button>
      <button class="btn quiet" type="button" id="showLogin">${tr('I already have an account', 'मेरा खाता पहले से है')}</button></form>`;
  }
  function verifyFormHtml(email, already) {
    const line = already
      ? tr('We already sent a code to ' + email + '. Check that inbox, including spam.', 'हम ' + email + ' पर कोड भेज चुके हैं। इनबॉक्स और स्पैम देखें।')
      : tr('We sent a 6-digit code to ' + email + '. Enter it to finish your application.', email + ' पर 6 अंकों का कोड भेजा गया है। आवेदन पूरा करने के लिए उसे डालें।');
    return `<form class="card" id="verifyGate"><h3>${tr('Check your email', 'अपना ईमेल देखें')}</h3>
      <p class="sub">${esc(line)}</p>
      <input class="input" id="verifyCode" inputmode="numeric" autocomplete="one-time-code" maxlength="6" aria-label="${tr('6-digit code', '6 अंकों का कोड')}" placeholder="123456">
      <button class="btn block" type="submit">${tr('Confirm and apply', 'पुष्टि करें और आवेदन करें')}</button>
      <button class="btn quiet" type="button" id="verifyResend">${tr('Send a new code', 'नया कोड भेजें')}</button></form>`;
  }
  async function finishSignup(email, password) {
    const got = await api('/api/connect/astro/login', {email: email, password: password});
    rememberAstro(got);
    render();
  }
  function showVerifyStep(body, email, already) {
    body.innerHTML = verifyFormHtml(email, already);
    const form = $('#verifyGate');
    if (form) form.onsubmit = async e => {
      e.preventDefault();
      const digits = String($('#verifyCode').value || '').replace(/\D/g, '');
      if (digits.length !== 6) {
        showErr(new Error(tr('Enter the 6-digit code from your email.', 'ईमेल का 6 अंकों का कोड डालें।')));
        return;
      }
      try {
        const got = await api('/api/connect/apply', Object.assign({}, signupPayload, {verification_code: digits}));
        if (got && got.verification_required) { showVerifyStep(body, email, !!got.already_sent); return; }
        await finishSignup(signupPayload.email, signupPayload.password);
      } catch (err) { showErr(err); }
    };
    const resend = $('#verifyResend');
    if (resend) resend.onclick = async () => {
      try {
        const got = await api('/api/connect/apply', signupPayload);
        showVerifyStep(body, email, !!(got && got.already_sent));
      } catch (err) { showErr(err); }
    };
  }
  function showAstroRegister(body, unlocked) {
    body.innerHTML = registerForm();
    const emailBox = $('#regEmail');
    if (emailBox) { emailBox.value = unlocked.email; emailBox.readOnly = true; }
    if (unlocked.name && $('#regName') && !$('#regName').value) $('#regName').value = unlocked.name;
    const back = document.createElement('button');
    back.type = 'button';
    back.className = 'btn quiet';
    back.textContent = tr('Use a different invite', 'दूसरा आमंत्रण इस्तेमाल करें');
    back.onclick = () => showAstroSignup(body);
    const form = $('#astroRegister');
    if (form) form.appendChild(back);
    const agree = $('#regAgree');
    const regSubmit = $('#regSubmit');
    if (agree && regSubmit) agree.onchange = () => { regSubmit.disabled = !agree.checked; };
    $('#showLogin').onclick = () => { body.innerHTML = signInForm(); bindSignIn(); };
    form.onsubmit = async e => {
      e.preventDefault();
      if (!agree || !agree.checked) {
        showErr(new Error(tr('Agree to the Terms of Service and Privacy Policy to continue.', 'जारी रखने के लिए सेवा की शर्तें और गोपनीयता नीति मानें।')));
        return;
      }
      const dollars = parseFloat(String($('#regRate').value).replace(/[^0-9.]/g, ''));
      if (!isFinite(dollars) || dollars < 0.3 || dollars > 5) {
        showErr(new Error(tr('Enter a per-minute rate between $0.30 and $5.00, for example 1.50', 'प्रति मिनट दर $0.30 से $5.00 के बीच डालें, जैसे 1.50')));
        return;
      }
      const photo = await readPhoto($('#regPhoto'));
      signupPayload = {
        email: unlocked.email, password: $('#regPass').value, name: $('#regName').value,
        languages: $('#regLang').value.split(',').map(s => s.trim()).filter(Boolean),
        specialties: $('#regSpec').value.split(',').map(s => s.trim()).filter(Boolean),
        years: Number($('#regYears').value || 0), bio: $('#regBio').value, photo: photo,
        rate_cents: Math.round(dollars * 100), invite_code: unlocked.code,
      };
      try {
        const got = await api('/api/connect/apply', signupPayload);
        if (got && got.verification_required) { showVerifyStep(body, unlocked.email, !!got.already_sent); return; }
        await finishSignup(unlocked.email, signupPayload.password);
      } catch (err) { showErr(err); }
    };
  }
  function showAstroSignup(body) {
    body.innerHTML = inviteGateForm(inviteCodeFromUrl());
    paintInviteLink();
    const login = $('#showLogin');
    if (login) login.onclick = () => { body.innerHTML = signInForm(); bindSignIn(); };
    const form = $('#inviteGate');
    if (!form) return;
    form.onsubmit = async e => {
      e.preventDefault();
      const email = ($('#gateEmail').value || '').trim();
      const code = ($('#gateCode').value || '').trim();
      if (email.indexOf('@') < 1) {
        showErr(new Error(tr('Please enter a valid email.', 'कृपया सही ईमेल डालें।')));
        return;
      }
      if (!code) {
        showErr(new Error(tr('Enter your invite code.', 'अपना आमंत्रण कोड डालें।')));
        return;
      }
      try {
        const got = await api('/api/connect/invite/check', {email: email, code: code});
        showAstroRegister(body, {email: got.email || email, code: got.code || code, name: got.name || ''});
      } catch (err) { showErr(err); }
    };
  }
  function registerForm() {
    const p = planCards();
    return `<form class="card" id="astroRegister"><h3>${tr('Register as a live astrologer', 'लाइव ज्योतिषी बनें')}</h3>
      <input class="input" id="regName" aria-label="${tr('Name', 'नाम')}" placeholder="${tr('Name', 'नाम')}">
      <input class="input" id="regEmail" type="email" autocomplete="username" aria-label="${tr('Email', 'ईमेल')}" placeholder="${tr('Email', 'ईमेल')}">
      <input class="input" id="regPass" type="password" autocomplete="new-password" aria-label="${tr('Password', 'पासवर्ड')}" placeholder="${tr('Password', 'पासवर्ड')}">
      <input class="input" id="regLang" aria-label="${tr('Languages', 'भाषाएँ')}" placeholder="${tr('Languages', 'भाषाएँ')}">
      <input class="input" id="regSpec" aria-label="${tr('Specialities', 'विशेषज्ञता')}" placeholder="${tr('Specialities', 'विशेषज्ञता')}">
      <input class="input" id="regYears" inputmode="numeric" aria-label="${tr('Years of experience', 'अनुभव (वर्ष)')}" placeholder="${tr('Years of experience', 'अनुभव (वर्ष)')}">
      <textarea class="input" id="regBio" rows="3" aria-label="${tr('Bio', 'परिचय')}" placeholder="${tr('A short bio', 'छोटा परिचय')}"></textarea>
      <input class="input" id="regRate" inputmode="decimal" aria-label="${tr('Your rate per minute', 'आपका प्रति मिनट शुल्क')}" placeholder="${tr('Rate per minute, e.g. 1.00', 'प्रति मिनट शुल्क, जैसे 1.00')}">
      <p class="sub">${tr('Same rate for chat and call.', 'चैट और कॉल का एक ही शुल्क।')} $${(p.low / 100).toFixed(2)}–$${(p.high / 100).toFixed(2)}</p>
      <label class="sub">${tr('Photo', 'फ़ोटो')}<input id="regPhoto" type="file" accept="image/*"></label>
      <label class="agree"><input type="checkbox" id="regAgree"> <span>${tr('I agree to the', 'मैं मानता/मानती हूँ')} <a href="terms.html">${tr('Terms of Service', 'सेवा की शर्तें')}</a> ${tr('and', 'और')} <a href="privacy.html">${tr('Privacy Policy', 'गोपनीयता नीति')}</a>.</span></label>
      <button class="btn block" type="submit" id="regSubmit" disabled>${tr('Create account', 'खाता बनाएँ')}</button>
      <button class="btn quiet" type="button" id="showLogin">${tr('I already have an account', 'मेरा खाता पहले से है')}</button></form>`;
  }
  function signInForm() {
    return `<form class="card" id="astroLogin"><h3>${tr('Sign in', 'साइन इन')}</h3>
      <p class="sub">${tr('Sign in to answer live chats and calls.', 'लाइव चैट और कॉल का जवाब देने के लिए साइन इन करें।')}</p>
      <div class="field"><label class="lbl" for="astroEmail">${tr('Email', 'ईमेल')}</label>
        <input class="input" id="astroEmail" type="email" autocomplete="username" aria-label="${tr('Email', 'ईमेल')}" placeholder="${tr('you@example.com', 'you@example.com')}"></div>
      <div class="field"><label class="lbl" for="astroPass">${tr('Password', 'पासवर्ड')}</label>
        <input class="input" id="astroPass" type="password" autocomplete="current-password" aria-label="${tr('Password', 'पासवर्ड')}" placeholder="${tr('Password', 'पासवर्ड')}"></div>
      <button class="btn block" id="astroSignInBtn" type="submit">${tr('Sign in', 'साइन इन')}</button>
      <button class="btn quiet" type="button" id="forgotPass">${tr('Forgot password?', 'पासवर्ड भूल गए?')}</button>
      <p class="sub" id="forgotNote" hidden>${tr('Contact Drishti support to reset your password.', 'पासवर्ड रीसेट करने के लिए दृष्टि सहायता से संपर्क करें।')} <a href="mailto:ikshanasolution123@gmail.com">ikshanasolution123@gmail.com</a></p></form>`;
  }
  function bindSignIn() {
    // TODO: when SMTP_HOST, SMTP_USER, and SMTP_PASSWORD are set, email a one-time reset link instead of asking the astrologer to contact support.
    const form = $('#astroLogin');
    if (form) form.onsubmit = e => {
      e.preventDefault();
      withBusy($('#astroSignInBtn'), async () => {
        try {
          const got = await api('/api/connect/astro/login', {email: $('#astroEmail').value, password: $('#astroPass').value});
          rememberAstro(got);
          render();
        } catch (err) { showSignInErr(err); }
      });
    };
    const forgot = $('#forgotPass');
    if (forgot) forgot.onclick = () => { const note = $('#forgotNote'); if (note) note.hidden = false; };
  }
  // Where an astrologer starts the free trial or picks a plan. The listing plan is sold on the
  // website only (never inside the apps), on the standalone /join page.
  const JOIN_SIGNIN_URL = 'https://dristi-six.vercel.app/join?signin=1';
  function showInactiveAstro(body, me, money) {
    const status = String((me && me.status) || '');
    const plan = String((money && money.plan_status) || 'none');
    const days = planCards().days;
    let message = '';
    let action = '';
    if (status === 'approved') {
      if (plan === 'canceled') {
        message = `<b>${tr("You're approved.", 'आप स्वीकृत हैं।')}</b> ${tr('Your plan has ended. Choose a plan on the website to go online again.', 'आपकी योजना समाप्त हो गई है। फिर से ऑनलाइन होने के लिए वेबसाइट पर योजना चुनें।')}`;
        action = tr('Choose a plan on the website', 'वेबसाइट पर योजना चुनें');
      } else {
        message = `<b>${tr("You're approved!", 'आप स्वीकृत हैं!')}</b> ${tr('Start your free ' + days + '-day trial to go online. The trial starts on the website; no card is needed.', 'ऑनलाइन होने के लिए अपना निःशुल्क ' + days + ' दिन का परीक्षण शुरू करें। परीक्षण वेबसाइट पर शुरू होता है; कार्ड नहीं चाहिए।')}`;
        action = tr('Start free ' + days + '-day trial', 'निःशुल्क ' + days + ' दिन का परीक्षण शुरू करें');
      }
    } else if (status === 'pending') {
      message = tr('Your application is under review. We will email you when it is approved.', 'आपका आवेदन समीक्षा में है। स्वीकृत होने पर हम आपको ईमेल करेंगे।');
    } else if (status === 'suspended') {
      message = tr('Your account is paused. Contact', 'आपका खाता रोका गया है। संपर्क करें:') + ' <a href="mailto:info@ikshana-solutions.com">info@ikshana-solutions.com</a>.';
    } else {
      message = tr('This astrologer account is not active. Contact', 'यह ज्योतिषी खाता सक्रिय नहीं है। संपर्क करें:') + ' <a href="mailto:info@ikshana-solutions.com">info@ikshana-solutions.com</a>.';
    }
    const next = action ? `<a class="btn block" id="joinPlanLink" href="${JOIN_SIGNIN_URL}" target="_blank" rel="noopener noreferrer">${action}</a>
        <p class="sub">${tr('Opens in your browser. Sign in there with the same email and password.', 'आपके ब्राउज़र में खुलेगा। वहाँ उसी ईमेल और पासवर्ड से साइन इन करें।')}</p>
        <button type="button" class="btn quiet block" id="recheckPlan">${tr("I've started it. Check again", 'मैंने शुरू कर दिया। फिर जाँचें')}</button>` : '';
    body.innerHTML = `<h2>${tr('Account', 'खाता')}</h2>
      <div class="card" id="inactiveNote"><p>${message}</p>${next}</div>
      <div class="card"><h3>${tr('Account', 'खाता')}</h3>
        <p class="sub">${tr('You can review the Terms of Service and Privacy Policy, or delete this account.', 'आप सेवा की शर्तें और गोपनीयता नीति देख सकते हैं, या यह खाता हटा सकते हैं।')}</p>
        <p class="legal"><a href="terms.html">${tr('Terms of Service', 'सेवा की शर्तें')}</a> · <a href="privacy.html">${tr('Privacy Policy', 'गोपनीयता नीति')}</a></p>
        <button type="button" class="btn quiet" id="astroSignOut" style="margin-bottom:8px">${tr('Sign out', 'साइन आउट')}</button>
        <button type="button" class="danger" id="deleteAstro">${tr('Delete astrologer account', 'ज्योतिषी खाता हटाएँ')}</button></div>
      <button type="button" class="btn quiet astro-switch" id="switchUserInactive">${tr('Switch to User mode', 'उपयोगकर्ता मोड पर जाएँ')}</button>`;
    const leave = $('#switchUserInactive');
    if (leave) leave.onclick = switchToUser;
    const signOut = $('#astroSignOut');
    if (signOut) signOut.onclick = signOutAstro;
    const remove = $('#deleteAstro');
    if (remove) remove.onclick = () => openAstroDelete(getAstroToken());
    const again = $('#recheckPlan');
    if (again) again.onclick = () => render();
  }
  function seekerLabel(session) {
    return (session && session.seeker_name) || tr('Seeker', 'साधक');
  }
  function chartLine(chart) {
    if (!chart || typeof chart !== 'object') return '';
    const place = chart.place && typeof chart.place === 'object' ? (chart.place.name || '') : (chart.place || '');
    return [chart.date || '', chart.time || '', place].filter(Boolean).join(' · ');
  }
  function paintOnline(desk) {
    const box = $('#astroOnline');
    const label = $('#onlineLabel');
    if (!box) return;
    if (desk && desk.in_session) {
      box.checked = false;
      box.disabled = true;
      if (label) label.textContent = tr('In a session', 'सत्र में');
    } else {
      box.disabled = false;
      box.checked = !!(desk && desk.online);
      if (label) label.textContent = document.body.classList.contains('astro-mode') ? tr('Available', 'उपलब्ध') : tr('Online', 'ऑनलाइन');
    }
  }
  function showAstroSummary(view) {
    stopPortalPoll();
    const body = $('#portalBody');
    if (!body) { render(); return; }
    const elapsed = view.elapsed_seconds || 0;
    const clock = String(Math.floor(elapsed / 60)).padStart(2, '0') + ':' + String(elapsed % 60).padStart(2, '0');
    body.innerHTML = `<div class="card astro-summary"><h3>${tr('Session ended', 'सत्र समाप्त')}</h3>
      <p>${tr('Duration', 'अवधि')} ${clock}</p>
      <p>${tr('Gross', 'कुल')} ${esc(view.cost_label || '$0.00')}</p>
      <p>${tr('Drishti fee', 'दृष्टि शुल्क')} ${esc(view.fee_label || '$0.00')}</p>
      <p><b>${tr('Net', 'शुद्ध')} ${esc(view.net_label || '$0.00')}</b></p>
      <button type="button" class="btn block" id="astroDone">${tr('Back to dashboard', 'डैशबोर्ड पर वापस')}</button></div>`;
    const done = $('#astroDone');
    if (done) done.onclick = () => render();
  }
  async function sendAstro(token) {
    await postChat('astrologer', token, '');
  }
  async function finishAstro(token) {
    if (!live) { render(); return; }
    const id = live.id;
    stop();
    const view = await api('/api/connect/sessions/' + id + '/end', {device: ''}, token);
    showAstroSummary(view);
  }
  function hasChartDetails(chart) {
    return !!(chart && typeof chart === 'object' && chart.date && chart.place && typeof chart.place === 'object' && chart.place.lat != null && chart.place.lon != null && chart.place.tz);
  }
  async function openClientKundli(session) {
    if (!hasChartDetails(session && session.chart)) {
      showErr(new Error(tr('Birth details are incomplete for this client.', 'इस ग्राहक का जन्म विवरण अधूरा है।')));
      return;
    }
    let overlay = document.getElementById('kundliOverlay');
    if (!overlay) {
      overlay = document.createElement('div');
      overlay.id = 'kundliOverlay';
      overlay.className = 'kundli-overlay';
      document.body.appendChild(overlay);
    }
    const who = seekerLabel(session);
    const born = chartLine(session.chart);
    overlay.hidden = false;
    overlay.innerHTML = `<div class="kundli-drawer" role="dialog" aria-modal="true" aria-label="${esc(who)} ${tr('Kundli', 'कुंडली')}">
      <div class="kundli-drawer-head">
        <div class="grow"><b>${esc(who)} · ${tr('Kundli', 'कुंडली')}</b><div class="small muted">${esc(born)}</div></div>
        <button type="button" class="iconbtn" id="kundliClose" aria-label="${tr('Close', 'बंद करें')}">${typeof I !== 'undefined' && I.x ? I.x() : '×'}</button>
      </div>
      <div class="kundli-drawer-body" id="kundliDrawerBody">${skelBlock(240)}${skelBlock(80)}</div>
    </div>`;
    if (overlay._onEsc) document.removeEventListener('keydown', overlay._onEsc);
    const closeOverlay = () => {
      overlay.hidden = true;
      if (overlay._onEsc) {
        document.removeEventListener('keydown', overlay._onEsc);
        overlay._onEsc = null;
      }
    };
    const onEsc = e => {
      if (e.key === 'Escape' && !overlay.hidden) {
        e.preventDefault();
        closeOverlay();
      }
    };
    overlay._onEsc = onEsc;
    document.addEventListener('keydown', onEsc);
    overlay.onclick = e => { if (e.target === overlay) closeOverlay(); };
    const closeBtn = $('#kundliClose', overlay);
    if (closeBtn) closeBtn.onclick = closeOverlay;
    let c = live && live.kundliCache;
    if (!c) {
      try {
        c = await api('/api/chart', session.chart);
        if (live) live.kundliCache = c;
      } catch (err) {
        const body = $('#kundliDrawerBody', overlay);
        if (body) body.innerHTML = `<p>${esc(err && err.message || tr('Could not load chart.', 'कुंडली लोड नहीं हो सकी।'))}</p>`;
        return;
      }
    }
    const drawerBody = $('#kundliDrawerBody', overlay);
    if (!drawerBody) return;
    let div = 'd1';
    let style = (typeof S !== 'undefined' && S.style) ? S.style : 'north';
    let panel = 'planets';
    const panels = {
      planets: [tr('Planets', 'ग्रह'), () => typeof planetsHtml === 'function' ? planetsHtml(c) : ''],
      houses: [tr('Houses', 'भाव'), () => typeof housesHtml === 'function' ? housesHtml(c) : ''],
      periods: [tr('Periods', 'दशा'), () => typeof periodsHtml === 'function' ? periodsHtml(c) : ''],
      yogas: [tr('Yogas', 'योग'), () => typeof yogasHtml === 'function' ? yogasHtml(c) : ''],
      doshas: [tr('Doshas', 'दोष'), () => typeof doshasHtml === 'function' ? doshasHtml(c) : ''],
      today: [tr('Today', 'आज'), () => typeof transitsHtml === 'function' ? transitsHtml(c) : ''],
    };
    const paintDrawer = () => {
      drawerBody.innerHTML = `
        <div class="spread" style="margin-bottom:8px">
          <div class="seg" id="kdDiv" role="group"><button type="button" data-v="d1" aria-pressed="${div === 'd1'}">D1</button><button type="button" data-v="d9" aria-pressed="${div === 'd9'}">D9</button></div>
          <div class="seg" id="kdSty" role="group"><button type="button" data-v="north" aria-pressed="${style === 'north'}">${tr('North', 'उत्तर')}</button><button type="button" data-v="south" aria-pressed="${style === 'south'}">${tr('South', 'दक्षिण')}</button></div>
        </div>
        <div class="chartwrap" id="kdSvg">${typeof chartSVG === 'function' ? chartSVG(c, div, style) : ''}</div>
        <div class="chips" id="kdTabs" style="margin:12px 0">${Object.entries(panels).map(([k, [lbl]]) => `<button type="button" class="chip" data-p="${k}" aria-pressed="${panel === k}">${lbl}</button>`).join('')}</div>
        <div id="kdPanel">${panels[panel][1]()}</div>`;
      drawerBody.querySelectorAll('#kdDiv button').forEach(b => b.onclick = () => { div = b.dataset.v; paintDrawer(); });
      drawerBody.querySelectorAll('#kdSty button').forEach(b => b.onclick = () => { style = b.dataset.v; paintDrawer(); });
      drawerBody.querySelectorAll('#kdTabs button').forEach(b => b.onclick = () => { panel = b.dataset.p; paintDrawer(); });
    };
    paintDrawer();
  }
  function openAstroSession(session, token) {
    let dock = document.getElementById('astroCallDock');
    if (live && live.role === 'astrologer' && live.id === session.id && dock && $('#connectLog', dock)) {
      live.session = session;
      live.token = token;
      dock.hidden = false;
      astroCallMinimized = false;
      updateReturnBar(false);
      syncClock();
      paintMeter(session);
      showMessages([]);
      return;
    }
    stopPortalPoll();
    watch(session, 'astrologer', token);
    const who = seekerLabel(session);
    const asked = (session.question || '').trim() || tr('No question yet', 'अभी कोई प्रश्न नहीं');
    const born = chartLine(session.chart);
    const canChart = hasChartDetails(session.chart);
    const call = session.mode === 'call';
    dock = document.getElementById('astroCallDock');
    if (!dock) {
      dock = document.createElement('div');
      dock.id = 'astroCallDock';
      dock.className = 'astro-call-dock';
      document.body.appendChild(dock);
    }
    dock.hidden = false;
    astroCallMinimized = false;
    updateReturnBar(false);
    dock.innerHTML = `<div class="astro-call-in"><div class="astro-session" id="astroSession">
      <div class="connect-head">
        <div class="connect-av" aria-hidden="true">${esc(who.slice(0, 1) || '?')}</div>
        <div class="grow"><b>${esc(who)}</b> <span class="tag">${tr('In a session', 'सत्र में')}</span>
          <span class="connect-meter"><span id="connectClock">00:00</span> · ${tr('Gross', 'कुल')} <span id="connectCost">${esc(session.cost_label || '$0.00')}</span> · ${tr('Fee', 'शुल्क')} <span id="connectFee">${esc(session.fee_label || '$0.00')}</span> · ${tr('Net', 'शुद्ध')} <span id="connectNet">${esc(session.net_label || '$0.00')}</span></span>
        </div>
        <button type="button" class="btn quiet" id="astroMinimize" style="min-height:36px;padding:6px 10px;font-size:13px">${tr('Tabs', 'टैब')}</button>
      </div>
      <p>${esc(asked)}</p>
      ${born ? `<p class="sub">${esc(born)}</p>` : ''}
      ${canChart ? `<button type="button" class="btn quiet kundli-btn" id="astroViewKundli">${typeof I !== 'undefined' && I.chart ? I.chart(18) : ''} ${tr('View Kundli', 'कुंडली देखें')}</button>` : ''}
      ${call ? `<p class="sub" id="connectVoice"></p>${keepOpenNote()}<div class="call-controls"><button type="button" class="btn quiet" id="connectMute" aria-pressed="false">${tr('Mute', 'म्यूट')}</button><button type="button" class="btn" id="connectEnd">${tr('End session', 'सत्र समाप्त')}</button></div>` : `<button type="button" class="btn" id="connectEnd">${tr('End session', 'सत्र समाप्त')}</button>`}
      <div class="connect-log" id="connectLog"></div>
      <form id="connectForm" class="ask-bar"><textarea id="connectInput" rows="1" maxlength="2000" aria-label="${tr('Message', 'संदेश')}"></textarea><button type="submit" class="btn" id="connectSend">${tr('Send', 'भेजें')}</button></form>
      <div class="admin-acts">
        <button type="button" class="btn quiet" id="connectReport">${tr('Report', 'रिपोर्ट')}</button>
        <button type="button" class="btn quiet" id="connectBlock">${tr('Block', 'ब्लॉक')}</button>
      </div>
    </div></div>`;
    paintClock();
    paintMeter(session);
    if (call) {
      setVoiceNote(tr('Waiting for the call to start.', 'कॉल शुरू होने की प्रतीक्षा।'));
      if (session.status === 'active') joinVoice();
      bindMute($('#connectMute', dock));
    }
    const minBtn = $('#astroMinimize', dock);
    if (minBtn) minBtn.onclick = minimizeAstroCall;
    const kundliBtn = $('#astroViewKundli', dock);
    if (kundliBtn) kundliBtn.onclick = () => withBusy(kundliBtn, () => openClientKundli(live && live.session || session));
    const end = $('#connectEnd', dock);
    if (end) end.onclick = () => withBusy(end, () => finishAstro(token).catch(showErr));
    const form = $('#connectForm', dock);
    if (form) form.onsubmit = e => { e.preventDefault(); sendAstro(token).catch(showErr); };
    const reportBtn = $('#connectReport', dock);
    if (reportBtn) reportBtn.onclick = () => openReport(session, token);
    const blockBtn = $('#connectBlock', dock);
    if (blockBtn) blockBtn.onclick = () => api('/api/connect/block', {device: session.device, astrologer_id: session.astrologer_id}, token).then(() => {
      if (window.toast) toast(tr('Seeker blocked', 'साधक ब्लॉक हो गए'));
      finishAstro(token).catch(showErr);
    }).catch(showErr);
    showMessages([]);
  }
  function stopPortalPoll() {
    if (portalPoll) clearInterval(portalPoll);
    portalPoll = 0;
  }
  function chime() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      const ctx = new Ctx();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(660, ctx.currentTime);
      osc.frequency.exponentialRampToValueAtTime(880, ctx.currentTime + 0.18);
      gain.gain.setValueAtTime(0.0001, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.06, ctx.currentTime + 0.03);
      gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.45);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.48);
      osc.onended = () => { try { ctx.close(); } catch (e) { /* already closed */ } };
    } catch (e) { /* autoplay can block the chime */ }
    if (navigator.vibrate) { try { navigator.vibrate([120, 60, 120]); } catch (e) { /* no vibrator */ } }
  }
  function flashTitle() {
    if (titleFlash) clearInterval(titleFlash);
    const original = document.title;
    let on = false;
    let n = 0;
    titleFlash = setInterval(() => {
      on = !on;
      document.title = on ? tr('New request', 'नया अनुरोध') : original;
      if (++n >= 8) { clearInterval(titleFlash); titleFlash = 0; document.title = original; }
    }, 700);
  }
  function noteIncoming(sessions) {
    let fresh = false;
    (sessions || []).forEach(s => {
      if (!s || s.status !== 'ringing' || seenIncoming[s.id]) return;
      seenIncoming[s.id] = true;
      fresh = true;
    });
    if (!fresh) return;
    chime();
    flashTitle();
  }
  function paintIncoming(sessions, token) {
    const host = document.getElementById('incoming');
    if (!host) return;
    noteIncoming(sessions);
    const waiting = (sessions || []).filter(s => s && s.status === 'ringing');
    const key = waiting.map(s => s.id).join(',');
    if (host.dataset.key === key) return;
    host.dataset.key = key;
    host.innerHTML = waiting.map(s => {
      const who = s.seeker_name || tr('Seeker', 'साधक');
      const asked = (s.question || '').trim();
      const question = asked ? (asked.length > 80 ? asked.slice(0, 77) + '…' : asked) : tr('No question yet', 'अभी कोई प्रश्न नहीं');
      const mode = s.mode === 'call' ? tr('Call', 'कॉल') : tr('Chat', 'चैट');
      return `<div class="card incoming-banner"><b>${tr('New request', 'नया अनुरोध')}</b><p>${esc(mode)} · ${esc(who)} · ${esc(s.rate_label || '')}</p><p>${esc(question)}</p><button type="button" class="btn" data-accept="${esc(s.id)}">${tr('Accept', 'स्वीकार')}</button></div>`;
    }).join('')
      || `<p class="sub">${tr('No waiting chat or call.', 'कोई प्रतीक्षारत चैट या कॉल नहीं।')}</p>`;
    if (waiting.some(s => s.mode === 'call')) preloadLiveKit();
    host.querySelectorAll('[data-accept]').forEach(b => b.onclick = () => withBusy(b, () => {
      const item = waiting.find(s => s.id === b.dataset.accept);
      const isCall = !!(item && item.mode === 'call');
      if (isCall) primeCallAudio();
      // A call is accepted only once the microphone works, because the clock starts at Accept.
      const ready = isCall ? requireMic().catch(err => {
        throw Object.assign(new Error(tr('Microphone blocked. Allow it in settings, then tap Accept again.',
          'माइक्रोफ़ोन ब्लॉक है। सेटिंग्स में अनुमति दें, फिर स्वीकार पर फिर टैप करें।')), {code: err && err.code});
      }) : Promise.resolve();
      return ready.then(() => api('/api/connect/sessions/' + b.dataset.accept + '/accept', {}, token))
        .then(view => openAstroSession(view, token)).catch(showErr);
    }));
  }
  function watchIncoming(token) {
    stopPortalPoll();
    portalPoll = setInterval(() => {
      if (location.hash !== '#astro') { stopPortalPoll(); return; }
      api('/api/connect/astro/live', null, token).then(desk => {
        if (desk.session && desk.session.status === 'active') { openAstroSession(desk.session, token); return; }
        paintOnline(desk);
        paintIncoming(desk.ringing || [], token);
      }).catch(() => {});
    }, 5000);
  }
  function choosePayoutMethod(method, token) {
    if (method === 'razorpay') return Promise.resolve();
    if (method !== 'stripe') {
      showErr(new Error(tr('That payout method is not available yet.', 'यह भुगतान तरीका अभी उपलब्ध नहीं।')));
      return Promise.resolve();
    }
    sessionStorage.setItem('dr-astro-return', 'earn');
    return api('/api/connect/astro/stripe', {}, token).then(d => { if (d.url) location.href = d.url; });
  }
  function openPayoutChooser() {
    sessionStorage.setItem('dr-astro-tab', 'choose');
    if (typeof render === 'function') render();
  }
  function switchToAstro(tab) {
    stopUserPoll();
    sessionStorage.setItem('dr-astro-tab', tab || 'dash');
    store.set('app-mode', 'astro');
    const ping = document.getElementById('astroPing');
    if (ping) ping.remove();
    if (location.hash !== '#astro') location.hash = '#astro';
    else if (typeof render === 'function') render();
  }
  function switchToUser() {
    if (live && live.role === 'astrologer') {
      if (!window.confirm(tr('You are in a live session. Switching to User mode will disconnect the call. Continue?', 'आप लाइव सत्र में हैं। उपयोगकर्ता मोड पर जाने से कॉल कट जाएगी। आगे बढ़ें?'))) return;
      stop();
    }
    store.set('app-mode', 'user');
    document.body.classList.remove('astro-mode');
    if (location.hash) location.hash = '';
    else if (typeof render === 'function') render();
  }
  function signOutAstro() {
    if (live && live.role === 'astrologer') {
      if (!window.confirm(tr('You are in a live session. Signing out will disconnect the call. Continue?', 'आप लाइव सत्र में हैं। साइन आउट करने से कॉल कट जाएगी। आगे बढ़ें?'))) return;
      stop();
    }
    stopPortalPoll();
    stopUserPoll();
    clearAstroAuth();
    store.set('app-mode', 'user');
    document.body.classList.remove('astro-mode');
    if (typeof render === 'function') render();
  }
  function payoutMonday(iso) {
    const day = String(iso || '').slice(0, 10);
    const parts = day.split('-').map(Number);
    if (parts.length < 3 || parts.some(n => !n)) return '';
    const date = new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]));
    if (isNaN(date.getTime())) return '';
    const weekday = date.getUTCDay();
    const add = weekday === 1 ? 0 : (8 - weekday) % 7;
    date.setUTCDate(date.getUTCDate() + add);
    const months = (typeof S !== 'undefined' && S.lang === 'hi')
      ? ['जनवरी', 'फ़रवरी', 'मार्च', 'अप्रैल', 'मई', 'जून', 'जुलाई', 'अगस्त', 'सितंबर', 'अक्टूबर', 'नवंबर', 'दिसंबर']
      : ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    const name = (typeof S !== 'undefined' && S.lang === 'hi') ? 'सोमवार' : 'Monday';
    const month = months[date.getUTCMonth()];
    const num = date.getUTCDate();
    return (typeof S !== 'undefined' && S.lang === 'hi') ? (name + ', ' + num + ' ' + month) : (name + ', ' + month + ' ' + num);
  }
  function todayNet(sessions) {
    const now = new Date();
    const cents = (sessions || []).reduce((sum, s) => {
      const d = new Date(s.ended_at || '');
      if (isNaN(d.getTime())) return sum;
      if (d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate()) return sum + (Number(s.astro_cents) || 0);
      return sum;
    }, 0);
    return '$' + (cents / 100).toFixed(2);
  }
  function payoutSetupHtml(money) {
    const privacy = `<p class="sub" id="payoutPrivacy">${tr('Bank and ID details go to Stripe. For PayPal, Drishti only keeps your PayPal email.', 'बैंक और पहचान के विवरण Stripe को जाते हैं। PayPal के लिए दृष्टि केवल आपका PayPal ईमेल रखती है।')}</p>`;
    if (money.payout_method === 'paypal' && money.payouts_ready) {
      return `<p>${tr('Payouts to: PayPal', 'भुगतान: PayPal')} · ${esc(money.payout_mask || '')}</p>
        <button type="button" class="btn quiet" id="payoutChange">${tr('Change', 'बदलें')}</button>${privacy}`;
    }
    const label = money.payouts_ready
      ? tr('Payouts to Stripe', 'भुगतान Stripe पर')
      : (money.payout_method === 'stripe' && money.has_payout_account ? tr('Finish payout setup', 'भुगतान सेटअप पूरा करें') : tr('Set up payouts', 'भुगतान सेट करें'));
    const quiet = money.payouts_ready ? ' quiet' : '';
    return `<button type="button" class="btn${quiet}" id="astroStripe" data-payout-method="stripe">${label}</button>${privacy}`;
  }
  function mountHours(me, token) {
    const spot = $('#hoursMount');
    if (!spot || !window.DrishtiHoursEditor) return;
    DrishtiHoursEditor.mount(spot, me.hours, {
      tr: tr, label: me.hours_label, labelHi: me.hours_label_hi,
      save: hours => api('/api/connect/astro/hours', hours, token).then(view => {
        me.hours = view.hours;
        me.hours_label = view.hours_label;
        me.hours_label_hi = view.hours_label_hi;
        return view;
      }),
      onError: showErr,
    });
  }
  function localIsoDate(tz) {
    try {
      return new Intl.DateTimeFormat('en-CA', {timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit'}).format(new Date());
    } catch {
      return new Date().toISOString().slice(0, 10);
    }
  }
  function fmtLocalStamp(iso) {
    if (!iso) return '';
    try {
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return String(iso).slice(0, 16).replace('T', ' ');
      return d.toLocaleString(typeof loc === 'function' ? loc() : undefined, {dateStyle: 'medium', timeStyle: 'short'});
    } catch {
      return String(iso).slice(0, 16).replace('T', ' ');
    }
  }
  function loadAstroTodayCard(host) {
    if (!host) return;
    const lang = (typeof S !== 'undefined' && S.lang === 'hi') ? 'hi' : 'en';
    const p = (typeof activeProfile === 'function' && activeProfile()) || null;
    const place = (p && p.place && p.place.lat != null) ? p.place : {name: 'New Delhi, India', lat: 28.6139, lon: 77.2090, tz: 'Asia/Kolkata'};
    const todayIso = localIsoDate(place.tz);
    const cacheKey = todayIso + '|' + lang + '|' + place.lat + '|' + place.lon;
    const renderToday = (g, h) => {
      if (!host.isConnected) return;
      const pan = typeof panchangHtml === 'function'
        ? panchangHtml(g, {place: place})
        : `<p>${esc(g.tithi && g.tithi[lang] || '')} · ${esc(g.nakshatra && g.nakshatra[lang] || '')}</p>`;
      const trMap = (h && h.transits) || {};
      const order = ['Sun', 'Moon', 'Mars', 'Mercury', 'Jupiter', 'Venus', 'Saturn', 'Rahu', 'Ketu'];
      const pills = order.filter(k => trMap[k]).map(k => {
        const v = trMap[k];
        const pLbl = typeof plName === 'function' ? plName(k) : k;
        const sLbl = typeof signName === 'function' ? signName(v.sign) : v.sign;
        const ret = v.retrograde && k !== 'Rahu' && k !== 'Ketu' ? ' ℞' : '';
        return `<div class="transit-pill"><b>${esc(pLbl)}${ret}</b><span>${esc(sLbl)}</span></div>`;
      }).join('');
      host.innerHTML = `<h3>${tr("Today's Panchang & transits", 'आज का पंचांग और गोचर')}</h3>
        ${pan}
        ${pills ? `<h4 style="margin:12px 0 4px;font-size:14px">${tr("Today's planetary transits", 'आज के ग्रह गोचर')}</h4><div class="transit-grid">${pills}</div>` : ''}`;
    };
    if (astroTodayCache && astroTodayCache.key === cacheKey) {
      renderToday(astroTodayCache.g, astroTodayCache.h);
      return;
    }
    host.innerHTML = `<h3>${tr("Today's Panchang & transits", 'आज का पंचांग और गोचर')}</h3>${skelBlock(76)}`;
    Promise.all([
      api(`/api/panchang?lat=${encodeURIComponent(place.lat)}&lon=${encodeURIComponent(place.lon)}&tz=${encodeURIComponent(place.tz)}`),
      api(`/api/horoscope?sign=Aries&lang=${encodeURIComponent(lang)}&date=${encodeURIComponent(todayIso)}`).catch(() => ({})),
    ]).then(([g, h]) => {
      astroTodayCache = {key: cacheKey, g: g, h: h};
      renderToday(g, h);
    }).catch(() => {
      if (host.isConnected) host.innerHTML = `<h3>${tr("Today's Panchang & transits", 'आज का पंचांग और गोचर')}</h3><p class="sub">${tr('Could not load today’s panchang right now.', 'आज का पंचांग अभी लोड नहीं हो सका।')}</p>`;
    });
  }
  function renderAstroMode(desk, money, me, token) {
    preloadLiveKit();
    if (sessionStorage.getItem('dr-astro-return') === 'earn') {
      sessionStorage.setItem('dr-astro-tab', 'earn');
      sessionStorage.removeItem('dr-astro-return');
    }
    const tab = sessionStorage.getItem('dr-astro-tab') || 'dash';
    stopUserPoll();
    store.set('app-mode', 'astro');
    document.body.classList.add('astro-mode');
    document.body.classList.remove('app-fit');
    const root = document.getElementById('root');
    const ic = typeof I !== 'undefined' ? I : {};
    const tabs = [
      ['dash', ic.home ? ic.home() : '', tr('Dashboard', 'डैशबोर्ड')],
      ['sessions', ic.ask ? ic.ask() : '', tr('Sessions', 'सत्र')],
      ['earn', ic.coins ? ic.coins(24) : '', tr('Earnings', 'कमाई')],
      ['settings', ic.gear ? ic.gear() : '', tr('Settings', 'सेटिंग')],
    ];
    root.innerHTML = `<div class="astro-app" id="astroApp">
      <header class="top"><span class="tag astro-badge">${tr('Astrologer mode', 'ज्योतिषी मोड')}</span><b>${esc(me.name || '')}</b></header>
      <div id="portalBody"></div>
      <button type="button" class="btn quiet astro-switch" id="switchUser">${tr('Switch to User mode', 'उपयोगकर्ता मोड पर जाएँ')}</button>
      <nav class="bottom astro-nav" aria-label="${tr('Astrologer', 'ज्योतिषी')}"><div class="in">${tabs.map(([k, ico, label]) => `<button type="button" data-tab="${k}" ${k === tab ? 'aria-current="page"' : ''}><span class="ico">${ico}</span>${label}</button>`).join('')}</div></nav>
    </div>`;
    const main = $('#portalBody');
    const plans = planCards();
    const nextWhen = money.next_payout_at ? payoutMonday(money.next_payout_at) : tr('Not scheduled', 'अभी निर्धारित नहीं');
    if (tab === 'choose') {
      main.innerHTML = `<h2>${tr('How do you want to get paid?', 'भुगतान कैसे चाहिए?')}</h2>
        <button type="button" class="pay-choice recommended" id="pickPayPal"><span class="tag rec">${tr('Recommended', 'सुझाव')}</span><b>PayPal</b><span>${tr('India & worldwide. Just your PayPal email. No ID needed.', 'भारत और दुनिया भर। केवल PayPal ईमेल। पहचान पत्र नहीं।')}</span></button>
        <button type="button" class="pay-choice" id="pickStripe" data-payout-method="stripe"><b>${tr('Bank deposit', 'बैंक जमा')}</b><span>${tr('US bank accounts only. Set up securely with Stripe.', 'केवल अमेरिकी बैंक खाते। Stripe से सुरक्षित सेटअप।')}</span></button>
        <button type="button" class="pay-choice" id="pickRazorpay" disabled><span class="tag">${tr('Coming soon', 'जल्द आ रहा है')}</span><b>Razorpay</b><span>${tr('India bank & UPI', 'भारत बैंक और UPI')}</span></button>
        <p class="sub">${tr('Payouts every Monday. Bank and ID details go to Stripe; for PayPal we only keep your PayPal email.', 'भुगतान हर सोमवार। बैंक और पहचान के विवरण Stripe को जाते हैं; PayPal के लिए हम केवल आपका PayPal ईमेल रखते हैं।')}</p>
        <button type="button" class="btn quiet" id="payoutBack">${tr('Back', 'वापस')}</button>`;
      $('#pickPayPal').onclick = () => { sessionStorage.setItem('dr-astro-tab', 'paypal'); renderAstroMode(desk, money, me, token); };
      $('#pickStripe').onclick = () => choosePayoutMethod('stripe', token).catch(showErr);
      $('#payoutBack').onclick = () => { sessionStorage.setItem('dr-astro-tab', 'earn'); renderAstroMode(desk, money, me, token); };
    } else if (tab === 'paypal') {
      main.innerHTML = `<h2>PayPal</h2><form class="card" id="paypalForm">
        <div class="field"><label class="lbl" for="paypalEmail">${tr('PayPal email', 'PayPal ईमेल')}</label>
          <input class="input" id="paypalEmail" type="email" autocomplete="email" aria-label="${tr('PayPal email', 'PayPal ईमेल')}" placeholder="${tr('PayPal email', 'PayPal ईमेल')}"></div>
        <div class="field"><label class="lbl" for="paypalConfirm">${tr('Confirm PayPal email', 'PayPal ईमेल की पुष्टि')}</label>
          <input class="input" id="paypalConfirm" type="email" autocomplete="email" aria-label="${tr('Confirm PayPal email', 'PayPal ईमेल की पुष्टि')}" placeholder="${tr('Confirm PayPal email', 'PayPal ईमेल की पुष्टि')}"></div>
        <p class="sub">${tr('Payouts are sent in USD. PayPal may charge a conversion fee.', 'भुगतान USD में भेजे जाते हैं। PayPal रूपांतरण शुल्क ले सकता है।')}</p>
        <button class="btn block" id="paypalSaveBtn" type="submit">${tr('Save PayPal', 'PayPal सहेजें')}</button></form>
        <button type="button" class="btn quiet" id="payoutBack">${tr('Back', 'वापस')}</button>`;
      $('#paypalForm').onsubmit = e => {
        e.preventDefault();
        const email = ($('#paypalEmail').value || '').trim();
        const confirm = ($('#paypalConfirm').value || '').trim();
        if (!email || email !== confirm) {
          showErr(new Error(tr('Enter the same PayPal email twice.', 'वही PayPal ईमेल दो बार लिखें।')));
          return;
        }
        withBusy($('#paypalSaveBtn'), () => api('/api/connect/astro/payout', {method: 'paypal', paypal_email: email, confirm_email: confirm}, token).then(() => {
          if (window.toast) toast(tr('PayPal saved', 'PayPal सहेजा गया'));
          sessionStorage.setItem('dr-astro-tab', 'earn');
          render();
        }).catch(showErr));
      };
      $('#payoutBack').onclick = () => { sessionStorage.setItem('dr-astro-tab', 'choose'); renderAstroMode(desk, money, me, token); };
    } else if (tab === 'sessions') {
      const liveCard = desk.session && desk.session.status === 'active' ? `<div class="card"><b>${tr('Active', 'चल रहा')}</b><p>${esc(desk.session.mode || '')} · ${esc(desk.session.seeker_name || tr('Seeker', 'साधक'))}</p><button type="button" class="btn" id="openLive">${tr('Open session', 'सत्र खोलें')}</button></div>` : '';
      const past = (money.sessions || []).map(s => {
        const gross = ((Number(s.gross_cents != null ? s.gross_cents : s.billed_cents) || 0) / 100).toFixed(2);
        const fee = ((Number(s.platform_cents) || 0) / 100).toFixed(2);
        const net = ((Number(s.astro_cents) || 0) / 100).toFixed(2);
        const modeLbl = s.mode === 'call' ? tr('Call', 'कॉल') : tr('Chat', 'चैट');
        return `<div class="card"><div class="spread"><b>${esc(modeLbl)}</b><span class="tag">${esc(s.paid ? tr('Paid', 'भुगतान') : tr('Unpaid', 'बाकी'))}</span></div>
          <p class="small muted">${esc(fmtLocalStamp(s.ended_at))}</p>
          <p class="session-breakdown">${tr('Gross', 'कुल')} $${gross} · ${tr('Drishti fee', 'दृष्टि शुल्क')} $${fee} · <b>${tr('Net', 'शुद्ध')} $${net}</b></p></div>`;
      }).join('')
        || `<p class="sub">${tr('No past sessions yet.', 'अभी कोई पुराना सत्र नहीं।')}</p>`;
      main.innerHTML = `<h2>${tr('Sessions', 'सत्र')}</h2>${liveCard}${past}`;
      const open = $('#openLive');
      if (open) open.onclick = () => openAstroSession(desk.session, token);
    } else if (tab === 'earn') {
      main.innerHTML = `<h2>${tr('Earnings', 'कमाई')}</h2>
        <div class="card" id="earnings"><h3>${tr('Lifetime summary', 'कुल सारांश')}</h3>
          <p>${tr('Gross', 'कुल')} ${esc(money.gross_label || '$0.00')}</p>
          <p>${tr('Drishti fee (5%)', 'दृष्टि शुल्क (5%)')} ${esc(money.fee_label || '$0.00')}</p>
          <p><b>${tr('Net earned', 'शुद्ध कमाई')} ${esc(money.net_label || '$0.00')}</b></p></div>
        <div class="card"><h3>${tr('Upcoming payout', 'आगामी भुगतान')}</h3>
          <p>${tr('Unpaid balance', 'बाकी राशि')} <b>${esc(money.unpaid_label || money.net_label || '$0.00')}</b></p>
          <p>${tr('Next payout', 'अगला भुगतान')} ${esc(nextWhen)} · <b>${esc(money.next_payout_label || '$0.00')}</b></p>
          ${payoutSetupHtml(money)}</div>`;
    } else if (tab === 'settings') {
      main.innerHTML = `<h2>${tr('Settings', 'सेटिंग')}</h2>
        <form class="card" id="rateForm"><h3>${tr('Rate per minute', 'प्रति मिनट शुल्क')}</h3>
          <div class="field"><label class="lbl" for="rateDollars">${tr('USD per minute', 'USD प्रति मिनट')}</label>
            <input class="input" id="rateDollars" inputmode="decimal" value="${esc((Number(me.rate_cents) / 100).toFixed(2))}" aria-label="${tr('Rate per minute', 'प्रति मिनट शुल्क')}"></div>
          <p class="sub">$${(plans.low / 100).toFixed(2)}–$${(plans.high / 100).toFixed(2)}</p>
          <button class="btn" id="saveRateBtn" type="submit">${tr('Save rate', 'शुल्क सहेजें')}</button></form>
        <div id="hoursMount"></div>
        <div class="card"><h3>${tr('Payout method', 'भुगतान तरीका')}</h3><p>${money.payout_method === 'paypal' ? 'PayPal' : 'Stripe'}</p>
          <button type="button" class="btn quiet" id="payoutChange">${tr('Change', 'बदलें')}</button>
          <p class="sub">${tr('Another method can be added here later.', 'बाद में यहाँ दूसरा तरीका जोड़ा जा सकता है।')}</p></div>
        ${nativeShell() ? '' : `<div class="card"><h3>${tr('Plan', 'योजना')}</h3>
          <p>${plans.days} ${tr('day free trial, then', 'दिन का निःशुल्क परीक्षण, फिर')} ${esc(plans.month)} ${tr('a month or', 'माह या')} ${esc(plans.year)} ${tr('a year.', 'वर्ष।')}</p>
          <p class="sub">${tr('You keep 95%. Drishti keeps 5%.', 'आप 95% रखते हैं। दृष्टि 5% रखती है।')}</p>
          <p class="sub">${esc(trialNote(money))}</p>
          <button type="button" class="btn" id="managePlan">${tr('Manage plan', 'योजना प्रबंधित करें')}</button>
          <button type="button" class="btn quiet" id="planMonth">${tr('Monthly', 'मासिक')} ${esc(plans.month)}</button>
          <button type="button" class="btn quiet" id="planYear">${tr('Yearly', 'वार्षिक')} ${esc(plans.year)}</button></div>`}
        <div class="card"><h3>${tr('Account', 'खाता')}</h3>
          <p class="legal"><a href="terms.html">${tr('Terms of Service', 'सेवा की शर्तें')}</a> · <a href="privacy.html">${tr('Privacy Policy', 'गोपनीयता नीति')}</a></p>
          <button type="button" class="btn quiet" id="astroSignOut" style="margin-bottom:8px">${tr('Sign out', 'साइन आउट')}</button>
          <button type="button" class="danger" id="deleteAstro">${tr('Delete astrologer account', 'ज्योतिषी खाता हटाएँ')}</button>
          <p class="sub">${tr('Your public listing is removed as soon as you confirm.', 'पुष्टि करते ही आपकी सार्वजनिक प्रोफ़ाइल हट जाती है।')}</p></div>`;
      mountHours(me, token);
      $('#rateForm').onsubmit = e => {
        e.preventDefault();
        const dollars = parseFloat(String($('#rateDollars').value).replace(/[^0-9.]/g, ''));
        if (!isFinite(dollars) || dollars < 0.3 || dollars > 5) {
          showErr(new Error(tr('Enter a per-minute rate between $0.30 and $5.00, for example 1.50', 'प्रति मिनट दर $0.30 से $5.00 के बीच डालें, जैसे 1.50')));
          return;
        }
        withBusy($('#saveRateBtn'), () => api('/api/connect/astro/rate', {rate_cents: Math.round(dollars * 100)}, token).then(() => {
          if (window.toast) toast(tr('Rate saved', 'शुल्क सहेजा गया'));
          render();
        }).catch(showErr));
      };
      const change = $('#payoutChange');
      if (change) change.onclick = openPayoutChooser;
      const signOut = $('#astroSignOut');
      if (signOut) signOut.onclick = signOutAstro;
      const deleteAstro = $('#deleteAstro');
      if (deleteAstro) deleteAstro.onclick = () => openAstroDelete(token);
      bindPaidButtons(token);
      const manage = $('#managePlan');
      if (manage) manage.onclick = () => {
        if (!money.has_billing_account) { revealPaidPlans(money, token); return; }
        api('/api/connect/astro/portal', {}, token).then(d => { if (d.url) location.href = d.url; }).catch(err => {
          if (err && err.code === 'no_billing_account') { revealPaidPlans(money, token); return; }
          showErr(err);
        });
      };
    } else {
      main.innerHTML = `<h2>${tr('Dashboard', 'डैशबोर्ड')}</h2>
        <div class="card"><label class="spread"><span id="onlineLabel">${tr('Available', 'उपलब्ध')}</span><input type="checkbox" id="astroOnline"></label></div>
        <div id="incoming"></div>
        <div class="card"><h3>${tr("Today's earnings", 'आज की कमाई')}</h3><p><b>${esc(todayNet(money.sessions))}</b></p>
          <p>${tr('Next payout', 'अगला भुगतान')} ${esc(nextWhen)} · ${esc(money.next_payout_label || '$0.00')}</p>
          ${payoutSetupHtml(money)}</div>
        <div class="card" id="astroTodayCard"></div>`;
      paintOnline(desk);
      const box = $('#astroOnline');
      if (box) box.onchange = e => api('/api/connect/astro/online', {online: !!e.target.checked}, token).then(view => paintOnline({online: view.online, in_session: false})).catch(err => { paintOnline(desk); showErr(err); });
      paintIncoming(desk.ringing || [], token);
      loadAstroTodayCard($('#astroTodayCard'));
    }
    const pay = $('#astroStripe');
    if (pay) pay.onclick = () => {
      if (money.payout_method === 'stripe' && money.has_payout_account && !money.payouts_ready) choosePayoutMethod('stripe', token).catch(showErr);
      else openPayoutChooser();
    };
    const changePay = $('#payoutChange');
    if (changePay && !$('#rateForm')) changePay.onclick = openPayoutChooser;
    const back = $('#switchUser');
    if (back) back.onclick = switchToUser;
    $$('#astroApp nav button').forEach(b => b.onclick = () => {
      const nextTab = b.dataset.tab;
      sessionStorage.setItem('dr-astro-tab', nextTab);
      if (live && live.role === 'astrologer') {
        if (nextTab === 'dash') restoreAstroCall();
        else minimizeAstroCall();
      }
      renderAstroMode(desk, money, me, token);
    });
    if (desk.session && desk.session.status === 'active' && tab === 'dash' && !astroCallMinimized) openAstroSession(desk.session, token);
    else if (!(live && live.role === 'astrologer')) watchIncoming(token);
  }
  let userPoll = 0;
  function stopUserPoll() {
    if (userPoll) clearInterval(userPoll);
    userPoll = 0;
  }
  function watchUserIncoming(token) {
    stopUserPoll();
    const beat = () => {
      if (location.hash === '#astro' || store.get('app-mode') === 'astro') return;
      api('/api/connect/astro/live', null, token).then(desk => {
        const waiting = (desk.ringing || []).filter(s => s && s.status === 'ringing');
        let host = document.getElementById('astroPing');
        if (!waiting.length) { if (host) host.remove(); return; }
        if (host) return;
        host = document.createElement('div');
        host.id = 'astroPing';
        host.className = 'astro-ping';
        host.innerHTML = `<b>${tr('New request', 'नया अनुरोध')}</b><p class="sub">${tr('Switch to Astrologer mode to accept it.', 'स्वीकार करने के लिए ज्योतिषी मोड पर जाएँ।')}</p><button type="button" class="btn" id="pingSwitch">${tr('Switch to Astrologer mode', 'ज्योतिषी मोड पर जाएँ')}</button>`;
        document.body.appendChild(host);
        const go = host.querySelector('#pingSwitch');
        if (go) go.onclick = () => switchToAstro('dash');
      }).catch(() => {});
    };
    beat();
    userPoll = setInterval(beat, 5000);
  }
  function bannerHtml() {
    return `<div class="astro-banner" id="astroModeBanner"><b>${tr("You're an approved astrologer", 'आप स्वीकृत ज्योतिषी हैं')}</b><button type="button" class="btn" id="switchAstro">${tr('Switch to Astrologer mode', 'ज्योतिषी मोड पर जाएँ')}</button></div>`;
  }
  async function paintBanner() {
    const slot = document.getElementById('astroModeSlot');
    if (!slot || !on()) return;
    const token = getAstroToken();
    if (!token) { slot.hidden = true; slot.innerHTML = ''; stopUserPoll(); return; }
    let me;
    try { me = await api('/api/connect/astro/me', null, token); }
    catch (e) {
      if (e && (e.status === 401 || e.code === 'unauthorized')) clearAstroAuth();
      slot.hidden = true;
      return;
    }
    setAstroFlag(ASTRO_STATUS_KEY, me.status || '');
    if (me.status !== 'approved') { slot.hidden = true; slot.innerHTML = ''; stopUserPoll(); return; }
    slot.hidden = false;
    slot.innerHTML = bannerHtml();
    const button = document.getElementById('switchAstro');
    if (button) button.onclick = () => switchToAstro('dash');
    watchUserIncoming(token);
  }
  async function renderPortal() {
    stopPortalPoll();
    const body = portalRoot(tr('Astrologer', 'ज्योतिषी'));
    const token = getAstroToken();
    if (!on()) { body.innerHTML = `<p>${tr('This is not switched on yet.', 'यह अभी चालू नहीं है।')}</p>`; return; }
    if (token && getAstroFlag(ASTRO_MUST_CHANGE_KEY) === '1') {
      showPasswordChange(body, token);
      return;
    }
    if (!token) {
      if (nativeShell()) {
        body.innerHTML = signInForm();
        bindSignIn();
        return;
      }
      showAstroSignup(body);
      return;
    }
    body.innerHTML = `<div class="card" aria-busy="true">${skelBlock(56)}${skelBlock(120)}${skelBlock(96)}</div>`;
    let desk = {online: false, in_session: false, session: null, ringing: []};
    let money = {sessions: [], payouts: [], gross_label: '$0.00', fee_label: '$0.00', net_label: '$0.00', unpaid_label: '$0.00', plan_status: 'none', renews_at: ''};
    let me = {status: ''};
    try {
      const results = await Promise.all([
        api('/api/connect/astro/live', null, token),
        api('/api/connect/astro/earnings', null, token),
        api('/api/connect/astro/me', null, token),
      ]);
      desk = results[0];
      money = results[1];
      me = results[2];
    } catch (e) {
      if (e && e.code === 'must_change') {
        setAstroFlag(ASTRO_MUST_CHANGE_KEY, '1');
        render();
        return;
      }
      if (e && (e.status === 401 || e.code === 'unauthorized')) {
        clearAstroAuth();
        render();
        return;
      }
      body.innerHTML = `<div class="card" id="portalRetryCard"><h3>${tr('Connection issue', 'कनेक्शन समस्या')}</h3>
        <p class="sub">${tr('Could not load your astrologer portal right now. You are still signed in.', 'आपका ज्योतिषी पोर्टल अभी लोड नहीं हो सका। आप अभी भी साइन इन हैं।')}</p>
        <button type="button" class="btn block" id="portalRetry">${tr('Retry', 'फिर कोशिश करें')}</button></div>`;
      const retry = $('#portalRetry');
      if (retry) retry.onclick = () => renderPortal();
      return;
    }
    setAstroFlag(ASTRO_STATUS_KEY, me.status || '');
    if (nativeShell() && listingInactive(money)) {
      showInactiveAstro(body, me, money);
      return;
    }
    if (me.status === 'approved') {
      renderAstroMode(desk, money, me, token);
      return;
    }
    store.set('app-mode', 'user');
    const plans = planCards();
    const needsPlan = !nativeShell() && listingInactive(money);
    body.innerHTML = `${needsPlan ? `<div class="card" id="planPicker"><h3>${tr('Choose a plan', 'योजना चुनें')}</h3>
      <button type="button" class="btn block" id="planTrial">${plans.days} ${tr('day free trial', 'दिन का निःशुल्क परीक्षण')}</button>
      <p class="sub">${plans.days} ${tr('days free. No card.', 'दिन मुफ़्त। कार्ड नहीं।')}</p>
      <button type="button" class="btn block" id="planMonth">${tr('Monthly', 'मासिक')} ${esc(plans.month)}</button>
      <button type="button" class="btn block" id="planYear">${tr('Yearly', 'वार्षिक')} ${esc(plans.year)}</button>
      <p class="sub">${tr('Monthly or yearly starts after the free trial ends. No lifetime plan.', 'मासिक या वार्षिक योजना निःशुल्क परीक्षण के बाद शुरू होती है। कोई आजीवन योजना नहीं।')}</p></div>` : ''}
      <div class="card"><label class="spread"><span id="onlineLabel">${tr('Online', 'ऑनलाइन')}</span><input type="checkbox" id="astroOnline"></label>
      <p class="sub">${tr('You keep 95%. Drishti keeps 5% of each session.', 'आप 95% रखते हैं। दृष्टि हर सत्र का 5% रखती है।')}</p>
      ${nativeShell() ? '' : `<p class="sub">${tr('Plan', 'योजना')}: ${esc(money.plan_status || 'none')}${money.renews_at ? ' · ' + esc(String(money.renews_at).slice(0, 10)) : ''}</p>`}</div>
      <div id="incoming"></div>
      <div class="card" id="earnings"><h3>${tr('Earnings', 'कमाई')}</h3>
        <p>${tr('Gross', 'कुल')} ${esc(money.gross_label || '$0.00')}</p>
        <p>${tr('Drishti fee', 'दृष्टि शुल्क')} ${esc(money.fee_label || '$0.00')}</p>
        <p><b>${tr('Net', 'शुद्ध')} ${esc(money.net_label || '$0.00')}</b></p>
        ${nativeShell() ? '' : `<button type="button" class="btn" id="managePlan">${tr('Manage plan', 'योजना प्रबंधित करें')}</button>`}
        <button type="button" class="btn quiet" id="astroStripe">${money.payouts_ready ? tr('Payouts ready', 'भुगतान तैयार') : (money.has_payout_account ? tr('Finish payout setup', 'भुगतान सेटअप पूरा करें') : tr('Set up payouts', 'भुगतान सेट करें'))}</button>
        <p class="sub" id="payoutPrivacy">${tr('Your bank and ID details go straight to Stripe. Drishti never sees or stores them.', 'आपके बैंक और पहचान के विवरण सीधे Stripe को जाते हैं। दृष्टि उन्हें कभी नहीं देखती या सहेजती।')}</p></div>`;
    const trial = $('#planTrial');
    if (trial) trial.onclick = () => api('/api/connect/astro/trial', {}, token).then(() => render()).catch(showErr);
    bindPaidButtons(token);
    if (desk.session && desk.session.status === 'active') { openAstroSession(desk.session, token); return; }
    paintOnline(desk);
    $('#astroOnline').onchange = e => api('/api/connect/astro/online', {online: !!e.target.checked}, token).then(view => paintOnline({online: view.online, in_session: false})).catch(err => { paintOnline(desk); showErr(err); });
    paintIncoming(desk.ringing || [], token);
    watchIncoming(token);
    $('#astroStripe').onclick = () => choosePayoutMethod('stripe', token).catch(showErr);
    const managePending = $('#managePlan');
    if (managePending) managePending.onclick = () => {
      if (!money.has_billing_account) { revealPaidPlans(money, token); return; }
      api('/api/connect/astro/portal', {}, token).then(d => { if (d.url) location.href = d.url; }).catch(err => {
        if (err && err.code === 'no_billing_account') { revealPaidPlans(money, token); return; }
        showErr(err);
      });
    };
  }
  function readPhoto(input) {
    const file = input && input.files && input.files[0];
    if (!file) return Promise.resolve('');
    return new Promise(resolve => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || '').slice(0, 200000));
      reader.onerror = () => resolve('');
      reader.readAsDataURL(file);
    });
  }
  function adminPhotoUrl(photo) {
    return /^data:image\/(jpeg|png|webp|gif);base64,[A-Za-z0-9+/=\s]+$/.test(String(photo || ''));
  }
  function adminPhotoOpen(src) {
    const box = document.createElement('div');
    box.className = 'admin-lightbox';
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-modal', 'true');
    box.innerHTML = `<img src="${esc(src)}" alt="">`;
    box.onclick = () => box.remove();
    document.body.appendChild(box);
  }
  function adminActions(status) {
    if (status === 'pending') return [
      {act: 'approve', label: ['Approve', 'स्वीकार'], quiet: false},
      {act: 'remove', label: ['Reject', 'अस्वीकार'], quiet: true},
    ];
    if (status === 'approved') return [
      {act: 'suspend', label: ['Suspend', 'रोकें'], quiet: true},
      {act: 'remove', label: ['Remove', 'हटाएँ'], quiet: true},
    ];
    if (status === 'suspended') return [
      {act: 'approve', label: ['Reinstate', 'बहाल'], quiet: false},
      {act: 'remove', label: ['Remove', 'हटाएँ'], quiet: true},
    ];
    if (status === 'removed') return [
      {act: 'approve', label: ['Reinstate', 'बहाल'], quiet: false},
    ];
    return [];
  }
  function adminStatusLabel(status) {
    if (status === 'pending') return ['Pending', 'लंबित'];
    if (status === 'approved') return ['Approved', 'स्वीकृत'];
    if (status === 'suspended') return ['Suspended', 'रुका'];
    if (status === 'removed') return ['Removed', 'हटाया'];
    return [String(status || ''), String(status || '')];
  }
  function adminDone(action, from) {
    if (action === 'approve' && (from === 'suspended' || from === 'removed')) return ['Reinstated', 'बहाल किया गया'];
    if (action === 'approve') return ['Approved', 'स्वीकृत'];
    if (action === 'suspend') return ['Suspended', 'रोक दिया गया'];
    if (action === 'remove' && from === 'pending') return ['Rejected', 'अस्वीकार किया गया'];
    if (action === 'remove') return ['Removed', 'हटा दिया गया'];
    return ['Saved', 'सहेजा गया'];
  }
  function adminPill(status) {
    if (status === 'approved') return 'tag good';
    if (status === 'suspended') return 'tag warn';
    if (status === 'removed') return 'tag bad';
    return 'tag';
  }
  function adminWhen(iso) {
    return String(iso || '').slice(0, 16).replace('T', ' ');
  }
  function adminReportsHtml(reports) {
    const open = reports.filter(r => !r.reviewed).length;
    const rows = reports.map(r => `<div class="card admin-report" data-report="${esc(r.id)}" data-reviewed="${r.reviewed ? '1' : '0'}">
      <b>${esc(r.astrologer_name || r.astrologer_id)}</b> <span class="${r.reviewed ? 'tag good' : 'tag warn'}">${r.reviewed ? tr('Reviewed', 'देख लिया') : tr('New', 'नया')}</span>
      <p>${esc(r.reason)}</p>
      <p class="small muted">${esc(adminWhen(r.created))} UTC · ${tr('Session', 'सत्र')} ${esc(r.session_id || '-')}</p>
      <div class="admin-acts"><button type="button" class="btn quiet" data-review="${esc(r.id)}" data-to="${r.reviewed ? '0' : '1'}">${r.reviewed ? tr('Mark as new', 'नया चिह्नित करें') : tr('Mark as reviewed', 'देख लिया चिह्नित करें')}</button></div>
    </div>`).join('') || `<p class="small muted">${tr('No reports.', 'कोई रिपोर्ट नहीं।')}</p>`;
    return `<h3 class="admin-h" id="adminReports">${tr('Reports', 'रिपोर्ट')} (${open} ${tr('new', 'नई')})</h3>${rows}`;
  }
  function adminRatingsHtml(data) {
    const summary = (data && data.summary || []).map(s => `<li><b>${esc(s.astrologer_name || s.astrologer_id)}</b> · ${esc(s.average)} ★ (${esc(s.count)})</li>`).join('');
    const low = (data && data.low || []).map(r => `<div class="card">
      <b>${esc(r.astrologer_name || r.astrologer_id)}</b> <span class="tag bad">${'★'.repeat(Number(r.stars) || 0)}</span>
      ${r.comment ? `<p>${esc(r.comment)}</p>` : ''}
      <p class="small muted">${esc(adminWhen(r.created))} UTC · ${tr('Session', 'सत्र')} ${esc(r.session_id || '-')}</p>
    </div>`).join('');
    return `<h3 class="admin-h">${tr('Ratings', 'रेटिंग')}</h3>
      ${summary ? `<ul class="admin-ratings">${summary}</ul>` : `<p class="small muted">${tr('No ratings yet.', 'अभी कोई रेटिंग नहीं।')}</p>`}
      <h4 class="admin-h">${tr('Low ratings (1 to 2 stars)', 'कम रेटिंग (1 से 2 सितारे)')}</h4>
      ${low || `<p class="small muted">${tr('None.', 'कोई नहीं।')}</p>`}`;
  }
  let lastInvite = null;
  function inviteStatusLabel(status) {
    const m = {
      sent: ['Sent', 'भेजा गया'], opened: ['Opened', 'खोला गया'], applied: ['Applied', 'आवेदन हो गया'],
      expired: ['Expired', 'समय समाप्त'], revoked: ['Revoked', 'रद्द'],
    };
    return m[status] || [String(status || ''), String(status || '')];
  }
  function lastInviteHtml() {
    if (!lastInvite) return '';
    const sent = lastInvite.email_sent
      ? tr('Email sent to the address above. The code and link are also here if you need to copy them.', 'ऊपर दिए ईमेल पर संदेश भेज दिया गया। कोड और लिंक यहाँ भी हैं, कॉपी करने के लिए।')
      : tr('Email was not sent. Copy the message below and send it yourself.', 'ईमेल नहीं भेजा गया। नीचे का संदेश कॉपी करके खुद भेजें।');
    return `<p class="invite-code">${esc(lastInvite.code || '')}</p>
      <p><a href="${esc(lastInvite.link || '')}">${esc(lastInvite.link || '')}</a></p>
      <p class="small">${esc(sent)}</p>
      <pre class="invite-text">${esc(lastInvite.email_text || '')}</pre>`;
  }
  function adminInvitesHtml(invites) {
    const rows = (invites || []).map(inv => {
      const label = inviteStatusLabel(inv.status);
      const revoke = (inv.status === 'sent' || inv.status === 'opened' || inv.status === 'expired')
        ? `<button type="button" class="btn quiet" data-revoke="${esc(inv.id)}">${tr('Revoke', 'रद्द करें')}</button>` : '';
      return `<div class="invite-row" data-invite="${esc(inv.id)}">
        <div class="grow"><b>${esc(inv.code || '')}</b> <span class="${adminPill(inv.status === 'applied' ? 'approved' : (inv.status === 'revoked' || inv.status === 'expired' ? 'removed' : ''))}">${esc(tr(label[0], label[1]))}</span>
          <div class="small muted">${esc(inv.email || '')}${inv.name ? ' · ' + esc(inv.name) : ''}</div>
          <div class="small muted">${esc(adminWhen(inv.expires))} UTC</div></div>
        ${revoke}
      </div>`;
    }).join('');
    return `<form class="card" id="inviteForm"><h3>${tr('Invite astrologer', 'ज्योतिषी को आमंत्रित करें')}</h3>
      <p class="sub">${tr('The code works only for the email you type here.', 'कोड केवल उसी ईमेल पर काम करता है जिसे आप यहाँ लिखते हैं।')}</p>
      <input class="input" id="invEmail" type="email" autocomplete="off" aria-label="${tr('Email', 'ईमेल')}" placeholder="${tr('Email', 'ईमेल')}">
      <input class="input" id="invName" autocomplete="off" aria-label="${tr('Name (optional)', 'नाम (वैकल्पिक)')}" placeholder="${tr('Name (optional)', 'नाम (वैकल्पिक)')}">
      <label class="agree"><input type="checkbox" id="invCodeOnly" checked> <span>${tr("Create code only — don't email it", 'केवल कोड बनाएँ — ईमेल न भेजें')}</span></label>
      <button class="btn" type="submit">${tr('Create invite', 'आमंत्रण बनाएँ')}</button>
      <div id="inviteResult">${lastInviteHtml()}</div>
    </form>
    <h3 class="admin-h">${tr('Invites', 'आमंत्रण')}</h3>
    ${rows || `<p class="small muted">${tr('No invites yet.', 'अभी कोई आमंत्रण नहीं।')}</p>`}`;
  }
  function adminDuration(seconds) {
    const n = Math.max(0, Number(seconds) || 0);
    return String(Math.floor(n / 60)).padStart(2, '0') + ':' + String(n % 60).padStart(2, '0');
  }
  function adminSessionsHtml(sessions) {
    const rows = sessions.map(x => {
      const mode = x.mode === 'call' ? tr('Call', 'कॉल') : tr('Chat', 'चैट');
      const state = x.refunded_cents > 0
        ? `<span class="tag good">${tr('Refunded', 'रिफ़ंड हुआ')} ${esc(x.refunded_label)}</span>`
        : x.can_refund
          ? `<button type="button" class="btn quiet" data-refund="${esc(x.id)}" data-label="${esc(x.billed_label)}">${tr('Refund', 'रिफ़ंड')} ${esc(x.billed_label)}</button>`
          : (x.paid_out ? `<span class="small muted">${tr('Already paid out to the astrologer', 'ज्योतिषी को भुगतान हो चुका')}</span>` : '');
      return `<div class="card admin-session" data-session="${esc(x.id)}">
        <b>${esc(x.astrologer_name || x.astrologer_id)}</b> · ${esc(mode)} · ${esc(x.status)}
        <p class="small muted">${esc(adminWhen(x.created))} UTC · ${tr('Customer', 'ग्राहक')} …${esc(x.device_tail)} · ${adminDuration(x.seconds)} · ${tr('Charged', 'शुल्क')} ${esc(x.billed_label)}${x.end_reason ? ' · ' + esc(x.end_reason) : ''}</p>
        <div class="admin-acts">${state}</div>
      </div>`;
    }).join('') || `<p class="small muted">${tr('No sessions yet.', 'अभी कोई सत्र नहीं।')}</p>`;
    return `<h3 class="admin-h" id="adminSessions">${tr('Recent sessions', 'हाल के सत्र')}</h3>${rows}`;
  }
  async function renderAdmin() {
    stopPortalPoll();
    const body = portalRoot(tr('Admin', 'एडमिन'));
    // No on() check: /api/status hides the customer feature per platform (PLATFORMS=android),
    // but the admin endpoints are token protected and never platform limited.
    const token = sessionStorage.getItem('dr-admin-token') || '';
    if (!token) {
      body.innerHTML = `<form class="card" id="adminLogin"><h3>${tr('Admin token', 'एडमिन टोकन')}</h3>
        <input class="input" id="adminToken" type="password" aria-label="${tr('Token', 'टोकन')}">
        <button class="btn" type="submit">${tr('Continue', 'आगे')}</button></form>`;
      $('#adminLogin').onsubmit = e => { e.preventDefault(); sessionStorage.setItem('dr-admin-token', $('#adminToken').value.trim()); render(); };
      return;
    }
    let data;
    try { data = await api('/api/connect/admin/astrologers', null, token); }
    catch (e) { sessionStorage.removeItem('dr-admin-token'); body.innerHTML = `<p>${tr('That token was not accepted.', 'वह टोकन स्वीकार नहीं हुआ।')}</p>`; return; }
    const emailLine = `<p class="sub admin-email" id="adminEmail">${data.email_alerts_configured
      ? tr('Email alerts: configured', 'ईमेल अलर्ट: सेट है')
      : tr('Email alerts: not configured. Application, approval and report emails are not being sent.', 'ईमेल अलर्ट: सेट नहीं है। आवेदन, स्वीकृति और रिपोर्ट के ईमेल नहीं भेजे जा रहे।')}</p>`;
    const astroHtml = emailLine + ((data.astrologers || []).map(a => {
      const label = adminStatusLabel(a.status);
      const actions = adminActions(a.status).map(item =>
        `<button type="button" class="btn${item.quiet ? ' quiet' : ''}" data-act="${esc(item.act)}">${tr(item.label[0], item.label[1])}</button>`
      ).join('');
      const reset = a.status === 'removed' ? '' : `<button type="button" class="btn quiet" data-reset="${esc(a.id)}">${tr('Reset password', 'पासवर्ड रीसेट')}</button>`;
      const photo = adminPhotoUrl(a.photo)
        ? `<button type="button" class="admin-photo" data-photo="${esc(a.photo)}" aria-label="${tr('Enlarge photo', 'फ़ोटो बड़ी करें')}"><img src="${esc(a.photo)}" alt=""></button>`
        : `<div class="admin-photo none" aria-hidden="true">${esc((a.name || '?').slice(0, 1).toUpperCase())}</div>`;
      const row = (en, hi, value) => value ? `<div class="admin-row"><span>${tr(en, hi)}</span><span>${value}</span></div>` : '';
      const applied = a.created ? esc(adminWhen(a.created)) + ' UTC' : '';
      const hours = tr(a.hours_label || '', a.hours_label_hi || a.hours_label || '');
      return `<div class="card admin-astro" data-id="${esc(a.id)}" data-status="${esc(a.status)}">
      <div class="admin-head">${photo}<div class="admin-title"><b>${esc(a.name)}</b> <span class="${adminPill(a.status)}">${esc(tr(label[0], label[1]))}</span></div></div>
      <div class="admin-rows">
        ${row('Email', 'ईमेल', esc(a.email || ''))}
        ${row('Rate', 'शुल्क', esc(a.rate_label || ''))}
        ${row('Plan', 'योजना', `<b>${esc(a.plan_label || a.plan_status || '')}</b>`)}
        ${row('Specialties', 'विशेषज्ञता', esc((a.specialties || []).join(', ')))}
        ${row('Languages', 'भाषाएँ', esc((a.languages || []).join(', ')))}
        ${row('Experience', 'अनुभव', esc(String(a.years == null ? '' : a.years)) + ' ' + tr('years', 'वर्ष'))}
        ${row('Usual hours', 'सामान्य समय', esc(hours))}
        ${row('Rating', 'रेटिंग', esc(a.rating_summary || ''))}
        ${row('Applied', 'आवेदन', applied)}
        ${Number(a.unpaid_cents) > 0 ? row('Unpaid', 'बाकी', `<b>${esc(a.unpaid_label || '')}</b>${a.payout_method ? ' · ' + esc(a.payout_method === 'paypal' ? 'PayPal' : 'Stripe') + (a.payout_mask && a.payout_method === 'paypal' ? ' ' + esc(a.payout_mask) : '') : ' · ' + tr('no payout method yet', 'भुगतान तरीका अभी सेट नहीं')}`) : ''}
      </div>
      ${a.bio ? `<p class="admin-bio"><b>${tr('Bio', 'परिचय')}</b><br>${esc(a.bio)}</p>` : ''}
      <div class="admin-acts">${actions}${reset}${a.payout_ready ? `<button type="button" class="btn" data-paynow="${esc(a.id)}" data-name="${esc(a.name || '')}" data-amount="${esc(a.unpaid_label || '')}" data-method="${esc(a.payout_method === 'paypal' ? 'PayPal' : 'Stripe')}">${tr('Pay now', 'अभी भुगतान करें')} (${esc(a.unpaid_label || '')})</button>` : ''}</div>
      <p class="sub admin-paynote" hidden></p>
    </div>`;
    }).join('') || `<p>${tr('No applications.', 'कोई आवेदन नहीं।')}</p>`);
    let reports = [];
    let ratings = {summary: [], low: []};
    try { reports = (await api('/api/connect/admin/reports', null, token)).reports || []; } catch (e) { /* older server: no reports yet */ }
    try { ratings = await api('/api/connect/admin/ratings', null, token); } catch (e) { /* older server: no ratings yet */ }
    let invites = [];
    try { invites = (await api('/api/connect/admin/invites', null, token)).invites || []; } catch (e) { invites = []; }
    let sessions = [];
    try { sessions = (await api('/api/connect/admin/sessions', null, token)).sessions || []; } catch (e) { /* older server: no session list yet */ }
    body.innerHTML = adminInvitesHtml(invites) + astroHtml + adminSessionsHtml(sessions) + adminReportsHtml(reports) + adminRatingsHtml(ratings);
    const inviteForm = $('#inviteForm');
    if (inviteForm) inviteForm.onsubmit = async e => {
      e.preventDefault();
      const email = ($('#invEmail').value || '').trim();
      const name = ($('#invName').value || '').trim();
      const codeOnly = $('#invCodeOnly') ? $('#invCodeOnly').checked : true;
      if (email.indexOf('@') < 1) {
        showErr(new Error(tr('Enter a valid email address.', 'सही ईमेल पता डालें।')));
        return;
      }
      try {
        lastInvite = await api('/api/connect/admin/invites', {email: email, name: name, send_email: !codeOnly}, token);
        render();
      } catch (err) { showErr(err); }
    };
    document.querySelectorAll('#portalBody [data-revoke]').forEach(b => b.onclick = async () => {
      b.disabled = true;
      try {
        await api('/api/connect/admin/invites/' + encodeURIComponent(b.dataset.revoke) + '/revoke', {}, token);
        render();
      } catch (err) { b.disabled = false; showErr(err); }
    });
    document.querySelectorAll('#portalBody [data-refund]').forEach(b => b.onclick = async () => {
      const ok = window.confirm(tr('Refund ', 'रिफ़ंड करें ') + (b.dataset.label || '') + tr(' to the customer wallet and take it off the astrologer earnings?', ' ग्राहक के वॉलेट में और ज्योतिषी की कमाई से घटाएँ?'));
      if (!ok) return;
      b.disabled = true;
      try {
        await api('/api/connect/admin/sessions/' + encodeURIComponent(b.dataset.refund) + '/refund', {}, token);
        if (window.toast) toast(tr('Refunded', 'रिफ़ंड हो गया'));
        render();
      } catch (err) { b.disabled = false; showErr(err); }
    });
    document.querySelectorAll('#portalBody [data-photo]').forEach(b => b.onclick = () => adminPhotoOpen(b.dataset.photo));
    document.querySelectorAll('#portalBody [data-review]').forEach(b => b.onclick = async () => {
      b.disabled = true;
      try {
        await api('/api/connect/admin/reports/' + encodeURIComponent(b.dataset.review), {reviewed: b.dataset.to === '1'}, token);
        render();
      } catch (err) { b.disabled = false; showErr(err); }
    });
    document.querySelectorAll('#portalBody [data-paynow]').forEach(b => b.onclick = async () => {
      const card = b.closest('[data-id]');
      const note = card ? card.querySelector('.admin-paynote') : null;
      const name = b.dataset.name || '';
      const amount = b.dataset.amount || '';
      const method = b.dataset.method || '';
      if (!window.confirm(tr(
        'Pay ' + name + ' ' + amount + ' now via ' + method + '? This skips the 7-day hold. These earnings will be marked paid, so Monday\'s payout will not pay them again.',
        name + ' को अभी ' + method + ' से ' + amount + ' भेजें? यह 7 दिन की प्रतीक्षा छोड़ देता है। यह कमाई भुगतान मान ली जाएगी, इसलिए सोमवार का भुगतान इसे दोबारा नहीं भेजेगा।'))) return;
      b.disabled = true;
      b.setAttribute('aria-busy', 'true');
      const prev = b.textContent;
      b.innerHTML = '<span class="pay-spin" aria-hidden="true"></span> ' + esc(prev);
      if (note) { note.hidden = true; note.textContent = ''; }
      try {
        const got = await api('/api/connect/admin/astrologers/' + encodeURIComponent(b.dataset.paynow) + '/payout-now', {}, token);
        const msg = tr('Paid ' + (got.amount_label || amount) + ' to ' + name + ' via ' + method + '.', name + ' को ' + method + ' से ' + (got.amount_label || amount) + ' भेजा गया।');
        if (window.toast) toast(msg);
        await render();
      } catch (err) {
        b.disabled = false;
        b.removeAttribute('aria-busy');
        b.textContent = prev;
        const detail = err && err.body && err.body.detail;
        const text = (detail && typeof detail === 'object' && detail.message) || (err && err.message) || tr('The payout could not be sent.', 'भुगतान नहीं भेजा जा सका।');
        if (note) { note.hidden = false; note.textContent = text; }
        showErr(new Error(text));
      }
    });
    document.querySelectorAll('#portalBody [data-reset]').forEach(b => b.onclick = async () => {
      const card = b.closest('[data-id]');
      try {
        const got = await api('/api/connect/admin/astrologers/' + b.dataset.reset + '/reset-password', {}, token);
        const note = document.createElement('p');
        note.className = 'sub';
        note.textContent = tr('Temporary password, shown once: ', 'अस्थायी पासवर्ड, एक बार दिखेगा: ') + (got.temporary_password || '');
        card.appendChild(note);
      } catch (err) { showErr(err); }
    });
    document.querySelectorAll('#portalBody [data-act]').forEach(b => b.onclick = async () => {
      const card = b.closest('[data-id]');
      if (!card || b.disabled) return;
      const from = card.dataset.status || '';
      const action = b.dataset.act;
      card.querySelectorAll('button').forEach(x => { x.disabled = true; });
      try {
        await api('/api/connect/admin/astrologers/' + card.dataset.id, {action: action}, token);
        const note = adminDone(action, from);
        if (window.toast) toast(tr(note[0], note[1]));
        render();
      } catch (err) {
        card.querySelectorAll('button').forEach(x => { x.disabled = false; });
        showErr(err);
      }
    });
  }
  function rememberAstro(got) {
    setAstroToken(got.token);
    setAstroFlag(ASTRO_MUST_CHANGE_KEY, got.must_change ? '1' : '');
  }
  function showSignInErr(err) {
    if (err && (err.code === 'unauthorized' || err.message === 'unauthorized')) {
      showErr(new Error(tr('Email or password is incorrect', 'ईमेल या पासवर्ड गलत है')));
      return;
    }
    showErr(err);
  }
  function showPasswordChange(body, token) {
    body.innerHTML = `<form class="card" id="changePass"><h3>${tr('Set a new password', 'नया पासवर्ड रखें')}</h3>
      <p class="sub">${tr('Choose at least 8 characters before using the portal.', 'पोर्टल इस्तेमाल करने से पहले कम से कम 8 अक्षर चुनें।')}</p>
      <input class="input" id="newPass" type="password" autocomplete="new-password" aria-label="${tr('New password', 'नया पासवर्ड')}">
      <button class="btn block" type="submit">${tr('Save password', 'पासवर्ड सहेजें')}</button></form>`;
    $('#changePass').onsubmit = async e => {
      e.preventDefault();
      const password = $('#newPass').value || '';
      if (password.length < 8) {
        showErr(new Error(tr('Use at least 8 characters.', 'कम से कम 8 अक्षर लिखें।')));
        return;
      }
      try {
        await api('/api/connect/astro/password', {password: password}, token);
        setAstroFlag(ASTRO_MUST_CHANGE_KEY, '');
        render();
      } catch (err) { showErr(err); }
    };
  }
  function takeover() {
    if (location.hash === '#astro') { renderPortal(); return true; }
    if (location.hash === '#admin') { renderAdmin(); return true; }
    return false;
  }
  window.onAnswerClosed = function () { if (on()) offer(); };
  function walletWhen(iso) {
    const date = new Date(iso || '');
    if (isNaN(date.getTime())) return '';
    const hi = typeof S !== 'undefined' && S.lang === 'hi';
    const months = hi
      ? ['जनवरी', 'फ़रवरी', 'मार्च', 'अप्रैल', 'मई', 'जून', 'जुलाई', 'अगस्त', 'सितंबर', 'अक्टूबर', 'नवंबर', 'दिसंबर']
      : ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    const month = months[date.getMonth()];
    const num = date.getDate();
    return hi ? (num + ' ' + month) : (month + ' ' + num);
  }
  function walletActivityText(item) {
    const kind = item && item.kind;
    if (kind === 'topup') return tr('Added money', 'पैसे जोड़े');
    if (kind === 'hold') return item.mode === 'call' ? tr('Voice call hold', 'वॉइस कॉल की होल्ड') : tr('Session hold', 'सत्र की होल्ड');
    if (kind === 'charge') return tr('Per-minute charge', 'प्रति मिनट शुल्क');
    if (kind === 'support_refund') return tr('Refund from Drishti support', 'दृष्टि सहायता से रिफ़ंड');
    if (kind === 'refund' && (item.end_reason === 'no_media' || item.end_reason === 'mic_blocked')) return tr('Hold returned · sound did not connect', 'होल्ड लौटी · आवाज़ नहीं जुड़ी');
    if (kind === 'refund' && item.end_reason === 'unanswered') return tr('Hold returned · no one accepted', 'होल्ड लौटी · कोई स्वीकार नहीं किया');
    if (kind === 'refund') return tr('Hold returned', 'होल्ड लौटी');
    return tr('Wallet', 'वॉलेट');
  }
  function walletCardHtml(view) {
    const items = Array.isArray(view && view.activity) ? view.activity : [];
    const rows = items.map(item => {
      const cents = Number(item.cents) || 0;
      return `<li><span class="grow"><b>${esc(walletActivityText(item))}</b><span class="small muted">${esc(walletWhen(item.at))}</span></span><span class="wallet-amt ${cents < 0 ? 'out' : 'in'}">${esc(item.amount_label || '')}</span></li>`;
    }).join('');
    const list = items.length
      ? `<ul class="wallet-activity">${rows}</ul>`
      : `<p class="small muted wallet-empty">${tr('No wallet activity yet.', 'अभी कोई वॉलेट गतिविधि नहीं।')}</p>`;
    const review = Number(view && view.demo_cents) > 0
      ? `<p class="small">${tr('Review credit', 'समीक्षा क्रेडिट')} ${esc(view.demo_label || '')}. ${tr('Not a card charge.', 'यह कार्ड से नहीं कटा।')}</p>`
      : '';
    return `<div class="spread wallet-head"><div><span class="small muted">${tr('Wallet', 'वॉलेट')}</span><b class="wallet-bal">${esc((view && view.balance_label) || '$0.00')}</b></div><button type="button" class="btn" id="walletAdd">${tr('Add money', 'पैसे जोड़ें')}</button></div>${review}${list}`;
  }
  function openWalletTopup() {
    sheet(`<div class="sheet connect" role="dialog" aria-modal="true" aria-labelledby="walletTitle">
      <button type="button" class="sheet-handle" aria-label="${tr('Drag down to close', 'बंद करने के लिए नीचे खींचें')}"><i></i></button>
      <h3 id="walletTitle">${tr('Add money', 'पैसे जोड़ें')}</h3>
      <p class="sub">${tr('Choose an amount. It is added to your wallet.', 'राशि चुनें। यह आपके वॉलेट में जुड़ जाएगी।')}</p>
      ${walletScopeNote()}
      <div class="connect-packs"><button type="button" class="btn pack" data-pack="wallet_5">$5</button><button type="button" class="btn pack" data-pack="wallet_10">$10</button><button type="button" class="btn pack" data-pack="wallet_20">$20</button></div>
      <p class="legal">${tr('By continuing you agree to the', 'जारी रखकर आप मानते हैं')} <a href="terms.html">${tr('Terms of Service', 'सेवा की शर्तें')}</a> ${tr('and', 'और')} <a href="privacy.html">${tr('Privacy Policy', 'गोपनीयता नीति')}</a>.</p>
    </div>`);
    document.querySelectorAll('#sheet [data-pack]').forEach(b => b.onclick = () => {
      topup(b.dataset.pack).then(() => {
        if (window.closeSheet) closeSheet();
        paintWallet();
      }).catch(showErr);
    });
  }
  async function paintWallet() {
    const card = document.getElementById('walletCard');
    if (!card || !on() || document.body.classList.contains('astro-mode')) return;
    const gen = (paintWallet.gen = (paintWallet.gen || 0) + 1);
    try {
      const view = await api('/api/connect/wallet?device=' + encodeURIComponent(DEVICE));
      if (gen !== paintWallet.gen || !card.isConnected) return;
      card.innerHTML = walletCardHtml(view);
      const add = document.getElementById('walletAdd');
      if (add) add.onclick = () => openWalletTopup();
    } catch (err) {
      if (gen !== paintWallet.gen || !card.isConnected) return;
      card.innerHTML = `<p class="small muted">${tr('Wallet is unavailable right now.', 'वॉलेट अभी उपलब्ध नहीं है।')}</p>`;
    }
  }
  function clearLocalAccount() {
    try {
      (S.profiles || []).forEach(p => localStorage.removeItem('dr-chat-' + p.id));
      S.profiles = [];
      S.active = null;
      S.charts = {};
      store.set('profiles', []);
      store.set('active', null);
    } catch (e) { /* storage can be blocked */ }
  }
  function openDelete() {
    sheet(`<div class="sheet connect" role="dialog" aria-modal="true" aria-labelledby="deleteTitle">
      <button type="button" class="sheet-handle" aria-label="${tr('Drag down to close', 'बंद करने के लिए नीचे खींचें')}"><i></i></button>
      <h3 id="deleteTitle">${tr('Delete account', 'खाता हटाएँ')}</h3>
      <p>${tr('This removes this phone’s Drishti account.', 'यह इस फ़ोन का दृष्टि खाता हटाता है।')}</p>
      <p><b>${tr('Deleted now', 'अभी हटेगा')}</b><br>${tr('Profiles and birth details on this phone, Acharya chats, and saved charts.', 'इस फ़ोन की प्रोफ़ाइल और जन्म विवरण, आचार्य चैट, और सहेजी कुंडलियाँ।')}</p>
      <p><b>${tr('Refund', 'वापसी')}</b><br>${tr('The remaining wallet balance will be refunded to your card in 5–10 business days.', 'बचा वॉलेट बैलेंस 5–10 कार्यदिवस में आपके कार्ड पर लौटेगा।')}</p>
      <div class="card" style="background:var(--sunk);box-shadow:none"><b>${tr('Kept', 'रहेगा')}</b><br><span class="small">${tr('Payment and session records we must retain for taxes and disputes. Card numbers are never stored.', 'कर और विवाद के लिए भुगतान और सत्र के रिकॉर्ड। कार्ड नंबर कभी नहीं रखे जाते।')}</span></div>
      <p class="sub">${tr('Type DELETE to confirm.', 'पुष्टि के लिए DELETE लिखें।')}</p>
      <input class="input" id="deleteWord" autocomplete="off" aria-label="${tr('Type DELETE', 'DELETE लिखें')}">
      <button type="button" class="btn badfill block" id="deleteGo" disabled>${tr('Delete account', 'खाता हटाएँ')}</button>
      <button type="button" class="btn sec2 block" id="deleteCancel">${tr('Cancel', 'रद्द करें')}</button>
    </div>`);
    const word = $('#deleteWord');
    const go = $('#deleteGo');
    if (word && go) word.oninput = () => { go.disabled = word.value !== 'DELETE'; };
    const cancel = $('#deleteCancel');
    if (cancel) cancel.onclick = () => { if (window.closeSheet) closeSheet(); };
    if (go) go.onclick = () => {
      api('/api/connect/account/delete', {device: DEVICE}).then(result => {
        clearLocalAccount();
        if (window.closeSheet) closeSheet();
        const failed = Number(result && result.refund_failed_cents) || 0;
        if (window.toast) toast(failed
          ? tr('Account deleted. A refund still needs to be finished. Email support if it does not arrive.', 'खाता हट गया। एक वापसी अभी पूरी होनी है। न आए तो सहायता को लिखें।')
          : tr('Account deleted. A card refund, if any, arrives in 5–10 business days.', 'खाता हट गया। कार्ड पर वापसी हो तो 5–10 कार्यदिवस में आएगी।'));
        if (typeof render === 'function') render();
      }).catch(showErr);
    };
  }
  function openAstroDelete(token) {
    sheet(`<div class="sheet connect" role="dialog" aria-modal="true" aria-labelledby="deleteAstroTitle">
      <button type="button" class="sheet-handle" aria-label="${tr('Drag down to close', 'बंद करने के लिए नीचे खींचें')}"><i></i></button>
      <h3 id="deleteAstroTitle">${tr('Delete astrologer account', 'ज्योतिषी खाता हटाएँ')}</h3>
      <p><b>${tr('Removed now', 'अभी हटेगा')}</b><br>${tr('Your public profile, photo, and listing. You go offline and cannot be booked.', 'आपकी सार्वजनिक प्रोफ़ाइल, फ़ोटो और लिस्टिंग। आप ऑफ़लाइन हो जाते हैं और बुकिंग बंद हो जाती है।')}</p>
      <p><b>${tr('Earnings', 'कमाई')}</b><br>${tr('Available earnings of $1.00 or more are paid on the next weekly payout. Amounts under $1.00 cannot be sent and are forfeited.', '$1.00 या अधिक उपलब्ध कमाई अगले साप्ताहिक भुगतान में जाएगी। $1.00 से कम भेजा नहीं जा सकता और वह छोड़ दी जाती है।')}</p>
      <div class="card" style="background:var(--sunk);box-shadow:none"><span class="small">${tr('The monthly or yearly plan is cancelled in Stripe. Payout and tax records are kept. Sign-in for this account stops working.', 'मासिक या वार्षिक योजना Stripe में रद्द होती है। भुगतान और कर के रिकॉर्ड रहते हैं। इस खाते से साइन-इन बंद हो जाता है।')}</span></div>
      <p class="sub">${tr('Type DELETE to confirm.', 'पुष्टि के लिए DELETE लिखें।')}</p>
      <input class="input" id="deleteWord" autocomplete="off" aria-label="${tr('Type DELETE', 'DELETE लिखें')}">
      <button type="button" class="btn badfill block" id="deleteGo" disabled>${tr('Delete astrologer account', 'ज्योतिषी खाता हटाएँ')}</button>
      <button type="button" class="btn sec2 block" id="deleteCancel">${tr('Cancel', 'रद्द करें')}</button>
    </div>`);
    const word = $('#deleteWord');
    const go = $('#deleteGo');
    if (word && go) word.oninput = () => { go.disabled = word.value !== 'DELETE'; };
    const cancel = $('#deleteCancel');
    if (cancel) cancel.onclick = () => { if (window.closeSheet) closeSheet(); };
    if (go) go.onclick = () => {
      api('/api/connect/astro/delete', {}, token).then(() => {
        clearAstroAuth();
        if (window.closeSheet) closeSheet();
        if (window.toast) toast(tr('Astrologer account deleted', 'ज्योतिषी खाता हट गया'));
        switchToUser();
      }).catch(showErr);
    };
  }
  window.DrishtiConnect = {openAstrologer: openAstrologer, takeover: takeover, offer: offer, list: list, stop: stop, paintBanner: paintBanner, paintWallet: paintWallet, switchToAstro: switchToAstro, openDelete: openDelete, minimizeUserCall: minimizeUserCall, restoreUserCall: restoreUserCall};
  if (store.get('app-mode') === 'astro' && getAstroToken() && location.hash !== '#astro' && location.hash !== '#admin') {
    location.hash = '#astro';
  }
  window.addEventListener('hashchange', () => {
    if (location.hash !== '#astro' && live && live.role === 'astrologer') stop();
    if (typeof render === 'function') render();
  });
  // The page's first render runs before this file loads. A fresh visit to /#admin or /admin
  // would otherwise stop at onboarding, so render the admin view once this file is ready.
  if (location.hash === '#admin' && typeof render === 'function') render();
  startPush();
})();
