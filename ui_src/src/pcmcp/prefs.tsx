// Settings that really do something (1.5.0). Each one is read where it acts; changing it anywhere updates everywhere.
import { useEffect, useState } from "react";

const EVT = "pcmcp-pref";
export function getPref<T>(key: string, def: T): T {
  try {
    const v = localStorage.getItem(key);
    return v == null ? def : JSON.parse(v);
  } catch {
    return def;
  }
}
export function setPref<T>(key: string, v: T) {
  try {
    localStorage.setItem(key, JSON.stringify(v));
  } catch {
    /* ignore */
  }
  window.dispatchEvent(new CustomEvent(EVT, { detail: key }));
}
export function usePref<T>(key: string, def: T) {
  const [v, setV] = useState<T>(() => getPref(key, def));
  useEffect(() => {
    const h = (e: any) => {
      if (e.detail === key) setV(getPref(key, def));
    };
    const st = (e: StorageEvent) => {
      if (e.key === key) setV(getPref(key, def));
    }; // another open dashboard window
    window.addEventListener(EVT, h);
    window.addEventListener("storage", st);
    return () => {
      window.removeEventListener(EVT, h);
      window.removeEventListener("storage", st);
    };
  }, [key]); // eslint-disable-line
  return [
    v,
    (x: T) => {
      setV(x);
      setPref(key, x);
    },
  ] as const;
}

export const P = {
  anim: "pcmcp-setting-animation",
  sound: "pcmcp-setting-sound",
  humor: "pcmcp-setting-humor",
  critical: "pcmcp-setting-critical",
  weekly: "pcmcp-setting-weekly",
  weeklyLast: "pcmcp-weekly-last",
};

// "Sounds": a short soft click when something finishes (a read, a save, a quest). Made with the Web Audio API, no files.
let ctx: AudioContext | null = null;
export function blip(kind: "ok" | "warn" = "ok") {
  if (!getPref(P.sound, false)) return;
  try {
    ctx = ctx || new (window.AudioContext || (window as any).webkitAudioContext)();
    if (ctx.state === "suspended") ctx.resume();
    const o = ctx.createOscillator(),
      g = ctx.createGain();
    o.frequency.value = kind === "ok" ? 880 : 330;
    o.type = "sine";
    g.gain.setValueAtTime(0.0001, ctx.currentTime);
    g.gain.exponentialRampToValueAtTime(0.08, ctx.currentTime + 0.01);
    g.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.18);
    o.connect(g).connect(ctx.destination);
    o.start();
    o.stop(ctx.currentTime + 0.2);
  } catch {
    /* no audio device */
  }
}

// "Critical signals": a real system notification when a new alert appears (watch rule fired / source can't be read).
// In the PCMCP app it is a macOS notification; in a browser it uses the browser's notification permission.
export function systemNotify(title: string, body: string) {
  if (!getPref(P.critical, true)) return;
  const w = (window as any).webkit?.messageHandlers?.pcmcp;
  if (w) {
    w.postMessage({ cmd: "notify", title, body });
    return;
  }
  if (!("Notification" in window)) return;
  if (Notification.permission === "granted") new Notification(title, { body }); // permission is asked once, from the Settings switch
}
export function askNotifyPermission() {
  if (
    !(window as any).webkit?.messageHandlers?.pcmcp &&
    "Notification" in window &&
    Notification.permission === "default"
  )
    Notification.requestPermission();
}

// "Humorous commentary": one dry line under the greeting, chosen from what is really true right now.
export function quip(n: { live: number; alerts: number; folders: number }) {
  if (n.alerts > 0)
    return n.alerts === 1
      ? "One thing needs a look. Just the one. Probably."
      : `${n.alerts} things need a look. Coffee first.`;
  if (n.live === 0) return "Nothing connected yet. Very peaceful. Suspiciously peaceful.";
  if (n.folders > 3) return `Keeping an eye on ${n.folders} folders so you don't have to.`;
  return `${n.live} source${n.live === 1 ? "" : "s"} reporting in. No drama detected.`;
}

export function greeting(d = new Date()) {
  const h = d.getHours();
  return h < 5
    ? "Up late."
    : h < 12
      ? "Good morning."
      : h < 18
        ? "Good afternoon."
        : "Good evening.";
}
