import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { Check, CheckCircle2, CircleDashed, X } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useMemo, useRef } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { AgentPanel } from "@/components/AgentPanel";
import {
  Button,
  Card,
  Empty,
  InlineConfirm,
  PageHeader,
  Pill,
  Section,
  SkeletonRows,
  Table,
  toneOf,
} from "@/components/ui";
import { get } from "@/lib/api";
import { useAction, useNav, useSession } from "@/lib/hooks";
import { ease, NumberRoll, useMotionLevel } from "@/lib/motion";
import type { RunJob, Today } from "@/lib/types";
import { ago, cn, local, money } from "@/lib/utils";

/** A run's message without the long page address and the "LinkedIn needs you" prefix. */
const plainMessage = (m: string) =>
  m
    .replace(/^LinkedIn needs you:\s*/, "")
    .replace(/^rate_limited:\s*/, "LinkedIn asked to slow down: ")
    .replace(/\s*\(https?:[^)]*\)?/g, "");

export function TodayPage() {
  const nav = useNav();
  const running = !!nav.data?.running;
  const q = useQuery({
    queryKey: ["today"],
    queryFn: () => get<Today>("/today"),
    refetchInterval: running ? 3000 : 30000,
  });
  const session = useSession();
  const refresh = [["today"]];
  const send = useAction(() => "/run/submit", { refresh });
  const daily = useAction(() => "/run/daily", { refresh });
  const pause = useAction(() => "/pause", { refresh });
  const resume = useAction(() => "/resume", { refresh });

  if (!q.data) return <TodaySkeleton />;
  const { t, week } = q.data;
  const job = q.data.job;
  const busy = !!job?.running;
  const lr = t.last_run;
  const cls = session.data?.status_class ?? {};

  return (
    <>
      <PageHeader
        title={
          <>
            Today{" "}
            <span className="ml-1.5 font-sans text-[15px] font-normal not-italic tracking-normal text-muted">
              {t.day}
            </span>
          </>
        }
        actions={
          <>
            <InlineConfirm
              variant="primary"
              label={`Send approved now (${t.approved})`}
              question={`Send ${t.approved} approved application(s)? Each goes only if the form still matches.`}
              yes="Yes, send"
              disabled={busy || t.stopped || !t.approved}
              busy={send.isPending}
              onConfirm={() => send.mutate()}
            />
            <InlineConfirm
              label="Run daily now"
              question="Find, match, send approved and prepare new reviews?"
              yes="Yes, start"
              disabled={busy || t.stopped}
              busy={daily.isPending}
              onConfirm={() => daily.mutate()}
            />
            {t.stopped ? (
              <Button onClick={() => resume.mutate()} busy={resume.isPending}>
                Resume
              </Button>
            ) : (
              <Button
                variant="danger"
                onClick={() => pause.mutate()}
                busy={pause.isPending}
              >
                Pause
              </Button>
            )}
          </>
        }
      />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
        <Tile
          to="/applications"
          search={{ status: "SUBMITTED" }}
          label="sent today"
          tone="good"
        >
          <NumberRoll value={t.sent} />
          <span className="text-[16px] text-muted"> / {t.cap}</span>
          <Meter value={t.sent} max={t.cap} tone="good" />
        </Tile>
        <Tile to="/reviews" label="to review" tone="info">
          <NumberRoll value={t.to_review} />
        </Tile>
        <Tile
          to="/reviews"
          search={{ status: "approved" }}
          label="approved, waiting to send"
        >
          <NumberRoll value={t.approved} />
        </Tile>
        <Tile
          to="/questions"
          label="questions for you"
          tone={t.questions ? "warn" : undefined}
        >
          <NumberRoll value={t.questions} />
        </Tile>
        <Tile
          to="/matches"
          label={`good jobs in stock · about ${t.stock.days} day${t.stock.days === 1 ? "" : "s"}`}
        >
          <NumberRoll value={t.stock.waiting} />
          {t.stock.target > 0 && (
            <span className="text-[16px] text-muted"> / {t.stock.target}</span>
          )}
          {t.stock.target > 0 && (
            <Meter
              value={Math.min(t.stock.waiting, t.stock.target)}
              max={t.stock.target}
              tone="info"
            />
          )}
        </Tile>
        <Tile label={`model spend of ${money(t.budget)}`}>
          <NumberRoll value={t.spend} format={(n) => money(n)} />
          <Meter
            value={t.spend}
            max={t.budget || 1}
            tone={t.spend > t.budget * 0.8 ? "warn" : "info"}
          />
        </Tile>
      </div>
      <p className="mt-2.5 text-[13px] text-muted">
        Sending uses Job Agent Chrome: keep it open and signed in to LinkedIn.
        Nothing is sent without an approval:{" "}
        {t.auto_approve_above
          ? `yours, or automatic for jobs scoring above ${t.auto_approve_above} with nothing flagged to check`
          : "yours"}
        . The daily cap ({t.cap}) still applies.
      </p>

      <AgentPanel />

      {job && (
        <Section title="Run">
          <RunPanel job={job} />
        </Section>
      )}

      <div className="grid gap-x-6 lg:grid-cols-2">
        <Section title="Daily run">
          <Card>
            {lr ? (
              <>
                <div className="flex flex-wrap items-center gap-2">
                  Last:{" "}
                  <Pill
                    tone={lr.worked_again_at ? "plain" : toneOf(cls[lr.status])}
                  >
                    {lr.status}
                  </Pill>
                  <span className="text-muted">
                    {local(lr.started_at)} · {money(lr.cost_usd, 3)}
                  </span>
                </div>
                {lr.stats.browser && (
                  <div className="mt-1 text-[13px] text-muted">
                    Browser: {lr.stats.browser}
                    {lr.stats.message
                      ? ` · ${plainMessage(lr.stats.message)}`
                      : ""}
                  </div>
                )}
                {lr.status === "blocked" && !lr.worked_again_at && (
                  <div className="mt-1 text-[13px] text-warn">
                    The agent tries again by itself. If LinkedIn asks you to
                    sign in or solve a check, do it in Job Agent Chrome.
                  </div>
                )}
                {lr.worked_again_at && (
                  <div className="mt-1 flex items-center gap-1.5 text-[13px] text-good">
                    <CheckCircle2 size={14} /> LinkedIn worked again at{" "}
                    {local(lr.worked_again_at)}; nothing to fix.
                  </div>
                )}
                {lr.stats.steps && <Timeline steps={lr.stats.steps} />}
              </>
            ) : (
              <div className="text-muted">
                No daily run yet. It runs by itself when{" "}
                <code>jobagent worker</code> runs, or start it above.
              </div>
            )}
            <div className="mt-3 text-[13px] text-muted">
              Next:{" "}
              {new Date(t.next_run).toLocaleString(undefined, {
                weekday: "short",
                month: "short",
                day: "numeric",
                hour: "2-digit",
                minute: "2-digit",
              })}{" "}
              · {t.daily.at} {t.daily.weekdays_only ? "weekdays" : "every day"}
            </div>
          </Card>
        </Section>
        <Section title="Last 7 days" aside="found vs. prepared vs. sent">
          <Card className="h-[232px] pb-2 pl-1 pr-3 pt-3">
            <WeekChart week={week} />
          </Card>
        </Section>
      </div>

      <Section title="Jobs by status">
        <Card className="flex flex-wrap gap-1.5">
          {Object.entries(t.jobs).length ? (
            Object.entries(t.jobs)
              .sort()
              .map(([k, v]) => (
                <Pill key={k} tone={toneOf(cls[k])}>
                  {(session.data?.status_names[k] ?? k).toLowerCase()}{" "}
                  <span className="num">{v}</span>
                </Pill>
              ))
          ) : (
            <span className="text-muted">No jobs yet.</span>
          )}
        </Card>
      </Section>

      <Section title="Today's applications">
        {t.attempts.length ? (
          <Table head={["Job", "Result", "Mode", "Time"]}>
            {t.attempts.map((a, i) => (
              <tr key={`${a.job_id}-${i}`}>
                <td>
                  <span className="font-medium">{a.title}</span>{" "}
                  <span className="text-muted">· {a.company}</span>
                  {a.found_at && (
                    <div className="text-[12.5px] text-muted">
                      found {ago(a.found_at)}
                    </div>
                  )}
                </td>
                <td>
                  <Pill tone={toneOf(cls[a.status])}>
                    {session.data?.status_names[a.status] ?? a.status}
                  </Pill>{" "}
                  <span className="text-[13px] text-muted">{a.reason}</span>
                </td>
                <td className="text-text2">{a.mode}</td>
                <td className="whitespace-nowrap text-muted">
                  {local(a.submitted_at || a.at)}
                </td>
              </tr>
            ))}
          </Table>
        ) : (
          <Empty>Nothing yet today.</Empty>
        )}
      </Section>
    </>
  );
}

