import { useQuery, useQueryClient } from "@tanstack/react-query";
import { cn } from "@/lib/utils";
import { Switch } from "@/components/extra";
import { MessageSquareText, Pencil, Search, Trash2 } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useMemo, useState } from "react";
import {
  Button,
  Card,
  Empty,
  InlineConfirm,
  Input,
  Pill,
  Select,
  SkeletonRows,
  Textarea,
} from "@/components/ui";
import { get } from "@/lib/api";
import { useAction } from "@/lib/hooks";
import type { SavedAnswer } from "@/lib/types";
import { ProfileFrame } from "./Profile";

const KEY = ["answers"];

// Topics group question types (the part before ":" in a key such as "years_experience:python").
const TOPICS: [string, string[]][] = [
  ["Years of experience", ["years_experience"]],
  ["Skills", ["has_skill", "has_experience", "skill", "experience_with"]],
  [
    "Work authorization",
    [
      "work_authorization",
      "requires_sponsorship",
      "citizenship",
      "citizenship_or_permanent_residency",
      "visa",
    ],
  ],
  ["Salary", ["salary_expectation", "current_salary", "salary"]],
  [
    "Work arrangements",
    [
      "workplace_ok",
      "workplace_arrangement",
      "commute_ok",
      "willing_to_relocate",
      "location_city",
      "travel_ok",
      "on_call_ok",
      "employment_type_ok",
      "notice_period",
      "start_date",
    ],
  ],
  ["Languages", ["language_proficiency"]],
  [
    "Education and certifications",
    ["education_level", "highest_degree", "certification", "degree"],
  ],
  [
    "Personal and legal",
    [
      "gender",
      "race_ethnicity",
      "veteran_status",
      "disability_status",
      "pronouns",
      "sexual_orientation",
      "age_18_or_older",
      "criminal_record",
      "security_clearance",
      "background_check_consent",
      "non_compete",
    ],
  ],
  [
    "Profile details",
    ["current_title", "current_employer", "linkedin_url", "heard_about_us"],
  ],
];
const WRITTEN = "Written answers";
const OTHER = "Other";

function topicOf(a: SavedAnswer): string {
  if (a.category === "open_ended" || a.field_type === "textarea")
    return WRITTEN;
  const root = (a.key ?? "").split(":")[0];
  return TOPICS.find(([, roots]) => roots.includes(root))?.[0] ?? OTHER;
}

type Kind = "yes" | "no" | "number" | "text" | "written";
const KINDS: { value: Kind; label: string }[] = [
  { value: "yes", label: "Yes" },
  { value: "no", label: "No" },
  { value: "number", label: "Number" },
  { value: "text", label: "Short text" },
  { value: "written", label: "Written (long)" },
];

function kindOf(a: SavedAnswer): Kind {
  const v = a.answer.trim();
  if (/^yes\b/i.test(v)) return "yes";
  if (/^no\b/i.test(v)) return "no";
  if (/^[\d.,$%+\s-]+$/.test(v) && /\d/.test(v)) return "number";
  return v.length > 80 || a.field_type === "textarea" ? "written" : "text";
}

type Sort = "newest" | "oldest" | "used" | "az";
const SORTS: { value: Sort; label: string }[] = [
  { value: "newest", label: "Newest first" },
  { value: "oldest", label: "Oldest first" },
  { value: "used", label: "Most reused" },
  { value: "az", label: "Question A–Z" },
];

function typeLabel(a: SavedAnswer): string | null {
  if (!a.key) return null;
  const [root, detail] = a.key.split(":");
  const words = root.replace(/_/g, " ");
  return detail ? `${words}: ${detail.replace(/_/g, " ")}` : words;
}

