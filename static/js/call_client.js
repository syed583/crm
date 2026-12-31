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
  var lastProblem = "", isReady = false, soundOn = false, lastKind = "connecting", lastText = "Connecting...", pushHint = "";
  function paint(kind, text) {
    lastKind = kind; lastText = text;
    isReady = kind === "ready";
    if (isReady) { lastProblem = ""; }
    // The browser keeps the ringtone silent until the person has touched the page once: say so instead of ringing silently.
    var msg = isReady ? "Calls: Ready to receive calls" + (soundOn ? "" : " (tap anywhere on the page once to turn the ringtone on)") + (pushHint ? " · " + pushHint : "")
                      : (lastProblem ? "Cannot receive calls: " + lastProblem : "Calls: " + text);
    dot.className = "cc-chip " + (isReady ? (soundOn ? "on" : "wait") : (lastProblem ? "err" : "wait")); dotText.textContent = msg;
    if (window.console) { console.info("[calls] " + msg); }
  }
  dot.addEventListener("click", function () { if (!isReady) { lastProblem = ""; paint("connecting", "Connecting..."); session.start(); } });
  var pushBtn = el("button", "cc-chip-btn", "Turn on call notifications"); pushBtn.type = "button"; pushBtn.hidden = true; dot.appendChild(pushBtn);
  var toast = el("div", "cc-toast"); toast.setAttribute("role", "status"); document.body.appendChild(toast);
  var audio = el("audio"); audio.autoplay = true; audio.setAttribute("playsinline", ""); document.body.appendChild(audio);

  var ring = el("div", "cc-overlay"); ring.hidden = true;
  var ringPulse = el("div", "cc-pulse"), ringWho = el("div", "cc-who"), ringWhat = el("div", "cc-what", "Incoming call");
  var ringActions = el("div", "cc-actions"), declineBtn = el("button", "cc-btn cc-decline", "Decline"), answerBtn = el("button", "cc-btn cc-answer", "Answer");
  declineBtn.type = answerBtn.type = "button";
  ringActions.appendChild(declineBtn); ringActions.appendChild(answerBtn);
  var ringHint = el("div", "cc-what", "Tap the screen once to hear the ringtone"); ringHint.hidden = true;
  [ringPulse, ringWhat, ringWho, ringHint, ringActions].forEach(function (n) { ring.appendChild(n); });
  document.body.appendChild(ring);

  var talk = el("div", "cc-overlay"); talk.hidden = true;
  var talkWho = el("div", "cc-who"), talkTimer = el("div", "cc-timer", "Connecting..."), endBtn = el("button", "cc-btn cc-decline", "End");
  endBtn.type = "button";
  var soundBtn = el("button", "cc-btn cc-sound", "Tap to hear"); soundBtn.type = "button"; soundBtn.hidden = true;     // shown only if the browser blocks sound
  var minBtn = el("button", "cc-btn cc-quiet", "Minimise"); minBtn.type = "button";           // shrinks the call to a bar so the CRM can be used
  // Request from the agent to share the screen. Nothing is shared until the person presses the button and picks a screen in the browser.
  var shareBox = el("div", "cc-sharebox"); shareBox.hidden = true;
  var shareText = el("div", "cc-sharetext"), shareRow = el("div", "cc-actions");
  var shareYes = el("button", "cc-btn cc-answer", "Share my screen"), shareNo = el("button", "cc-btn cc-decline", "Not now");
  shareYes.type = shareNo.type = "button"; shareRow.appendChild(shareNo); shareRow.appendChild(shareYes);
  shareBox.appendChild(shareText); shareBox.appendChild(shareRow);
  var muteBtn = el("button", "cc-btn cc-quiet", "Mute"), holdBtn = el("button", "cc-btn cc-quiet", "Hold"); muteBtn.type = holdBtn.type = "button";
  var talkRow = el("div", "cc-talkrow"); talkRow.appendChild(muteBtn); talkRow.appendChild(holdBtn);
  var talkLine = el("div", "cc-line-big");
  [talkWho, talkTimer, talkLine, talkRow, shareBox, soundBtn, minBtn, endBtn].forEach(function (n) { talk.appendChild(n); });
  document.body.appendChild(talk);

  // The call as a thin bar at the top: the client can look at the CRM while the agent guides them.
  var bar = el("div", "cc-bar"); bar.hidden = true;
  var barWho = el("span", "cc-bar-who"), barTimer = el("span", "cc-bar-timer", "Connecting..."), barShare = el("span", "cc-bar-share", "Sharing your screen");
  var barLine = el("span", "cc-bar-line");
  var barMute = el("button", "cc-bar-btn", "Mute"), barHold = el("button", "cc-bar-btn", "Hold");
  var barStop = el("button", "cc-bar-btn", "Stop sharing"), barOpen = el("button", "cc-bar-btn", "Open"), barEnd = el("button", "cc-bar-btn cc-bar-end", "End");
  barShare.hidden = barStop.hidden = true; barStop.type = barOpen.type = barEnd.type = barMute.type = barHold.type = "button";
  [barWho, barTimer, barLine, barShare, barMute, barHold, barStop, barOpen, barEnd].forEach(function (n) { bar.appendChild(n); });
  // Mute and hold, like a phone (see MicState in callService.js)
  var mic = new C.MicState({
    stream: function () { return active && active.stream; }, audio: audio,
    send: function (m) { if (active) { session.send(active.call.peer, m); } },
    onChange: function (s) {
      var line = s.line("The agent");
      muteBtn.textContent = barMute.textContent = s.muted ? "Unmute" : "Mute"; holdBtn.textContent = barHold.textContent = s.holdMine ? "Resume" : "Hold";
      [muteBtn, barMute].forEach(function (b) { b.classList.toggle("on", s.muted); }); [holdBtn, barHold].forEach(function (b) { b.classList.toggle("on", s.holdMine); });
      talkLine.textContent = barLine.textContent = line;
    }
  });
  document.body.appendChild(bar);
  function setTimer(text) { talkTimer.textContent = text; barTimer.textContent = text; }

  var toastTimer = null;
  function notify(text, kind) {
    toast.textContent = text; toast.className = "cc-toast show " + (kind || "info");
    clearTimeout(toastTimer); toastTimer = setTimeout(function () { toast.className = "cc-toast"; }, 9000);
  }

  // ---- Ringtone (Web Audio) and vibration ----
  C.mediaSession();
  function soundIsOn() { if (!soundOn) { soundOn = true; ringHint.hidden = true; paint(lastKind, lastText); } }
  function unlockAudio() {
    if (!audioCtx) { var AC = window.AudioContext || window.webkitAudioContext; if (AC) { audioCtx = new AC(); audioCtx.addEventListener("statechange", function () { if (audioCtx.state === "running") { soundIsOn(); } }); } }
    if (audioCtx && audioCtx.state === "suspended") { var r = audioCtx.resume(); if (r && r.then) { r.then(function () { if (audioCtx.state === "running") { soundIsOn(); } }, function () { /* needs another tap */ }); } }
    else if (audioCtx && audioCtx.state === "running") { soundIsOn(); }
  }
  // iPhone only accepts a real tap (click / touchend) for this; computers accept any of them.
  ["pointerdown", "click", "touchend", "keydown"].forEach(function (ev) { document.addEventListener(ev, unlockAudio, true); });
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
        if (active && active.call.peer === conn.peer && mic.onMessage(d)) { return; }
        if (d.t === "cancel" && incoming && incoming.call.peer === conn.peer) { missed(); }
        if (d.t === "end" && active && active.call.peer === conn.peer) { endActive("The call ended."); }
        if (d.t === "screen-ask" && active && active.call.peer === conn.peer) { askShare(conn.peer); }
        if (d.t === "screen-stop" && active && active.call.peer === conn.peer) { stopShare(false); notify("The agent stopped viewing your screen.", "info"); }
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
    ringWho.textContent = name + " is calling"; ring.hidden = false; notify(""); ringHint.hidden = soundOn;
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
    C.unlockElement(audio); unlockAudio();                                                      // inside the tap: iPhone then lets the voice play by itself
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
    talkWho.textContent = name; barWho.textContent = name; setTimer("Connecting..."); bar.hidden = true; talk.hidden = false;
    call.answer(stream);
    call.on("stream", function (remote) { audio.srcObject = remote; C.playRemote(audio, soundBtn); });
    // The timer starts only when the audio path between the two networks is really open.
    a.watch = C.watchIce(call.peerConnection, {
      onUp: function () {
        if (active !== a) { return; }
        var t0 = Date.now(); setTimer("00:00"); C.playRemote(audio, soundBtn);
        a.tick = setInterval(function () { setTimer(C.fmt(Math.floor((Date.now() - t0) / 1000))); }, 500);
      },
      onDown: function (why) { if (active === a) { endActive(C.iceMessage(why)); } }
    });
    call.on("close", function () { endActive("The call ended."); });
    call.on("error", function (err) { endActive("Call error: " + (err && err.message || err)); });
  }

  function endActive(msg) {
    if (!active) { return; }
    stopShare(false); mic.reset();
    var a = active; active = null; clearInterval(a.tick); if (a.watch) { a.watch.stop(); }
    a.stream.getTracks().forEach(function (t) { t.stop(); });
    audio.srcObject = null; audio.removeAttribute("src");
    session.send(a.call.peer, { t: "end" });
    try { a.call.close(); } catch (e) { /* ignore */ }
    talk.hidden = true; bar.hidden = true; shareBox.hidden = true; document.body.classList.remove("cc-with-bar"); notify(msg || "The call ended.", "info");
  }

  // ---- Screen sharing (the client decides; phones usually cannot) ----
  var sharing = null;                        // { call, stream } while the screen is being sent
  function askShare(agentPeer) {
    if (!(navigator.mediaDevices && navigator.mediaDevices.getDisplayMedia)) {
      session.send(agentPeer, { t: "screen-no", why: "unsupported" });
      notify("Your browser cannot share the screen (phones usually cannot). Please use a computer for this.", "warn"); return;
    }
    if (sharing) { return; }
    shareText.textContent = (talkWho.textContent || "The agent") + " asks you to share your screen so they can guide you. Your browser will ask which screen or window to share. You can stop at any time.";
    shareBox.hidden = false; bar.hidden = true; document.body.classList.remove("cc-with-bar"); talk.hidden = false;
  }
  async function doShare() {
    var agent = active && active.call.peer; if (!agent) { return; }
    var stream;
    try { stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false }); }       // the browser's own picker; needs this tap
    catch (e) { shareBox.hidden = true; session.send(agent, { t: "screen-no", why: "declined" }); return; }
    var p = session.peer;
    if (!active || !p || p.destroyed) { stream.getTracks().forEach(function (t) { t.stop(); }); return; }
    var sc = p.call(agent, stream, { metadata: { screen: true } });
    var s = sharing = { call: sc, stream: stream };
    stream.getVideoTracks()[0].addEventListener("ended", function () { if (sharing === s) { stopShare(true); } });      // the browser's own "Stop sharing" button
    sc.on("close", function () { if (sharing === s) { stopShare(false); } });
    shareBox.hidden = true; barShare.hidden = barStop.hidden = false; minimise();
  }
  function stopShare(tellAgent) {
    var s = sharing; if (!s) { return; }
    sharing = null; s.stream.getTracks().forEach(function (t) { t.stop(); });
    try { s.call.close(); } catch (e) { /* ignore */ }
    barShare.hidden = barStop.hidden = true;
    if (tellAgent && active) { session.send(active.call.peer, { t: "screen-stopped" }); }
  }
  function minimise() { if (active) { talk.hidden = true; bar.hidden = false; document.body.classList.add("cc-with-bar"); } }
  function expand() { bar.hidden = true; document.body.classList.remove("cc-with-bar"); if (active) { talk.hidden = false; } }

  answerBtn.addEventListener("click", answer);
  declineBtn.addEventListener("click", decline);
  endBtn.addEventListener("click", function () { endActive("The call ended."); });
  soundBtn.addEventListener("click", function () { C.playRemote(audio, soundBtn); });
  muteBtn.addEventListener("click", function () { mic.toggleMute(); }); barMute.addEventListener("click", function () { mic.toggleMute(); });
  holdBtn.addEventListener("click", function () { mic.toggleHold(); }); barHold.addEventListener("click", function () { mic.toggleHold(); });
  minBtn.addEventListener("click", minimise); barOpen.addEventListener("click", expand);
  barEnd.addEventListener("click", function () { endActive("The call ended."); });
  barStop.addEventListener("click", function () { stopShare(true); notify("You stopped sharing your screen.", "info"); });
  shareYes.addEventListener("click", doShare);
  shareNo.addEventListener("click", function () { shareBox.hidden = true; if (active) { session.send(active.call.peer, { t: "screen-no", why: "declined" }); } });
  // A page change ends the call, so while a call runs, links and forms open in a new tab and the call stays connected.
  document.addEventListener("click", function (e) {
    if (!active || e.defaultPrevented || e.button || e.ctrlKey || e.metaKey || e.shiftKey || !e.target.closest) { return; }
    var a = e.target.closest("a[href]");
    if (!a || a.target === "_blank" || a.hasAttribute("download")) { return; }
    var u; try { u = new URL(a.href, location.href); } catch (x) { return; }
    if (u.origin !== location.origin || (u.pathname === location.pathname && u.search === location.search)) { return; }
    e.preventDefault(); window.open(a.href, "_blank"); notify("Opened in a new tab so your call stays connected.", "info");
  }, true);
  document.addEventListener("submit", function (e) { if (active && e.target && e.target.tagName === "FORM" && !e.target.target) { e.target.target = "_blank"; } }, true);
  // Leaving the page ends a running call: ask first.
  window.addEventListener("beforeunload", function (e) { if (active) { e.preventDefault(); e.returnValue = ""; } });
  window.addEventListener("pagehide", function () { if (active) { session.send(active.call.peer, { t: "end" }); } session.stop(); });

  // ---- Call notifications while the CRM is closed (Web Push) ----
  // The person turns them on once (a tap, as browsers require). Later, if an agent calls and the CRM is closed, the device shows
  // "<broker> is calling"; tapping it opens the CRM, which then rings. iPhones only allow this for a site added to the Home Screen.
  var CSRF = rootEl.getAttribute("data-csrf"), pushKey = "";
  function toBytes(s) {
    var b = atob((s + "=".repeat((4 - s.length % 4) % 4)).replace(/-/g, "+").replace(/_/g, "/")), a = new Uint8Array(b.length);
    for (var i = 0; i < b.length; i++) { a[i] = b.charCodeAt(i); }
    return a;
  }
  function postJson(attr, body) {
    return fetch(rootEl.getAttribute(attr), { method: "POST", credentials: "same-origin", keepalive: true,
      headers: { "X-CSRFToken": CSRF, "Content-Type": "application/json" }, body: JSON.stringify(body) });
  }
  async function pushSync() {
    var reg = await navigator.serviceWorker.register(rootEl.getAttribute("data-sw"), { scope: "/" });
    await navigator.serviceWorker.ready;
    var sub = await reg.pushManager.getSubscription();
    if (!sub) { sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: toBytes(pushKey) }); }
    var r = await postJson("data-push-sub", sub.toJSON());
    if (!r.ok) { throw new Error("the CRM did not accept it"); }
    pushBtn.hidden = true; pushHint = ""; paint(lastKind, lastText);
  }
  async function pushInit() {
    try { var k = await (await fetch(rootEl.getAttribute("data-push-key"), { credentials: "same-origin" })).json(); if (!k.enabled) { return; } pushKey = k.publicKey; }
    catch (e) { return; }
    var ios = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    var standalone = navigator.standalone || (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches);
    if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
      if (ios && !standalone) { pushHint = "on iPhone, add this site to the Home Screen (Share, Add to Home Screen) and open it from there to get call notifications"; paint(lastKind, lastText); }
      return;
    }
    if (Notification.permission === "granted") { try { await pushSync(); } catch (e) { if (window.console) { console.warn("[calls] notifications: " + e.message); } } }
    else if (Notification.permission === "default") { pushBtn.hidden = false; }
    else { pushHint = "call notifications are blocked in the browser settings"; paint(lastKind, lastText); }
  }
  pushBtn.addEventListener("click", async function (e) {
    e.stopPropagation();
    var perm = await Notification.requestPermission();
    if (perm !== "granted") { pushBtn.hidden = true; notify("Notifications were not allowed. You can allow them in the browser's site settings.", "warn"); return; }
    try { await pushSync(); notify("Call notifications are on.", "info"); }
    catch (err) { notify("Could not turn on notifications: " + (err && err.message || err), "error"); }
  });
  // Logging out on this device: stop notifications for it, so the next person using it is not rung.
  document.addEventListener("submit", function (e) {
    var f = e.target; if (!f || !f.action || !/\/logout\/?$/.test(f.action)) { return; }
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.getRegistration("/").then(function (reg) { return reg && reg.pushManager.getSubscription(); })
        .then(function (sub) { if (sub) { postJson("data-push-unsub", { endpoint: sub.endpoint }); sub.unsubscribe(); } }).catch(function () { /* ignore */ });
    }
  }, true);
  if (/[?&]incoming=1/.test(location.search)) { notify("Connecting the call...", "info"); }
  pushInit();
  session.start();
})();