function Tile({
  to,
  search,
  label,
  tone,
  children,
}: {
  to?: string;
  search?: Record<string, string>;
  label: string;
  tone?: "good" | "info" | "warn";
  children: React.ReactNode;
}) {
  const body = (
    <>
      <div
        className={cn(
          "h1 !text-[28px] leading-[1.15]",
          tone === "good" && "text-good",
          tone === "info" && "text-accent-text",
          tone === "warn" && "text-warn",
        )}
      >
        {children}
      </div>
      <div className="mt-1 text-[13px] text-muted">{label}</div>
    </>
  );
  const cls =
    "block rounded-card border border-border bg-surface px-[18px] py-4 text-text no-underline shadow-[var(--shadow)] transition-colors";
  return to ? (
    <Link
      to={to}
      search={search as never}
      className={cn(cls, "hover:border-border2")}
    >
      {body}
    </Link>
  ) : (
    <div className={cls}>{body}</div>
  );
}

function Meter({
  value,
  max,
  tone,
}: {
  value: number;
  max: number;
  tone: "good" | "info" | "warn";
}) {
  const pct = Math.max(0, Math.min(1, value / (max || 1)));
  return (
    <div className="mt-2.5 h-1.5 overflow-hidden rounded-full bg-surface2">
      <motion.div
        className="h-full rounded-full"
        style={{
          background:
            tone === "good"
              ? "var(--good)"
              : tone === "warn"
                ? "var(--warn)"
                : "var(--accent)",
        }}
        initial={{ width: 0 }}
        animate={{ width: `${pct * 100}%` }}
        transition={{ duration: 0.7, ease }}
      />
    </div>
  );
}

