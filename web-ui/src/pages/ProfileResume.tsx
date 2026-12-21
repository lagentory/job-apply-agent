/** Profile > Resume: your resume first, LinkedIn as a second view (docs/workflow/20-profile-settings-redesign.md §2).
 * Edits are saved as corrections (profile_extras.yaml), so they survive re-importing the file. */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeftRight,
  BookOpenCheck,
  ChevronDown,
  Download,
  EyeOff,
  FileText,
  Pencil,
  Plus,
  RefreshCw,
  Upload,
  X,
} from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import {
  type DragEvent,
  type ReactNode,
  useEffect,
  useRef,
  useState,
} from "react";
import { toast } from "sonner";
import { CopyButton, OpenInChrome } from "@/components/extra";
import {
  Button,
  Card,
  Empty,
  InlineConfirm,
  Input,
  Pill,
  Section,
  Segmented,
  SkeletonRows,
  Textarea,
} from "@/components/ui";
import { get, post } from "@/lib/api";
import { showDone, useAction } from "@/lib/hooks";
import { rowMotion } from "@/lib/motion";
import type { Profile } from "@/lib/types";
import { cn, local } from "@/lib/utils";
import { ProfileFrame, useProfile } from "./Profile";

interface Experience {
  company: string;
  title: string;
  location?: string | null;
  start?: string | null;
  end?: string | null;
  current?: boolean;
  summary?: string | null;
  bullets?: string[];
  skills?: string[];
}
interface Education {
  school: string;
  degree?: string | null;
  start?: string | null;
  end?: string | null;
}
interface Activity {
  organization: string;
  role?: string | null;
  start?: string | null;
  end?: string | null;
  description?: string | null;
}
interface Contact {
  email?: string | null;
  phone?: string | null;
  location?: string | null;
  linkedin_url?: string | null;
  work_status?: string | null;
  other_urls?: string[];
}
interface FullProfile {
  name: string;
  headline?: string | null;
  reviewed_at?: string | null;
  source_info: Record<string, { file?: string | null; imported_at?: string }>;
  contact: Contact;
  summary: string[];
  skills: string[];
  experience: Experience[];
  education: Education[];
  certifications: string[];
  languages: string[];
  activities?: Activity[];
}
interface RenderInfo {
  pdf: string | null;
  docx: string | null;
  rendered_at: string | null;
  stale: boolean;
  layout: { font: string; font_size: number; margin_in: number };
}
type ProfileData = Profile & { render?: RenderInfo };

const VIEW_KEY = "jobagent.resume.view";
const fileUrl = (path: string) => `/files?path=${encodeURIComponent(path)}`;

export function ProfileResumePage() {
  const q = useProfile();
  const d = q.data as ProfileData | undefined;
  const c = useCompare();
  const [view, setViewState] = useState<"mine" | "linkedin">(() =>
    localStorage.getItem(VIEW_KEY) === "linkedin" ? "linkedin" : "mine",
  );
  const setView = (v: "mine" | "linkedin") => {
    localStorage.setItem(VIEW_KEY, v);
    setViewState(v);
  };
  const differ =
    c.data?.items.filter((i) => i.status === "differs").length ?? 0;
  const oneSide = (c.data?.items.length ?? 0) - differ;
  return (
    <ProfileFrame
      sub="Your resume, as the agent uses it: every answer and tailored resume comes from here. Edit it in place; LinkedIn is a second view."
      toolbar={
        <div className="pt-3">
          <Segmented<"mine" | "linkedin">
            value={view}
            onChange={setView}
            options={[
              { value: "mine", label: "My resume" },
              {
                value: "linkedin",
                label: c.data?.synced_at
                  ? `Compare with LinkedIn (${differ} differ · ${oneSide} on one side)`
                  : "Compare with LinkedIn",
              },
            ]}
          />
        </div>
      }
    >
      {!d ? (
        <SkeletonRows n={3} h="h-32" />
      ) : view === "mine" ? (
        <MyResume
          d={d}
          compare={c.data}
          onCompare={() => setView("linkedin")}
        />
      ) : (
        <CompareView />
      )}
    </ProfileFrame>
  );
}

function useCompare() {
  return useQuery({
    queryKey: ["linkedin-compare"],
    queryFn: () => get<LinkedInCompare>("/profile/linkedin"),
    refetchInterval: (query) => (query.state.data?.running ? 4000 : false),
  });
}

// ================================================================== My resume

