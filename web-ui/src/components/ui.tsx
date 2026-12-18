// Building blocks in the shadcn/ui style (our own code, themed by CSS variables).
import { AnimatePresence, motion } from "motion/react";
import {
  type ButtonHTMLAttributes,
  type HTMLAttributes,
  type InputHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type TextareaHTMLAttributes,
  forwardRef,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { fast } from "@/lib/motion";
import { cn } from "@/lib/utils";

type Variant = "primary" | "secondary" | "danger" | "ghost";

export const Button = forwardRef<
  HTMLButtonElement,
  ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: "sm" | "md"; busy?: boolean }
>(function Button({ variant = "secondary", size = "md", busy, className, children, disabled, type = "button", ...rest }, ref) {
  return (
    <button
      ref={ref}
      type={type}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      className={cn(
        "inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-btn border font-medium select-none",
        "transition-[background-color,border-color,color,transform] duration-150 active:scale-[0.98]",
        "disabled:cursor-default disabled:opacity-45 disabled:active:scale-100",
        size === "sm" ? "h-8 px-3 text-[13px]" : "h-[34px] px-3.5 text-[13.5px]",
        variant === "primary" &&
          "border-[var(--btn-bg)] bg-[var(--btn-bg)] text-[var(--btn-fg)] hover:border-[var(--btn-bg-h)] hover:bg-[var(--btn-bg-h)]",
        variant === "secondary" &&
          "border-[var(--btn2-border)] bg-[var(--btn2-bg)] text-[var(--btn2-fg)] hover:bg-[var(--btn2-h)]",
        variant === "danger" && "border-[var(--btn2-border)] bg-[var(--btn2-bg)] text-bad hover:bg-bad-soft",
        variant === "ghost" && "border-transparent bg-transparent text-text2 hover:bg-surface2",
        className,
      )}
      {...rest}
    >
      {busy && <span className="size-3 animate-spin rounded-full border-2 border-current border-r-transparent" />}
      {children}
    </button>
  );
});

export type Tone = "good" | "warn" | "bad" | "info" | "muted" | "plain";

const TONES: Record<Tone, string> = {
  good: "bg-good-soft text-good",
  warn: "bg-warn-soft text-warn",
  bad: "bg-bad-soft text-bad",
  info: "bg-accent-soft text-accent-text",
  muted: "bg-surface2 text-muted",
  plain: "bg-surface2 text-text2",
};

export function toneOf(cls: string | undefined): Tone {
  return (["good", "warn", "bad", "info", "muted"] as Tone[]).includes(cls as Tone) ? (cls as Tone) : "plain";
}

export function Pill({ tone = "plain", className, children, ...rest }: HTMLAttributes<HTMLSpanElement> & { tone?: Tone }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 whitespace-nowrap rounded-pill px-2.5 text-[12px] leading-[1.7] font-medium",
        TONES[tone],
        className,
      )}
      {...rest}
    >
      {children}
    </span>
  );
}

export function Card({ className, children, ...rest }: HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      className={cn("rounded-card border border-border bg-surface px-[18px] py-4 shadow-[var(--shadow)]", className)}
      {...rest}
    >
      {children}
    </div>
  );
}

/** The page's title block. On desktop it stays pinned at the top of the scrolling area (with any extra rows passed
 * as children, such as tabs or a toolbar) and publishes its height as --pin-h, so table headers and section
 * anchors can sit just below it. */
export function PageHeader({
  title,
  sub,
  actions,
  children,
}: {
  title: ReactNode;
  sub?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const root = document.documentElement;
    const set = () => root.style.setProperty("--pin-h", `${el.offsetHeight}px`);
    set();
    const ro = new ResizeObserver(set);
    ro.observe(el);
    return () => {
      ro.disconnect();
      root.style.setProperty("--pin-h", "0px");
    };
  }, []);
  return (
    <div
      ref={ref}
      className="page-top mb-5 md:sticky md:top-0 md:z-[15] md:-mx-9 md:-mt-7 md:border-b md:border-transparent md:bg-bg md:px-9 md:pb-3.5 md:pt-7"
    >
      <div className={cn("flex flex-wrap items-end gap-4", children ? "pb-4" : "")}>
        <div className="min-w-0 flex-1">
          <h1 className="h1">{title}</h1>
          {sub && <p className="mt-1.5 max-w-[860px] text-muted">{sub}</p>}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {children}
    </div>
  );
}

export function Section({ title, aside, children, className }: { title: ReactNode; aside?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={cn("mt-8", className)}>
      <div className="mb-3 flex items-baseline gap-3">
        <h2 className="h2">{title}</h2>
        {aside && <div className="ml-auto text-[13px] text-muted">{aside}</div>}
      </div>
      {children}
    </section>
  );
}

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(function Input({ className, ...rest }, ref) {
  return <input ref={ref} className={cn("field", className)} {...rest} />;
});

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(function Textarea(
  { className, ...rest },
  ref,
) {
  return <textarea ref={ref} className={cn("field", className)} {...rest} />;
});

