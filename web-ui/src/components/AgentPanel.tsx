import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  Bot,
  Hourglass,
  Pause,
  Search,
  Send,
  Sparkles,
  Target,
  UserRound,
  Wand2,
  Wrench,
} from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { Button, Card, Pill, Section } from "@/components/ui";
import { get } from "@/lib/api";
import { useAction } from "@/lib/hooks";
import { ease, useMotionLevel } from "@/lib/motion";
import { cn, local, money } from "@/lib/utils";

function hhmm(at: string): string {
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(at) ? at : at + "Z");
  return Number.isNaN(d.getTime())
    ? at
    : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

type Decision = {
  id: number;
  at: string;
  action: string;
  reason: string;
  target: string | null;
  ended_at: string | null;
  result: string | null;
  detail: Record<string, unknown>;
  cost_usd: number;
};

export type AgentStatus = {
  enabled: boolean;
  goal?: { sent: number; cap: number };
  spend?: { spent: number; budget: number; reserve: number };
  searches?: { today: number; max: number };
  hours?: string;
  now?: { action: string; reason: string } | null;
  last?: { action: string; reason: string; at: string } | null;
  waiting_on_you?: boolean;
  next_at?: string | null;
  decisions?: Decision[];
};

const LABEL: Record<string, string> = {
  send: "Sending approved",
  match: "Matching new jobs",
  prepare: "Preparing for Review",
  retry: "Retrying failed",
  search: "Searching",
  learn: "Learning",
  paused: "Paused",
  outside_hours: "Outside hours",
  daily_run: "Daily run going",
  busy: "Your request first",
  needs_you: "LinkedIn needs you",
  chrome: "Chrome not reachable",
  goal_met: "Goal met",
  budget: "Budget spent",
  wait_you: "Waiting for you",
  exhausted: "Out of jobs",
  idle: "Idle",
  off: "Off",
  setup: "Set your models",
  cooldown: "LinkedIn pause",
};

const ICON: Record<string, typeof Bot> = {
  send: Send,
  match: Sparkles,
  prepare: Wand2,
  retry: Wrench,
  search: Search,
  learn: Sparkles,
  paused: Pause,
  needs_you: UserRound,
  chrome: UserRound,
  wait_you: UserRound,
  setup: UserRound,
  goal_met: Target,
  cooldown: Hourglass,
};

const RESULT_TONE: Record<string, "good" | "bad" | "warn" | "plain" | "info"> =
  {
    ok: "good",
    failed: "bad",
    needs_you: "warn",
    cooling: "info",
    no_progress: "warn",
    skipped: "plain",
  };

export function AgentPanel() {
  const level = useMotionLevel();
  const q = useQuery({
    queryKey: ["agent"],
    queryFn: () => get<AgentStatus>("/agent"),
    refetchInterval: (query) => (query.state.data?.now ? 4000 : 20000),
  });
  const step = useAction(() => "/agent/step", { refresh: [["agent"]] });
  const a = q.data;
  if (!a) return null;
  if (!a.enabled) {
    return (
      <Section title="Agent">
        <Card className="text-muted">
          The agent loop is off: only the daily run and the Review refill work.{" "}
          <Link to="/settings/$page" params={{ page: "general" }}>
            Turn on Work all day in Settings
          </Link>
          .
        </Card>
      </Section>
    );
  }
  const goal = a.goal!;
  const spend = a.spend!;
  const active = a.now ?? a.last;
  const working = !!a.now;
  const Icon = (active && ICON[active.action]) || (working ? Bot : Hourglass);
  const done = (a.decisions ?? []).filter((d) => d.result !== "wait");
  return (
    <Section
      title="Agent"
      aside={
        <span className="text-[13px] text-muted">
          Goal: {goal.cap} sent today under {money(spend.budget)} · works{" "}
          {a.hours}
        </span>
      }
    >
      <Card>
        <div className="grid gap-4 md:grid-cols-[1fr_auto]">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2.5">
              <span
                className={cn(
                  "grid size-8 place-items-center rounded-full",
                  working
                    ? "bg-accent-soft text-accent-text"
                    : a.waiting_on_you
                      ? "bg-warn-soft text-warn"
                      : "bg-surface2 text-muted",
                )}
              >
                <Icon size={16} />
              </span>
              <span className="font-medium">
                {active ? (LABEL[active.action] ?? active.action) : "Starting"}
              </span>
              {working && (
                <Pill tone="info">
                  <span className="live-dot !size-1.5" /> working
                </Pill>
              )}
              {!working && a.waiting_on_you && (
                <Pill tone="warn">your move</Pill>
              )}
            </div>
            <AnimatePresence mode="wait" initial={false}>
              <motion.p
                key={active?.reason ?? ""}
                className="mt-2 text-[14px]"
                initial={level === "off" ? false : { opacity: 0, y: 4 }}
                animate={{ opacity: 1, y: 0 }}
                exit={level === "off" ? undefined : { opacity: 0, y: -4 }}
                transition={{ duration: 0.18, ease }}
              >
                {active?.reason ??
                  "The agent takes its first look a couple of minutes after the app starts."}
              </motion.p>
            </AnimatePresence>
            {!working && active?.action === "exhausted" && (
              <p className="mt-1 text-[13px]">
                To find more:{" "}
                <Link to="/profile/targets">
                  add titles or places to your job targets
                </Link>
                , or raise "Extra searches per day" in{" "}
                <Link to="/settings/$page" params={{ page: "agent" }}>
                  Settings → Agent
                </Link>
                .
              </p>
            )}
            {!working && a.next_at && (
              <p className="mt-1 text-[13px] text-muted">
                Next look: {local(a.next_at)}
              </p>
            )}
          </div>
          <div className="flex flex-col items-start gap-2 md:items-end">
            <div className="text-[13px] text-muted">
              <b className="text-text">
                {goal.sent} / {goal.cap}
              </b>{" "}
              sent · <b className="text-text">{money(spend.spent)}</b> of{" "}
              {money(spend.budget)} · searches{" "}
              <b className="text-text">
                {a.searches!.today} / {a.searches!.max}
              </b>
            </div>
            <Button
              onClick={() => step.mutate()}
              busy={step.isPending}
              disabled={working}
            >
              Take next step now
            </Button>
          </div>
        </div>
        {done.length > 0 && (
          <div className="mt-4 border-t border-border pt-3">
            <div className="mb-2 text-[12px] font-medium uppercase tracking-wide text-muted">
              Today's decisions
            </div>
            <ol className="max-h-72 space-y-1.5 overflow-y-auto pr-1">
              {done.map((d) => (
                <li
                  key={d.id}
                  className="grid grid-cols-[64px_150px_1fr_auto] items-baseline gap-2 text-[13px]"
                >
                  <span className="tabular-nums text-muted">{hhmm(d.at)}</span>
                  <span className="truncate font-medium">
                    {LABEL[d.action] ?? d.action}
                  </span>
                  <span
                    className="min-w-0 truncate text-muted"
                    title={d.reason}
                  >
                    {d.reason}
                  </span>
                  <span className="flex items-center gap-1.5">
                    {d.result ? (
                      <Pill tone={RESULT_TONE[d.result] ?? "plain"}>
                        {d.result.replace("_", " ")}
                      </Pill>
                    ) : (
                      <Pill tone="info">running</Pill>
                    )}
                    {d.cost_usd > 0 && (
                      <span className="tabular-nums text-muted">
                        {money(d.cost_usd, 3)}
                      </span>
                    )}
                  </span>
                </li>
              ))}
            </ol>
          </div>
        )}
      </Card>
    </Section>
  );
}
