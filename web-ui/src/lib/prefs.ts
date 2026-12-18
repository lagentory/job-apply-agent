// Appearance (Light / Dark / Match system), the dark style, and Motion (Full / Reduced / Off), saved in this
// browser. index.html applies them before the first paint; this keeps them in sync afterwards.
import { useSyncExternalStore } from "react";

export type Appearance = "light" | "dark" | "system";
export type DarkStyle = "graphite" | "palette" | "ember" | "ink";
export type MotionPref = "full" | "reduced" | "off";

export const DARK_STYLES: { id: DarkStyle; name: string; note: string }[] = [
  { id: "graphite", name: "Graphite", note: "Near-black, white buttons" },
  { id: "palette", name: "Command palette", note: "Quiet, keyboard-first" },
  { id: "ember", name: "Warm terminal", note: "Warm charcoal, serif headings" },
  { id: "ink", name: "Editorial black", note: "Pure black, serif headings" },
];

export interface Prefs {
  appearance: Appearance;
  dark: DarkStyle;
  motion: MotionPref;
}

// Dark style ids used before v0.1, carried over for browsers that saved one.
const LEGACY_DARK: Record<string, DarkStyle> = { geist: "graphite", raycast: "palette", warp: "ember", resend: "ink" };

const KEYS = { appearance: "ja-appearance", dark: "ja-dark", motion: "ja-motion" } as const;
const listeners = new Set<() => void>();
const media = typeof window !== "undefined" ? window.matchMedia?.("(prefers-color-scheme: dark)") : undefined;
const reduceMedia = typeof window !== "undefined" ? window.matchMedia?.("(prefers-reduced-motion: reduce)") : undefined;

function read(): Prefs {
  const get = (k: string, d: string) => {
    try {
      return localStorage.getItem(k) || d;
    } catch {
      return d;
    }
  };
  return {
    appearance: get(KEYS.appearance, "light") as Appearance,
    dark: (LEGACY_DARK[get(KEYS.dark, "graphite")] ?? get(KEYS.dark, "graphite")) as DarkStyle,
    motion: get(KEYS.motion, "full") as MotionPref,
  };
}

let current = read();

export function themeFor(p: Prefs): string {
  const dark = p.appearance === "dark" || (p.appearance === "system" && !!media?.matches);
  return dark ? p.dark : "light";
}

function apply(p: Prefs, animate: boolean) {
  const root = document.documentElement;
  const go = () => {
    root.dataset.theme = themeFor(p);
    root.dataset.motion = p.motion;
  };
  const vt = (document as Document & { startViewTransition?: (cb: () => void) => unknown }).startViewTransition;
  if (animate && vt && effectiveMotion(p) === "full" && root.dataset.theme !== themeFor(p)) vt.call(document, go);
  else go();
}

export function setPrefs(change: Partial<Prefs>) {
  current = { ...current, ...change };
  try {
    localStorage.setItem(KEYS.appearance, current.appearance);
    localStorage.setItem(KEYS.dark, current.dark);
    localStorage.setItem(KEYS.motion, current.motion);
  } catch {
    /* private mode: kept for this visit */
  }
  apply(current, true);
  listeners.forEach((l) => l());
}

/** The motion level in force: the setting, lowered by the system's "reduce motion". */
export function effectiveMotion(p: Prefs = current): MotionPref {
  if (p.motion === "off") return "off";
  if (p.motion === "reduced" || reduceMedia?.matches) return "reduced";
  return "full";
}

media?.addEventListener?.("change", () => {
  apply(current, false);
  listeners.forEach((l) => l());
});
reduceMedia?.addEventListener?.("change", () => listeners.forEach((l) => l()));

export function usePrefs(): Prefs {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => current,
  );
}
