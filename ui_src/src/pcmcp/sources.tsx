// AI Agents, Advertising and Business pages (1.5.0): several real sources per page, each its own card. Real values only.
import { useEffect, useState } from "react";
import type { Connection, MetricInfo } from "./pcmcp-client.js";
import { useLive, ago, formatValue, metricLabel, LiveStatusBar } from "./live";
import { StatusPill, pillFor, statusDetail, canPickFolder, pickFolder } from "./files";

type Field = {
  key: string;
  label: string;
  placeholder: string;
  kind?: "select" | "file";
  options?: [string, string][];
};
type Opt = {
  type: string;
  title: string;
  blurb: string;
  fields: Field[];
  key?: string;
  help?: [string, string];
  fixed?: Record<string, string>;
};

const CSV_HELP: [string, string] = [
  "How to export a CSV",
  "https://support.google.com/google-ads/answer/2375431",
];
export const SOURCE_OPTIONS: Record<string, Opt[]> = {
  ai: [
    {
      type: "deja",
      title: "AI coding agents (deja-vu)",
      blurb:
        "Sessions and messages per agent (Claude Code, Codex, Cursor, Copilot, Gemini…) and per project, counted on this computer by deja-vu. Nothing leaves this computer; no transcript text is read.",
      fields: [
        {
          key: "window",
          label: "Time window",
          placeholder: "",
          kind: "select",
          options: [
            ["7d", "Last 7 days"],
            ["30d", "Last 30 days"],
            ["90d", "Last 90 days"],
          ],
        },
      ],
      help: ["Get deja-vu (free, MIT)", "https://github.com/vshulcz/deja-vu"],
    },
  ],
  ads: [
    {
      type: "meta_ads",
      title: "Facebook & Instagram ads",
      blurb: "Spend, impressions, clicks and reach per day from your Meta Ads account.",
      fields: [{ key: "ad_account", label: "Ad account ID", placeholder: "act_1234567890" }],
      key: "Meta access token with ads_read",
      help: ["Get a token", "https://developers.facebook.com/docs/marketing-api/get-started"],
    },
    {
      type: "instagram",
      title: "Instagram account",
      blurb: "Followers, posts, and likes and comments on your latest posts.",
      fields: [],
      key: "Instagram access token",
      help: [
        "Get a token",
        "https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/get-started",
      ],
    },
    {
      type: "tiktok",
      title: "TikTok account",
      blurb: "Followers, total likes, videos and views on your latest videos.",
      fields: [],
      key: "TikTok access token",
      help: ["Get a token", "https://developers.tiktok.com/doc/display-api-get-started"],
    },
    {
      type: "facebook_page",
      title: "Facebook Page",
      blurb: "Page followers and likes.",
      fields: [{ key: "page_id", label: "Page ID", placeholder: "1234567890" }],
      key: "Facebook Page access token",
      help: ["Get a Page token", "https://developers.facebook.com/docs/pages-api/getting-started"],
    },
    {
      type: "threads",
      title: "Threads account",
      blurb: "Followers, plus views, likes, replies and reposts over the last 30 days.",
      fields: [],
      key: "Threads access token",
      help: ["Get a token", "https://developers.facebook.com/docs/threads/get-started"],
    },
    {
      type: "pinterest",
      title: "Pinterest account",
      blurb: "Followers, monthly views and pins.",
      fields: [],
      key: "Pinterest access token",
      help: ["Get a token", "https://developers.pinterest.com/docs/getting-started/set-up-app/"],
    },
    {
      type: "mailchimp",
      title: "Email list (Mailchimp)",
      blurb: "Subscribers and open rate for each list.",
      fields: [
        {
          key: "datacenter",
          label: "Data center (end of your API key, e.g. us21)",
          placeholder: "us21",
        },
      ],
      key: "Mailchimp API key",
      help: ["Make an API key", "https://mailchimp.com/help/about-api-keys/"],
    },
    {
      type: "csv",
      title: "Any ad platform (CSV export)",
      blurb:
        "Google Ads, TikTok Ads, LinkedIn, Pinterest, Snapchat… Export a report by day as CSV and point PCMCP at the file. Export again to the same file to update.",
      fields: [
        {
          key: "file",
          label: "CSV file",
          placeholder: "~/Downloads/campaign-report.csv",
          kind: "file",
        },
      ],
      fixed: { kind: "ads" },
      help: CSV_HELP,
    },
  ],
  business: [
    {
      type: "stripe",
      title: "Stripe sales",
      blurb: "Money from charges, number of charges and refunds per day (last 30 days).",
      fields: [],
      key: "Stripe restricted key (read-only Balance transactions)",
      help: ["Make a restricted key", "https://docs.stripe.com/keys#limit-access"],
    },
    {
      type: "shopify",
      title: "Shopify store",
      blurb: "Orders and order totals per day (last 30 days).",
      fields: [
        { key: "shop", label: "Store name (before .myshopify.com)", placeholder: "my-store" },
      ],
      key: "Shopify Admin API access token (read_orders)",
      help: ["Make a token", "https://help.shopify.com/en/manual/apps/app-types/custom-apps"],
    },
    {
      type: "gumroad",
      title: "Gumroad sales",
      blurb: "Sales and money per day (last 30 days).",
      fields: [],
      key: "Gumroad access token",
      help: ["Make a token", "https://gumroad.com/api"],
    },
    {
      type: "plausible",
      title: "Website visitors (Plausible)",
      blurb: "Visitors and page views per day for your site.",
      fields: [{ key: "site", label: "Site (as in Plausible)", placeholder: "example.com" }],
      key: "Plausible API key",
      help: ["Make an API key", "https://plausible.io/docs/stats-api"],
    },
    {
      type: "csv",
      title: "Any sales platform (CSV export)",
      blurb:
        "Shopify, Gumroad, Etsy, PayPal, a spreadsheet… Export orders or sales by day as CSV and point PCMCP at the file.",
      fields: [
        { key: "file", label: "CSV file", placeholder: "~/Downloads/orders.csv", kind: "file" },
      ],
      fixed: { kind: "business" },
      help: CSV_HELP,
    },
  ],
};
export const PAGE_TITLES: Record<string, [string, string]> = {
  ai: [
    "AI Agents",
    "How much your AI agents work, per agent and per project. Real counts from this computer.",
  ],
  ads: [
    "Advertising",
    "Your ads, social accounts and email list in one place: Meta ads, Instagram, TikTok, Threads, Facebook Page, Pinterest, Mailchimp, and any other platform (Google Ads, LinkedIn, X…) through a CSV export. YouTube has its own page.",
  ],
  business: [
    "Business Analytics",
    "Sales from Stripe, Shopify, Gumroad or any platform's CSV export, website visitors from Plausible, plus your own download → install → returning funnel when PyPI and install counting are connected.",
  ],
};

