// SideQuest game layer bound ONLY to real PCMCP data plus a local game config the owner sets herself.
// The server (analytics/game.py) computes XP, levels, boss health, achievements and streaks from real
// samples and that config; nothing here invents a number. Anything she has not set shows "not set";
// anything no metric measures shows "not measured" - never a fake measured zero.
import React, { useState } from "react";
import { useLive, LiveStatusBar, ago } from "./live";

export const STORAGE_GOBLIN_XP = 250; // her own example quest; the only preset number anywhere

function usePersistentStateLocal<T>(key: string, initial: T): [T, (v: T) => void] {
  const [v, setV] = useState<T>(() => {
    try {
      const s = localStorage.getItem(key);
      return s ? JSON.parse(s) : initial;
    } catch {
      return initial;
    }
  });
  return [
    v,
    (n: T) => {
      setV(n);
      try {
        localStorage.setItem(key, JSON.stringify(n));
      } catch {}
    },
  ];
}

function questObjective(q: any): string {
  const cmp = String(q.comparison);
  if (cmp === "changed") return "Alert when a watched item changes";
  if (cmp === "added") return "Alert when an item is added";
  if (cmp === "removed") return "Alert when an item is removed";
  if (cmp === "pct_change_gte")
    return `Alert when ${q.field || "value"} moves by ${q.threshold}% or more`;
  return `Alert when ${q.field || "value"} is ${cmp} ${q.threshold}`;
}

export function useRealGame() {
  const live = useLive();
  const paired = live.status === "paired";
  const g = paired ? live.game : null;
  const latest = paired ? live.latest : [];
  const find = (metric: string) => {
    const r = latest.filter((s: any) => s.metric === metric);
    return r.length ? r[r.length - 1] : null;
  };
  const saveConfig = async (cfg: any) => {
    const next = await live.client.saveGameConfig(cfg);
    live.setGame(next);
    return next;
  };
  return {
    live,
    paired,
    g,
    latest,
    find,
    saveConfig,
    notifications: paired ? live.notifications : [],
  };
}

const QUEST_STATUS: Record<string, string> = {
  completed: "Completed: the alert fired, then cleared on a fresh reading.",
  "alerting now": "Alerting now. It completes when this clears on a fresh reading.",
  "watching (no alert seen yet)":
    "Watching. It completes only after this alert fires and then clears.",
  "needs two readings": "Needs two readings before a change can be measured.",
  "stale reading": "Last reading is too old to count (over 24 hours).",
  "rule paused": "Rule is paused: nothing is being watched.",
  "no reading yet": "No matching reading yet.",
  "cannot read this field from metric readings":
    "This rule reads a field that metric readings do not carry.",
  "event rule": "Event rule: it fires, it has no progress measure.",
};

export function QuestCard({
  q,
  accepted,
  onAccept,
}: {
  q: any;
  accepted: boolean;
  onAccept: (id: string) => void;
}) {
  const streams: any[] = Array.isArray(q.streams) ? q.streams : [];
  const sortedStreams =
    streams.length > 1
      ? [...streams].sort((a, b) => Number(!!b.alerting) - Number(!!a.alerting))
      : streams;
  const maxVisibleStreams = 3;
  const visibleStreams = sortedStreams.slice(0, maxVisibleStreams);
  const hiddenStreamCount = Math.max(0, (q.stream_count ?? streams.length) - visibleStreams.length);
  return (
    <article className="quest-card" key={q.id}>
      <div className="quest-main">
        <div className="quest-meta">
          <span>REAL{q.completed ? " · COMPLETED" : ""}</span>
          <small>{q.source === "*" ? "All connections" : "One connection"}</small>
        </div>
        <h3>Watch: {q.id}</h3>
        <div className="quest-objective">
          <span>REAL OBJECTIVE</span>
          <b>{questObjective(q)}</b>
        </div>
        {(q.stream_count ?? 1) <= 1 ? (
          <div className="qc-reading">
            <span>CURRENT READING</span>
            <b>{q.current == null ? "unavailable" : `${q.current} ${q.unit || ""}`}</b>
            {q.observed_at && <small>read {ago(q.observed_at)}</small>}
          </div>
        ) : (
          <div className="qc-reading qc-reading-multi">
            <span>{q.stream_count} STREAMS</span>
            <ul className="qc-stream-list">
              {visibleStreams.map((s: any, idx: number) => (
                <li
                  key={`${s.connection}-${s.entity}-${idx}`}
                  title={`${s.connection} / ${s.entity}: ${s.current == null ? "unavailable" : s.current}${s.alerting ? " (alerting)" : ""}`}
                >
                  <b>
                    {s.connection} / {s.entity}:
                  </b>{" "}
                  {s.current == null ? "unavailable" : s.current}
                  {s.alerting ? " (alerting)" : ""}
                </li>
              ))}
            </ul>
            {hiddenStreamCount > 0 && (
              <small className="qc-stream-more">
                +{hiddenStreamCount} more stream{hiddenStreamCount === 1 ? "" : "s"}
              </small>
            )}
          </div>
        )}
        <div className="qc-status">{QUEST_STATUS[q.status] || q.status}</div>
      </div>
      <footer>
        <span>XP reward: {q.reward_xp == null ? "not set" : q.reward_xp}</span>
        <button disabled={accepted || q.completed} onClick={() => onAccept(q.id)}>
          {q.completed ? "DONE" : accepted ? "WATCHING" : "ACCEPT QUEST"}
        </button>
      </footer>
    </article>
  );
}

