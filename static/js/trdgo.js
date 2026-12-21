/* The TRDGO page: asks our server for a one-time sign-in link and shows it in the frame. A link works once for about a minute, so every open asks for a new one
   (the page, the "new tab" link). The link is only ever put in the frame or the new tab: it is not stored or written anywhere. */
(function () {
  'use strict';
  var frame = document.getElementById('trdgo'), status = document.getElementById('trdgo-status'), tab = document.getElementById('trdgo-tab');
  if (!frame) { return; }
  function fresh() {
    return fetch(frame.dataset.link, { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
      .then(function (a) { if (!a.ok) { throw new Error((a.j && a.j.error) || 'TRDGO is not available just now. Please try again in a moment.'); } return a.j.url; });
  }
  fresh().then(function (url) { frame.src = url; frame.hidden = false; status.hidden = true; })
    .catch(function (e) { status.textContent = e.message || 'TRDGO could not be opened. Please reload the page.'; status.className = 'bad'; });
  /* full screen: the browser's own full screen where it has one (Esc leaves it), otherwise the page fills the window and the button leaves it */
  var wrap = document.getElementById('trdgo-wrap'), full = document.getElementById('trdgo-full'), fake = false;
  function paint() {
    var on = !!(document.fullscreenElement || document.webkitFullscreenElement) || fake;
    wrap.classList.toggle('is-full', on); full.setAttribute('aria-pressed', on ? 'true' : 'false'); full.innerHTML = on ? '&#x2715; Exit full screen' : '&#x26F6; Full screen';
    document.body.classList.toggle('trdgo-fake-full', fake);
  }
  full.addEventListener('click', function () {
    var inFull = document.fullscreenElement || document.webkitFullscreenElement;
    if (inFull) { (document.exitFullscreen || document.webkitExitFullscreen).call(document); return; }
    if (fake) { fake = false; paint(); return; }
    var ask = wrap.requestFullscreen || wrap.webkitRequestFullscreen;
    if (ask) { Promise.resolve(ask.call(wrap)).catch(function () { fake = true; paint(); }); } else { fake = true; paint(); }
  });
  document.addEventListener('fullscreenchange', paint); document.addEventListener('webkitfullscreenchange', paint);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && fake) { fake = false; paint(); } });
  tab.addEventListener('click', function (ev) {
    ev.preventDefault();
    var w = window.open('', '_blank');                                   // opened now, so the browser does not block it; it is sent to TRDGO as soon as the link arrives
    fresh().then(function (url) { if (w) { w.opener = null; w.location.href = url; } })
      .catch(function (e) { if (w) { w.close(); } status.hidden = false; status.textContent = e.message; status.className = 'bad'; });
  });
})();
