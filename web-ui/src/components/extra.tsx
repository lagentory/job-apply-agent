import { Link } from "@tanstack/react-router";
import { Check, Copy, MonitorUp, X } from "lucide-react";
import { motion } from "motion/react";
import { type KeyboardEvent, type ReactNode, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui";
import { post } from "@/lib/api";
import { showDone } from "@/lib/hooks";
import { cn } from "@/lib/utils";

/** Values typed one at a time: Enter or comma adds, × removes, Backspace on empty removes the last. */
export function ChipInput({
  value,
  onChange,
  placeholder,
  className,
}: {
  value: string[];
  onChange: (v: string[]) => void;
  placeholder?: string;
  className?: string;
}) {
  const [text, setText] = useState("");
  const add = (raw: string) => {
    const parts = raw
      .split(/[\n,]/)
      .map((s) => s.trim())
      .filter(Boolean)
      .filter((s) => !value.some((v) => v.toLowerCase() === s.toLowerCase()));
    if (parts.length) onChange([...value, ...parts]);
    setText("");
  };
  const key = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault();
      add(text);
    } else if (e.key === "Backspace" && !text && value.length) {
      onChange(value.slice(0, -1));
    }
  };
  return (
    <div
      className={cn(
        "flex min-h-9 flex-wrap items-center gap-1.5 rounded-control border border-border bg-surface px-2 py-1.5 focus-within:border-focus",
        className,
      )}
    >
      {value.map((v) => (
        <span key={v} className="inline-flex items-center gap-1 rounded-full bg-surface2 py-0.5 pr-1 pl-2.5 text-[13px]">
          {v}
          <button
            type="button"
            aria-label={`Remove ${v}`}
            onClick={() => onChange(value.filter((x) => x !== v))}
            className="rounded-full p-0.5 text-muted hover:bg-border hover:text-text"
          >
            <X size={12} />
          </button>
        </span>
      ))}
      <input
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={key}
        onBlur={() => text.trim() && add(text)}
        onPaste={(e) => {
          const t = e.clipboardData.getData("text");
          if (/[\n,]/.test(t)) {
            e.preventDefault();
            add(t);
          }
        }}
        placeholder={value.length ? "" : placeholder}
        className="min-w-[8rem] flex-1 bg-transparent py-0.5 text-[14px] outline-none placeholder:text-muted"
      />
    </div>
  );
}

/** An on/off switch. */
export function Switch({ on, onChange, label, disabled }: { on: boolean; onChange: (v: boolean) => void; label: string; disabled?: boolean }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!on)}
      className={cn(
        "relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors disabled:opacity-50",
        on ? "bg-[var(--btn-bg)]" : "bg-border2 ring-1 ring-inset ring-border2",
      )}
    >
      <motion.span
        layout
        transition={{ type: "spring", stiffness: 700, damping: 40 }}
        className={cn("block size-4 rounded-full shadow-sm", on ? "ml-[18px] bg-[var(--btn-fg)]" : "ml-0.5 bg-white")}
      />
    </button>
  );
}

/** Opens a LinkedIn page in Job Agent Chrome (the Chrome with your LinkedIn sign-in). */
export function OpenInChrome({
  url,
  page,
  children,
  size = "sm",
  variant = "secondary",
}: {
  url?: string;
  page?: string;
  children?: ReactNode;
  size?: "sm" | "md";
  variant?: "secondary" | "ghost";
}) {
  const [busy, setBusy] = useState(false);
  return (
    <Button
      size={size}
      variant={variant}
      busy={busy}
      title="Open in Job Agent Chrome"
      onClick={async () => {
        setBusy(true);
        try {
          showDone(await post("/browser/open", url ? { url } : { page }));
        } catch (e) {
          toast.error((e as Error).message);
        } finally {
          setBusy(false);
        }
      }}
    >
      <MonitorUp size={14} /> {children ?? "Open in Job Agent Chrome"}
    </Button>
  );
}

/** Copies a value to the clipboard, with a check mark for a moment. */
export function CopyButton({ value, label = "Copy" }: { value: string; label?: string }) {
  const [done, setDone] = useState(false);
  return (
    <Button
      size="sm"
      variant="ghost"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(value);
          setDone(true);
          setTimeout(() => setDone(false), 1500);
        } catch {
          toast.error("Couldn't copy: select the text and copy it yourself.");
        }
      }}
    >
      {done ? <Check size={14} /> : <Copy size={14} />} {done ? "Copied" : label}
    </Button>
  );
}

/** Tabs that are links (each sub-page has its own address). */
export function SubTabs({ tabs, active }: { tabs: { to: string; label: string }[]; active: string }) {
  return (
    <div className="flex gap-1 border-b border-border">
      {tabs.map((t) => {
        const on = t.to === active;
        return (
          <Link
            key={t.to}
            to={t.to}
            className={cn("relative px-3 pt-1 pb-2.5 text-[14px] no-underline", on ? "font-medium text-text" : "text-muted hover:text-text")}
          >
            {t.label}
            {on && <motion.span layoutId="subtab-on" className="absolute inset-x-1 -bottom-px h-0.5 rounded-full bg-text" />}
          </Link>
        );
      })}
    </div>
  );
}
