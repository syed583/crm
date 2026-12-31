/* Incoming calls inside the client's CRM pages: ring screen, answer / decline, call timer, missed call.
   Needs callService.js and PeerJS. The client's call address comes from the page (#crm-call-root). */
(function () {
  "use strict";
  var rootEl = document.getElementById("crm-call-root");
  if (!rootEl || !window.CrmCalls) { return; }
  var RING_TIMEOUT_MS = 35000;               // stop ringing after this long
  var C = window.CrmCalls;

  var incoming = null;                       // { call, name, timer } while ringing
  var active = null;                         // { call, stream, tick } while talking
  var audioCtx = null, ringTimer = null, vibTimer = null, titleTimer = null, baseTitle = document.title;

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) { e.className = cls; } if (text) { e.textContent = text; } return e; }

  // ---- UI (built here so no page needs extra markup) ----
  // Small status pill at the bottom left: tells the client (and you) whether this page can receive calls. Tap it to try again.
  var dot = el("div", "cc-chip off"); dot.setAttribute("role", "status");
  var dotText = el("span", "cc-chip-text", "Calls: connecting..."); dot.appendChild(el("span", "cc-pip")); dot.appendChild(dotText);
  document.body.appendChild(dot);
  var lastProblem = "", isReady = false;
  function paint(kind, text) {
    isReady = kind === "ready";
    if (isReady) { lastProblem = ""; }
    var msg = isReady ? "Calls: Ready to receive calls" : (lastProblem ? "Cannot receive calls: " + lastProblem : "Calls: " + text);
    dot.className = "cc-chip " + (isReady ? "on" : (lastProblem ? "err" : "wait")); dotText.textContent = msg;
    if (window.console) { console.info("[calls] " + msg); }
  }
  dot.addEventListener("click", function () { if (!isReady) { lastProblem = ""; paint("connecting", "Connecting..."); session.start(); } });
  var toast = el("div", "cc-toast"); toast.setAttribute("role", "status"); document.body.appendChild(toast);
  var audio = el("audio"); audio.autoplay = true; audio.setAttribute("playsinline", ""); document.body.appendChild(audio);

  var ring = el("div", "cc-overlay"); ring.hidden = true;
  var ringPulse = el("div", "cc-pulse"), ringWho = el("div", "cc-who"), ringWhat = el("div", "cc-what", "Incoming call");
  var ringActions = el("div", "cc-actions"), declineBtn = el("button", "cc-btn cc-decline", "Decline"), answerBtn = el("button", "cc-btn cc-answer", "Answer");
  declineBtn.type = answerBtn.type = "button";
  ringActions.appendChild(declineBtn); ringActions.appendChild(answerBtn);
  [ringPulse, ringWhat, ringWho, ringActions].forEach(function (n) { ring.appendChild(n); });
  document.body.appendChild(ring);

  var talk = el("div", "cc-overlay"); talk.hidden = true;
  var talkWho = el("div", "cc-who"), talkTimer = el("div", "cc-timer", "Connecting..."), endBtn = el("button", "cc-btn cc-decline", "End");
  endBtn.type = "button";
  var soundBtn = el("button", "cc-btn cc-sound", "Tap to hear"); soundBtn.type = "button"; soundBtn.hidden = true;     // shown only if the browser blocks sound
  [talkWho, talkTimer, soundBtn, endBtn].forEach(function (n) { talk.appendChild(n); });
  document.body.appendChild(talk);

  var toastTimer = null;
  function notify(text, kind) {
    toast.textContent = text; toast.className = "cc-toast show " + (kind || "info");
    clearTimeout(toastTimer); toastTimer = setTimeout(function () { toast.className = "cc-toast"; }, 9000);
  }

  // ---- Ringtone (Web Audio) and vibration ----
  function unlockAudio() {
    if (!audioCtx) { var AC = window.AudioContext || window.webkitAudioContext; if (AC) { audioCtx = new AC(); } }
    if (audioCtx && audioCtx.state === "suspended") { audioCtx.resume(); }
  }
  document.addEventListener("pointerdown", unlockAudio);     // browsers allow sound only after a tap on the page
  document.addEventListener("keydown", unlockAudio);
  function beep() {
    if (!audioCtx) { return; }
    if (audioCtx.state === "suspended") { audioCtx.resume(); }
    var t = audioCtx.currentTime;
    [0, 0.25].forEach(function (d, i) {
      var o = audioCtx.createOscillator(), g = audioCtx.createGain();
      o.type = "sine"; o.frequency.value = i ? 880 : 660;
      g.gain.setValueAtTime(0.0001, t + d);
      g.gain.exponentialRampToValueAtTime(0.25, t + d + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t + d + 0.2);
      o.connect(g); g.connect(audioCtx.destination); o.start(t + d); o.stop(t + d + 0.22);
    });
  }
  function startRing(name) {
    stopRing(); beep(); ringTimer = setInterval(beep, 1500);
    if (navigator.vibrate) { navigator.vibrate([500, 300]); vibTimer = setInterval(function () { navigator.vibrate([500, 300]); }, 800); }
    var on = false; titleTimer = setInterval(function () { on = !on; document.title = on ? name + " is calling..." : baseTitle; }, 900);
    try { window.focus(); } catch (e) { /* not allowed */ }
  }
  function stopRing() {
    clearInterval(ringTimer); clearInterval(vibTimer); clearInterval(titleTimer); ringTimer = vibTimer = titleTimer = null;
    document.title = baseTitle;
    if (navigator.vibrate) { navigator.vibrate(0); }
  }

  // ---- Peer session ----
  var session = new C.PeerSession({
    peerId: rootEl.getAttribute("data-peer-id"),
    iceServers: C.parseIce(rootEl.getAttribute("data-ice")),
    onStatus: function (kind, text) { paint(kind, text); },
    onError: function (err) {
      // It retries by itself; the pill keeps the reason on screen meanwhile.
      lastProblem = C.peerMessage(err); paint("offline", "Offline");
    },
    onCall: onCall,
    onConnection: function (conn) {
      session.track(conn);
      conn.on("open", function () {
        if (incoming && incoming.call.peer === conn.peer) { conn.send({ t: "ringing" }); }
        else if (incoming || active) { conn.send({ t: "busy" }); }
      });
      conn.on("data", function (d) {
        if (!d) { return; }
        if (d.t === "cancel" && incoming && incoming.call.peer === conn.peer) { missed(); }
        if (d.t === "end" && active && active.call.peer === conn.peer) { endActive("The call ended."); }
      });
      conn.on("close", function () { if (incoming && incoming.call.peer === conn.peer) { missed(); } });
    }
  });

  // ---- Incoming call ----
  function onCall(call) {
    if (incoming || active) { session.send(call.peer, { t: "busy" }); call.close(); return; }
    var name = String((call.metadata && call.metadata.callerName) || "Your broker").slice(0, 60);
    incoming = { call: call, name: name, timer: setTimeout(function () { missed(); }, RING_TIMEOUT_MS) };
    call.on("close", function () { if (incoming && incoming.call === call) { missed(); } });
    call.on("error", function () { if (incoming && incoming.call === call) { missed(); } });
    ringWho.textContent = name + " is calling"; ring.hidden = false; notify("");
    startRing(name); session.send(call.peer, { t: "ringing" });
  }

  function missed() {
    if (!incoming) { return; }
    var name = incoming.name; clearTimeout(incoming.timer);
    try { incoming.call.close(); } catch (e) { /* ignore */ }
    incoming = null; stopRing(); ring.hidden = true;
    notify("Missed call from " + name + ".", "warn");
  }

  function decline() {
    if (!incoming) { return; }
    var call = incoming.call; clearTimeout(incoming.timer); incoming = null;
    session.send(call.peer, { t: "declined" });
    try { call.close(); } catch (e) { /* ignore */ }
    stopRing(); ring.hidden = true;
  }

  async function answer() {
    if (!incoming) { return; }
    var call = incoming.call, name = incoming.name;
    clearTimeout(incoming.timer); stopRing();
    var stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }               // microphone asked only now
    catch (e) {
      incoming = null; ring.hidden = true; session.send(call.peer, { t: "declined" }); try { call.close(); } catch (x) { /* ignore */ }
      notify(C.micMessage(e), "error"); return;
    }
    if (!incoming || incoming.call !== call) { stream.getTracks().forEach(function (t) { t.stop(); }); return; }   // caller hung up meanwhile
    incoming = null; ring.hidden = true;
    var a = active = { call: call, stream: stream, tick: null, watch: null };
    talkWho.textContent = name; talkTimer.textContent = "Connecting..."; talk.hidden = false;
    call.answer(stream);
    call.on("stream", function (remote) { audio.srcObject = remote; C.playRemote(audio, soundBtn); });
    // The timer starts only when the audio path between the two networks is really open.
    a.watch = C.watchIce(call.peerConnection, {
      onUp: function () {
        if (active !== a) { return; }
        var t0 = Date.now(); talkTimer.textContent = "00:00"; C.playRemote(audio, soundBtn);
        a.tick = setInterval(function () { talkTimer.textContent = C.fmt(Math.floor((Date.now() - t0) / 1000)); }, 500);
      },
      onDown: function (why) { if (active === a) { endActive(C.iceMessage(why)); } }
    });
    call.on("close", function () { endActive("The call ended."); });
    call.on("error", function (err) { endActive("Call error: " + (err && err.message || err)); });
  }

  function endActive(msg) {
    if (!active) { return; }
    var a = active; active = null; clearInterval(a.tick); if (a.watch) { a.watch.stop(); }
    a.stream.getTracks().forEach(function (t) { t.stop(); });
    audio.srcObject = null;
    session.send(a.call.peer, { t: "end" });
    try { a.call.close(); } catch (e) { /* ignore */ }
    talk.hidden = true; notify(msg || "The call ended.", "info");
  }

  answerBtn.addEventListener("click", answer);
  declineBtn.addEventListener("click", decline);
  endBtn.addEventListener("click", function () { endActive("The call ended."); });
  soundBtn.addEventListener("click", function () { C.playRemote(audio, soundBtn); });
  // Leaving the page ends a running call: ask first.
  window.addEventListener("beforeunload", function (e) { if (active) { e.preventDefault(); e.returnValue = ""; } });
  window.addEventListener("pagehide", function () { if (active) { session.send(active.call.peer, { t: "end" }); } session.stop(); });

  session.start();
})();
