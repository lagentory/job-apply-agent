import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearch } from "@tanstack/react-router";
import { ArrowLeft, ExternalLink, Search } from "lucide-react";
import { motion } from "motion/react";
import { useEffect, useState } from "react";
import { Card, Empty, Input, PageHeader, Pill, Section, Select, SkeletonRows, Table, toneOf } from "@/components/ui";
import { get, qs } from "@/lib/api";
import { useSession } from "@/lib/hooks";
import type { AppDetail, AppRow } from "@/lib/types";
import { ago, cn, local, money, plural } from "@/lib/utils";

export function ApplicationsPage() {
  const { status, q, every } = useSearch({ from: "/applications" });
  const navigate = useNavigate({ from: "/applications" });
  const [text, setText] = useState(q);
  useEffect(() => setText(q), [q]);
  useEffect(() => {
    const t = setTimeout(() => text !== q && navigate({ search: (p) => ({ ...p, q: text }), replace: true }), 300);
    return () => clearTimeout(t);
  }, [text, q, navigate]);
  const data = useQuery({
    queryKey: ["applications", status, q, every],
    queryFn: () => get<{ rows: AppRow[]; statuses: string[] }>(`/applications${qs({ status, q, every: every ? 1 : undefined })}`),
    placeholderData: (prev) => prev,
  });
  const session = useSession();
  const names = session.data?.status_names ?? {};
  const cls = session.data?.status_class ?? {};
  const rows = data.data?.rows;

  return (
    <>
      <PageHeader
        title="Applications"
        sub={
          every
            ? "Every attempt, newest first, with the result it had then."
            : "One row per job: its status now and its latest attempt. Applied by you = LinkedIn lists it as applied, but not by the agent."
        }
      >
        <div className="flex flex-wrap items-center gap-2">
          <Select value={status} onChange={(e) => navigate({ search: (p) => ({ ...p, status: e.target.value }) })} className="h-8 text-[13px]" aria-label="Status">
            <option value="">{every ? "all results" : "any status"}</option>
            {(data.data?.statuses ?? []).map((s) => (
              <option key={s} value={s}>
                {names[s] ?? s.toLowerCase()}
              </option>
            ))}
          </Select>
          <div className="relative">
            <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-muted" />
            <Input value={text} onChange={(e) => setText(e.target.value)} placeholder="title, company or job id" className="h-8 w-[260px] pl-8 text-[13px]" />
          </div>
          <label className="flex items-center gap-1.5 text-[13px] text-muted">
            <input type="checkbox" checked={every} onChange={(e) => navigate({ search: (p) => ({ ...p, every: e.target.checked }) })} /> every attempt
          </label>
          {rows && <span className="ml-auto text-[13px] text-muted">{plural(rows.length, "row")}</span>}
        </div>
      </PageHeader>
      {!rows ? (
        <SkeletonRows n={6} h="h-12" />
      ) : rows.length === 0 ? (
        <Empty>No applications match.</Empty>
      ) : (
        <Table head={["Job", ...(every ? [] : ["Now"]), every ? "Result" : "Latest attempt", "Mode", "Started", "Sent"]} className={cn(data.isPlaceholderData && "opacity-60")}>
          {rows.map((a) => (
            <tr key={a.id}>
              <td>
                <Link to="/applications/$id" params={{ id: a.id }} className="font-medium">
                  {a.title || a.job_id}
                </Link>{" "}
                <span className="text-muted">· {a.company}</span>
                {a.found_at && <div className="text-[12px] text-muted">found {ago(a.found_at)}</div>}
              </td>
              {!every && (
                <td className="whitespace-nowrap">
                  <Pill tone={toneOf(cls[a.now])}>{names[a.now] ?? a.now.toLowerCase()}</Pill>{" "}
                  {a.now === "AWAITING_APPROVAL" && (
                    <Link to="/reviews" search={{ status: "pending" }} className="text-[13px]">
                      review
                    </Link>
                  )}
                  {(a.now === "WAITING_FOR_USER" || a.now === "ANSWERED") && (
                    <Link to="/questions" className="text-[13px]">
                      {a.now === "WAITING_FOR_USER" ? "answer" : "prepare"}
                    </Link>
                  )}
                </td>
              )}
              <td>
                {(every || a.status !== a.now) && <Pill tone={toneOf(cls[a.status])}>{names[a.status] ?? a.status.toLowerCase()}</Pill>}{" "}
                <span className="text-[13px] text-muted">{a.reason.slice(0, 110)}</span>
              </td>
              <td className="text-text2">{a.mode}</td>
              <td className="whitespace-nowrap text-muted">{local(a.started_at)}</td>
              <td className="whitespace-nowrap text-muted">{local(a.submitted_at)}</td>
            </tr>
          ))}
        </Table>
      )}
    </>
  );
}

