// The private dashboard page (BP-1.8 §5.3). This HTML and script hold NO data: the script asks for the dashboard key,
// keeps it in localStorage["pcmcp_dash_key"], and sends it as the X-Dash-Key header to /v1/stats. Plain HTML/CSS/JS.

export const DASH_HTML = `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>PCMCP: installs that reported</title>
<style>
  body { font: 16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; margin: 0; background: #f7f7f8; color: #1d1d1f; }
  main { max-width: 960px; margin: 0 auto; padding: 24px; }
  h1 { font-size: 1.6rem; margin: 0 0 4px; }
  h2 { font-size: 1.1rem; margin: 24px 0 8px; }
  .note { color: #555; margin: 0 0 16px; }
  .card { background: #fff; border: 1px solid #ddd; border-radius: 10px; padding: 16px; margin-bottom: 16px; }
  .row { display: flex; flex-wrap: wrap; gap: 16px; align-items: center; }
  .big { font-size: 2rem; font-weight: 700; }
  table { border-collapse: collapse; width: 100%; }
  th, td { text-align: left; padding: 4px 8px; border-bottom: 1px solid #eee; }
  td.n, th.n { text-align: right; font-variant-numeric: tabular-nums; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; }
  .err { color: #b00020; font-weight: 600; }
  .legend span { display: inline-block; margin-right: 16px; }
  .sw { display: inline-block; width: 12px; height: 12px; border-radius: 2px; margin-right: 4px; vertical-align: middle; }
  button { font: inherit; padding: 6px 12px; border-radius: 6px; border: 1px solid #999; background: #fff; cursor: pointer; }
  input[type=password] { font: inherit; padding: 6px 8px; width: 320px; max-width: 100%; }
  svg { width: 100%; height: auto; }
  [hidden] { display: none !important; }
</style>
</head>
<body>
<main>
  <h1>Installs that reported</h1>
  <p class="note">Counts copies of PCMCP that sent a usage report. Not people. Not downloads. Days are UTC.</p>
  <form id="keyform" class="card" hidden>
    <label for="key">Dashboard key</label><br>
    <input id="key" type="password" autocomplete="off" spellcheck="false">
    <button type="submit">Open</button>
    <p id="keymsg" class="err" hidden></p>
  </form>
  <div id="board" hidden>
    <div class="card row">
      <label><input id="showci" type="checkbox"> Show test/robot installs</label>
      <button id="forget" type="button">Forget key</button>
      <span id="status" class="note"></span>
    </div>
    <div class="card">
      <div class="row">
        <div><div class="note">All installs that ever reported</div><div id="total" class="big">-</div></div>
        <div><div class="note">Test/robot installs hidden (last 30 days)</div><div id="hidden" class="big">-</div></div>
      </div>
    </div>
    <div class="card">
      <h2>Each day (last 30 days)</h2>
      <div class="legend"><span><i class="sw" style="background:#2563eb"></i>Active</span><span><i class="sw" style="background:#16a34a"></i>New</span><span><i class="sw" style="background:#d97706"></i>Returning</span></div>
      <div id="chart"></div>
    </div>
    <div class="grid">
      <div class="card"><h2>How many days each install was used</h2><table id="freq"></table></div>
      <div class="card"><h2>Tools used</h2><table id="tools"></table></div>
      <div class="card"><h2>Tools or commands with errors</h2><table id="errors"></table></div>
      <div class="card"><h2>Versions</h2><table id="versions"></table></div>
      <div class="card"><h2>Computer type (OS)</h2><table id="os"></table></div>
    </div>
  </div>
</main>
<script src="/dash.js"></script>
</body>
</html>
`;

