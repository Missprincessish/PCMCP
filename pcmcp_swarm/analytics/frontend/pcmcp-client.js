// PCMCP local analytics client. Plain ES module, no dependencies. Drop into any web UI (Figma Make output included).
// The UI keeps its own design; this file only talks to the owner's local PCMCP server (default http://127.0.0.1:8765).
// Nothing here ever sees a password or API key: keys are typed on a page served by the local server.

export class PcmcpError extends Error {
  constructor(status, message, opts = {}) {
    super(message);
    this.status = status;
    if (opts.timedOut) this.timedOut = true;
    if (opts.aborted) this.aborted = true;
  }
}

export class PcmcpClient {
  constructor({ api = "http://127.0.0.1:8765", storage = null, fetchImpl = null, timeoutMs = 8000, healthTimeoutMs = 3000 } = {}) {
    this.api = api.replace(/\/$/, "");
    this.token = null; this.manage = false;
    this.storage = storage;                  // optional sessionStorage-like object; stores the session token only
    this._fetch = fetchImpl || ((...a) => fetch(...a));
    this.timeoutMs = timeoutMs;
    this.healthTimeoutMs = healthTimeoutMs;
    this.lastHealthStatus = 0;
    const saved = storage && storage.getItem("pcmcp.session");
    if (saved) { try { const s = JSON.parse(saved); this.token = s.token; this.manage = !!s.manage; this.api = s.api || this.api; } catch (_) {} }
  }

  get paired() { return !!this.token; }

  _withTimeout(timeoutMs, externalSignal = null) {
    const ctrl = new AbortController();
    let timedOut = false;
    let onAbort = null;
    if (externalSignal) {
      if (externalSignal.aborted) ctrl.abort(externalSignal.reason);
      else {
        onAbort = () => ctrl.abort(externalSignal.reason);
        externalSignal.addEventListener("abort", onAbort, { once: true });
      }
    }
    const timer = timeoutMs > 0 ? setTimeout(() => { timedOut = true; ctrl.abort(); }, timeoutMs) : null;
    const cleanup = () => {
      if (timer !== null) clearTimeout(timer);
      if (externalSignal && onAbort) externalSignal.removeEventListener("abort", onAbort);
    };
    return { signal: ctrl.signal, isTimedOut: () => timedOut, cleanup };
  }

  // Is a PCMCP server running locally at all? (never throws)
  async available(opts = {}) {
    // Any HTTP answer (status > 0) means a server is reachable. Only network errors or timeouts mean "not running".
    const timeoutMs = opts.timeoutMs ?? this.healthTimeoutMs;
    const { signal, cleanup } = this._withTimeout(timeoutMs, opts.signal || null);
    try {
      const r = await this._fetch(this.api + "/v1/health", { targetAddressSpace: "loopback", signal });
      this.lastHealthStatus = r.status || 0;
      return r.status > 0;
    } catch (_) {
      this.lastHealthStatus = 0;
      return false;
    } finally {
      cleanup();
    }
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

  async _req(method, path, body, opts = {}) {
    if (!this.token) throw new PcmcpError(401, "not paired with PCMCP yet");
    const timeoutMs = opts.timeoutMs ?? this.timeoutMs;
    const externalSignal = opts.signal || null;
    const { signal, isTimedOut, cleanup } = this._withTimeout(timeoutMs, externalSignal);
    let r;
    let j = null;
    try {
      try {
        r = await this._fetch(this.api + path, { method, targetAddressSpace: "loopback", signal,
          headers: { Authorization: "Bearer " + this.token, ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
          body: body !== undefined ? JSON.stringify(body) : undefined });
      } catch (e) {
        if (isTimedOut()) throw new PcmcpError(0, "request timed out", { timedOut: true });
        if (externalSignal && externalSignal.aborted) throw new PcmcpError(0, "request aborted", { aborted: true });
        throw new PcmcpError(0, "cannot reach PCMCP on this computer (is it running? is the browser blocking local access?)");
      }
      try { j = await r.json(); } catch (_) {
        if (isTimedOut()) throw new PcmcpError(0, "request timed out", { timedOut: true });
        if (externalSignal && externalSignal.aborted) throw new PcmcpError(0, "request aborted", { aborted: true });
      }
    } finally {
      cleanup();
    }
    if (r.status === 401) this.unpair();
    if (!r.ok) throw new PcmcpError(r.status, (j && j.error) || `HTTP ${r.status}`);
    return j;
  }

  // reads
  connectors(opts)                    { return this._req("GET", "/v1/connectors", undefined, opts); }       // {connectors:[{type,title,auth,available}], mcp_presets}
  connections(opts)                   { return this._req("GET", "/v1/connections", undefined, opts); }      // {connections:[{id,type,label,metrics,has_secret,last_collected,last_status,...}]}
  availableMetrics(id, opts)          { return this._req("GET", `/v1/connections/${encodeURIComponent(id)}/metrics`, undefined, opts); }
  summary(connection, opts)           { return this._req("GET", "/v1/summary" + (connection ? `?connection=${encodeURIComponent(connection)}` : ""), undefined, opts); }
  update(opts)                        { return this._req("GET", "/v1/update", undefined, opts); }
  saveReport(report)                  { return this._req("POST", "/v1/reports/save", { report }); }
  applyUpdate()                       { return this._req("POST", "/v1/update/apply", {}); }
  async health(opts = {}) {
    const timeoutMs = opts.timeoutMs ?? this.healthTimeoutMs;
    const { signal, cleanup } = this._withTimeout(timeoutMs, opts.signal || null);
    try {
      const r = await this._fetch(this.api + "/v1/health", { targetAddressSpace: "loopback", signal });
      this.lastHealthStatus = r.status || 0;
      return r.ok ? await r.json() : null;
    } catch (_) {
      this.lastHealthStatus = 0;
      return null;
    } finally {
      cleanup();
    }
  }
  history(connection, metric, limit = 100, opts) { return this._req("GET", `/v1/history?connection=${encodeURIComponent(connection)}&metric=${encodeURIComponent(metric)}&limit=${limit}`, undefined, opts); }
  changes({ source, limit = 50, signal, timeoutMs } = {}) { return this._req("GET", `/v1/changes?limit=${limit}` + (source ? `&source=${encodeURIComponent(source)}` : ""), undefined, { signal, timeoutMs }); }
  sources(opts)                       { return this._req("GET", "/v1/sources", undefined, opts); }
  rules(opts)                         { return this._req("GET", "/v1/rules", undefined, opts); }
  receipts(limit = 50, opts)          { return this._req("GET", `/v1/receipts?limit=${limit}`, undefined, opts); }
  privacy(opts)                       { return this._req("GET", "/v1/privacy", undefined, opts); }
  reporting(opts)                     { return this._req("GET", "/v1/reporting", undefined, opts); }
  setReporting(choice)                { return this._req("POST", "/v1/reporting", { choice }); }
  downloadsTotal(opts)                { return this._req("GET", "/v1/downloads/total", undefined, opts); }
  notifications(limit = 20, opts)     { return this._req("GET", `/v1/notifications?limit=${limit}`, undefined, opts); }
  reportingHistory(limit = 50, opts)  { return this._req("GET", `/v1/reporting/history?limit=${limit}`, undefined, opts); }
  states(id, opts)                    { return this._req("GET", `/v1/connections/${encodeURIComponent(id)}/states`, undefined, opts); }
  game(opts)                          { return this._req("GET", "/v1/game", undefined, opts); }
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