export function ApplicationPage() {
  const { id } = useParams({ from: "/applications/$id" });
  const q = useQuery({ queryKey: ["application", id], queryFn: () => get<AppDetail>(`/applications/${id}`) });
  const session = useSession();
  if (q.isError) return <Empty>That application doesn't exist. <Link to="/applications" search={{ status: "", q: "", every: false }}>Back</Link></Empty>;
  if (!q.data) return <SkeletonRows n={4} h="h-24" />;
  const { a, steps, trip } = q.data;
  const cls = session.data?.status_class ?? {};
  const s = (ms: number) => `${(ms / 1000).toFixed(0)} s`;
  const maxMs = Math.max(1, ...steps.map((x) => x.ms_total));
  return (
    <>
      <Link to="/applications" search={{ status: "", q: "", every: false }} className="mb-3 inline-flex items-center gap-1 text-[13px] text-muted no-underline hover:text-text">
        <ArrowLeft size={14} /> Applications
      </Link>
      <PageHeader
        title={
          <>
            {a.title || a.job_id} <span className="font-sans text-[15px] font-normal not-italic tracking-normal text-muted">· {a.company}</span>
          </>
        }
      />
      <Card className="flex flex-col gap-1 text-[13.5px]">
        <div className="flex flex-wrap items-center gap-2">
          <Pill tone={toneOf(cls[a.status])}>{a.status}</Pill> {a.reason}
        </div>
        <div className="text-muted">
          mode {a.mode} · started {local(a.started_at)}
          {a.submitted_at && ` · sent ${local(a.submitted_at)}`}
        </div>
        {a.url && (
          <a href={a.url} target="_blank" rel="noreferrer" className="inline-flex w-fit items-center gap-1">
            Open the job on LinkedIn <ExternalLink size={13} />
          </a>
        )}
        {a.resume_path && <div>Resume: {a.resume_path}</div>}
      </Card>

      {trip && (
        <Section title="Steps">
          <Card>
            <div className="mb-3 flex flex-wrap gap-x-4 gap-y-1 text-[13.5px]">
              <span>
                <b className="num">{trip.steps}</b> steps · <b className="num">{trip.pages}</b> {trip.pages === 1 ? "page" : "pages"}
              </span>
              <span>
                <b className="num">{s(trip.ms_total)}</b>{" "}
                <span className="text-muted">
                  ({s(trip.ms_total - trip.ms_pacing)} work, {s(trip.ms_pacing)} deliberate pauses)
                </span>
              </span>
              <span>
                {plural(trip.model_calls, "model call")}, {money(trip.cost_usd, 4)}
              </span>
              <span>
                filled {trip.filled} ({trip.from_memory} from your answers, {trip.from_model} by the model) · {trip.asked} for you
              </span>
              {trip.retries > 0 && <span className="text-warn">{plural(trip.retries, "retry", "retries")}</span>}
              {trip.wasted > 0 && <span className="text-warn">{plural(trip.wasted, "repeated page")}</span>}
            </div>
            <div className="flex flex-col gap-1">
              {steps.map((r, i) => {
                const bad = r.outcome.startsWith("error") || ["failed", "stuck"].includes(r.outcome);
                const warn = ["form_error", "waiting_for_user"].includes(r.outcome);
                return (
                  <motion.div
                    key={r.seq}
                    initial={{ opacity: 0, x: -6 }}
                    animate={{ opacity: 1, x: 0 }}
                    transition={{ delay: Math.min(i * 0.03, 0.6), duration: 0.18 }}
                    className="grid grid-cols-[28px_90px_44px_1fr_150px] items-center gap-2 text-[13px]"
                  >
                    <span className="num text-muted">{r.seq}</span>
                    <span className="font-medium">{r.node}</span>
                    <span className="text-muted">{r.page ? `p${r.page}` : ""}</span>
                    <div className="flex items-center gap-2">
                      <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface2">
                        <motion.div
                          className="h-full rounded-full"
                          style={{ background: bad ? "var(--bad)" : warn ? "var(--warn)" : "var(--accent)" }}
                          initial={{ width: 0 }}
                          animate={{ width: `${(r.ms_total / maxMs) * 100}%` }}
                          transition={{ delay: Math.min(i * 0.03, 0.6), duration: 0.4 }}
                        />
                      </div>
                      <span className={cn("w-[120px] truncate", bad ? "text-bad" : warn ? "text-warn" : "text-text2")}>
                        {r.outcome.replaceAll("_", " ")}
                      </span>
                    </div>
                    <span className="num text-right text-muted">
                      {(r.ms_total / 1000).toFixed(1)} s{r.model_calls ? ` · ${money(r.cost_usd, 4)}` : ""}
                    </span>
                  </motion.div>
                );
              })}
            </div>
          </Card>
        </Section>
      )}

      {a.answers.length > 0 && (
        <Section title="Answers">
          <Table head={["Question", "Answer", "Source"]}>
            {a.answers.map((x, i) => (
              <tr key={i}>
                <td className="w-[34%]">{x.question || x.type}</td>
                <td>{x.source === "llm_inferred" ? <pre className="m-0 whitespace-pre-wrap font-sans">{x.value}</pre> : x.value}</td>
                <td className="whitespace-nowrap text-[13px]">
                  {x.source}
                  {x.confidence != null && <span className="num ml-1 text-muted">{x.confidence.toFixed(2)}</span>}
                </td>
              </tr>
            ))}
          </Table>
        </Section>
      )}
      {q.data.screenshot && (
        <Section title="Screenshot">
          <img src={q.data.screenshot} alt="Screenshot" className="w-[min(100%,640px)] rounded-card border border-border" />
        </Section>
      )}
    </>
  );
}