function Editor({ a, onClose }: { a: SavedAnswer; onClose: () => void }) {
  const [value, setValue] = useState(a.answer);
  const save = useAction<string>(() => `/answers/${a.id}`, {
    body: (v) => ({ answer: v }),
    refresh: [KEY],
    onDone: (d) => d.ok && onClose(),
  });
  const long = a.field_type === "textarea" || a.answer.length > 80;
  return (
    <form
      className="mt-2 flex flex-col gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate(value);
      }}
    >
      {a.options.length > 0 ? (
        <Select
          value={value}
          onChange={(e) => setValue(e.target.value)}
          aria-label="Answer"
          autoFocus
        >
          {!a.options.includes(value) && <option value={value}>{value}</option>}
          {a.options.map((o) => (
            <option key={o} value={o}>
              {o}
            </option>
          ))}
        </Select>
      ) : long ? (
        <Textarea
          value={value}
          onChange={(e) => setValue(e.target.value)}
          rows={5}
          aria-label="Answer"
          autoFocus
        />
      ) : (
        <Input
          value={value}
          onChange={(e) => setValue(e.target.value)}
          aria-label="Answer"
          autoFocus
        />
      )}
      <div className="flex gap-2">
        <Button
          type="submit"
          size="sm"
          variant="primary"
          busy={save.isPending}
          disabled={!value.trim() || value === a.answer}
        >
          Save
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={onClose}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function Row({ a }: { a: SavedAnswer }) {
  const [editing, setEditing] = useState(false);
  const qc = useQueryClient();
  // Flip the row in place instead of reloading the list, so an answer switched off stays visible (dimmed) and can be
  // switched back on. It leaves the list next time the page loads, since answers kept for one job aren't listed.
  const scope = useAction<boolean>(() => `/answers/${a.id}`, {
    body: (v) => ({ job_only: v }),
    quiet: true,
    onDone: (d, v) => {
      if (!d.ok) return;
      qc.setQueryData<{ answers: SavedAnswer[] }>(KEY, (old) =>
        old
          ? {
              ...old,
              answers: old.answers.map((x) =>
                x.id === a.id ? { ...x, job_only: v } : x,
              ),
            }
          : old,
      );
    },
  });
  const del = useAction<void>(() => `/answers/${a.id}/delete`, {
    refresh: [KEY],
  });
  const type = typeLabel(a);
  return (
    <motion.li
      layout="position"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0, height: 0 }}
      className={cn(
        "border-b border-border px-4 py-3 last:border-b-0",
        a.job_only && "bg-muted/10",
      )}
    >
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <p className="text-[13.5px] font-medium text-text">{a.question}</p>
          <div className="mt-1 flex flex-wrap items-center gap-1.5">
            {type && (
              <Pill tone={a.category === "sensitive" ? "warn" : "muted"}>
                {type}
              </Pill>
            )}
            <span className="text-[12px] text-text3">
              saved {a.created_at.slice(0, 10)}
              {a.use_count > 0
                ? ` · reused ${a.use_count} time${a.use_count === 1 ? "" : "s"}`
                : " · not reused yet"}
            </span>
          </div>
          {editing ? (
            <Editor a={a} onClose={() => setEditing(false)} />
          ) : (
            <p className="mt-1.5 whitespace-pre-wrap text-[13.5px] text-text2">
              {a.answer}
            </p>
          )}
        </div>
        {!editing && (
          <div className="flex shrink-0 items-center gap-2">
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setEditing(true)}
              aria-label="Edit answer"
            >
              <Pencil className="size-3.5" aria-hidden />
              Edit
            </Button>
            <InlineConfirm
              size="sm"
              variant="ghost"
              label={<Trash2 className="size-3.5" aria-label="Delete answer" />}
              question="Delete this answer?"
              yes="Delete"
              busy={del.isPending}
              onConfirm={() => del.mutate()}
            />
          </div>
        )}
      </div>
      {!editing && a.job_id && (
        <div className="mt-2 flex items-center gap-2 text-[12.5px] text-text2">
          <Switch
            on={!a.job_only}
            onChange={(reuse) => scope.mutate(!reuse)}
            disabled={scope.isPending}
            label="Reuse for other jobs"
          />
          {a.job_only ? (
            <span className="text-text3">
              Not reused: kept for {a.company ?? "its job"} only. Switch on to
              reuse it again.
            </span>
          ) : (
            "Reused for other jobs"
          )}
        </div>
      )}
    </motion.li>
  );
}

