// PCMCP local analytics client. Plain ES module, no dependencies. Drop into any web UI (Figma Make output included).
// The UI keeps its own design; this file only talks to the owner's local PCMCP server (default http://127.0.0.1:8765).
// Nothing here ever sees a password or API key: keys are typed on a page served by the local server.

export class PcmcpError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

export class PcmcpClient {
  constructor({ api = "http://127.0.0.1:8765", storage = null, fetchImpl = null } = {}) {
    this.api = api.replace(/\/$/, "");
    this.token = null; this.manage = false;
    this.storage = storage;                  // optional sessionStorage-like object; stores the session token only
    this._fetch = fetchImpl || ((...a) => fetch(...a));
    const saved = storage && storage.getItem("pcmcp.session");
    if (saved) { try { const s = JSON.parse(saved); this.token = s.token; this.manage = !!s.manage; this.api = s.api || this.api; } catch (_) {} }
  }

  get paired() { return !!this.token; }

  // Is a PCMCP server running locally at all? (never throws)
  async available() {
    // Any HTTP answer means a server is there (old PCMCPs answer 401 without a token). Only a network failure means "not running".
    try { const r = await this._fetch(this.api + "/v1/health", { targetAddressSpace: "loopback" }); return r.ok || r.status === 401; }
    catch (_) { return false; }
  }

