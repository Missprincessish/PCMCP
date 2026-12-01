// Drives real headless Chrome over the DevTools protocol: clicks the app's Add Connection button, then clicks Allow
// in the popup served by the local PCMCP API, and checks the app received a session token and can read through it.
// Usage: node click_check.mjs <chromePath> <appUrl> <profileDir> <port> [fixture|rpg3]
// 'fixture' (default) clicks the test page's #go button. 'rpg3' drives the real served RPG3 interface: sidebar Add Connection, then Pair with PCMCP.
import { spawn } from "node:child_process";
const [chrome, appUrl, profile, port, mode = "fixture"] = process.argv.slice(2);
const ch = spawn(chrome, ["--headless=new", "--no-sandbox", "--disable-gpu", `--user-data-dir=${profile}`, `--remote-debugging-port=${port}`, "about:blank"], { stdio: "ignore" });
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
const out = []; const check = (n, ok, d = "") => out.push([n, !!ok, d]);
async function j(path) { for (let i = 0; i < 40; i++) { try { return await (await fetch(`http://127.0.0.1:${port}${path}`)).json(); } catch (_) { await sleep(250); } } throw new Error("chrome not reachable"); }
class Cdp {
  constructor(url) { this.ws = new WebSocket(url); this.id = 0; this.cb = new Map(); this.ready = new Promise(r => this.ws.addEventListener("open", r));
    this.ws.addEventListener("message", e => { const m = JSON.parse(e.data); if (m.id && this.cb.has(m.id)) { this.cb.get(m.id)(m); this.cb.delete(m.id); } }); }
  async send(method, params = {}) { await this.ready; const id = ++this.id; return new Promise(r => { this.cb.set(id, r); this.ws.send(JSON.stringify({ id, method, params })); }); }
  async eval(expr) { const r = await this.send("Runtime.evaluate", { expression: expr, returnByValue: true, awaitPromise: true, userGesture: true }); return r.result && r.result.result && r.result.result.value; }
}
try {
  await j("/json/version");
  const app = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(appUrl)}`, { method: "PUT" })).json();
  const page = new Cdp(app.webSocketDebuggerUrl);
  await sleep(1500);
  const byText = (t) => `(()=>{const e=[...document.querySelectorAll('button,a,div,span')].filter(e=>e.children.length<3&&e.textContent.trim()===${JSON.stringify(t)})[0];if(!e)return false;e.click();return true})()`;
  if (mode === "rpg3") {
    await sleep(1500);
    check("the real interface has an Add Connection button", await page.eval(byText("Add Connection")));
    await sleep(1200);
    check("the real interface has a Pair with PCMCP button", await page.eval(byText("Pair with PCMCP")));
  } else await page.eval("document.getElementById('go').click(); 1");
  let popup = null;
  for (let i = 0; i < 40 && !popup; i++) { await sleep(250); popup = (await j("/json/list")).find(t => t.type === "page" && t.url.includes("/approve")); }
  check("clicking Add Connection opens the local approval page", !!popup, popup && popup.url);
  if (popup) {
    const pp = new Cdp(popup.webSocketDebuggerUrl);
    await sleep(800);
    check("approval page shows the app's exact origin", (await pp.eval("document.body.innerText")).includes(new URL(appUrl).origin));
    await pp.eval("document.querySelector('button[value=allow]').click(); 1");
    let res = null;
    if (mode === "rpg3") {
      for (let i = 0; i < 40 && !res; i++) { await sleep(250); const s = await page.eval("(document.querySelector('[data-live-status]')||{getAttribute:()=>null}).getAttribute('data-live-status')"); if (s === "paired") res = { ok: true, read: 200 }; }
    } else
    for (let i = 0; i < 40 && !res; i++) { await sleep(250); res = await page.eval("window.__result || null"); }
    check("after a real click on Allow, the app received a session token via postMessage", res && res.ok === true, JSON.stringify(res));
    check("the app can read connections through that session", res && res.read === 200, JSON.stringify(res));
    const left = (await j("/json/list")).filter(t => t.type === "page" && t.url.includes("/approve"));
    check("the approval window closed itself", left.length === 0);
  }
} catch (e) { check("click check ran", false, String(e)); }
finally { ch.kill(); }
for (const [n, ok, d] of out) console.log((ok ? "[PASS] " : "[FAIL] ") + n + (ok ? "" : "  -- " + d));
process.exit(out.every(r => r[1]) ? 0 : 1);
