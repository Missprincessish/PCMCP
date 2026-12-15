// Files & Storage (1.5.0): many folders, each its own named card, grouped into project tabs. Real readings only.
import { useMemo, useRef, useState } from "react";
import { statusTag } from "./pcmcp-client.js";
import type { Connection } from "./pcmcp-client.js";
import { useLive, ago, formatValue, LiveStatusBar, IN_APP } from "./live";

export type PillKind = "tracking" | "notconnected" | "noconnector" | "error" | "paused" | "pending";
const PILL_TEXT: Record<PillKind, string> = {
  tracking: "TRACKING",
  notconnected: "NOT CONNECTED",
  noconnector: "NO CONNECTOR YET",
  error: "CAN'T READ",
  paused: "PAUSED",
  pending: "NOT READ YET",
};
export function StatusPill({ kind, text }: { kind: PillKind; text?: string }) {
  return (
    <span className={`status-pill ${kind}`} data-pill={kind}>
      <i aria-hidden="true" />
      {text || PILL_TEXT[kind]}
    </span>
  );
}
export function pillFor(c?: Connection | null): PillKind {
  if (!c) return "notconnected";
  const t = statusTag(c);
  return t === "ok" || t === "partial"
    ? "tracking"
    : t === "paused"
      ? "paused"
      : t === "pending"
        ? "pending"
        : "error";
}
export const statusDetail = (c: Connection) => {
  const s = String(c.last_status || "");
  return /^(error|partial|skipped):/.test(s)
    ? s.replace(/^(error|partial|skipped):\s*/, "").replace(/^[A-Za-z]+Error:\s*/, "")
    : "";
};

// The PCMCP app can open the Mac's own folder picker. In a normal browser the path is typed or pasted.
const pickers: Record<string, (p: string) => void> = {};
(window as any).__pcmcpPicked = (id: string, path: string) => {
  pickers[id]?.(path);
  delete pickers[id];
};
export const canPickFolder = () => IN_APP && !!(window as any).webkit?.messageHandlers?.pcmcp;
export function pickFolder(kind: "folder" | "file" = "folder"): Promise<string> {
  return new Promise((res) => {
    const id = Math.random().toString(36).slice(2);
    pickers[id] = res;
    (window as any).webkit.messageHandlers.pcmcp.postMessage({
      cmd: kind === "file" ? "pickFile" : "pickFolder",
      id,
    });
  });
}

const NO_TAB = "(no tab)";
const projectOf = (c: Connection) => String((c.params as any)?.project || "") || NO_TAB;

