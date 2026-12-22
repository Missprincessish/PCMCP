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
const errClient = new PcmcpClient({ api, fetchImpl: async () => ({ ok: false, status: 500 }) });
check("available() returns true for non-401 HTTP error responses", await errClient.available());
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
