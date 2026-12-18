// Matches (docs/workflow/14-ui-redesign-plan.md §7): Apply / Skip without a reload. The handled job folds away, the next one
// slides into the same spot and gets the focus outline; nothing above it moves. Skip can be undone for 8 s.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate, useSearch } from "@tanstack/react-router";
import {
  AlertTriangle,
  ChevronDown,
  ExternalLink,
  Keyboard,
} from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { OpenInChrome } from "@/components/extra";
import {
  Button,
  Card,
  Empty,
  Input,
  Kbd,
  PageHeader,
  Segmented,
  SkeletonRows,
} from "@/components/ui";
import { get, post, qs } from "@/lib/api";
import { showDone, useAction, useKeys } from "@/lib/hooks";
import {
  base,
  NumberRoll,
  rowMotion,
  ScoreRing,
  useMotionLevel,
} from "@/lib/motion";
import type { Match, Matches } from "@/lib/types";
import { ago, cn, day, plural } from "@/lib/utils";

const LISTS = [
  { value: "NEEDS_REVIEW", label: "Needs your call" },
  { value: "MATCHED", label: "Will apply" },
  { value: "SKIPPED", label: "Skipped" },
] as const;

type Decision = "apply" | "skip" | "review";
const MOVES_TO: Record<Decision, string> = {
  apply: "MATCHED",
  skip: "SKIPPED",
  review: "NEEDS_REVIEW",
};

