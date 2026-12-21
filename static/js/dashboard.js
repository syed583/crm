/* The client Dashboard: the Real / Demo switch, the live figures of the top strip, the market-hours bubbles and the balance chart.
   Live numbers come from /client/accounts/live.json (every 10 s), today's result and the chart from /client/dashboard.json. Plain JS, no library. */
(function () {
  'use strict';
  var root = document.getElementById('dash');
  if (!root) { return; }
  var kind = root.dataset.kind || 'real', range = '1w', live = null, chart = null;
  var $ = function (id) { return document.getElementById(id); };
  var rows = Array.prototype.slice.call(document.querySelectorAll('.drow'));

  function money(n, plus) {
    if (n === null || n === undefined || isNaN(n)) { return '-'; }
    var s = Math.abs(n).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return (n < 0 ? '-' : (plus && n > 0 ? '+' : '')) + '$' + s;
  }
  function num(n) { return (n === null || n === undefined) ? '-' : Number(n).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  function tone(el, n) { el.classList.remove('up', 'down'); if (n > 0) { el.classList.add('up'); } else if (n < 0) { el.classList.add('down'); } }

  /* ---- the Real / Demo switch ---- */
  function showKind() {
    var shown = 0;
    rows.forEach(function (r) { var on = r.dataset.kind === kind; r.hidden = !on; if (on) { shown++; } });
    var empty = $('dash-empty'); if (empty) { empty.hidden = shown > 0; }
    document.querySelectorAll('.dash-seg button').forEach(function (b) { b.classList.toggle('on', b.dataset.kind === kind); });
    $('dh-count').textContent = shown + (shown === 1 ? ' account' : ' accounts');
    paintHero(); loadChart();
  }
  document.querySelectorAll('.dash-seg button').forEach(function (b) { b.addEventListener('click', function () { kind = b.dataset.kind; showKind(); }); });

  /* ---- the top strip, from the live accounts of the chosen kind ---- */
  function paintHero() {
    if (!live) { return; }
    var list = live.accounts.filter(function (a) { return !a.error && (a.demo ? 'demo' : 'real') === kind; });
    var sum = function (k) { return list.reduce(function (t, a) { return t + (a[k] || 0); }, 0); };
    var equity = sum('equity'), margin = sum('margin');
    $('dh-equity').textContent = money(equity); $('dh-equity2').textContent = money(equity);
    $('dh-balance').textContent = money(sum('balance')); $('dh-credit').textContent = money(sum('credit')); $('dh-free').textContent = list.length ? money(sum('margin_free')) : '-';
    $('dh-level').textContent = margin > 0 ? (100 * equity / margin).toFixed(1) + '%' : '-';
  }
  function tickLive() {
    if (document.hidden) { setTimeout(tickLive, 10000); return; }
    fetch(root.dataset.live, { credentials: 'same-origin' }).then(function (r) { return r.json(); }).then(function (d) {
      live = d;
      d.accounts.forEach(function (a) {
        var c = document.querySelector('[data-account="' + a.id + '"]'); if (!c || a.error) { return; }
        c.querySelector('.lv-balance').textContent = num(a.balance); c.querySelector('.lv-credit').textContent = num(a.credit); c.querySelector('.lv-equity').textContent = num(a.equity);
        var fl = c.querySelector('.lv-floating'); fl.textContent = num(a.floating); fl.className = 'lv-floating ' + (a.floating < 0 ? 'down' : (a.floating > 0 ? 'up' : ''));
        var p = c.querySelector('.lv-pos'); p.textContent = a.positions.length; p.className = 'lv-pos';
      });
      var s = $('lv-home-stamp'); if (s) { s.textContent = 'Live from MT5, updated ' + d.at + ' (every 10 seconds).'; }
      paintHero();
    }).catch(function () {}).then(function () { setTimeout(tickLive, 10000); });
  }

  /* ---- market sessions: 8:00 to 17:00 local time, Monday to Friday, each in its own time zone (so summer time is right) ---- */
  var SESSIONS = [{ n: 'Sydney', tz: 'Australia/Sydney' }, { n: 'Tokyo', tz: 'Asia/Tokyo' }, { n: 'London', tz: 'Europe/London' }, { n: 'New York', tz: 'America/New_York' }];
  var fmts = {};
  function open_(tz, t) {
    var f = fmts[tz] || (fmts[tz] = new Intl.DateTimeFormat('en-US', { timeZone: tz, weekday: 'short', hour: 'numeric', minute: 'numeric', hourCycle: 'h23' }));
    var p = {}; f.formatToParts(new Date(t)).forEach(function (x) { p[x.type] = x.value; });
    var m = (+p.hour) * 60 + (+p.minute);
    return p.weekday !== 'Sat' && p.weekday !== 'Sun' && m >= 480 && m < 1020;
  }
  function span(min) { var h = Math.floor(min / 60), m = min % 60; return (h ? h + 'h ' : '') + m + 'm'; }
  function paintSessions() {
    var now = Date.now(), box = $('dash-sessions'); if (!box) { return; }
    box.innerHTML = '';
    SESSIONS.forEach(function (s) {
      var isOpen = open_(s.tz, now), k = 0, txt;
      if (isOpen) { while (k < 1440 && open_(s.tz, now - (k + 1) * 60000)) { k++; } txt = 'opened ' + span(k + 1) + ' ago'; }
      else { while (k < 10080 && !open_(s.tz, now + (k + 1) * 60000)) { k++; } txt = 'opens in ' + span(k + 1); }
      var el = document.createElement('span'); el.className = 'dsess ' + (isOpen ? 'open' : 'closed');
      el.innerHTML = '<i></i><b></b> <em></em>'; el.querySelector('b').textContent = s.n; el.querySelector('em').textContent = txt; box.appendChild(el);
    });
  }

  /* ---- the balance chart ---- */
  var svg = $('perf-svg'), tip = $('perf-tip'), NS = 'http://www.w3.org/2000/svg';
  function el(name, attrs) { var e = document.createElementNS(NS, name); for (var k in attrs) { e.setAttribute(k, attrs[k]); } return e; }
  function short(n) { var a = Math.abs(n), s = a >= 1e6 ? (a / 1e6).toFixed(1) + 'M' : (a >= 1e4 ? (a / 1e3).toFixed(0) + 'k' : (a >= 1e3 ? (a / 1e3).toFixed(1) + 'k' : a.toFixed(a < 10 && a % 1 ? 1 : 0))); return (n < 0 ? '-$' : '$') + s; }
  function when(t) { var d = new Date(t * 1000); return range === '1d' ? d.toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : d.toLocaleDateString([], { day: 'numeric', month: 'short', year: 'numeric' }); }
  function draw() {
    svg.innerHTML = '';
    var data = chart && chart.series ? chart.series : [], empty = $('perf-empty');
    empty.hidden = data.length > 0; if (!data.length) { return; }
    var box = $('perf-chart').getBoundingClientRect(), W = Math.max(280, box.width), H = 270, L = 56, R = 12, T = 12, B = 30;
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H); svg.setAttribute('width', W); svg.setAttribute('height', H);
    var vs = data.map(function (p) { return p[1]; }), lo = Math.min.apply(null, vs), hi = Math.max.apply(null, vs);
    if (hi === lo) { hi += 1; lo -= 1; } var pad = (hi - lo) * 0.12, floor = lo >= 0; hi += pad; lo -= pad; if (floor && lo < 0) { lo = 0; }
    var x = function (i) { return L + (W - L - R) * (data.length === 1 ? 1 : i / (data.length - 1)); }, y = function (v) { return T + (H - T - B) * (1 - (v - lo) / (hi - lo)); };
    var defs = el('defs', {}), g = el('linearGradient', { id: 'pg', x1: 0, y1: 0, x2: 0, y2: 1 });
    g.appendChild(el('stop', { offset: '0%', 'stop-color': '#3b9bff', 'stop-opacity': '.45' })); g.appendChild(el('stop', { offset: '100%', 'stop-color': '#3b9bff', 'stop-opacity': '0' })); defs.appendChild(g); svg.appendChild(defs);
    for (var i = 0; i <= 4; i++) {
      var v = lo + (hi - lo) * i / 4, yy = y(v);
      svg.appendChild(el('line', { x1: L, x2: W - R, y1: yy, y2: yy, stroke: 'rgba(255,255,255,.07)' }));
      var t = el('text', { x: L - 8, y: yy + 4, 'text-anchor': 'end', fill: '#8b93b5', 'font-size': 11 }); t.textContent = short(v); svg.appendChild(t);
    }
    var pts = data.map(function (p, i) { return x(i).toFixed(1) + ',' + y(p[1]).toFixed(1); });
    svg.appendChild(el('polygon', { points: pts.join(' ') + ' ' + x(data.length - 1).toFixed(1) + ',' + (H - B) + ' ' + L + ',' + (H - B), fill: 'url(#pg)' }));
    svg.appendChild(el('polyline', { points: pts.join(' '), fill: 'none', stroke: '#4aa8ff', 'stroke-width': 2.4, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }));
    var a = el('text', { x: L, y: H - 8, fill: '#8b93b5', 'font-size': 11 }); a.textContent = 'Start'; svg.appendChild(a);
    var b = el('text', { x: W - R, y: H - 8, fill: '#8b93b5', 'font-size': 11, 'text-anchor': 'end' }); b.textContent = 'Now'; svg.appendChild(b);
    var cross = el('line', { y1: T, y2: H - B, stroke: 'rgba(255,255,255,.35)', 'stroke-dasharray': '3 3', visibility: 'hidden' }), dot = el('circle', { r: 4.5, fill: '#fff', stroke: '#4aa8ff', 'stroke-width': 2, visibility: 'hidden' });
    svg.appendChild(cross); svg.appendChild(dot);
    svg.onmousemove = function (e) {
      var r = svg.getBoundingClientRect(), px = (e.clientX - r.left) * (W / r.width), i = Math.round((px - L) / (W - L - R) * (data.length - 1));
      i = Math.max(0, Math.min(data.length - 1, i)); var p = data[i];
      cross.setAttribute('x1', x(i)); cross.setAttribute('x2', x(i)); cross.setAttribute('visibility', 'visible'); dot.setAttribute('cx', x(i)); dot.setAttribute('cy', y(p[1])); dot.setAttribute('visibility', 'visible');
      tip.textContent = when(p[0]) + '  ' + money(p[1]); tip.hidden = false; tip.style.left = Math.min(r.width - 170, Math.max(4, x(i) / W * r.width - 70)) + 'px'; tip.style.top = Math.max(0, y(p[1]) / H * r.height - 42) + 'px';
    };
    svg.onmouseleave = function () { cross.setAttribute('visibility', 'hidden'); dot.setAttribute('visibility', 'hidden'); tip.hidden = true; };
  }
  function paintNumbers() {
    var s = chart && chart.series ? chart.series : [], vs = s.map(function (p) { return p[1]; });
    var today = chart ? chart.today : 0, pct = chart ? chart.today_pct : null, t = $('dh-today'), tp = $('dh-today-pct');
    t.textContent = chart && s.length ? money(today, true) : '-'; tone(t, today); tp.textContent = pct === null || pct === undefined || !s.length ? '' : (pct > 0 ? '+' : '') + pct.toFixed(2) + '%'; tp.className = today < 0 ? 'down' : 'up';
    var last = vs.length ? vs[vs.length - 1] : 0, first = vs.length ? vs[0] : 0, hi = vs.length ? Math.max.apply(null, vs) : 0, lo = vs.length ? Math.min.apply(null, vs) : 0, ch = last - first;
    $('perf-balance').textContent = money(last); var badge = $('perf-badge'); badge.textContent = (first > 0 ? ((ch >= 0 ? '+' : '') + (100 * ch / first).toFixed(2) + '%') : '-'); badge.className = ch < 0 ? 'down' : 'up'; badge.hidden = first <= 0;
    $('pf-high').textContent = money(hi); $('pf-low').textContent = money(lo); $('pf-range').textContent = money(hi - lo); var c = $('pf-change'); c.textContent = money(ch, true); tone(c, ch);
  }
  function loadChart() {
    fetch(root.dataset.json + '?kind=' + kind + '&range=' + range, { credentials: 'same-origin' }).then(function (r) { return r.json(); }).then(function (d) {
      if (d.kind !== kind || d.range !== range) { return; }                          // an older answer: the switch moved on
      chart = d; paintNumbers(); draw();
    }).catch(function () {});
  }
  document.querySelectorAll('#perf-range button').forEach(function (b) {
    b.addEventListener('click', function () { range = b.dataset.r; document.querySelectorAll('#perf-range button').forEach(function (x) { x.classList.toggle('on', x === b); }); loadChart(); });
  });
  var timer = 0; window.addEventListener('resize', function () { clearTimeout(timer); timer = setTimeout(draw, 120); });

  paintSessions(); setInterval(paintSessions, 60000);
  showKind(); tickLive(); setInterval(function () { if (!document.hidden) { loadChart(); } }, 60000);
})();