function MyResume({
  d,
  compare,
  onCompare,
}: {
  d: ProfileData;
  compare?: LinkedInCompare;
  onCompare: () => void;
}) {
  const p = d.profile as FullProfile | null;
  const [more, setMore] = useState(false);
  if (!p)
    return (
      <div className="flex flex-col gap-6">
        <Card>
          <Empty icon={<BookOpenCheck size={22} />}>
            No profile yet. Upload your resume below, then click “Use as my
            profile”.
          </Empty>
        </Card>
        <ResumeFiles d={d} />
      </div>
    );
  const differs = (
    kind: string,
    match: (r: Record<string, unknown>) => boolean,
  ) =>
    compare?.items.find(
      (i) =>
        i.kind === kind &&
        i.status === "differs" &&
        !!i.resume &&
        typeof i.resume === "object" &&
        match(i.resume as Record<string, unknown>),
    );
  return (
    <div className="flex flex-col gap-5">
      <TopStrip d={d} p={p} />
      <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_360px]">
        <div className="flex min-w-0 flex-col gap-4">
          <ContactCard p={p} />
          <ListCard
            title="Summary"
            section="summary"
            items={p.summary}
            paragraphs
          />
          <EntriesCard
            title="Experience"
            section="experience"
            entries={p.experience}
            line={(e) => (
              <>
                <b className="font-medium">{e.title}</b>, {e.company}
                <span className="block text-[12.5px] text-muted">
                  {[e.start, e.end || (e.current ? "Present" : "")]
                    .filter(Boolean)
                    .join(" – ")}
                  {e.location ? ` · ${e.location}` : ""}
                  {e.bullets?.length ? ` · ${e.bullets.length} bullets` : ""}
                </span>
              </>
            )}
            detail={(e) =>
              e.bullets?.length ? (
                <ul className="mt-1.5 list-disc pl-5 text-[13px] text-text2">
                  {e.bullets.map((b, j) => (
                    <li key={j} className="my-0.5">
                      {b}
                    </li>
                  ))}
                </ul>
              ) : null
            }
            differs={(e) =>
              differs(
                "experience",
                (r) => r.company === e.company && r.title === e.title,
              )
            }
            onCompare={onCompare}
            fields={EXPERIENCE_FIELDS}
          />
          <EntriesCard
            title="Education"
            section="education"
            entries={p.education}
            line={(e) => (
              <>
                {e.degree ? `${e.degree}, ` : ""}
                <b className="font-medium">{e.school}</b>
                <span className="block text-[12.5px] text-muted">
                  {[e.start, e.end].filter(Boolean).join(" – ")}
                </span>
              </>
            )}
            differs={(e) => differs("education", (r) => r.school === e.school)}
            onCompare={onCompare}
            fields={EDUCATION_FIELDS}
          />
          <ChipsCard title="Skills" section="skills" items={p.skills} />
          <ListCard
            title="Certifications"
            section="certifications"
            items={p.certifications}
          />
          <ChipsCard
            title="Languages"
            section="languages"
            items={p.languages}
          />
          {(p.activities?.length ?? 0) > 0 && (
            <EntriesCard
              title="Activities"
              section="activities"
              entries={p.activities ?? []}
              line={(e) => (
                <>
                  <b className="font-medium">{e.organization}</b>
                  {e.role ? `, ${e.role}` : ""}
                  <span className="block text-[12.5px] text-muted">
                    {[e.start, e.end].filter(Boolean).join(" – ")}
                  </span>
                </>
              )}
              fields={ACTIVITY_FIELDS}
            />
          )}
          <ResumeFiles d={d} />
          <div>
            <button
              type="button"
              onClick={() => setMore((m) => !m)}
              className="inline-flex items-center gap-1 text-[13px] text-muted hover:text-text"
            >
              <ChevronDown
                size={14}
                className={cn("transition-transform", more && "rotate-180")}
              />{" "}
              More
            </button>
            {more && (
              <div className="mt-3">
                <Extras key={d.extras} d={d} />
              </div>
            )}
          </div>
        </div>
        <RenderPanel d={d} />
      </div>
    </div>
  );
}

function TopStrip({ d, p }: { d: ProfileData; p: FullProfile }) {
  const approve = useAction(() => "/profile/approve", {
    refresh: [["profile"]],
  });
  const src = p.source_info.resume;
  return (
    <Card className="flex flex-wrap items-center gap-x-4 gap-y-2 py-3 text-[13.5px]">
      <span className="inline-flex items-center gap-1.5">
        <FileText size={15} className="text-muted" />
        Built from{" "}
        <b className="font-medium">
          {src?.file ? src.file.split(/[\\/]/).pop() : "your resume"}
        </b>
        {src?.imported_at && (
          <span className="text-muted">
            (imported {local(src.imported_at)})
          </span>
        )}
      </span>
      <a href="#resume-files" className="text-[13px]">
        Replace file
      </a>
      <span className="ml-auto inline-flex items-center gap-2">
        {p.reviewed_at ? (
          <Pill tone="good">approved {local(p.reviewed_at)}</Pill>
        ) : (
          <Pill tone="warn">not approved yet</Pill>
        )}
        {!p.reviewed_at && (
          <Button
            size="sm"
            variant="primary"
            busy={approve.isPending}
            onClick={() => approve.mutate()}
          >
            Review & approve
          </Button>
        )}
      </span>
      {d.current && (
        <span className="w-full text-[12.5px] text-muted">
          Running now: {d.current.kind.replaceAll("_", " ")} (see Today).
        </span>
      )}
    </Card>
  );
}