export function MatchesPage() {
  const { status, sort } = useSearch({ from: "/matches" });
  const navigate = useNavigate({ from: "/matches" });
  const qc = useQueryClient();
  const key = ["matches", status, sort];
  const q = useQuery({
    queryKey: key,
    queryFn: () => get<Matches>(`/matches${qs({ status, sort })}`),
  });
  const [focus, setFocus] = useState<string | null>(null);
  const [done, setDone] = useState(0);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [help, setHelp] = useState(false);
  const last = useRef<null | {
    job: Match;
    index: number;
    decision: Decision;
    toast?: string | number;
  }>(null);
  const rowsEl = useRef<Record<string, HTMLDivElement | null>>({});
  const level = useMotionLevel();

  const rows = q.data?.rows ?? [];
  // When the page itself picks the first job (on opening, or after the focused job left the list from elsewhere),
  // it doesn't scroll: the page stays where you are. Moving with J/K, or after Apply/Skip, scrolls as needed.
  const autoFocus = useRef(false);
  useEffect(() => {
    if (rows.length && (!focus || !rows.some((r) => r.job_id === focus))) {
      autoFocus.current = true;
      setFocus(rows[0].job_id);
    }
  }, [rows, focus]);
  useEffect(() => {
    if (autoFocus.current) {
      autoFocus.current = false;
      return;
    }
    if (focus)
      rowsEl.current[focus]?.scrollIntoView({
        block: "nearest",
        behavior: level === "full" ? "smooth" : "auto",
      });
  }, [focus, level]);
  useEffect(() => setDone(0), [status]);

  const patch = (fn: (d: Matches) => Matches) =>
    qc.setQueryData<Matches>(key, (d) => (d ? fn(d) : d));
  const remove = (job: Match, decision: Decision) =>
    patch((d) => ({
      ...d,
      rows: d.rows.filter((r) => r.job_id !== job.job_id),
      counts: {
        ...d.counts,
        [status]: d.counts[status] - 1,
        [MOVES_TO[decision]]: (d.counts[MOVES_TO[decision]] ?? 0) + 1,
      },
    }));
  const restore = (job: Match, index: number, decision: Decision) =>
    patch((d) =>
      d.rows.some((r) => r.job_id === job.job_id)
        ? d
        : {
            ...d,
            rows: [...d.rows.slice(0, index), job, ...d.rows.slice(index)],
            counts: {
              ...d.counts,
              [status]: d.counts[status] + 1,
              [MOVES_TO[decision]]: d.counts[MOVES_TO[decision]] - 1,
            },
          },
    );

  async function decide(job: Match, decision: Decision) {
    const index = rows.findIndex((r) => r.job_id === job.job_id);
    const next = rows[index + 1] ?? rows[index - 1];
    setFocus(next?.job_id ?? null);
    remove(job, decision);
    setDone((n) => n + 1);
    try {
      const d = await post(`/matches/${job.job_id}/label`, {
        decision,
        note: notes[job.job_id] ?? "",
      });
      if (!d.ok) throw new Error(d.message);
      qc.invalidateQueries({ queryKey: ["matches"], refetchType: "none" });
      qc.invalidateQueries({ queryKey: ["nav"] });
      const undoable = decision !== "apply" && status !== "MATCHED"; // undoing would start preparing again
      last.current = undoable ? { job, index, decision } : null;
      const id = showDone(d, undoable ? { undo: () => undo() } : {});
      if (last.current) last.current.toast = id;
    } catch (e) {
      restore(job, index, decision);
      setDone((n) => n - 1);
      setFocus(job.job_id);
      toast.error((e as Error).message);
    }
  }

  async function undo() {
    const l = last.current;
    if (!l) return;
    last.current = null;
    if (l.toast !== undefined) toast.dismiss(l.toast);
    const back: Decision =
      status === "NEEDS_REVIEW"
        ? "review"
        : status === "SKIPPED"
          ? "skip"
          : "apply";
    if (back === "apply") return; // only Skip and "back to undecided" are undone; Apply already started preparing
    restore(l.job, l.index, l.decision);
    setDone((n) => Math.max(0, n - 1));
    setFocus(l.job.job_id);
    try {
      await post(`/matches/${l.job.job_id}/label`, {
        decision: back,
        note: "",
      });
      toast.success(`${l.job.title ?? "Job"}: back where it was.`);
    } catch (e) {
      remove(l.job, l.decision);
      toast.error((e as Error).message);
    }
    qc.invalidateQueries({ queryKey: ["matches"], refetchType: "none" });
    qc.invalidateQueries({ queryKey: ["nav"] });
  }

  const at = rows.findIndex((r) => r.job_id === focus);
  const focused = at >= 0 ? rows[at] : undefined;
  useKeys({
    j: () => rows[at + 1] && setFocus(rows[at + 1].job_id),
    k: () => at > 0 && setFocus(rows[at - 1].job_id),
    ArrowDown: () => rows[at + 1] && setFocus(rows[at + 1].job_id),
    ArrowUp: () => at > 0 && setFocus(rows[at - 1].job_id),
    a: () => focused && status !== "MATCHED" && decide(focused, "apply"),
    s: () => focused && status !== "SKIPPED" && decide(focused, "skip"),
    o: () =>
      focused?.url &&
      rowsEl.current[focused.job_id]
        ?.querySelector<HTMLAnchorElement>("a[data-open]")
        ?.click(),
    u: () => undo(),
    "?": () => setHelp((h) => !h),
  });

  const groups = useMemo(() => {
    const out: {
      kind: "head" | "row";
      key: string;
      job?: Match;
      label?: string;
    }[] = [];
    let prev: string | null | undefined = undefined;
    for (const r of rows) {
      if (sort === "newest" && r.posted_day !== prev) {
        out.push({
          kind: "head",
          key: `h-${r.posted_day}`,
          label: r.posted_day ? day(r.posted_day) : "Posting date unknown",
        });
        prev = r.posted_day;
      }
      out.push({ kind: "row", key: r.job_id, job: r });
    }
    return out;
  }, [rows, sort]);

  const d = q.data;
  return (
    <>
      <PageHeader
        title="Matches"
        sub={
          <>
            Jobs the Matcher wasn't sure about.{" "}
            <b className="font-medium text-text2">Apply</b> sends nothing: the
            agent fills the form in Job Agent Chrome and puts it in Review for
            your approval. Every call you make teaches the Matcher.
          </>
        }
        actions={
          <Button
            variant="ghost"
            size="sm"
            onClick={() => setHelp((h) => !h)}
            aria-expanded={help}
          >
            <Keyboard size={15} /> Shortcuts
          </Button>
        }
      >
        <AnimatePresence initial={false}>
          {help && (
            <motion.div
              initial={{ opacity: 0, height: 0 }}
              animate={{ opacity: 1, height: "auto" }}
              exit={{ opacity: 0, height: 0 }}
              className="overflow-hidden"
            >
              <Card className="mb-4 flex flex-wrap gap-x-5 gap-y-2 text-[13px] text-text2">
                <span>
                  <Kbd>J</Kbd> / <Kbd>K</Kbd> next / previous
                </span>
                <span>
                  <Kbd>A</Kbd> apply
                </span>
                <span>
                  <Kbd>S</Kbd> skip
                </span>
                <span>
                  <Kbd>O</Kbd> open on LinkedIn
                </span>
                <span>
                  <Kbd>U</Kbd> undo
                </span>
                <span>
                  <Kbd>Ctrl</Kbd> <Kbd>K</Kbd> command menu
                </span>
                <span className="text-muted">Not while typing in a field.</span>
              </Card>
            </motion.div>
          )}
        </AnimatePresence>

        <div className="flex flex-wrap items-center gap-3">
          <Segmented
            value={status}
            onChange={(s) => navigate({ search: (p) => ({ ...p, status: s }) })}
            options={LISTS.map((l) => ({
              value: l.value,
              label: (
                <>
                  {l.label}{" "}
                  <span className="ml-1 text-muted">
                    <NumberRoll value={d?.counts[l.value] ?? 0} />
                  </span>
                </>
              ),
            }))}
          />
          <Segmented
            size="sm"
            value={sort}
            onChange={(s) => navigate({ search: (p) => ({ ...p, sort: s }) })}
            options={[
              { value: "score", label: "Best score" },
              { value: "newest", label: "Newest posting" },
            ]}
          />
          {d && (
            <span className="ml-auto text-[13px] text-muted" aria-live="polite">
              {plural(rows.length, "job")} left
              {done ? ` · ${done} done this session` : ""}
            </span>
          )}
        </div>
      </PageHeader>

      {d && status === "NEEDS_REVIEW" && <QueueCard d={d} />}
      {d && status === "MATCHED" && rows.length > 0 && (
        <PrepareAll n={rows.length} />
      )}

      {!d ? (
        <SkeletonRows n={4} h="h-32" />
      ) : rows.length === 0 ? (
        <AllCaughtUp status={status} />
      ) : (
        <div className="flex flex-col">
          <AnimatePresence initial={false} mode="popLayout">
            {groups.map((g) =>
              g.kind === "head" ? (
                <motion.h3
                  key={g.key}
                  {...rowMotion}
                  className="mb-1.5 mt-3.5 text-[13px] font-semibold text-text2 first:mt-0"
                >
                  {g.label}
                </motion.h3>
              ) : (
                <MatchRow
                  key={g.key}
                  job={g.job!}
                  status={status}
                  focused={g.job!.job_id === focus}
                  note={notes[g.job!.job_id] ?? ""}
                  onNote={(v) =>
                    setNotes((n) => ({ ...n, [g.job!.job_id]: v }))
                  }
                  onFocus={() => setFocus(g.job!.job_id)}
                  onDecide={(dec) => decide(g.job!, dec)}
                  ref={(el) => {
                    rowsEl.current[g.job!.job_id] = el;
                  }}
                />
              ),
            )}
          </AnimatePresence>
        </div>
      )}
      {d && <LearnLine d={d} />}
    </>
  );
}

