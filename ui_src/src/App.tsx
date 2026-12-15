import { useEffect, useMemo, useRef, useState } from "react";
import { useDismissableOverlay } from "./pcmcp/a11y";
import {
  LIVE_MAP,
  MULTI_MAP,
  ALL_TERRITORIES,
  NO_CONNECTOR_NOTE,
  formatValue,
  metricLabel,
  useLive,
  LiveStatusBar,
  LiveCardBlock,
  LiveHistory,
  LivePrivacy,
  WatchRules,
  LiveOverviewStrip,
  liveBadge,
  ago,
} from "./pcmcp/live";
import { FilesPage, StatusPill, pillFor } from "./pcmcp/files";
import { ReportBuilder, AllNumbers } from "./pcmcp/report";
import { SourcesPage } from "./pcmcp/sources";
import { usePref, P, blip, quip, greeting, askNotifyPermission } from "./pcmcp/prefs";
import { buildReport } from "./pcmcp/report";
import {
  RealQuestBoard,
  RealQuestJournal,
  RealBossBattles,
  RealGameFeed,
  RealGameConnections,
  RealCompanions,
  RealAchievements,
  RealTrophyVault,
  RealTerritoryDetail,
  RealCharacter,
  RealGameSetup,
} from "./pcmcp/game-real";
import { DisclosureButton, ToggleSwitch } from "./pcmcp/controls";

type Mode = "professional" | "sidequest";
type TerritoryId =
  | "system"
  | "files"
  | "developer"
  | "ai"
  | "youtube"
  | "ads"
  | "github"
  | "business";
type ProView = "overview" | "dashboards" | "connections" | "privacy" | "settings";
type GameView =
  | "world"
  | "journal"
  | "bosses"
  | "companions"
  | "achievements"
  | "vault"
  | "character"
  | "connections"
  | "setup";

type Territory = {
  id: TerritoryId;
  name: string;
  proName: string;
  kicker: string;
  level: number;
  connected: boolean;
  accent: string;
  metrics: [string, string][];
  position: [number, number];
  building: "fortress" | "vault" | "lab" | "arena" | "tower" | "empire" | "workshop" | "city";
  live?: boolean;
};

const territories: Territory[] = [
  {
    id: "system",
    name: "System Fortress",
    proName: "System Health",
    kicker: "Core stability",
    level: 12,
    connected: true,
    accent: "#7dff4f",
    metrics: [
      ["CPU load", "42%"],
      ["Memory", "68%"],
    ],
    position: [49, 16],
    building: "fortress",
  },
  {
    id: "files",
    name: "File Dungeons",
    proName: "Files & Storage",
    kicker: "Storage recovery",
    level: 8,
    connected: true,
    accent: "#ffd23f",
    metrics: [
      ["Used", "724 GB"],
      ["Recoverable", "4.2 GB"],
    ],
    position: [25, 35],
    building: "vault",
  },
  {
    id: "developer",
    name: "Developer Guild",
    proName: "Development",
    kicker: "Build velocity",
    level: 10,
    connected: true,
    accent: "#b85cff",
    metrics: [
      ["Build rate", "94.2%"],
      ["Deploys", "28"],
    ],
    position: [72, 34],
    building: "lab",
  },
  {
    id: "ai",
    name: "AI Companion Arena",
    proName: "AI Agents",
    kicker: "Agent training",
    level: 6,
    connected: true,
    accent: "#29e7ff",
    metrics: [
      ["Success", "96.4%"],
      ["Tokens", "1.2M"],
    ],
    position: [49, 49],
    building: "arena",
  },
  {
    id: "youtube",
    name: "YouTube Kingdom",
    proName: "YouTube",
    kicker: "Audience growth",
    level: 9,
    connected: true,
    accent: "#ff2f9b",
    metrics: [
      ["Views", "284K"],
      ["Watch time", "18.2K hr"],
    ],
    position: [18, 67],
    building: "tower",
  },
  {
    id: "ads",
    name: "Advertising Empire",
    proName: "Advertising",
    kicker: "Campaign efficiency",
    level: 5,
    connected: true,
    accent: "#ff8a1f",
    metrics: [
      ["ROAS", "3.8x"],
      ["Spend", "$12.4K"],
    ],
    position: [80, 65],
    building: "empire",
  },
  {
    id: "github",
    name: "GitHub Workshop",
    proName: "GitHub",
    kicker: "Project momentum",
    level: 11,
    connected: true,
    accent: "#3b8cff",
    metrics: [
      ["Stars", "5,284"],
      ["Contributors", "148"],
    ],
    position: [36, 82],
    building: "workshop",
  },
  {
    id: "business",
    name: "Business City",
    proName: "Business Analytics",
    kicker: "Growth milestones",
    level: 7,
    connected: false,
    accent: "#c7d0d9",
    metrics: [
      ["Revenue", "Locked"],
      ["Growth", "Locked"],
    ],
    position: [65, 83],
    building: "city",
  },
];

type ModalState = {
  eyebrow?: string;
  title: string;
  content: React.ReactNode;
  wide?: boolean;
  live?: boolean;
  simulated?: boolean;
} | null;

function usePersistentState<T>(key: string, initial: T) {
  const [value, setValue] = useState<T>(() => {
    try {
      const stored = localStorage.getItem(key);
      return stored ? JSON.parse(stored) : initial;
    } catch {
      return initial;
    }
  });
  useEffect(() => {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch {
      /* local demo persistence can be unavailable */
    }
  }, [key, value]);
  return [value, setValue] as const;
}

function downloadDemoFile(name: string, data: unknown) {
  const w = (window as any).webkit?.messageHandlers?.pcmcp;
  if (w) {
    w.postMessage({
      cmd: "save",
      name,
      data: typeof data === "string" ? data : JSON.stringify(data, null, 2),
    });
    return;
  } // PCMCP app: native Save dialog
  const blob = new Blob([typeof data === "string" ? data : JSON.stringify(data, null, 2)], {
    type: "application/json",
  });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  URL.revokeObjectURL(url);
}

const navIcons: Record<string, string> = {
  grid: "M4 4h6v6H4zM14 4h6v6h-6zM4 14h6v6H4zM14 14h6v6h-6z",
  pulse: "M3 12h4l2.5-6 5 12 2.5-6H21",
  folder: "M3 6h7l2 2h9v10H3z",
  code: "M8 8l-4 4 4 4m8-8 4 4-4 4m-5-10-2 12",
  bot: "M8 8h8a4 4 0 014 4v6H4v-6a4 4 0 014-4zm4 0V4m-3 9h.01M15 13h.01",
  github:
    "M12 3a9 9 0 00-3 17.5c.5.1.7-.2.7-.5v-1.7c-2.8.6-3.4-1.2-3.4-1.2-.5-1.2-1.1-1.5-1.1-1.5-.9-.6.1-.6.1-.6 1 .1 1.5 1 1.5 1 .9 1.5 2.4 1.1 3 .8.1-.7.4-1.1.7-1.4-2.2-.3-4.5-1.1-4.5-4.7 0-1 .4-1.9 1-2.6-.1-.3-.4-1.3.1-2.6 0 0 .8-.3 2.7 1a9.5 9.5 0 014.9 0c1.9-1.3 2.7-1 2.7-1 .5 1.3.2 2.3.1 2.6.6.7 1 1.6 1 2.6 0 3.6-2.3 4.4-4.5 4.7.4.3.7.9.7 1.8V20c0 .3.2.6.7.5A9 9 0 0012 3z",
  play: "M8 5v14l11-7z",
  target:
    "M12 21a9 9 0 100-18 9 9 0 000 18zm0-4a5 5 0 100-10 5 5 0 000 10zm0-3a2 2 0 100-4 2 2 0 000 4z",
  chart: "M4 19V9m6 10V5m6 14v-7m5 7H3",
  map: "M4 6l5-2 6 2 5-2v14l-5 2-6-2-5 2zm5-2v14m6-12v14",
  scroll: "M6 4h12v14H8a2 2 0 01-2-2zm0 12a2 2 0 012-2h10M9 8h6m-6 3h6",
  sword: "M14 5l5-2-2 5-8 8-3 1 1-3zM6 15l3 3m-5 2l3-3",
  trophy: "M8 4h8v4a4 4 0 01-8 0zm4 8v5m-4 3h8M8 6H4v2a4 4 0 004 4m8-6h4v2a4 4 0 01-4 4",
  user: "M12 13a4 4 0 100-8 4 4 0 000 8zm-7 8a7 7 0 0114 0",
  plug: "M8 3v5m8-5v5M6 8h12v2a6 6 0 01-12 0zM12 16v5",
  shield: "M12 3l8 3v5c0 5-3.4 8.4-8 10-4.6-1.6-8-5-8-10V6z",
  gear: "M12 9a3 3 0 100 6 3 3 0 000-6zm8 3l-2.1-1.2.1-2.4-2.4-1.4-2 1.3L12 6l-2-1.3-2 1.3.1 2.4L6 9.6 4 12l2 2.4 2.1 1.2L8 18l2 1.3 2-1.3 2 1.3 2-1.3-.1-2.4L18 14.4z",
  bell: "M6 17h12l-1.5-2v-4.5a4.5 4.5 0 00-9 0V15zm4 3h4",
  search: "M11 18a7 7 0 100-14 7 7 0 000 14zm5-2l5 5",
  spark: "M12 2l1.5 6.5L20 12l-6.5 1.5L12 20l-1.5-6.5L4 12l6.5-3.5z",
  lock: "M6 10h12v10H6zm3 0V7a3 3 0 016 0v3",
  eye: "M3 12s3-5 9-5 9 5 9 5-3 5-9 5-9-5-9-5zm9 3a3 3 0 100-6 3 3 0 000 6z",
  panelLeft: "M4 5a2 2 0 012-2h12a2 2 0 012 2v14a2 2 0 01-2 2H6a2 2 0 01-2-2V5zm5-2v18",
  panelRight: "M4 5a2 2 0 012-2h12a2 2 0 012 2v14a2 2 0 01-2 2H6a2 2 0 01-2-2V5zm11-2v18",
};

function Icon({ name, size = 18 }: { name: string; size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={navIcons[name] || navIcons.grid} />
    </svg>
  );
}

function Logo() {
  return <img className="official-logo" src="/pcmcp-official-logo.png" alt="PCMCP official logo" />;
}

function BrandCopy() {
  return (
    <div className="brand-copy">
      <strong>PCMCP</strong>
      <span>Your AI’s Deterministic Driver.</span>
      <small>Because somebody has to keep AI between the lines.</small>
    </div>
  );
}

function ModeSwitch({ mode, setMode }: { mode: Mode; setMode: (m: Mode) => void }) {
  return (
    <div className="mode-switch" role="group" aria-label="Dashboard mode">
      <button
        type="button"
        className={mode === "professional" ? "active" : ""}
        aria-pressed={mode === "professional"}
        onClick={() => setMode("professional")}
      >
        Professional
      </button>
      <button
        type="button"
        className={mode === "sidequest" ? "active" : ""}
        aria-pressed={mode === "sidequest"}
        onClick={() => setMode("sidequest")}
      >
        <Icon name="sword" size={14} /> SideQuest
      </button>
      <span className={`mode-glider ${mode}`} aria-hidden="true" />
    </div>
  );
}

function Sparkline({
  color = "#94f66e",
  values = [10, 18, 15, 26, 22, 34, 31, 42],
}: {
  color?: string;
  values?: number[];
}) {
  const points = values.map((v, i) => `${i * (100 / (values.length - 1))},${48 - v}`).join(" ");
  return (
    <svg className="sparkline" viewBox="0 0 100 50" preserveAspectRatio="none">
      <defs>
        <linearGradient id={`g${color.replace("#", "")}`} x1="0" y1="0" x2="0" y2="1">
          <stop stopColor={color} stopOpacity=".32" />
          <stop offset="1" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={`M${points} L100,50 L0,50Z`} fill={`url(#g${color.replace("#", "")})`} />
      <polyline
        points={points}
        fill="none"
        stroke={color}
        strokeWidth="2"
        vectorEffect="non-scaling-stroke"
      />
    </svg>
  );
}