export function RealQuestBoard({
  accepted,
  onAccept,
}: {
  accepted: string[];
  onAccept: (id: string) => void;
}) {
  const { g } = useRealGame();
  const quests = g?.quests || [];
  return (
    <aside className="quest-board">
      <header>
        <div>
          <small>MISSIONS FROM REAL ANALYTICS</small>
          <h2>Quest Board</h2>
        </div>
        <span>{quests.filter((q: any) => !q.completed).length} AVAILABLE</span>
      </header>
      <div className="quest-list">
        {quests.length ? (
          quests.map((q: any) => (
            <QuestCard key={q.id} q={q} accepted={accepted.includes(q.id)} onAccept={onAccept} />
          ))
        ) : (
          <p style={{ padding: "12px 14px" }}>
            No real quests right now. A quest is one of your own watch rules: add one in
            Professional mode and it appears here. Your Storage Goblin example ({STORAGE_GOBLIN_XP}{" "}
            XP) stays locked until a duplicate-file measurement exists. A quest only completes after
            its alert really fires and then clears.
          </p>
        )}
      </div>
      <p className="quest-safety">
        Quests come from real data only. They never run actions, and XP is awarded only for real,
        recorded completions using the rewards you set.
      </p>
    </aside>
  );
}

export function RealQuestJournal({
  accepted,
  onAccept,
}: {
  accepted: string[];
  onAccept: (id: string) => void;
}) {
  const { g } = useRealGame();
  const quests = g?.quests || [];
  return (
    <GamePage
      eyebrow="QUEST JOURNAL · REAL DATA"
      title="Missions with meaning"
      sub="Every quest here is one of your own watch rules. Completing one means the alert condition cleared, recorded against real readings."
    >
      <div className="quest-list">
        {quests.length ? (
          quests.map((q: any) => (
            <QuestCard key={q.id} q={q} accepted={accepted.includes(q.id)} onAccept={onAccept} />
          ))
        ) : (
          <p>No real quests yet. Add a watch rule in Professional mode and it appears here.</p>
        )}
      </div>
    </GamePage>
  );
}

export const BOSS_LIST = [
  { name: "Memory Hydra", problem: "Excessive memory consumption", territory: "system" },
  { name: "Duplicate Goblin", problem: "Duplicate files", territory: "files" },
  { name: "Build Destroyer", problem: "Repeated build failures", territory: "developer" },
  { name: "Budget Vampire", problem: "Inefficient advertising spend", territory: "ads" },
  { name: "Engagement Ghost", problem: "Declining audience engagement", territory: "youtube" },
  { name: "Agent Gremlin", problem: "Repeated AI agent failures", territory: "ai" },
];
const dirWord = (d: string) => (d === "min" ? "at or above" : "at or below");

