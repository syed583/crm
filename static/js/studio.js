/* Studio look: the layers that CSS cannot draw by itself (see css/studio.css).
   - builds the fog, god-ray, light and colour-grade layers
   - a small particle system (floating dust motes) on one canvas
   - an HDRI-style light that follows the pointer over the panels
   - the "Studio" switch in the top bar (remembered in this browser)
   It does nothing but draw: no data is read, nothing is sent anywhere. */
(function () {
  'use strict';
  var KEY = 'studioFx', root = document.documentElement;
  function stored() { try { return localStorage.getItem(KEY) !== 'off'; } catch (e) { return true; } }
  function store(v) { try { localStorage.setItem(KEY, v ? 'on' : 'off'); } catch (e) {} }
  var on = stored();
  root.classList.toggle('studio', on);

  var reduce = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
  var small = window.matchMedia && matchMedia('(max-width: 760px)').matches;

  /* ---------- the layers ---------- */
  var fx = document.createElement('div'); fx.id = 'studio-fx'; fx.setAttribute('aria-hidden', 'true');
  fx.innerHTML = '<div class="fx-spot"></div><div class="fx-rays"></div><div class="fx-fog far"></div><div class="fx-fog mid"></div><div class="fx-fog near"></div><canvas class="fx-dust"></canvas>';
  var grade = document.createElement('div'); grade.id = 'studio-grade'; grade.setAttribute('aria-hidden', 'true');
  grade.innerHTML = '<i class="g-tone"></i><i class="g-vig"></i><i class="g-grain"></i>';
  function mount() { document.body.appendChild(fx); document.body.appendChild(grade); startDust(); addSwitch(); }

  /* ---------- the pointer light ---------- */
  var PANEL = '.card,.tile,.kpi,.box,.acct,.ib-tile,.offer-card,.strategy,.table-wrap,.auth-card';
  var spot, lastEvt = null, raf = 0, hot = null, px = 0.5, py = 0.4;
  function unlight(el) { el.style.removeProperty('--mx'); el.style.removeProperty('--my'); }
  function applyLight() {
    raf = 0; var e = lastEvt; if (!e || !on) return;
    px = e.clientX / window.innerWidth; py = e.clientY / window.innerHeight;
    if (spot) spot.style.transform = 'translate3d(' + (e.clientX - 450) + 'px,' + (e.clientY - 450) + 'px,0)';
    var el = e.target && e.target.closest ? e.target.closest(PANEL) : null;
    if (el) {
      var r = el.getBoundingClientRect();
      el.style.setProperty('--mx', (e.clientX - r.left) + 'px'); el.style.setProperty('--my', (e.clientY - r.top) + 'px');
      if (hot && hot !== el) unlight(hot);
      hot = el;
    } else if (hot) { unlight(hot); hot = null; }
  }
  if (!reduce && !('ontouchstart' in window)) {
    window.addEventListener('pointermove', function (e) { lastEvt = e; if (!raf) raf = requestAnimationFrame(applyLight); }, { passive: true });
  }

  /* ---------- the particle system ---------- */
  var canvas, ctx, W = 0, H = 0, dpr = 1, parts = [], sprites = [], running = false, last = 0, t0 = 0;
  var COLOURS = ['99,102,241', '34,211,238', '236,72,153', '245,158,11', '255,255,255'];
  function sprite(rgb) {
    var c = document.createElement('canvas'); c.width = c.height = 64; var g = c.getContext('2d');
    var gr = g.createRadialGradient(32, 32, 0, 32, 32, 32);
    gr.addColorStop(0, 'rgba(255,255,255,.95)'); gr.addColorStop(.28, 'rgba(' + rgb + ',.60)'); gr.addColorStop(1, 'rgba(' + rgb + ',0)');
    g.fillStyle = gr; g.fillRect(0, 0, 64, 64); return c;
  }
  function spawn(first) {
    return { x: Math.random() * W, y: first ? Math.random() * H : H + 30, z: .2 + Math.random() * .8, ph: Math.random() * 6.283, tw: .6 + Math.random() * 1.6, s: Math.floor(Math.random() * sprites.length) };
  }
  function size() {
    if (!canvas) return;
    dpr = Math.min(window.devicePixelRatio || 1, 1.5); W = window.innerWidth; H = window.innerHeight;
    canvas.width = Math.round(W * dpr); canvas.height = Math.round(H * dpr);
    var want = Math.min(90, Math.round(W * H / 20000));
    while (parts.length < want) parts.push(spawn(true));
    parts.length = Math.min(parts.length, want);
  }
  function frame(ts) {
    if (!running) return;
    requestAnimationFrame(frame);
    if (ts - last < 33) return;                                   // about 30 frames a second is plenty for slow dust
    var dt = Math.min((ts - last) / 1000, .1); last = ts; var t = (ts - t0) / 1000;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0); ctx.clearRect(0, 0, W, H);
    for (var i = 0; i < parts.length; i++) {
      var p = parts[i];
      p.y -= (5 + p.z * 16) * dt; p.x += Math.sin(t * .35 + p.ph) * (4 + p.z * 8) * dt;
      if (p.y < -30 || p.x < -40 || p.x > W + 40) { parts[i] = p = spawn(false); }
      var r = 4 + p.z * 10, a = (.22 + .55 * p.z) * (.62 + .38 * Math.sin(t * p.tw + p.ph));
      var x = p.x + (px - .5) * p.z * 46, y = p.y + (py - .5) * p.z * 30;
      ctx.globalAlpha = a; ctx.drawImage(sprites[p.s], x - r, y - r, r * 2, r * 2);
    }
    ctx.globalAlpha = 1;
  }
  function run() { if (running || !canvas || !on || reduce || small) return; running = true; last = 0; t0 = performance.now(); requestAnimationFrame(frame); }
  function halt() { running = false; }
  function startDust() {
    spot = fx.querySelector('.fx-spot'); canvas = fx.querySelector('canvas');
    if (!canvas.getContext || reduce || small) return;
    ctx = canvas.getContext('2d'); sprites = COLOURS.map(sprite); size(); run();
    var timer; window.addEventListener('resize', function () { clearTimeout(timer); timer = setTimeout(size, 200); });
    document.addEventListener('visibilitychange', function () { if (document.hidden) halt(); else run(); });
  }

  /* ---------- the switch ---------- */
  function addSwitch() {
    var host = document.querySelector('.top-right') || document.querySelector('.public-bar > div:last-child') || document.querySelector('.public-bar');
    if (!host) return;
    var b = document.createElement('button'); b.type = 'button'; b.className = 'btn small-btn fx-toggle';
    b.title = 'Switch the studio lighting, fog and particles on or off';
    function paint() { b.setAttribute('aria-pressed', on ? 'true' : 'false'); b.innerHTML = '<span class="dot"></span>Studio'; }
    b.addEventListener('click', function () {
      on = !on; store(on); root.classList.toggle('studio', on);
      if (on) run(); else { halt(); if (hot) { unlight(hot); hot = null; } }
      paint();
    });
    paint(); host.insertBefore(b, host.firstChild);
  }

  if (document.body) mount(); else document.addEventListener('DOMContentLoaded', mount);
})();