export function RunPanel({ job }: { job: RunJob }) {
  const lines = useMemo(() => job.tail.split("\n").filter(Boolean), [job.tail]);
  const box = useRef<HTMLDivElement>(null);
  const level = useMotionLevel();
  useEffect(() => {
    box.current?.scrollTo({
      top: box.current.scrollHeight,
      behavior: level === "full" ? "smooth" : "auto",
    });
  }, [lines.length, level]);
  return (
    <Card>
      <div className="mb-2.5 flex flex-wrap items-center gap-2.5">
        <span className="font-medium">{job.label}</span>
        {job.running ? (
          <Pill tone="info">
            <span className="live-dot !size-1.5" /> running
          </Pill>
        ) : job.returncode === 0 ? (
          <Pill tone="good">finished</Pill>
        ) : job.returncode === 2 ? (
          <Pill tone="bad">LinkedIn needs you</Pill>
        ) : job.returncode === 3 ? (
          <Pill tone="info">LinkedIn asked for a pause</Pill>
        ) : (
          <Pill tone="bad">failed (exit {job.returncode})</Pill>
        )}
        <span className="text-[13px] text-muted">
          since {local(job.started_at)}
        </span>
        {job.queued > 0 && (
          <span className="text-[13px] text-muted">
            · {job.queued} more queued
          </span>
        )}
      </div>
      {lines.length > 0 && (
        <div ref={box} className="log" aria-live="polite">
          <AnimatePresence initial={false}>
            {lines.map((l, i) => (
              <motion.div
                key={`${lines.length - i}-${l}`}
                initial={{ opacity: 0, x: -6 }}
                animate={{ opacity: 1, x: 0 }}
                transition={{ duration: 0.18 }}
              >
                {l}
              </motion.div>
            ))}
          </AnimatePresence>
        </div>
      )}
      <div className="mt-1.5 text-[12px] text-muted">log: {job.log}</div>
    </Card>
  );
}

