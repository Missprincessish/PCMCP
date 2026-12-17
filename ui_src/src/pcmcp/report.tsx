// Generate report (1.5.0): the report is shown right here in the page. Downloading it is optional.
import { useState } from "react";
import { useLive, metricLabel, formatValue, ago } from "./live";

type Row = { metric: string; value: string; read: string };
type Src = { label: string; type: string; status: string; last: string; rows: Row[] };
type Section = { id: string; title: string; sources: Src[]; empty?: string };
export type Report = { title: string; range: string; generated: string; sections: Section[] };

const SECTIONS: [string, string, string[], string][] = [
  ["health", "Health summary", ["local"], "System Health is not connected"],
  ["files", "Files & Storage", ["files"], "No folders are watched"],
  [
    "growth",
    "Growth and engagement",
    ["pypi", "github", "youtube", "instagram", "tiktok", "threads", "facebook_page", "pinterest"],
    "No growth source (PyPI, GitHub, YouTube, Instagram, TikTok, Threads, Facebook Page, Pinterest) is connected",
  ],
  [
    "web",
    "Website and email",
    ["plausible", "mailchimp"],
    "No website (Plausible) or email list (Mailchimp) is connected",
  ],
  ["installs", "Installs and returning users", ["posthog"], "Install counting is not connected"],
  ["ads", "Advertising", ["meta_ads", "csv_ads"], "No ad account or ad export is connected"],
  [
    "business",
    "Business",
    ["stripe", "shopify", "gumroad", "csv_business"],
    "No sales source is connected",
  ],
  ["agents", "AI agents", ["deja"], "No AI agent source is connected"],
];

const RANGE_DAYS: Record<string, number> = {
  "7 days": 7,
  "30 days": 30,
  "90 days": 90,
  "12 months": 365,
};
const inSection = (types: string[], c: { type: string; params: any }) =>
  types.includes(c.type) ||
  (c.type === "csv" && types.includes("csv_" + String(c.params?.kind || "other")));

export function buildReport(L: ReturnType<typeof useLive>, range: string, pick: string[]): Report {
  const cut = RANGE_DAYS[range]
    ? new Date(Date.now() - RANGE_DAYS[range] * 86400000).toISOString().slice(0, 10)
    : "";
  const known = SECTIONS.flatMap((x) => x[2]);
  const table = [
    ...SECTIONS,
    ["other", "Other sources", ["__other__"], "No other sources"] as [
      string,
      string,
      string[],
      string,
    ],
  ];
  const sections: Section[] = table
    .filter(([id]) => pick.includes(id) || (id === "other" && pick.length > 1))
    .map(([id, title, types, why]) => {
      const conns =
        id === "other"
          ? L.connections.filter((c) => !known.includes(c.type) && !inSection(known, c))
          : L.connections.filter((c) => inSection(types, c));
      const sources = conns.map((c) => ({
        label: c.label,
        type: c.type,
        status: String(c.last_status || "not read yet"),
        last: c.last_collected || "",
        rows: L.latest
          .filter(
            (r) =>
              r.connection === c.id &&
              c.metrics.includes(r.metric) &&
              (!cut || !(r as any).dims?.day || (r as any).dims.day >= cut),
          )
          .sort(
            (a: any, b: any) =>
              String(b.dims?.day || "").localeCompare(String(a.dims?.day || "")) ||
              a.metric.localeCompare(b.metric),
          )
          .map((r) => {
            const d = (r as any).dims || {};
            const tag = [d.currency, d.agent, d.project, d.list, d.account]
              .filter(Boolean)
              .join(" · ");
            return {
              metric: metricLabel(r.metric) + (tag ? ` · ${tag}` : ""),
              value: formatValue(r.value, r.unit),
              read: d.day ? `data for ${d.day}` : `read ${r.ts.slice(0, 16).replace("T", " ")}`,
            };
          }),
      }));
      return { id, title, sources, ...(sources.length ? {} : { empty: why }) };
    })
    .filter((sec) => sec.id !== "other" || sec.sources.length);
  if (pick.includes("goals"))
    sections.push({
      id: "goals",
      title: "Goal progress",
      sources: [],
      empty: "PCMCP has no goal setting yet",
    });
  return { title: "PCMCP Report", range, generated: new Date().toISOString(), sections };
}

