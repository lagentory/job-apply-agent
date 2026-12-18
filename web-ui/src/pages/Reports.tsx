import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { Area, AreaChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Button, Card, Empty, PageHeader, Pill, Section, Segmented, Select, SkeletonRows, Table } from "@/components/ui";
import { get, qs } from "@/lib/api";
import { useAction } from "@/lib/hooks";
import { useMotionLevel } from "@/lib/motion";
import type { Reports } from "@/lib/types";
import { cn, money } from "@/lib/utils";

const verdictTone = (v: string) => (v === "PASS" ? "good" : v === "WARN" ? "warn" : "bad");

export function ReportsPage() {
  const { day, span } = useSearch({ from: "/reports" });
  const navigate = useNavigate({ from: "/reports" });
  const q = useQuery({
    queryKey: ["reports", day, span],
    queryFn: () => get<Reports>(`/reports${qs({ day, span })}`),
    placeholderData: (p) => p,
  });
  const level = useMotionLevel();
  const d = q.data;
  if (!d) return <SkeletonRows n={4} h="h-40" />;
  const isBench = d.day.startsWith("bench-");
  const chart = [...d.stats].reverse().map((r) => ({
    day: String(r.day).slice(5),
    Found: Number(r.found) || 0,
    Prepared: Number(r.prepared) || 0,
    Submitted: Number(r.submitted) || 0,
  }));
  const fmt = (k: string, v: number | string) => (k === "cost" ? money(Number(v)) : v);

  return (
    <>
      <PageHeader
        title="Reports"
        actions={
          <Segmented
            size="sm"
            value={String(span)}
            onChange={(v) => navigate({ search: (p) => ({ ...p, span: Number(v) }) })}
            options={[7, 14, 30].map((n) => ({ value: String(n), label: `${n} days` }))}
          />
        }
      />
      <h2 className="h2 mb-3">Per day</h2>
      <Card className="mb-3 h-[240px] pb-2 pl-1 pr-3 pt-3">
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={chart} margin={{ left: -18 }}>
            <defs>
              {(["border2", "accent", "good"] as const).map((c) => (
                <linearGradient key={c} id={`g-${c}`} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={`var(--${c})`} stopOpacity={0.35} />
                  <stop offset="100%" stopColor={`var(--${c})`} stopOpacity={0} />
                </linearGradient>
              ))}
            </defs>
            <CartesianGrid vertical={false} stroke="var(--border)" />
            <XAxis dataKey="day" tickLine={false} axisLine={false} tick={{ fill: "var(--muted)", fontSize: 12 }} />
            <YAxis allowDecimals={false} tickLine={false} axisLine={false} tick={{ fill: "var(--muted)", fontSize: 12 }} />
            <Tooltip contentStyle={{ background: "var(--surface)", border: "1px solid var(--border2)", borderRadius: 8, fontSize: 12.5 }} />
            <Legend iconType="circle" iconSize={7} wrapperStyle={{ fontSize: 12 }} />
            <Area type="monotone" dataKey="Found" stroke="var(--border2)" fill="url(#g-border2)" isAnimationActive={level === "full"} />
            <Area type="monotone" dataKey="Prepared" stroke="var(--accent)" fill="url(#g-accent)" isAnimationActive={level === "full"} />
            <Area type="monotone" dataKey="Submitted" stroke="var(--good)" fill="url(#g-good)" isAnimationActive={level === "full"} />
          </AreaChart>
        </ResponsiveContainer>
      </Card>
      <Table head={["Day", ...d.cols.map(([, l]) => l)]}>
        {d.stats.map((r) => (
          <tr key={String(r.day)}>
            <td className="whitespace-nowrap">
              {d.days.includes(String(r.day)) ? (
                <Link to="/reports" search={{ day: String(r.day), span }}>
                  {String(r.day)}
                </Link>
              ) : (
                String(r.day)
              )}
            </td>
            {d.cols.map(([k]) => (
              <td key={k} className={cn("num text-right", !Number(r[k]) && "text-muted")}>
                {fmt(k, r[k])}
              </td>
            ))}
          </tr>
        ))}
        <tr className="font-semibold">
          <td>Total</td>
          {d.cols.map(([k]) => (
            <td key={k} className="num text-right">
              {fmt(k, d.totals[k] ?? 0)}
            </td>
          ))}
        </tr>
      </Table>
      <p className="mt-2 text-[13px] text-muted">
        Found: new jobs saved by search. Skipped: filtered by your rules, skipped by the Matcher, or closed when being prepared.
        Prepared: sent to Review. Approved / Declined: your decisions. Submitted: applications sent. Each is counted on the day it
        happened, in your time zone.
      </p>

      {d.targets.length > 0 && (
        <Section title="By job target" aside="jobs found in the period, where they stand now">
          <Table head={["Target", "Found", "Skipped", "Needs your call", "In Review", "Submitted"]}>
            {d.targets.map((t) => (
              <tr key={t.target}>
                <td>{t.target}</td>
                {(["found", "skipped", "needs_call", "in_review", "submitted"] as const).map((k) => (
                  <td key={k} className="num text-right">
                    {t[k] || 0}
                  </td>
                ))}
              </tr>
            ))}
          </Table>
        </Section>
      )}

      <Section
        title={isBench ? "Bench report" : "Daily reports"}
        aside={
          !isBench &&
          d.days.length > 0 && (
            <Select value={d.day} onChange={(e) => navigate({ search: (p) => ({ ...p, day: e.target.value }) })} className="h-8 text-[13px]" aria-label="Day">
              {d.days.map((x) => (
                <option key={x}>{x}</option>
              ))}
            </Select>
          )
        }
      >
        {d.body ? (
          <Card className="prose-report text-[14px]">
            <div dangerouslySetInnerHTML={{ __html: d.body }} />
          </Card>
        ) : (
          <Empty>{d.days.length ? `No report for ${d.day}.` : "No reports yet. The daily run writes one each day."}</Empty>
        )}
      </Section>

      <Section title="Eval bench">
        {d.gate && (
          <Card className="mb-3 text-[13.5px]">
            <div className="flex flex-wrap items-center gap-2">
              <b className="font-medium">Safety gate</b> <Pill tone={verdictTone(d.gate.verdict)}>{d.gate.verdict}</Pill>
              <span className="text-muted">
                checked {d.gate.checked_at.replace("T", " ").slice(0, 16)},{" "}
                {d.gate.changed[0] === "first check" ? "first check" : `after a change to ${d.gate.changed.join(", ")}`}
                {d.gate.report && (
                  <>
                    {" "}
                    · <Link to="/reports" search={{ day: d.gate.report.replace(/\.md$/, ""), span }}>report</Link>
                  </>
                )}
              </span>
            </div>
            {d.gate.blocks_submits && (
              <div className="mt-1 text-bad">
                Nothing is submitted until it passes. {d.gate.failed.map((f) => <div key={f}>{f}</div>)}
              </div>
            )}
            <div className="mt-1 text-[13px] text-muted">
              The safety suite runs again before the next apply run whenever the code, settings, models or active programs change.
            </div>
          </Card>
        )}
        {d.benches.length ? (
          <Card className="flex flex-col gap-1">
            {d.benches.slice(0, 12).map((b) => (
              <div key={b.name} className="flex items-center gap-2">
                <Link to="/reports" search={{ day: b.name, span }}>
                  {b.when}
                </Link>
                <Pill tone={verdictTone(b.verdict)}>{b.verdict}</Pill>
              </div>
            ))}
          </Card>
        ) : (
          <Empty>No bench runs yet. jobagent bench run scores the models, the safety checks and retrieval.</Empty>
        )}
        <MlflowCard m={d.mlflow} />
      </Section>
    </>
  );
}