/** Save one edit; resolves to true when it was saved. */
function useEdit() {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const save = async (body: {
    section: string;
    value?: unknown;
    index?: number;
    remove?: boolean;
  }) => {
    setBusy(true);
    try {
      const r = await post("/profile/resume/edit", body);
      showDone(r);
      if (r.ok) {
        await qc.invalidateQueries({ queryKey: ["profile"] });
        void qc.invalidateQueries({ queryKey: ["linkedin-compare"] });
        void qc.invalidateQueries({ queryKey: ["nav"] });
      }
      return r.ok;
    } catch (e) {
      toast.error((e as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  };
  return { save, busy };
}

function SectionCard({
  title,
  count,
  action,
  children,
}: {
  title: string;
  count?: number;
  action?: ReactNode;
  children: ReactNode;
}) {
  return (
    <Card className="flex flex-col gap-2 py-3">
      <div className="flex items-center gap-2">
        <h3 className="text-[14.5px] font-semibold">{title}</h3>
        {count !== undefined && (
          <span className="text-[12.5px] text-muted">{count}</span>
        )}
        <span className="ml-auto flex items-center gap-1">{action}</span>
      </div>
      {children}
    </Card>
  );
}

function EditButton({
  onClick,
  label = "Edit",
}: {
  onClick: () => void;
  label?: string;
}) {
  return (
    <Button size="sm" variant="ghost" onClick={onClick}>
      {label === "Add" ? <Plus size={13} /> : <Pencil size={13} />} {label}
    </Button>
  );
}

function FormActions({
  busy,
  onSave,
  onCancel,
  extra,
}: {
  busy: boolean;
  onSave: () => void;
  onCancel: () => void;
  extra?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2 pt-1">
      <Button size="sm" variant="primary" busy={busy} onClick={onSave}>
        Save
      </Button>
      <Button size="sm" variant="ghost" onClick={onCancel}>
        Cancel
      </Button>
      <span className="ml-auto">{extra}</span>
    </div>
  );
}

function Labeled({
  label,
  children,
  wide,
}: {
  label: string;
  children: ReactNode;
  wide?: boolean;
}) {
  return (
    <label
      className={cn(
        "flex flex-col gap-1 text-[12.5px] text-muted",
        wide && "sm:col-span-2",
      )}
    >
      {label}
      {children}
    </label>
  );
}

const CONTACT_FIELDS = [
  ["email", "Email"],
  ["phone", "Phone"],
  ["location", "Location"],
  ["linkedin_url", "LinkedIn address"],
  ["work_status", "Work status (e.g. Canadian citizen)"],
] as const;

function ContactCard({ p }: { p: FullProfile }) {
  const { save, busy } = useEdit();
  const [edit, setEdit] = useState(false);
  const initial = (): Record<string, string> => ({
    name: p.name,
    headline: p.headline ?? "",
    ...Object.fromEntries(CONTACT_FIELDS.map(([k]) => [k, p.contact[k] ?? ""])),
  });
  const [v, setV] = useState<Record<string, string>>(initial);
  useEffect(() => setV(initial()), [p]); // eslint-disable-line react-hooks/exhaustive-deps
  const set = (k: string, x: string) => setV((o) => ({ ...o, [k]: x }));
  const c = p.contact;
  return (
    <SectionCard
      title="Contact"
      action={!edit && <EditButton onClick={() => setEdit(true)} />}
    >
      {!edit ? (
        <div className="text-[13.5px]">
          <b className="text-[17px]">{p.name}</b>
          {p.headline && <span className="ml-2 text-text2">{p.headline}</span>}
          <div className="text-[13px] text-muted">
            {[c.location, c.email, c.phone, c.linkedin_url]
              .filter(Boolean)
              .join(" · ")}
            {c.work_status ? ` · ${c.work_status}` : ""}
          </div>
        </div>
      ) : (
        <div className="grid gap-2.5 sm:grid-cols-2">
          <Labeled label="Name">
            <Input
              value={v.name}
              onChange={(e) => set("name", e.target.value)}
            />
          </Labeled>
          <Labeled label="Headline">
            <Input
              value={v.headline}
              onChange={(e) => set("headline", e.target.value)}
            />
          </Labeled>
          {CONTACT_FIELDS.map(([k, l]) => (
            <Labeled key={k} label={l}>
              <Input value={v[k]} onChange={(e) => set(k, e.target.value)} />
            </Labeled>
          ))}
          <div className="sm:col-span-2">
            <FormActions
              busy={busy}
              onCancel={() => {
                setV(initial());
                setEdit(false);
              }}
              onSave={async () => {
                const before = initial();
                let ok = true;
                if (v.name !== before.name)
                  ok = (await save({ section: "name", value: v.name })) && ok;
                if (v.headline !== before.headline)
                  ok =
                    (await save({ section: "headline", value: v.headline })) &&
                    ok;
                if (CONTACT_FIELDS.some(([k]) => v[k] !== before[k]))
                  ok =
                    (await save({
                      section: "contact",
                      value: {
                        ...c,
                        ...Object.fromEntries(
                          CONTACT_FIELDS.map(([k]) => [k, v[k]]),
                        ),
                      },
                    })) && ok;
                if (ok) setEdit(false);
              }}
            />
          </div>
        </div>
      )}
    </SectionCard>
  );
}

/** Summary paragraphs, or certifications one per line. */
function ListCard({
  title,
  section,
  items,
  paragraphs,
}: {
  title: string;
  section: string;
  items: string[];
  paragraphs?: boolean;
}) {
  const { save, busy } = useEdit();
  const [edit, setEdit] = useState(false);
  const join = (xs: string[]) => xs.join(paragraphs ? "\n\n" : "\n");
  const [text, setText] = useState(join(items));
  useEffect(() => setText(join(items)), [items]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <SectionCard
      title={title}
      count={paragraphs ? undefined : items.length}
      action={
        !edit && (
          <EditButton
            onClick={() => setEdit(true)}
            label={items.length ? "Edit" : "Add"}
          />
        )
      }
    >
      {!edit ? (
        items.length ? (
          paragraphs ? (
            <div className="text-[13.5px] text-text2">
              {items.map((s, i) => (
                <p key={i} className="my-1">
                  {s}
                </p>
              ))}
            </div>
          ) : (
            <ul className="list-disc pl-5 text-[13.5px] text-text2">
              {items.map((s) => (
                <li key={s}>{s}</li>
              ))}
            </ul>
          )
        ) : (
          <span className="text-[13px] text-muted">Nothing yet.</span>
        )
      ) : (
        <>
          <Textarea
            rows={paragraphs ? 6 : Math.max(3, items.length + 1)}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          <span className="text-[12px] text-muted">
            {paragraphs
              ? "Leave a blank line between paragraphs."
              : "One per line."}
          </span>
          <FormActions
            busy={busy}
            onCancel={() => {
              setText(join(items));
              setEdit(false);
            }}
            onSave={async () => {
              const value = paragraphs
                ? text
                    .split(/\n\s*\n/)
                    .map((s) => s.replace(/\s*\n\s*/g, " ").trim())
                : text.split("\n");
              if (await save({ section, value })) setEdit(false);
            }}
          />
        </>
      )}
    </SectionCard>
  );
}

function ChipsCard({
  title,
  section,
  items,
}: {
  title: string;
  section: string;
  items: string[];
}) {
  const { save, busy } = useEdit();
  const [adding, setAdding] = useState("");
  const add = async () => {
    const xs = adding
      .split(",")
      .map((s) => s.trim())
      .filter(
        (s) => s && !items.some((i) => i.toLowerCase() === s.toLowerCase()),
      );
    if (xs.length && (await save({ section, value: [...items, ...xs] })))
      setAdding("");
  };
  return (
    <SectionCard title={title} count={items.length}>
      <div className="flex flex-wrap items-center gap-1.5">
        {items.map((s) => (
          <span
            key={s}
            className="inline-flex items-center gap-1 rounded-full bg-surface2 py-0.5 pr-1 pl-2.5 text-[12.5px]"
          >
            {s}
            <button
              type="button"
              aria-label={`Remove ${s}`}
              disabled={busy}
              onClick={() =>
                save({ section, value: items.filter((x) => x !== s) })
              }
              className="rounded-full p-0.5 text-muted hover:bg-border hover:text-text"
            >
              <X size={11} />
            </button>
          </span>
        ))}
        <form
          className="inline-flex items-center gap-1"
          onSubmit={(e) => {
            e.preventDefault();
            void add();
          }}
        >
          <Input
            value={adding}
            onChange={(e) => setAdding(e.target.value)}
            placeholder={`Add ${title.toLowerCase()}…`}
            className="h-7 w-44 text-[12.5px]"
            aria-label={`Add ${title.toLowerCase()}`}
          />
          <Button
            size="sm"
            type="submit"
            variant="ghost"
            disabled={!adding.trim()}
            busy={busy}
          >
            <Plus size={13} /> Add
          </Button>
        </form>
      </div>
    </SectionCard>
  );
}

type FieldSpec = {
  key: string;
  label: string;
  kind?: "lines" | "bool" | "text";
  wide?: boolean;
  required?: boolean;
};
const EXPERIENCE_FIELDS: FieldSpec[] = [
  { key: "title", label: "Title", required: true },
  { key: "company", label: "Company", required: true },
  { key: "start", label: "Start (as written, e.g. November 2020)" },
  { key: "end", label: "End (empty when you work here now)" },
  { key: "location", label: "Location" },
  { key: "current", label: "I work here now", kind: "bool" },
  { key: "summary", label: "Intro line (optional)", kind: "text", wide: true },
  { key: "bullets", label: "Bullets: one per line", kind: "lines", wide: true },
  {
    key: "skills",
    label: "Skills for this role: one per line",
    kind: "lines",
    wide: true,
  },
];
const EDUCATION_FIELDS: FieldSpec[] = [
  { key: "school", label: "School", required: true },
  { key: "degree", label: "Degree" },
  { key: "start", label: "Start" },
  { key: "end", label: "End" },
];
const ACTIVITY_FIELDS: FieldSpec[] = [
  { key: "organization", label: "Organization", required: true },
  { key: "role", label: "Role" },
  { key: "start", label: "Start" },
  { key: "end", label: "End" },
  { key: "description", label: "Description", kind: "text", wide: true },
];

function EntriesCard<E extends object>({
  title,
  section,
  entries,
  line,
  detail,
  differs,
  onCompare,
  fields,
}: {
  title: string;
  section: string;
  entries: E[];
  line: (e: E) => ReactNode;
  detail?: (e: E) => ReactNode;
  differs?: (e: E) => Diff | undefined;
  onCompare?: () => void;
  fields: FieldSpec[];
}) {
  const [editing, setEditing] = useState<number | "new" | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  return (
    <SectionCard
      title={title}
      count={entries.length}
      action={
        editing === null && (
          <EditButton onClick={() => setEditing("new")} label="Add" />
        )
      }
    >
      <div className="flex flex-col divide-y divide-border">
        {editing === "new" && (
          <EntryForm
            section={section}
            fields={fields}
            onDone={() => setEditing(null)}
          />
        )}
        {entries.map((e, i) =>
          editing === i ? (
            <EntryForm
              key={i}
              section={section}
              fields={fields}
              index={i}
              entry={e as Record<string, unknown>}
              onDone={() => setEditing(null)}
            />
          ) : (
            <EntryRow
              key={i}
              line={line(e)}
              detail={detail?.(e)}
              open={open === i}
              onToggle={() => setOpen(open === i ? null : i)}
              diff={differs?.(e)}
              onCompare={onCompare}
              onEdit={() => setEditing(i)}
            />
          ),
        )}
        {!entries.length && editing === null && (
          <span className="py-1 text-[13px] text-muted">Nothing yet.</span>
        )}
      </div>
    </SectionCard>
  );
}

function EntryRow({
  line,
  detail,
  open,
  onToggle,
  diff,
  onCompare,
  onEdit,
}: {
  line: ReactNode;
  detail?: ReactNode;
  open: boolean;
  onToggle: () => void;
  diff?: Diff;
  onCompare?: () => void;
  onEdit: () => void;
}) {
  const [showDiff, setShowDiff] = useState(false);
  return (
    <div className="py-2 text-[13.5px] first:pt-0 last:pb-0">
      <div className="flex items-start gap-2">
        <button
          type="button"
          className="flex min-w-0 flex-1 items-start gap-1.5 text-left"
          onClick={onToggle}
          disabled={!detail}
        >
          <span className="min-w-0 flex-1">{line}</span>
          {detail && (
            <ChevronDown
              size={15}
              className={cn(
                "mt-0.5 shrink-0 text-muted transition-transform",
                open && "rotate-180",
              )}
            />
          )}
        </button>
        {diff && (
          <button
            type="button"
            onClick={() => setShowDiff((s) => !s)}
            className="shrink-0"
            aria-expanded={showDiff}
          >
            <Pill tone="warn">LinkedIn differs</Pill>
          </button>
        )}
        <EditButton onClick={onEdit} />
      </div>
      <AnimatePresence initial={false}>
        {open && detail && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            className="overflow-hidden"
          >
            {detail}
          </motion.div>
        )}
      </AnimatePresence>
      {diff && showDiff && (
        <div className="mt-2 grid gap-2 text-[13px] sm:grid-cols-2">
          <div className="rounded-control bg-surface2 px-3 py-2">
            <div className="mb-0.5 text-[11.5px] text-muted uppercase">
              Your resume
            </div>
            <Value v={diff.resume} />
          </div>
          <div className="rounded-control bg-surface2 px-3 py-2">
            <div className="mb-0.5 text-[11.5px] text-muted uppercase">
              LinkedIn
            </div>
            <Value v={diff.linkedin} />
          </div>
          <div className="sm:col-span-2">
            <Button size="sm" variant="ghost" onClick={onCompare}>
              <ArrowLeftRight size={13} /> Decide in Compare with LinkedIn
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

function EntryForm({
  section,
  fields,
  index,
  entry,
  onDone,
}: {
  section: string;
  fields: FieldSpec[];
  index?: number;
  entry?: Record<string, unknown>;
  onDone: () => void;
}) {
  const { save, busy } = useEdit();
  const [v, setV] = useState<Record<string, unknown>>(() =>
    Object.fromEntries(
      fields.map((f) => [
        f.key,
        f.kind === "lines"
          ? ((entry?.[f.key] as string[] | undefined) ?? []).join("\n")
          : (entry?.[f.key] ?? (f.kind === "bool" ? false : "")),
      ]),
    ),
  );
  const set = (k: string, x: unknown) => setV((o) => ({ ...o, [k]: x }));
  const missing = fields
    .filter((f) => f.required && !String(v[f.key] ?? "").trim())
    .map((f) => f.label);
  return (
    <div className="grid gap-2.5 py-2 sm:grid-cols-2">
      {fields.map((f) =>
        f.kind === "bool" ? (
          <label
            key={f.key}
            className="flex items-center gap-2 self-end pb-2 text-[13px]"
          >
            <input
              type="checkbox"
              checked={Boolean(v[f.key])}
              onChange={(e) => set(f.key, e.target.checked)}
            />{" "}
            {f.label}
          </label>
        ) : (
          <Labeled key={f.key} label={f.label} wide={f.wide}>
            {f.kind === "lines" || f.kind === "text" ? (
              <Textarea
                rows={f.kind === "lines" ? 5 : 2}
                value={String(v[f.key] ?? "")}
                onChange={(e) => set(f.key, e.target.value)}
              />
            ) : (
              <Input
                value={String(v[f.key] ?? "")}
                onChange={(e) => set(f.key, e.target.value)}
              />
            )}
          </Labeled>
        ),
      )}
      <div className="sm:col-span-2">
        <FormActions
          busy={busy}
          onCancel={onDone}
          onSave={async () => {
            if (missing.length) {
              toast.error(`Fill in: ${missing.join(", ")}`);
              return;
            }
            const value = Object.fromEntries(
              fields.map((f) => [
                f.key,
                f.kind === "lines"
                  ? String(v[f.key] ?? "").split("\n")
                  : v[f.key],
              ]),
            );
            if (await save({ section, value, index })) onDone();
          }}
          extra={
            index !== undefined && (
              <InlineConfirm
                size="sm"
                variant="danger"
                label="Remove"
                question="Remove this entry from your resume profile? It's saved as a correction; the resume file isn't changed."
                yes="Yes, remove"
                onConfirm={async () => {
                  if (await save({ section, index, remove: true })) onDone();
                }}
              />
            )
          }
        />
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ rendered resume

const FONTS = [
  "Calibri",
  "Arial",
  "Helvetica",
  "Georgia",
  "Garamond",
  "Times New Roman",
  "Cambria",
];

function RenderPanel({ d }: { d: ProfileData }) {
  const qc = useQueryClient();
  const r = d.render;
  const render = useAction(() => "/profile/resume/render", {
    refresh: [["profile"]],
  });
  const [layoutOpen, setLayoutOpen] = useState(false);
  const rendering = d.current?.kind === "render";
  const busy = render.isPending || rendering;
  useEffect(() => {
    if (!rendering) return;
    const t = setInterval(
      () => void qc.invalidateQueries({ queryKey: ["profile"] }),
      3000,
    );
    return () => clearInterval(t);
  }, [rendering, qc]);
  return (
    <div className="xl:sticky xl:top-[calc(var(--pin-h,0px)+16px)] xl:self-start">
      <Card className="flex flex-col gap-3">
        <div className="flex items-center gap-2">
          <h3 className="text-[14.5px] font-semibold">Rendered resume</h3>
          <Button
            size="sm"
            variant="ghost"
            className="ml-auto"
            onClick={() => setLayoutOpen((o) => !o)}
            aria-expanded={layoutOpen}
          >
            Layout{" "}
            <ChevronDown
              size={13}
              className={cn("transition-transform", layoutOpen && "rotate-180")}
            />
          </Button>
        </div>
        {layoutOpen && r && <LayoutMenu layout={r.layout} />}
        <div className="flex flex-wrap items-center gap-2 text-[13px]">
          {busy ? (
            <span className="inline-flex items-center gap-2">
              <span className="live-dot" /> Rendering…
            </span>
          ) : !r?.rendered_at ? (
            <span className="text-muted">Not rendered yet.</span>
          ) : r.stale ? (
            <span className="text-warn">
              Changed since the last render ({r.rendered_at})
            </span>
          ) : (
            <span className="text-good">Up to date · {r.rendered_at}</span>
          )}
          <Button
            size="sm"
            variant={r?.stale ? "primary" : "secondary"}
            className="ml-auto"
            busy={busy}
            onClick={() => render.mutate()}
          >
            <RefreshCw size={13} /> Render now
          </Button>
        </div>
        {r?.pdf ? (
          <iframe
            key={r.rendered_at}
            title="Rendered resume"
            src={`${fileUrl(r.pdf)}#toolbar=0&view=FitH`}
            className="h-[520px] w-full rounded-control border border-border bg-white"
          />
        ) : (
          <div className="grid h-40 place-items-center rounded-control border border-dashed border-border2 text-[13px] text-muted">
            The PDF shows here once rendered.
          </div>
        )}
        <div className="flex flex-wrap gap-3 text-[13px]">
          {r?.pdf && (
            <a
              href={fileUrl(r.pdf)}
              download
              className="inline-flex items-center gap-1"
            >
              <Download size={13} /> PDF
            </a>
          )}
          {r?.docx && (
            <a
              href={fileUrl(r.docx)}
              download
              className="inline-flex items-center gap-1"
            >
              <Download size={13} /> DOCX
            </a>
          )}
        </div>
      </Card>
    </div>
  );
}

function LayoutMenu({ layout }: { layout: RenderInfo["layout"] }) {
  const qc = useQueryClient();
  const saveOne = async (key: string, value: unknown) => {
    try {
      const r = await post("/settings", {
        changes: { [key]: value },
        reset: [],
      });
      if (!r.ok) showDone(r);
      await qc.invalidateQueries({ queryKey: ["profile"] });
    } catch (e) {
      toast.error((e as Error).message);
    }
  };
  const fonts = FONTS.includes(layout.font) ? FONTS : [layout.font, ...FONTS];
  return (
    <div className="grid grid-cols-3 gap-2 rounded-control bg-surface2 p-2.5">
      <Labeled label="Font">
        <select
          className="h-8 rounded-control border border-border bg-surface px-1.5 text-[13px] text-text"
          value={layout.font}
          onChange={(e) => saveOne("resume.font", e.target.value)}
        >
          {fonts.map((f) => (
            <option key={f}>{f}</option>
          ))}
        </select>
      </Labeled>
      <Labeled label="Size (pt)">
        <NumberBox
          value={layout.font_size}
          min={8}
          max={14}
          step={0.5}
          onCommit={(n) => saveOne("resume.font_size", n)}
        />
      </Labeled>
      <Labeled label="Margins (in)">
        <NumberBox
          value={layout.margin_in}
          min={0.3}
          max={1.5}
          step={0.05}
          onCommit={(n) => saveOne("resume.margin_in", n)}
        />
      </Labeled>
      <span className="col-span-3 text-[12px] text-muted">
        Saved straight away; click Render now to see it.
      </span>
    </div>
  );
}

function NumberBox({
  value,
  min,
  max,
  step,
  onCommit,
}: {
  value: number;
  min: number;
  max: number;
  step: number;
  onCommit: (n: number) => void;
}) {
  const [v, setV] = useState(String(value));
  useEffect(() => setV(String(value)), [value]);
  const commit = () => {
    const n = Number(v);
    if (Number.isFinite(n) && n !== value)
      onCommit(Math.min(max, Math.max(min, n)));
  };
  return (
    <Input
      type="number"
      value={v}
      min={min}
      max={max}
      step={step}
      onChange={(e) => setV(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) =>
        e.key === "Enter" && (e.target as HTMLInputElement).blur()
      }
      className="h-8 text-right"
    />
  );
}

// ================================================================== Compare with LinkedIn

const GROUP_ORDER: Diff["status"][] = [
  "differs",
  "only_linkedin",
  "only_resume",
];

function CompareView() {
  const qc = useQueryClient();
  const q = useCompare();
  const sync = useAction(() => "/profile/linkedin/sync", {
    refresh: [["linkedin-compare"]],
  });
  const reset = useAction(() => "/profile/linkedin/kept/reset", {
    refresh: [["linkedin-compare"]],
  });
  const c = q.data;
  const [section, setSection] = useState<string>("all");
  const [folded, setFolded] = useState<Record<string, boolean>>({
    only_linkedin: true,
    only_resume: true,
  });
  const [bulk, setBulk] = useState("");
  // progress: differences open when you arrived that are gone now
  const [start, setStart] = useState<number | null>(null);
  const differs = c?.items.filter((i) => i.status === "differs").length ?? 0;
  useEffect(() => {
    if (c?.ready && start === null) setStart(differs);
  }, [c?.ready, differs, start]);
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ["linkedin-compare"] });
    void qc.invalidateQueries({ queryKey: ["profile"] });
  };
  const sections = [...new Set((c?.items ?? []).map((i) => i.section))];
  const inSection = (c?.items ?? []).filter(
    (i) => section === "all" || i.section === section,
  );
  const runAll = async (what: "copy" | "keep", items: Diff[]) => {
    setBulk(`${what}:${items[0]?.status}`);
    let n = 0;
    for (const i of items) {
      try {
        const r = await post(
          what === "copy"
            ? `/profile/linkedin/${i.id}/copy`
            : `/profile/linkedin/${i.id}/keep`,
          what === "keep" ? { keep: true } : undefined,
        );
        if (!r.ok) {
          showDone(r);
          break;
        }
        n++;
      } catch (e) {
        toast.error((e as Error).message);
        break;
      }
    }
    if (n)
      toast.success(
        what === "copy"
          ? `Copied ${n} to your resume profile.`
          : `Kept ${n} as they are.`,
      );
    setBulk("");
    refresh();
  };
  return (
    <div className="flex flex-col gap-4">
      <Card className="flex flex-wrap items-center gap-3 text-[13.5px]">
        <div className="min-w-0 flex-1">
          {c?.running === "linkedin_sync" ? (
            <span className="inline-flex items-center gap-2">
              <span className="live-dot" /> Reading your LinkedIn profile in Job
              Agent Chrome…
            </span>
          ) : c?.synced_at ? (
            <>
              LinkedIn last read {local(c.synced_at)}.{" "}
              {start !== null && start > 0 && (
                <span className="font-medium">
                  {start - differs} of {start} differences decided.
                </span>
              )}
            </>
          ) : (
            <span className="text-muted">
              Your LinkedIn profile hasn't been read yet.
            </span>
          )}
          <div className="text-[12.5px] text-muted">
            Reading is read-only. Copying adds the item to your corrections;
            updating LinkedIn fills its form in Job Agent Chrome and you click
            Save there.
          </div>
          {start !== null && start > 0 && (
            <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface2">
              <div
                className="h-full rounded-full bg-good transition-[width]"
                style={{ width: `${((start - differs) / start) * 100}%` }}
              />
            </div>
          )}
        </div>
        <div className="flex flex-col items-end gap-1.5">
          <Button
            onClick={() => sync.mutate()}
            busy={sync.isPending || c?.running === "linkedin_sync"}
          >
            <RefreshCw size={14} />{" "}
            {c?.synced_at ? "Read LinkedIn again" : "Read my LinkedIn profile"}
          </Button>
          {c?.profile_url && (
            <OpenInChrome url={c.profile_url}>My LinkedIn profile</OpenInChrome>
          )}
        </div>
      </Card>

      {c && !c.ready && c.missing === "profile" && (
        <Empty>Import your resume first.</Empty>
      )}
      {c?.ready && c.items.length === 0 && (
        <Empty>
          Your resume profile and LinkedIn agree on everything compared.
        </Empty>
      )}

      {c?.ready && c.items.length > 0 && (
        <>
          <div className="flex flex-wrap items-center gap-1.5 text-[13px]">
            {["all", ...sections].map((s) => {
              const list =
                s === "all" ? c.items : c.items.filter((i) => i.section === s);
              const open = list.filter((i) => i.status === "differs").length;
              return (
                <button
                  key={s}
                  type="button"
                  onClick={() => setSection(s)}
                  className={cn(
                    "rounded-full border px-3 py-1",
                    section === s
                      ? "border-transparent bg-text text-bg"
                      : "border-border text-text2 hover:bg-surface2",
                  )}
                  title={open ? `${open} need a decision` : undefined}
                >
                  {s === "all" ? "All" : s} {list.length}
                  {open > 0 && (
                    <span className="ml-1.5 inline-block size-1.5 rounded-full bg-[var(--warn)] align-middle" />
                  )}
                </button>
              );
            })}
            {c.kept > 0 && (
              <Button size="sm" variant="ghost" onClick={() => reset.mutate()}>
                <EyeOff size={13} /> Show the {c.kept} kept
              </Button>
            )}
          </div>
          {GROUP_ORDER.map((status) => {
            const items = inSection.filter((i) => i.status === status);
            if (!items.length) return null;
            const isFolded = folded[status];
            const copyable = items.filter((i) => i.can_copy);
            return (
              <Section
                key={status}
                title={
                  <button
                    type="button"
                    onClick={() =>
                      setFolded((f) => ({ ...f, [status]: !f[status] }))
                    }
                    className="inline-flex items-center gap-2"
                    aria-expanded={!isFolded}
                  >
                    <ChevronDown
                      size={16}
                      className={cn(
                        "transition-transform",
                        isFolded && "-rotate-90",
                      )}
                    />
                    {STATUS[status].text}{" "}
                    <span className="font-normal text-muted">
                      {items.length}
                    </span>
                    {status === "differs" && (
                      <span className="text-[12.5px] font-normal text-muted">
                        · need a decision
                      </span>
                    )}
                  </button>
                }
                aside={
                  <span className="flex flex-wrap gap-1.5">
                    {status !== "only_resume" && copyable.length > 1 && (
                      <InlineConfirm
                        size="sm"
                        label={`Copy all ${copyable.length} to my resume`}
                        question={`Copy all ${copyable.length} into your resume profile (saved as corrections)?`}
                        yes="Yes, copy all"
                        busy={bulk === `copy:${status}`}
                        onConfirm={() => runAll("copy", copyable)}
                      />
                    )}
                    {items.length > 1 && (
                      <InlineConfirm
                        size="sm"
                        variant="ghost"
                        label="Keep all as they are"
                        question={`Hide all ${items.length}? Nothing changes on either side; “Show the kept” brings them back.`}
                        yes="Yes, keep all"
                        busy={bulk === `keep:${status}`}
                        onConfirm={() => runAll("keep", items)}
                      />
                    )}
                  </span>
                }
              >
                {!isFolded && (
                  <div className="flex flex-col gap-2">
                    <AnimatePresence initial={false}>
                      {items.map((i) => (
                        <motion.div key={i.id} {...rowMotion} layout>
                          <DiffRow item={i} onChanged={refresh} />
                        </motion.div>
                      ))}
                    </AnimatePresence>
                  </div>
                )}
              </Section>
            );
          })}
        </>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ kept from the earlier page

interface Diff {
  id: string;
  kind: string;
  section: string;
  status: "only_linkedin" | "only_resume" | "differs";
  label: string;
  resume: unknown;
  linkedin: unknown;
  can_copy: boolean;
  can_update_linkedin: boolean;
}
interface LinkedInCompare {
  ready: boolean;
  missing: string | null;
  synced_at: string | null;
  profile_url: string | null;
  items: Diff[];
  kept: number;
  running: string | null;
  error?: string;
}
interface FormInfo {
  url: string;
  fields: [string, string | null][];
  dates?: string;
  note?: string;
}

const STATUS: Record<
  Diff["status"],
  { text: string; tone: "info" | "warn" | "muted" }
> = {
  only_linkedin: { text: "Only on LinkedIn", tone: "info" },
  only_resume: { text: "Only on your resume", tone: "muted" },
  differs: { text: "Different", tone: "warn" },
};

function Value({ v }: { v: unknown }) {
  if (v === null || v === undefined)
    return <span className="text-muted">—</span>;
  if (typeof v === "string")
    return <span className="whitespace-pre-line">{v}</span>;
  const o = v as Record<string, unknown>;
  if ("company" in o)
    return (
      <span>
        <b className="font-medium">{String(o.title)}</b>, {String(o.company)}
        <span className="block text-muted">
          {[o.start, o.end || (o.current ? "Present" : "")]
            .filter(Boolean)
            .join(" – ")}
          {o.location ? ` · ${o.location}` : ""}
          {Array.isArray(o.bullets) && o.bullets.length
            ? ` · ${o.bullets.length} bullets`
            : ""}
        </span>
      </span>
    );
  if ("school" in o)
    return (
      <span>
        {o.degree ? `${o.degree}, ` : ""}
        {String(o.school)}
        <span className="block text-muted">
          {[o.start, o.end].filter(Boolean).join(" – ")}
        </span>
      </span>
    );
  return <span>{JSON.stringify(v)}</span>;
}

function DiffRow({ item, onChanged }: { item: Diff; onChanged: () => void }) {
  const [form, setForm] = useState<FormInfo | null>(null);
  const [busy, setBusy] = useState("");
  const run = async (what: string, path: string, body?: unknown) => {
    setBusy(what);
    try {
      const r = await post(path, body);
      showDone(r);
      if (r.ok && what !== "fill") onChanged();
      return r;
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setBusy("");
    }
  };
  const s = STATUS[item.status];
  const short =
    typeof item.resume === "string" &&
    typeof item.linkedin !== "object" &&
    item.kind !== "summary";
  return (
    <Card className="flex flex-col gap-2.5 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <Pill tone={s.tone}>{s.text}</Pill>
        <span className="text-[14px] font-medium">{item.label}</span>
      </div>
      {!short && (
        <div className="grid gap-3 text-[13px] sm:grid-cols-2">
          <div className="rounded-control bg-surface2 px-3 py-2">
            <div className="mb-0.5 text-[11.5px] text-muted uppercase">
              Your resume
            </div>
            <Value v={item.resume} />
          </div>
          <div className="rounded-control bg-surface2 px-3 py-2">
            <div className="mb-0.5 text-[11.5px] text-muted uppercase">
              LinkedIn
            </div>
            <Value v={item.linkedin} />
          </div>
        </div>
      )}
      <div className="flex flex-wrap gap-1.5">
        {item.can_copy && (
          <Button
            size="sm"
            variant="primary"
            busy={busy === "copy"}
            onClick={() => run("copy", `/profile/linkedin/${item.id}/copy`)}
          >
            {item.status === "differs"
              ? "Use LinkedIn's in my resume"
              : "Copy to my resume"}
          </Button>
        )}
        {item.can_update_linkedin && (
          <Button
            size="sm"
            busy={busy === "fill"}
            onClick={async () => {
              const r = await run("fill", `/profile/linkedin/${item.id}/fill`);
              if (r?.ok)
                setForm(
                  await get<FormInfo>(`/profile/linkedin/${item.id}/form`),
                );
            }}
          >
            {item.status === "differs" ? "Update LinkedIn" : "Add on LinkedIn"}
          </Button>
        )}
        <Button
          size="sm"
          variant="ghost"
          busy={busy === "keep"}
          onClick={() =>
            run("keep", `/profile/linkedin/${item.id}/keep`, { keep: true })
          }
        >
          <EyeOff size={13} /> Keep different
        </Button>
      </div>
      <AnimatePresence>
        {form && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            className="overflow-hidden"
          >
            <div className="rounded-control border border-border px-3 py-2.5 text-[13px]">
              <div className="mb-1.5 text-text2">
                The form is opening in Job Agent Chrome and being filled in.
                Check it there, set anything it couldn't, and click <b>Save</b>{" "}
                on LinkedIn. {form.note}
              </div>
              {form.fields
                .filter(([, v]) => v)
                .map(([k, v]) => (
                  <div
                    key={k}
                    className="flex items-start gap-2 border-t border-border py-1.5 first:border-t-0"
                  >
                    <span className="w-40 shrink-0 text-muted">{k}</span>
                    <span className="min-w-0 flex-1 whitespace-pre-line">
                      {v}
                    </span>
                    <CopyButton value={String(v)} />
                  </div>
                ))}
              {form.dates && (
                <div className="flex gap-2 border-t border-border py-1.5">
                  <span className="w-40 shrink-0 text-muted">
                    Dates (pick them)
                  </span>
                  <span>{form.dates}</span>
                </div>
              )}
              <div className="mt-1.5 flex gap-2">
                <OpenInChrome url={form.url}>Open the form again</OpenInChrome>
                <Button size="sm" variant="ghost" onClick={() => setForm(null)}>
                  Close
                </Button>
              </div>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </Card>
  );
}

function ResumeFiles({ d }: { d: Profile }) {
  const qc = useQueryClient();
  const file = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const [over, setOver] = useState(false);
  const importIt = useAction<string>(() => "/profile/resume/import", {
    body: (name) => ({ name }),
    refresh: [["profile"]],
  });
  async function upload(f: File) {
    setUploading(true);
    try {
      const body = new FormData();
      body.append("file", f);
      showDone(await post("/profile/resume/upload", body));
      qc.invalidateQueries({ queryKey: ["profile"] });
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setUploading(false);
      if (file.current) file.current.value = "";
    }
  }
  const drop = (e: DragEvent) => {
    e.preventDefault();
    setOver(false);
    const f = e.dataTransfer.files?.[0];
    if (f) upload(f);
  };
  const uploaded = d.resumes.filter((f) => f.kind === "uploaded");
  return (
    <Section title={<span id="resume-files">Resume files</span>}>
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={drop}
        className={cn(
          "mb-3 flex flex-wrap items-center gap-3 rounded-card border border-dashed px-4 py-4 text-[13.5px] transition-colors",
          over ? "border-focus bg-accent-soft" : "border-border2",
        )}
      >
        <Upload size={18} className="text-muted" />
        <span className="flex-1 text-text2">
          Drop a resume here (.pdf, .docx or .txt, up to 10 MB), or
        </span>
        <input
          ref={file}
          type="file"
          accept=".pdf,.docx,.txt"
          hidden
          onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])}
        />
        <Button onClick={() => file.current?.click()} busy={uploading}>
          Choose a file
        </Button>
      </div>
      {uploaded.length ? (
        <Card className="divide-y divide-border p-0">
          {uploaded.map((f) => (
            <div
              key={f.path}
              className="flex flex-wrap items-center gap-3 px-4 py-2.5 text-[13.5px]"
            >
              <FileText size={15} className="text-muted" />
              <a href={f.url} className="font-medium">
                {f.name}
              </a>
              <span className="text-[12.5px] text-muted">
                {f.size_kb} KB · {f.modified}
              </span>
              <span className="ml-auto">
                {!f.name.endsWith(".txt") && (
                  <InlineConfirm
                    size="sm"
                    label="Use as my profile"
                    question="Rebuild your profile from this file? Your corrections stay; you approve it afterwards."
                    yes="Yes, import"
                    onConfirm={() => importIt.mutate(f.name)}
                  />
                )}
              </span>
            </div>
          ))}
        </Card>
      ) : (
        <Empty>
          No uploaded resumes yet. Uploading doesn't change your profile; “Use
          as my profile” does.
        </Empty>
      )}
    </Section>
  );
}

function Extras({ d }: { d: Profile }) {
  const [text, setText] = useState(d.extras);
  const [open, setOpen] = useState(false);
  const save = useAction<boolean>(() => "/profile/extras", {
    body: (apply) => ({ text, apply }),
    refresh: [["profile"], ["linkedin-compare"]],
  });
  return (
    <Section title="Edit corrections file">
      <Card className="p-0">
        <button
          type="button"
          onClick={() => setOpen((o) => !o)}
          className="flex w-full items-center gap-2 px-4 py-3 text-left text-[13.5px]"
        >
          <span className="flex-1 text-text2">
            Fixes and additions applied on top of your resume (
            <code>profile_extras.yaml</code>), kept across re-imports. Items you
            copy from LinkedIn are added here.
          </span>
          <ChevronDown
            size={16}
            className={cn(
              "text-muted transition-transform",
              open && "rotate-180",
            )}
          />
        </button>
        <AnimatePresence initial={false}>
          {open && (
            <motion.div
              initial={{ height: 0, opacity: 0 }}
              animate={{ height: "auto", opacity: 1 }}
              exit={{ height: 0, opacity: 0 }}
              className="overflow-hidden"
            >
              <div className="border-t border-border px-4 py-3">
                <Textarea
                  rows={14}
                  value={text}
                  onChange={(e) => setText(e.target.value)}
                  className="font-mono text-[13px]"
                  spellCheck={false}
                />
                <div className="mt-3 flex gap-2">
                  <Button
                    variant="primary"
                    onClick={() => save.mutate(true)}
                    busy={save.isPending && save.variables === true}
                  >
                    Save and apply
                  </Button>
                  <Button
                    onClick={() => save.mutate(false)}
                    busy={save.isPending && save.variables === false}
                  >
                    Save only
                  </Button>
                </div>
              </div>
            </motion.div>
          )}
        </AnimatePresence>
      </Card>
    </Section>
  );
}
