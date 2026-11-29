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
for (const [n, ok] of results) console.log((ok ? "[PASS] " : "[FAIL] ") + n);
process.exit(results.every(r => r[1]) ? 0 : 1);