export function FilesPage({
  notify,
  openModal,
}: {
  notify: (s: string) => void;
  openModal: (m: any) => void;
}) {
  const L = useLive();
  const folders = L.connections.filter((c) => c.type === "files");
  const [extraTabs, setExtraTabs] = useState<string[]>(() => {
    try {
      return JSON.parse(localStorage.getItem("pcmcp-project-tabs") || "[]");
    } catch {
      return [];
    }
  });
  const saveTabs = (t: string[]) => {
    setExtraTabs(t);
    try {
      localStorage.setItem("pcmcp-project-tabs", JSON.stringify(t));
    } catch {
      /* ignore */
    }
  };
  const tabs = useMemo(() => {
    const s = new Set<string>();
    folders.forEach((f) => {
      const p = projectOf(f);
      if (p !== NO_TAB) s.add(p);
    });
    extraTabs.forEach((t) => s.add(t));
    return [...s].sort((a, b) => a.localeCompare(b));
  }, [folders, extraTabs]);
  const [tab, setTab] = useState<string>("__all");
  const [newTab, setNewTab] = useState("");
  const [adding, setAdding] = useState(false);
  const shown = folders.filter((f) => tab === "__all" || projectOf(f) === tab);
  const hasUntabbed = folders.some((f) => projectOf(f) === NO_TAB);
  const allTabRef = useRef<HTMLButtonElement>(null);
  const addTab = (e: React.FormEvent) => {
    e.preventDefault();
    const t = newTab.trim();
    if (!t) return;
    if (t.length > 40) {
      notify("Tab names can be up to 40 characters");
      return;
    }
    if (!tabs.includes(t)) saveTabs([...extraTabs, t]);
    setTab(t);
    setNewTab("");
    notify(`Tab "${t}" added. Add folders to it below.`);
  };
  const removeTab = (t: string) => {
    if (folders.some((f) => projectOf(f) === t)) {
      notify("Move or remove the folders in this tab first");
      return;
    }
    saveTabs(extraTabs.filter((x) => x !== t));
    setTab("__all");
    allTabRef.current?.focus();
  };

  return (
    <div className="dashboard-page files-page" data-files-page>
      <div className="page-heading">
        <div>
          <span>
            {folders.some((f) => pillFor(f) === "tracking") ? "TRACKING" : "NOT CONNECTED"} / FILES
            & STORAGE
          </span>
          <h1>Files & Storage</h1>
          <p>
            Watch as many folders as you like. Each folder is its own card with a name you choose,
            grouped into project tabs. PCMCP reads names, sizes and dates only, never file contents.
          </p>
        </div>
        <div className="heading-actions">
          {L.status === "paired" && L.manage && (
            <button className="primary-button" data-add-folder onClick={() => setAdding(!adding)}>
              {adding ? "Close" : "+ Add folder"}
            </button>
          )}
        </div>
      </div>
      {L.status !== "paired" && <LiveStatusBar openModal={openModal} notify={notify} />}
      {L.status === "paired" && !L.manage && (
        <p className="real-note">
          This page can only look right now. Use "Allow adding connections" on Add Connection to add
          folders.
        </p>
      )}
      <div className="project-tabs" role="tablist" aria-label="Project tabs">
        <button
          ref={allTabRef}
          type="button"
          role="tab"
          aria-selected={tab === "__all"}
          className={tab === "__all" ? "active" : ""}
          onClick={() => setTab("__all")}
        >
          All folders<em>{folders.length}</em>
        </button>
        {tabs.map((t) => {
          const count = folders.filter((f) => projectOf(f) === t).length;
          const isEmpty = count === 0;
          return (
            <span className="project-tab-item" key={t}>
              <button
                type="button"
                role="tab"
                aria-selected={tab === t}
                className={tab === t ? "active" : ""}
                onClick={() => setTab(t)}
                onDoubleClick={() => removeTab(t)}
                title={
                  isEmpty
                    ? "Double-click or use the remove button to remove this empty tab"
                    : undefined
                }
              >
                {t}
                <em>{count}</em>
              </button>
              {isEmpty && (
                <button
                  type="button"
                  className="tab-remove"
                  aria-label={`Remove empty tab ${t}`}
                  onClick={() => removeTab(t)}
                >
                  ×
                </button>
              )}
            </span>
          );
        })}
        {hasUntabbed && (
          <button
            type="button"
            role="tab"
            aria-selected={tab === NO_TAB}
            className={tab === NO_TAB ? "active" : ""}
            onClick={() => setTab(NO_TAB)}
          >
            No tab<em>{folders.filter((f) => projectOf(f) === NO_TAB).length}</em>
          </button>
        )}
        <form onSubmit={addTab}>
          <input
            aria-label="New project tab name"
            value={newTab}
            onChange={(e) => setNewTab(e.target.value)}
            placeholder="New project tab"
            maxLength={40}
          />
          <button type="submit">+ Tab</button>
        </form>
      </div>
      {adding && L.status === "paired" && L.manage && (
        <AddFolder
          tabs={tabs}
          defaultTab={tab === "__all" || tab === NO_TAB ? "" : tab}
          notify={notify}
          done={() => setAdding(false)}
        />
      )}
      {L.status === "paired" && !shown.length && (
        <div className="empty-state" data-empty-state>
          <b>{folders.length ? "No folders in this tab yet" : "No folders watched yet"}</b>
          <span>
            Press "+ Add folder", give it a name, paste or type the folder's path (for example
            ~/Documents/My Project) and pick a project tab.
          </span>
        </div>
      )}
      <div className="folder-grid">
        {shown.map((c) => (
          <FolderCard key={c.id} c={c} tabs={tabs} notify={notify} />
        ))}
      </div>
    </div>
  );
}