const esc = (s: string) =>
  s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);
export function reportHtml(r: Report) {
  const body = r.sections
    .map(
      (s) =>
        `<h2>${esc(s.title)}</h2>` +
        (s.empty
          ? `<p class=e>${esc(s.empty)}. Nothing is filled in.</p>`
          : s.sources
              .map(
                (src) =>
                  `<h3>${esc(src.label)} <small>${esc(src.type)} · ${esc(src.status)} · last read ${esc(src.last || "never")}</small></h3>` +
                  (src.rows.length
                    ? `<table><tr><th>Metric</th><th>Value</th><th>Date</th></tr>${src.rows.map((x) => `<tr><td>${esc(x.metric)}</td><td>${esc(x.value)}</td><td>${esc(x.read)}</td></tr>`).join("")}</table>`
                    : "<p class=e>No values stored yet.</p>"),
              )
              .join("")),
    )
    .join("");
  return `<!doctype html><meta charset=utf-8><title>${esc(r.title)}</title><style>body{font:14px system-ui;max-width:900px;margin:30px auto;padding:0 20px;color:#111}h1{margin:0}h2{margin-top:28px;border-bottom:2px solid #111}h3 small{font-weight:400;color:#555;font-size:12px}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:5px 8px;text-align:left}.e{color:#666}</style><h1>${esc(r.title)}</h1><p>Range: ${esc(r.range)} · Generated ${esc(r.generated)} · Real readings from PCMCP on this computer only.</p>${body}`;
}

