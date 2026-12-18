import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import {
  Button,
  Card,
  Empty,
  InlineConfirm,
  Input,
  PageHeader,
  Pill,
  Segmented,
  Select,
  SkeletonRows,
  Textarea,
} from "@/components/ui";
import { get, post } from "@/lib/api";
import { showDone, useAction } from "@/lib/hooks";
import { rowMotion, ScoreRing } from "@/lib/motion";
import type { Question, Questions, WaitingJob } from "@/lib/types";
import { ago, plural, scoreTone } from "@/lib/utils";

type View = "questions" | "jobs";
type Sort = "score" | "jobs" | "oldest";
const VIEW_KEY = "ja-questions-view";
const SORT_KEY = "ja-questions-sort";

const norm = (s: string) =>
  s
    .toLowerCase()
    .replace(/[^\w\s]/g, " ")
    .replace(/\s+/g, " ")
    .trim();

function useQuestionsAct() {
  const qc = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  async function act(path: string, body?: unknown, onOk?: () => void) {
    setBusy(path);
    try {
      const d = await post(path, body);
      showDone(d);
      if (d.ok) {
        onOk?.();
        qc.invalidateQueries({ queryKey: ["questions"] });
        qc.invalidateQueries({ queryKey: ["nav"] });
        qc.invalidateQueries({ queryKey: ["matches"] });
      }
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setBusy(null);
    }
  }
  return { busy, act };
}