function AddFolder({
  tabs,
  defaultTab,
  notify,
  done,
}: {
  tabs: string[];
  defaultTab: string;
  notify: (s: string) => void;
  done: () => void;
}) {
  const L = useLive();
  const [name, setName] = useState(""),
    [path, setPath] = useState(""),
    [proj, setProj] = useState(defaultTab),
    [err, setErr] = useState(""),
    [busy, setBusy] = useState(false);
  const add = async (e: React.FormEvent) => {
    e.preventDefault();
    setErr("");
    if (!path.trim()) {
      setErr("Type or paste the folder path, for example ~/Documents/My Project");
      return;
    }
    const label =
      name.trim() ||
      path
        .trim()
        .replace(/["'\\/]+$/, "")
        .split(/[\\/]/)
        .pop() ||
      "Folder";
    setBusy(true);
    try {
      const c = await L.client.addConnection({
        type: "files",
        label,
        params: { folder: path, ...(proj ? { project: proj } : {}) },
      });
      const r = await L.client.collect(c.id);
      await L.refresh();
      const res = r.results[0];
      notify(
        res?.status === "ok"
          ? `${label}: watching.`
          : `${label}: ${res?.status}. ${res?.detail || ""}`,
      );
      setName("");
      setPath("");
      done();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form className="add-folder" onSubmit={add} data-add-folder-form>
      <label>
        Name on the card
        <input
          aria-label="Folder card name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="e.g. Thesis drafts"
          maxLength={80}
        />
      </label>
      <label>
        Folder path
        <input
          aria-label="Folder path"
          value={path}
          onChange={(e) => setPath(e.target.value)}
          placeholder="~/Documents/My Project"
        />
        {canPickFolder() && (
          <button
            type="button"
            className="secondary-button"
            onClick={async () => {
              const p = await pickFolder();
              if (p) {
                setPath(p);
                if (!name) setName(p.split("/").pop() || "");
              }
            }}
          >
            Choose…
          </button>
        )}
      </label>
      <label>
        Project tab
        <select aria-label="Project tab" value={proj} onChange={(e) => setProj(e.target.value)}>
          <option value="">No tab</option>
          {tabs.map((t) => (
            <option key={t}>{t}</option>
          ))}
        </select>
      </label>
      <button className="primary-button" disabled={busy} type="submit">
        {busy ? "Reading…" : "Add and read"}
      </button>
      <button className="secondary-button" type="button" onClick={done}>
        Cancel
      </button>
      {err && (
        <p className="err" role="alert">
          {err}
        </p>
      )}
    </form>
  );
}

function FolderCard({
  c,
  tabs,
  notify,
}: {
  c: Connection;
  tabs: string[];
  notify: (s: string) => void;
}) {
  const L = useLive();
  const pill = pillFor(c);
  const v = (m: string) => {
    const s = L.latest.find((x) => x.connection === c.id && x.metric === m);
    return s ? formatValue(s.value, s.unit) : "—";
  };
  const [renaming, setRenaming] = useState(false),
    [label, setLabel] = useState(c.label);
  const detail = statusDetail(c);
  const act = async (f: () => Promise<any>, ok: string) => {
    try {
      const r = await f();
      await L.refresh();
      const res = r?.results?.[0];
      notify(
        res && res.status !== "ok"
          ? `${c.label}: ${res.status}${res.detail ? " · " + res.detail : ""}`
          : ok,
      );
      return true;
    } catch (e: any) {
      notify(e.message);
      return false;
    }
  };
  return (
    <article className={`folder-card state-${pill}`} data-folder-card={c.id}>
      <header>
        <div>
          {renaming ? (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                act(() => L.client.updateMeta(c.id, { label }), "Renamed").then((ok) => {
                  if (ok) setRenaming(false);
                });
              }}
            >
              <input
                aria-label="New name"
                value={label}
                onChange={(e) => setLabel(e.target.value)}
                maxLength={80}
                autoFocus
              />{" "}
              <button type="submit">Save</button>
            </form>
          ) : (
            <h3>{c.label}</h3>
          )}
          <span className="tab-chip">
            {projectOf(c) === NO_TAB ? "No tab" : `Tab: ${projectOf(c)}`}
          </span>
        </div>
        <StatusPill kind={pill} />
      </header>
      <code title="Folder path">{String((c.params as any)?.folder || "")}</code>
      <div className="folder-stats">
        <div>
          <span>FILES</span>
          <strong>{v("files.count")}</strong>
        </div>
        <div>
          <span>SIZE</span>
          <strong>{v("files.total_bytes")}</strong>
        </div>
        <div>
          <span>CHANGED 24H</span>
          <strong>{v("files.changed_24h")}</strong>
        </div>
      </div>
      {pill === "error" && (
        <div className="why" role="alert">
          <b>Why it can't be read:</b> {detail || "the last read failed without a reason"}
        </div>
      )}
      {pill === "tracking" && detail && <div className="warn">{detail}</div>}
      <small style={{ opacity: 0.7 }}>
        Last read {ago(c.last_collected)}
        {L.tracked[c.id] != null
          ? ` · ${L.tracked[c.id]} file${L.tracked[c.id] === 1 ? "" : "s"} tracked for changes`
          : ""}
      </small>
      {L.manage && (
        <div className="connection-actions">
          <button onClick={() => act(() => L.client.collect(c.id), `${c.label} read`)}>
            Read now
          </button>
          <button onClick={() => setRenaming(!renaming)}>Rename</button>
          <select
            aria-label="Move to tab"
            value={projectOf(c) === NO_TAB ? "" : projectOf(c)}
            onChange={(e) =>
              act(
                () => L.client.updateMeta(c.id, { project: e.target.value }),
                e.target.value ? `Moved to ${e.target.value}` : "Removed from its tab",
              )
            }
          >
            <option value="">No tab</option>
            {tabs.map((t) => (
              <option key={t}>{t}</option>
            ))}
          </select>
          <button
            onClick={() =>
              act(() => L.client.setEnabled(c.id, !c.enabled), c.enabled ? "Paused" : "Resumed")
            }
          >
            {c.enabled ? "Pause" : "Resume"}
          </button>
          <button
            className="disconnect"
            onClick={() =>
              act(
                () => L.client.removeConnection(c.id, false),
                `${c.label} removed. Its stored history stays on this computer.`,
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