export const typesFor = (t: string) => (SOURCE_OPTIONS[t] || []).map((o) => o.type);
export const belongs = (t: string, c: Connection) => {
  const opts = SOURCE_OPTIONS[t] || [];
  return opts.some(
    (o) =>
      o.type === c.type &&
      (!o.fixed || Object.entries(o.fixed).every(([k, v]) => (c.params as any)?.[k] === v)),
  );
};

export function SourcesPage({
  territory,
  notify,
  openModal,
}: {
  territory: string;
  notify: (s: string) => void;
  openModal: (m: any) => void;
}) {
  const L = useLive();
  const mine = L.connections.filter((c) => belongs(territory, c));
  const [adding, setAdding] = useState<Opt | null>(null);
  const [title, sub] = PAGE_TITLES[territory];
  const anyTracking = mine.some((c) => pillFor(c) === "tracking");
  return (
    <div className="dashboard-page sources-page" data-sources-page={territory}>
      <div className="page-heading">
        <div>
          <span style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <StatusPill kind={anyTracking ? "tracking" : "notconnected"} /> {title.toUpperCase()}
          </span>
          <h1>{title}</h1>
          <p>{sub}</p>
        </div>
      </div>
      {L.status !== "paired" && <LiveStatusBar openModal={openModal} notify={notify} />}
      {territory === "business" && L.status === "paired" && <Funnel />}
      {L.status === "paired" && (
        <>
          <div className="folder-grid">
            {mine.map((c) => (
              <SourceCard
                key={c.id}
                c={c}
                opt={(SOURCE_OPTIONS[territory] || []).find((o) => o.type === c.type)!}
                notify={notify}
              />
            ))}
          </div>
          {!mine.length && (
            <div className="empty-state" data-empty-state>
              <b>Nothing connected on this page yet</b>
              <span>
                Pick a source below. Every number shown here comes from it; nothing is made up.
              </span>
            </div>
          )}
          <h3 style={{ margin: "18px 0 8px" }}>Add a source</h3>
          {!L.manage && (
            <p className="real-note">
              This page can only look right now. Use "Allow adding connections" on Add Connection to
              add one.
            </p>
          )}
          <div className="connection-grid">
            {(SOURCE_OPTIONS[territory] || []).map((o) => (
              <article
                className="connection-card state-notconnected"
                key={o.type + (o.fixed?.kind || "")}
              >
                <header>
                  <h3 style={{ margin: 0 }}>{o.title}</h3>
                  {o.key ? (
                    <small style={{ opacity: 0.7 }}>needs your key</small>
                  ) : (
                    <small style={{ opacity: 0.7 }}>no key needed</small>
                  )}
                </header>
                <p style={{ height: "auto", fontSize: 11 }}>{o.blurb}</p>
                {o.help && (
                  <p style={{ height: "auto", fontSize: 11 }}>
                    <a href={o.help[1]} target="_blank" rel="noopener noreferrer">
                      {o.help[0]} ↗
                    </a>
                  </p>
                )}
                {L.manage && (
                  <div className="connection-actions">
                    <button
                      data-add-source={o.type}
                      onClick={() => setAdding(adding === o ? null : o)}
                    >
                      {adding === o ? "Close" : "Connect"}
                    </button>
                  </div>
                )}
                {adding === o && <AddSource opt={o} notify={notify} done={() => setAdding(null)} />}
              </article>
            ))}
          </div>
        </>
      )}
    </div>
  );
}

