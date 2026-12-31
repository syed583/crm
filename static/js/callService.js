/* Shared call module (a small PeerJS wrapper) used by the client app and the agent call window.
   Audio is peer to peer (WebRTC). The public PeerJS server only passes the connection set-up messages. */
(function (root) {
  "use strict";

  // ---- ICE servers ----
  var ICE_SERVERS = [
    { urls: "stun:stun.l.google.com:19302" }
    // --- TURN (NOT enabled) -------------------------------------------------
    // Needed when both sides are behind strict firewalls or mobile carrier NAT.
    // Uncomment and fill in your own TURN server. This one list is used by both sides.
    // , { urls: "turn:turn.example.com:3478", username: "USERNAME", credential: "PASSWORD" }
    // ------------------------------------------------------------------------
  ];

  // Relay servers the CRM hands to the page (data-ice, JSON). Added to the list above; empty when none is set up.
  function parseIce(text) {
    try { var l = JSON.parse(text || "[]"); return Array.isArray(l) ? l : []; } catch (e) { return []; }
  }

  /* Watches the real audio path (ICE) of a call. PeerJS says "stream" as soon as the other side answers, which is BEFORE the
     two networks are connected, so "stream" alone must not be shown as "Connected".
     cb.onUp() once audio can flow; cb.onDown("failed"|"lost") when it cannot (never came up in 15 s, failed, or lost for 8 s). */
  function watchIce(pc, cb) {
    var up = false, done = false, lostTimer = null, startTimer = null;
    function down(why) { if (done) { return; } done = true; clearTimeout(lostTimer); clearTimeout(startTimer); cb.onDown(why); }
    function check() {
      if (done) { return; }
      var s = pc.iceConnectionState;
      if (s === "connected" || s === "completed") {
        clearTimeout(lostTimer); lostTimer = null;
        if (!up) { up = true; clearTimeout(startTimer); cb.onUp(); }
      } else if (s === "failed") { down(up ? "lost" : "failed"); }
      else if (s === "disconnected" && !lostTimer) { lostTimer = setTimeout(function () { down(up ? "lost" : "failed"); }, 8000); }
    }
    pc.addEventListener("iceconnectionstatechange", check);
    startTimer = setTimeout(function () { if (!up) { down("failed"); } }, 15000);
    check();
    return { stop: function () { done = true; clearTimeout(lostTimer); clearTimeout(startTimer); try { pc.removeEventListener("iceconnectionstatechange", check); } catch (e) { /* ignore */ } } };
  }

  function iceMessage(why) {
    return why === "lost" ? "The connection was lost." :
      "Could not connect the audio. One of the two networks blocks direct calls (a relay server is needed).";
  }

  // Plays the other side's voice. If the browser blocks sound until a tap, shows the button.
  function playRemote(audio, button) {
    var p = audio.play();
    if (p && p.then) { p.then(function () { if (button) { button.hidden = true; } }, function () { if (button) { button.hidden = false; } }); }
  }

  /* iPhone and iPad: sound is allowed only for an element that was started inside a tap (click / touchend; not pointerdown or touchstart),
     and a promise that waits for the microphone has already lost the tap. So the tap itself plays a short silence on the element; after
     that the call's voice may start on it by itself. */
  var SILENCE = "data:audio/wav;base64,UklGRkQDAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YSADAACAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgA==";
  function unlockElement(audio) {
    try {
      audio.muted = false; audio.src = SILENCE;
      var p = audio.play();
      var clear = function () { try { if (!audio.srcObject) { audio.pause(); audio.removeAttribute("src"); } } catch (e) { /* ignore */ } };   // never touches a call already playing
      if (p && p.then) { p.then(clear, clear); } else { clear(); }
    } catch (e) { /* ignore */ }
  }
  // Safari 16.4+: treat the page as media playback, so the phone's silent switch does not mute the ringtone and the voice.
  function mediaSession() { try { if (root.navigator && root.navigator.audioSession) { root.navigator.audioSession.type = "playback"; } } catch (e) { /* ignore */ } }

  /* The tone the caller hears while the other side rings (two notes, 1 s on, 2 s off). Web Audio, no sound files.
     unlock() must run inside a click or tap: browsers keep sound off until the person has touched the page. */
  function Ringback() { this.ctx = null; this.timer = null; }
  Ringback.prototype.unlock = function () {
    if (!this.ctx) { var AC = root.AudioContext || root.webkitAudioContext; if (AC) { this.ctx = new AC(); } }
    if (this.ctx && this.ctx.state === "suspended") { this.ctx.resume(); }
  };
  Ringback.prototype.start = function () {
    var self = this; this.stop();
    if (!this.ctx) { return; }
    function tone() {
      var t = self.ctx.currentTime;
      [440, 480].forEach(function (f) {
        var o = self.ctx.createOscillator(), g = self.ctx.createGain();
        o.type = "sine"; o.frequency.value = f;
        g.gain.setValueAtTime(0.0001, t); g.gain.exponentialRampToValueAtTime(0.12, t + 0.05);
        g.gain.setValueAtTime(0.12, t + 0.9); g.gain.exponentialRampToValueAtTime(0.0001, t + 1.0);
        o.connect(g); g.connect(self.ctx.destination); o.start(t); o.stop(t + 1.05);
      });
    }
    tone(); this.timer = setInterval(tone, 3000);
  };
  Ringback.prototype.stop = function () { clearInterval(this.timer); this.timer = null; };

  /* Mute and hold, like a phone.
     Mute: our microphone is not sent. Hold: we stop hearing the other side and sending ours, and the other side is told so its
     microphone goes quiet too (nothing from their room reaches us while we hold). Resume undoes it.
     o: { stream() -> our MediaStream, audio: the <audio> that plays the other side, send(msg), onChange(state) } */
  function MicState(o) { this.o = o; this.muted = this.holdMine = this.holdTheirs = this.peerMuted = false; }
  MicState.prototype.apply = function () {
    var s = this.o.stream(), on = !(this.muted || this.holdMine || this.holdTheirs);
    if (s) { s.getAudioTracks().forEach(function (t) { t.enabled = on; }); }
    this.o.audio.muted = this.holdMine;
    this.o.onChange(this);
  };
  MicState.prototype.toggleMute = function () { this.muted = !this.muted; this.o.send({ t: "mute", on: this.muted }); this.apply(); };
  MicState.prototype.toggleHold = function () { this.holdMine = !this.holdMine; this.o.send({ t: "hold", on: this.holdMine }); this.apply(); };
  // A mute / hold message from the other side. Returns true when it was one.
  MicState.prototype.onMessage = function (d) {
    if (d && d.t === "hold") { this.holdTheirs = !!d.on; this.apply(); return true; }
    if (d && d.t === "mute") { this.peerMuted = !!d.on; this.o.onChange(this); return true; }
    return false;
  };
  MicState.prototype.reset = function () { this.muted = this.holdMine = this.holdTheirs = this.peerMuted = false; this.o.audio.muted = false; this.o.onChange(this); };
  // The line shown under the timer.
  MicState.prototype.line = function (other) {
    if (this.holdMine) { return "Call on hold. Press Resume to talk."; }
    if (this.holdTheirs) { return other + " put the call on hold."; }
    if (this.muted) { return "You are muted."; }
    if (this.peerMuted) { return other + " is muted."; }
    return "";
  };

  function fmt(sec) { var m = Math.floor(sec / 60), s = sec % 60; return (m < 10 ? "0" : "") + m + ":" + (s < 10 ? "0" : "") + s; }

  function micMessage(e) {
    var n = e && e.name;
    if (n === "NotAllowedError" || n === "SecurityError") { return "Microphone permission was denied. Allow the microphone for this site in the browser settings and try again."; }
    if (n === "NotFoundError" || n === "OverconstrainedError") { return "No microphone was found on this device."; }
    if (n === "NotReadableError") { return "The microphone is in use by another app."; }
    return "Could not open the microphone" + (e && e.message ? ": " + e.message : ".");
  }

  function peerMessage(err) {
    switch (err && err.type) {
      case "peer-unavailable": return "User is offline or not reachable.";
      case "network": return "Network error. Check the internet connection.";
      case "server-error": case "socket-error": case "socket-closed": return "Cannot reach the call server. Try again in a moment.";
      case "unavailable-id": return "This account is already open for calls in another tab or device.";
      case "browser-incompatible": return "This browser cannot make calls.";
      case "library": return "Could not load the call library (PeerJS). Check the internet connection and reload.";
      default: return "Call problem" + (err && err.type ? " (" + err.type + ")" : "") + ".";
    }
  }

  /* One PeerJS peer that stays registered under a fixed id.
     o: { peerId, onStatus(kind, text), onError(err), onCall(call), onConnection(conn), onReady() }  kind: ready | connecting | offline */
  function PeerSession(o) {
    var self = this;
    this.o = o; this.peer = null; this.timer = null; this.stopped = true; this.conns = {};
    root.addEventListener("online", function () { self.ensure(); });
    document.addEventListener("visibilitychange", function () { if (document.visibilityState === "visible") { self.ensure(); } });
  }

  // Forget the current peer first, so its own "disconnected" event can never re-register it and keep holding the id.
  PeerSession.prototype._drop = function () {
    var old = this.peer; this.peer = null;
    if (old && !old.destroyed) { old.destroy(); }
  };

  PeerSession.prototype.start = function () {
    var self = this, o = this.o;
    this.stopped = false; clearTimeout(this.timer);
    if (typeof root.Peer === "undefined") { o.onStatus("offline", "Call library not loaded"); if (o.onError) { o.onError({ type: "library" }); } return; }
    this._drop();
    o.onStatus("connecting", "Connecting...");
    var p = this.peer = new root.Peer(o.peerId, { debug: 1, config: { iceServers: ICE_SERVERS.concat(o.iceServers || []) } });      // debug 1: PeerJS errors go to the console
    var lastErr = "";
    p.on("open", function () { if (p !== self.peer) { return; } lastErr = ""; o.onStatus("ready", "Ready"); if (o.onReady) { o.onReady(); } });
    p.on("call", function (c) { if (p === self.peer && o.onCall) { o.onCall(c); } });
    p.on("connection", function (c) { if (p === self.peer && o.onConnection) { o.onConnection(c); } });
    // Lost the call server: register again under the same id. A call in progress is not affected.
    p.on("disconnected", function () {
      if (p !== self.peer || p.destroyed || self.stopped) { return; }
      o.onStatus("offline", "Offline. Reconnecting...");
      clearTimeout(self.timer);
      self.timer = setTimeout(function () {
        if (p !== self.peer || p.destroyed || !p.disconnected) { return; }
        try { p.reconnect(); } catch (e) { self.start(); }
      }, 2000);
    });
    // The peer was destroyed (a fatal error): build a new one. After "id taken" wait longer, the old session may still be closing.
    p.on("close", function () {
      if (p !== self.peer || self.stopped) { return; }
      o.onStatus("offline", "Offline. Reconnecting...");
      clearTimeout(self.timer);
      self.timer = setTimeout(function () { self.start(); }, lastErr === "unavailable-id" ? 6000 : 3000);
    });
    p.on("error", function (err) {
      if (p !== self.peer) { return; }
      lastErr = err && err.type;
      if (root.console) { console.warn("[calls] " + lastErr + (err && err.message ? ": " + err.message : "")); }
      if (lastErr !== "peer-unavailable") { o.onStatus("offline", "Offline"); }
      if (o.onError) { o.onError(err); }
    });
  };

  // Called on a network or tab change: reconnect a dropped peer, or build one if it is gone.
  PeerSession.prototype.ensure = function () {
    if (this.stopped) { return; }
    var p = this.peer;
    if (!p || p.destroyed) { this.start(); }
    else if (p.disconnected) { try { p.reconnect(); } catch (e) { this.start(); } }
  };

  PeerSession.prototype.stop = function () { this.stopped = true; clearTimeout(this.timer); this._drop(); };

  // Small data channel next to the audio: "ringing", "declined", "busy", "cancel", "end".
  PeerSession.prototype.track = function (conn) {
    var self = this; this.conns[conn.peer] = conn;
    conn.on("close", function () { if (self.conns[conn.peer] === conn) { delete self.conns[conn.peer]; } });
  };
  PeerSession.prototype.send = function (peerId, msg) {
    var c = this.conns[peerId];
    if (c && c.open) { try { c.send(msg); } catch (e) { /* ignore */ } }
  };

  root.CrmCalls = { unlockElement: unlockElement, mediaSession: mediaSession, MicState: MicState, Ringback: Ringback, ICE_SERVERS: ICE_SERVERS, parseIce: parseIce, watchIce: watchIce, iceMessage: iceMessage, playRemote: playRemote, fmt: fmt, micMessage: micMessage, peerMessage: peerMessage, PeerSession: PeerSession };
})(window);