export function QuestionsPage() {
  const q = useQuery({
    queryKey: ["questions"],
    queryFn: () => get<Questions>("/questions"),
  });
  const suggest = useAction(() => "/questions/suggest", {
    refresh: [["questions"]],
  });
  const ready = useAction(() => "/questions/prepare-ready", {
    refresh: [["questions"]],
  });
  const [view, setViewState] = useState<View>(
    () => (localStorage.getItem(VIEW_KEY) as View) || "questions",
  );
  const [sort, setSortState] = useState<Sort>(
    () => (localStorage.getItem(SORT_KEY) as Sort) || "score",
  );
  const setView = (v: View) => {
    localStorage.setItem(VIEW_KEY, v);
    setViewState(v);
  };
  const setSort = (s: Sort) => {
    localStorage.setItem(SORT_KEY, s);
    setSortState(s);
  };
  const d = q.data;

  const rows = useMemo(() => {
    const r = [...(d?.rows ?? [])];
    if (sort === "jobs")
      r.sort(
        (a, b) =>
          b.jobs.length - a.jobs.length ||
          (b.best_score ?? -1) - (a.best_score ?? -1),
      );
    else if (sort === "oldest")
      r.sort((a, b) => a.created_at.localeCompare(b.created_at));
    return r; // "score": the server's order, best job score first
  }, [d?.rows, sort]);

  // which question card answers a job's question (the same question can be open on several jobs)
  const cardFor = useMemo(() => {
    const m = new Map<string, string>();
    for (const g of d?.rows ?? [])
      for (const j of g.jobs) m.set(`${j.job_id}|${norm(g.question)}`, g.id);
    return m;
  }, [d?.rows]);

  function goToQuestion(id: string) {
    setView("questions");
    requestAnimationFrame(() =>
      requestAnimationFrame(() => {
        const el = document.getElementById(`q-${id}`);
        el?.scrollIntoView({ block: "center", behavior: "smooth" });
        el?.querySelector<HTMLElement>("input, select, textarea")?.focus({
          preventScroll: true,
        });
      }),
    );
  }

  return (
    <>
      <PageHeader
        title="Questions for you"
        sub="Applications stopped at these because only you know the answer. Each job shows the Matcher's score, so you can decide whether it's worth answering. Your answer is remembered and the waiting jobs go ahead."
      >
        {d && (d.rows.length > 0 || d.jobs.length > 0) && (
          <div className="flex flex-wrap items-center gap-3">
            <Segmented
              value={view}
              onChange={(v) => setView(v as View)}
              options={[
                {
                  value: "questions",
                  label: (
                    <>
                      By question{" "}
                      <span className="ml-1 text-muted">{d.rows.length}</span>
                    </>
                  ),
                },
                {
                  value: "jobs",
                  label: (
                    <>
                      By job{" "}
                      <span className="ml-1 text-muted">{d.jobs.length}</span>
                    </>
                  ),
                },
              ]}
            />
            {view === "questions" && (
              <Segmented
                size="sm"
                value={sort}
                onChange={(s) => setSort(s as Sort)}
                options={[
                  { value: "score", label: "Best job score" },
                  { value: "jobs", label: "Most jobs waiting" },
                  { value: "oldest", label: "Oldest first" },
                ]}
              />
            )}
            <span className="ml-auto text-[13px] text-muted">
              {plural(d.rows.length, "question")} ·{" "}
              {plural(d.jobs.length, "job")} waiting
            </span>
          </div>
        )}
      </PageHeader>
      {d && d.unsuggested > 0 && (
        <Card className="mb-3 flex flex-wrap items-center gap-4">
          <div className="min-w-[260px] flex-1 text-[13.5px] text-text2">
            {plural(d.unsuggested, "question")} have no suggested answer. The
            agent can look for your earlier answers to similar questions, then
            draft one from your profile. Nothing is saved until you click Save.
          </div>
          <Button onClick={() => suggest.mutate()} busy={suggest.isPending}>
            Suggest answers
          </Button>
        </Card>
      )}
      {d && d.ready.length > 0 && (
        <Card className="mb-3 flex flex-wrap items-center gap-4">
          <div className="min-w-[260px] flex-1 text-[13.5px] text-text2">
            <b className="font-medium text-text">
              {plural(d.ready.length, "job")} have all their answers
            </b>{" "}
            and only need preparing again:{" "}
            <span className="text-muted">
              {d.ready.map((j) => `${j.title} · ${j.company}`).join("; ")}
            </span>
          </div>
          <Button
            variant="primary"
            onClick={() => ready.mutate()}
            busy={ready.isPending}
          >
            Prepare {d.ready.length} now
          </Button>
        </Card>
      )}
      {!d ? (
        <SkeletonRows n={3} h="h-36" />
      ) : d.rows.length === 0 ? (
        <Empty>No questions waiting.</Empty>
      ) : view === "questions" ? (
        <div className="flex flex-col">
          <AnimatePresence initial={false} mode="popLayout">
            {rows.map((x) => (
              <QuestionCard key={x.id} x={x} />
            ))}
          </AnimatePresence>
        </div>
      ) : (
        <div className="flex flex-col">
          <AnimatePresence initial={false} mode="popLayout">
            {d.jobs.map((j) => (
              <JobCard
                key={j.job_id}
                j={j}
                cardFor={cardFor}
                onAnswer={goToQuestion}
              />
            ))}
          </AnimatePresence>
        </div>
      )}
    </>
  );
}

function JobLink({
  title,
  url,
  id,
}: {
  title: string | null;
  url: string | null;
  id: string;
}) {
  return url ? (
    <a
      href={url}
      target="_blank"
      rel="noreferrer"
      className="inline-flex items-center gap-0.5 font-medium"
    >
      {title || id} <ExternalLink size={11} />
    </a>
  ) : (
    <span className="font-medium">{title || id}</span>
  );
}

function place(location: string | null, workplace: string | null) {
  return [location, workplace].filter(Boolean).join(" · ");
}

/** Per-job choices, so one weak job doesn't decide for the others waiting on the same question. */
function JobActions({
  jobId,
  busy,
  act,
  onDone,
}: {
  jobId: string;
  busy: string | null;
  act: ReturnType<typeof useQuestionsAct>["act"];
  onDone?: () => void;
}) {
  return (
    <div className="flex shrink-0 flex-wrap items-center gap-1.5">
      <Button
        size="sm"
        onClick={() =>
          act(`/questions/job/${jobId}/undecide`, undefined, onDone)
        }
        busy={busy === `/questions/job/${jobId}/undecide`}
      >
        Back to Matches
      </Button>
      <InlineConfirm
        size="sm"
        variant="danger"
        label="Don't apply"
        question="Stop applying to this job?"
        yes="Yes, stop"
        busy={busy === `/questions/job/${jobId}/give-up`}
        onConfirm={() =>
          act(`/questions/job/${jobId}/give-up`, undefined, onDone)
        }
      />
    </div>
  );
}

