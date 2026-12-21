/* The Astro page: the birth-place search (form) and the TRD Astro iframe (page). Plain JS; the city list is read from our own server only, nothing is sent anywhere while typing. */
(function () {
  'use strict';
  var frame = document.getElementById('astro-frame');
  if (frame) {
    var status = document.getElementById('astro-status'), busy = false;
    var open = function () {
      if (busy) { return; } busy = true;
      fetch(frame.dataset.link, { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRFToken': frame.dataset.csrf } })
        .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
        .then(function (a) {
          busy = false;
          if (!a.ok) { status.textContent = (a.j && a.j.error) || 'Your chart could not be opened just now. Please try again in a moment.'; status.className = 'bad'; return; }
          frame.src = a.j.url; frame.hidden = false; status.hidden = true;
        })
        .catch(function () { busy = false; status.textContent = 'Your chart could not be opened just now. Please check your connection and reload.'; status.className = 'bad'; });
    };
    window.addEventListener('message', function (e) {
      if (e.origin !== frame.dataset.origin) { return; }                          // only trust TRD Astro's own page
      if (e.data && e.data.type === 'trdastro:height') { frame.style.height = Math.max(480, Math.min(4000, +e.data.height || 0)) + 'px'; }
      if (e.data && e.data.type === 'trdastro:session-expired') { open(); }
    });
    open();
  }

  var form = document.getElementById('astro-form');
  if (!form) { return; }
  var place = document.getElementById('astro-place'), box = document.getElementById('astro-results'), picked = document.getElementById('astro-picked'), cities = null, loading = null;
  var f = { lat: document.getElementById('astro-lat'), lon: document.getElementById('astro-lon'), tz: document.getElementById('astro-tz'), cc: document.getElementById('astro-cc') };
  var quality = document.getElementById('astro-quality'), timeRow = document.getElementById('astro-time-row');
  function syncTime() { timeRow.hidden = quality.value === 'unknown'; }
  var dk = document.getElementById('astro-dontknow');
  function fromBox() { if (dk.checked) { quality.value = 'unknown'; } else if (quality.value === 'unknown') { quality.value = 'exact'; } syncTime(); }
  function fromSelect() { dk.checked = quality.value === 'unknown'; syncTime(); }
  if (dk) { dk.addEventListener('change', fromBox); }
  quality.addEventListener('change', fromSelect); fromSelect();

  function load() {
    if (cities) { return Promise.resolve(cities); }
    if (!loading) {
      loading = fetch(form.dataset.cities, { credentials: 'same-origin' }).then(function (r) { return r.json(); }).then(function (d) {
        cities = d;
        var dl = document.getElementById('astro-tzlist');
        d.tz.forEach(function (t) { var o = document.createElement('option'); o.value = t; dl.appendChild(o); });
        return d;
      });
    }
    return loading;
  }
  function choose(c) {
    place.value = c[0] + ', ' + c[1]; f.lat.value = c[2]; f.lon.value = c[3]; f.tz.value = cities.tz[c[4]]; f.cc.value = c[1];
    picked.textContent = 'Chosen: ' + c[0] + ', ' + c[1] + ' (' + c[2] + ', ' + c[3] + ', ' + cities.tz[c[4]] + ')'; box.hidden = true;
  }
  function show() {
    var q = place.value.trim().toLowerCase().replace(/,.*$/, '');
    if (q.length < 2) { box.hidden = true; return; }
    load().then(function (d) {
      var home = (form.dataset.cc || '').toUpperCase(), starts = [], inside = [], mine = [];
      for (var i = 0; i < d.c.length && starts.length < 14; i++) {                // the list is biggest city first, so the first matches are the best ones
        var n = d.c[i][0].toLowerCase();
        if (n.indexOf(q) === 0) { if (home && d.c[i][1] === home) { mine.push(d.c[i]); } else { starts.push(d.c[i]); } } else if (inside.length < 4 && n.indexOf(q) > 0) { inside.push(d.c[i]); }
      }
      var list = mine.concat(starts, inside).slice(0, 8);                        // cities of the client's own country come first
      box.innerHTML = '';
      list.forEach(function (c) {
        var b = document.createElement('button'); b.type = 'button'; b.textContent = c[0] + ', ' + c[1] + '  (' + c[2] + ', ' + c[3] + ')';
        b.addEventListener('click', function () { choose(c); }); box.appendChild(b);
      });
      if (!list.length) { box.textContent = 'Not found. Use "My town is not in the list" below.'; }
      box.hidden = false;
    });
  }
  place.addEventListener('input', function () { f.lat.value = ''; f.lon.value = ''; f.tz.value = ''; picked.textContent = 'Choose your city from the list that appears.'; show(); });
  place.addEventListener('focus', function () { load(); });
  document.addEventListener('click', function (e) { if (!box.contains(e.target) && e.target !== place) { box.hidden = true; } });
  form.addEventListener('submit', function () {                                   // typed latitude, longitude and zone replace a missing list choice
    var lat = document.getElementById('astro-lat-m').value.trim(), lon = document.getElementById('astro-lon-m').value.trim(), tz = document.getElementById('astro-tz-m').value.trim();
    if (!f.lat.value && lat && lon && tz) { f.lat.value = lat.replace(',', '.'); f.lon.value = lon.replace(',', '.'); f.tz.value = tz; }
  });
  load();
})();