export function RealBossBattles({ openModal }: { openModal: (m: any) => void }) {
  const { g, live, paired } = useRealGame();
  const bosses: any[] = paired && g?.bosses?.length ? g.bosses : BOSS_LIST;
  return (
    <GamePage
      eyebrow="BOSS BATTLES · REAL DATA"
      title="Face the anomalies"
      sub="A boss is a problem you define: set its source and target in Game Setup and its health falls only as that real metric approaches the target."
    >
      {!paired && (
        <p>
          Not paired with a real PCMCP: all six bosses are locked. Pair and connect a source, then
          set a target in Game Setup.
        </p>
      )}
      <div className="boss-grid">
        {bosses.map((b: any) => {
          const hasTarget = !!b.target;
          const liveTerritory = paired && live.liveFor(b.territory);
          const showHealth = hasTarget && b.health_pct != null;
          return (
            <article
              className={`boss-card boss-${b.territory}${paired ? "" : " boss-card-locked"}`}
              key={b.name}
            >
              <div className="boss-art">
                <BossVisual type={b.territory} />
              </div>
              <div>
                <small>
                  {b.problem} ·{" "}
                  {!paired
                    ? "LOCKED"
                    : hasTarget
                      ? "TARGET SET"
                      : liveTerritory
                        ? "AWAITING YOUR TARGET"
                        : "NO REAL SOURCE"}
                </small>
                <h3>{b.name}</h3>
                <div className={`boss-health${showHealth ? "" : " boss-health-unavailable"}`}>
                  <span>HEALTH{showHealth ? "" : " · unavailable"}</span>
                  <div>
                    <i style={{ width: `${showHealth ? b.health_pct : 0}%` }} />
                  </div>
                  <b>{showHealth ? `${b.health_pct}%` : "—"}</b>
                </div>
                <p>
                  {!paired
                    ? "Locked until you pair with PCMCP and set this boss target."
                    : b.defeated
                      ? "Defeated: the real metric moved from where it started to your target. Recorded."
                      : hasTarget
                        ? b.status === "already at target when set: nothing to battle"
                          ? `Already at your target when you set it (${b.baseline}). There is nothing to battle until it slips.`
                          : b.current == null
                            ? "Target set, waiting for a fresh real reading."
                            : `Current real reading: ${b.current}. Health falls only with verified progress toward ${b.target.target} (${dirWord(b.target.direction)}).`
                        : liveTerritory
                          ? `No target set. This boss is a metric awaiting an anomaly rule you set, not a confirmed problem.`
                          : "Not active: no real connection for this territory, so no boss is spawned."}
                </p>
                <button
                  onClick={() =>
                    openModal({
                      live: true,
                      eyebrow: "BOSS · REAL DATA",
                      title: b.name,
                      content: (
                        <div>
                          <p>{b.problem}.</p>
                          <p>
                            {hasTarget
                              ? `Source: ${b.target.connection} / ${b.target.metric}. Target: ${dirWord(b.target.direction)} ${b.target.target}. Current real reading: ${b.current ?? "none yet"}.`
                              : "No target set yet. Open Game Setup to choose the source, metric and target."}
                          </p>
                          <p>
                            Battles never change anything; health only falls through verified real
                            progress.
                          </p>
                        </div>
                      ),
                    })
                  }
                >
                  INSPECT
                </button>
              </div>
            </article>
          );
        })}
      </div>
    </GamePage>
  );
}

function BossVisual({ type }: { type: string }) {
  if (type === "system")
    return (
      <div className="boss-visual hydra">
        <i className="neck n1" />
        <i className="neck n2" />
        <i className="neck n3" />
        <i className="head h1" />
        <i className="head h2" />
        <i className="head h3" />
        <i className="hydra-core" />
      </div>
    );
  if (type === "files")
    return (
      <div className="boss-visual goblin">
        <i className="ear left" />
        <i className="ear right" />
        <i className="goblin-head" />
        <i className="goblin-eye e1" />
        <i className="goblin-eye e2" />
        <i className="fang f1" />
        <i className="fang f2" />
        <i className="data-disc" />
      </div>
    );
  if (type === "developer")
    return (
      <div className="boss-visual destroyer">
        <i className="destroyer-body" />
        <i className="destroyer-head" />
        <i className="destroyer-eye e1" />
        <i className="hammer-handle" />
        <i className="hammer-head" />
        <i className="broken-code">×</i>
      </div>
    );
  if (type === "ads")
    return (
      <div className="boss-visual vampire">
        <i className="wing left" />
        <i className="wing right" />
        <i className="vampire-body" />
        <i className="vampire-head" />
        <i className="vampire-eye e1" />
        <i className="vampire-eye e2" />
        <i className="coin" />
      </div>
    );
  if (type === "youtube")
    return (
      <div className="boss-visual ghost">
        <i className="ghost-body" />
        <i className="ghost-eye e1" />
        <i className="ghost-eye e2" />
        <i className="signal s1" />
        <i className="signal s2" />
        <i className="signal s3" />
      </div>
    );
  return (
    <div className="boss-visual gremlin">
      <i className="gremlin-ear left" />
      <i className="gremlin-ear right" />
      <i className="gremlin-head" />
      <i className="gremlin-eye e1" />
      <i className="gremlin-eye e2" />
      <i className="gremlin-body" />
      <i className="loose-bolt b1" />
      <i className="loose-bolt b2" />
    </div>
  );
}

export function RealGameFeed({
  paused,
  setPaused,
}: {
  paused: boolean;
  setPaused: (v: boolean) => void;
}) {
  const { notifications } = useRealGame();
  const events = notifications.slice(0, 8);
  return (
    <div className={`game-feed ${paused ? "paused" : ""}`}>
      <span className="feed-label">REALM FEED · REAL</span>
      <div className="feed-track">
        {events.length ? (
          events.map((n: any, i: number) => (
            <span key={i}>
              <b>{n.title}:</b> {n.detail} <small>{ago(n.at)}</small>
            </span>
          ))
        ) : (
          <span>
            No real events yet. Watch-rule firings and real connection problems appear here, nothing
            else.
          </span>
        )}
      </div>
      <button onClick={() => setPaused(!paused)}>{paused ? "RESUME" : "PAUSE"}</button>
    </div>
  );
}

