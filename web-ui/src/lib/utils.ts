import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/** A stored UTC time ("2026-12-11 22:33:32" or ISO) as local "Dec 11, 22:33". */
export function local(at: string | null | undefined, withYear = false): string {
  if (!at) return "";
  const iso = at.includes("T") ? at : at.replace(" ", "T") + "Z";
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + "Z");
  if (Number.isNaN(d.getTime())) return at;
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    ...(withYear ? { year: "numeric" } : {}),
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

/** "found 2h ago" style. */
export function ago(at: string | null | undefined): string {
  if (!at) return "";
  const iso = at.includes("T") ? at : at.replace(" ", "T") + "Z";
  const ms = Date.now() - new Date(iso).getTime();
  if (Number.isNaN(ms)) return "";
  const m = Math.round(ms / 60000);
  if (m < 1) return "just now";
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  if (h < 36) return `${h} h ago`;
  return `${Math.round(h / 24)} days ago`;
}

export function day(d: string | null | undefined): string {
  if (!d) return "";
  const x = new Date(d + "T12:00:00");
  return x.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
}

export const money = (n: number | null | undefined, digits = 2) => `$${(n ?? 0).toFixed(digits)}`;

export function scoreTone(score: number | null | undefined): "good" | "warn" | "bad" | "muted" {
  if (score === null || score === undefined) return "muted";
  return score >= 70 ? "good" : score >= 50 ? "warn" : "bad";
}

export function plural(n: number, one: string, many = one + "s") {
  return `${n} ${n === 1 ? one : many}`;
}

/** True while the user is typing, so single-key shortcuts don't fire. */
export function typing(e: KeyboardEvent): boolean {
  const t = e.target;
  if (!(t instanceof HTMLElement)) return false;
  return t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName) || !!t.closest("[cmdk-root]");
}
