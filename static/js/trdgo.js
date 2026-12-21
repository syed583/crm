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
  tab.addEventListener('click', function (ev) {
    ev.preventDefault();
    var w = window.open('', '_blank');                                   // opened now, so the browser does not block it; it is sent to TRDGO as soon as the link arrives
    fresh().then(function (url) { if (w) { w.opener = null; w.location.href = url; } })
      .catch(function (e) { if (w) { w.close(); } status.hidden = false; status.textContent = e.message; status.className = 'bad'; });
  });
})();