function AddSource({
  opt,
  notify,
  done,
}: {
  opt: Opt;
  notify: (s: string) => void;
  done: () => void;
}) {
  const L = useLive();
  const [label, setLabel] = useState(opt.title);
  const [vals, setVals] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      opt.fields.map((f) => [f.key, f.options ? f.options[1]?.[0] || f.options[0][0] : ""]),
    ),
  );
  const [err, setErr] = useState(""),
    [busy, setBusy] = useState(false);
  const go = async (e: React.FormEvent) => {
    e.preventDefault();
    setErr("");
    for (const f of opt.fields)
      if (!String(vals[f.key] || "").trim()) {
        setErr(`${f.label} is required`);
        return;
      }
    setBusy(true);
    try {
      const c = await L.client.addConnection({
        type: opt.type,
        label: label.trim() || opt.title,
        params: { ...vals, ...(opt.fixed || {}) },
      });
      done(); // it exists now: close the form so pressing Add again can't make a duplicate
      await L.refresh();
      if (opt.key) {
        notify(
          `${c.label} added. Now press "Enter key" on its card; nothing is read until the key is there.`,
        );
      } else if (c.metrics.length) {
        const r = await L.client.collect(c.id);
        await L.refresh();
        notify(
          `${c.label}: ${r.results[0]?.status}${r.results[0]?.detail ? " · " + r.results[0].detail : ""}`,
        );
      } else notify(`${c.label} added. Press "Choose columns" on its card.`);
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form
      onSubmit={go}
      style={{ display: "grid", gap: 8, marginTop: 10 }}
      data-add-source-form={opt.type}
    >
      <label className="custom-connection-field">
        <span>Name on the card</span>
        <input value={label} onChange={(e) => setLabel(e.target.value)} maxLength={80} />
      </label>
      {opt.fields.map((f) => (
        <label key={f.key} className="custom-connection-field">
          <span>{f.label}</span>
          {f.kind === "select" ? (
            <select
              value={vals[f.key]}
              onChange={(e) => setVals({ ...vals, [f.key]: e.target.value })}
            >
              {f.options!.map(([v, t]) => (
                <option key={v} value={v}>
                  {t}
                </option>
              ))}
            </select>
          ) : (
            <input
              aria-label={f.label}
              value={vals[f.key]}
              placeholder={f.placeholder}
              onChange={(e) => setVals({ ...vals, [f.key]: e.target.value })}
            />
          )}
          {f.kind === "file" && canPickFolder() && (
            <button
              type="button"
              className="secondary-button"
              onClick={async () => {
                const p = await pickFolder("file");
                if (p) setVals({ ...vals, [f.key]: p });
              }}
            >
              Choose…
            </button>
          )}
        </label>
      ))}
      <button className="primary-button" disabled={busy}>
        {busy ? "Adding…" : "Add"}
      </button>
      {err && (
        <p role="alert" style={{ color: "#ff8a8a", margin: 0 }}>
          {err}
        </p>
      )}
    </form>
  );
}

