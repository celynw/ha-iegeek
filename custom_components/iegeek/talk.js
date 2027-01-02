// The browser sends microphone audio over WebRTC only during a hold.
class IeGeekTalk extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({mode: "open"}).innerHTML = `
      <style>
        ha-card {display:block; padding:16px}
        video {width:100%; aspect-ratio:16/9; background:#17222c; border-radius:10px}
        video[hidden] {display:none}
        div {display:flex; flex-wrap:wrap; gap:10px; align-items:center; margin-top:10px}
        button {border:1px solid var(--divider-color,#9996); border-radius:24px;
          font:inherit; padding:12px 18px; cursor:pointer; color:inherit; background:none}
        #hold {flex:1; background:var(--primary-color,#1976d2); color:white;
          touch-action:none; user-select:none; -webkit-touch-callout:none}
        #hold[aria-pressed=true] {background:var(--error-color,#b42318)}
        button:disabled {opacity:.45; cursor:default}
        label {display:block; margin:14px 0 4px; font-size:14px}
        #listen[aria-pressed=true] {color:var(--primary-color);border-color:currentColor}
        output {display:block; margin-top:12px; color:var(--secondary-text-color); font-size:14px}
      </style>
      <ha-card><video muted autoplay playsinline hidden></video>
      <div><button id="open">Connect</button>
      <button id="listen" disabled aria-pressed="false">Listen</button>
      <button id="hold" aria-pressed="false" disabled>Hold to talk</button></div>
      <label><input type="checkbox" id="boost"> Boost my voice</label>
      <output role="status">Disconnected</output>
    </ha-card>`;
    const el = s => this.shadowRoot.querySelector(s);
    this.view = el("video");
    this.open = el("#open");
    this.hold = el("#hold");
    this.boost = el("#boost");
    this.listen = el("#listen");
    this.listen.onclick = () => {
      if (this.press || this.channel?.readyState !== "open") return;
      this.channel.send("listen");
      this.setListening(!this.listening);
      this.status.textContent = this.listening ? "Listening. Hold to interrupt and speak." : "Camera audio muted.";
    };
    this.status = el("output");
    this.open.onclick = () => this.pc ? this.disconnect() : this.connect();
    this.hold.oncontextmenu = e => e.preventDefault();
    this.hold.onpointerdown = e => {
      if (e.button !== 0 || !e.isPrimary) return;
      this.hold.setPointerCapture(e.pointerId);
      this.start();
    };
    this.hold.onkeydown = e => {
      if ([" ", "Enter"].includes(e.key)) {
        e.preventDefault();
        if (!e.repeat) this.start();
      }
    };
    this.hold.onkeyup = e => { if ([" ", "Enter"].includes(e.key)) this.stop(); };
    for (const event of ["pointerup", "pointercancel", "lostpointercapture", "blur"])
      this.hold.addEventListener(event, () => this.stop());
    this.hide = () => { if (document.hidden) this.disconnect(); };
    this.blur = () => this.stop();
  }

  setConfig(config) {
    if (!config.entity?.startsWith("camera.")) throw new Error("Choose an ieGeek camera.");
    if (this.entity !== config.entity) this.disconnect();
    this.entity = config.entity;
  }

  connectedCallback() {
    document.addEventListener("visibilitychange", this.hide);
    window.addEventListener("blur", this.blur);
  }

  disconnectedCallback() {
    this.disconnect();
    document.removeEventListener("visibilitychange", this.hide);
    window.removeEventListener("blur", this.blur);
  }

  setListening(enabled) {
    this.listening = enabled;
    this.view.muted = !enabled;
    this.listen.textContent = enabled ? "Mute" : "Listen";
    this.listen.setAttribute("aria-pressed", String(enabled));
    if (enabled) this.view.play().catch(() => {
      if (this.listening && !this.press) {
        this.setListening(false);
        this.status.textContent = "Playback paused. Tap Listen again.";
      }
    });
  }

  async connect() {
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      this.status.textContent = "Use HTTPS or localhost for microphone access.";
      return;
    }
    const pc = this.pc = new RTCPeerConnection({iceServers: []});
    this.open.textContent = "Disconnect";
    this.status.textContent = "Connecting to camera…";
    this.timeout = setTimeout(() => this.disconnect("Connection timed out."), 35000);
    const fail = () => {
      if (this.pc === pc) this.disconnect("Check administrator access, Talk settings and network.");
    };
    try {
      const ch = this.channel = pc.createDataChannel("hold");
      const enable = () => {
        if (pc === this.pc && ch.readyState === "open" && this.view.videoWidth && this.hold.disabled) {
          clearTimeout(this.timeout);
          this.hold.disabled = false;
          this.listen.disabled = !this.hasAudio;
          this.status.textContent = "Hold to speak for up to 30 seconds.";
        }
      };
      this.view.onplaying = ch.onopen = enable;
      ch.onclose = fail;
      ch.onmessage = e => {
        if (this.pc !== pc || !this.press) return;
        if (e.data === "ready") {
          this.status.textContent = "Speak now";
          this.sender.replaceTrack(this.stream.getAudioTracks()[0]).catch(fail);
        } else this.stop(e.data === "busy" ? "Camera busy. Try again." : "Talk stopped.");
      };
      const media = new MediaStream();
      pc.ontrack = e => {
        if (pc !== this.pc) return;
        media.addTrack(e.track);
        if (e.track.kind === "audio") {
          this.hasAudio = true;
          this.listen.disabled = this.hold.disabled || !!this.press;
        }
        if (pc === this.pc && e.track.kind === "video") {
          this.view.hidden = false;
          this.view.srcObject = media;
        }
      };
      pc.onconnectionstatechange = () => {
        if (["failed", "closed", "disconnected"].includes(pc.connectionState)) fail();
      };
      this.sender = pc.addTransceiver("audio", {direction:"sendrecv"}).sender;
      pc.addTransceiver("video", {direction:"recvonly"});
      await pc.setLocalDescription(await pc.createOffer());
      if (pc.iceGatheringState !== "complete") {
        await new Promise(resolve => {
          pc.onicegatheringstatechange = () => { if (pc.iceGatheringState === "complete") resolve(); };
          setTimeout(resolve, 2500);
        });
      }
      if (pc !== this.pc) return;
      const unsubscribe = await this.hass.connection.subscribeMessage(msg => {
        if (pc !== this.pc) return;
        if (msg.type !== "answer") return fail();
        pc.setRemoteDescription({type:"answer", sdp:msg.answer}).catch(fail);
      }, {type:"iegeek/talk", entity_id:this.entity, offer:pc.localDescription.sdp}, {resubscribe:false});
      if (this.pc !== pc) unsubscribe();
      else this.unsubscribe = unsubscribe;
    } catch { fail(); }
  }

  async start() {
    if (this.hold.disabled || this.press) return;
    const press = this.press = {};
    this.view.muted = true;
    this.listen.disabled = this.boost.disabled = true;
    this.hold.setAttribute("aria-pressed", "true");
    this.status.textContent = "Waiting for microphone…";
    try {
      const stream = await navigator.mediaDevices.getUserMedia({audio:true, video:false});
      if (press !== this.press) {
        stream.getTracks().forEach(t => t.stop());
        return;
      }
      this.stream = stream;
      stream.getAudioTracks()[0].onended = () => { if (press === this.press) this.stop(); };
      this.status.textContent = "Opening speaker…";
      this.channel.send(this.boost.checked ? "boost" : "start");
      this.limit = setTimeout(() => this.stop("Time limit reached."), 30000);
    } catch {
      if (press === this.press) this.stop("Microphone unavailable. Check browser permissions.");
    }
  }

  stop(message = "Microphone off") {
    if (!this.press) return;
    this.press = null;
    clearTimeout(this.limit);
    this.stream?.getTracks().forEach(t => t.stop());
    this.stream = null;
    this.sender?.replaceTrack(null).catch(() => {});
    if (this.channel?.readyState === "open") this.channel.send("stop");
    this.hold.setAttribute("aria-pressed", "false");
    this.boost.disabled = false;
    this.listen.disabled = !this.hasAudio;
    this.setListening(this.listening);
    this.status.textContent = this.listening && message === "Microphone off" ? "Listening" : message;
  }

  disconnect(message = "Disconnected") {
    this.setListening(false);
    this.stop();
    this.hasAudio = false;
    this.listen.disabled = true;
    clearTimeout(this.timeout);
    const pc = this.pc;
    this.pc = null;
    pc?.close();
    this.unsubscribe?.();
    this.unsubscribe = null;
    this.view.srcObject = null;
    this.view.hidden = true;
    this.hold.disabled = true;
    this.open.textContent = "Connect";
    this.status.textContent = message;
  }
}
if (!customElements.get("iegeek-talk")) customElements.define("iegeek-talk", IeGeekTalk);
