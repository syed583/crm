/* The agent's call window: calls one client from the CRM and shows the call states.
   Needs callService.js and PeerJS. Settings come from #crm-call-panel (data attributes). */
(function () {
  "use strict";
  var box = document.getElementById("crm-call-panel");
  if (!box || !window.CrmCalls) { return; }
  var C = window.CrmCalls, NO_ANSWER_MS = 30000;
  var CLIENT_ID = box.getAttribute("data-client-id"), CSRF = box.getAttribute("data-csrf");
  var START_URL = box.getAttribute("data-start-url"), LOG_URL = box.getAttribute("data-log-url");

  function $(id) { return document.getElementById(id); }
  var cur = null;                            // the running call: { call, ctrl, stream, state, timeout, tick, t0 }
  var ready = false, busyStarting = false, shownResult = false;      // final: the last message shown is a call result, keep it on screen

  function show(text, kind) { var s = $("cc-state"); s.textContent = text; s.className = "cc-state " + (kind || ""); }
  function buttons(running) {
    $("cc-end").hidden = !running; $("cc-again").hidden = running; $("cc-again").disabled = !ready;
  }

  function report(outcome, seconds) {            // tell the CRM how the call ended (audit log); never blocks the call
    try {
      fetch(LOG_URL, { method: "POST", credentials: "same-origin", keepalive: true,
        headers: { "X-CSRFToken": CSRF, "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ client_id: CLIENT_ID, outcome: outcome, seconds: String(seconds || 0) }) });
    } catch (e) { /* ignore */ }
  }

  // Clean up everything and show the final message.
  function finish(text, kind, outcome) {
    if (!cur) { return; }
    var c = cur; cur = null;
    clearTimeout(c.timeout); clearInterval(c.tick);
    var wasConnected = c.state === "connected";
    if (c.watch) { c.watch.stop(); }
    if (c.ctrl && c.ctrl.open) { try { c.ctrl.send({ t: wasConnected ? "end" : "cancel" }); } catch (e) { /* ignore */ } }
    try { if (c.call) { c.call.close(); } } catch (e) { /* ignore */ }
    try { if (c.ctrl) { c.ctrl.close(); } } catch (e) { /* ignore */ }
    if (c.stream) { c.stream.getTracks().forEach(function (t) { t.stop(); }); }
    $("cc-audio").srcObject = null;
    shownResult = true; show(text, kind); buttons(false);
    report(outcome || (wasConnected ? "connected" : "cancelled"), wasConnected ? Math.floor((Date.now() - c.t0) / 1000) : 0);
  }

  async function startCall() {
    if (cur || busyStarting || !ready) { return; }
    busyStarting = true; shownResult = false; buttons(true); show("Connecting...", "");
    var info;
    try {
      var r = await fetch(START_URL, { method: "POST", credentials: "same-origin",
        headers: { "X-CSRFToken": CSRF, "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams({ client_id: CLIENT_ID }) });
      info = await r.json();
      if (!r.ok || !info.ok) { busyStarting = false; buttons(false); show(info && info.message || "The CRM refused this call.", "error"); return; }
    } catch (e) { busyStarting = false; buttons(false); show("Could not reach the CRM. Check the connection.", "error"); return; }
    var stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }                 // microphone asked only now
    catch (e) { busyStarting = false; buttons(false); show(C.micMessage(e), "error"); report("failed", 0); return; }
    busyStarting = false;
    var c = cur = { call: null, ctrl: null, stream: stream, state: "connecting", timeout: null, tick: null, t0: 0 };
    var target = info.peerId, p = session.peer;
    if (!p || p.destroyed || p.disconnected) { finish("Cannot reach the call server. Try again in a moment.", "error", "failed"); return; }

    // Control channel: carries "ringing", "declined", "busy" from the client.
    c.ctrl = p.connect(target, { reliable: true });
    c.ctrl.on("data", function (d) {
      if (cur !== c || !d) { return; }
      if (d.t === "ringing" && c.state === "connecting") { c.state = "ringing"; show("Ringing...", ""); }
      if (d.t === "declined") { finish("The client declined the call.", "", "declined"); }
      if (d.t === "busy") { finish("The client is busy on another call.", "", "busy"); }
      if (d.t === "end" && (c.state === "connected" || c.state === "answered")) { finish("Ended", "", "connected"); }
    });
    c.ctrl.on("close", function () { if (cur === c && c.state !== "connected") { finish("Ended", "", "cancelled"); } });

    // The audio call. The caller name is shown on the client's ring screen.
    c.call = p.call(target, stream, { metadata: { callerName: info.callerName } });
    c.call.on("stream", function (remote) {
      // The client answered. Only when the audio path is really open does it count as connected (see watchIce).
      if (cur !== c || c.watch) { return; }
      clearTimeout(c.timeout); c.state = "answered"; show("Connecting audio...", "");
      var a = $("cc-audio"); a.srcObject = remote; C.playRemote(a, $("cc-sound"));
      c.watch = C.watchIce(c.call.peerConnection, {
        onUp: function () {
          if (cur !== c) { return; }
          c.state = "connected"; c.t0 = Date.now(); C.playRemote(a, $("cc-sound"));
          show("Connected 00:00", "ok");
          c.tick = setInterval(function () { show("Connected " + C.fmt(Math.floor((Date.now() - c.t0) / 1000)), "ok"); }, 500);
        },
        onDown: function (why) { if (cur === c) { finish(C.iceMessage(why), "error", c.state === "connected" ? "connected" : "failed"); } }
      });
    });
    c.call.on("close", function () { if (cur === c) { finish("Ended", "", c.state === "connected" ? "connected" : "cancelled"); } });
    c.call.on("error", function (err) { if (cur === c) { finish("Call error: " + (err && err.message || err), "error", "failed"); } });
    c.timeout = setTimeout(function () { if (cur === c && c.state !== "connected" && c.state !== "answered") { finish("No answer.", "", "no_answer"); } }, NO_ANSWER_MS);
  }

  // The agent window's own peer: its address can be random, only the client's is fixed.
  var session = new C.PeerSession({
    iceServers: C.parseIce(box.getAttribute("data-ice")),
    peerId: "crm-staff-" + Math.random().toString(36).slice(2, 12) + Math.random().toString(36).slice(2, 8),
    onStatus: function (kind) {
      ready = kind === "ready"; $("cc-again").disabled = !ready || !!cur;
      if (cur || busyStarting || shownResult) { return; }
      if (kind === "connecting") { show("Connecting...", ""); }
      if (kind === "offline") { show("Offline. Reconnecting...", "error"); }
      if (kind === "ready") { show("Ready", ""); }
    },
    onReady: function () { if (!cur && !box.getAttribute("data-started")) { box.setAttribute("data-started", "1"); startCall(); } },
    onError: function (err) {
      if (cur) {
        var gone = err && err.type === "peer-unavailable";
        // The audio goes straight between the two browsers: once connected, losing the call server for a moment does not end the call.
        if (!gone && cur.state === "connected") { return; }
        finish(gone ? "User is offline or not reachable." : C.peerMessage(err), "error", gone ? "offline" : "failed");
      }
      else if (err && err.type === "library") { show(C.peerMessage(err), "error"); }
    }
  });

  $("cc-end").addEventListener("click", function () { finish("Ended", "", cur && cur.state === "connected" ? "connected" : "cancelled"); });
  $("cc-again").addEventListener("click", startCall);
  $("cc-sound").addEventListener("click", function () { C.playRemote($("cc-audio"), $("cc-sound")); });
  $("cc-close").addEventListener("click", function () { window.close(); });
  window.addEventListener("beforeunload", function (e) { if (cur) { e.preventDefault(); e.returnValue = ""; } });
  window.addEventListener("pagehide", function () { if (cur) { finish("Ended", "", cur.state === "connected" ? "connected" : "cancelled"); } session.stop(); });
  buttons(false); show("Connecting...", ""); session.start();
})();
