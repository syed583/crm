/* The agent's call window: calls one client from the CRM, shows the call states, and can ask the client to share their screen.
   Needs callService.js and PeerJS. Settings come from #crm-call-panel (data attributes). */
(function () {
  "use strict";
  var box = document.getElementById("crm-call-panel");
  if (!box || !window.CrmCalls) { return; }
  var C = window.CrmCalls, NO_ANSWER_MS = 30000;
  var CLIENT_ID = box.getAttribute("data-client-id"), CSRF = box.getAttribute("data-csrf");
  var START_URL = box.getAttribute("data-start-url"), LOG_URL = box.getAttribute("data-log-url"), NOTIFY_URL = box.getAttribute("data-notify-url");

  function $(id) { return document.getElementById(id); }
  var cur = null;                            // the running call: { call, ctrl, stream, state, target, timeout, tick, t0, watch, askedScreen }
  var ready = false, busyStarting = false, shownResult = false;      // shownResult: the last message shown is a call result, keep it on screen
  var screenCall = null, screenT0 = 0;       // the client's shared screen, while it is being shown
  var ringback = new C.Ringback();
  // Mute and hold (the buttons only show while the call is connected)
  var mic = new C.MicState({
    stream: function () { return cur && cur.stream; }, audio: $("cc-audio"),
    send: function (m) { if (cur && cur.ctrl && cur.ctrl.open) { try { cur.ctrl.send(m); } catch (e) { /* ignore */ } } },
    onChange: function (s) {
      $("cc-mute").textContent = s.muted ? "Unmute" : "Mute"; $("cc-mute").classList.toggle("on", s.muted);
      $("cc-hold").textContent = s.holdMine ? "Resume" : "Hold"; $("cc-hold").classList.toggle("on", s.holdMine);
      $("cc-line").textContent = s.line("The client");
    }
  });

  function show(text, kind) { var s = $("cc-state"); s.textContent = text; s.className = "cc-state " + (kind || ""); }
  function note(text) { $("cc-note").textContent = text || ""; }
  function buttons(running) {
    $("cc-end").hidden = !running; $("cc-again").hidden = running; $("cc-again").disabled = !ready;
    if (!running) { $("cc-screen").hidden = true; $("cc-live").hidden = true; }
  }

  function report(outcome, seconds) {            // tell the CRM how the call ended (audit log); never blocks the call
    try {
      fetch(LOG_URL, { method: "POST", credentials: "same-origin", keepalive: true,
        headers: { "X-CSRFToken": CSRF, "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ client_id: CLIENT_ID, outcome: outcome, seconds: String(seconds || 0) }) });
    } catch (e) { /* ignore */ }
  }

  // ---- The client's shared screen ----
  function stopView(tellClient) {
    var sc = screenCall; screenCall = null;
    if (sc) { try { sc.close(); } catch (e) { /* ignore */ } report("screen_shared", Math.floor((Date.now() - screenT0) / 1000)); }
    $("cc-video").srcObject = null; $("cc-screenbox").hidden = true; box.classList.remove("wide");
    if (tellClient && cur && cur.ctrl && cur.ctrl.open) { try { cur.ctrl.send({ t: "screen-stop" }); } catch (e) { /* ignore */ } }
    if (cur) { cur.askedScreen = false; $("cc-screen").disabled = false; $("cc-screen").hidden = cur.state !== "connected"; }
  }

  function askScreen() {
    var c = cur;
    if (!c || c.state !== "connected" || !c.ctrl || !c.ctrl.open) { note("The call is not connected yet."); return; }
    c.askedScreen = true; $("cc-screen").disabled = true;
    c.ctrl.send({ t: "screen-ask" });
    note("Asked the client to share their screen. Waiting for them to allow it...");
  }

  // The client sends their screen as a second call to this window. Accept it only when we asked, and only from this client.
  function onScreenCall(call) {
    var c = cur;
    if (!c || c.state !== "connected" || !c.askedScreen || call.peer !== c.target || screenCall || !(call.metadata && call.metadata.screen)) {
      try { call.close(); } catch (e) { /* ignore */ } return;
    }
    screenCall = call; screenT0 = Date.now();
    call.answer();                                            // we only receive, we send nothing back
    call.on("stream", function (s) {
      if (screenCall !== call) { return; }
      var v = $("cc-video"); v.srcObject = s; v.play().catch(function () { /* muted, so it is allowed */ });
      $("cc-screenbox").hidden = false; box.classList.add("wide"); note("You are seeing the client's screen.");
      try { if (window.outerWidth < 900) { window.resizeTo(Math.min(screen.availWidth, 1100), Math.min(screen.availHeight, 800)); } } catch (e) { /* not allowed */ }
    });
    call.on("close", function () { if (screenCall === call) { stopView(false); note("The client stopped sharing their screen."); } });
  }

  // Clean up everything and show the final message.
  function finish(text, kind, outcome) {
    if (!cur) { return; }
    var c = cur; stopView(false); mic.reset(); cur = null;
    ringback.stop();
    clearTimeout(c.timeout); clearInterval(c.tick); clearTimeout(c.retry); clearInterval(c.waitTick);
    var wasConnected = c.state === "connected";
    if (c.watch) { c.watch.stop(); }
    if (c.ctrl && c.ctrl.open) { try { c.ctrl.send({ t: wasConnected ? "end" : "cancel" }); } catch (e) { /* ignore */ } }
    try { if (c.call) { c.call.close(); } } catch (e) { /* ignore */ }
    try { if (c.ctrl) { c.ctrl.close(); } } catch (e) { /* ignore */ }
    if (c.stream) { c.stream.getTracks().forEach(function (t) { t.stop(); }); }
    $("cc-audio").srcObject = null; note("");
    shownResult = true; show(text, kind); buttons(false); $("cc-again").textContent = "Call again";
    report(outcome || (wasConnected ? "connected" : "cancelled"), wasConnected ? Math.floor((Date.now() - c.t0) / 1000) : 0);
  }

  async function startCall() {
    if (cur || busyStarting || !ready) { return; }
    C.unlockElement($("cc-audio")); C.mediaSession();
    ringback.unlock();                                         // inside the click, so the browser lets the ringback tone play
    busyStarting = true; shownResult = false; buttons(true); show("Connecting...", ""); note("");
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
    var c = cur = { call: null, ctrl: null, stream: stream, state: "connecting", target: info.peerId, info: info, timeout: null, tick: null, t0: 0, watch: null,
                    askedScreen: false, attempt: 0, pushed: false, sent: 0, waitUntil: 0, retry: null, waitTick: null };
    dial(c);
  }

  // One try to reach the client. Called again every 3 s while we wait for the client to open the CRM after a notification.
  function dial(c) {
    if (cur !== c) { return; }
    var n = ++c.attempt, p = session.peer, target = c.target;
    if (c.ctrl) { try { c.ctrl.close(); } catch (e) { /* ignore */ } c.ctrl = null; }
    if (c.call && c.state !== "answered" && c.state !== "connected") { try { c.call.close(); } catch (e) { /* ignore */ } c.call = null; }
    if (!p || p.destroyed || p.disconnected) { finish("Cannot reach the call server. Try again in a moment.", "error", "failed"); return; }
    var live = function () { return cur === c && n === c.attempt; };           // an older try must not touch the call

    // Control channel: carries "ringing", "declined", "busy" and the screen-share answers from the client.
    c.ctrl = p.connect(target, { reliable: true });
    c.ctrl.on("data", function (d) {
      if (!live() || !d) { return; }
      if (mic.onMessage(d)) { return; }
      if (d.t === "ringing" && (c.state === "connecting" || c.state === "waiting")) { c.state = "ringing"; show("Ringing...", ""); }
      if (d.t === "declined") { finish("The client declined the call.", "", "declined"); }
      if (d.t === "busy") { finish("The client is busy on another call.", "", "busy"); }
      if (d.t === "end" && (c.state === "connected" || c.state === "answered")) { finish("Ended", "", "connected"); }
      if (d.t === "screen-no") {
        c.askedScreen = false; $("cc-screen").disabled = false;
        note(d.why === "unsupported" ? "The client's browser cannot share the screen (phones usually cannot). Ask them to use a computer." : "The client did not allow screen sharing.");
      }
      if (d.t === "screen-stopped") { stopView(false); note("The client stopped sharing their screen."); }
    });
    c.ctrl.on("close", function () { if (live() && c.state !== "connected" && c.state !== "waiting" && c.state !== "answered") { finish("Ended", "", "cancelled"); } });

    // The audio call. The caller name is shown on the client's ring screen.
    c.call = p.call(target, c.stream, { metadata: { callerName: c.info.callerName } });
    c.state = c.state === "waiting" ? "connecting" : c.state;
    ringback.start();                                          // the caller hears ringing from the moment the call is placed
    c.call.on("stream", function (remote) {
      // The client answered. Only when the audio path is really open does it count as connected (see watchIce).
      if (!live() || c.watch) { return; }
      clearInterval(c.waitTick); ringback.stop(); clearTimeout(c.timeout); c.state = "answered"; show("Connecting audio...", "");
      var a = $("cc-audio"); a.srcObject = remote; C.playRemote(a, $("cc-sound"));
      c.watch = C.watchIce(c.call.peerConnection, {
        onUp: function () {
          if (cur !== c) { return; }
          c.state = "connected"; c.t0 = Date.now(); C.playRemote(a, $("cc-sound"));
          show("Connected 00:00", "ok"); $("cc-screen").hidden = false; $("cc-live").hidden = false;
          c.tick = setInterval(function () { show("Connected " + C.fmt(Math.floor((Date.now() - c.t0) / 1000)), "ok"); }, 500);
        },
        onDown: function (why) { if (cur === c) { finish(C.iceMessage(why), "error", c.state === "connected" ? "connected" : "failed"); } }
      });
    });
    c.call.on("close", function () { if (live()) { finish("Ended", "", c.state === "connected" ? "connected" : "cancelled"); } });
    c.call.on("error", function (err) { if (live()) { finish("Call error: " + (err && err.message || err), "error", "failed"); } });
    clearTimeout(c.timeout);
    c.timeout = setTimeout(function () { if (live() && (c.state === "connecting" || c.state === "ringing")) { finish("No answer.", "", "no_answer"); } }, NO_ANSWER_MS);
  }

  // The client is not registered (CRM closed). Ask the CRM to send them a "calling" notification, then keep trying for a minute.
  async function offline(c) {
    if (cur !== c || c.state === "answered" || c.state === "connected") { return; }
    if (!c.pushed) {
      c.pushed = true; clearTimeout(c.timeout);
      try {
        var r = await fetch(NOTIFY_URL, { method: "POST", credentials: "same-origin",
          headers: { "X-CSRFToken": CSRF, "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams({ client_id: CLIENT_ID }) });
        c.sent = (await r.json()).sent || 0;
      } catch (e) { c.sent = 0; }
      if (cur !== c) { return; }
      if (!c.sent) { finish("User is offline or not reachable. They have not turned on call notifications.", "error", "offline"); return; }
      c.waitUntil = Date.now() + 60000; c.pushAt = Date.now(); c.pushes = 1;
      c.waitTick = setInterval(function () {
        if (cur !== c || c.state !== "waiting") { return; }
        show("Offline. Notification sent. Waiting for the client to open the CRM... " + Math.max(0, Math.round((c.waitUntil - Date.now()) / 1000)) + " s", "");
      }, 500);
    }
    if (!c.sent) { finish("User is offline or not reachable.", "error", "offline"); return; }
    ringback.stop(); c.state = "waiting";
    if (Date.now() > c.waitUntil) { finish("The client did not open the CRM in time. A notification was sent.", "", "offline"); return; }
    // Ring again: a repeated notification plays its sound and vibration again, about every 9 seconds, like a phone that keeps ringing.
    if (Date.now() - c.pushAt > 9000 && c.pushes < 6) {
      c.pushAt = Date.now(); c.pushes++;
      try {
        fetch(NOTIFY_URL, { method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": CSRF, "Content-Type": "application/x-www-form-urlencoded" },
          body: new URLSearchParams({ client_id: CLIENT_ID, again: "1" }) });
      } catch (e) { /* ignore */ }
    }
    clearTimeout(c.retry); c.retry = setTimeout(function () { dial(c); }, 3000);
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
      if (kind === "ready") { show("Ready. Press Call.", ""); }
    },
    onCall: onScreenCall,
    onError: function (err) {
      if (cur) {
        var gone = err && err.type === "peer-unavailable";
        if (gone) { offline(cur); return; }
        // The audio goes straight between the two browsers: once connected, losing the call server for a moment does not end the call.
        if (cur.state === "connected") { return; }
        finish(C.peerMessage(err), "error", "failed");
      }
      else if (err && err.type === "library") { show(C.peerMessage(err), "error"); }
    }
  });

  $("cc-end").addEventListener("click", function () { finish("Ended", "", cur && cur.state === "connected" ? "connected" : "cancelled"); });
  $("cc-again").addEventListener("click", startCall);
  $("cc-screen").addEventListener("click", askScreen);
  $("cc-mute").addEventListener("click", function () { mic.toggleMute(); });
  $("cc-hold").addEventListener("click", function () { mic.toggleHold(); });
  $("cc-stopview").addEventListener("click", function () { stopView(true); note("You stopped viewing the client's screen."); });
  $("cc-fs").addEventListener("click", function () { var v = $("cc-video"); if (v.requestFullscreen) { v.requestFullscreen(); } });
  $("cc-sound").addEventListener("click", function () { C.playRemote($("cc-audio"), $("cc-sound")); });
  $("cc-close").addEventListener("click", function () { window.close(); });
  window.addEventListener("beforeunload", function (e) { if (cur) { e.preventDefault(); e.returnValue = ""; } });
  window.addEventListener("pagehide", function () { if (cur) { finish("Ended", "", cur.state === "connected" ? "connected" : "cancelled"); } session.stop(); });
  buttons(false); show("Connecting...", ""); session.start();
})();