function QuestionCard({ x }: { x: Question }) {
  const qc = useQueryClient();
  const [value, setValue] = useState(x.best_guess ?? "");
  const { busy, act } = useQuestionsAct();
  const dropCard = () =>
    qc.setQueryData<Questions>(["questions"], (old) =>
      old ? { ...old, rows: old.rows.filter((r) => r.id !== x.id) } : old,
    );

  const file = x.type === "resume" || x.type === "file";
  return (
    <motion.div {...rowMotion} className="mb-3" id={`q-${x.id}`}>
      <Card>
        <div className="flex flex-wrap items-start gap-3">
          <div className="min-w-[240px] flex-1">
            <div className="font-semibold">{x.question || x.type}</div>
            <div className="text-[12.5px] text-muted">
              {x.type}
              {x.options.length > 0 && (
                <> · choices: {x.options.join(" | ")}</>
              )}{" "}
              · first asked {ago(x.created_at)}
            </div>
          </div>
          <Pill
            tone={scoreTone(x.best_score)}
            title="The best Matcher score among the jobs waiting on this question"
          >
            {x.best_score === null ? "no score" : `best score ${x.best_score}`}
          </Pill>
        </div>

        <div className="mt-3 text-[12px] font-medium uppercase tracking-wide text-muted">
          {plural(x.jobs.length, "job")} waiting on this
        </div>
        <ul className="mt-1 divide-y divide-border">
          {x.jobs.map((j) => (
            <li
              key={j.job_id}
              className="flex flex-wrap items-center gap-3 py-2"
            >
              <ScoreRing score={j.score} size={34} />
              <div className="min-w-[220px] flex-1 text-[13px]">
                <JobLink title={j.title} url={j.url} id={j.job_id} />
                {j.company && (
                  <span className="text-text2"> · {j.company}</span>
                )}
                <div className="text-[12px] text-muted">
                  {place(j.location, j.workplace_type)}
                  {j.found_at && <> · found {ago(j.found_at)}</>}
                  {j.other_questions > 0 && (
                    <>
                      {" "}
                      · also waits on{" "}
                      {plural(j.other_questions, "other question")}
                    </>
                  )}
                </div>
              </div>
              {!file && x.jobs.length > 1 && (
                <JobActions jobId={j.job_id} busy={busy} act={act} />
              )}
            </li>
          ))}
        </ul>

        {file ? (
          <p className="mt-2 text-[13px] text-muted">
            File questions can't be answered here: check the resume settings on
            Profile, then run again.
          </p>
        ) : (
          <>
            <form
              className="mt-3 flex flex-wrap items-start gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                if (value.trim())
                  act(`/questions/${x.id}/answer`, { value }, dropCard);
              }}
            >
              {x.options.length ? (
                <Select
                  value={value}
                  onChange={(e) => setValue(e.target.value)}
                  required
                  className="min-w-[220px]"
                  aria-label="Answer"
                >
                  <option value="" disabled>
                    choose…
                  </option>
                  {x.options.map((o) => (
                    <option key={o}>{o}</option>
                  ))}
                </Select>
              ) : x.type === "textarea" ? (
                <Textarea
                  rows={4}
                  value={value}
                  onChange={(e) => setValue(e.target.value)}
                  placeholder="your answer"
                  aria-label="Answer"
                />
              ) : (
                <Input
                  value={value}
                  onChange={(e) => setValue(e.target.value)}
                  placeholder="your answer"
                  className="min-w-[220px] flex-1"
                  inputMode={x.type === "number" ? "numeric" : undefined}
                  aria-label="Answer"
                />
              )}
              <Button
                variant="primary"
                type="submit"
                busy={busy === `/questions/${x.id}/answer`}
                disabled={!value.trim()}
              >
                Save answer
              </Button>
              <Button
                type="button"
                onClick={() =>
                  act(`/questions/${x.id}/undecide`, undefined, dropCard)
                }
                busy={busy === `/questions/${x.id}/undecide`}
              >
                {x.jobs.length > 1
                  ? "Not sure: all back to Matches"
                  : "Not sure: back to Matches"}
              </Button>
              <InlineConfirm
                variant="danger"
                label={x.jobs.length > 1 ? "Don't apply to any" : "Don't apply"}
                question={`Stop applying to ${plural(x.jobs.length, "job")} waiting on this?`}
                yes="Yes, stop"
                onConfirm={() =>
                  act(`/questions/${x.id}/give-up`, undefined, dropCard)
                }
              />
            </form>
            {x.best_guess && (
              <div className="mt-2 text-[13px] text-muted">
                Suggested, not saved yet:{" "}
                {x.guess_note || "the agent's best guess"}. Check it, then save.
              </div>
            )}
          </>
        )}
      </Card>
    </motion.div>
  );
}