export const DASH_JS = String.raw`(function () {
  "use strict";
  var KEY = "pcmcp_dash_key";
  var $ = function (id) { return document.getElementById(id); };

  function showForm(msg) {
    $("board").hidden = true;
    $("keyform").hidden = false;
    $("keymsg").hidden = !msg;
    $("keymsg").textContent = msg || "";
    $("key").value = "";
    $("key").focus();
  }

  function table(el, head, map) {
    el.textContent = "";
    var tr = document.createElement("tr");
    [head, "Count"].forEach(function (h, i) {
      var th = document.createElement("th"); th.textContent = h; if (i) th.className = "n"; tr.appendChild(th);
    });
    el.appendChild(tr);
    var keys = Object.keys(map);
    if (!keys.length) {
      var r = document.createElement("tr"), td = document.createElement("td");
      td.colSpan = 2; td.textContent = "None yet"; r.appendChild(td); el.appendChild(r);
      return;
    }
    keys.forEach(function (k) {
      var row = document.createElement("tr");
      var a = document.createElement("td"); a.textContent = k;
      var b = document.createElement("td"); b.className = "n"; b.textContent = String(map[k]);
      row.appendChild(a); row.appendChild(b); el.appendChild(row);
    });
  }

  function chart(days) {
    var W = 900, H = 260, L = 40, B = 30, T = 10, R = 10;
    var max = 1;
    days.forEach(function (d) { max = Math.max(max, d.active, d.new, d.returning); });
    var x = function (i) { return L + (days.length > 1 ? i * (W - L - R) / (days.length - 1) : 0); };
    var y = function (v) { return T + (H - T - B) * (1 - v / max); };
    var ns = "http://www.w3.org/2000/svg";
    var svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 " + W + " " + H);
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", "Active, new and returning installs per day");
    function el(name, attrs, text) {
      var e = document.createElementNS(ns, name);
      for (var k in attrs) e.setAttribute(k, attrs[k]);
      if (text !== undefined) e.textContent = text;
      svg.appendChild(e);
    }
    [0, max].forEach(function (v) {
      el("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), stroke: "#ddd" });
      el("text", { x: L - 6, y: y(v) + 4, "text-anchor": "end", "font-size": 12, fill: "#555" }, String(v));
    });
    [0, days.length - 1].forEach(function (i) {
      if (days[i]) el("text", { x: x(i), y: H - 8, "text-anchor": i ? "end" : "start", "font-size": 12, fill: "#555" }, days[i].day);
    });
    [["active", "#2563eb"], ["new", "#16a34a"], ["returning", "#d97706"]].forEach(function (s) {
      var pts = days.map(function (d, i) { return x(i) + "," + y(d[s[0]]); }).join(" ");
      el("polyline", { points: pts, fill: "none", stroke: s[1], "stroke-width": 2 });
    });
    $("chart").textContent = "";
    $("chart").appendChild(svg);
  }

  function load() {
    var key = localStorage.getItem(KEY);
    if (!key) { showForm(""); return; }
    $("keyform").hidden = true;
    $("board").hidden = false;
    $("status").textContent = "Loading...";
    var hide = $("showci").checked ? "0" : "1";
    fetch("/v1/stats?range=30&hide_ci=" + hide, { headers: { "X-Dash-Key": key }, cache: "no-store" })
      .then(function (r) {
        if (r.status === 401) { localStorage.removeItem(KEY); showForm("Wrong key. Try again."); return null; }
        if (!r.ok) { $("status").textContent = "Could not load the numbers (error " + r.status + "). Try again later."; return null; }
        return r.json();
      })
      .then(function (s) {
        if (!s) return;
        $("status").textContent = "Updated " + s.generated_at.replace("T", " ").replace("Z", " UTC");
        $("total").textContent = String(s.total_installs);
        $("hidden").textContent = String(s.hidden_ci_installs);
        chart(s.days);
        table($("freq"), "Days used", s.frequency);
        table($("tools"), "Tool", s.tools);
        table($("errors"), "Tool or command", s.errors);
        table($("versions"), "Version", s.versions);
        table($("os"), "OS", s.os);
      })
      .catch(function () { $("status").textContent = "Could not reach the server. Try again later."; });
  }

  $("keyform").addEventListener("submit", function (e) {
    e.preventDefault();
    var v = $("key").value.trim();
    if (!v) return;
    localStorage.setItem(KEY, v);
    load();
  });
  $("forget").addEventListener("click", function () { localStorage.removeItem(KEY); showForm(""); });
  $("showci").addEventListener("change", load);
  load();
})();
`;
