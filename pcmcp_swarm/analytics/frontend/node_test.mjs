// Runs the client against a LIVE local server. Usage: node node_test.mjs <api> <sessionToken> <origin>
import { PcmcpClient, PcmcpError, statusTag } from "./pcmcp-client.js";
const [api, token, origin] = process.argv.slice(2);
const results = [];
const check = (n, ok) => results.push([n, !!ok]);
// node's fetch lets us set Origin only via a custom header call; emulate the browser's Origin header
const fetchImpl = (u, o = {}) => fetch(u, { ...o, headers: { ...(o.headers || {}), Origin: origin } });
const c = new PcmcpClient({ api, fetchImpl });
check("unpaired client refuses without calling the network", await c.connections().then(() => false, e => e instanceof PcmcpError && e.status === 401));
check("available() sees the running server", await c.available());
c.token = token; c.manage = true;
const cn = await c.connectors();
check("connectors() lists types with auth kind", cn.connectors.some(x => x.type === "pypi" && x.auth === "none") && cn.connectors.some(x => x.auth === "api_key"));
const created = await c.addConnection({ type: "pypi", label: "client-test", params: { package: "pcmcp" } });
check("addConnection returns a connection without secrets", created.id && !("secret" in created));
const am = await c.availableMetrics(created.id);
check("availableMetrics lists metrics", am.metrics.length > 0);
const ch = await c.chooseMetrics(created.id, [am.metrics[0].name]);
check("chooseMetrics selects one", ch.metrics.length === 1);
check("statusTag is pending before first collect", statusTag((await c.connections()).connections.find(x => x.id === created.id)) === "pending");
const pr = await c.privacy();
check("privacy() separates the four buckets", pr.shared_with_developers && pr.shared_with_developers.sent === false);
await c.removeConnection(created.id, true);
check("removeConnection removes it", !(await c.connections()).connections.some(x => x.id === created.id));
const bad = new PcmcpClient({ api, fetchImpl: (u, o = {}) => fetch(u, { ...o, headers: { ...(o.headers || {}), Origin: "https://evil.example" } }) });
bad.token = token;
check("a session token used from another origin is refused by the server (403)", await bad.connections().then(() => false, e => e.status === 403));

