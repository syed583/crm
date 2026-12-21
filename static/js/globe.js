/* The login-country globe: a 3D world that turns, with a glowing pillar on every country people log in from and a light that runs from each of them to our office.
   Plain canvas, no library, no outside request: the outlines come from /static/data/world-110m.json (Natural Earth, public domain).
   Needs: <canvas id="globe">, <script id="lc-data" type="application/json">, and data-world / data-home on the canvas. */
(function () {
  'use strict';
  var canvas = document.getElementById('globe');
  if (!canvas) { return; }
  var wait = document.getElementById('globe-wait'); if (wait) { wait.hidden = true; }
  var ctx = canvas.getContext('2d');
  var data = JSON.parse(document.getElementById('lc-data').textContent);
  var home = JSON.parse(canvas.dataset.home || '{"lat":25.2,"lon":55.3,"name":""}');
  var still = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var D2R = Math.PI / 180;
  var world = null, byCode = {}, hot = {}, maxN = 1;
  var lon0 = 20, lat0 = 22, zoom = 1, spin = !still, lastTouch = 0, dragging = false, hover = null, picked = null, tip = document.getElementById('globe-tip');
  var W = 0, H = 0, R = 0, cx = 0, cy = 0, dpr = 1;
  var stars = [];

  data.forEach(function (r) { hot[r.code] = r; if (r.logins + r.failed > maxN) { maxN = r.logins + r.failed; } });

  function size() {
    var box = canvas.getBoundingClientRect();
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    W = Math.max(280, Math.round(box.width)); H = Math.max(280, Math.round(box.height));
    canvas.width = W * dpr; canvas.height = H * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    cx = W / 2; cy = H / 2; R = Math.min(W, H) * 0.40 * zoom;
    stars = [];
    for (var i = 0; i < 140; i++) { stars.push({ x: Math.random() * W, y: Math.random() * H, r: Math.random() * 1.3 + .2, p: Math.random() * 6.28 }); }
  }

  /* ---- maths: a point on the ball, turned by lon0 / lat0, seen from the front ---- */
  function vec(lat, lon) {
    var p = lat * D2R, l = (lon - lon0) * D2R, p0 = lat0 * D2R;
    var cp = Math.cos(p), sp = Math.sin(p), c0 = Math.cos(p0), s0 = Math.sin(p0), cl = Math.cos(l);
    return [cp * Math.sin(l), c0 * sp - s0 * cp * cl, s0 * sp + c0 * cp * cl];       // x right, y up, z towards us
  }
  function toScreen(v, h) { var k = R * (1 + (h || 0)); return [cx + v[0] * k, cy - v[1] * k]; }
  function unit(lat, lon) {                                                          // fixed (not turned) vector, for the arcs
    var p = lat * D2R, l = lon * D2R; return [Math.cos(p) * Math.sin(l), Math.sin(p), Math.cos(p) * Math.cos(l)];
  }
  function turn(u) {                                                                 // the same turn as vec(), for an arbitrary unit vector
    var lat = Math.asin(Math.max(-1, Math.min(1, u[1]))) / D2R, lon = Math.atan2(u[0], u[2]) / D2R;
    return vec(lat, lon);
  }
  function inverse(px, py) {
    var x = (px - cx) / R, y = (cy - py) / R, rho = Math.sqrt(x * x + y * y);
    if (rho > 1) { return null; }
    var c = Math.asin(rho), p0 = lat0 * D2R, sc = Math.sin(c), cc = Math.cos(c);
    var lat = rho === 0 ? lat0 : Math.asin(cc * Math.sin(p0) + y * sc * Math.cos(p0) / rho) / D2R;
    var lon = lon0 + Math.atan2(x * sc, rho * Math.cos(p0) * cc - y * Math.sin(p0) * sc) / D2R;
    return [lat, ((lon + 540) % 360) - 180];
  }
  function lerpColor(stops, t) {
    var n = stops.length - 1, i = Math.min(n - 1, Math.floor(t * n)), f = t * n - i, a = stops[i], b = stops[i + 1];
    return 'rgb(' + Math.round(a[0] + (b[0] - a[0]) * f) + ',' + Math.round(a[1] + (b[1] - a[1]) * f) + ',' + Math.round(a[2] + (b[2] - a[2]) * f) + ')';
  }
  var HEAT = [[56, 189, 248], [129, 140, 248], [217, 70, 239], [251, 113, 133], [251, 191, 36]];
  function heat(code) { var r = hot[code]; return r ? lerpColor(HEAT, Math.min(1, Math.log(1 + r.logins + r.failed) / Math.log(1 + maxN))) : null; }

  /* ---- drawing ---- */
  function ringPath(ring) {
    var started = false;
    for (var i = 0; i < ring.length; i++) {
      var v = vec(ring[i][1], ring[i][0]), x = v[0], y = v[1];
      if (v[2] < 0) { var m = Math.sqrt(x * x + y * y) || 1; x /= m; y /= m; }       // behind the ball: pressed onto the edge
      var px = cx + x * R, py = cy - y * R;
      if (!started) { ctx.moveTo(px, py); started = true; } else { ctx.lineTo(px, py); }
    }
    ctx.closePath();
  }
  function anyFront(ring) {                                                          // is any corner of this outline on the side facing us
    for (var i = 0; i < ring.length; i++) { if (vec(ring[i][1], ring[i][0])[2] > 0) { return true; } }
    return false;
  }

  function drawBall(t) {
    // sky and stars
    for (var i = 0; i < stars.length; i++) {
      var s = stars[i], a = 0.35 + 0.35 * Math.sin(t / 900 + s.p);
      ctx.fillStyle = 'rgba(255,255,255,' + a.toFixed(2) + ')'; ctx.fillRect(s.x, s.y, s.r, s.r);
    }
    // glow around the ball
    var g = ctx.createRadialGradient(cx, cy, R * 0.95, cx, cy, R * 1.35);
    g.addColorStop(0, 'rgba(99,102,241,.55)'); g.addColorStop(.45, 'rgba(34,211,238,.16)'); g.addColorStop(1, 'rgba(34,211,238,0)');
    ctx.fillStyle = g; ctx.beginPath(); ctx.arc(cx, cy, R * 1.35, 0, 6.2832); ctx.fill();
    // the sea: a ball lit from the top left
    var sea = ctx.createRadialGradient(cx - R * .38, cy - R * .42, R * .08, cx, cy, R);
    sea.addColorStop(0, '#2b4fb8'); sea.addColorStop(.55, '#142a73'); sea.addColorStop(1, '#070d2e');
    ctx.fillStyle = sea; ctx.beginPath(); ctx.arc(cx, cy, R, 0, 6.2832); ctx.fill();
    // lines of latitude and longitude
    ctx.lineWidth = 1; ctx.strokeStyle = 'rgba(148,163,255,.14)';
    for (var lat = -60; lat <= 60; lat += 30) { line(function (k) { return [lat, -180 + k * 360 / 72]; }, 73); }
    for (var lon = -180; lon < 180; lon += 30) { line(function (k) { return [-90 + k * 180 / 36, lon]; }, 37); }
  }
  function line(fn, n) {
    var pen = false; ctx.beginPath();
    for (var k = 0; k < n; k++) {
      var p = fn(k), v = vec(p[0], p[1]);
      if (v[2] <= 0) { pen = false; continue; }
      var s = toScreen(v); if (!pen) { ctx.moveTo(s[0], s[1]); pen = true; } else { ctx.lineTo(s[0], s[1]); }
    }
    ctx.stroke();
  }

  function drawLand(t) {
    ctx.save(); ctx.beginPath(); ctx.arc(cx, cy, R, 0, 6.2832); ctx.clip();
    for (var i = 0; i < world.countries.length; i++) {
      var c = world.countries[i], colour = heat(c.c), isHover = hover === c.c || picked === c.c, drawn = false;
      ctx.beginPath();
      for (var p = 0; p < c.p.length; p++) {
        if (!anyFront(c.p[p][0])) { continue; }
        drawn = true;
        for (var r = 0; r < c.p[p].length; r++) { ringPath(c.p[p][r]); }
      }
      if (!drawn) { continue; }
      ctx.fillStyle = colour || 'rgba(120,150,230,.30)';
      if (colour) { ctx.globalAlpha = isHover ? 1 : 0.88; }
      ctx.fill('evenodd'); ctx.globalAlpha = 1;
      ctx.lineWidth = isHover ? 1.8 : 0.7; ctx.strokeStyle = isHover ? '#fff' : (colour ? 'rgba(255,255,255,.55)' : 'rgba(186,200,255,.38)'); ctx.stroke();
    }
    // light from the top left and shade at the edge, so it looks round
    var sh = ctx.createRadialGradient(cx - R * .35, cy - R * .4, R * .2, cx, cy, R * 1.02);
    sh.addColorStop(0, 'rgba(255,255,255,.14)'); sh.addColorStop(.6, 'rgba(0,0,0,0)'); sh.addColorStop(1, 'rgba(2,6,30,.62)');
    ctx.fillStyle = sh; ctx.beginPath(); ctx.arc(cx, cy, R, 0, 6.2832); ctx.fill();
    ctx.restore();
    ctx.lineWidth = 1.2; ctx.strokeStyle = 'rgba(165,180,252,.55)'; ctx.beginPath(); ctx.arc(cx, cy, R, 0, 6.2832); ctx.stroke();
  }

  function where(code) {
    if (world.points[code]) { return { lat: world.points[code][0], lon: world.points[code][1] }; }
    var c = byCode[code]; return c ? { lat: c.lat, lon: c.lon } : null;
  }

  function drawPillars(t) {
    var list = data.slice().sort(function (a, b) { return (a.logins + a.failed) - (b.logins + b.failed); });     // the small ones first, so the tall ones are drawn over
    list.forEach(function (r) {
      var w = where(r.code); if (!w) { return; }
      var v = vec(w.lat, w.lon); if (v[2] < 0.02) { return; }
      var n = r.logins + r.failed, h = 0.05 + 0.34 * Math.log(1 + n) / Math.log(1 + maxN);
      var a = toScreen(v, 0), b = toScreen(v, h), c = heat(r.code) || '#fff', open = r.failed > r.logins;
      var grd = ctx.createLinearGradient(a[0], a[1], b[0], b[1]); grd.addColorStop(0, c); grd.addColorStop(1, 'rgba(255,255,255,.95)');
      ctx.lineCap = 'round'; ctx.strokeStyle = grd; ctx.lineWidth = 3; ctx.shadowColor = c; ctx.shadowBlur = 14;
      ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke(); ctx.shadowBlur = 0;
      ctx.fillStyle = open ? '#fb7185' : '#fff'; ctx.beginPath(); ctx.arc(b[0], b[1], 3.2, 0, 6.2832); ctx.fill();
      if (!still) {                                                                  // a ring that spreads and fades at the foot
        var ph = ((t / 1600) + r.code.charCodeAt(0) * 0.13) % 1;
        ctx.strokeStyle = open ? 'rgba(251,113,133,' + (1 - ph).toFixed(2) + ')' : 'rgba(255,255,255,' + (0.8 * (1 - ph)).toFixed(2) + ')'; ctx.lineWidth = 1.4;
        ctx.beginPath(); ctx.ellipse(a[0], a[1], 4 + 16 * ph, (4 + 16 * ph) * Math.max(.35, v[2]), 0, 0, 6.2832); ctx.stroke();
      }
    });
  }

  function drawArcs(t) {
    var h = unit(home.lat, home.lon);
    data.slice().sort(function (a, b) { return (b.logins + b.failed) - (a.logins + a.failed); }).slice(0, 14).forEach(function (r, idx) {
      var w = where(r.code); if (!w || r.code === home.code) { return; }
      var u = unit(w.lat, w.lon), dot = Math.max(-1, Math.min(1, u[0] * h[0] + u[1] * h[1] + u[2] * h[2])), ang = Math.acos(dot), sn = Math.sin(ang);
      if (ang < 0.05) { return; }
      var pts = [], steps = 48;
      for (var k = 0; k <= steps; k++) {
        var f = k / steps, a = Math.sin((1 - f) * ang) / sn, b = Math.sin(f * ang) / sn;
        var p = [a * u[0] + b * h[0], a * u[1] + b * h[1], a * u[2] + b * h[2]], lift = 0.06 + 0.30 * Math.sin(Math.PI * f) * Math.min(1, ang / 1.6 + 0.2);
        var v = turn(p), s = toScreen(v, lift), sx = (s[0] - cx) / R, sy = (cy - s[1]) / R;
        pts.push({ x: s[0], y: s[1], ok: v[2] > 0 || sx * sx + sy * sy > 1 });
      }
      var col = heat(r.code) || '#a5b4fc';
      ctx.lineWidth = 1.4; ctx.strokeStyle = col; ctx.globalAlpha = 0.42; ctx.beginPath();
      var pen = false;
      pts.forEach(function (q) { if (!q.ok) { pen = false; return; } if (!pen) { ctx.moveTo(q.x, q.y); pen = true; } else { ctx.lineTo(q.x, q.y); } });
      ctx.stroke(); ctx.globalAlpha = 1;
      if (!still) {                                                                  // a bright spark runs along the arc
        var ph = ((t / 2600) + idx * 0.19) % 1, i = Math.floor(ph * steps), q = pts[i];
        if (q && q.ok) {
          ctx.shadowColor = col; ctx.shadowBlur = 16; ctx.fillStyle = '#fff'; ctx.beginPath(); ctx.arc(q.x, q.y, 2.6, 0, 6.2832); ctx.fill(); ctx.shadowBlur = 0;
          for (var tail = 1; tail <= 6; tail++) {
            var tq = pts[i - tail]; if (!tq || !tq.ok) { break; }
            ctx.fillStyle = 'rgba(255,255,255,' + (0.5 - tail * 0.07).toFixed(2) + ')'; ctx.beginPath(); ctx.arc(tq.x, tq.y, 2 - tail * 0.2, 0, 6.2832); ctx.fill();
          }
        }
      }
    });
    var hv = vec(home.lat, home.lon);                                                  // our office
    if (hv[2] > 0) {
      var hp = toScreen(hv, 0.02), pulse = still ? 0 : (t / 1200) % 1;
      ctx.strokeStyle = 'rgba(250,204,21,' + (1 - pulse).toFixed(2) + ')'; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(hp[0], hp[1], 6 + pulse * 20, 0, 6.2832); ctx.stroke();
      ctx.fillStyle = '#facc15'; ctx.shadowColor = '#facc15'; ctx.shadowBlur = 18; ctx.beginPath(); ctx.arc(hp[0], hp[1], 5, 0, 6.2832); ctx.fill(); ctx.shadowBlur = 0;
      ctx.fillStyle = '#fff'; ctx.font = '600 11px Inter, system-ui, sans-serif'; ctx.fillText(home.name || 'Office', hp[0] + 10, hp[1] - 8);
    }
  }

  var prev = 0;
  function frame(t) {
    if (document.hidden) { requestAnimationFrame(frame); return; }
    var dt = Math.min(64, t - prev); prev = t;
    if (spin && !dragging && !picked && !hover && Date.now() - lastTouch > 2500) { lon0 = ((lon0 + dt * 0.008 + 540) % 360) - 180; }
    ctx.clearRect(0, 0, W, H);
    drawBall(t); drawLand(t); drawArcs(t); drawPillars(t);
    if (still && !dragging) { return; }
    requestAnimationFrame(frame);
  }
  function redraw() { if (still) { requestAnimationFrame(frame); } }

  /* ---- hit test: which country is under the mouse ---- */
  function inRing(ring, x, y) {
    var inside = false;
    for (var i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      var xi = ring[i][0], yi = ring[i][1], xj = ring[j][0], yj = ring[j][1];
      if (((yi > y) !== (yj > y)) && (x < (xj - xi) * (y - yi) / (yj - yi) + xi)) { inside = !inside; }
    }
    return inside;
  }
  function countryAt(lat, lon) {
    for (var i = 0; i < world.countries.length; i++) {
      var c = world.countries[i];
      for (var p = 0; p < c.p.length; p++) {
        if (inRing(c.p[p][0], lon, lat)) {
          var hole = false;
          for (var r = 1; r < c.p[p].length; r++) { if (inRing(c.p[p][r], lon, lat)) { hole = true; } }
          if (!hole) { return c; }
        }
      }
    }
    return null;
  }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (m) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[m]; }); }
  function showTip(c, ev) {
    if (!tip) { return; }
    if (!c) { tip.hidden = true; return; }
    var r = hot[c.c], box = canvas.getBoundingClientRect();
    tip.innerHTML = '<b>' + esc(c.n) + '</b>' + (r ? '<br>' + r.logins + ' logins · ' + r.failed + ' failed<br>' + r.ips + ' IP address' + (r.ips === 1 ? '' : 'es') : '<br><span style="opacity:.7">no logins</span>');
    tip.style.left = Math.min(box.width - 190, ev.clientX - box.left + 14) + 'px'; tip.style.top = Math.max(4, ev.clientY - box.top + 14) + 'px'; tip.hidden = false;
  }

  /* ---- mouse, finger and the buttons ---- */
  var last = null;
  canvas.addEventListener('pointerdown', function (e) { dragging = true; last = [e.clientX, e.clientY]; lastTouch = Date.now(); canvas.setPointerCapture(e.pointerId); canvas.classList.add('grab'); });
  canvas.addEventListener('pointermove', function (e) {
    lastTouch = Date.now();
    if (dragging && last) {
      lon0 -= (e.clientX - last[0]) * 0.3 / zoom; lat0 = Math.max(-75, Math.min(75, lat0 + (e.clientY - last[1]) * 0.3 / zoom)); last = [e.clientX, e.clientY]; redraw(); return;
    }
    var box = canvas.getBoundingClientRect(), ll = inverse(e.clientX - box.left, e.clientY - box.top), c = ll ? countryAt(ll[0], ll[1]) : null;
    hover = c ? c.c : null; showTip(c, e); canvas.style.cursor = c ? 'pointer' : 'grab'; redraw();
  });
  canvas.addEventListener('pointerup', function (e) {
    var moved = last && Math.abs(e.clientX - last[0]) + Math.abs(e.clientY - last[1]) > 3;
    dragging = false; last = null; canvas.classList.remove('grab');
    if (!moved && hover) { pick(hover, false); }
  });
  canvas.addEventListener('pointerleave', function () { hover = null; dragging = false; showTip(null); redraw(); });

  var anim = 0;
  function pick(code, rotate) {
    picked = picked === code && !rotate ? null : code;
    document.querySelectorAll('#lc-table tr[data-code]').forEach(function (tr) { tr.classList.toggle('picked', tr.dataset.code === picked); });
    if (picked && rotate) {                                                          // turn the ball to that country
      var w = where(picked); if (!w) { return; }
      var fromLon = lon0, fromLat = lat0, dl = ((w.lon - lon0 + 540) % 360) - 180, t0 = performance.now(); cancelAnimationFrame(anim);
      (function step(now) {
        var k = Math.min(1, (now - t0) / 900), e = 1 - Math.pow(1 - k, 3);
        lon0 = fromLon + dl * e; lat0 = fromLat + (Math.max(-60, Math.min(60, w.lat)) - fromLat) * e; redraw();
        if (k < 1) { anim = requestAnimationFrame(step); }
      })(t0);
    }
  }
  document.addEventListener('click', function (e) {                                  // one listener for the table: the page refreshes its rows
    var tr = e.target.closest && e.target.closest('#lc-table tr[data-code]');
    if (tr) { pick(tr.dataset.code, true); }
  });
  var bind = function (id, fn) { var el = document.getElementById(id); if (el) { el.addEventListener('click', fn); } };
  bind('globe-in', function () { zoom = Math.min(2.2, zoom * 1.2); size(); redraw(); });
  bind('globe-out', function () { zoom = Math.max(0.7, zoom / 1.2); size(); redraw(); });
  bind('globe-spin', function (e) { spin = !spin; e.currentTarget.textContent = spin ? 'Pause' : 'Turn'; });
  bind('globe-home', function () { lon0 = home.lon; lat0 = 22; zoom = 1; size(); redraw(); });
  window.addEventListener('resize', function () { size(); redraw(); });

  fetch(canvas.dataset.world, { credentials: 'same-origin' }).then(function (r) { return r.json(); }).then(function (j) {
    world = j; world.countries.forEach(function (c) { byCode[c.c] = c; });
    size();
    var top = data.length ? where(data[0].code) : null; if (top) { lon0 = top.lon; }
    document.body.classList.add('globe-ready');
    requestAnimationFrame(frame);
  }).catch(function () { var n = document.getElementById('globe-fail'); if (n) { n.hidden = false; } });
})();