export function Select({ className, children, ...rest }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <select className={cn("field pr-8", className)} {...rest}>
      {children}
    </select>
  );
}

export function Label({ text, children, className }: { text: ReactNode; children: ReactNode; className?: string }) {
  return (
    <label className={cn("flex flex-col gap-1.5 text-[13px] text-text2", className)}>
      <span>{text}</span>
      {children}
    </label>
  );
}

export function Empty({ children, icon }: { children: ReactNode; icon?: ReactNode }) {
  return (
    <Card className="flex items-center gap-3 text-muted">
      {icon}
      <div>{children}</div>
    </Card>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("skeleton h-4", className)} />;
}

export function SkeletonRows({ n = 4, h = "h-20" }: { n?: number; h?: string }) {
  return (
    <div className="flex flex-col gap-3" aria-busy="true" aria-label="Loading">
      {Array.from({ length: n }, (_, i) => (
        <div key={i} className={cn("skeleton rounded-card", h)} style={{ opacity: 1 - i * 0.18 }} />
      ))}
    </div>
  );
}

/** Tabs or a choice of views, with a highlight that slides to the chosen one. */
export function Segmented<T extends string>({
  value,
  options,
  onChange,
  size = "md",
}: {
  value: T;
  options: { value: T; label: ReactNode }[];
  onChange: (v: T) => void;
  size?: "sm" | "md";
}) {
  const id = useId();
  return (
    <div role="tablist" className="inline-flex rounded-btn border border-border bg-surface2 p-0.5">
      {options.map((o) => {
        const on = o.value === value;
        return (
          <button
            key={o.value}
            role="tab"
            aria-selected={on}
            onClick={() => onChange(o.value)}
            className={cn(
              "relative rounded-[calc(var(--r-btn)-1px)] px-3 font-medium transition-colors",
              size === "sm" ? "h-7 text-[12.5px]" : "h-8 text-[13px]",
              on ? "text-text" : "text-muted hover:text-text2",
            )}
          >
            {on && (
              <motion.span
                layoutId={`seg-${id}`}
                className="absolute inset-0 rounded-[calc(var(--r-btn)-1px)] border border-border bg-surface shadow-[var(--shadow)]"
                transition={fast}
              />
            )}
            <span className="relative">{o.label}</span>
          </button>
        );
      })}
    </div>
  );
}

/** A risky action without a pop-up: the button turns into "question · Yes · Cancel" in place. */
export function InlineConfirm({
  label,
  question,
  yes,
  onConfirm,
  variant = "secondary",
  disabled,
  busy,
  size,
}: {
  label: ReactNode;
  question: ReactNode;
  yes: ReactNode;
  onConfirm: () => void;
  variant?: Variant;
  disabled?: boolean;
  busy?: boolean;
  size?: "sm" | "md";
}) {
  const [open, setOpen] = useState(false);
  const yesRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    yesRef.current?.focus();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);
  return (
    <AnimatePresence mode="popLayout" initial={false}>
      {open ? (
        <motion.span
          key="ask"
          initial={{ opacity: 0, scale: 0.97 }}
          animate={{ opacity: 1, scale: 1 }}
          exit={{ opacity: 0 }}
          transition={fast}
          className="inline-flex flex-wrap items-center gap-2 rounded-btn border border-border2 bg-surface2 py-1 pl-3 pr-1"
          role="group"
        >
          <span className="text-[13px] text-text2">{question}</span>
          <Button
            ref={yesRef}
            size="sm"
            variant={variant === "danger" ? "danger" : "primary"}
            onClick={() => {
              setOpen(false);
              onConfirm();
            }}
          >
            {yes}
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
            Cancel
          </Button>
        </motion.span>
      ) : (
        <motion.span key="btn" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={fast} className="inline-flex">
          <Button size={size} variant={variant} disabled={disabled} busy={busy} onClick={() => setOpen(true)}>
            {label}
          </Button>
        </motion.span>
      )}
    </AnimatePresence>
  );
}

export function Kbd({ children }: { children: ReactNode }) {
  return <kbd>{children}</kbd>;
}

export function Table({ head, children, className }: { head: ReactNode[]; children: ReactNode; className?: string }) {
  return (
    <div className={cn("overflow-x-auto rounded-card border border-border bg-surface shadow-[var(--shadow)] md:overflow-visible", className)}>
      <table className="w-full border-collapse text-left">
        <thead>
          <tr>
            {head.map((h, i) => (
              <th
                key={i}
                className="border-b border-border bg-surface2 px-3.5 py-2.5 text-[11.5px] font-medium uppercase tracking-[0.04em] text-muted first:rounded-tl-card last:rounded-tr-card md:sticky md:top-[var(--pin-h,0px)] md:z-[5]"
              >
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="[&_td]:border-b [&_td]:border-border [&_td]:px-3.5 [&_td]:py-2.5 [&_td]:align-top [&_tr:last-child_td]:border-b-0 [&_tr:hover_td]:bg-[color-mix(in_srgb,var(--surface2)_55%,transparent)]">
          {children}
        </tbody>
      </table>
    </div>
  );
}