function save(name: string, data: string, type: string) {
  const w = (window as any).webkit?.messageHandlers?.pcmcp;
  if (w) {
    w.postMessage({ cmd: "save", name, data });
    return;
  } // PCMCP app: native Save dialog
  const url = URL.createObjectURL(new Blob([data], { type }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function ReportBuilder({ range, notify }: { range: string; notify: (s: string) => void }) {
  const L = useLive();
  const [pick, setPick] = useState([
    "health",
    "files",
    "growth",
    "web",
    "installs",
    "ads",
    "business",
    "agents",
    "goals",
  ]);
  const [shown, setShown] = useState(false);
  const toggle = (id: string) =>
    setPick(pick.includes(id) ? pick.filter((x) => x !== id) : [...pick, id]);
  // built from the live data on every render, so it reflects the read just made (and any read after it)
  const report: Report | null = shown && L.status === "paired" ? buildReport(L, range, pick) : null;
  const generate = async () => {
    if (L.status !== "paired") {
      notify("PCMCP is not connected to this page yet, so there is nothing real to report.");
      return;
    }
    await L.refresh();
    setShown(true);
  };
  if (report)
    return (
      <div className="report-view" data-report-view>
        <div className="report-actions">
          <button className="secondary-button" onClick={() => setShown(false)}>
            ← Change sections
          </button>
          <button
            className="secondary-button"
            onClick={() => {
              save("pcmcp-report.html", reportHtml(report), "text/html");
              notify("Report saved as a web page");
            }}
          >
            Download HTML
          </button>
          <button
            className="secondary-button"
            onClick={() => {
              save("pcmcp-report.json", JSON.stringify(report, null, 2), "application/json");
              notify("Report saved as JSON");
            }}
          >
            Download JSON
          </button>
          <button
            className="secondary-button"
            onClick={() => {
              const app = (window as any).webkit?.messageHandlers?.pcmcp;
              if (app) {
                app.postMessage({ cmd: "openHTML", html: reportHtml(report) });
                notify("Opened in your browser: use File > Print there");
                return;
              }
              const w = window.open("", "_blank");
              if (w) {
                w.document.write(reportHtml(report));
                w.document.close();
                w.print();
              } else notify("Allow pop-ups to print");
            }}
          >
            Print
          </button>
        </div>
        <p className="real-note">
          Generated {new Date(report.generated).toLocaleString()} · {report.range} · real readings
          only; empty sections say why.
        </p>
        {report.sections.map((s) => (
          <section key={s.id} className="report-section" data-report-section={s.id}>
            <h3>{s.title}</h3>
            {s.empty ? (
              <p className="real-note">{s.empty}. Nothing is filled in.</p>
            ) : (
              s.sources.map((src, i) => (
                <div key={i} className="report-source">
                  <b>{src.label}</b>{" "}
                  <small>
                    {src.type} · last read {ago(src.last)}
                    {/^(error|partial)/.test(src.status) ? ` · ${src.status}` : ""}
                  </small>
                  {src.rows.length ? (
                    <table>
                      <thead>
                        <tr>
                          <th>Metric</th>
                          <th>Value</th>
                          <th>Date</th>
                        </tr>
                      </thead>
                      <tbody>
                        {src.rows.map((r, j) => (
                          <tr key={j}>
                            <td>{r.metric}</td>
                            <td>{r.value}</td>
                            <td>{r.read}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  ) : (
                    <p className="real-note">
                      No values stored yet. Press Read now on this connection.
                    </p>
                  )}
                </div>
              ))
            )}
          </section>
        ))}
      </div>
    );
  return (
    <div className="report-builder">
      <p>
        Pick the sections, then Generate. The report appears right here; downloading it is optional.
        It contains only real readings from your PCMCP; a section with nothing to show says why.
      </p>
      {[
        ["health", "Health summary"],
        ["files", "Files & Storage"],
        ["growth", "Growth and engagement"],
        ["web", "Website and email"],
        ["installs", "Installs and returning users"],
        ["ads", "Advertising"],
        ["business", "Business"],
        ["agents", "AI agents"],
        ["goals", "Goal progress"],
      ].map(([id, label]) => (
        <button className={pick.includes(id) ? "selected" : ""} key={id} onClick={() => toggle(id)}>
          <i>{pick.includes(id) ? "✓" : ""}</i>
          <span>{label}</span>
        </button>
      ))}
      <button
        className="primary-button"
        data-generate-report
        disabled={!pick.length}
        onClick={generate}
      >
        Generate report
      </button>
    </div>
  );
}

// Overview: every connected source's latest numbers, right on the page. Saving a report is optional, never needed to see them.
export function AllNumbers({ range }: { range: string }) {
  const L = useLive();
  if (L.status !== "paired" || !L.connections.length) return null;
  const r = buildReport(L, range, [
    "health",
    "files",
    "growth",
    "web",
    "installs",
    "ads",
    "business",
    "agents",
  ]);
  const shown = r.sections.filter((s) => !s.empty);
  const missing = r.sections.filter((s) => s.empty).map((s) => s.title);
  return (
    <section className="activity-section" data-all-numbers>
      <div className="activity-title">
        <div>
          <span>LIVE · EVERY NUMBER FROM YOUR PCMCP</span>
          <h3>All your numbers</h3>
        </div>
      </div>
      <div className="all-numbers">
        {shown.map((s) => (
          <div key={s.id} className="report-section" data-numbers-section={s.id}>
            <h3>{s.title}</h3>
            {s.sources.map((src, i) => (
              <div key={i} className="report-source">
                <b>{src.label}</b>{" "}
                <small>
                  {src.type} · last read {ago(src.last)}
                  {/^(error|partial)/.test(src.status) ? ` · ${src.status.slice(0, 120)}` : ""}
                </small>
                {src.rows.length ? (
                  <>
                    <table>
                      <tbody>
                        {src.rows.slice(0, 40).map((x, j) => (
                          <tr key={j}>
                            <td>
                              {x.metric}
                              <br />
                              <small style={{ opacity: 0.6 }}>{x.read}</small>
                            </td>
                            <td style={{ textAlign: "right", fontWeight: 700 }}>{x.value}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                    {src.rows.length > 40 && (
                      <p className="real-note">
                        Newest 40 of {src.rows.length} values shown. Generate report lists all of
                        them.
                      </p>
                    )}
                  </>
                ) : (
                  <p className="real-note">
                    No values stored yet. Open its page and press Read now.
                  </p>
                )}
              </div>
            ))}
          </div>
        ))}
      </div>
      {missing.length > 0 && (
        <p className="real-note">
          Not connected yet: {missing.join(", ")}. Use Add Connection to connect them.
        </p>
      )}
    </section>
  );
}