export function RealGameConnections({
  notify,
  openModal,
}: {
  notify: (s: string) => void;
  openModal: (m: any) => void;
}) {
  const { paired } = useRealGame();
  return (
    <GamePage
      eyebrow="REALM CONNECTIONS · REAL DATA"
      title="Expand the world"
      sub="Territories unlock only through real PCMCP connections, managed in Professional mode. There are no demo links."
    >
      <LiveStatusBar openModal={openModal} notify={notify} />
      {!paired && (
        <p>
          Not paired with a real PCMCP yet: every territory stays unexplored until you pair and
          connect real sources.
        </p>
      )}
    </GamePage>
  );
}

export function RealCompanions() {
  const { live, paired } = useRealGame();
  const aiLive = paired && live.liveFor("ai");
  return (
    <GamePage
      eyebrow="AI COMPANION ARENA · REAL DATA"
      title="Train your intelligence party"
      sub="Your mapping: AI agent reliability becomes companion rankings. It needs a real AI-performance source, and none is connected."
    >
      <div className="arena-stage">
        <article className="companion c0">
          <div className="robot robot-axiom">
            <span className="antenna" />
            <span className="head">
              <i />
              <i />
            </span>
            <span className="torso" />
            <span className="arm left" />
            <span className="arm right" />
          </div>
          <h3>No companion</h3>
          <p>
            {aiLive
              ? "An AI connection is live, but it exposes no agent-performance metrics yet."
              : "No AI-performance source is connected."}{" "}
            Rankings appear only from real, verified agent results, never fabricated.
          </p>
        </article>
      </div>
    </GamePage>
  );
}

export function RealAchievements() {
  const { g } = useRealGame();
  const list = g?.achievements || [];
  const done = list.filter((a: any) => a.achieved).length;
  return (
    <GamePage
      eyebrow="ACHIEVEMENTS · REAL DATA"
      title="Verified legends"
      sub="Achievements are thresholds you set against real metrics, in Game Setup. The Storage Goblin is your example quest, not an achievement."
    >
      <div className="achievement-summary">
        <div>
          <strong>{g?.xp ?? 0}</strong>
          <span>REAL XP EARNED</span>
        </div>
        <div>
          <strong>{list.length}</strong>
          <span>ACHIEVEMENTS YOU SET</span>
        </div>
        <div>
          <strong>{done}</strong>
          <span>ACHIEVED</span>
        </div>
        <div>
          <strong>{g?.streak?.current_days ?? 0}</strong>
          <span>
            DAY STREAK{g?.streak?.goal_days ? ` / ${g.streak.goal_days}` : " (goal not set)"}
          </span>
        </div>
      </div>
      <div className="achievement-grid">
        <article className="achievement-card">
          <span className="rarity rare">YOUR EXAMPLE QUEST · LOCKED</span>
          <h3>The Storage Goblin</h3>
          <p>
            Recover 2 GB of real duplicate files. Reward: {STORAGE_GOBLIN_XP} XP (your example).
            Locked: duplicate detection is not built yet, so no progress is measurable.
          </p>
          <div className="quest-progress">
            <div>
              <i style={{ width: "0%" }} />
            </div>
            <span>not measured</span>
          </div>
        </article>
        {list.map((a: any, i: number) => {
          const pct =
            a.current == null
              ? null
              : Math.max(
                  0,
                  Math.min(
                    100,
                    Math.round(
                      a.direction === "min"
                        ? (100 * a.current) / a.threshold
                        : a.current <= a.threshold
                          ? 100
                          : (100 * a.threshold) / a.current,
                    ),
                  ),
                );
          return (
            <article className="achievement-card" key={a.id || i}>
              <span className={`rarity ${a.achieved ? "epic" : ""}`}>
                {a.achieved ? "ACHIEVED · REAL" : "TRACKING"}
              </span>
              <h3>{a.name}</h3>
              <p>
                {a.metric} {a.direction === "min" ? "at or above" : "at or below"} {a.threshold}.
                Reward: {a.reward_xp} XP.
              </p>
              <div className="quest-progress">
                <div>
                  <i style={{ width: `${pct ?? 0}%` }} />
                </div>
                <span>{pct == null ? "no reading yet" : `${a.current} / ${a.threshold}`}</span>
              </div>
            </article>
          );
        })}
        {!list.length && (
          <article className="achievement-card achievement-card-empty">
            <span className="rarity">NOT SET</span>
            <h3>No achievements set</h3>
            <p>
              Open Game Setup to name an achievement, pick a real metric and set its threshold and
              XP reward. It starts tracking immediately.
            </p>
          </article>
        )}
      </div>
    </GamePage>
  );
}

