import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearch } from "@tanstack/react-router";
import { AlertTriangle, ArrowLeft, ChevronLeft, ChevronRight, ExternalLink, Pencil } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useState, useSyncExternalStore } from "react";
import { toast } from "sonner";
import { OpenInChrome } from "@/components/extra";
import { Button, Card, Empty, InlineConfirm, Input, PageHeader, Pill, Section, Select, SkeletonRows, Table, Textarea, toneOf } from "@/components/ui";
import { get, post, qs } from "@/lib/api";
import { showDone, useAction, useKeys, useSession } from "@/lib/hooks";
import { rowMotion, ScoreRing } from "@/lib/motion";
import type { Answer, ReviewDetail, ReviewRow } from "@/lib/types";
import { ago, cn, local, plural } from "@/lib/utils";

const STATUSES = ["pending", "approved", "declined", "used", "closed", "expired", "superseded", "all"];
const SOURCES: Record<string, string> = {
  linkedin: "from LinkedIn",
  resume: "your resume",
  user: "you said",
  approved: "you approved",
  fixed: "your fixed answer",
  history: "your past answer",
  profile: "your profile",
  computed: "computed",
  llm_inferred: "written by AI",
};
const TRUSTED = ["linkedin", "resume", "user", "approved"];

// Declines wait a few seconds so they can be undone; they run even if you move to another page meanwhile.
const declining = new Map<string, ReturnType<typeof setTimeout>>();
const listeners = new Set<() => void>();
let version = 0;
function markDeclining(id: string, timer?: ReturnType<typeof setTimeout>) {
  if (timer) declining.set(id, timer);
  else declining.delete(id);
  version++;
  listeners.forEach((l) => l());
}
function useDeclining() {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => version,
  );
}

function useReviews(status: string) {
  return useQuery({ queryKey: ["reviews", status], queryFn: () => get<{ rows: ReviewRow[]; status: string; safe: number }>(`/reviews${qs({ status })}`) });
}

export function ReviewsPage() {
  const { status } = useSearch({ from: "/reviews" });
  const navigate = useNavigate({ from: "/reviews" });
  const q = useReviews(status);
  useDeclining();
  const session = useSession();
  const safe = useAction(() => "/reviews/approve-safe", { refresh: [["reviews"]] });
  const rows = (q.data?.rows ?? []).filter((r) => !declining.has(r.id));
  const cls = session.data?.status_class ?? {};

  return (
    <>
      <PageHeader
        title="Review"
        sub="Each application is filled and waiting. Open one to check the answers, edit any of them, then approve (it's sent right away) or decline."
        actions={
          status === "pending" && (q.data?.safe ?? 0) > 0 ? (
            <InlineConfirm
              variant="primary"
              label={`Approve ${q.data!.safe} with nothing to check`}
              question={`Approve and send ${plural(q.data!.safe, "review")} with nothing to check?`}
              yes="Yes, approve"
              busy={safe.isPending}
              onConfirm={() => safe.mutate()}
            />
          ) : undefined
        }
      >
        <div className="flex items-center gap-3">
          <Select value={status} onChange={(e) => navigate({ search: { status: e.target.value } })} aria-label="Status" className="h-8 text-[13px]">
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </Select>
          {q.data && <span className="text-[13px] text-muted">{plural(rows.length, "review")}</span>}
        </div>
      </PageHeader>
      {!q.data ? (
        <SkeletonRows n={4} h="h-16" />
      ) : rows.length === 0 ? (
        <Empty>
          No {status} reviews. The agent prepares them by itself from Matches; the daily run does too.
        </Empty>
      ) : (
        <div className="flex flex-col gap-2">
          <AnimatePresence initial={false}>
            {rows.map((r) => (
              <motion.div key={r.id} {...rowMotion}>
                <Link
                  to="/reviews/$id"
                  params={{ id: r.id }}
                  className="flex items-center gap-3.5 rounded-card border border-border bg-surface px-4 py-3 text-text no-underline shadow-[var(--shadow)] transition-colors hover:border-border2"
                >
                  <ScoreRing score={r.score} size={36} />
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-medium">
                      {r.title} <span className="font-normal text-muted">· {r.company}</span>
                    </div>
                    <div className="text-[12.5px] text-muted">
                      {plural(r.answers, "answer")} · prepared {ago(r.created_at)}
                      {r.expires_at && r.status === "approved" ? ` · approval expires ${local(r.expires_at)}` : ""}
                      {r.tailored ? " · tailored resume" : ""}
                    </div>
                  </div>
                  {r.status === "pending" &&
                    (r.safe ? <Pill tone="good">nothing to check</Pill> : <Pill tone="warn">{r.to_check || ""} to check</Pill>)}
                  {r.status !== "pending" && <Pill tone={toneOf(cls[r.status])}>{r.status}</Pill>}
                  <ChevronRight size={16} className="text-muted" />
                </Link>
              </motion.div>
            ))}
          </AnimatePresence>
        </div>
      )}
    </>
  );
}

