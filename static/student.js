/* Student page: runs the sign-in checks automatically on load. */
(function () {
  'use strict';
  var app = document.getElementById('app');
  var sid = app.dataset.sid, token = app.dataset.token;
  var $ = function (id) { return document.getElementById(id); };
  var VIEWS = ['view-work', 'view-result', 'view-auth'];
  var lastLoc = null;       // reused when the student retries or logs in
  var authMode = 'register';

  function show(view) { VIEWS.forEach(function (v) { $(v).hidden = v !== view; }); }

  function working(title, note) {
    $('work-title').textContent = title;
    $('work-note').textContent = note || '';
    show('view-work');
  }

  function result(kind, mark, title, text, actions) {
    var box = $('view-result');
    box.className = 'card status ' + kind;
    $('result-mark').textContent = mark;
    $('result-title').textContent = title;
    $('result-text').textContent = text || '';
    var holder = $('result-actions');
    holder.textContent = '';
    (actions || []).forEach(function (a) {
      var b = document.createElement('button');
      b.type = 'button';
      b.textContent = a.label;
      if (a.secondary) b.className = 'secondary';
      b.addEventListener('click', a.run);
      holder.appendChild(b);
    });
    show('view-result');
  }

  /* ---- device ID: cookie + localStorage + IndexedDB, so clearing one does not reset it */
  function randomId() {
    var a = new Uint8Array(12);
    crypto.getRandomValues(a);
    return Array.prototype.map.call(a, function (b) { return ('0' + b.toString(16)).slice(-2); }).join('');
  }
  function getCookie(name) {
    var m = document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)'));
    return m ? decodeURIComponent(m[1]) : null;
  }
  function setCookie(name, value) {
    document.cookie = name + '=' + encodeURIComponent(value) + '; max-age=' + (3600 * 24 * 730) +
      '; path=/; samesite=lax' + (location.protocol === 'https:' ? '; secure' : '');
  }
  function idb(mode, value) {
    return new Promise(function (resolve) {
      try {
        var open = indexedDB.open('attendance', 1);
        open.onupgradeneeded = function () { open.result.createObjectStore('kv'); };
        open.onerror = function () { resolve(null); };
        open.onsuccess = function () {
          try {
            var store = open.result.transaction('kv', mode === 'set' ? 'readwrite' : 'readonly').objectStore('kv');
            var req = mode === 'set' ? store.put(value, 'did') : store.get('did');
            req.onsuccess = function () { resolve(req.result || null); };
            req.onerror = function () { resolve(null); };
          } catch (e) { resolve(null); }
        };
      } catch (e) { resolve(null); }
    });
  }
  async function deviceId() {
    var id = getCookie('did');
    try { id = id || localStorage.getItem('did'); } catch (e) { /* storage blocked */ }
    id = id || await idb('get');
    id = id || randomId();
    setCookie('did', id);
    try { localStorage.setItem('did', id); } catch (e) { /* ignore */ }
    await idb('set', id);
    return id;
  }

  /* ---- rough fingerprint: identifies a device, never a person */
  async function fingerprint() {
    var parts = [navigator.userAgent, screen.width + 'x' + screen.height + 'x' + screen.colorDepth,
      window.devicePixelRatio, Intl.DateTimeFormat().resolvedOptions().timeZone, navigator.language,
      navigator.hardwareConcurrency || '', navigator.platform || ''].join('|');
    try {
      var buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(parts));
      return Array.prototype.map.call(new Uint8Array(buf), function (b) { return ('0' + b.toString(16)).slice(-2); }).join('');
    } catch (e) {
      var h = 0;
      for (var i = 0; i < parts.length; i++) { h = (h * 31 + parts.charCodeAt(i)) | 0; }
      return 'x' + (h >>> 0).toString(16);
    }
  }

  function getLocation() {
    return new Promise(function (resolve) {
      if (!navigator.geolocation) { resolve({ error: 'unsupported' }); return; }
      navigator.geolocation.getCurrentPosition(
        function (p) { resolve({ lat: p.coords.latitude, lon: p.coords.longitude, acc: p.coords.accuracy }); },
        function (e) { resolve({ error: e.code === 1 ? 'denied' : 'unavailable' }); },
        { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 });
    });
  }

  /* ---- sign-in ---- */
  async function attempt(opts) {
    opts = opts || {};
    working('Checking your location\u2026',
      'If your browser asks, tap Allow so we can confirm you are near the class.');
    var loc = (opts.reuseLocation && lastLoc) ? lastLoc : await getLocation();
    lastLoc = loc;
    working('Signing you in\u2026', '');
    var body = { sid: sid, t: token, did: await deviceId(), fp: await fingerprint() };
    if (!loc.error) { body.lat = loc.lat; body.lon = loc.lon; body.acc = loc.acc; }
    if (opts.requestApproval) body.request_approval = true;
    var data;
    try {
      var resp = await fetch('/api/signin', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      data = await resp.json();
    } catch (e) {
      result('bad', '!', 'No connection', 'Check your mobile data and try again.',
        [{ label: 'Try again', run: function () { attempt(); } }]);
      return;
    }
    handle(data, loc);
  }

  function handle(d, loc) {
    var retry = { label: 'Try again', run: function () { attempt(); } };
    var ask = { label: 'Ask my lecturer to approve me', secondary: true,
                run: function () { attempt({ requestApproval: true, reuseLocation: true }); } };
    switch (d.status) {
      case 'present':
      case 'already':
        result('ok', '\u2713', 'You are marked present', d.name ? 'Welcome, ' + d.name + '.' : '');
        break;
      case 'pending':
        result('warn', '\u2026', 'Waiting for your lecturer', d.message);
        break;
      case 'need_login':
        showAuth();
        break;
      case 'location_needed':
        var why = loc && loc.error === 'denied'
          ? 'Location is blocked for this page. Allow it in your browser settings, then try again.'
          : 'We could not read your location. Turn on Location on your phone, then try again.';
        result('warn', '\u25CE', 'We need your location', why, [retry, ask]);
        break;
      case 'retry_location':
        result('warn', '\u25CE', 'GPS is not precise enough',
          (d.message || '') + ' Move near a window or doorway and try again.', [retry, ask]);
        break;
      case 'bad_token':
      case 'closed':
      case 'error':
        result('bad', '\u00D7', d.message || 'Something went wrong', '');
        break;
      case 'rejected':
      case 'absent':
        result('bad', '\u00D7', 'Please speak to your lecturer', d.message);
        break;
      default:
        result('bad', '!', 'Something went wrong', 'Please try again.', [retry]);
    }
  }

  /* ---- first-time registration / login on a new phone ---- */
  var confirmedIndex = '', lookingUpIndex = '', lookingUpPromise = null;
  function normIndex(v) { return String(v || '').replace(/\s+/g, '').toUpperCase(); }
  function inActiveList(idx) {
    var listId = $('index_no').getAttribute('list');
    var dl = listId ? $(listId) : null;
    if (!dl || !idx) return false;
    for (var i = 0; i < dl.options.length; i++) {
      if (normIndex(dl.options[i].value) === idx) return true;
    }
    return false;
  }
  function clearConfirm() {
    confirmedIndex = '';
    $('name-confirm').hidden = true;
    $('name-confirm').textContent = '';
    $('auth-submit').disabled = true;
  }
  function lookupName() {
    var raw = $('index_no').value;
    var idx = normIndex(raw);
    if (!idx) { clearConfirm(); return Promise.resolve(false); }
    if (idx === confirmedIndex) { $('auth-submit').disabled = false; return Promise.resolve(true); }
    if (idx === lookingUpIndex && lookingUpPromise) return lookingUpPromise;
    clearConfirm();
    $('auth-error').hidden = true;
    lookingUpIndex = idx;
    var req = (async function () {
      try {
        var resp = await fetch('/api/lookup', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ sid: sid, t: token, index_no: raw, did: await deviceId() })
        });
        var data = await resp.json();
        if (normIndex($('index_no').value) !== idx) return false;   // out-of-order guard
        if (resp.status === 403) {
          handle({ status: 'bad_token', message: data.message });
          return false;
        }
        if (resp.ok && data.ok) {
          confirmedIndex = idx;
          $('name-confirm').textContent = data.name + ', is this you?';
          $('name-confirm').hidden = false;
          $('auth-error').hidden = true;
          $('auth-submit').disabled = false;
          return true;
        }
        $('auth-error').textContent = data.message || 'Could not verify index number.';
        $('auth-error').hidden = false;
      } catch (e) {
        if (normIndex($('index_no').value) === idx) {
          $('auth-error').textContent = 'No connection. Check your mobile data and try again.';
          $('auth-error').hidden = false;
        }
      } finally {
        if (lookingUpPromise === req) {
          lookingUpIndex = '';
          lookingUpPromise = null;
        }
      }
      return false;
    })();
    lookingUpPromise = req;
    return req;
  }

  function setMode(mode) {
    authMode = mode;
    $('tab-register').setAttribute('aria-selected', String(mode === 'register'));
    $('tab-login').setAttribute('aria-selected', String(mode === 'login'));
    $('index_no').setAttribute('list', mode === 'register' ? 'roster-unregistered' : 'roster-registered');
    $('confirm-box').hidden = mode !== 'register';
    $('pin2').required = mode === 'register';
    $('pin').autocomplete = mode === 'register' ? 'new-password' : 'current-password';
    $('auth-submit').textContent = mode === 'register' ? 'Register and sign in' : 'Log in and sign in';
    $('auth-submit').disabled = !confirmedIndex || normIndex($('index_no').value) !== confirmedIndex;
    $('auth-error').hidden = true;
  }
  function showAuth() { setMode(authMode); show('view-auth'); }

  $('tab-register').addEventListener('click', function () { setMode('register'); });
  $('tab-login').addEventListener('click', function () { setMode('login'); });
  $('index_no').addEventListener('input', function () {
    var idx = normIndex($('index_no').value);
    if (idx !== confirmedIndex) clearConfirm();
    if (inActiveList(idx)) lookupName();
  });
  $('index_no').addEventListener('change', function () {
    var idx = normIndex($('index_no').value);
    if (idx && idx !== confirmedIndex) lookupName();
  });
  $('index_no').addEventListener('blur', function () {
    var idx = normIndex($('index_no').value);
    if (idx && idx !== confirmedIndex) lookupName();
  });

  $('auth-form').addEventListener('submit', async function (ev) {
    ev.preventDefault();
    var err = $('auth-error');
    err.hidden = true;
    var btn = $('auth-submit');
    if (!confirmedIndex || normIndex($('index_no').value) !== confirmedIndex) {
      if (!await lookupName()) return;
    }
    btn.disabled = true;
    try {
      var resp = await fetch('/api/auth', {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode: authMode, sid: sid, t: token, index_no: $('index_no').value,
                               pin: $('pin').value, pin_confirm: $('pin2').value, did: await deviceId() }) });
      var data = await resp.json();
      if (resp.status === 403) { handle({ status: 'bad_token', message: data.message }); return; }
      if (data.ok) { attempt({ reuseLocation: true }); return; }
      err.textContent = data.message || 'Could not sign you in.';
    } catch (e) {
      err.textContent = 'No connection. Check your mobile data and try again.';
    }
    err.hidden = false;
    btn.disabled = !confirmedIndex || normIndex($('index_no').value) !== confirmedIndex;
  });

  if (app.dataset.name) { attempt(); } else { showAuth(); }
})();