export function RealTrophyVault() {
  const { g } = useRealGame();
  const done = (g?.achievements || []).filter((a: any) => a.achieved);
  const bosses = (g?.bosses || []).filter((b: any) => b.defeated);
  return (
    <GamePage
      eyebrow="TROPHY VAULT · REAL DATA"
      title="The archive of triumph"
      sub="Trophies are your achieved thresholds and defeated bosses. Nothing is displayed that did not really happen."
    >
      <div className="vault-room">
        <div className="vault-glow" />
        {done.length + bosses.length ? (
          <div style={{ position: "relative" }}>
            {done.map((a: any) => (
              <p key={a.name}>
                <b>{a.name}</b> - achieved ({a.metric} met {a.threshold})
              </p>
            ))}
            {bosses.map((b: any) => (
              <p key={b.name}>
                <b>{b.name}</b> - defeated (real target met)
              </p>
            ))}
          </div>
        ) : (
          <p style={{ position: "relative" }}>
            Empty for now. The first trophy appears after a real, verified milestone.
          </p>
        )}
      </div>
    </GamePage>
  );
}

export function RealCharacter({ notify }: { notify: (s: string) => void }) {
  const { find, g } = useRealGame();
  const [accent, setAccent] = usePersistentStateLocal("pcmcp-character-accent", "#8cff66");
  const [frame, setFrame] = usePersistentStateLocal("pcmcp-character-frame", "LIQUID METAL");
  const [title, setTitle] = usePersistentStateLocal("pcmcp-character-title", "Realm Keeper");
  const frameClass = `frame-${frame.toLowerCase().replaceAll(" ", "-")}`;
  const ch = g?.character_health;
  const healthPct = ch?.pct ?? null;
  return (
    <GamePage
      eyebrow="CHARACTER CUSTOMIZATION"
      title="Shape your presence"
      sub="Your mapping: system health becomes the character health bar. It stays unavailable until you set the CPU load that counts as 0% health in Game Setup. Cosmetics are local choices."
    >
      <div className="character-layout">
        <div
          className={`character-preview ${frameClass}`}
          style={{ "--char": accent } as React.CSSProperties}
        >
          <div className="frame-effect">
            <i />
            <i />
            <i />
          </div>
          <div className="avatar-large">
            <span className="visor" />
            <span className="torso" />
            <i />
            <i />
          </div>
          <div className="character-identity">
            <span>{title.toUpperCase()}</span>
            <h2>You</h2>
            <p>
              {g?.level ? `Level ${g.level.level} · ${g.level.xp} XP` : "Level not set"} · {frame}
            </p>
          </div>
        </div>
        <div className="loadout">
          <span>CHARACTER HEALTH · REAL CPU LOAD</span>
          <div className="quest-progress">
            <div>
              <i style={{ width: `${healthPct ?? 0}%` }} />
            </div>
            <span>
              {healthPct != null
                ? `${healthPct}% (load ${ch.cpu_load})`
                : ch?.cpu_load != null
                  ? `load ${ch.cpu_load} · scale not set`
                  : "unavailable"}
            </span>
          </div>
          <span>COLOR MATRIX</span>
          <div className="swatches">
            {["#8cff66", "#55d9ff", "#c487ff", "#f3b95f", "#ff2f9b"].map((c) => (
              <button
                aria-label={`Select ${c}`}
                className={accent === c ? "active" : ""}
                style={{ background: c }}
                onClick={() => setAccent(c)}
                key={c}
              />
            ))}
          </div>
          <span>FRAME</span>
          <div className="frame-options">
            {["LIQUID METAL", "VOID GLASS", "NEON GRID"].map((x) => (
              <button key={x} className={frame === x ? "active" : ""} onClick={() => setFrame(x)}>
                {x}
              </button>
            ))}
          </div>
          <span>TITLE</span>
          <select value={title} onChange={(e) => setTitle(e.target.value)}>
            <option>Realm Keeper</option>
            <option>Data Vanguard</option>
            <option>Signal Hunter</option>
          </select>
          <button
            className="game-primary"
            onClick={() => notify("Character loadout saved locally")}
          >
            EQUIP LOADOUT
          </button>
        </div>
      </div>
    </GamePage>
  );
}

const parseNum = (v: string): number | null => {
  const t = (v || "").trim();
  if (t === "") return null;
  const n = Number(t);
  return Number.isFinite(n) ? n : null;
};

