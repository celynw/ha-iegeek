// Home Assistant dashboard card. The image and all actions use HA's own session.
const center = [40,40, 50,40, 60,40, 60,50, 60,60, 50,60, 40,60, 40,50];

class HumanAreaCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({mode: "open"}).innerHTML = `
      <style>
        ha-card {display:block; padding:18px; color:var(--primary-text-color)}
        header,footer,.row {display:flex;align-items:center;gap:10px;flex-wrap:wrap}
        h2 {margin:0;font-size:19px;font-weight:500;flex:1}
        p,output {font-size:13px;line-height:1.5;color:var(--secondary-text-color)}
        output {display:block;margin:12px 0;min-height:1.5em}
        button {background:transparent;border:1px solid var(--divider-color,#9996);
          padding:9px 13px;border-radius:18px;font:inherit;font-size:14px;
          color:var(--primary-color,#168393);cursor:pointer;min-height:40px}
        button:disabled {opacity:.48;cursor:default}
        button:focus-visible {outline:3px solid var(--accent-color,orange);outline-offset:2px}
        #save {background:var(--primary-color,#168393);color:var(--text-primary-color,white)}
        #clear {color:var(--error-color,#bd3939);margin-right:auto}
        #stage {position:relative;margin:20px 0;isolation:isolate;background:#14212c;
          border-radius:8px;user-select:none}
        img {width:100%;display:block;border-radius:8px;min-height:1px}
        #stage:not(.ready) {aspect-ratio:16/9;display:grid;place-items:center;color:#eef}
        #stage:not(.ready) img,#stage:not(.ready) #layer,.ready #missing,[hidden] {display:none}
        svg,#layer {position:absolute;inset:0;width:100%;height:100%}
        polygon {fill:#24d4cc40;stroke:#65fff4;stroke-width:2;vector-effect:non-scaling-stroke}
        .point {position:absolute;border:0;width:30px;height:30px;min-height:0;
          padding:0;transform:translate(-50%,-50%);touch-action:none;cursor:grab}
        .point::after {content:"";display:block;margin:auto;width:11px;height:11px;
          border:2px solid white;background:#067773;border-radius:50%;box-shadow:0 1px 4px #0009}
        .point:focus::after,.point:active::after {background:#ff8c35}
        #confirm {margin-top:12px}
        #note {font-variant-numeric:tabular-nums}
      </style>
      <ha-card>
        <header><h2>Human Alarm Area</h2><button id="refresh">Reload image</button></header>
        <p id="note"></p>
        <div id="stage">
          <span id="missing">No saved snapshot available</span>
          <img alt="Saved camera snapshot" draggable="false">
          <div id="layer" hidden><svg viewBox="0 0 100 100" preserveAspectRatio="none">
            <polygon></polygon></svg></div>
        </div>
        <output role="status" aria-live="polite"></output>
        <footer>
          <button id="clear">Clear areas</button><button id="reset">Reset draft</button>
          <button id="save">Save area</button>
        </footer>
        <div id="confirm" hidden>
          <p></p><div class="row"><button id="cancel">Cancel</button>
          <button id="apply"></button></div>
        </div>
      </ha-card>`;
    const el = this.el = selector => this.shadowRoot.querySelector(selector);
    this.points = [...center];
    this.handles = Array.from({length:8}, (_, i) => {
      const point = document.createElement("button");
      point.className = "point";
      point.onpointerdown = e => {
        if (!e.isPrimary || e.button !== 0) return;
        point.setPointerCapture(e.pointerId);
        point.focus({preventScroll:true});
      };
      point.onpointermove = e => {
        if (!point.hasPointerCapture(e.pointerId)) return;
        const r = el("#stage").getBoundingClientRect();
        this.move(i, 100*(e.clientX-r.left)/r.width, 100*(e.clientY-r.top)/r.height);
      };
      point.onkeydown = e => {
        const delta = {ArrowLeft:[-1,0], ArrowRight:[1,0], ArrowUp:[0,-1], ArrowDown:[0,1]}[e.key];
        if (!delta) return;
        e.preventDefault();
        this.move(i, this.points[2*i]+delta[0], this.points[2*i+1]+delta[1]);
      };
      el("#layer").append(point);
      return point;
    });
    el("img").onload = () => { el("#stage").classList.add("ready"); this.draw(); };
    el("img").onerror = () => { el("#stage").classList.remove("ready"); this.draw(); };
    el("#refresh").onclick = () => this.loadImage();
    el("#reset").onclick = () => this.reset();
    el("#save").onclick = () => this.confirm(false);
    el("#clear").onclick = () => this.confirm(true);
    el("#cancel").onclick = () => { this.pending = null; this.draw(); };
    el("#apply").onclick = () => this.apply();
  }

  setConfig(config) {
    if (!/^camera\.\w+$/.test(config.entity) ||
        (config.image && !/^image\.\w+$/.test(config.image))) {
      throw new Error("Choose an ieGeek camera and an optional image entity.");
    }
    this.config = config;
    this.initialized = false;
    this.pending = null;
    this.dirty = false;
    if (this._hass) this.hass = this._hass;
  }

  set hass(hass) {
    this._hass = hass;
    if (!this.config) return;
    const state = hass.states[this.config.entity];
    const attrs = state?.attributes || {};
    this.vendor = !!attrs.vendor_human_area_supported;
    this.available = (this.vendor || !!attrs.human_area_supported) && state.state !== "unavailable";
    const previous = this.ackTime;
    this.ackTime = this.vendor ? attrs.vendor_human_area_requested_at : attrs.human_area_acknowledged_at;
    this.ack = this.vendor ? attrs.last_vendor_human_area_request : attrs.last_acknowledged_human_area;
    const label = this.vendor ? (this.ack?.length ? "Area requested via ieGeek" : "Clear requested via ieGeek")
      : (this.ack?.length ? "Area acknowledged" : "Clear acknowledged");
    this.el("#note").textContent = this.ackTime
      ? label + " · " + new Date(this.ackTime).toLocaleString() + " · Current state unverified"
      : "Current area unknown. The starting shape is a draft.";
    if (!this.available) {
      this.el("#note").textContent = "Choose an available ieGeek camera. For standalone cameras, enable setting requests in Configure.";
    }
    if (!this.initialized || (!this.wasAvailable && this.available && !this.dirty)) {
      this.initialized = true;
      this.loadImage();
      this.reset();
    } else if (previous !== this.ackTime && !this.busy && !this.dirty && !this.pending) {
      this.reset();
    } else {
      this.draw();
    }
    this.wasAvailable = this.available;
  }

  loadImage() {
    const source = this._hass.states[this.config.image || this.config.entity];
    const missing = this.vendor && !this.config.image && !source?.attributes.snapshot_received_at;
    this.el("#missing").textContent = missing
      ? "Press Refresh snapshot on the camera, then Reload image." : "No saved snapshot available";
    const url = missing ? null : source?.attributes.entity_picture;
    this.el("#stage").classList.remove("ready");
    if (url?.startsWith("/api/")) this.el("img").src = this._hass.hassUrl(url);
    else this.el("img").removeAttribute("src");
    this.draw();
  }

  reset() {
    this.points = this.ack?.length === 16 ? [...this.ack] : [...center];
    this.visible = this.ack?.length !== 0;
    this.dirty = false;
    this.el("output").textContent = this.visible
      ? "Drag the handles or use arrow keys. Reload image uses the latest saved frame."
      : "Choose Add area to start a new draft.";
    this.draw();
  }

  move(i, x, y) {
    if (this.busy || this.pending) return;
    const clamp = n => Math.max(0, Math.min(100, Math.round(n)));
    this.points.splice(2*i, 2, clamp(x), clamp(y));
    this.dirty = true;
    this.el("output").textContent = `Draft · Point ${i+1} · ${clamp(x)}% across, ${clamp(y)}% down`;
    this.draw();
  }

  draw() {
    const el = this.el;
    const locked = !!(this.pending || this.busy);
    el("#layer").hidden = !this.visible;
    el("polygon").setAttribute("points", this.points.join(" "));
    this.handles.forEach((point,i) => {
      const [x,y] = this.points.slice(i*2, i*2+2);
      point.style.left = x+"%";
      point.style.top = y+"%";
      point.disabled = locked;
      point.setAttribute("aria-label", `Point ${i+1}, ${x}% across, ${y}% down`);
    });
    el("#confirm").hidden = !this.pending;
    el("footer").hidden = !!this.pending;
    el("#reset").disabled = el("#refresh").disabled = locked;
    el("#clear").disabled = el("#apply").disabled = !this.available || !!this.busy;
    el("#save").textContent = this.visible ? "Save area" : "Add area";
    el("#save").disabled = locked || !this.available || !el("#stage").classList.contains("ready");
  }

  confirm(clear) {
    if (!clear && !this.visible) {
      this.visible = this.dirty = true;
      this.el("output").textContent = "Draft · Drag the handles or use arrow keys.";
      this.draw();
      return;
    }
    this.pending = clear ? "clear_human_area" : "set_human_area";
    const operation = clear ? "remove all human alarm areas" : "replace all human alarm areas with this shape";
    this.el("#confirm p").textContent = this.vendor
      ? "Ask ieGeek to " + operation + "? Camera state cannot be verified."
      : "Wake the camera and " + operation + "?";
    this.el("#apply").textContent = clear ? "Confirm clear" : "Confirm save";
    this.draw();
    this.el("#cancel").focus();
  }

  async apply() {
    if (!this.pending || this.busy) return;
    const action = this.pending;
    const config = this.config;
    const data = {entity_id:config.entity};
    if (action === "set_human_area") data.points = [...this.points];
    this.pending = null;
    this.busy = true;
    this.el("output").textContent = this.vendor
      ? "Sending request to ieGeek…" : "Waiting for the camera to acknowledge…";
    this.draw();
    try {
      await this._hass.callService("iegeek", action, data);
      if (this.config !== config) return;
      this.dirty = false;
      this.visible = !!data.points;
      if (!this.visible) this.points = [...center];
      this.el("output").textContent = this.vendor
        ? "Request accepted by ieGeek. Camera state unverified."
        : (this.visible ? "Area acknowledged." : "Clear acknowledged.");
    } catch (error) {
      this.el("output").textContent = error.message || "Camera request unconfirmed.";
    } finally {
      this.busy = false;
      this.draw();
    }
  }

  getCardSize() { return 7; }
}

customElements.define("iegeek-human-area", HumanAreaCard);