function App() {
  const [mode, setMode] = useState<Mode>("professional");
  const [proView, setProView] = useState<ProView>("overview");
  const [gameView, setGameView] = useState<GameView>("world");
  const [selectedTerritory, setSelectedTerritory] = useState<TerritoryId | null>(null);
  const [accepted, setAccepted] = usePersistentState<string[]>("pcmcp-accepted-real-quests", []);
  const [range, setRange] = useState("30 days");
  const [intelOpen, setIntelOpen] = useState(true);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [searchOpen, setSearchOpen] = useState(false);
  const [xp, setXp] = usePersistentState("pcmcp-xp-real", 0); // real XP only: 0 until a real, defined accomplishment awards some
  const [connectedIds, setConnectedIds] = usePersistentState<TerritoryId[]>(
    "pcmcp-connections",
    territories.map((t) => t.id),
  );
  const showDemo = true,
    setShowDemo = (_v: boolean) => {}; // full dashboard layout is always on; every number in it is real or empty (no demo data exists)
  const [feedPaused, setFeedPaused] = usePersistentState("pcmcp-feed-paused", false);
  const [modal, setModal] = useState<ModalState>(null);
  const [notificationOpen, setNotificationOpen] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const [toast, setToast] = useState("");

  const [anim] = usePref(P.anim, true);
  const notify = (message: string) => {
    blip(/fail|could not|can't|error|refused/i.test(message) ? "warn" : "ok");
    setToast(message);
    window.setTimeout(() => setToast(""), 2600);
  };

  const acceptQuest = (id: string) => {
    if (!accepted.includes(id)) {
      setAccepted([...accepted, id]);
      notify(
        "Quest accepted. Progress and any XP come only from real, verified data; accepting awards nothing.",
      );
    }
  };

  const connectTerritory = (id: TerritoryId) => {
    if (!connectedIds.includes(id)) {
      setConnectedIds([...connectedIds, id]);
      notify(`${territories.find((t) => t.id === id)?.proName} connected in demonstration mode`);
    }
  };

  const disconnectTerritory = (id: TerritoryId) => {
    setConnectedIds(connectedIds.filter((item) => item !== id));
    notify(
      `${territories.find((t) => t.id === id)?.proName} disconnected from demo synchronization`,
    );
  };

  return (
    <div className={`app ${mode} ${anim ? "" : "no-anim"}`}>
      {mode === "professional" ? (
        <Professional
          view={proView}
          setView={setProView}
          setMode={setMode}
          range={range}
          setRange={setRange}
          intelOpen={intelOpen}
          setIntelOpen={setIntelOpen}
          sidebarOpen={sidebarOpen}
          setSidebarOpen={setSidebarOpen}
          searchOpen={searchOpen}
          setSearchOpen={setSearchOpen}
          notify={notify}
          selectedTerritory={selectedTerritory}
          setSelectedTerritory={setSelectedTerritory}
          openModal={setModal}
          notificationOpen={notificationOpen}
          setNotificationOpen={setNotificationOpen}
          profileOpen={profileOpen}
          setProfileOpen={setProfileOpen}
          showDemo={showDemo}
          setShowDemo={setShowDemo}
          connectedIds={connectedIds}
          connectTerritory={connectTerritory}
          disconnectTerritory={disconnectTerritory}
        />
      ) : (
        <SideQuest
          view={gameView}
          setView={setGameView}
          setMode={setMode}
          selectedTerritory={selectedTerritory}
          setSelectedTerritory={setSelectedTerritory}
          accepted={accepted}
          acceptQuest={acceptQuest}
          xp={xp}
          notify={notify}
          openModal={setModal}
          connectedIds={connectedIds}
          connectTerritory={connectTerritory}
          disconnectTerritory={disconnectTerritory}
          feedPaused={feedPaused}
          setFeedPaused={setFeedPaused}
          openAnalytics={(id) => {
            setSelectedTerritory(id);
            setProView("overview");
            setMode("professional");
          }}
        />
      )}
      {toast && (
        <div className="toast">
          <Icon name="spark" size={16} />
          {toast}
        </div>
      )}
      {modal && <Modal modal={modal} close={() => setModal(null)} />}
    </div>
  );
}

type ProfessionalProps = {
  view: ProView;
  setView: (v: ProView) => void;
  setMode: (m: Mode) => void;
  range: string;
  setRange: (v: string) => void;
  intelOpen: boolean;
  setIntelOpen: (v: boolean) => void;
  sidebarOpen: boolean;
  setSidebarOpen: (v: boolean) => void;
  searchOpen: boolean;
  setSearchOpen: (v: boolean) => void;
  notify: (s: string) => void;
  selectedTerritory: TerritoryId | null;
  setSelectedTerritory: (v: TerritoryId | null) => void;
  openModal: (m: ModalState) => void;
  notificationOpen: boolean;
  setNotificationOpen: (v: boolean) => void;
  profileOpen: boolean;
  setProfileOpen: (v: boolean) => void;
  connectedIds: TerritoryId[];
  connectTerritory: (id: TerritoryId) => void;
  disconnectTerritory: (id: TerritoryId) => void;
  showDemo: boolean;
  setShowDemo: (v: boolean) => void;
};

const LIVE_TERRITORIES = () => territories.filter((t) => LIVE_MAP[t.id]);

function StartHere({ go }: { go: (v: ProView) => void }) {
  const L = useLive();
  const step = L.status !== "paired" ? (L.status === "offline" ? 0 : 1) : L.liveCount > 0 ? 3 : 2;
  const row = (n: number, title: string, text: string) => (
    <li className={step > n ? "done" : step === n ? "now" : ""}>
      <b>{step > n ? "✓" : n + 1}</b>
      <span>
        <strong>{title}</strong>
        <small>{text}</small>
      </span>
    </li>
  );
  return (
    <section className="start-here" data-start-here>
      <span>START HERE</span>
      <h3>See your own real numbers</h3>
      <ol>
        {row(
          0,
          step > 0 ? "PCMCP is running on this computer" : "Start PCMCP on this computer",
          step > 0
            ? "Good, this page can see it."
            : "It is not running yet. Open the PCMCP app (or use the command shown above), then press Check again.",
        )}
        {row(
          1,
          "Allow this page in",
          "Press Pair with PCMCP below. A small window from your own computer asks you to approve it. Tick the box that lets it add connections.",
        )}
        {row(
          2,
          "Add a connection, then read it",
          'Open Add Connection, pick a source, choose its metrics, then press "Save choices and read now". A connection only shows LIVE after it has been read once.',
        )}
        {row(
          3,
          "Done",
          "LIVE connections show their real values here. Nothing on this page is made up.",
        )}
      </ol>
      <div className="heading-actions">
        <button className="primary-button" onClick={() => go("connections")}>
          Add Connection
        </button>
      </div>
    </section>
  );
}

// Weekly report (Settings): opt-in (off by default); when enabled, every 7 days while PCMCP is open, save a report of real readings to Documents/PCMCP Reports.
function WeeklyReport({ notify }: { notify: (s: string) => void }) {
  const L = useLive();
  const [on] = usePref(P.weekly, false);
  const [last, setLast] = usePref<string>(P.weeklyLast, "");
  useEffect(() => {
    if (!on || L.status !== "paired" || !L.manage || !L.connections.length) return;
    if (last && Date.now() - Date.parse(last) < 7 * 86400000) return;
    const t = window.setTimeout(async () => {
      try {
        const r = await L.client.saveReport(
          buildReport(L, "7 days", [
            "health",
            "files",
            "growth",
            "installs",
            "ads",
            "business",
            "agents",
          ]),
        );
        setLast(new Date().toISOString());
        notify(`Weekly report saved: ${r.saved}`);
      } catch (e: any) {
        notify("Weekly report could not be saved: " + (e?.message || "unknown reason"));
      }
    }, 5000);
    return () => window.clearTimeout(t);
  }, [on, L.status, L.manage, L.connections.length, last]); // eslint-disable-line
  return null;
}

function UpdateNotice() {
  const L = useLive();
  const [enabled] = usePersistentState<boolean>("pcmcp-update-check", true);
  const [dismissed, setDismissed] = usePersistentState<string>("pcmcp-update-dismissed", "");
  const [info, setInfo] = useState<{
    current: string;
    latest: string | null;
    newer: boolean;
    notes_url?: string | null;
  } | null>(null);
  const [phase, setPhase] = useState<"idle" | "working" | "restarting" | "failed">("idle");
  const [why, setWhy] = useState("");
  useEffect(() => {
    if (!enabled || L.status !== "paired") return;
    let on = true;
    L.client
      .update()
      .then((r) => {
        if (on) setInfo(r);
      })
      .catch(() => {
        /* no answer means no notice, never a made-up one */
      });
    return () => {
      on = false;
    };
  }, [enabled, L.status]); // eslint-disable-line
  if (!enabled || !info?.newer || !info.latest || (dismissed === info.latest && phase === "idle"))
    return null;
  const go = async () => {
    setPhase("working");
    setWhy("");
    try {
      const r = await L.client.applyUpdate();
      if (!r.installed) {
        setPhase("failed");
        setWhy(r.error || "The update did not install.");
        return;
      }
      setPhase("restarting");
      // PCMCP restarts itself with the new version. Wait until it answers with the new version, then reload.
      for (let i = 0; i < 60; i++) {
        await new Promise((res) => setTimeout(res, 1000));
        const h = await L.client.health();
        if (h?.pcmcp === r.to) {
          window.location.reload();
          return;
        }
      }
      setPhase("failed");
      setWhy(
        "The new version installed but PCMCP did not come back. Quit and reopen the PCMCP app.",
      );
    } catch (e: any) {
      setPhase("failed");
      setWhy(e?.message || "The update did not install.");
    }
  };
  return (
    <div className="update-notice" role="status" data-update-notice>
      <span>
        <b>PCMCP {info.latest} is out.</b> You have {info.current}.
        {phase === "working"
          ? " Installing…"
          : phase === "restarting"
            ? " Installed. Restarting PCMCP…"
            : ""}
        {phase === "failed" ? (
          <>
            <br />
            <b>Update failed:</b> {why}
          </>
        ) : null}
      </span>
      {L.manage && phase !== "working" && phase !== "restarting" && (
        <button className="primary-button" data-update-now onClick={go}>
          {phase === "failed" ? "Try again" : "Update now"}
        </button>
      )}
      <a href={info.notes_url || "#"} target="_blank" rel="noopener noreferrer">
        See what's new
      </a>
      {phase === "idle" && (
        <button aria-label="Dismiss update notice" onClick={() => setDismissed(info.latest!)}>
          Dismiss
        </button>
      )}
    </div>
  );
}

const sampleOf = (L: ReturnType<typeof useLive>, territory: string, metric: string) => {
  const c = L.connectionFor(territory);
  return c ? L.latest.find((r) => r.connection === c.id && r.metric === metric) : undefined;
};
const fmtSample = (s?: { value: number; unit: string }) =>
  s ? formatValue(s.value, s.unit) : null;

function EmptyState({
  title = "Nothing here yet",
  text = "Connect a source to fill this.",
  cta = true,
}: {
  title?: string;
  text?: string;
  cta?: boolean;
}) {
  return (
    <div className="empty-state" data-empty-state>
      <Icon name="plug" size={20} />
      <b>{title}</b>
      <span>{text}</span>
      {cta && (
        <button
          className="secondary-button"
          onClick={() =>
            window.dispatchEvent(new CustomEvent("pcmcp-go", { detail: "connections" }))
          }
        >
          Add Connection
        </button>
      )}
    </div>
  );
}

function Professional(p: ProfessionalProps) {
  const live = useLive();
  const [activeNav, setActiveNav] = useState("Overview");
  const [isCompactIntel, setIsCompactIntel] = useState(
    () => typeof window !== "undefined" && window.matchMedia("(max-width: 1099px)").matches,
  );
  const [isMobileNav, setIsMobileNav] = useState(
    () => typeof window !== "undefined" && window.matchMedia("(max-width: 767px)").matches,
  );
  const [intelDrawerOpen, setIntelDrawerOpen] = useState(false);
  const [sidebarDrawerOpen, setSidebarDrawerOpen] = useState(false);

  useEffect(() => {
    const mqIntel = window.matchMedia("(max-width: 1099px)");
    const mqNav = window.matchMedia("(max-width: 767px)");
    const sync = () => {
      setIsCompactIntel(mqIntel.matches);
      setIsMobileNav(mqNav.matches);
      if (!mqIntel.matches) setIntelDrawerOpen(false);
      if (!mqNav.matches) setSidebarDrawerOpen(false);
    };
    sync();
    mqIntel.addEventListener("change", sync);
    mqNav.addEventListener("change", sync);
    return () => {
      mqIntel.removeEventListener("change", sync);
      mqNav.removeEventListener("change", sync);
    };
  }, []);

  useEffect(() => {
    if (!sidebarDrawerOpen && !intelDrawerOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setSidebarDrawerOpen(false);
        setIntelDrawerOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [sidebarDrawerOpen, intelDrawerOpen]);

  useEffect(() => {
    const h = (e: any) => {
      p.setView(e.detail);
      p.setSelectedTerritory(null);
      setActiveNav("Overview");
      setSidebarDrawerOpen(false);
    };
    window.addEventListener("pcmcp-go", h);
    return () => window.removeEventListener("pcmcp-go", h);
  }); // eslint-disable-line
  useEffect(() => {
    const h = (e: any) => {
      const t = territories.find((x) => x.id === e.detail);
      if (t) selectNav(t.proName);
    };
    window.addEventListener("pcmcp-territory", h);
    return () => window.removeEventListener("pcmcp-territory", h);
  }); // eslint-disable-line
  const [expandedWidget, setExpandedWidget] = useState<string | null>(null);
  const [hiddenWidgets, setHiddenWidgets] = useState<string[]>([]);
  const [searchQuery, setSearchQuery] = useState("");
  const searchWrapRef = useRef<HTMLDivElement>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);
  const suppressSearchFocusRef = useRef(false);
  const notifWrapRef = useRef<HTMLDivElement>(null);
  const notifBtnRef = useRef<HTMLButtonElement>(null);
  const profileWrapRef = useRef<HTMLDivElement>(null);
  const profileBtnRef = useRef<HTMLButtonElement>(null);

  useDismissableOverlay(
    p.searchOpen,
    () => {
      suppressSearchFocusRef.current = true;
      p.setSearchOpen(false);
      queueMicrotask(() => {
        suppressSearchFocusRef.current = false;
      });
    },
    searchWrapRef,
    searchInputRef,
  );
  useDismissableOverlay(
    p.notificationOpen,
    () => p.setNotificationOpen(false),
    notifWrapRef,
    notifBtnRef,
  );
  useDismissableOverlay(
    p.profileOpen,
    () => p.setProfileOpen(false),
    profileWrapRef,
    profileBtnRef,
  );

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        if (document.querySelector("dialog[open]")) return;
        e.preventDefault();
        searchInputRef.current?.focus();
        p.setSearchOpen(true);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [p.setSearchOpen]);
  const [seenAt, setSeenAt] = usePersistentState<string>("pcmcp-notif-seen", ""); // unread = real notifications newer than this stored time
  const liveNotes = live.status === "paired" ? live.notifications : [];
  const unread = liveNotes.filter((n: any) => String(n.at) > seenAt).length;
  const newest = liveNotes.reduce((m: string, n: any) => (String(n.at) > m ? String(n.at) : m), "");
  const proNav = [
    ["Overview", "grid"],
    ["System Health", "pulse"],
    ["Files & Storage", "folder"],
    ["Development", "code"],
    ["AI Agents", "bot"],
    ["GitHub", "github"],
    ["YouTube", "play"],
    ["Advertising", "target"],
    ["Business Analytics", "chart"],
    ["Custom Dashboards", "grid"],
  ];

  const selectNav = (name: string) => {
    setSidebarDrawerOpen(false);
    if (name === "Overview") {
      p.setView("overview");
      setActiveNav(name);
      p.setSelectedTerritory(null);
      return;
    }
    if (name === "Custom Dashboards") {
      p.setView("dashboards");
      setActiveNav(name);
      p.setSelectedTerritory(null);
      return;
    }
    const territory = territories.find((t) => t.proName === name);
    if (territory) {
      setActiveNav(name);
      p.setView("overview");
      p.setSelectedTerritory(territory.id);
      if (!p.connectedIds.includes(territory.id))
        p.notify("Showing demo analytics for a disconnected service");
    }
  };

  const toggleSidebar = () => {
    if (isMobileNav) {
      setSidebarDrawerOpen((v) => !v);
      setIntelDrawerOpen(false);
    } else {
      p.setSidebarOpen(!p.sidebarOpen);
    }
  };

  const toggleIntel = () => {
    if (isCompactIntel) {
      setIntelDrawerOpen((v) => !v);
      setSidebarDrawerOpen(false);
    } else {
      p.setIntelOpen(!p.intelOpen);
    }
  };

  const closeDrawers = () => {
    setSidebarDrawerOpen(false);
    setIntelDrawerOpen(false);
  };

  const sidebarExpanded = isMobileNav ? sidebarDrawerOpen : p.sidebarOpen;
  const intelExpanded = isCompactIntel ? intelDrawerOpen : p.intelOpen;
  const hasOpenDrawer = (isMobileNav && sidebarDrawerOpen) || (isCompactIntel && intelDrawerOpen);

  return (
    <div
      className={`pro-shell ${!p.sidebarOpen && !isMobileNav ? "sidebar-collapsed" : ""} ${!p.intelOpen && !isCompactIntel ? "intel-collapsed" : ""} ${hasOpenDrawer ? "has-drawer-open" : ""}`}
    >
      <header className="pro-topbar">
        <button
          className="brand"
          onClick={() => {
            p.setView("overview");
            p.setSelectedTerritory(null);
            setActiveNav("Overview");
            closeDrawers();
          }}
        >
          <Logo />
          <BrandCopy />
        </button>
        <div className="mode-brand-group">
          <ModeSwitch mode="professional" setMode={p.setMode} />
          <span className="demo-data-badge">
            {live.status === "paired"
              ? `REAL DATA ONLY · ${live.liveCount} LIVE`
              : "REAL DATA ONLY · NOT CONNECTED"}
          </span>
        </div>
        <div className="top-actions">
          <div ref={searchWrapRef} className={`global-search ${p.searchOpen ? "open" : ""}`}>
            <Icon name="search" size={16} />
            <input
              ref={searchInputRef}
              role="combobox"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              onFocus={() => {
                if (!suppressSearchFocusRef.current) p.setSearchOpen(true);
              }}
              onClick={() => p.setSearchOpen(true)}
              placeholder="Search pages & actions..."
              aria-label="Search analytics, services, and actions"
              aria-expanded={p.searchOpen}
              aria-haspopup="listbox"
              aria-controls="global-search-results"
            />
            <kbd>⌘ K</kbd>
            {p.searchOpen && (
              <SearchResults
                query={searchQuery}
                select={(name) => {
                  selectNav(name);
                  setSearchQuery("");
                  p.setSearchOpen(false);
                }}
                openSystem={(view) => {
                  p.setView(view);
                  setSearchQuery("");
                  p.setSearchOpen(false);
                }}
              />
            )}
          </div>
          <select
            className="date-select"
            value={p.range}
            onChange={(e) => p.setRange(e.target.value)}
            aria-label="Date range"
          >
            <option>7 days</option>
            <option>30 days</option>
            <option>90 days</option>
            <option>12 months</option>
          </select>
          <div className="sync-status">
            <i /> {live.liveCount} live
          </div>
          <button
            type="button"
            className={`icon-button panel-toggle ${sidebarExpanded ? "panel-active" : ""}`}
            onClick={toggleSidebar}
            aria-label="Toggle Left Sidebar"
            aria-expanded={sidebarExpanded}
            aria-controls="pro-sidebar-nav"
            title="Toggle Left Sidebar"
          >
            <Icon name="panelLeft" size={16} />
          </button>
          <button
            type="button"
            className={`icon-button panel-toggle ${intelExpanded ? "panel-active" : ""}`}
            onClick={toggleIntel}
            aria-label="Toggle Signal Center"
            aria-expanded={intelExpanded}
            aria-controls="signal-center-panel"
            title="Toggle Signal Center"
          >
            <Icon name="panelRight" size={16} />
          </button>
          <div ref={notifWrapRef} className="top-menu-wrap">
            <DisclosureButton
              ref={notifBtnRef}
              className={`icon-button ${unread ? "has-dot" : ""}`}
              label="Notifications"
              expanded={p.notificationOpen}
              controlsId="notification-menu"
              hasPopup="true"
              onClick={() => {
                p.setNotificationOpen(!p.notificationOpen);
                p.setProfileOpen(false);
              }}
            >
              <Icon name="bell" />
            </DisclosureButton>
            {p.notificationOpen && (
              <NotificationMenu
                unread={unread}
                markRead={() => {
                  if (newest) setSeenAt(newest);
                }}
                openModal={p.openModal}
                close={() => p.setNotificationOpen(false)}
              />
            )}
          </div>
          <div ref={profileWrapRef} className="top-menu-wrap">
            <DisclosureButton
              ref={profileBtnRef}
              className="avatar small"
              label="Account and connection menu"
              expanded={p.profileOpen}
              controlsId="profile-menu"
              hasPopup="true"
              onClick={() => {
                p.setProfileOpen(!p.profileOpen);
                p.setNotificationOpen(false);
              }}
            >
              YOU
            </DisclosureButton>
            {p.profileOpen && (
              <ProfileMenu
                openModal={p.openModal}
                close={() => p.setProfileOpen(false)}
                connectionCount={p.connectedIds.length}
              />
            )}
          </div>
        </div>
      </header>

      {hasOpenDrawer && (
        <div className="drawer-backdrop" onClick={closeDrawers} aria-hidden="true" />
      )}

      <aside className={`pro-sidebar ${isMobileNav && sidebarDrawerOpen ? "drawer-open" : ""}`}>
        <DisclosureButton
          className="collapse-button"
          label={
            isMobileNav
              ? sidebarDrawerOpen
                ? "Close sidebar"
                : "Open sidebar"
              : p.sidebarOpen
                ? "Collapse sidebar"
                : "Expand sidebar"
          }
          expanded={sidebarExpanded}
          controlsId="pro-sidebar-nav"
          onClick={toggleSidebar}
        >
          {isMobileNav ? "×" : "‹"}
        </DisclosureButton>
        <nav id="pro-sidebar-nav">
          <span className="nav-label">COMMAND CENTER</span>
          {proNav.map(([name, icon], index) => {
            const territory = territories.find((t) => t.proName === name);
            const disconnected = false;
            return (
              <button
                key={name}
                className={`${activeNav === name && !["privacy", "settings", "connections"].includes(p.view) ? "active" : ""} ${disconnected ? "demo-disconnected" : ""} `}
                onClick={() => selectNav(name)}
                title={name}
              >
                <Icon name={icon} />
                <span>{name}</span>
                {disconnected && <small>DEMO</small>}
              </button>
            );
          })}
          <span className="nav-label lower">SYSTEM</span>
          <button
            onClick={() => {
              p.setView("connections");
              setSidebarDrawerOpen(false);
            }}
            className={p.view === "connections" ? "active" : ""}
          >
            <Icon name="plug" />
            <span>Add Connection</span>
            <b>+</b>
          </button>
          <button
            onClick={() => {
              p.setView("privacy");
              setSidebarDrawerOpen(false);
            }}
            className={p.view === "privacy" ? "active" : ""}
          >
            <Icon name="shield" />
            <span>Privacy & Permissions</span>
          </button>
          <button
            onClick={() => {
              p.setView("settings");
              setSidebarDrawerOpen(false);
            }}
            className={p.view === "settings" ? "active" : ""}
          >
            <Icon name="gear" />
            <span>Settings</span>
          </button>
        </nav>
        <div className="sidebar-usage">
          <span>LIVE SOURCES</span>
          <strong>
            {live.liveCount} <em>/ {ALL_TERRITORIES().length}</em>
          </strong>
          <div>
            <i style={{ width: `${(live.liveCount / ALL_TERRITORIES().length) * 100}%` }} />
          </div>
          <small>pages with a source reading right now</small>
        </div>
      </aside>

      <main className="pro-main">
        <UpdateNotice />
        <WeeklyReport notify={p.notify} />
        {p.view === "overview" &&
          (p.selectedTerritory ? (
            p.selectedTerritory === "files" ? (
              <FilesPage notify={p.notify} openModal={p.openModal} />
            ) : MULTI_MAP[p.selectedTerritory] ? (
              <SourcesPage
                key={p.selectedTerritory}
                territory={p.selectedTerritory}
                notify={p.notify}
                openModal={p.openModal}
              />
            ) : (
              <ProTerritoryDetail
                id={p.selectedTerritory}
                range={p.range}
                onBack={() => {
                  p.setSelectedTerritory(null);
                  setActiveNav("Overview");
                }}
                notify={p.notify}
                openModal={p.openModal}
              />
            )
          ) : (
            <Overview
              range={p.range}
              expandedWidget={expandedWidget}
              setExpandedWidget={setExpandedWidget}
              hiddenWidgets={hiddenWidgets}
              setHiddenWidgets={setHiddenWidgets}
              openModal={p.openModal}
              notify={p.notify}
            />
          ))}
        {p.view === "dashboards" && <CustomDashboards notify={p.notify} />}
        {p.view === "connections" && (
          <ConnectionManager notify={p.notify} openModal={p.openModal} />
        )}
        {p.view === "privacy" && (
          <PrivacyDashboard notify={p.notify} openModal={p.openModal} showDemo={p.showDemo} />
        )}
        {p.view === "settings" && <Settings notify={p.notify} />}
      </main>

      <aside className={`intel-panel ${isCompactIntel && intelDrawerOpen ? "drawer-open" : ""}`}>
        <DisclosureButton
          className="intel-toggle"
          label={
            isCompactIntel
              ? intelDrawerOpen
                ? "Close Signal Center"
                : "Open Signal Center"
              : p.intelOpen
                ? "Collapse Signal Center"
                : "Expand Signal Center"
          }
          expanded={intelExpanded}
          controlsId="signal-center-panel"
          onClick={toggleIntel}
        >
          {isCompactIntel ? "×" : p.intelOpen ? "›" : "‹"}
        </DisclosureButton>
        <div id="signal-center-panel" className="intel-content">
          <div className="panel-heading">
            <div>
              <small>FROM YOUR PCMCP</small>
              <h3>Signal Center</h3>
            </div>
            <span className="live-pulse">{live.status === "paired" ? "LIVE" : "OFFLINE"}</span>
          </div>
          <section className="intel-section">
            <div className="section-title">
              <span>READING NOW</span>
              <b>{live.liveCount}</b>
            </div>
            {live.liveCount ? (
              <p className="real-note">
                {LIVE_TERRITORIES()
                  .filter((t) => live.liveFor(t.id))
                  .map((t) => t.proName)
                  .join(", ")}
              </p>
            ) : (
              <EmptyState title="Nothing is being read" text="Connect a source to fill this." />
            )}
          </section>
          <section className="intel-section">
            <div className="section-title">
              <span>ALERTS</span>
              <b>{liveNotes.length}</b>
            </div>
            {liveNotes.length ? (
              liveNotes.slice(0, 5).map((n: any) => (
                <Insight
                  key={n.id}
                  severity="warning"
                  icon="pulse"
                  title={n.title}
                  meta={`${ago(n.at)} · LIVE`}
                  action="View evidence"
                  onOpen={() =>
                    p.openModal({
                      live: true,
                      eyebrow: "ALERT · LIVE FROM YOUR PCMCP",
                      title: n.title,
                      content: (
                        <EvidenceDetail
                          source="Your PCMCP watch rules"
                          metric={n.title}
                          value={ago(n.at)}
                          recommendation={String(n.detail || "")}
                        />
                      ),
                    })
                  }
                />
              ))
            ) : (
              <p className="real-note">
                No alerts. One appears here when a watch rule fires or a connection can't be read.
              </p>
            )}
          </section>
          <p className="safe-note">
            <Icon name="shield" size={14} /> Recommendations never execute without your permission.
          </p>
        </div>
      </aside>
    </div>
  );
}

function Overview({
  range,
  expandedWidget,
  setExpandedWidget,
  hiddenWidgets,
  setHiddenWidgets,
  openModal,
  notify,
}: {
  range: string;
  expandedWidget: string | null;
  setExpandedWidget: (s: string | null) => void;
  hiddenWidgets: string[];
  setHiddenWidgets: (s: string[]) => void;
  openModal: (m: ModalState) => void;
  notify: (s: string) => void;
}) {
  const live = useLive();
  const [customizing, setCustomizing] = useState(false);
  const [humor] = usePref(P.humor, true);
  const [layout, setLayout] = usePersistentState<"standard" | "dense">(
    "pcmcp-dashboard-layout",
    "standard",
  );
  const [widgetOrder, setWidgetOrder] = usePersistentState("pcmcp-widget-order", [
    "performance",
    "resources",
    "growth",
  ]);
  const activeWidgets = widgetOrder.filter((id) => id !== "goals");
  const diskUsed = sampleOf(live, "system", "disk.used_percent");
  const notes = live.status === "paired" ? live.notifications.length : 0;
  const stored = live.privacy?.local_data?.stored_samples;
  const rep = live.privacy?.reporting;
  const summaries: [string, string, string, string, string][] = [
    [
      "Active connections",
      String(live.liveCount),
      live.status === "paired"
        ? `${live.connections.length} set up · of ${ALL_TERRITORIES().length} pages`
        : `of ${ALL_TERRITORIES().length} pages reading`,
      live.liveCount ? "LIVE" : "EMPTY",
      "#55d9ff",
    ],
    ["Needs attention", String(notes), "alerts", notes ? "LIVE" : "NONE", "#f3b95f"],
    [
      "Resources used",
      diskUsed ? String(Math.round(diskUsed.value)) : "—",
      diskUsed ? "% disk used" : "connect System Health",
      diskUsed ? "LIVE" : "EMPTY",
      "#c487ff",
    ],
  ];
  if (live.status === "paired") {
    if (stored != null)
      summaries.push(["Values stored", String(stored), "kept on this computer", "LIVE", "#94f66e"]);
    summaries.push([
      "Changes recorded",
      String(live.changes.length),
      live.changes.length ? `latest ${ago(live.changes[0]?.observed_at)}` : "none yet",
      "LIVE",
      "#94f66e",
    ]);
    if (rep) {
      summaries.push([
        "Days of use counted",
        String((rep.sent_day_count || 0) + (rep.unsent_days || 0)),
        rep.destination_configured
          ? `${rep.sent_day_count || 0} day(s) reported`
          : "kept locally; nothing sent",
        "LIVE",
        "#94f66e",
      ]);
      summaries.push([
        "First report",
        String(rep.first_report || "not yet"),
        "first observed open",
        "LIVE",
        "#94f66e",
      ]);
    }
  }
  const visible = (id: string) => !hiddenWidgets.includes(id);
  const report = () =>
    openModal({
      live: true,
      wide: true,
      eyebrow: "REPORT · YOUR REAL DATA",
      title: "Your PCMCP report",
      content: <ReportBuilder range={range} notify={notify} />,
    });
  return (
    <div className="dashboard-page">
      <div className="page-heading">
        <div>
          <span>MISSION CONTROL / OVERVIEW · REAL DATA ONLY</span>
          <h1>{greeting()}</h1>
          <p>
            {humor
              ? quip({
                  live: live.liveCount,
                  alerts: notes,
                  folders: live.connections.filter((c) => c.type === "files").length,
                }) + " "
              : ""}
            Only real readings from your own PCMCP are shown. Anything empty says what to connect.
          </p>
        </div>
        <div className="heading-actions">
          <button
            className={`secondary-button ${customizing ? "active-control" : ""}`}
            onClick={() => setCustomizing(!customizing)}
          >
            <Icon name="grid" size={15} /> {customizing ? "Done customizing" : "Customize"}
          </button>
          <button className="primary-button" onClick={report}>
            Generate report
          </button>
        </div>
      </div>
      <LiveStatusBar openModal={openModal} notify={notify} />
      {live.liveCount === 0 && (
        <StartHere go={(v) => window.dispatchEvent(new CustomEvent("pcmcp-go", { detail: v }))} />
      )}
      <div className="summary-grid" data-live-overview={live.status === "paired" ? "" : undefined}>
        {summaries.map(([label, value, unit, trend, color]) => (
          <article className="summary-card" key={label}>
            <div className="summary-top">
              <span>{label}</span>
              <b style={{ color }}>{trend}</b>
            </div>
            <div className="summary-value">
              <strong>{value}</strong>
              <small>{unit}</small>
            </div>
          </article>
        ))}
      </div>
      <AllNumbers range={range} />
      <div className="workspace-heading">
        <div>
          <span>ANALYTICS WORKSPACE</span>
          <small>
            {range}
            {customizing ? " · Select move or remove on each widget" : ""}
          </small>
        </div>
        <div>
          <button
            className={layout === "dense" ? "active-control" : ""}
            title="Grid layout"
            onClick={() => setLayout(layout === "standard" ? "dense" : "standard")}
          >
            <Icon name="grid" size={15} />
          </button>
          <button
            onClick={() =>
              openModal({
                eyebrow: "WIDGET LIBRARY",
                title: "Add dashboard widget",
                content: (
                  <WidgetLibrary
                    hidden={hiddenWidgets}
                    add={(id) => {
                      setHiddenWidgets(hiddenWidgets.filter((x) => x !== id));
                      notify("Widget added to the workspace");
                    }}
                  />
                ),
              })
            }
          >
            + Add widget
          </button>
        </div>
      </div>
      <div
        className={`analytics-grid ${expandedWidget ? "has-expanded" : ""} ${layout === "dense" ? "dense-grid" : ""} ${customizing ? "customizing" : ""}`}
      >
        {activeWidgets.map(
          (id) =>
            visible(id) && (
              <ChartWidget
                key={id}
                id={id}
                title={
                  id === "performance"
                    ? "Ecosystem performance"
                    : id === "resources"
                      ? "Resource consumption"
                      : "Growth & engagement"
                }
                meta={
                  id === "performance"
                    ? "Stored history from your first live source"
                    : id === "resources"
                      ? "This computer, from System Health"
                      : "YouTube and GitHub, latest reads"
                }
                expanded={expandedWidget === id}
                customizing={customizing}
                onMove={() => {
                  const index = activeWidgets.indexOf(id);
                  const next = [...activeWidgets];
                  next.splice(index, 1);
                  next.splice((index + 1) % next.length, 0, id);
                  setWidgetOrder(next);
                }}
                onExpand={() => setExpandedWidget(expandedWidget === id ? null : id)}
                onRemove={() => setHiddenWidgets([...hiddenWidgets, id])}
              >
                {id === "performance" ? (
                  <PerformanceChart range={range} />
                ) : id === "resources" ? (
                  <ResourceChart />
                ) : (
                  <GrowthChart />
                )}
              </ChartWidget>
            ),
        )}
      </div>
      {hiddenWidgets.length > 0 && (
        <button className="restore-widget" onClick={() => setHiddenWidgets([])}>
          Restore {hiddenWidgets.length} hidden widget{hiddenWidgets.length > 1 ? "s" : ""}
        </button>
      )}
      <ActivityFeed openModal={openModal} />
    </div>
  );
}

function ChartWidget({
  title,
  meta,
  children,
  expanded,
  onExpand,
  onRemove,
  onMove = () => {},
  customizing = false,
}: {
  id: string;
  title: string;
  meta: string;
  children: React.ReactNode;
  expanded: boolean;
  onExpand: () => void;
  onRemove: () => void;
  onMove?: () => void;
  customizing?: boolean;
}) {
  return (
    <article className={`chart-widget ${expanded ? "expanded" : ""}`}>
      <header>
        <div>
          <h3>{title}</h3>
          <span>{meta}</span>
        </div>
        <div>
          <button
            className={customizing ? "control-ready" : ""}
            onClick={onMove}
            title="Move widget"
          >
            ⠿
          </button>
          <button onClick={onExpand} title="Expand widget">
            ↗
          </button>
          <button onClick={onRemove} title="Remove widget">
            ×
          </button>
        </div>
      </header>
      {children}
    </article>
  );
}

function PerformanceChart({ range }: { range?: string }) {
  const L = useLive();
  const t = ["system", "developer", "github", "youtube", "files"].find(
    (id) => L.liveFor(id) && L.connectionFor(id),
  );
  return t ? (
    <LiveHistory territory={t} range={range} />
  ) : (
    <EmptyState text="Connect a source to fill this chart. It draws only values PCMCP has read and stored." />
  );
}

function ResourceChart() {
  const L = useLive();
  const used = sampleOf(L, "system", "disk.used_percent"),
    cpu = sampleOf(L, "system", "cpu.load_1m"),
    mem = sampleOf(L, "system", "memory.available_bytes"),
    free = sampleOf(L, "system", "disk.free_bytes");
  if (!used && !cpu && !mem && !free)
    return <EmptyState text="Connect System Health to fill this." />;
  const item = (name: string, s: any, cls: string) => (
    <div key={name}>
      <span>
        <i className={cls} />
        {name}
      </span>
      <b>{fmtSample(s) ?? "—"}</b>
      <small>{s ? "LIVE" : "not read"}</small>
    </div>
  );
  return (
    <div className="resource-chart">
      <div className="donut">
        <svg viewBox="0 0 120 120">
          <circle cx="60" cy="60" r="47" />
          {used && (
            <circle
              className="seg storage"
              cx="60"
              cy="60"
              r="47"
              pathLength="100"
              style={{
                strokeDasharray: `${Math.max(0, Math.min(100, used.value))} 100`,
                strokeDashoffset: 0,
              }}
            />
          )}
        </svg>
        <div>
          <strong>{used ? fmtSample(used) : "—"}</strong>
          <span>disk used</span>
        </div>
      </div>
      <div className="resource-legend">
        {item("CPU load (1 min)", cpu, "cpu")}
        {item("Memory available", mem, "mem")}
        {item("Disk used", used, "storage")}
        {item("Disk free", free, "")}
      </div>
    </div>
  );
}

function GrowthChart() {
  const L = useLive();
  const rows = (["youtube", "github"] as const).flatMap((id) =>
    L.connectionFor(id)
      ? (L.metricsFor(id) || []).map((m) => ({
          key: `${id}:${m.label}`,
          label: `${id === "youtube" ? "YouTube" : "GitHub"} · ${m.label}`,
          value: m.value,
          stale: m.stale,
        }))
      : [],
  );
  if (!rows.length) return <EmptyState text="Connect YouTube or GitHub to fill this." />;
  return (
    <div className="growth-chart">
      <div className="growth-numbers">
        {rows.map((r) => (
          <div key={r.key}>
            <span>{r.label}</span>
            <strong>{r.value}</strong>
            <em>{r.stale ? "LAST KNOWN" : "LIVE"}</em>
          </div>
        ))}
      </div>
    </div>
  );
}

function GoalBars() {
  return (
    <EmptyState
      title="No goals set"
      text="PCMCP has no goal setting yet, so nothing is shown. Nothing here is made up."
      cta={false}
    />
  );
}

function ActivityFeed({ openModal = () => {} }: { openModal?: (m: ModalState) => void }) {
  const L = useLive();
  const changes = L.status === "paired" ? L.changes : [];
  const detail = (c: any) =>
    openModal({
      live: true,
      eyebrow: "ACTIVITY EVIDENCE · LIVE FROM YOUR PCMCP",
      title: `${c.type}: ${c.entity}`,
      content: (
        <div className="evidence-detail">
          <div>
            <span>SOURCE</span>
            <b>{c.source}</b>
          </div>
          <div>
            <span>OBSERVED</span>
            <b>{c.observed_at}</b>
          </div>
          <div>
            <span>BEFORE</span>
            <p>{JSON.stringify(c.previous)}</p>
          </div>
          <div>
            <span>AFTER</span>
            <p>{JSON.stringify(c.current)}</p>
          </div>
          <div>
            <span>NOTE</span>
            <p>
              Recorded by your PCMCP on this computer. Read-only evidence; no action has executed.
            </p>
          </div>
        </div>
      ),
    });
  const empty = (
    <div className="activity-row">
      <i className="info">
        <Icon name="pulse" size={15} />
      </i>
      <div>
        <b>No activity recorded yet</b>
        <span>
          Pair your PCMCP and connect a data source; the changes it records appear here. This feed
          never shows made-up entries.
        </span>
      </div>
      <em>EMPTY</em>
      <time>-</time>
    </div>
  );
  return (
    <section className="activity-section">
      <div className="activity-title">
        <div>
          <span>ACTIVITY & EVIDENCE</span>
          <h3>Latest across your ecosystem</h3>
        </div>
        <button
          onClick={() =>
            openModal({
              live: true,
              eyebrow: "COMPLETE ACTIVITY LOG · LIVE FROM YOUR PCMCP",
              title: "Ecosystem activity",
              wide: true,
              content: (
                <div className="modal-activity">
                  {changes.length ? (
                    changes.map((c) => (
                      <button key={c.event_id} onClick={() => detail(c)}>
                        <b>
                          {c.type} · {c.entity}
                        </b>
                        <span>{c.source}</span>
                        <em>LIVE · {ago(c.observed_at)}</em>
                      </button>
                    ))
                  ) : (
                    <p>
                      No activity recorded yet. Pair your PCMCP and connect a data source; the
                      changes it records appear here.
                    </p>
                  )}
                </div>
              ),
            })
          }
        >
          View all activity →
        </button>
      </div>
      <div className="activity-table">
        {changes.length
          ? changes.slice(0, 4).map((c) => (
              <div className="activity-row" key={c.event_id}>
                <i className="info">
                  <Icon name="pulse" size={15} />
                </i>
                <div>
                  <b>
                    {c.type} · {c.entity}
                  </b>
                  <span>{c.source}</span>
                </div>
                <em>LIVE</em>
                <time>{ago(c.observed_at)}</time>
                <button onClick={() => detail(c)} aria-label={`View ${c.type} details`}>
                  ›
                </button>
              </div>
            ))
          : empty}
      </div>
    </section>
  );
}

function Insight({
  severity,
  icon,
  title,
  meta,
  action,
  onOpen,
}: {
  severity: string;
  icon: string;
  title: string;
  meta: string;
  action: string;
  onOpen: () => void;
}) {
  return (
    <button className={`insight ${severity}`} onClick={onOpen}>
      <i>
        <Icon name={icon} size={15} />
      </i>
      <span>
        <b>{title}</b>
        <small>{meta}</small>
        <em>{action} →</em>
      </span>
    </button>
  );
}

function ProTerritoryDetail({
  id,
  range,
  onBack,
  notify,
  openModal,
}: {
  id: TerritoryId;
  range: string;
  onBack: () => void;
  notify: (s: string) => void;
  openModal: (m: ModalState) => void;
}) {
  const t = territories.find((x) => x.id === id)!;
  const live = useLive(),
    lm = live.metricsFor(id),
    isLive = !!live.connectionFor(id),
    connectable = !!LIVE_MAP[id];
  const [expanded, setExpanded] = useState<string | null>(null),
    [hidden, setHidden] = useState<string[]>([]),
    [reversed, setReversed] = useState(false);
  const widgets = [
    <ChartWidget
      key="detail"
      id="detail"
      title={`${t.proName} performance`}
      meta={`Stored history · ${range}`}
      expanded={expanded === "detail"}
      onMove={() => setReversed(!reversed)}
      onExpand={() => setExpanded(expanded === "detail" ? null : "detail")}
      onRemove={() => setHidden([...hidden, "detail"])}
    >
      {isLive ? (
        <LiveHistory territory={id} range={range} />
      ) : (
        <EmptyState
          text={
            connectable
              ? `Connect ${t.proName} to fill this chart.`
              : NO_CONNECTOR_NOTE[id] || "No real connector exists yet."
          }
          cta={connectable}
        />
      )}
    </ChartWidget>,
    <ChartWidget
      key="signals"
      id="signals"
      title="Detected signals"
      meta="From your watch rules"
      expanded={expanded === "signals"}
      onMove={() => setReversed(!reversed)}
      onExpand={() => setExpanded(expanded === "signals" ? null : "signals")}
      onRemove={() => setHidden([...hidden, "signals"])}
    >
      <EmptyState
        title="No signals yet"
        text="A signal appears here when a watch rule fires on this source."
        cta={false}
      />
    </ChartWidget>,
  ];
  return (
    <div
      className="dashboard-page territory-analytics"
      style={{ "--accent": t.accent } as React.CSSProperties}
    >
      <button className="back-link" onClick={onBack}>
        ← All analytics
      </button>
      <div className="page-heading">
        <div>
          <span style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <StatusPill
              kind={
                isLive
                  ? pillFor(live.connectionFor(id))
                  : connectable
                    ? "notconnected"
                    : "noconnector"
              }
            />{" "}
            {t.proName.toUpperCase()}
          </span>
          <h1>{t.proName}</h1>
          <p>
            {isLive
              ? "Tiles marked LIVE are real readings from your own PCMCP (LAST KNOWN means the latest read failed)."
              : connectable
                ? `Connect ${t.proName} below to see real readings here.`
                : (NO_CONNECTOR_NOTE[id] || "No real connector exists yet.") +
                  " This page stays empty until one exists."}
          </p>
        </div>
        <div className="heading-actions">
          <button
            className="secondary-button"
            onClick={() => {
              downloadDemoFile(`${t.id}-evidence.json`, {
                source: t.proName,
                range,
                exported: new Date().toISOString(),
                live: isLive,
                metrics: lm || [],
              });
              notify("Evidence exported (real readings only)");
            }}
          >
            <Icon name="eye" size={15} /> Export evidence
          </button>
          <button
            className="primary-button"
            onClick={() =>
              openModal({
                live: true,
                eyebrow: "SAFE ACTION REVIEW · YOUR PCMCP",
                title: `${t.proName} recommendations`,
                content: (
                  <EvidenceDetail
                    source={t.proName}
                    metric="Suggested actions"
                    value="None"
                    recommendation="PCMCP does not suggest actions from your data yet. Nothing is invented here, and it never changes the source service."
                  />
                ),
              })
            }
          >
            Review actions
          </button>
        </div>
      </div>
      <div className="detail-metrics">
        {(lm || [])
          .map(
            (m) =>
              [
                m.label,
                m.value,
                m.stale ? (m.value === "Not connected" ? "NOT CONNECTED" : "LAST KNOWN") : "LIVE",
              ] as [string, string, string],
          )
          .map(([label, value, tag]) => (
            <div key={label}>
              <span>{label}</span>
              <strong>{value}</strong>
              <em>{tag}</em>
            </div>
          ))}
        {isLive && !lm?.length && (
          <div>
            <span>Live metrics</span>
            <strong>None yet</strong>
            <em>READ NOW</em>
          </div>
        )}
        {!isLive && (
          <div>
            <span>Live metrics</span>
            <strong>—</strong>
            <em>{connectable ? "CONNECT" : "NO CONNECTOR"}</em>
          </div>
        )}
        <div>
          <span>Data window</span>
          <strong>{range}</strong>
          <em>YOUR PICK</em>
        </div>
      </div>
      {connectable && (
        <div className="connection-grid">
          <article className="connection-card connected">
            <header>
              <span>{t.proName.toUpperCase()}</span>
            </header>
            <LiveCardBlock territory={id} name={t.proName} openModal={openModal} notify={notify} />
          </article>
        </div>
      )}
      <div className={`analytics-grid ${expanded ? "has-expanded" : ""}`}>
        {(reversed ? [...widgets].reverse() : widgets).filter(
          (w) => !hidden.includes(String(w.key)),
        )}
      </div>
      {hidden.length > 0 && (
        <button className="restore-widget" onClick={() => setHidden([])}>
          Restore hidden analytics
        </button>
      )}
      <ActivityFeed openModal={openModal} />
    </div>
  );
}

function ConnectionManager({
  notify,
  openModal,
}: {
  notify: (s: string) => void;
  openModal: (m: ModalState) => void;
}) {
  const live = useLive();
  const [customOpen, setCustomOpen] = useState(false);
  const [endpoint, setEndpoint] = useState("");
  const shq = (x: string) => "'" + x.replace(/'/g, "'\\''") + "'";
  const mcpCmd = `${(document.querySelector('meta[name="pcmcp-start"]') as HTMLMetaElement | null)?.content?.split(" -m ")[0] || "python3"} -m pcmcp_swarm analytics add mcp ${shq(endpoint.trim() || "My MCP server")} --params '{"argv":["npx","-y","<server package>"],"tool":"<read-only tool name>","mappings":[{"metric":"<metric name>","path":"<path in the JSON result>"}]}'`;
  const testCustom = async () => {
    try {
      await navigator.clipboard.writeText(mcpCmd);
      notify(
        "Command copied. MCP servers start a program on this computer, so they are added from Terminal, never from a web page.",
      );
    } catch {
      notify("Select the command and copy it.");
    }
  };
  return (
    <div className="dashboard-page">
      <div className="page-heading">
        <div>
          <span>SYSTEM / CONNECTIONS · REAL DATA ONLY</span>
          <h1>Add Connection</h1>
          <p>
            Connect a real source, choose what to track, then read it. A new connection shows LIVE
            only after "Save choices and read now" (or Read now) has worked once.
          </p>
        </div>
        <button className="primary-button" onClick={() => setCustomOpen(!customOpen)}>
          + Custom MCP server
        </button>
      </div>
      <LiveStatusBar openModal={openModal} notify={notify} />
      {live.status === "paired" && !live.manage && (
        <p className="real-note">
          This page can only look right now. Press "Allow adding connections" above to add one.
        </p>
      )}
      <WatchRules notify={notify} />
      {customOpen && (
        <div className="custom-connection" style={{ display: "grid", gap: 8 }}>
          <div>
            <span>CUSTOM MCP SERVER · READ-ONLY</span>
            <p className="real-note">
              An MCP server is a program PCMCP starts on this computer, so for safety it is added
              from Terminal, never from a web page. Name it here, copy the command, fill in the
              server's package and one read-only tool, and run it. It then appears on this page.
              Known servers: {`${(live as any).presets || "filesystem, github, youtube"}`}.
            </p>
            <input
              value={endpoint}
              onChange={(e) => setEndpoint(e.target.value)}
              placeholder="Name, e.g. My analytics MCP"
            />
          </div>
          <code
            style={{
              fontSize: 11,
              wordBreak: "break-all",
              userSelect: "all",
              padding: "6px 8px",
              background: "#0b100c",
            }}
          >
            {mcpCmd}
          </code>
          <button className="primary-button" onClick={testCustom}>
            Copy command
          </button>
        </div>
      )}
      <div className="connection-grid">
        {territories.map((t) => {
          const conn = live.connectionFor(t.id);
          const connectable = !!LIVE_MAP[t.id];
          const kind = MULTI_MAP[t.id]
            ? live.liveFor(t.id)
              ? "tracking"
              : conn
                ? pillFor(conn)
                : "notconnected"
            : t.id === "files"
              ? live.connections.some((c) => c.type === "files" && pillFor(c) === "tracking")
                ? "tracking"
                : live.connections.some((c) => c.type === "files")
                  ? pillFor(live.connections.find((c) => c.type === "files"))
                  : "notconnected"
              : conn
                ? pillFor(conn)
                : connectable
                  ? "notconnected"
                  : "noconnector";
          return (
            <article
              className={`connection-card ${conn ? "connected" : "disconnected"} state-${kind}`}
              data-card-state={kind}
              key={t.id}
            >
              <header>
                <div
                  className="service-glyph"
                  style={{ "--accent": t.accent } as React.CSSProperties}
                >
                  <Icon
                    name={
                      t.id === "files"
                        ? "folder"
                        : t.id === "developer"
                          ? "code"
                          : t.id === "ai"
                            ? "bot"
                            : t.id === "youtube"
                              ? "play"
                              : t.id === "ads"
                                ? "target"
                                : t.id === "github"
                                  ? "github"
                                  : t.id === "system"
                                    ? "pulse"
                                    : "chart"
                    }
                  />
                </div>
                <StatusPill kind={kind as any} />
              </header>
              <h3>{t.proName}</h3>
              <p>
                {conn
                  ? "Real readings from your own PCMCP."
                  : connectable
                    ? LIVE_MAP[t.id].blurb
                    : MULTI_MAP[t.id]
                      ? "Connect your own accounts or a CSV export on this page."
                      : "No real data source exists for this page yet."}
              </p>
              <LiveCardBlock
                territory={t.id}
                name={t.proName}
                openModal={openModal}
                notify={notify}
                showBlurb={false}
              />
            </article>
          );
        })}
      </div>
    </div>
  );
}

type SavedDashboard = {
  id: string;
  name: string;
  description: string;
  widgets: string[];
  updated: string;
};

function CustomDashboards({ notify }: { notify: (s: string) => void }) {
  const starter: SavedDashboard[] = [];
  const [dashboards, setDashboards] = usePersistentState<SavedDashboard[]>(
    "pcmcp-custom-dashboards",
    starter,
  );
  const [selectedId, setSelectedId] = useState(dashboards[0]?.id || "");
  const selected = dashboards.find((d) => d.id === selectedId);
  const [draft, setDraft] = useState<SavedDashboard | undefined>(selected);
  const [newName, setNewName] = useState("");
  const [deleteArmed, setDeleteArmed] = useState(false);
  useEffect(() => {
    setDraft(selected);
    setDeleteArmed(false);
  }, [selectedId, dashboards]);
  const live = useLive();
  const liveOpts: [string, string][] =
    live.status === "paired"
      ? [
          ["live_changes", "Changes recorded · LIVE"],
          ["live_stored", "Values stored · LIVE"],
          ["live_use_days", "Days of use counted · LIVE"],
          ["live_first", "First report status · LIVE"],
        ]
      : [];
  const widgetOptions = [
    ["health", "System health"],
    ["resources", "Resource consumption"],
    ["growth", "Growth & engagement"],
    ["activity", "Activity evidence"],
    ["business", "Business analytics"],
    ...liveOpts,
  ];
  const widgetValue = (id: string): string | null => {
    const f = (t: string, m: string) => fmtSample(sampleOf(live, t, m));
    if (id === "health") return f("system", "disk.used_percent");
    if (id === "resources") return f("system", "cpu.load_1m");
    if (id === "growth") {
      const r = (["youtube", "github"] as const).flatMap((t) =>
        live.connectionFor(t) ? live.metricsFor(t) || [] : [],
      )[0];
      return r ? `${r.label}: ${r.value}` : null;
    }
    if (id === "activity") return live.status === "paired" ? `${live.changes.length} events` : null;
    return null;
  };
  const liveValue = (id: string) =>
    id === "live_changes"
      ? String(live.changes.length)
      : id === "live_stored"
        ? String(live.privacy?.local_data?.stored_samples ?? 0)
        : id === "live_use_days"
          ? String(
              (live.privacy?.reporting?.sent_day_count || 0) +
                (live.privacy?.reporting?.unsent_days || 0),
            )
          : String(live.privacy?.reporting?.first_report || "not yet");
  const create = () => {
    const name = newName.trim();
    if (!name) {
      notify("Enter a dashboard name");
      return;
    }
    const item: SavedDashboard = {
      id: `dashboard-${Date.now()}`,
      name,
      description: "Custom analytics workspace.",
      widgets: ["health", "growth"],
      updated: "Not saved yet",
    };
    setDashboards([...dashboards, item]);
    setSelectedId(item.id);
    setNewName("");
    notify("Dashboard created — choose widgets and save");
  };
  const save = () => {
    if (!draft) return;
    if (!draft.name.trim()) {
      notify("Dashboard name cannot be empty");
      return;
    }
    setDashboards(
      dashboards.map((d) =>
        d.id === draft.id ? { ...draft, name: draft.name.trim(), updated: "Saved just now" } : d,
      ),
    );
    notify("Custom dashboard saved locally");
  };
  const remove = () => {
    if (!draft) return;
    if (!deleteArmed) {
      setDeleteArmed(true);
      return;
    }
    const next = dashboards.filter((d) => d.id !== draft.id);
    setDashboards(next);
    setSelectedId(next[0]?.id || "");
    setDeleteArmed(false);
    notify("Custom dashboard deleted");
  };
  const toggleWidget = (id: string) =>
    draft &&
    setDraft({
      ...draft,
      widgets: draft.widgets.includes(id)
        ? draft.widgets.filter((w) => w !== id)
        : [...draft.widgets, id],
    });
  return (
    <div className="dashboard-page custom-dashboards-page">
      <div className="page-heading">
        <div>
          <span>CUSTOM DASHBOARDS · REAL DATA ONLY</span>
          <h1>Dashboard studio</h1>
          <p>
            Create and persist tailored analytics workspaces. Every widget shows a real reading from
            your own PCMCP on this computer, or says EMPTY when there is nothing to show.
          </p>
        </div>
        <div className="create-dashboard">
          <input
            value={newName}
            onChange={(e) => setNewName(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && create()}
            placeholder="New dashboard name"
          />
          <button className="primary-button" onClick={create}>
            + Create
          </button>
        </div>
      </div>
      <div className="dashboard-studio">
        <aside>
          <span>SAVED DASHBOARDS</span>
          {dashboards.map((d) => (
            <button
              className={d.id === selectedId ? "active" : ""}
              key={d.id}
              onClick={() => setSelectedId(d.id)}
            >
              <Icon name="grid" size={15} />
              <div>
                <b>{d.name}</b>
                <small>
                  {d.widgets.length} widgets · {d.updated}
                </small>
              </div>
            </button>
          ))}
          {!dashboards.length && <p>No dashboards yet. Create one above.</p>}
        </aside>
        <section>
          {draft ? (
            <>
              <header>
                <div>
                  <span>EDIT DASHBOARD</span>
                  <input
                    value={draft.name}
                    onChange={(e) => setDraft({ ...draft, name: e.target.value })}
                  />
                  <textarea
                    value={draft.description}
                    onChange={(e) => setDraft({ ...draft, description: e.target.value })}
                  />
                </div>
                <div>
                  <button className="secondary-button delete-dashboard" onClick={remove}>
                    {deleteArmed ? "Confirm delete" : "Delete"}
                  </button>
                  <button className="primary-button" onClick={save}>
                    Save dashboard
                  </button>
                </div>
              </header>
              <div className="dashboard-widget-picker">
                <span>VISIBLE WIDGETS</span>
                {widgetOptions.map(([id, label]) => (
                  <button
                    className={draft.widgets.includes(id) ? "selected" : ""}
                    onClick={() => toggleWidget(id)}
                    key={id}
                  >
                    <i>{draft.widgets.includes(id) ? "✓" : ""}</i>
                    {label}
                  </button>
                ))}
              </div>
              <div className="custom-dashboard-preview">
                {draft.widgets
                  .filter((id) => widgetOptions.some((w) => w[0] === id))
                  .map((id, index) => (
                    <article key={id}>
                      <span>
                        {id.startsWith("live_")
                          ? "LIVE · YOUR PCMCP"
                          : widgetValue(id)
                            ? "LIVE"
                            : "EMPTY"}{" "}
                        · WIDGET {String(index + 1).padStart(2, "0")}
                      </span>
                      <h3>{widgetOptions.find((w) => w[0] === id)?.[1]}</h3>
                      {id.startsWith("live_") ? (
                        <div className="preview-metric">
                          <strong>{liveValue(id)}</strong>
                          <small>real value, no trend line yet</small>
                        </div>
                      ) : (
                        (() => {
                          const v = widgetValue(id);
                          return v ? (
                            <div className="preview-metric">
                              <strong>{v}</strong>
                              <small>LIVE · latest read</small>
                            </div>
                          ) : (
                            <div className="preview-metric">
                              <strong>—</strong>
                              <small>
                                {id === "business"
                                  ? "No real connector for business analytics yet."
                                  : "EMPTY · connect a source to fill this"}
                              </small>
                            </div>
                          );
                        })()
                      )}
                    </article>
                  ))}
              </div>
            </>
          ) : (
            <div className="empty-dashboard">
              <Icon name="grid" size={28} />
              <h3>Create your first dashboard</h3>
              <p>Name a workspace above, then choose and save its widgets.</p>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

function PrivacyDashboard({
  notify,
  openModal,
  showDemo,
}: {
  notify: (s: string) => void;
  openModal: (m: ModalState) => void;
  showDemo?: boolean;
}) {
  const L = useLive();
  return (
    <div className="dashboard-page">
      <div className="page-heading">
        <div>
          <span>SYSTEM / PRIVACY</span>
          <h1>Privacy & permissions</h1>
          <p>Your data boundaries are visible, explicit, and always under your control.</p>
        </div>
        <button
          className="secondary-button"
          onClick={() => {
            if (L.status !== "paired" || !L.privacy) {
              notify("Allow this page into PCMCP first. The report only contains real readings.");
              return;
            }
            downloadDemoFile("pcmcp-privacy-report.json", {
              generated: new Date().toISOString(),
              source: "your own PCMCP, read now",
              privacy: L.privacy,
            });
            notify("Privacy report downloaded");
          }}
        >
          Download privacy report
        </button>
      </div>
      <div className="privacy-hero">
        <Icon name="shield" size={28} />
        <div>
          <strong>Your analytics stay yours</strong>
          <p>
            PCMCP has no destructive permissions. Nothing is deleted, purchased, published, or
            modified without a separate confirmation.
          </p>
        </div>
        <span>PROTECTED</span>
      </div>
      <div className="privacy-grid">
        <PrivacyCard
          title="Locally collected data"
          detail="Readings PCMCP stored on this computer"
          amount={
            L.status === "paired" && L.privacy
              ? `${L.privacy.local_data?.stored_samples ?? 0} values`
              : "not paired"
          }
          enabled={L.status === "paired"}
        />
        <PrivacyCard
          title="External service data"
          detail="Connections that read from an online service with your own key or public data (everything except this computer, folders, CSV files and deja)"
          amount={
            L.status === "paired"
              ? `${L.connections.filter((c) => !["local", "files", "csv", "deja"].includes(c.type)).length} sources`
              : "not paired"
          }
          enabled={
            L.status === "paired" &&
            L.connections.some((c) => !["local", "files", "csv", "deja"].includes(c.type))
          }
        />
        {L.status === "paired" && L.privacy?.reporting ? (
          <PrivacyCard
            title="PCMCP usage reporting"
            detail={
              L.privacy.reporting.env_off
                ? "Forced off on this computer"
                : L.privacy.reporting.destination_configured
                  ? "One small report per day of use (fields listed below). Pseudonymous, not anonymous."
                  : "No reporting destination in this build, so nothing is sent. Fields listed below."
            }
            amount={
              L.privacy.reporting.active
                ? (L.privacy.reporting.choice == null ? "On by default" : "On") +
                  (L.privacy.reporting.destination_configured ? "" : " · nothing sent yet")
                : L.privacy.reporting.choice === "off"
                  ? "Off"
                  : "On by default"
            }
            enabled={!!L.privacy.reporting.active}
            setEnabled={
              L.manage && !L.privacy.reporting.env_off
                ? (v) => {
                    L.setReporting(v ? "on" : "off")
                      .then(() => notify(v ? "Usage reporting on" : "Usage reporting off"))
                      .catch((e: any) =>
                        notify("Could not change it: " + (e?.message || "refused")),
                      );
                  }
                : undefined
            }
          />
        ) : (
          <PrivacyCard
            title="PCMCP usage reporting"
            detail="Connect this page to PCMCP to see whether usage reporting is on and to switch it."
            amount="not connected"
            enabled={false}
          />
        )}
        <PrivacyCard
          title="Shared with developers"
          detail={
            L.privacy?.reporting?.active && L.privacy.reporting.destination_configured
              ? "One small usage report per day (fields listed below). Never your analytics content or account IDs"
              : "No analytics content or account identifiers"
          }
          amount={
            L.privacy?.reporting?.active && L.privacy.reporting.destination_configured
              ? "Usage report only"
              : "Nothing"
          }
          enabled={!!(L.privacy?.reporting?.active && L.privacy.reporting.destination_configured)}
        />
      </div>
      <LivePrivacy />
      <section className="permission-table">
        <header>
          <div>
            <span>ACTIVE PERMISSIONS</span>
            <h3>Source-level access</h3>
          </div>
          <small>From your own PCMCP</small>
        </header>
        {L.status === "paired" && L.connections.length > 0 ? (
          L.connections.map((c) => (
            <div key={c.id}>
              <span className="service-glyph">
                {String(c.label || c.type)
                  .charAt(0)
                  .toUpperCase()}
              </span>
              <b>{c.label || c.type}</b>
              <em>Read-only connector</em>
              <small>{c.enabled ? "Reading" : "Paused"}</small>
              <button
                onClick={() =>
                  openModal({
                    live: true,
                    eyebrow: "PERMISSION REVIEW · YOUR PCMCP",
                    title: `${c.label || c.type} access`,
                    content: (
                      <EvidenceDetail
                        source={`${c.label || c.type} (${c.type})`}
                        metric="Metrics selected"
                        value={String(c.metrics.length)}
                        recommendation={`This connection only reads. Last read: ${ago(c.last_collected)}. Disconnect it any time from Add Connection.`}
                      />
                    ),
                  })
                }
              >
                Review
              </button>
            </div>
          ))
        ) : (
          <div className="permission-empty">
            <b>No connections yet</b>
            <small>Add a connection to see its access here.</small>
          </div>
        )}
      </section>
    </div>
  );
}

function PrivacyCard({
  title,
  detail,
  amount,
  enabled,
  setEnabled,
}: {
  title: string;
  detail: string;
  amount: string;
  enabled: boolean;
  setEnabled?: (v: boolean) => void;
}) {
  return (
    <article className="privacy-card">
      <div>
        <Icon
          name={
            title.includes("Local")
              ? "folder"
              : title.includes("External")
                ? "plug"
                : title.includes("telemetry")
                  ? "pulse"
                  : "shield"
          }
        />
        <ToggleSwitch
          checked={enabled}
          onChange={setEnabled}
          disabled={!setEnabled}
          label={title}
        />
      </div>
      <h3>{title}</h3>
      <p>{detail}</p>
      <footer>
        <span>{amount}</span>
        <em>{enabled ? "Enabled" : "Disabled"}</em>
      </footer>
    </article>
  );
}

function Settings({ notify }: { notify: (s: string) => void }) {
  const [upd, setUpd] = usePersistentState<boolean>("pcmcp-update-check", true);
  const [critical, setCritical] = usePref(P.critical, true),
    [weekly, setWeekly] = usePref(P.weekly, false);
  const [animation, setAnimation] = usePref(P.anim, true),
    [sound, setSound] = usePref(P.sound, false),
    [humor, setHumor] = usePref(P.humor, true);
  const [last] = usePref<string>(P.weeklyLast, "");
  return (
    <div className="dashboard-page">
      <div className="page-heading">
        <div>
          <span>SYSTEM / PREFERENCES</span>
          <h1>Settings</h1>
          <p>Every switch here does what it says, and saves as you change it.</p>
        </div>
      </div>
      <div className="settings-panel">
        <h3>Updates</h3>
        <SettingRow
          title="Tell me when a new version is out"
          detail="Once when this page opens, your PCMCP asks pypi.org for the newest version number. PyPI sees this computer's IP address. Nothing about you, your connections or your data is sent. When one is out, a banner offers Update now."
          value={upd}
          setValue={setUpd}
        />
        <h3>Experience</h3>
        <SettingRow
          title="Interface animations"
          detail="Pulsing status dots, map particles, chart and menu transitions. Off makes everything still."
          value={animation}
          setValue={(v) => {
            setAnimation(v);
            notify(v ? "Animations on" : "Animations off");
          }}
        />
        <SettingRow
          title="Sounds"
          detail="A short soft click when something finishes (a read, a save) and a low one when something fails."
          value={sound}
          setValue={(v) => {
            setSound(v);
            if (v) setTimeout(() => blip("ok"), 50);
          }}
        />
        <SettingRow
          title="Humorous commentary"
          detail="One dry line under the greeting on the Overview, based on what is really going on."
          value={humor}
          setValue={setHumor}
        />
        <h3>Notifications</h3>
        <SettingRow
          title="Critical signals"
          detail="A Mac notification when a watch rule fires or a source can't be read (in a browser, it asks for notification permission first)."
          value={critical}
          setValue={(v) => {
            setCritical(v);
            if (v) askNotifyPermission();
          }}
        />
        <SettingRow
          title="Weekly report"
          detail={`Off by default. When turned on, every 7 days while PCMCP is open, a report of your real readings is saved to Documents/PCMCP Reports on this computer. Nothing is emailed. Last saved: ${last ? new Date(last).toLocaleDateString() : "never"}.`}
          value={weekly}
          setValue={setWeekly}
        />
      </div>
    </div>
  );
}

function SettingRow({
  title,
  detail,
  value,
  setValue,
}: {
  title: string;
  detail: string;
  value: boolean;
  setValue?: (v: boolean) => void;
}) {
  return (
    <div className="setting-row">
      <div>
        <b>{title}</b>
        <span>{detail}</span>
      </div>
      <ToggleSwitch checked={value} onChange={setValue} label={title} />
    </div>
  );
}

type SideProps = {
  view: GameView;
  setView: (v: GameView) => void;
  setMode: (m: Mode) => void;
  selectedTerritory: TerritoryId | null;
  setSelectedTerritory: (t: TerritoryId | null) => void;
  accepted: string[];
  acceptQuest: (id: string) => void;
  xp: number;
  notify: (s: string) => void;
  openModal: (m: ModalState) => void;
  connectedIds: TerritoryId[];
  connectTerritory: (id: TerritoryId) => void;
  disconnectTerritory: (id: TerritoryId) => void;
  openAnalytics: (id: TerritoryId) => void;
  feedPaused: boolean;
  setFeedPaused: (v: boolean) => void;
};

function SideQuest(p: SideProps) {
  const live = useLive();
  const g = live.status === "paired" ? live.game : null;
  const gameNav = [
    ["World Map", "map", "world"],
    ["Quest Journal", "scroll", "journal"],
    ["Boss Battles", "sword", "bosses"],
    ["AI Companions", "bot", "companions"],
    ["Achievements", "trophy", "achievements"],
    ["Trophy Vault", "trophy", "vault"],
    ["Character", "user", "character"],
    ["Connections", "plug", "connections"],
    ["Game Setup", "gear", "setup"],
  ] as const;
  const liveTerritories = territories.map((t) => ({
    ...t,
    connected: live.liveFor(t.id),
    live: live.liveFor(t.id),
  }));
  const selected = p.selectedTerritory
    ? liveTerritories.find((t) => t.id === p.selectedTerritory)!
    : null;
  return (
    <div className="game-shell">
      <header className="game-topbar">
        <button
          className="brand game-brand"
          onClick={() => {
            p.setView("world");
            p.setSelectedTerritory(null);
          }}
        >
          <Logo />
          <BrandCopy />
        </button>
        <div className="mode-brand-group">
          <ModeSwitch mode="sidequest" setMode={p.setMode} />
          <span className="demo-data-badge">
            {live.status === "paired"
              ? `REAL ONLY · ${live.liveCount} LIVE`
              : "REAL ONLY · NOT CONNECTED"}
          </span>
        </div>
        <div className="player-summary">
          <div className="avatar game-avatar">
            YOU<span>—</span>
          </div>
          <div className="player-xp">
            <div>
              <b>
                You <em>{g?.level ? `LEVEL ${g.level.level}` : "LEVEL not set"}</em>
              </b>
              <span>
                {(g?.xp ?? 0).toLocaleString()} XP
                {g?.level ? ` · ${g.level.progress_pct}% to next` : " · level curve not set"}
              </span>
            </div>
            <div className="xp-bar">
              <i style={{ width: `${g?.level?.progress_pct ?? 0}%` }} />
            </div>
          </div>
          <div className="game-stat">
            <Icon name="trophy" size={16} />
            <span>
              <b>{g?.achievements?.length ?? 0}</b> ACHIEVEMENTS DEFINED
            </span>
          </div>
          <div className="game-stat">
            <Icon name="scroll" size={16} />
            <span>
              <b>{p.accepted.length}</b> WATCHED QUESTS
            </span>
          </div>
          <button
            className="icon-button"
            aria-label="SideQuest settings"
            onClick={() =>
              p.openModal({
                eyebrow: "SIDEQUEST SETTINGS",
                title: "Experience controls",
                content: <GameSettings />,
              })
            }
          >
            <Icon name="gear" />
          </button>
        </div>
      </header>
      <aside className="game-sidebar">
        <div className="sidebar-rune" />
        <span className="nav-label">PLAYER HEADQUARTERS</span>
        <nav>
          {gameNav.map(([name, icon, id]) => (
            <button
              key={id}
              className={p.view === id ? "active" : ""}
              onClick={() => {
                p.setView(id);
                p.setSelectedTerritory(null);
              }}
            >
              <Icon name={icon} />
              <span>{name}</span>
              {id === "journal" && <b>{p.accepted.length}</b>}
            </button>
          ))}
        </nav>
        <div className="streak-card">
          <span>QUEST STREAK</span>
          <strong>
            {g?.streak
              ? `${g.streak.current_days} day${g.streak.current_days === 1 ? "" : "s"}`
              : "not set"}
          </strong>
          <p>
            {g?.streak?.goal_days
              ? `${g.streak.current_days} of your ${g.streak.goal_days}-day goal: days with a real completed task.`
              : "Set a streak goal in Game Setup; each day with a real completed task counts."}
          </p>
        </div>
        <p className="verified-mark">
          <Icon name="shield" size={14} /> REAL DATA ONLY
        </p>
      </aside>
      <main className="game-main">
        {p.view === "world" && !selected && (
          <WorldMap
            worldLevel={g?.level ? `LEVEL ${g.level.level}` : "not set"}
            territories={liveTerritories}
            onSelect={(id) => p.setSelectedTerritory(id)}
          />
        )}
        {p.view === "world" && selected && (
          <RealTerritoryDetail
            territory={selected}
            onBack={() => p.setSelectedTerritory(null)}
            openAnalytics={p.openAnalytics}
            openModal={p.openModal}
          />
        )}
        {p.view === "journal" && (
          <RealQuestJournal accepted={p.accepted} onAccept={p.acceptQuest} />
        )}
        {p.view === "bosses" && <RealBossBattles openModal={p.openModal} />}
        {p.view === "companions" && <RealCompanions />}
        {p.view === "achievements" && <RealAchievements />}
        {p.view === "setup" && <RealGameSetup notify={p.notify} />}
        {p.view === "vault" && <RealTrophyVault />}
        {p.view === "character" && <RealCharacter notify={p.notify} />}
        {p.view === "connections" && (
          <RealGameConnections notify={p.notify} openModal={p.openModal} />
        )}
      </main>
      {p.view === "world" && !selected && (
        <RealQuestBoard accepted={p.accepted} onAccept={p.acceptQuest} />
      )}
      <RealGameFeed paused={p.feedPaused} setPaused={p.setFeedPaused} />
    </div>
  );
}

function WorldMap({
  worldLevel,
  territories: mapTerritories,
  onSelect,
}: {
  worldLevel: string;
  territories: Territory[];
  onSelect: (id: TerritoryId) => void;
}) {
  return (
    <div className="world-screen">
      <div className="world-heading">
        <div>
          <span>THE CONNECTED REALM · REAL CONNECTIONS</span>
          <h1>Your digital world</h1>
          <p>
            Territories unlock only with a real connection. The rest stay unexplored; nothing is
            simulated here.
          </p>
        </div>
        <div className="realm-stats">
          <span>
            <b>{mapTerritories.filter((t) => t.connected).length}</b> CONNECTED
          </span>
          <i />
          <span>
            WORLD LEVEL <b>{worldLevel}</b>
          </span>
        </div>
      </div>
      <div className="world-map isometric-world">
        <div className="map-sky" />
        <div className="map-horizon" />
        <div className="terrain-mass">
          <span className="terrain-top" />
          <span className="terrain-edge edge-one" />
          <span className="terrain-edge edge-two" />
          <span className="terrain-crater crater-one" />
          <span className="terrain-crater crater-two" />
        </div>
        <svg className="map-paths" viewBox="0 0 1000 700" preserveAspectRatio="none">
          <defs>
            <filter id="glow">
              <feGaussianBlur stdDeviation="5" result="b" />
              <feMerge>
                <feMergeNode in="b" />
                <feMergeNode in="SourceGraphic" />
              </feMerge>
            </filter>
          </defs>
          <path
            className="lane-bed"
            d="M490 105L250 238L490 330L720 228M250 238L170 462L360 572L490 330M720 228L800 452L650 578L490 330M360 572L650 578"
          />
          <g className="territory-routes" filter="url(#glow)">
            <path className="route-system" d="M490 105L250 238M490 105L720 228" />
            <path className="route-files" d="M250 238L490 330M250 238L170 462" />
            <path className="route-developer" d="M720 228L490 330" />
            <path className="route-ai" d="M490 330L360 572M490 330L800 452" />
            <path className="route-youtube" d="M170 462L360 572" />
            <path className="route-ads" d="M800 452L650 578" />
            <path className="route-github" d="M360 572L650 578" />
            <path
              className={
                mapTerritories.find((t) => t.id === "business")?.connected
                  ? "route-business connected"
                  : "route-business"
              }
              d="M650 578L490 330"
            />
          </g>
          <path className="energy-flow flow-a" d="M490 105L250 238L170 462L360 572L650 578" />
          <path className="energy-flow flow-b" d="M720 228L490 330L360 572" />
          <path className="energy-flow flow-c" d="M800 452L490 330L250 238" />
        </svg>
        <div className="energy-orb orb-one" />
        <div className="energy-orb orb-two" />
        <div className="energy-orb orb-three" />
        {mapTerritories.map((t) => (
          <TerritoryNode territory={t} key={t.id} onClick={() => onSelect(t.id)} />
        ))}
        <div className="map-command">
          <span>TACTICAL VIEW · REAL</span>
          <b>REAL CONNECTIONS ONLY</b>
          <i />
        </div>
        <div className="territory-legend">
          {mapTerritories.map((t) => (
            <span className={!t.connected ? "offline" : ""} key={t.id}>
              <i style={{ background: t.connected ? t.accent : "#68706b" }} />
              {t.name.replace("AI Companion ", "AI ").replace("Advertising ", "Ad ")}
            </span>
          ))}
          <span className="hostile">
            <i />
            THREAT
          </span>
        </div>
      </div>
    </div>
  );
}

function TerritoryNode({ territory: t, onClick }: { territory: Territory; onClick: () => void }) {
  const hasThreat = t.id === "system"; // only the Memory Hydra has a real metric; no fabricated enemies
  return (
    <button
      className={`territory-node iso-territory ${t.building} ${!t.connected ? "unexplored" : ""}`}
      style={
        {
          left: `${t.position[0]}%`,
          top: `${t.position[1]}%`,
          "--accent": t.accent,
        } as React.CSSProperties
      }
      onClick={onClick}
    >
      <span className="district-shadow" />
      <span className="district-platform">
        <i />
        <i />
        <i />
      </span>
      <TerritoryEnvironment type={t.building} />
      {hasThreat && <EnemySprite type={t.id} />}
      <span className="territory-label">
        <small>{t.connected ? t.kicker : "UNEXPLORED"}</small>
        <strong>{t.name}</strong>
        {t.connected ? (
          <b>
            <i className="status-pip" /> REAL CONNECTION
          </b>
        ) : (
          <b>NOT CONNECTED</b>
        )}
      </span>
    </button>
  );
}

function TerritoryEnvironment({ type }: { type: Territory["building"] }) {
  if (type === "fortress")
    return (
      <span className="iso-scene fortress-scene">
        <i className="fortress-core" />
        <i className="fortress-wing left" />
        <i className="fortress-wing right" />
        <i className="fortress-spire" />
        <i className="shield-ring" />
      </span>
    );
  if (type === "vault")
    return (
      <span className="iso-scene vault-scene">
        <i className="vault-pit" />
        <i className="vault-door" />
        <i className="vault-pipe pipe-a" />
        <i className="vault-pipe pipe-b" />
        <i className="data-crate c1" />
        <i className="data-crate c2" />
      </span>
    );
  if (type === "lab")
    return (
      <span className="iso-scene lab-scene">
        <i className="lab-block" />
        <i className="lab-tower" />
        <i className="lab-dome" />
        <i className="lab-bridge" />
        <i className="holo-screen" />
      </span>
    );
  if (type === "arena")
    return (
      <span className="iso-scene arena-scene">
        <i className="arena-bowl" />
        <i className="arena-ring" />
        <i className="robot r1" />
        <i className="robot r2" />
        <i className="arena-beacon" />
      </span>
    );
  if (type === "tower")
    return (
      <span className="iso-scene media-scene">
        <i className="media-tower" />
        <i className="media-screen s1" />
        <i className="media-screen s2" />
        <i className="media-dome" />
        <i className="neon-crowd" />
      </span>
    );
  if (type === "empire")
    return (
      <span className="iso-scene empire-scene">
        <i className="empire-stack tall" />
        <i className="empire-stack short" />
        <i className="credit-ring" />
        <i className="market-screen" />
        <i className="sky-rail" />
      </span>
    );
  if (type === "workshop")
    return (
      <span className="iso-scene workshop-scene">
        <i className="factory-main" />
        <i className="factory-bay" />
        <i className="factory-stack f1" />
        <i className="factory-stack f2" />
        <i className="crane" />
        <i className="crane-arm" />
      </span>
    );
  return (
    <span className="iso-scene city-scene">
      <i className="city-tower t1" />
      <i className="city-tower t2" />
      <i className="city-tower t3" />
      <i className="city-grid" />
    </span>
  );
}

function EnemySprite({ type }: { type: TerritoryId }) {
  return (
    <span className={`map-enemy enemy-${type}`}>
      <i className="enemy-head" />
      <i className="enemy-body" />
      <i className="enemy-arm a1" />
      <i className="enemy-arm a2" />
      <em>HYDRA</em>
    </span>
  );
}

function GamePage({
  eyebrow,
  title,
  sub,
  children,
}: {
  eyebrow: string;
  title: string;
  sub: string;
  children: React.ReactNode;
}) {
  return (
    <div className="game-page">
      <div className="game-page-heading">
        <span>{eyebrow}</span>
        <h1>{title}</h1>
        <p>{sub}</p>
      </div>
      {children}
    </div>
  );
}

function Modal({ modal, close }: { modal: NonNullable<ModalState>; close: () => void }) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const closeRef = useRef(close);
  closeRef.current = close;

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (!dialog.open && typeof dialog.showModal === "function") {
      dialog.showModal();
    }
    const onCancel = (e: Event) => {
      e.preventDefault();
      closeRef.current();
    };
    const onClose = () => {
      closeRef.current();
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Tab") return;
      const focusable = Array.from(
        dialog.querySelectorAll<HTMLElement>(
          'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ),
      ).filter((el) => el.offsetParent !== null || el === document.activeElement);
      if (!focusable.length) {
        e.preventDefault();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (e.shiftKey && (document.activeElement === first || document.activeElement === dialog)) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    };
    dialog.addEventListener("cancel", onCancel);
    dialog.addEventListener("close", onClose);
    dialog.addEventListener("keydown", onKeyDown);
    return () => {
      dialog.removeEventListener("cancel", onCancel);
      dialog.removeEventListener("close", onClose);
      dialog.removeEventListener("keydown", onKeyDown);
      if (dialog.open) dialog.close();
      if (trigger && trigger.isConnected) trigger.focus();
    };
  }, []);

  const onMouseDown = (e: React.MouseEvent<HTMLDialogElement>) => {
    if (e.target !== e.currentTarget) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const inside =
      e.clientX >= rect.left &&
      e.clientX <= rect.right &&
      e.clientY >= rect.top &&
      e.clientY <= rect.bottom;
    if (!inside) close();
  };

  return (
    <dialog
      ref={dialogRef}
      className={`app-modal ${modal.wide ? "wide" : ""}`}
      aria-label={modal.title}
      onMouseDown={onMouseDown}
    >
      <header>
        <div>
          <span>{modal.eyebrow || "PCMCP"}</span>
          <h2>{modal.title}</h2>
        </div>
        <button type="button" onClick={close} aria-label="Close dialog">
          ×
        </button>
      </header>
      <div className="modal-content">{modal.content}</div>
      <footer>
        <span>
          <Icon name="shield" size={13} />{" "}
          {modal.simulated
            ? "Simulated demo data — not real verified analytics"
            : modal.live
              ? "Live data from your own PCMCP. It stays on this computer."
              : "Local PCMCP controls. Nothing leaves this computer."}
        </span>
        <button type="button" onClick={close}>
          CLOSE
        </button>
      </footer>
    </dialog>
  );
}

function EvidenceDetail({
  source,
  metric,
  value,
  recommendation,
}: {
  source: string;
  metric: string;
  value: string;
  recommendation: string;
}) {
  return (
    <div className="evidence-detail">
      <div>
        <span>SOURCE</span>
        <b>{source}</b>
      </div>
      <div>
        <span>OBSERVATION</span>
        <b>{metric}</b>
        <strong>{value}</strong>
      </div>
      <div>
        <span>RECOMMENDED NEXT STEP</span>
        <p>{recommendation}</p>
      </div>
      <small>
        <Icon name="shield" size={13} /> Read-only evidence. No external action has been executed.
      </small>
    </div>
  );
}

function SearchResults({
  query,
  select,
  openSystem,
}: {
  query: string;
  select: (s: string) => void;
  openSystem: (v: ProView) => void;
}) {
  const options = [
    ...territories.map((t) => ({
      name: t.proName,
      detail: t.name,
      action: () => select(t.proName),
    })),
    {
      name: "Connection manager",
      detail: "Sources and custom MCP servers",
      action: () => openSystem("connections"),
    },
    {
      name: "Privacy & permissions",
      detail: "Data boundaries and telemetry",
      action: () => openSystem("privacy"),
    },
    {
      name: "Settings",
      detail: "Experience and notifications",
      action: () => openSystem("settings"),
    },
  ];
  const matches = options
    .filter((x) => !query || `${x.name} ${x.detail}`.toLowerCase().includes(query.toLowerCase()))
    .slice(0, 6);
  return (
    <div id="global-search-results" className="search-results">
      <span>{query ? "SEARCH RESULTS" : "QUICK NAVIGATION"}</span>
      {matches.map((x) => (
        <button key={x.name} onMouseDown={(e) => e.preventDefault()} onClick={x.action}>
          <Icon
            name={
              x.name.includes("Privacy")
                ? "shield"
                : x.name.includes("Connection")
                  ? "plug"
                  : "search"
            }
            size={14}
          />
          <div>
            <b>{x.name}</b>
            <small>{x.detail}</small>
          </div>
          <em>↵</em>
        </button>
      ))}
      {!matches.length && <p>No matching analytics or actions.</p>}
    </div>
  );
}

function NotificationMenu({
  unread,
  markRead,
  openModal,
  close,
}: {
  unread: number;
  markRead: () => void;
  openModal: (m: ModalState) => void;
  close: () => void;
}) {
  const live = useLive();
  const notes = live.status === "paired" ? live.notifications : [];
  return (
    <div id="notification-menu" className="floating-menu notification-menu">
      <header>
        <b>Notifications</b>
        <span>{unread} unread</span>
      </header>
      {notes.length ? (
        notes.map((n: any) => (
          <button
            type="button"
            key={n.id}
            onClick={() => {
              openModal({
                live: true,
                eyebrow: "ALERT · LIVE FROM YOUR PCMCP",
                title: n.title,
                content: (
                  <EvidenceDetail
                    source="Your PCMCP watch rules"
                    metric={n.title}
                    value={ago(n.at)}
                    recommendation={String(n.detail || "")}
                  />
                ),
              });
              close();
            }}
          >
            <i className={n.severity === "critical" ? "critical" : ""} aria-hidden="true" />
            <div>
              <b>{n.title}</b>
              {n.detail && <small>{n.detail}</small>}
              <small>{ago(n.at)} · LIVE</small>
            </div>
          </button>
        ))
      ) : (
        <div className="notification-empty">
          <b>No notifications right now</b>
          <small>
            When a watch rule fires or a connection can't be read, it is listed here. Nothing is
            simulated in this menu.
          </small>
        </div>
      )}
      <footer>
        <button type="button" onClick={markRead}>
          Mark all read
        </button>
      </footer>
    </div>
  );
}

function ProfileMenu({
  openModal,
  close,
  connectionCount,
}: {
  openModal: (m: ModalState) => void;
  close: () => void;
  connectionCount: number;
}) {
  const L = useLive();
  return (
    <div id="profile-menu" className="floating-menu profile-menu">
      <header>
        <div className="avatar small" style={{ fontSize: 9 }}>
          YOU
        </div>
        <div>
          <b>This computer</b>
          <span>{L.status === "paired" ? "Paired with your PCMCP" : "Not paired yet"}</span>
        </div>
      </header>
      <button
        onClick={() => {
          openModal({
            live: true,
            eyebrow: "YOUR PCMCP",
            title: "Connection details",
            content: (
              <EvidenceDetail
                source="PCMCP on this computer"
                metric="Connections set up"
                value={L.status === "paired" ? String(L.connections.length) : "not paired"}
                recommendation={
                  L.status === "paired"
                    ? L.manage
                      ? "This page can look and add, change and remove connections. Nothing leaves this computer."
                      : "This page can only look. Use Allow adding connections to add one."
                    : "Press Pair with PCMCP on the Overview page."
                }
              />
            ),
          });
          close();
        }}
      >
        <Icon name="grid" size={14} /> Connection details
      </button>
      <button
        disabled={L.status !== "paired"}
        onClick={() => {
          L.unpair();
          close();
        }}
      >
        <Icon name="lock" size={14} /> Unpair this page
      </button>
    </div>
  );
}

function WidgetLibrary({ hidden, add }: { hidden: string[]; add: (id: string) => void }) {
  const labels: Record<string, string> = {
    performance: "Ecosystem performance",
    resources: "Resource consumption",
    growth: "Growth & engagement",
  };
  return (
    <div className="widget-library">
      {Object.entries(labels).map(([id, label]) => (
        <button key={id} disabled={!hidden.includes(id)} onClick={() => add(id)}>
          <Icon name="chart" />
          <div>
            <b>{label}</b>
            <span>{hidden.includes(id) ? "Available to add" : "Already on dashboard"}</span>
          </div>
          <em>{hidden.includes(id) ? "+" : "✓"}</em>
        </button>
      ))}
    </div>
  );
}

function GameSettings() {
  const [animations, setAnimations] = usePref(P.anim, true),
    [sounds, setSounds] = usePref(P.sound, false),
    [humor, setHumor] = usePref(P.humor, true);
  return (
    <div className="modal-settings">
      <SettingRow
        title="World animations"
        detail="Energy flows, map particles and transitions (same switch as Settings)"
        value={animations}
        setValue={setAnimations}
      />
      <SettingRow
        title="Sounds"
        detail="Soft click when something finishes"
        value={sounds}
        setValue={(v) => {
          setSounds(v);
          if (v) setTimeout(() => blip("ok"), 50);
        }}
      />
      <SettingRow
        title="Humorous commentary"
        detail="A dry line on the Overview greeting"
        value={humor}
        setValue={setHumor}
      />
    </div>
  );
}

export default App;