export function ReviewPage() {
  const { id } = useParams({ from: "/reviews/$id" });
  const navigate = useNavigate();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["review", id], queryFn: () => get<ReviewDetail>(`/reviews/${id}`) });
  const list = useReviews("pending");
  useDeclining();
  const session = useSession();
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  const pending = (list.data?.rows ?? []).filter((r) => !declining.has(r.id));
  const at = pending.findIndex((r) => r.id === id);
  const nextId = pending[at + 1]?.id ?? pending[at - 1]?.id;
  const prevId = at > 0 ? pending[at - 1].id : undefined;
  const goNext = (skip?: string) => {
    const rest = pending.filter((r) => r.id !== skip && r.id !== id);
    const n = pending[at + 1]?.id ?? rest[Math.max(0, at - 1)]?.id ?? rest[0]?.id;
    if (n && n !== skip) navigate({ to: "/reviews/$id", params: { id: n } });
    else navigate({ to: "/reviews", search: { status: "pending" } });
  };

  async function approve() {
    setBusy(true);
    try {
      const d = await post(`/reviews/${id}/approve`);
      showDone(d);
      if (d.ok) {
        qc.invalidateQueries({ queryKey: ["reviews"] });
        qc.invalidateQueries({ queryKey: ["nav"] });
        goNext(id);
      }
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function decline() {
    const title = q.data?.p.job.title ?? "this job";
    const reviewId = id;
    const text = note;
    const timer = setTimeout(async () => {
      markDeclining(reviewId);
      try {
        showDone(await post(`/reviews/${reviewId}/decline`, { note: text }));
      } catch (e) {
        toast.error((e as Error).message);
      }
      qc.invalidateQueries({ queryKey: ["reviews"] });
      qc.invalidateQueries({ queryKey: ["nav"] });
    }, 8000);
    markDeclining(reviewId, timer);
    qc.invalidateQueries({ queryKey: ["reviews"], refetchType: "none" });
    toast(`Declining ${title}…`, {
      duration: 8000,
      action: {
        label: "Undo",
        onClick: () => {
          clearTimeout(declining.get(reviewId));
          markDeclining(reviewId);
          qc.invalidateQueries({ queryKey: ["reviews"] });
          toast.success(`Kept ${title} in Review.`);
        },
      },
    });
    setNote("");
    goNext(reviewId);
  }

  const pendingHere = q.data?.r.status === "pending" && !declining.has(id);
  useKeys(
    {
      j: () => nextId && navigate({ to: "/reviews/$id", params: { id: nextId } }),
      k: () => prevId && navigate({ to: "/reviews/$id", params: { id: prevId } }),
    },
    !!q.data,
  );

  if (q.isError) return <Empty>That review doesn't exist. <Link to="/reviews" search={{ status: "pending" }}>Back to Review</Link></Empty>;
  if (!q.data) return <SkeletonRows n={4} h="h-24" />;
  const { r, p, m } = q.data;
  const cls = session.data?.status_class ?? {};

  return (
    <motion.div key={id} initial={{ opacity: 0, x: 10 }} animate={{ opacity: 1, x: 0 }} transition={{ duration: 0.22 }}>
      <div className="mb-3 flex items-center gap-2 text-[13px]">
        <Link to="/reviews" search={{ status: "pending" }} className="inline-flex items-center gap-1 text-muted no-underline hover:text-text">
          <ArrowLeft size={14} /> Review
        </Link>
        {at >= 0 && (
          <span className="ml-auto flex items-center gap-1 text-muted">
            <Button size="sm" variant="ghost" disabled={!prevId} onClick={() => prevId && navigate({ to: "/reviews/$id", params: { id: prevId } })} aria-label="Previous">
              <ChevronLeft size={15} />
            </Button>
            {at + 1} of {pending.length}
            <Button size="sm" variant="ghost" disabled={!pending[at + 1]} onClick={() => nextId && navigate({ to: "/reviews/$id", params: { id: nextId } })} aria-label="Next">
              <ChevronRight size={15} />
            </Button>
          </span>
        )}
      </div>
      <PageHeader
        title={
          <>
            {p.job.title} <span className="font-sans text-[15px] font-normal not-italic tracking-normal text-muted">· {p.job.company}</span>
          </>
        }
      />
      <Card className="flex flex-col gap-1 text-[13.5px]">
        <div className="flex flex-wrap items-center gap-2">
          <Pill tone={toneOf(cls[r.status])}>{r.status}</Pill>
          <span className="text-muted">
            review <code className="num">{r.id.slice(0, 8)}</code> · prepared {local(r.created_at)}
            {r.expires_at && ` · approval expires ${local(r.expires_at)}`}
          </span>
        </div>
        {p.job.url && (
          <span className="flex flex-wrap items-center gap-2">
            <a href={p.job.url} target="_blank" rel="noreferrer" className="inline-flex w-fit items-center gap-1">
              Open the job on LinkedIn <ExternalLink size={13} />
            </a>
            <OpenInChrome url={p.job.url} variant="ghost" />
          </span>
        )}
        <div>
          Resume: {p.resume || "the one LinkedIn has on file"} {p.tailored && <Pill tone="info">tailored</Pill>}
        </div>
        {r.note && <div className="text-muted">Note: {r.note}</div>}
      </Card>

      {m && (
        <Card className="mt-3 flex gap-3.5">
          <ScoreRing score={m.score} />
          <div className="min-w-0 flex-1 text-[13.5px]">
            <div className="font-medium">Match</div>
            {m.why && <div className="text-text2">{m.why}</div>}
            {m.suspicious.length > 0 && (
              <div className="mt-1 flex gap-1.5 text-bad">
                <AlertTriangle size={14} className="mt-0.5 shrink-0" /> This posting has text aimed at AI tools: {m.suspicious.join("; ")}
              </div>
            )}
            {m.gaps.length > 0 && (
              <div className="mt-1">
                Gaps:{" "}
                {m.gaps.map(([g, must], i) => (
                  <span key={i} className={must ? "text-bad" : "text-muted"}>
                    {g}
                    {must ? " (must-have)" : ""}
                    {i < m.gaps.length - 1 ? "; " : ""}
                  </span>
                ))}
              </div>
            )}
          </div>
        </Card>
      )}

      {!!p.changes?.length && (
        <Card className="mt-3 border-transparent bg-warn-soft text-warn">
          <div className="mb-1 font-medium">Changed since you last approved</div>
          <ul className="list-disc pl-5">{p.changes.map((c, i) => <li key={i}>{c}</li>)}</ul>
        </Card>
      )}
      {!!p.needs_review?.length && (
        <Card className="mt-3 border-transparent bg-warn-soft text-warn">
          <div className="mb-1 font-medium">Check these</div>
          <ul className="list-disc pl-5">{p.needs_review.map((c, i) => <li key={i}>{c}</li>)}</ul>
        </Card>
      )}

      <Section title="What will be sent">
        <Table head={["Question", "Answer", "From"]}>
          {p.answers.map((a, i) => (
            <AnswerRow key={i} reviewId={r.id} index={i} a={a} flagged={p.flags[i]} editable={!!pendingHere} />
          ))}
        </Table>
      </Section>

      {q.data.screenshot && <Screenshot src={q.data.screenshot} />}

      {pendingHere && (
        <div className="sticky bottom-3 z-10 mt-8">
          <Card className="flex flex-wrap items-center gap-2.5 border-border2 shadow-lg">
            <Button variant="primary" onClick={approve} busy={busy}>
              Approve and send
            </Button>
            <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder="why not (optional, for you)" className="h-[34px] min-w-[200px] flex-1" aria-label="Decline note" />
            <Button variant="danger" onClick={decline}>
              Decline
            </Button>
            <span className="w-full text-[12.5px] text-muted">
              Approving sends exactly these answers right away (or when the current run finishes). If LinkedIn's form changed by then,
              nothing is sent and a new review shows what changed.
            </span>
          </Card>
        </div>
      )}
    </motion.div>
  );
}

function AnswerRow({ reviewId, index, a, flagged, editable }: { reviewId: string; index: number; a: Answer; flagged: boolean; editable: boolean }) {
  const [edit, setEdit] = useState(false);
  const [value, setValue] = useState(a.value);
  const save = useAction(() => `/reviews/${reviewId}/answers/${index}`, {
    body: () => ({ value }),
    refresh: [["review", reviewId]],
    onDone: (d) => d.ok && setEdit(false),
  });
  const long = a.source === "llm_inferred" || a.type === "textarea";
  const canEdit = editable && !["resume", "file"].includes(a.type);
  return (
    <tr className={cn(flagged && "[&_td]:!bg-[color-mix(in_srgb,var(--warn-soft)_70%,var(--surface))]")}>
      <td className="w-[34%]">
        {a.question || a.type}
        {a.step && <div className="text-[12px] text-muted">{a.step}</div>}
      </td>
      <td>
        <AnimatePresence mode="wait" initial={false}>
          {edit ? (
            <motion.form
              key="edit"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              className="flex flex-col gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                save.mutate();
              }}
            >
              {a.options?.length ? (
                <Select value={value} onChange={(e) => setValue(e.target.value)} autoFocus>
                  {a.options.map((o) => (
                    <option key={o}>{o}</option>
                  ))}
                </Select>
              ) : long ? (
                <Textarea rows={6} value={value} onChange={(e) => setValue(e.target.value)} autoFocus />
              ) : (
                <Input value={value} onChange={(e) => setValue(e.target.value)} inputMode={a.type === "number" ? "numeric" : undefined} autoFocus />
              )}
              <div className="flex gap-2">
                <Button size="sm" variant="primary" type="submit" busy={save.isPending}>
                  Save
                </Button>
                <Button size="sm" variant="ghost" type="button" onClick={() => (setEdit(false), setValue(a.value))}>
                  Cancel
                </Button>
              </div>
            </motion.form>
          ) : (
            <motion.div key="view" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} className="flex items-start gap-2">
              {long ? <pre className="m-0 flex-1 whitespace-pre-wrap font-sans">{a.value}</pre> : <span className="flex-1">{a.value}</span>}
              {canEdit && (
                <button onClick={() => setEdit(true)} className="inline-flex items-center gap-1 text-[12.5px] text-muted hover:text-text" aria-label="Edit answer">
                  <Pencil size={13} /> edit
                </button>
              )}
            </motion.div>
          )}
        </AnimatePresence>
      </td>
      <td className="whitespace-nowrap text-[13px]">
        {SOURCES[a.source] ?? a.source}
        {a.confidence != null && !TRUSTED.includes(a.source) && <span className="num ml-1 text-muted">{a.confidence.toFixed(2)}</span>}
      </td>
    </tr>
  );
}

function Screenshot({ src }: { src: string }) {
  const [big, setBig] = useState(false);
  return (
    <Section title="LinkedIn's review page" aside={<button onClick={() => setBig((b) => !b)} className="text-muted hover:text-text">{big ? "Smaller" : "Larger"}</button>}>
      <motion.img
        layout
        src={src}
        alt="LinkedIn's review page"
        onClick={() => setBig((b) => !b)}
        className={cn("cursor-zoom-in rounded-card border border-border", big ? "w-full" : "w-[min(100%,520px)]")}
      />
    </Section>
  );
}
