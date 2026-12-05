"use strict";

// WebRTC carries audio; the server alone owns delegation to the arrangement agent.
(() => {
  const $ = (id) => document.getElementById(id);
  const storageKey = "vocal-split-live-request";
  let phase = "idle", available = false, callId = null;
  let peer = null, channel = null, media = null;
  let muted = false, generation = 0, ending = false, ready = false;
  let timer = null, contextTimer = null, heartbeatBusy = false;
  let contextSequence = 0, contextFingerprint = "", lastBackend = "";
  let startedTimer = null, closeTimer = null;
  let announcedActive = null;
  const captions = { user: null, assistant: null };
  const lastCaptionEnd = { user: -1, assistant: -1 };
  const seen = new Set();

  function status(message) { $("live-status").textContent = message; }
  function controls() {
    const active = !["idle", "closed", "failed"].includes(phase);
    $("start-live").disabled = active || !available || !window.VocalSplit?.getState();
    $("end-live").disabled = !active || ending;
    $("mute-live").disabled = !media || !ready || ending;
    $("mute-live").textContent = muted ? "Unmute mic" : "Mute mic";
    $("mute-live").setAttribute("aria-pressed", String(muted));
    if (window.VocalSplit && active !== announcedActive) {
      announcedActive = active;
      window.VocalSplit.setLiveActive(active);
    }
  }
  async function api(path, body) {
    const response = await fetch(path, { method: body ? "POST" : "GET", cache: "no-store",
      headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || `Live request failed (${response.status}).`);
    return data;
  }
  function remember(id) { try { id ? sessionStorage.setItem(storageKey, id) : sessionStorage.removeItem(storageKey); } catch { /* no durable browser storage */ } }
  function releaseMedia() {
    if (media) media.getTracks().forEach((track) => track.stop());
    media = null;
    if (channel) { channel.onclose = null; channel.close(); channel = null; }
    if (peer) { peer.onconnectionstatechange = null; peer.close(); peer = null; }
    $("live-audio").pause();
    $("live-audio").srcObject = null;
    $("live-audio").hidden = true;
    ready = false;
    clearTimeout(startedTimer);
  }
  function settled(finalized, detail) {
    clearInterval(timer); timer = null;
    clearTimeout(closeTimer); clearTimeout(contextTimer);
    releaseMedia();
    ending = false;
    phase = finalized ? "closed" : "unconfirmed";
    if (finalized) { remember(null); callId = null; }
    status(detail || (finalized ? "Live ended. Final voice usage confirmed." : "Disconnected. Final voice usage is unconfirmed; inspect this call before starting another."));
    controls();
  }
  function caption(event, role) {
    const text = event.delta;
    if (typeof text !== "string" || !text) return;
    const start = event.start_ms || 0, end = event.end_ms || start;
    const box = captions[role];
    if (!box || start - lastCaptionEnd[role] > 1600) {
      const bubble = window.VocalSplit.chatBubble(role, "");
      bubble.querySelector(".message-label").textContent = role === "user" ? "YOU · LIVE" : "GPT LIVE 1.1";
      captions[role] = bubble.querySelector("p");
    }
    captions[role].textContent += text;
    lastCaptionEnd[role] = Math.max(lastCaptionEnd[role], end);
    $("chat-log").scrollTop = $("chat-log").scrollHeight;
  }
  function receive(raw) {
    let event;
    try { event = JSON.parse(raw); } catch { return; }
    if (event.event_id && seen.has(event.event_id)) return;
    if (event.event_id) seen.add(event.event_id);
    switch (event.type) {
      case "session.started":
        ready = true;
        clearTimeout(startedTimer);
        if (!ending) { phase = "connected"; status("Live connected. Speak naturally; your arrangement agent handles edits."); }
        controls();
        void sendContext();
        break;
      case "session.input_transcript.delta": caption(event, "user"); break;
      case "session.output_transcript.delta": caption(event, "assistant"); break;
      case "session.closed":
        // Release local capture now, but retain recovery identity until the
        // server confirms its independently persisted session.closed event.
        releaseMedia();
        phase = "closing"; ending = true;
        status("Voice ended. Confirming saved final usage…"); controls();
        void heartbeat();
        if (!timer) timer = setInterval(() => { void heartbeat(); }, 1000);
        clearTimeout(closeTimer);
        closeTimer = setTimeout(() => settled(false, "Voice ended locally. Server finalization is unconfirmed; use End Live to reconcile this call."), 22000);
        break;
      case "session.paused": status("Live on standby. Speak to continue."); break;
      case "session.resumed": status("Live listening. Speak naturally."); break;
      case "error": status("GPT Live reported an error. " + String(event.error?.message || "Check the saved sheet before repeating an edit.")); break;
      default: break;
    }
  }
  async function refreshState() {
    const state = await api("/api/state");
    const current = window.VocalSplit?.getState();
    if (state.revision !== current?.revision && !document.activeElement?.matches("input,textarea")) window.VocalSplit?.acceptState(state);
  }
  async function heartbeat() {
    if (!callId || heartbeatBusy) return;
    heartbeatBusy = true;
    try {
      const result = await api("/api/live/heartbeat", { id: callId });
      if (result.backend_status !== lastBackend) {
        lastBackend = result.backend_status;
        if (["complete", "failed"].includes(lastBackend)) await refreshState();
      }
      if (result.finalized || result.status === "closed") settled(true, result.detail);
      else if (result.status === "failed") { phase = "failed"; releaseMedia(); clearInterval(timer); remember(null); callId = null; status(result.detail); controls(); }
      else if (result.status === "unconfirmed") settled(false, result.detail);
      else if (!ending && ["queued", "working"].includes(result.backend_status)) status("Live connected. Your rehearsal partner is working on the arrangement…");
      else if (result.detail && !ending) status(result.detail);
    } catch { status("Live status could not be checked. No call or arrangement request was replayed."); }
    finally { heartbeatBusy = false; }
  }
  async function sendContext() {
    if (!callId || !ready || ending) return;
    const selection = window.VocalSplit?.getSelection() || [];
    const state = window.VocalSplit?.getState();
    const key = JSON.stringify({ revision: state?.revision, selected: selection });
    if (key === contextFingerprint) return;
    contextFingerprint = key;
    try { await api("/api/live/context", { id: callId, song_id: state?.song_id, selected_line_ids: selection, sequence: ++contextSequence }); }
    catch { contextFingerprint = ""; status("Selection context could not be updated. Refer to section names until it reconnects."); }
  }
  function waitForIce(connection) {
    if (connection.iceGatheringState === "complete") return Promise.resolve();
    return new Promise((resolve, reject) => {
      const timeout = setTimeout(() => { connection.removeEventListener("icegatheringstatechange", changed); reject(new Error("WebRTC network setup timed out. No call was created.")); }, 10000);
      function changed() {
        if (connection.iceGatheringState !== "complete") return;
        clearTimeout(timeout); connection.removeEventListener("icegatheringstatechange", changed); resolve();
      }
      connection.addEventListener("icegatheringstatechange", changed);
      changed();
    });
  }
  async function finish() {
    if (["idle", "closed", "failed"].includes(phase) || ending) return;
    ending = true; phase = "closing";
    // Stop sending microphone audio immediately; keep event transport to finalize.
    media?.getTracks().forEach((track) => { track.enabled = false; });
    status("Ending Live. Already admitted edits may finish; nothing is undone."); controls();
    if (!callId) { generation += 1; settled(true, "Live canceled before a voice session was requested."); return; }
    try {
      const result = await api("/api/live/close", { id: callId });
      if (result.finalized) { settled(true, result.detail); return; }
      if (result.status === "unconfirmed") { settled(false, result.detail); return; }
    } catch (error) { status(error.message + " Waiting for saved call status; no retry was made."); }
    if (!timer) timer = setInterval(() => { void heartbeat(); }, 1000);
    closeTimer = setTimeout(() => { settled(false, "Microphone released. Final voice usage is unconfirmed; use End Live to check the saved call."); }, 22000);
  }
  async function start() {
    if (!["idle", "closed", "failed"].includes(phase)) return;
    const mine = ++generation;
    phase = "connecting"; ending = false; muted = false; ready = false;
    contextSequence = 0; contextFingerprint = ""; lastBackend = ""; seen.clear();
    captions.user = null; captions.assistant = null;
    lastCaptionEnd.user = -1; lastCaptionEnd.assistant = -1;
    controls(); status("Allow microphone access to start GPT Live 1.1.");
    let dispatched = false;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true }, video: false });
      if (mine !== generation || ending) { stream.getTracks().forEach((track) => track.stop()); return; }
      media = stream;
      peer = new RTCPeerConnection();
      const connection = peer;
      peer.ontrack = (event) => {
        if (mine !== generation) return;
        $("live-audio").hidden = false;
        $("live-audio").srcObject = event.streams[0] || new MediaStream([event.track]);
        void $("live-audio").play().catch(() => { status("Live connected. Press play on the audio control to hear replies."); });
      };
      stream.getAudioTracks().forEach((track) => connection.addTrack(track, stream));
      channel = peer.createDataChannel("oai-events");
      channel.onmessage = (event) => { if (mine === generation) receive(event.data); };
      channel.onclose = () => {
        if (mine !== generation || ["closed", "failed", "idle"].includes(phase) || ending) return;
        releaseMedia();
        clearInterval(timer); timer = null;
        status("Voice transport disconnected. Closing this call without reconnecting or replaying edits…");
        void finish();
      };
      peer.onconnectionstatechange = () => { if (connection.connectionState === "failed") void finish(); };
      await peer.setLocalDescription(await peer.createOffer());
      await waitForIce(peer);
      if (mine !== generation || ending) return;
      const request = crypto.randomUUID();
      callId = request; remember(request); dispatched = true;
      status("Connecting GPT Live 1.1. No duplicate request will be sent.");
      const current = window.VocalSplit.getState();
      const result = await api("/api/live/calls", { request_id: request, browser_id: window.VocalSplit.browserId, sdp: peer.localDescription.sdp, selected_line_ids: window.VocalSplit.getSelection(), song_id: current.song_id, expected_revision: current.revision });
      if (mine !== generation) return;
      if (ending) { ending = false; await finish(); return; }
      await peer.setRemoteDescription({ type: "answer", sdp: result.transport.sdp });
      timer = setInterval(() => { void heartbeat(); }, 5000);
      startedTimer = setTimeout(() => { if (!ready) { status("Voice did not become ready. Ending this call without retrying."); void finish(); } }, 20000);
    } catch (error) {
      if (mine !== generation) return;
      releaseMedia();
      if (dispatched && callId) {
        try {
          const saved = await api("/api/live/calls/" + encodeURIComponent(callId));
          if (["closed", "failed"].includes(saved.status)) {
            phase = "failed"; remember(null); callId = null;
            status(saved.detail || error.message);
          } else {
            phase = "unconfirmed";
            status(error.message + " The saved call must be ended before starting another.");
          }
        } catch { phase = "unconfirmed"; status("Call creation outcome is unconfirmed. No second session was created. " + error.message); }
      } else { phase = "failed"; status(error.name === "NotAllowedError" ? "Microphone permission was denied. Text and browser speech remain available." : error.message); }
      ending = false; controls();
    }
  }

  $("start-live").addEventListener("click", () => { void start(); });
  $("end-live").addEventListener("click", () => { void finish(); });
  $("mute-live").addEventListener("click", () => {
    muted = !muted;
    media?.getAudioTracks().forEach((track) => { track.enabled = !muted; });
    status(muted ? "Microphone muted. Live remains connected and billed; End Live to finish." : "Microphone on. Live listening.");
    controls();
  });
  window.addEventListener("vocal-split-context", () => {
    controls();
    clearTimeout(contextTimer);
    contextTimer = setTimeout(() => { void sendContext(); }, 200);
  });
  window.addEventListener("pagehide", () => {
    if (callId) {
      const payload = new Blob([JSON.stringify({ id: callId })], { type: "application/json" });
      navigator.sendBeacon("/api/live/close", payload);
    }
    releaseMedia(); clearInterval(timer); clearTimeout(closeTimer); clearTimeout(contextTimer);
  });
  async function init() {
    try {
      const result = await api("/api/status");
      const live = result.voice?.live;
      available = Boolean(live?.available && window.RTCPeerConnection && navigator.mediaDevices?.getUserMedia && window.isSecureContext);
      status(live?.detail || "Live is unavailable; text and browser speech remain available.");
      let previous;
      try { previous = sessionStorage.getItem(storageKey); } catch { /* no persisted request */ }
      if (previous) {
        const saved = await api("/api/live/calls/" + encodeURIComponent(previous));
        if (!["failed", "closed"].includes(saved.status)) {
          callId = previous; phase = "unconfirmed";
          status("An earlier Live call needs closing. Choose End Live before starting another. No voice session was restarted.");
        } else remember(null);
      }
    } catch { status("Live status is unavailable. Text and browser speech remain available."); }
    controls();
  }
  void init();
})();
