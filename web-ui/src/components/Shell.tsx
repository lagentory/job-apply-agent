import { Link, Outlet, useRouterState } from "@tanstack/react-router";
import {
  BarChart3,
  Briefcase,
  Command,
  FileCheck2,
  History,
  LayoutDashboard,
  MessageCircleQuestion,
  Pause,
  SlidersHorizontal,
  Sparkles,
  UserRound,
} from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { type ReactNode, useEffect, useRef } from "react";
import { Toaster } from "sonner";
import { useAction, useNav, useSession } from "@/lib/hooks";
import { base, NumberRoll, useMotionLevel } from "@/lib/motion";
import { themeFor, usePrefs } from "@/lib/prefs";
import { cn } from "@/lib/utils";
import { CommandMenu } from "./CommandMenu";
import { Button } from "./ui";

const NAV: { to: string; label: string; icon: ReactNode; count?: "matches" | "review" | "questions" }[] = [
  { to: "/", label: "Today", icon: <LayoutDashboard size={17} /> },
  { to: "/matches", label: "Matches", icon: <Sparkles size={17} />, count: "matches" },
  { to: "/reviews", label: "Review", icon: <FileCheck2 size={17} />, count: "review" },
  { to: "/questions", label: "Questions", icon: <MessageCircleQuestion size={17} />, count: "questions" },
  { to: "/applications", label: "Applications", icon: <Briefcase size={17} /> },
  { to: "/runs", label: "Runs", icon: <History size={17} /> },
  { to: "/reports", label: "Reports", icon: <BarChart3 size={17} /> },
  { to: "/profile", label: "Profile", icon: <UserRound size={17} /> },
  { to: "/settings", label: "Settings", icon: <SlidersHorizontal size={17} /> },
];

export function Shell() {
  const nav = useNav();
  const session = useSession();
  const path = useRouterState({ select: (s) => s.location.pathname });
  const level = useMotionLevel();
  const resume = useAction(() => "/resume", { refresh: [["today"]] });
  const prefs = usePrefs();
  const dark = themeFor(prefs) !== "light";
  const scroller = useRef<HTMLDivElement>(null);

  // The pinned header gets its line once content scrolls under it. (A new page starting at the top is the
  // router's job: scrollToTopSelectors.)
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const on = () => el.toggleAttribute("data-scrolled", el.scrollTop > 2);
    on();
    el.addEventListener("scroll", on, { passive: true });
    return () => el.removeEventListener("scroll", on);
  }, []);

  return (
    <div className="grid min-h-screen grid-cols-1 md:h-screen md:grid-cols-[232px_minmax(0,1fr)] md:overflow-hidden">
      <aside className="sticky top-0 z-20 flex flex-col gap-0.5 border-b border-side-border bg-side px-3 py-3 md:h-screen md:overflow-y-auto md:border-b-0 md:border-r md:py-[18px]">
        <div className="flex items-center gap-2.5 px-2.5 pb-2 text-[15px] font-semibold tracking-[-0.01em] text-side-fg md:pb-[18px]">
          <span className="grid size-[26px] place-items-center rounded-[7px] text-[13px]" style={{ background: "var(--logo-bg)", color: "var(--logo-fg)" }}>
            ✓
          </span>
          Job Agent
          <button
            className="ml-auto hidden items-center gap-1 rounded-md px-1.5 py-1 text-[11px] text-side-muted hover:bg-side-active md:flex"
            onClick={() => window.dispatchEvent(new CustomEvent("open-command"))}
            title="Command menu"
          >
            <Command size={12} />K
          </button>
        </div>
        <nav className="flex gap-0.5 overflow-x-auto md:flex-col">
          {NAV.map((n) => {
            const on = n.to === "/" ? path === "/" : path.startsWith(n.to);
            const count = n.count ? (nav.data?.[n.count] ?? 0) : 0;
            return (
              <Link
                key={n.to}
                to={n.to}
                className={cn(
                  "relative flex shrink-0 items-center gap-2.5 rounded-lg px-2.5 py-[7px] text-[14px] no-underline transition-colors",
                  on ? "font-medium text-text" : "text-side-fg hover:bg-side-active",
                )}
              >
                {on && (
                  <motion.span
                    layoutId="nav-on"
                    className="absolute inset-0 rounded-lg bg-side-active"
                    transition={level === "full" ? base : { duration: 0 }}
                  />
                )}
                <span className={cn("relative", on ? "text-accent" : "text-side-muted")}>{n.icon}</span>
                <span className="relative">{n.label}</span>
                {count > 0 && (
                  <span
                    className={cn(
                      "relative ml-auto rounded-pill px-1.5 text-[11.5px] font-medium leading-[1.6]",
                      n.count === "questions" ? "bg-warn-soft text-warn" : "bg-accent-soft text-accent-text",
                    )}
                  >
                    <NumberRoll value={count} />
                  </span>
                )}
              </Link>
            );
          })}
        </nav>

        <div className="mt-auto hidden flex-col gap-2.5 border-t border-side-border px-2.5 pt-3.5 text-[12px] text-side-muted md:flex">
          <AgentState />
          <span>user: {session.data?.user_id ?? "…"}</span>
        </div>
      </aside>

      <div ref={scroller} id="scroller" className="min-w-0 md:h-screen md:overflow-y-auto">
      <main className="relative w-full max-w-[1240px] px-5 pb-14 pt-6 md:px-9 md:pt-7">
        <AnimatePresence>
          {nav.data?.stopped && (
            <motion.div
              initial={{ opacity: 0, y: -8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -8 }}
              className="relative z-10 mb-4 flex items-center gap-3 rounded-card bg-bad-soft px-4 py-2.5 text-bad"
            >
              <Pause size={16} />
              <span className="flex-1">Paused: nothing runs until you resume (a running session stops before its next action).</span>
              <Button size="sm" onClick={() => resume.mutate()} busy={resume.isPending}>
                Resume
              </Button>
            </motion.div>
          )}
        </AnimatePresence>
        <motion.div
          key={path.split("/")[1] || "today"}
          initial={level === "full" ? { opacity: 0, y: 4 } : false}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.2 }}
          className="relative z-[1]"
        >
          <Outlet />
        </motion.div>
      </main>
      </div>
      <CommandMenu />
      <Toaster position="bottom-right" theme={dark ? "dark" : "light"} closeButton visibleToasts={4} />
    </div>
  );
}

function AgentState() {
  const nav = useNav();
  const d = nav.data;
  if (!d) return <span className="skeleton h-3 w-32" />;
  if (d.stopped)
    return (
      <span className="flex items-center gap-2 text-bad">
        <span className="size-2 rounded-full bg-[var(--bad-solid)]" /> Paused
      </span>
    );
  if (d.running && d.job)
    return (
      <Link to="/" className="flex items-center gap-2 text-side-fg no-underline">
        <span className="live-dot" /> {d.job.label}
        {d.job.queued ? <span className="text-side-muted">+{d.job.queued} queued</span> : null}
      </Link>
    );
  return (
    <span className="flex items-center gap-2">
      <span className="size-2 rounded-full bg-good" /> Idle
    </span>
  );
}