export function ProfileAnswersPage() {
  const q = useQuery({
    queryKey: KEY,
    queryFn: () => get<{ answers: SavedAnswer[] }>("/answers"),
  });
  const [text, setText] = useState("");
  const [topic, setTopic] = useState("");
  const [kind, setKind] = useState<Kind | "">("");
  const [reuse, setReuse] = useState<"" | "reused" | "job">("");
  const [sort, setSort] = useState<Sort>("newest");
  const all = q.data?.answers ?? [];
  const topics = useMemo(() => {
    const n = new Map<string, number>();
    for (const a of all) n.set(topicOf(a), (n.get(topicOf(a)) ?? 0) + 1);
    return [...TOPICS.map(([t]) => t), WRITTEN, OTHER]
      .filter((t) => n.has(t))
      .map((t) => ({ t, n: n.get(t) ?? 0 }));
  }, [all]);
  const shown = useMemo(() => {
    const t = text.trim().toLowerCase();
    const rows = all.filter(
      (a) =>
        (!t ||
          `${a.question} ${a.answer} ${a.key ?? ""}`
            .toLowerCase()
            .includes(t)) &&
        (!topic || topicOf(a) === topic) &&
        (!kind || kindOf(a) === kind) &&
        (!reuse || (reuse === "job") === a.job_only),
    );
    const by: Record<Sort, (x: SavedAnswer, y: SavedAnswer) => number> = {
      newest: (x, y) => y.created_at.localeCompare(x.created_at),
      oldest: (x, y) => x.created_at.localeCompare(y.created_at),
      used: (x, y) =>
        y.use_count - x.use_count || y.created_at.localeCompare(x.created_at),
      az: (x, y) => x.question.localeCompare(y.question),
    };
    return [...rows].sort(by[sort]);
  }, [all, text, topic, kind, sort, reuse]);
  const filtered = Boolean(text || topic || kind || reuse);
  const jobOnly = all.filter((a) => a.job_only).length;
  return (
    <ProfileFrame
      sub="Your answers to application questions, reused whenever the same question comes up, however it's worded. Answers about one company or job are kept for that job only and shown dimmed."
      toolbar={
        <div className="pt-3">
          <div
            className="mb-2 flex flex-wrap gap-1.5"
            role="group"
            aria-label="Topic"
          >
            {[{ t: "", n: all.length }, ...topics].map(({ t, n }) => (
              <button
                key={t || "all"}
                type="button"
                aria-pressed={topic === t}
                onClick={() => setTopic(topic === t && t ? "" : t)}
                className={cn(
                  "rounded-full border px-3 py-1 text-[12.5px] transition-colors",
                  topic === t
                    ? "border-[var(--btn-bg)] bg-[var(--btn-bg)] text-[var(--btn-fg)]"
                    : "border-border bg-surface text-text2 hover:border-border2 hover:text-text",
                )}
              >
                {t || "All"} <span className="opacity-60">{n}</span>
              </button>
            ))}
          </div>
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <Select
              value={reuse}
              onChange={(e) =>
                setReuse(e.target.value as "" | "reused" | "job")
              }
              aria-label="Reuse"
              className="w-auto"
            >
              <option value="">Reused or not</option>
              <option value="reused">
                Reused for other jobs ({all.length - jobOnly})
              </option>
              <option value="job">Only for one job ({jobOnly})</option>
            </Select>
            <Select
              value={kind}
              onChange={(e) => setKind(e.target.value as Kind | "")}
              aria-label="Answer type"
              className="w-auto"
            >
              <option value="">Any answer</option>
              {KINDS.map((k) => (
                <option key={k.value} value={k.value}>
                  {k.label}
                </option>
              ))}
            </Select>
            <Select
              value={sort}
              onChange={(e) => setSort(e.target.value as Sort)}
              aria-label="Sort"
              className="w-auto"
            >
              {SORTS.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </Select>
            {filtered && (
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  setText("");
                  setTopic("");
                  setKind("");
                  setReuse("");
                }}
              >
                Clear filters
              </Button>
            )}
            <span className="text-[13px] text-text3">
              {q.isLoading
                ? ""
                : filtered
                  ? `${shown.length} of ${all.length}`
                  : `${all.length} answers`}
            </span>
            <div className="relative ml-auto w-full max-w-xs">
              <Search
                className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-text3"
                aria-hidden
              />
              <Input
                value={text}
                onChange={(e) => setText(e.target.value)}
                placeholder="Search questions and answers"
                className="pl-8"
                aria-label="Search answers"
              />
            </div>
          </div>
        </div>
      }
    >
      {q.isLoading ? (
        <SkeletonRows n={5} h="h-16" />
      ) : shown.length === 0 ? (
        <Empty icon={<MessageSquareText className="size-5" />}>
          {all.length === 0
            ? "No saved answers yet. Answers you give on the Questions page appear here."
            : "Nothing matches."}
        </Empty>
      ) : (
        <Card className="p-0">
          <ul>
            <AnimatePresence initial={false}>
              {shown.map((a) => (
                <Row key={a.id} a={a} />
              ))}
            </AnimatePresence>
          </ul>
        </Card>
      )}
    </ProfileFrame>
  );
}
