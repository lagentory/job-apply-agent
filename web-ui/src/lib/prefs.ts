// The theme and Motion (Full / Reduced / Off), saved in this browser. index.html applies them before the first paint; this keeps them in sync afterwards.
import { useSyncExternalStore } from "react";

export type MotionPref = "full" | "reduced" | "off";

/** Light, Dark (our own), and named themes from their makers' published palettes. */
export const THEMES = [
  {
    id: "light",
    name: "Light",
    dark: false,
    bg: "#fafafa",
    dots: ["#0070f3", "#ea580c", "#7c3aed"],
  },
  {
    id: "graphite",
    name: "Dark",
    dark: true,
    bg: "#0a0a0a",
    dots: ["#52a8ff", "#fb923c", "#a78bfa"],
  },
  {
    id: "rose-pine",
    name: "Rosé Pine",
    dark: true,
    bg: "#191724",
    dots: ["#9ccfd8", "#f6c177", "#c4a7e7"],
  },
  {
    id: "rose-pine-moon",
    name: "Rosé Pine Moon",
    dark: true,
    bg: "#232136",
    dots: ["#9ccfd8", "#f6c177", "#c4a7e7"],
  },
  {
    id: "rose-pine-dawn",
    name: "Rosé Pine Dawn",
    dark: false,
    bg: "#faf4ed",
    dots: ["#56949f", "#ea9d34", "#907aa9"],
  },
  {
    id: "catppuccin-latte",
    name: "Catppuccin Latte",
    dark: false,
    bg: "#eff1f5",
    dots: ["#8839ef", "#fe640b", "#1e66f5"],
  },
  {
    id: "catppuccin-frappe",
    name: "Catppuccin Frappé",
    dark: true,
    bg: "#303446",
    dots: ["#ca9ee6", "#ef9f76", "#8caaee"],
  },
  {
    id: "catppuccin-macchiato",
    name: "Catppuccin Macchiato",
    dark: true,
    bg: "#24273a",
    dots: ["#c6a0f6", "#f5a97f", "#8aadf4"],
  },
  {
    id: "catppuccin-mocha",
    name: "Catppuccin Mocha",
    dark: true,
    bg: "#1e1e2e",
    dots: ["#cba6f7", "#fab387", "#89b4fa"],
  },
  {
    id: "one-dark",
    name: "One Dark",
    dark: true,
    bg: "#282c34",
    dots: ["#61afef", "#d19a66", "#c678dd"],
  },
  {
    id: "one-light",
    name: "One Light",
    dark: false,
    bg: "#fafafa",
    dots: ["#4078f2", "#c18401", "#a626a4"],
  },
  {
    id: "dracula",
    name: "Dracula",
    dark: true,
    bg: "#282a36",
    dots: ["#bd93f9", "#ffb86c", "#ff79c6"],
  },
  {
    id: "night-owl",
    name: "Night Owl",
    dark: true,
    bg: "#011627",
    dots: ["#82aaff", "#ecc48d", "#c792ea"],
  },
  {
    id: "night-owl-light",
    name: "Night Owl Light",
    dark: false,
    bg: "#fbfbfb",
    dots: ["#2aa298", "#c96765", "#994cc3"],
  },
  {
    id: "tokyo-night",
    name: "Tokyo Night",
    dark: true,
    bg: "#1a1b26",
    dots: ["#7aa2f7", "#e0af68", "#bb9af7"],
  },
] as const;
export type ThemeId = (typeof THEMES)[number]["id"];

export interface Prefs {
  theme: ThemeId;
  motion: MotionPref;
}

const KEYS = { theme: "ja-theme", motion: "ja-motion" } as const;
const listeners = new Set<() => void>();
const reduceMedia =
  typeof window !== "undefined"
    ? window.matchMedia?.("(prefers-reduced-motion: reduce)")
    : undefined;

/** The theme saved before named themes existed: Light, or Dark for any dark style. */
function legacyTheme(get: (k: string, d: string) => string): ThemeId {
  const a = get("ja-appearance", "light");
  const dark =
    a === "dark" ||
    (a === "system" &&
      !!window.matchMedia?.("(prefers-color-scheme: dark)").matches);
  return dark ? "graphite" : "light";
}

function read(): Prefs {
  const get = (k: string, d: string) => {
    try {
      return localStorage.getItem(k) || d;
    } catch {
      return d;
    }
  };
  const saved = get(KEYS.theme, "");
  const theme = THEMES.some((t) => t.id === saved)
    ? (saved as ThemeId)
    : legacyTheme(get);
  return { theme, motion: get(KEYS.motion, "full") as MotionPref };
}

let current = read();

export function themeFor(p: Prefs): string {
  return p.theme;
}

function apply(p: Prefs, animate: boolean) {
  const root = document.documentElement;
  const go = () => {
    root.dataset.theme = themeFor(p);
    root.dataset.motion = p.motion;
  };
  const vt = (
    document as Document & { startViewTransition?: (cb: () => void) => unknown }
  ).startViewTransition;
  if (
    animate &&
    vt &&
    effectiveMotion(p) === "full" &&
    root.dataset.theme !== themeFor(p)
  )
    vt.call(document, go);
  else go();
}

export function setPrefs(change: Partial<Prefs>) {
  current = { ...current, ...change };
  try {
    localStorage.setItem(KEYS.theme, current.theme);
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