function JobCard({
  j,
  cardFor,
  onAnswer,
}: {
  j: WaitingJob;
  cardFor: Map<string, string>;
  onAnswer: (id: string) => void;
}) {
  const qc = useQueryClient();
  const { busy, act } = useQuestionsAct();
  const dropJob = () =>
    qc.setQueryData<Questions>(["questions"], (old) =>
      old
        ? { ...old, jobs: old.jobs.filter((r) => r.job_id !== j.job_id) }
        : old,
    );
  const verdict =
    j.decision === "apply"
      ? "Matcher: apply"
      : j.decision === "review"
        ? "Matcher: needs your call"
        : j.decision
          ? `Matcher: ${j.decision}`
          : null;
  return (
    <motion.div {...rowMotion} className="mb-3">
      <Card>
        <div className="flex flex-wrap items-start gap-3">
          <ScoreRing score={j.score} />
          <div className="min-w-[240px] flex-1">
            <div className="text-[14px]">
              <JobLink title={j.title} url={j.url} id={j.job_id} />
              {j.company && <span className="text-text2"> · {j.company}</span>}
            </div>
            <div className="text-[12.5px] text-muted">
              {place(j.location, j.workplace_type)}
              {j.salary_text && <> · {j.salary_text}</>}
              {j.created_at && <> · found {ago(j.created_at)}</>}
            </div>
          </div>
          {verdict && <Pill tone={scoreTone(j.score)}>{verdict}</Pill>}
          <JobActions jobId={j.job_id} busy={busy} act={act} onDone={dropJob} />
        </div>
        {j.why && (
          <p className="mt-2 line-clamp-3 text-[13px] text-text2">{j.why}</p>
        )}
        {(j.strengths.length > 0 || j.gaps.length > 0) && (
          <div className="mt-2 flex flex-wrap gap-1.5">
            {j.strengths.slice(0, 3).map((s) => (
              <Pill key={`s-${s}`} tone="good">
                {s}
              </Pill>
            ))}
            {j.gaps.slice(0, 3).map(([g, must]) => (
              <Pill
                key={`g-${g}`}
                tone={must ? "bad" : "warn"}
                title={
                  must
                    ? "Must-have the Matcher thinks you lack"
                    : "Nice-to-have gap"
                }
              >
                {g}
              </Pill>
            ))}
          </div>
        )}
        <div className="mt-3 text-[12px] font-medium uppercase tracking-wide text-muted">
          Waiting on {plural(j.questions.length, "question")}
        </div>
        <ul className="mt-1 divide-y divide-border">
          {j.questions.map((qq) => {
            const card = cardFor.get(`${j.job_id}|${norm(qq.question)}`);
            return (
              <li
                key={qq.id}
                className="flex flex-wrap items-center gap-3 py-1.5 text-[13px]"
              >
                <span className="min-w-[220px] flex-1">{qq.question}</span>
                {card && (
                  <Button size="sm" onClick={() => onAnswer(card)}>
                    Answer
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      </Card>
    </motion.div>
  );
}