export function RealGameSetup({ notify }: { notify: (s: string) => void }) {
  const { g, paired, saveConfig, latest } = useRealGame();
  const [xpLevel, setXpLevel] = useState("");
  const [streakGoal, setStreakGoal] = useState("");
  const [healthMax, setHealthMax] = useState("");
  const [healthSrc, setHealthSrc] = useState("");
  const [bossDraft, setBossDraft] = useState<
    Record<string, { src: string; target: string; direction: string }>
  >({});
  const blank = { id: "", name: "", src: "", threshold: "", reward_xp: "", direction: "min" };
  const [ach, setAch] = useState(blank);
  const sources: { key: string; connection: string; metric: string }[] = [];
  latest.forEach((s: any) => {
    const key = `${s.connection}|${s.metric}`;
    if (!sources.some((x) => x.key === key))
      sources.push({ key, connection: s.connection, metric: s.metric });
  });
  sources.sort((a, b) => a.key.localeCompare(b.key));
  if (!paired)
    return (
      <GamePage
        eyebrow="GAME SETUP"
        title="Set your numbers"
        sub="Pair with your PCMCP first; the game config lives on your computer, not in the browser."
      >
        <p>Not paired.</p>
      </GamePage>
    );
  const cfg = g?.config || {};
  const save = async (patch: any, label: string): Promise<boolean> => {
    try {
      await saveConfig({ ...cfg, ...patch });
      notify(label + " saved on this computer.");
      return true;
    } catch (e: any) {
      notify("Not saved: " + (e?.message || e));
      return false;
    }
  };
  const needNumber = (label: string, v: string, min?: number): number | null => {
    const n = parseNum(v);
    if (n == null) {
      notify(`${label}: type a number first. Nothing was saved.`);
      return null;
    }
    if (min != null && n < min) {
      notify(`${label} must be at least ${min}. Nothing was saved.`);
      return null;
    }
    return n;
  };
  const inp: React.CSSProperties = {
    width: "100%",
    padding: "8px 10px",
    margin: "4px 0 10px",
    background: "#101611",
    border: "1px solid #2c3a2e",
    color: "#d8ffe0",
    borderRadius: 6,
  };
  const achievements: any[] = cfg.achievements || [];
  const saveAch = async () => {
    const th = needNumber("Threshold", ach.threshold);
    if (th == null) return;
    const xp = needNumber("XP reward", ach.reward_xp, 0);
    if (xp == null) return;
    if (!ach.name.trim() || !ach.src) {
      notify("Name and metric needed. Nothing was saved.");
      return;
    }
    const [connection, metric] = ach.src.split("|");
    const entry = {
      name: ach.name.trim(),
      connection,
      metric,
      threshold: th,
      reward_xp: xp,
      direction: ach.direction,
    };
    const list = ach.id
      ? achievements.map((a) => (a.id === ach.id ? entry : a))
      : [...achievements, entry];
    if (await save({ achievements: list }, ach.id ? "Achievement edit" : "Achievement"))
      setAch(blank);
  };
  return (
    <GamePage
      eyebrow="GAME SETUP · YOUR NUMBERS"
      title="Set your numbers"
      sub="Nothing here is preset except your own Storage Goblin example (250 XP). Everything you type is stored on your computer. A bar, level or achievement only moves when real readings and a rule or target you set back it."
    >
      <div style={{ display: "grid", gap: 18, maxWidth: 680 }}>
        <section>
          <h3>XP and levels</h3>
          <label>XP per level (current: {cfg.xp_per_level ?? "not set"})</label>
          <input
            style={inp}
            value={xpLevel}
            onChange={(e) => setXpLevel(e.target.value)}
            placeholder="e.g. 600"
            inputMode="numeric"
          />
          <button
            className="game-primary"
            onClick={() => {
              const n = needNumber("XP per level", xpLevel, 1);
              if (n != null) save({ xp_per_level: n }, "XP per level");
            }}
          >
            SAVE
          </button>
        </section>
        <section>
          <h3>Quest rewards (XP when a quest really completes)</h3>
          <p>
            A quest completes only when its watch rule alert fires and then clears on a fresh
            reading.
          </p>
          {(g?.quests || [])
            .filter((q: any) => q.completable)
            .map((q: any) => (
              <div key={q.id} style={{ display: "flex", gap: 8, alignItems: "center" }}>
                <span style={{ flex: 1 }}>Watch: {q.id}</span>
                <input
                  style={{ ...inp, width: 110, margin: 0 }}
                  defaultValue={cfg.quest_rewards?.[q.id] ?? ""}
                  placeholder="not set"
                  inputMode="numeric"
                  onBlur={(e) => {
                    const v = e.target.value.trim();
                    if (v === String(cfg.quest_rewards?.[q.id] ?? "")) return;
                    const rest = { ...(cfg.quest_rewards || {}) };
                    delete rest[q.id];
                    if (v === "") {
                      save({ quest_rewards: rest }, "Quest reward cleared");
                      return;
                    }
                    const n = needNumber("Quest reward", v, 0);
                    if (n != null) save({ quest_rewards: { ...rest, [q.id]: n } }, "Quest reward");
                  }}
                />
              </div>
            ))}
          {!(g?.quests || []).some((q: any) => q.completable) && (
            <p>No threshold watch rules yet. Add one in Professional mode first.</p>
          )}
        </section>
        <section>
          <h3>Boss targets (one per boss, each tied to one real source)</h3>
          {BOSS_LIST.map((b) => {
            const cur = cfg.boss_targets?.[b.name];
            const d = bossDraft[b.name] || { src: "", target: "", direction: "max" };
            const set = (patch: any) =>
              setBossDraft({ ...bossDraft, [b.name]: { ...d, ...patch } });
            return (
              <div
                key={b.name}
                style={{ marginBottom: 14, borderTop: "1px solid #2c3a2e", paddingTop: 8 }}
              >
                <b>{b.name}</b> <small>{b.problem}</small>
                <div>
                  <small>
                    {cur
                      ? `Current: ${cur.connection} / ${cur.metric}, ${dirWord(cur.direction)} ${cur.target}`
                      : "No target set"}
                  </small>
                  {cur &&
                    g?.bosses?.find((x: any) => x.name === b.name)?.dims &&
                    Object.keys(g.bosses.find((x: any) => x.name === b.name).dims).length > 0 && (
                      <div>
                        <small>
                          Pinned to:{" "}
                          {JSON.stringify(g.bosses.find((x: any) => x.name === b.name).dims)}
                        </small>
                      </div>
                    )}
                </div>
                <select style={inp} value={d.src} onChange={(e) => set({ src: e.target.value })}>
                  <option value="">Pick a real source and metric</option>
                  {sources.map((x) => (
                    <option key={x.key} value={x.key}>
                      {x.connection} / {x.metric}
                    </option>
                  ))}
                </select>
                <div style={{ display: "flex", gap: 8 }}>
                  <select
                    style={inp}
                    value={d.direction}
                    onChange={(e) => set({ direction: e.target.value })}
                  >
                    <option value="max">good when at or below</option>
                    <option value="min">good when at or above</option>
                  </select>
                  <input
                    style={inp}
                    value={d.target}
                    onChange={(e) => set({ target: e.target.value })}
                    placeholder="Target number"
                    inputMode="numeric"
                  />
                </div>
                <button
                  className="game-primary"
                  onClick={() => {
                    if (!d.src) {
                      notify("Pick a source and metric first. Nothing was saved.");
                      return;
                    }
                    const t = needNumber(`${b.name} target`, d.target);
                    if (t == null) return;
                    const [connection, metric] = d.src.split("|");
                    save(
                      {
                        boss_targets: {
                          ...(cfg.boss_targets || {}),
                          [b.name]: { connection, metric, target: t, direction: d.direction },
                        },
                      },
                      `${b.name} target`,
                    );
                  }}
                >
                  SAVE
                </button>
                {cur && (
                  <button
                    style={{ marginLeft: 8 }}
                    onClick={() => {
                      const rest = { ...(cfg.boss_targets || {}) };
                      delete rest[b.name];
                      save({ boss_targets: rest }, `${b.name} target removed`);
                    }}
                  >
                    REMOVE
                  </button>
                )}
              </div>
            );
          })}
        </section>
        <section>
          <h3>Achievements</h3>
          {achievements.map((a) => (
            <div
              key={a.id}
              style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 6 }}
            >
              <span style={{ flex: 1 }}>
                {a.name}: {a.connection} / {a.metric} {dirWord(a.direction)} {a.threshold} (
                {a.reward_xp} XP)
              </span>
              <button
                onClick={() =>
                  setAch({
                    id: a.id,
                    name: a.name,
                    src: `${a.connection}|${a.metric}`,
                    threshold: String(a.threshold),
                    reward_xp: String(a.reward_xp),
                    direction: a.direction,
                  })
                }
              >
                EDIT
              </button>
              <button
                onClick={() =>
                  save(
                    { achievements: achievements.filter((x) => x.id !== a.id) },
                    "Achievement removed",
                  )
                }
              >
                REMOVE
              </button>
            </div>
          ))}
          <h4>
            {ach.id
              ? "Edit achievement (earned state restarts when its criteria change)"
              : "Add an achievement"}
          </h4>
          <input
            style={inp}
            value={ach.name}
            onChange={(e) => setAch({ ...ach, name: e.target.value })}
            placeholder="Name, e.g. 5,000 downloads"
          />
          <select
            style={inp}
            value={ach.src}
            onChange={(e) => setAch({ ...ach, src: e.target.value })}
          >
            <option value="">Pick a real source and metric</option>
            {sources.map((x) => (
              <option key={x.key} value={x.key}>
                {x.connection} / {x.metric}
              </option>
            ))}
          </select>
          <div style={{ display: "flex", gap: 8 }}>
            <input
              style={inp}
              value={ach.threshold}
              onChange={(e) => setAch({ ...ach, threshold: e.target.value })}
              placeholder="Threshold, e.g. 5000"
              inputMode="numeric"
            />
            <input
              style={inp}
              value={ach.reward_xp}
              onChange={(e) => setAch({ ...ach, reward_xp: e.target.value })}
              placeholder="XP reward"
              inputMode="numeric"
            />
            <select
              style={inp}
              value={ach.direction}
              onChange={(e) => setAch({ ...ach, direction: e.target.value })}
            >
              <option value="min">at or above</option>
              <option value="max">at or below</option>
            </select>
          </div>
          <button className="game-primary" onClick={saveAch}>
            {ach.id ? "SAVE EDIT" : "ADD"}
          </button>
          {ach.id && (
            <button style={{ marginLeft: 8 }} onClick={() => setAch(blank)}>
              CANCEL
            </button>
          )}
        </section>
        <section>
          <h3>Streak goal</h3>
          <label>
            Days in a row with a real completed quest, boss or achievement (current goal:{" "}
            {cfg.streak_goal_days ?? "not set"})
          </label>
          <input
            style={inp}
            value={streakGoal}
            onChange={(e) => setStreakGoal(e.target.value)}
            placeholder="e.g. 7"
            inputMode="numeric"
          />
          <button
            className="game-primary"
            onClick={() => {
              const n = needNumber("Streak goal", streakGoal, 1);
              if (n != null) save({ streak_goal_days: n }, "Streak goal");
            }}
          >
            SAVE
          </button>
        </section>
        <section>
          <h3>Character health scale</h3>
          <label>
            CPU load (1-minute) that counts as 0% health (current:{" "}
            {cfg.health_cpu_load_max ?? "not set: health stays unavailable"})
          </label>
          <input
            style={inp}
            value={healthMax}
            onChange={(e) => setHealthMax(e.target.value)}
            placeholder="e.g. 8"
            inputMode="decimal"
          />
          <label>
            Source for the health bar (current:{" "}
            {cfg.health_connection ?? "automatic: the first live CPU source"})
          </label>
          <select style={inp} value={healthSrc} onChange={(e) => setHealthSrc(e.target.value)}>
            <option value="">Automatic</option>
            {sources
              .filter((x) => x.metric === "cpu.load_1m")
              .map((x) => (
                <option key={x.connection} value={x.connection}>
                  {x.connection}
                </option>
              ))}
          </select>
          <button
            className="game-primary"
            onClick={() => {
              const n = needNumber("Health scale", healthMax, 0.01);
              if (n != null)
                save(
                  { health_cpu_load_max: n, health_connection: healthSrc || null },
                  "Health scale",
                );
            }}
          >
            SAVE
          </button>
        </section>
      </div>
    </GamePage>
  );
}

