/* Lecturer pages: venue capture on the dashboard, live view on the session page. */
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };

  /* ---- dashboard: "Set venue here" ---- */
  var setBtn = $('set-venue');
  if (setBtn) {
    var status = $('venue-status');
    setBtn.addEventListener('click', function () {
      if (!navigator.geolocation) { status.textContent = 'This browser cannot read your location.'; return; }
      status.textContent = 'Getting your location\u2026';
      navigator.geolocation.getCurrentPosition(function (p) {
        $('venue_lat').value = p.coords.latitude;
        $('venue_lon').value = p.coords.longitude;
        var acc = Math.round(p.coords.accuracy);
        var anyway = $('use-anyway');
        if (acc > 300) {
          status.textContent = 'Only accurate to about ' + acc + ' m, too rough for a venue point. ' +
            'Try again on a phone, near a window.';
          $('start-btn').disabled = true;
          anyway.hidden = false;
          anyway.onclick = function () { $('start-btn').disabled = false; anyway.hidden = true;
            status.textContent = 'Venue set (rough: about ' + acc + ' m). Students may land in Pending.'; };
        } else {
          anyway.hidden = true;
          status.textContent = 'Venue set (accurate to about ' + acc + ' m).' +
            (acc > 100 ? ' That is fairly rough. A phone near a window does better.' : '');
          $('start-btn').disabled = false;
        }
      }, function () {
        status.textContent = 'Could not get your location. Allow location access and try again.';
      }, { enableHighAccuracy: true, timeout: 20000, maximumAge: 0 });
    });
  }

  /* ---- dashboard: auto-move ongoing card to past once window ends ---- */
  var ongoingCard = $('ongoing-card');
  if (ongoingCard) {
    var reloadIn = parseInt(ongoingCard.dataset.reloadIn, 10);
    if (reloadIn > 0 && reloadIn <= 7200) {
      setTimeout(function () { location.reload(); }, reloadIn * 1000);
    }
  }

  /* ---- live session page ---- */
  var live = $('live');
  if (!live) return;
  var sid = live.dataset.sid, csrf = live.dataset.csrf, stepLen = parseFloat(live.dataset.step);
  var lastStep = null, lastPendingJSON = null, failures = 0;

  function fmt(sec) {
    var m = Math.floor(sec / 60), s = sec % 60;
    return m + ':' + ('0' + s).slice(-2);
  }

  function renderPending(list) {
    var body = $('pending-body');
    body.textContent = '';
    $('pending-table').hidden = list.length === 0;
    $('pending-empty').hidden = list.length !== 0;
    list.forEach(function (p) {
      var tr = document.createElement('tr');
      var who = document.createElement('td');
      var b = document.createElement('b'); b.textContent = p.name;
      var br = document.createElement('br');
      var idx = document.createElement('span'); idx.className = 'muted'; idx.textContent = p.index_no;
      who.append(b, br, idx);
      var why = document.createElement('td');
      why.textContent = p.reason + (p.distance !== null ? ' (' + p.distance + ' m away)' : '');
      var act = document.createElement('td');
      act.append(actionButton(p.index_no, 'approve', 'Approve', 'ok'), ' ',
                 actionButton(p.index_no, 'reject', 'Reject', 'bad'));
      tr.append(who, why, act);
      body.appendChild(tr);
    });
  }

  function actionButton(indexNo, action, label, cls) {
    var btn = document.createElement('button');
    btn.type = 'button'; btn.className = cls + ' small'; btn.textContent = label;
    btn.addEventListener('click', function () {
      btn.disabled = true;
      var fd = new FormData();
      fd.append('csrf', csrf); fd.append('index_no', indexNo);
      fetch('/lecturer/session/' + sid + '/pending/' + action, {
        method: 'POST', body: fd, headers: { 'X-Requested-With': 'fetch' }, credentials: 'same-origin'
      }).then(function (r) {
        if (!r.ok || r.redirected) throw new Error('not saved');
      }).catch(function () {
        lastPendingJSON = null;                  // force a redraw so the buttons work again
        $('window-line').textContent = 'That did not save. Please try again.';
      }).then(poll);
    });
    return btn;
  }

  // The alert sits inside the QR box so it stays visible in full-screen projector mode.
  function alertBox(text, show) {
    var box = $('qr-alert');
    box.textContent = text;
    box.hidden = !show;
  }
  function problem(text) {
    failures += 1;
    $('window-line').textContent = text;
    if (failures >= 3) alertBox(text + ' The QR code may be out of date.', true);
  }

  function poll() {
    fetch('/lecturer/session/' + sid + '/live', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) {
        if (r.redirected) {   // the lecturer login ran out: students can no longer get a fresh code
          alertBox('Your lecturer login has expired, so the QR code is no longer updating. ' +
                   'Reload this page and sign in again.', true);
          return null;
        }
        if (!r.ok) { problem('Server problem (' + r.status + '). Retrying\u2026'); return null; }
        return r.json();
      })
      .then(function (d) {
        if (!d) return;
        failures = 0; alertBox('', false);
        $('n-present').textContent = d.present;
        $('n-roster').textContent = d.roster;
        $('n-pending').textContent = d.pending_count;
        $('n-flagged').textContent = d.flagged;
        var pj = JSON.stringify(d.pending);
        if (pj !== lastPendingJSON) { lastPendingJSON = pj; renderPending(d.pending); }
        $('qr-open').hidden = !d.open;
        $('qr-closed').hidden = d.open;
        if (d.open) {
          if (d.step !== lastStep) {
            lastStep = d.step;
            $('qr').src = '/lecturer/session/' + sid + '/qr.png?s=' + d.step;
            $('code').textContent = d.code.slice(0, 3) + ' ' + d.code.slice(3);
          }
          $('qr-bar').style.width = Math.max(0, d.step_left / stepLen * 100) + '%';
          $('window-line').textContent = 'Sign-in closes in ' + fmt(d.window_left) + '.';
        } else {
          $('window-line').textContent = 'Sign-in is closed.';
        }
      })
      .catch(function () { problem('Connection lost. Retrying\u2026'); });
  }

  var fs = $('fs-btn');
  if (fs) {
    var box = $('qr-open');
    var request = box.requestFullscreen || box.webkitRequestFullscreen;
    if (!request) { fs.hidden = true; }
    fs.addEventListener('click', function () { request.call(box); });
  }

  poll();
  setInterval(poll, 2000);
})();