function rowsFor(L: ReturnType<typeof useLive>, c: Connection) {
  const s = L.latest.filter((x) => x.connection === c.id && c.metrics.includes(x.metric));
  const out: { label: string; value: string }[] = [];
  const byMetric: Record<string, any[]> = {};
  s.forEach((x) => (byMetric[x.metric] ||= []).push(x));
  for (const [m, xs] of Object.entries(byMetric)) {
    const days = xs.filter((x: any) => x.dims?.day);
    if (days.length) {
      // daily metric: every value of the latest day (one per currency, list...)
      const lastDay = days
        .map((x: any) => String(x.dims.day))
        .sort()
        .slice(-1)[0];
      const that = days.filter((x: any) => x.dims.day === lastDay);
      const real = that.filter((x: any) => x.dims.currency || x.value !== 0);
      (real.length ? real : that.slice(0, 1)).forEach((x: any) =>
        out.push({
          label: `${metricLabel(m)} · ${lastDay.slice(5)}${x.dims.currency ? " " + x.dims.currency : ""}`,
          value: formatValue(x.value, x.unit),
        }),
      );
    } else if (xs.length > 1 || xs[0]?.dims?.agent || xs[0]?.dims?.project) {
      xs.sort((a: any, b: any) => b.value - a.value).forEach((x: any) =>
        out.push({
          label: `${metricLabel(m)} · ${x.dims.agent || x.dims.project || ""}`,
          value: formatValue(x.value, x.unit),
        }),
      );
    } else out.push({ label: metricLabel(m), value: formatValue(xs[0].value, xs[0].unit) });
  }
  return out;
}