export function RealTerritoryDetail({
  territory: t,
  onBack,
  openAnalytics,
  openModal,
}: {
  territory: any;
  onBack: () => void;
  openAnalytics: (id: any) => void;
  openModal: (m: any) => void;
}) {
  const { live, paired, g, find } = useRealGame();
  const conn = paired ? live.connectionFor(t.id) : undefined;
  const lm = paired ? live.metricsFor(t.id) : null;
  const myQuests = (g?.quests || []).filter((q: any) => q.source === conn?.id);
  const memory = find("memory.available_bytes");
  const hydra = (g?.bosses || []).find((b: any) => b.name === "Memory Hydra");
  return (
    <div className="territory-detail">
      <button className="game-back" onClick={onBack}>
        ← RETURN TO WORLD MAP
      </button>
      <div className="territory-hero" style={{ "--accent": t.accent } as React.CSSProperties}>
        <div className="hero-atmosphere" />
        <div className={`hero-building building ${t.building}`}>
          <i />
          <i />
          <i />
          <i />
          <i />
        </div>
        <div className="territory-title">
          <span>
            {conn ? "REAL CONNECTION" : "UNEXPLORED · NO REAL CONNECTION"} ·{" "}
            {t.kicker.toUpperCase()}
          </span>
          <h1>{t.name}</h1>
          <p>
            {conn
              ? `${t.proName} is connected and reading real data.`
              : `Connect ${t.proName} in Professional mode to unlock this territory.`}{" "}
            Territory level:{" "}
            {g?.level ? `level ${g.level.level}` : "not set (you have not set a level curve)"}.
          </p>
        </div>
      </div>
      <div className="detail-metrics">
        {conn && lm && lm.length ? (
          lm.map((m: any, i: number) => (
            <div key={i}>
              <span>{m.label}</span>
              <strong>{m.value}</strong>
              <em>{m.stale ? "LAST KNOWN" : "LIVE"}</em>
            </div>
          ))
        ) : (
          <div>
            <span>Real metrics</span>
            <strong>{conn ? "None read yet" : "Not connected"}</strong>
            <em>{conn ? "READ NOW" : "UNEXPLORED"}</em>
          </div>
        )}
      </div>
      {t.id === "system" && (
        <p>
          {memory
            ? `Memory Hydra is real here: current reading ${memory.value} ${memory.unit || ""} (${memory.metric}). ${hydra?.target ? `Target set: health ${hydra.health_pct}%.` : "It is a metric awaiting an anomaly rule you set in Game Setup, not a confirmed problem."}`
            : "Memory Hydra: no real memory reading yet."}
        </p>
      )}
      {myQuests.length ? (
        <div className="quest-list">
          {myQuests.map((q: any) => (
            <QuestCard key={q.id} q={q} accepted={false} onAccept={() => {}} />
          ))}
        </div>
      ) : null}
      <button className="primary-button" onClick={() => openAnalytics(t.id)}>
        INSPECT PROFESSIONAL ANALYTICS
      </button>
    </div>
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