// enterKey() popup lifecycle tests (synchronous about:blank, failure cleanup, postMessage completion, close without saving)
const gh = await c.addConnection({ type: "github", label: "key-test", params: { repo: "a/b" } });
const mkWin = () => {
  const listeners = new Set();
  return {
    location: { origin },
    addEventListener: (_, fn) => listeners.add(fn),
    removeEventListener: (_, fn) => listeners.delete(fn),
    emit: (ev) => { for (const fn of [...listeners]) fn(ev); },
  };
};
// 1. Synchronous about:blank open + postMessage completion
let openedUrl = null;
const popup1 = { closed: false, location: { href: "", replace(u) { this.href = u; } }, close() { this.closed = true; } };
const wref1 = mkWin();
const p1 = c.enterKey(gh.id, { windowRef: wref1, open: (u) => { openedUrl = u; return popup1; } });
check("enterKey opens about:blank synchronously before awaiting secret-link", openedUrl === "about:blank");
await new Promise(r => setTimeout(r, 150));
check("enterKey navigates popup to /secret URL", popup1.location.href.includes("/secret?t="));
const secretRes = await fetch(popup1.location.href);
const secretHtml = await secretRes.text();
const formTok = secretHtml.match(/name=t value=([\w-]+)/)[1];
const postRes = await fetch(new URL("/secret", api), {
  method: "POST",
  headers: { "Content-Type": "application/x-www-form-urlencoded", Origin: "null", "Sec-Fetch-Site": "same-origin" },
  body: `t=${encodeURIComponent(formTok)}&k=ghp_test123456`
});
const postHtml = await postRes.text();
const msgMatch = postHtml.match(/postMessage\((\{.*?\}),("(?:[^"\\]|\\.)*")\)/);
check("POST /secret returns postMessage with exact origin and no secret", !!msgMatch && JSON.parse(msgMatch[2]) === origin && !postHtml.includes("ghp_test123456"));
// Wrong origin should be ignored
wref1.emit({ origin: "https://evil.example", data: JSON.parse(msgMatch[1]) });
// Matching origin resolves enterKey with saved: true
wref1.emit({ origin: new URL(popup1.location.href).origin, data: JSON.parse(msgMatch[1]) });
const r1 = await p1;
check("enterKey resolves {saved: true} on matching pcmcp-secret postMessage", r1 && r1.saved === true && r1.connection === gh.id);
// 2. Closing window without saving resolves {saved: false}
const popup2 = { closed: false, location: { href: "", replace(u) { this.href = u; } }, close() { this.closed = true; } };
const wref2 = mkWin();
const p2 = c.enterKey(gh.id, { windowRef: wref2, open: () => popup2 });
await new Promise(r => setTimeout(r, 150));
popup2.closed = true;
const r2 = await p2;
check("enterKey resolves {saved: false} when popup closes without saving", r2 && r2.saved === false && r2.connection === gh.id);
// 3. API failure closes the synchronously-opened popup
const popup3 = { closed: false, location: { href: "" }, close() { this.closed = true; } };
const failedClosed = await c.enterKey("nonexistent-conn-id", { windowRef: mkWin(), open: () => popup3 }).then(() => false, () => popup3.closed === true);
check("enterKey closes popup if secret-link request fails", failedClosed);
await c.removeConnection(gh.id, true);

// --- available() status handling & timeout / abort tests (mock fetch) ---
const statusClient = (status) => new PcmcpClient({ api, fetchImpl: async () => ({ status, ok: status >= 200 && status < 300, json: async () => ({}) }) });
check("available() returns true for HTTP 200", await statusClient(200).available());
check("available() returns true for HTTP 401", await statusClient(401).available());
check("available() returns true for HTTP 403", await statusClient(403).available());
check("available() returns true for HTTP 500", await statusClient(500).available());
const netFailClient = new PcmcpClient({ api, fetchImpl: async () => { throw new TypeError("fetch failed"); } });
check("available() returns false on network failure", (await netFailClient.available()) === false);

const hangFetch = (_u, o = {}) => new Promise((_res, rej) => {
  if (o.signal?.aborted) { rej(Object.assign(new Error("aborted"), { name: "AbortError" })); return; }
  o.signal?.addEventListener("abort", () => rej(Object.assign(new Error("aborted"), { name: "AbortError" })), { once: true });
});
const hangClient = new PcmcpClient({ api, fetchImpl: hangFetch, timeoutMs: 40, healthTimeoutMs: 40 });
hangClient.token = token;
check("available() aborts and returns false on timeout", (await hangClient.available()) === false);
check("health() aborts and returns null on timeout", (await hangClient.health()) === null);
check("_req() aborts with timedOut PcmcpError on timeout", await hangClient.summary().then(() => false, e => e instanceof PcmcpError && e.status === 0 && e.timedOut === true));

let callCount = 0;
const recoverClient = new PcmcpClient({
  api,
  timeoutMs: 40,
  fetchImpl: (u, o = {}) => {
    callCount++;
    if (callCount === 1) return hangFetch(u, o);
    return Promise.resolve({ status: 200, ok: true, json: async () => ({ latest: [] }) });
  },
});
recoverClient.token = token;
const firstTimedOut = await recoverClient.summary().then(() => false, e => e instanceof PcmcpError && e.timedOut === true);
const secondOk = await recoverClient.summary().then(r => Array.isArray(r.latest), () => false);
check("_req() timeout cleans up so the next request succeeds", firstTimedOut && secondOk);

const extCtrl = new AbortController();
const extClient = new PcmcpClient({ api, fetchImpl: hangFetch, timeoutMs: 5000 });
extClient.token = token;
setTimeout(() => extCtrl.abort(), 20);
check("_req() respects external AbortSignal cancellation", await extClient.summary(undefined, { signal: extCtrl.signal }).then(() => false, e => e instanceof PcmcpError && e.status === 0 && e.aborted === true));

for (const [n, ok] of results) console.log((ok ? "[PASS] " : "[FAIL] ") + n);
process.exit(results.every(r => r[1]) ? 0 : 1);
