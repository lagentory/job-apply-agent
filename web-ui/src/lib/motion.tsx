// Motion presets (docs/workflow/14-ui-redesign-plan.md §6): short, never blocking a click, transform and opacity only.
// The Motion setting and the system's "reduce motion" switch them down to quick fades, or off.
import { animate, MotionConfig, useInView, useMotionValue, useTransform, motion } from "motion/react";
import { type ReactNode, useEffect, useRef } from "react";
import { effectiveMotion, usePrefs } from "./prefs";

export const ease = [0.2, 0, 0, 1] as const;
export const fast = { duration: 0.16, ease };
export const base = { duration: 0.22, ease };

export function MotionProvider({ children }: { children: ReactNode }) {
  const level = effectiveMotion(usePrefs());
  return (
    <MotionConfig
      reducedMotion={level === "full" ? "never" : "always"}
      transition={level === "off" ? { duration: 0 } : base}
    >
      {children}
    </MotionConfig>
  );
}

export function useMotionLevel() {
  return effectiveMotion(usePrefs());
}

/** Rows that fold away when handled and slide into place (AnimatePresence + layout). */
export const rowMotion = {
  layout: "position" as const,
  initial: { opacity: 0, y: 6 },
  animate: { opacity: 1, y: 0 },
  exit: { opacity: 0, x: -24, height: 0, marginBottom: 0, paddingTop: 0, paddingBottom: 0, transition: base },
};

/** A number that rolls to its new value. */
export function NumberRoll({ value, format = (n) => String(Math.round(n)) }: { value: number; format?: (n: number) => string }) {
  const level = useMotionLevel();
  const mv = useMotionValue(value);
  const text = useTransform(mv, (v) => format(v));
  const first = useRef(true);
  useEffect(() => {
    if (level !== "full") {
      mv.set(value);
      return;
    }
    const from = first.current ? 0 : mv.get();
    first.current = false;
    mv.set(from);
    const c = animate(mv, value, { duration: 0.5, ease });
    return () => c.stop();
  }, [value, level, mv]);
  return <motion.span className="num">{text}</motion.span>;
}

/** Score ring that draws in when first seen. */
export function ScoreRing({ score, size = 40 }: { score: number | null; size?: number }) {
  const ref = useRef<SVGSVGElement>(null);
  const seen = useInView(ref, { once: true });
  const r = size / 2 - 3;
  const c = 2 * Math.PI * r;
  const pct = score === null ? 0 : Math.max(0, Math.min(100, score)) / 100;
  const tone = score === null ? "var(--muted)" : score >= 70 ? "var(--good)" : score >= 50 ? "var(--warn)" : "var(--bad)";
  return (
    <svg ref={ref} width={size} height={size} viewBox={`0 0 ${size} ${size}`} className="shrink-0" aria-label={`score ${score ?? "unknown"}`}>
      <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--surface2)" strokeWidth="3" />
      <motion.circle
        cx={size / 2}
        cy={size / 2}
        r={r}
        fill="none"
        stroke={tone}
        strokeWidth="3"
        strokeLinecap="round"
        strokeDasharray={c}
        initial={{ strokeDashoffset: c }}
        animate={{ strokeDashoffset: seen ? c * (1 - pct) : c }}
        transition={{ duration: 0.7, ease }}
        transform={`rotate(-90 ${size / 2} ${size / 2})`}
      />
      <text x="50%" y="50%" dominantBaseline="central" textAnchor="middle" fontSize={size * 0.32} fontWeight={600} fill="var(--text)" className="num">
        {score ?? "?"}
      </text>
    </svg>
  );
}