function Timeline({
  steps,
}: {
  steps: { name: string; status: string; detail: string }[];
}) {
  return (
    <ol className="mt-3 flex flex-col">
      {steps.map((s, i) => {
        const ok = s.status === "done";
        const bad = ["failed", "blocked", "error"].includes(s.status);
        return (
          <motion.li
            key={s.name}
            initial={{ opacity: 0, y: 4 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: i * 0.05, duration: 0.2 }}
            className="relative flex gap-3 pb-3 last:pb-0"
          >
            {i < steps.length - 1 && (
              <span className="absolute left-[9px] top-5 h-[calc(100%-14px)] w-px bg-border" />
            )}
            <span
              className={cn(
                "relative mt-0.5 grid size-[19px] shrink-0 place-items-center rounded-full",
                ok
                  ? "bg-good-soft text-good"
                  : bad
                    ? "bg-bad-soft text-bad"
                    : "bg-surface2 text-muted",
              )}
            >
              {ok ? (
                <Check size={12} />
              ) : bad ? (
                <X size={12} />
              ) : (
                <CircleDashed size={12} />
              )}
            </span>
            <div className="min-w-0">
              <span className="font-medium">{s.name}</span>{" "}
              <span className="text-[12.5px] text-muted">{s.status}</span>
              {s.detail && (
                <div className="text-[13px] text-muted">{s.detail}</div>
              )}
            </div>
          </motion.li>
        );
      })}
    </ol>
  );
}

function WeekChart({ week }: { week: Today["week"] }) {
  const level = useMotionLevel();
  const data = [...week].reverse().map((d) => ({
    day: new Date(d.day + "T12:00:00").toLocaleDateString(undefined, {
      weekday: "short",
    }),
    Found: Number(d.found) || 0,
    Prepared: Number(d.prepared) || 0,
    Sent: Number(d.submitted) || 0,
  }));
  return (
    <ResponsiveContainer width="100%" height="100%">
      <BarChart data={data} barGap={2} margin={{ left: -18 }}>
        <CartesianGrid vertical={false} stroke="var(--border)" />
        <XAxis
          dataKey="day"
          tickLine={false}
          axisLine={false}
          tick={{ fill: "var(--muted)", fontSize: 12 }}
        />
        <YAxis
          allowDecimals={false}
          tickLine={false}
          axisLine={false}
          tick={{ fill: "var(--muted)", fontSize: 12 }}
        />
        <Tooltip
          cursor={{ fill: "var(--surface2)" }}
          contentStyle={{
            background: "var(--surface)",
            border: "1px solid var(--border2)",
            borderRadius: 8,
            fontSize: 12.5,
          }}
          labelStyle={{ color: "var(--text)" }}
        />
        <Legend
          iconType="circle"
          iconSize={7}
          wrapperStyle={{ fontSize: 12, color: "var(--muted)" }}
        />
        <Bar
          dataKey="Found"
          fill="var(--border2)"
          radius={[3, 3, 0, 0]}
          isAnimationActive={level === "full"}
        />
        <Bar
          dataKey="Prepared"
          fill="var(--accent)"
          radius={[3, 3, 0, 0]}
          isAnimationActive={level === "full"}
        />
        <Bar
          dataKey="Sent"
          fill="var(--good)"
          radius={[3, 3, 0, 0]}
          isAnimationActive={level === "full"}
        />
      </BarChart>
    </ResponsiveContainer>
  );
}

function TodaySkeleton() {
  return (
    <>
      <div className="skeleton mb-6 h-9 w-48" />
      <div className="mb-8 grid grid-cols-2 gap-3 lg:grid-cols-5">
        {[0, 1, 2, 3, 4].map((i) => (
          <div key={i} className="skeleton h-[92px] rounded-card" />
        ))}
      </div>
      <SkeletonRows n={3} />
    </>
  );
}