  // Step 1 of "Add Connection": the owner clicks Allow on a page served by their own PCMCP. Call from a click handler
  // (popup blockers). Resolves with {manage}. Rejects if denied, blocked, or the window closes.
  pair({ timeoutMs = 300000, windowRef = window, open = null } = {}) {
    const state = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, "0")).join("");
    const url = `${this.api}/approve?origin=${encodeURIComponent(windowRef.location.origin)}&state=${state}`;
    const w = open ? open(url) : windowRef.open(url, "pcmcp-pair", "width=520,height=560");
    if (!w) return Promise.reject(new PcmcpError(0, "popup blocked: allow popups, then try again"));
    return new Promise((resolve, reject) => {
      const done = (fn, v) => { windowRef.removeEventListener("message", onMsg); clearTimeout(t); clearInterval(poll); fn(v); };
      const onMsg = (ev) => {
        const d = ev.data;
        if (ev.origin !== new URL(this.api).origin || !d || d.type !== "pcmcp-pair" || d.state !== state) return;
        this.token = d.token; this.manage = !!d.manage; this.api = d.api || this.api;
        if (this.storage) this.storage.setItem("pcmcp.session", JSON.stringify({ token: this.token, manage: this.manage, api: this.api }));
        done(resolve, { manage: this.manage });
      };
      windowRef.addEventListener("message", onMsg);
      const t = setTimeout(() => done(reject, new PcmcpError(0, "pairing timed out")), timeoutMs);
      const poll = setInterval(() => { if (w.closed) done(reject, new PcmcpError(0, "the approval window was closed")); }, 700);
    });
  }

  unpair() { this.token = null; this.manage = false; if (this.storage) this.storage.removeItem("pcmcp.session"); }

  async _req(method, path, body) {
    if (!this.token) throw new PcmcpError(401, "not paired with PCMCP yet");
    let r;
    try {
      r = await this._fetch(this.api + path, { method, targetAddressSpace: "loopback",
        headers: { Authorization: "Bearer " + this.token, ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
        body: body !== undefined ? JSON.stringify(body) : undefined });
    } catch (e) { throw new PcmcpError(0, "cannot reach PCMCP on this computer (is it running? is the browser blocking local access?)"); }
    let j = null; try { j = await r.json(); } catch (_) {}
    if (r.status === 401) this.unpair();
    if (!r.ok) throw new PcmcpError(r.status, (j && j.error) || `HTTP ${r.status}`);
    return j;
  }

  // reads
  connectors()                        { return this._req("GET", "/v1/connectors"); }       // {connectors:[{type,title,auth,available}], mcp_presets}
  connections()                       { return this._req("GET", "/v1/connections"); }      // {connections:[{id,type,label,metrics,has_secret,last_collected,last_status,...}]}
  availableMetrics(id)                { return this._req("GET", `/v1/connections/${encodeURIComponent(id)}/metrics`); }
  summary(connection)                 { return this._req("GET", "/v1/summary" + (connection ? `?connection=${encodeURIComponent(connection)}` : "")); }
  update() { return this._req("GET", "/v1/update"); }
  saveReport(report) { return this._req("POST", "/v1/reports/save", { report }); }
  applyUpdate() { return this._req("POST", "/v1/update/apply", {}); }
  async health() { try { const r = await this._fetch(this.api + "/v1/health", { targetAddressSpace: "loopback" }); return r.ok ? await r.json() : null } catch (_) { return null } }
  history(connection, metric, limit = 100) { return this._req("GET", `/v1/history?connection=${encodeURIComponent(connection)}&metric=${encodeURIComponent(metric)}&limit=${limit}`); }
  changes({ source, limit = 50 } = {}) { return this._req("GET", `/v1/changes?limit=${limit}` + (source ? `&source=${encodeURIComponent(source)}` : "")); }
  sources()                           { return this._req("GET", "/v1/sources"); }
  rules()                             { return this._req("GET", "/v1/rules"); }
  receipts(limit = 50)                { return this._req("GET", `/v1/receipts?limit=${limit}`); }
  privacy()                           { return this._req("GET", "/v1/privacy"); }
  reporting()                         { return this._req("GET", "/v1/reporting"); }
  setReporting(choice)                { return this._req("POST", "/v1/reporting", { choice }); }
  downloadsTotal()                    { return this._req("GET", "/v1/downloads/total"); }
  notifications(limit = 20)           { return this._req("GET", `/v1/notifications?limit=${limit}`); }
  reportingHistory(limit = 50)        { return this._req("GET", `/v1/reporting/history?limit=${limit}`); }
  states(id)                          { return this._req("GET", `/v1/connections/${encodeURIComponent(id)}/states`); }
  game()                              { return this._req("GET", "/v1/game"); }
  saveGameConfig(cfg)                 { return this._req("POST", "/v1/game/config", cfg); }

  // Add Connection flow (needs a session approved with manage, and the server started with --allow-manage)
  addConnection({ type, label, params = {}, metrics } = {}) { return this._req("POST", "/v1/connections", { type, label, params, ...(metrics ? { metrics } : {}) }); }
  chooseMetrics(id, metrics)          { return this._req("POST", `/v1/connections/${encodeURIComponent(id)}/metrics`, { metrics }); }
  collect(id)                         { return this._req("POST", `/v1/connections/${encodeURIComponent(id)}/collect`, {}); }
  removeConnection(id, purge = false) { return this._req("DELETE", `/v1/connections/${encodeURIComponent(id)}${purge ? "?purge=1" : ""}`); }
  updateMeta(id, meta)                { return this._req("POST", `/v1/connections/${encodeURIComponent(id)}/meta`, meta); }
  setEnabled(id, enabled)             { return this._req("POST", `/v1/connections/${encodeURIComponent(id)}/enabled`, { enabled }); }
  addRule(spec)                       { return this._req("POST", "/v1/rules", spec); }
  removeRule(id)                      { return this._req("DELETE", `/v1/rules/${encodeURIComponent(id)}`); }

  // For key-based connectors (GitHub traffic token, YouTube API key, ads/business): opens a local page where the owner
  // types the key. Call from a click handler (popup blockers). Resolves with {saved, connection, url}.
  async enterKey(id, { timeoutMs = 300000, windowRef = window, open = null } = {}) {
    const state = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, "0")).join("");
    const w = open ? open("about:blank") : windowRef.open("about:blank", "pcmcp-key", "width=520,height=420");
    if (!w) throw new PcmcpError(0, "popup blocked: allow popups, then try again");
    let url;
    try {
      const origin = windowRef.location && windowRef.location.origin;
      const body = { state, ...(origin ? { origin } : {}) };
      ({ url } = await this._req("POST", `/v1/connections/${encodeURIComponent(id)}/secret-link`, body));
    } catch (e) {
      try { w.close(); } catch (_) {}
      throw e;
    }
    if (w.closed) return { saved: false, connection: id, url };
    const expectedOrigin = new URL(url).origin;
    return await new Promise((resolve, reject) => {
      const done = (fn, v) => { windowRef.removeEventListener("message", onMsg); clearTimeout(t); clearInterval(poll); fn(v); };
      const onMsg = (ev) => {
        const d = ev.data;
        if (ev.origin !== expectedOrigin || !d || d.type !== "pcmcp-secret" || d.state !== state || d.connection !== id) return;
        done(resolve, { saved: true, connection: id, url });
      };
      windowRef.addEventListener("message", onMsg);
      try {
        if (w.location && typeof w.location.replace === "function") w.location.replace(url);
        else if (w.location) w.location.href = url;
      } catch (e) {
        try { w.close(); } catch (_) {}
        done(reject, e);
        return;
      }
      const t = setTimeout(() => done(reject, new PcmcpError(0, "key entry timed out")), timeoutMs);
      const poll = setInterval(() => { if (w.closed) done(resolve, { saved: false, connection: id, url }); }, 400);
    });
  }
}

// Map a connection's status text into the status tags the specs use. Never invents values.
export function statusTag(conn) {
  if (conn && conn.enabled === false) return "paused";
  const s = conn && conn.last_status;
  if (!s) return "pending";
  if (s.startsWith("ok")) return "ok";
  if (s.startsWith("partial")) return "partial";
  if (s.startsWith("skipped")) return "skipped";
  if (s.startsWith("error")) return "error";
  return "unknown";
}
