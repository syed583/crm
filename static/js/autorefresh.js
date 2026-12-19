/* Keeps every page up to date while it is on screen.
   - Looks again at the page's own address every `data-live-every` seconds (default 30), only while the tab is visible; a hidden tab stops, and
     looks at once when it is shown again after being away longer than the wait.
   - Nothing is redrawn that did not change: each block of the page, and each table row (found by data-key, else its first cell), is compared
     with the new copy and only the blocks and rows that differ are replaced. A form being filled in, an open window or a focused field is never
     disturbed: the look is skipped until you are done.
   - A page can ask to be left alone with an element marked data-live-off, a block with data-live-skip is never redrawn, and a page with its own
     refresh (live P/L, support thread) is marked data-live-off. A page that needs a slower pace sets data-live-every on an element.
   - Waits longer (up to four times) while nothing changes, and starts again at the short wait when something does. One request at a time. */
(function (root) {
  "use strict";

  /* Which rows to leave, replace, add or remove. old/new are lists of {key, html}. Pure function so it can be tested without a page. */
  function planRows(oldRows, newRows) {
    var oldByKey = {}, i, ops = {replace: [], add: [], remove: [], order: false};
    oldRows.forEach(function (r) { oldByKey[r.key] = r; });
    var seen = {};
    newRows.forEach(function (r, n) {
      seen[r.key] = true;
      var o = oldByKey[r.key];
      if (!o) { ops.add.push(n); } else if (o.html !== r.html) { ops.replace.push(n); }
    });
    oldRows.forEach(function (r) { if (!seen[r.key]) { ops.remove.push(r.key); } });
    var keptOld = oldRows.filter(function (r) { return seen[r.key]; }).map(function (r) { return r.key; });
    var keptNew = newRows.filter(function (r) { return oldByKey[r.key]; }).map(function (r) { return r.key; });
    ops.order = keptOld.join("\u0001") !== keptNew.join("\u0001");
    return ops;
  }

  function nextWait(base, current, changed) {
    return changed ? base : Math.min(current * 1.5, base * 4);
  }

  var api = {planRows: planRows, nextWait: nextWait};
  if (typeof module !== "undefined" && module.exports) { module.exports = api; }
  if (typeof document === "undefined") { return; }
  root.CRMLive = api;

  var main = document.querySelector("main");
  if (!main || document.querySelector("[data-live-off]")) { return; }
  var everyEl = document.querySelector("[data-live-every]");
  var base = Math.max(10, parseInt(everyEl && everyEl.dataset.liveEvery, 10) || 30) * 1000;
  var wait = base, timer = null, busy = false, lastLook = Date.now(), dirty = false;

  document.addEventListener("input", function (e) { if (main.contains(e.target) && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) { dirty = true; } });
  document.addEventListener("change", function (e) { if (main.contains(e.target) && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) { dirty = true; } });

  function busyWithUser() {
    var a = document.activeElement;
    if (a && main.contains(a) && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName) && a.type !== "checkbox" && a.type !== "button") { return true; }
    if (dirty) { return true; }
    if (document.querySelector("dialog[open], .modal.open, [aria-modal=true]")) { return true; }
    if (window.getSelection && String(window.getSelection()).length) { return true; }
    return false;
  }

  /* the HTML of a node with the one thing that changes on every drawing (the form token) taken out, so it does not count as a change */
  function same(el) {
    var c = el.cloneNode(true);
    c.querySelectorAll("input[name=csrfmiddlewaretoken]").forEach(function (i) { i.removeAttribute("value"); });
    c.querySelectorAll("[data-live-ignore]").forEach(function (i) { i.textContent = ""; });         // filled in by the page's own script after drawing
    return c.outerHTML;
  }

  function blocks(root_) {
    return Array.prototype.filter.call(root_.children, function (el) { return !el.matches("footer, script, style, .messages"); });
  }

  function rowsOf(table) {
    var body = table.tBodies[0];
    if (!body) { return null; }
    return Array.prototype.map.call(body.rows, function (tr) {
      var first = tr.cells[0] ? tr.cells[0].textContent.trim() : "";
      return {key: tr.dataset.key || tr.id || (first + "|" + (tr.cells[1] ? tr.cells[1].textContent.trim().slice(0, 40) : "")), html: same(tr), el: tr};
    });
  }

  function patchTable(oldT, newT) {
    var o = rowsOf(oldT), n = rowsOf(newT);
    if (!o || !n) { return false; }
    var unique = function (rows) { var seen = {}; return rows.every(function (r) { if (seen[r.key]) { return false; } seen[r.key] = true; return true; }); };
    if (!unique(o) || !unique(n)) { return false; }                      // two rows that look alike: no way to tell them apart, so draw the table again
    var plan = planRows(o, n), body = oldT.tBodies[0];
    if (plan.order) { return false; }
    var oldByKey = {}; o.forEach(function (r) { oldByKey[r.key] = r; });
    plan.remove.forEach(function (k) { oldByKey[k].el.remove(); });
    plan.replace.forEach(function (idx) { var r = n[idx]; oldByKey[r.key].el.replaceWith(document.importNode(r.el, true)); });
    plan.add.forEach(function (idx) {
      var node = document.importNode(n[idx].el, true), after = null;
      for (var j = idx + 1; j < n.length && !after; j++) {                // the next row that is already on the page (so a total row at the bottom stays at the bottom)
        var next = oldByKey[n[j].key];
        if (next && next.el.isConnected) { after = next; }
      }
      if (after) { body.insertBefore(node, after.el); } else { body.appendChild(node); }
      oldByKey[n[idx].key] = {key: n[idx].key, el: node};
    });
    var foot = [oldT.tFoot, newT.tFoot];
    if (foot[0] && foot[1] && same(foot[0]) !== same(foot[1])) { foot[0].replaceWith(document.importNode(foot[1], true)); }
    var head = [oldT.tHead, newT.tHead];
    if (head[0] && head[1] && same(head[0]) !== same(head[1])) { head[0].replaceWith(document.importNode(head[1], true)); }
    return true;
  }

  function patch(oldB, newB) {
    if (oldB.hasAttribute("data-live-skip") || oldB.querySelector("[data-live-skip]")) { return false; }
    if (same(oldB) === same(newB)) { return false; }
    var ot = oldB.querySelectorAll("table"), nt = newB.querySelectorAll("table");
    if (oldB.tagName !== "TABLE" && ot.length && ot.length === nt.length) {
      var shell = function (b) { var c = b.cloneNode(true); c.querySelectorAll("table").forEach(function (t) { t.replaceWith(document.createElement("table")); }); return c.outerHTML; };
      if (shell(oldB) === shell(newB)) {
        var ok = true;
        ot.forEach(function (t, i) { if (same(t) !== same(nt[i]) && !patchTable(t, nt[i])) { t.replaceWith(document.importNode(nt[i], true)); } });
        return ok;
      }
    }
    oldB.replaceWith(document.importNode(newB, true));
    return true;
  }

  function look() {
    if (busy || document.hidden) { return schedule(); }
    if (busyWithUser()) { return schedule(); }
    busy = true; lastLook = Date.now();
    fetch(location.href, {credentials: "same-origin", headers: {"X-Live-Refresh": "1"}, cache: "no-store"}).then(function (r) {
      var type = r.headers.get("content-type") || "";
      if (!r.ok || r.redirected || type.indexOf("text/html") < 0) { return null; }
      return r.text();
    }).then(function (html) {
      if (!html) { return false; }
      var doc = new DOMParser().parseFromString(html, "text/html"), fresh = doc.querySelector("main");
      if (!fresh || busyWithUser()) { return false; }
      var a = blocks(main), b = blocks(fresh), changed = false;
      if (a.length !== b.length) { return false; }                       // the page's shape changed: leave it, the next visit gets it
      var work = function () {
        for (var i = 0; i < a.length; i++) { if (a[i].isConnected && patch(a[i], b[i])) { changed = true; } }
        if (changed) { document.dispatchEvent(new CustomEvent("live:applied")); }
        wait = nextWait(base, wait, changed);
      };
      (window.requestIdleCallback || function (f) { setTimeout(f, 0); })(work);
      return true;
    }).catch(function () { return false; }).then(function () { busy = false; schedule(); });
  }

  function schedule() { clearTimeout(timer); timer = setTimeout(look, wait); }
  api.lookNow = look;                                         // for the tests of the page

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { clearTimeout(timer); return; }
    if (Date.now() - lastLook > wait) { look(); } else { schedule(); }
  });
  schedule();
})(typeof window !== "undefined" ? window : this);