/** Where the optimizer and bench history lives in MLflow (docs/workflow/18-mlflow-plan.md). Hidden while it's off. */
function MlflowCard({ m }: { m: Reports["mlflow"] }) {
  const start = useAction(() => "/mlflow/start", { refresh: [["reports"]] });
  if (!m?.enabled) return null;
  return (
    <Card className="mt-3 flex flex-wrap items-center gap-3 text-[13.5px]">
      <div className="min-w-0 flex-1">
        <b className="font-medium">MLflow</b>{" "}
        {!m.installed ? (
          <Pill tone="bad">not in this build</Pill>
        ) : m.running ? (
          <Pill tone="good">viewer running</Pill>
        ) : (
          <Pill>viewer stopped</Pill>
        )}
        <div className="mt-1 text-[13px] text-muted">
          {m.installed
            ? "Every optimizer and bench run, with scores over time. In the viewer, pick Model training at the top left."
            : "Logging is on, but MLflow isn't installed. Rebuild with the mlflow extra (see the user manual)."}
        </div>
      </div>
      {m.installed &&
        (m.running ? (
          <a className="shrink-0" href={m.url} target="_blank" rel="noreferrer">
            Open MLflow ↗
          </a>
        ) : (
          <Button size="sm" busy={start.isPending} onClick={() => start.mutate()}>
            Start viewer
          </Button>
        ))}
    </Card>
  );
}