const MatchRow = ({
  job,
  status,
  focused,
  note,
  onNote,
  onFocus,
  onDecide,
  ref,
}: {
  job: Match;
  status: string;
  focused: boolean;
  note: string;
  onNote: (v: string) => void;
  onFocus: () => void;
  onDecide: (d: Decision) => void;
  ref: (el: HTMLDivElement | null) => void;
}) => {
  const [open, setOpen] = useState(false);
  const nice = job.gaps.filter(([, must]) => !must).map(([g]) => g);
  return (
    <motion.div
      ref={ref}
      {...rowMotion}
      onMouseDown={onFocus}
      className="mb-3 scroll-mt-[calc(var(--pin-h,0px)+12px)] overflow-hidden"
      data-job={job.job_id}
    >
      <motion.div
        animate={
          focused
            ? {
                boxShadow: [
                  "0 0 0 0px var(--focus)",
                  "0 0 0 4px var(--focus)",
                  "0 0 0 2px var(--focus)",
                ],
              }
            : { boxShadow: "0 0 0 0px rgba(0,0,0,0)" }
        }
        transition={{ duration: 0.45 }}
        className={cn(
          "rounded-card border bg-surface px-[18px] py-4 shadow-[var(--shadow)]",
          focused ? "border-border2" : "border-border",
        )}
      >
        <div className="flex gap-3.5">
          <ScoreRing score={job.score} />
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-baseline gap-x-2">
              {job.url ? (
                <a
                  data-open
                  href={job.url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 font-semibold text-text hover:underline"
                >
                  {job.title || job.job_id}{" "}
                  <ExternalLink size={13} className="text-muted" />
                </a>
              ) : (
                <span className="font-semibold">{job.title || job.job_id}</span>
              )}
              <span className="text-text2">
                {[
                  job.company,
                  job.location,
                  job.workplace_type,
                  job.salary_text,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
            </div>
            <div className="text-[12.5px] text-muted">
              {job.posted_day && <>posted {day(job.posted_day)} · </>}found{" "}
              {ago(job.found_at)}
              {job.decision && <> · Matcher said {job.decision}</>}
            </div>
            {job.why && (
              <p className="mt-1.5 text-[13.5px] text-text2">{job.why}</p>
            )}
            {job.suspicious.length > 0 && (
              <div className="mt-1.5 flex items-start gap-1.5 text-[13px] text-bad">
                <AlertTriangle size={14} className="mt-0.5 shrink-0" />
                This posting has text aimed at AI tools, so it is never applied
                to automatically and model-written answers come to you:{" "}
                {job.suspicious.join("; ")}
              </div>
            )}
            {(job.strengths.length > 0 ||
              nice.length > 0 ||
              job.adjustments.length > 0 ||
              job.description) && (
              <button
                onClick={() => setOpen((o) => !o)}
                className="mt-1.5 inline-flex items-center gap-1 text-[13px] text-muted hover:text-text2"
                aria-expanded={open}
              >
                <motion.span
                  animate={{ rotate: open ? 180 : 0 }}
                  transition={base}
                  className="inline-flex"
                >
                  <ChevronDown size={14} />
                </motion.span>
                Details
              </button>
            )}
            <AnimatePresence initial={false}>
              {open && (
                <motion.div
                  initial={{ height: 0, opacity: 0 }}
                  animate={{ height: "auto", opacity: 1 }}
                  exit={{ height: 0, opacity: 0 }}
                  className="overflow-hidden text-[13px]"
                >
                  <div className="flex flex-col gap-1 pt-1.5">
                    {job.strengths.length > 0 && (
                      <div>
                        <span className="text-muted">Fits:</span>{" "}
                        {job.strengths.join("; ")}
                      </div>
                    )}
                    {nice.length > 0 && (
                      <div>
                        <span className="text-muted">
                          Nice to have, not shown:
                        </span>{" "}
                        {nice.join("; ")}
                      </div>
                    )}
                    {job.adjustments.length > 0 && (
                      <div className="text-muted">
                        Changed by the checks: {job.adjustments.join("; ")}
                      </div>
                    )}
                    {job.description && (
                      <pre className="log mt-1 max-h-[340px] font-sans text-[13px]">
                        {job.description}
                      </pre>
                    )}
                    {job.url && (
                      <div className="pt-1">
                        <OpenInChrome url={job.url} />
                      </div>
                    )}
                  </div>
                </motion.div>
              )}
            </AnimatePresence>
            {job.label && (
              <div className="mt-1 text-[12.5px] text-muted">
                Your call: {job.label.decision}
                {job.label.note ? ` (${job.label.note})` : ""}
                {job.label.at ? ` on ${job.label.at}` : ""}
              </div>
            )}
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <Input
                value={note}
                onChange={(e) => onNote(e.target.value)}
                placeholder="why (optional, teaches the Matcher)"
                className="h-8 min-w-[200px] flex-1 text-[13px]"
                aria-label="Note"
              />
              {status !== "MATCHED" && (
                <Button
                  size="sm"
                  variant="primary"
                  onClick={() => onDecide("apply")}
                >
                  Apply
                </Button>
              )}
              {status !== "SKIPPED" && (
                <Button
                  size="sm"
                  variant="danger"
                  onClick={() => onDecide("skip")}
                >
                  Skip
                </Button>
              )}
              {status !== "NEEDS_REVIEW" && (
                <Button size="sm" onClick={() => onDecide("review")}>
                  Back to undecided
                </Button>
              )}
            </div>
          </div>
        </div>
      </motion.div>
    </motion.div>
  );
};

function QueueCard({ d }: { d: Matches }) {
  const prepare = useAction(() => "/matches/prepare-likely", {
    refresh: [["matches"]],
  });
  const { queue, floor, auto } = d;
  return (
    <Card className="mb-4 flex flex-wrap items-center gap-4">
      <div className="min-w-[260px] flex-1 text-[13.5px] text-text2">
        <b className="font-medium text-text">Review:</b> {queue.sent} of{" "}
        {queue.cap} sent today, so {queue.target} more can go; {queue.waiting}{" "}
        already in Review.{" "}
        {queue.slots ? (
          <>
            The agent prepares up to {queue.slots} more by itself
            {auto.minutes
              ? ` (every ${auto.minutes} min, ${auto.hours}, while Job Agent Chrome is open)`
              : " in the daily run"}
            , best score first. Nothing is sent without your approval.
          </>
        ) : (
          "Nothing more is prepared today."
        )}
        <div className="mt-1 text-[13px] text-muted">
          <b className="font-medium text-text2">In stock:</b>{" "}
          {plural(queue.stock.waiting, "good job")} waiting for later (about{" "}
          {queue.stock.days} day{queue.stock.days === 1 ? "" : "s"} of sending)
          {queue.stock.target
            ? queue.stock.waiting < queue.stock.target
              ? `; the agent keeps finding jobs until there are ${queue.stock.target}.`
              : "."
            : "."}{" "}
          {floor.floor ? (
            <>
              Score floor {floor.floor}: {floor.why}. {plural(d.likely, "job")}{" "}
              here qualify.
            </>
          ) : (
            "Preparing undecided jobs is off."
          )}
        </div>
      </div>
      {d.likely > 0 && d.now_n > 0 && (
        <Button onClick={() => prepare.mutate()} busy={prepare.isPending}>
          Prepare top {d.now_n} now
        </Button>
      )}
    </Card>
  );
}

function PrepareAll({ n }: { n: number }) {
  const go = useAction(() => "/matches/prepare-all", {
    refresh: [["matches"]],
  });
  return (
    <Card className="mb-4 flex flex-wrap items-center gap-4">
      <div className="min-w-[240px] flex-1 text-[13.5px] text-text2">
        {plural(n, "job")} waiting to be prepared. The daily run prepares them
        too, or do it now: each form is filled in Job Agent Chrome and saved to
        Review. Nothing is sent.
      </div>
      <Button variant="primary" onClick={() => go.mutate()} busy={go.isPending}>
        Prepare all {n} now
      </Button>
    </Card>
  );
}

function LearnLine({ d }: { d: Matches }) {
  const learn = useAction(() => "/matches/learn");
  const l = d.learned;
  return (
    <div className="mt-6 flex flex-wrap items-center gap-3 text-[13px] text-muted">
      <span>
        Learning: {plural(l.labels, "decision")} saved from Apply/Skip and
        Review
        {l.at && (
          <>
            ; last learned {ago(l.at)} (
            {l.activated ? "new Matcher in use" : "kept the current Matcher"},
            agreement {Math.round((l.baseline ?? 0) * 100)}%
            {l.candidate != null && <> → {Math.round(l.candidate * 100)}%</>})
          </>
        )}
        . {plural(l.new, "new skip or correction", "new skips or corrections")}{" "}
        since then
        {d.learn_after ? `; re-learns at ${d.learn_after}` : ""}. Approvals
        don't count: they teach it little.
      </span>
      <Button
        size="sm"
        variant="ghost"
        disabled={l.labels < 8}
        onClick={() => learn.mutate()}
        busy={learn.isPending}
      >
        Learn now
      </Button>
    </div>
  );
}

function AllCaughtUp({ status }: { status: string }) {
  return (
    <Empty
      icon={
        <svg width="28" height="28" viewBox="0 0 28 28" aria-hidden>
          <circle cx="14" cy="14" r="12" fill="var(--good-soft)" />
          <motion.path
            d="M8.5 14.5l3.5 3.5 7.5-8"
            fill="none"
            stroke="var(--good)"
            strokeWidth="2.4"
            strokeLinecap="round"
            strokeLinejoin="round"
            initial={{ pathLength: 0 }}
            animate={{ pathLength: 1 }}
            transition={{ duration: 0.5, delay: 0.1 }}
          />
        </svg>
      }
    >
      {status === "NEEDS_REVIEW"
        ? "All caught up: no jobs waiting for your call."
        : "Nothing here."}
    </Empty>
  );
}