function SourceCard({ c, opt, notify }: { c: Connection; opt: Opt; notify: (s: string) => void }) {
  const L = useLive();
  const pill = pillFor(c);
  const [metrics, setMetrics] = useState<MetricInfo[] | null>(null);
  const [picked, setPicked] = useState<string[]>(c.metrics);
  const act = async (f: () => Promise<any>, ok?: string) => {
    try {
      const r = await f();
      await L.refresh();
      notify(
        ok ||
          (r?.results?.[0]
            ? `${c.label}: ${r.results[0].status}${r.results[0].detail ? " · " + r.results[0].detail : ""}`
            : "Done"),
      );
    } catch (e: any) {
      notify(e.message);
    }
  };
  const rows = rowsFor(L, c);
  const needsKey = !!opt?.key && !c.has_secret;
  useEffect(() => {
    setPicked(c.metrics);
  }, [c.metrics.join(",")]); // eslint-disable-line
  return (
    <article
      className={`folder-card state-${needsKey ? "notconnected" : pill}`}
      data-source-card={c.id}
    >
      <header>
        <div>
          <h3>{c.label}</h3>
          <span className="tab-chip">{opt?.title || c.type}</span>
        </div>
        <StatusPill
          kind={needsKey ? "notconnected" : pill}
          text={needsKey ? "NEEDS KEY" : undefined}
        />
      </header>
      {needsKey && (
        <div className="warn">
          Nothing is read until you enter your {opt.key}. It is typed on a page from your own
          computer and stored only here.
        </div>
      )}
      {pill === "error" && !needsKey && (
        <div className="why" role="alert">
          <b>Why it can't be read:</b> {statusDetail(c)}
        </div>
      )}
      {pill === "tracking" && statusDetail(c) && <div className="warn">{statusDetail(c)}</div>}
      {rows.length ? (
        <table className="source-values">
          <tbody>
            {rows.slice(0, 30).map((r, i) => (
              <tr key={i}>
                <td>{r.label}</td>
                <td>{r.value}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        !needsKey && (
          <p className="real-note">
            {c.metrics.length
              ? "No values stored yet. Press Read now."
              : "Choose which columns to track."}
          </p>
        )
      )}
      <small style={{ opacity: 0.7 }}>Last read {ago(c.last_collected)}</small>
      {metrics && (
        <div style={{ display: "grid", gap: 4 }}>
          {metrics.map((m) => (
            <label key={m.name} style={{ display: "flex", gap: 6, fontSize: 11 }}>
              <input
                type="checkbox"
                checked={picked.includes(m.name)}
                onChange={(e) =>
                  setPicked(
                    e.target.checked ? [...picked, m.name] : picked.filter((x) => x !== m.name),
                  )
                }
              />
              {metricLabel(m.name)}{" "}
              <small style={{ opacity: 0.6 }}>{String(m.description || "")}</small>
            </label>
          ))}
          <button
            className="primary-button"
            disabled={!picked.length}
            onClick={() =>
              act(async () => {
                await L.client.chooseMetrics(c.id, picked);
                setMetrics(null);
                return L.client.collect(c.id);
              })
            }
          >
            Save and read now
          </button>
        </div>
      )}
      {L.manage && (
        <div className="connection-actions">
          {opt?.key && (
            <button
              onClick={() =>
                act(
                  () => L.client.enterKey(c.id),
                  "Type the key in the window that opened, then press Read now here.",
                )
              }
            >
              {c.has_secret ? "Change key" : "Enter key"}
            </button>
          )}
          <button
            disabled={needsKey || !c.metrics.length}
            onClick={() => act(() => L.client.collect(c.id))}
          >
            Read now
          </button>
          <button
            onClick={async () => {
              try {
                setMetrics((await L.client.availableMetrics(c.id)).metrics);
              } catch (e: any) {
                notify(e.message);
              }
            }}
          >
            {c.type === "csv" ? "Choose columns" : "Choose metrics"}
          </button>
          <button
            className="disconnect"
            onClick={() =>
              act(
                () => L.client.removeConnection(c.id, false),
                `${c.label} removed. Stored history stays on this computer.`,
              )
            }
          >
            Remove
          </button>
        </div>
      )}
    </article>
  );
}

// Angie's own funnel, for anyone who publishes a Python package: downloads -> installs that report -> returning installs.
function Funnel() {
  const L = useLive();
  const pypi = L.connections.find((c) => c.type === "pypi"),
    ph = L.connections.find((c) => c.type === "posthog");
  if (!pypi && !ph) return null;
  const days = (cid: string | undefined, m: string) =>
    L.latest.filter((x: any) => x.connection === cid && x.metric === m && x.dims?.day);
  const last = (cid: string | undefined, m: string) =>
    days(cid, m)
      .sort((a: any, b: any) => String(a.dims.day).localeCompare(String(b.dims.day)))
      .slice(-1)[0];
  const total = L.latest.find(
    (x: any) => x.connection === ph?.id && x.metric === "posthog.installs_total",
  );
  const dl =
    last(pypi?.id, "pypi.downloads_daily_without_mirrors") ||
    last(pypi?.id, "pypi.downloads_daily_with_mirrors");
  const act = last(ph?.id, "posthog.active_installs_daily"),
    ret = last(ph?.id, "posthog.returning_installs_daily");
  const step = (label: string, v: any, note: string) => (
    <div>
      <span>{label}</span>
      <strong>{v ? formatValue(v.value, v.unit) : "—"}</strong>
      <small>{v ? (v.dims?.day ? `day ${String(v.dims.day).slice(5)}` : "so far") : note}</small>
    </div>
  );
  return (
    <section className="funnel" data-funnel>
      <span>YOUR FUNNEL · REAL DATA</span>
      <h3>Downloads → installs → people who come back</h3>
      <div className="funnel-steps">
        {step("Downloads / day (PyPI)", dl, pypi ? "not read yet" : "connect Development (PyPI)")}
        <i>→</i>
        {step(
          "Installs ever (tests excluded)",
          total,
          ph ? "not read yet" : "connect install counting",
        )}
        <i>→</i>
        {step("Active installs / day", act, ph ? "not read yet" : "connect install counting")}
        <i>→</i>
        {step("Returning installs / day", ret, ph ? "not read yet" : "connect install counting")}
      </div>
      <p className="real-note">
        Downloads are not people (mirrors and bots download too), and only installs with usage
        reporting on are counted. These are never added together.
      </p>
    </section>
  );
}
