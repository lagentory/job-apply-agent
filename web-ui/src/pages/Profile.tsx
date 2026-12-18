import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouterState } from "@tanstack/react-router";
import {
  ArrowLeftRight,
  BookOpenCheck,
  ChevronDown,
  Download,
  EyeOff,
  FileText,
  MapPin,
  Pencil,
  Plus,
  RefreshCw,
  Trash2,
  Upload,
} from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import {
  type DragEvent,
  type FormEvent,
  type ReactNode,
  useRef,
  useState,
} from "react";
import { toast } from "sonner";
import {
  ChipInput,
  CopyButton,
  OpenInChrome,
  SubTabs,
  Switch,
} from "@/components/extra";
import {
  Button,
  Card,
  Empty,
  InlineConfirm,
  Input,
  Label,
  PageHeader,
  Pill,
  Section,
  Select,
  SkeletonRows,
  Textarea,
} from "@/components/ui";
import { get, post } from "@/lib/api";
import { showDone, useAction } from "@/lib/hooks";
import { rowMotion } from "@/lib/motion";
import type { Profile, Target } from "@/lib/types";
import { cn, local } from "@/lib/utils";

const TABS = [
  { to: "/profile/targets", label: "Job targets" },
  { to: "/profile/resume", label: "Resume" },
  { to: "/profile/answers", label: "Answers" },
];

function useProfile() {
  return useQuery({
    queryKey: ["profile"],
    queryFn: () => get<Profile>("/profile"),
  });
}

export function ProfileFrame({
  children,
  sub,
  toolbar,
}: {
  children: ReactNode;
  sub: string;
  toolbar?: ReactNode;
}) {
  const path = useRouterState({ select: (s) => s.location.pathname });
  const q = useProfile();
  return (
    <>
      <PageHeader title="Profile" sub={sub}>
        <SubTabs
          tabs={TABS}
          active={
            TABS.find((t) => path.startsWith(t.to))?.to ?? "/profile/targets"
          }
        />
        {toolbar}
      </PageHeader>
      {q.data?.error && (
        <Card className="mb-3 border-transparent bg-bad-soft text-bad">
          {q.data.error}
        </Card>
      )}
      {children}
    </>
  );
}

// ================================================================== Job targets

interface Place {
  place: string;
  extra: string; // e.g. "geo=100025096", kept as is
  workplaces: string[];
}

function parsePlaces(text: string, workplaces: string[]): Place[] {
  return text
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean)
    .map((line) => {
      const parts = line.split("|").map((p) => p.trim());
      const place = parts[0] ?? "";
      let extra = "";
      let wp: string[] = [];
      for (const p of parts.slice(1)) {
        const items = p.split(",").map((x) => x.trim().toLowerCase());
        if (items.every((x) => workplaces.includes(x))) wp = items;
        else extra = [extra, p].filter(Boolean).join(" | ");
      }
      return { place, extra, workplaces: wp };
    });
}

function placesText(places: Place[]): string {
  return places
    .filter((p) => p.place.trim())
    .map((p) =>
      [p.place.trim(), p.extra, p.workplaces.join(", ")]
        .filter(Boolean)
        .join(" | "),
    )
    .join("\n");
}

const BLANK: Target = {
  name: "",
  enabled: true,
  titles: "",
  locations: "",
  workplace_types: [],
  posted_within_days: "",
  resume: "",
  implicit: false,
};

export function ProfileTargetsPage() {
  const q = useProfile();
  const [adding, setAdding] = useState(false);
  const d = q.data;
  return (
    <ProfileFrame sub="The kinds of jobs the agent searches for. Each target searches its own titles and places; every target's jobs go to the same Matches and Review.">
      {!d ? (
        <SkeletonRows n={3} h="h-28" />
      ) : (
        <>
          <div className="mb-3 flex items-center justify-between gap-2">
            <span className="text-[13px] text-muted">
              {d.search.targets.filter((t) => t.enabled).length} of{" "}
              {d.search.targets.length} targets searched
            </span>
            {!adding && (
              <Button variant="primary" onClick={() => setAdding(true)}>
                <Plus size={15} /> Add a job target
              </Button>
            )}
          </div>
          <div className="flex flex-col gap-3">
            <AnimatePresence initial={false}>
              {adding && (
                <motion.div key="new" {...rowMotion}>
                  <TargetEditor
                    t={BLANK}
                    d={d}
                    onClose={() => setAdding(false)}
                  />
                </motion.div>
              )}
              {d.search.targets.map((t) => (
                <motion.div key={t.name} {...rowMotion} layout>
                  <TargetCard
                    t={t}
                    d={d}
                    removable={
                      d.search.targets.filter((x) => !x.implicit).length > 1 &&
                      !t.implicit
                    }
                  />
                </motion.div>
              ))}
            </AnimatePresence>
          </div>
          <TitleSuggestions d={d} />
          <Defaults key={JSON.stringify(d.search.shared)} d={d} />
        </>
      )}
    </ProfileFrame>
  );
}

type TitleIdea = { title: string; jobs: number; example: string };

/** Titles your good matches use that no target searches for: one click adds a title to a target. Free (no model). */
function TitleSuggestions({ d }: { d: Profile }) {
  const q = useQuery({
    queryKey: ["title-suggestions"],
    queryFn: () => get<{ titles: TitleIdea[] }>("/profile/title-suggestions"),
  });
  const targets = d.search.targets;
  const [into, setInto] = useState(targets[0]?.name ?? "");
  const t = targets.find((x) => x.name === into) ?? targets[0];
  const add = useAction<string>(() => "/profile/target", {
    body: (title) => ({
      ...t,
      titles: [...t.titles.split("\n").filter(Boolean), title].join("\n"),
      original: t.name,
    }),
    refresh: [["profile"], ["title-suggestions"]],
  });
  const ideas = q.data?.titles ?? [];
  if (!t || !ideas.length) return null;
  return (
    <Section
      title="More titles to search"
      aside={
        <label className="flex items-center gap-2">
          Add to
          <Select
            value={t.name}
            onChange={(e) => setInto(e.target.value)}
            aria-label="Job target to add the title to"
          >
            {targets.map((x) => (
              <option key={x.name} value={x.name}>
                {x.name}
              </option>
            ))}
          </Select>
        </label>
      }
    >
      <Card>
        <p className="mb-3 text-[13.5px] text-text2">
          Jobs you applied to or that scored 70+ often use these titles, which
          none of your targets search for yet. Adding one finds more jobs like
          them. Nothing changes until you click Add.
        </p>
        <div className="flex flex-wrap gap-2">
          {ideas.map((i) => (
            <span
              key={i.title}
              title={`e.g. ${i.example}`}
              className="inline-flex items-center gap-2 rounded-full border border-border bg-surface2 py-1 pl-3 pr-1 text-[13px]"
            >
              <span className="text-text">{i.title}</span>
              <span className="text-muted">{i.jobs} jobs</span>
              <Button
                size="sm"
                onClick={() => add.mutate(i.title)}
                busy={add.isPending && add.variables === i.title}
                aria-label={`Add ${i.title} to ${t.name}`}
              >
                <Plus size={13} /> Add
              </Button>
            </span>
          ))}
        </div>
      </Card>
    </Section>
  );
}

function TargetCard({
  t,
  d,
  removable,
}: {
  t: Target;
  d: Profile;
  removable: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const toggle = useAction<boolean>(() => "/profile/target", {
    body: (on) => ({ ...t, enabled: on, original: t.name }),
    refresh: [["profile"]],
  });
  const del = useAction(() => "/profile/target/delete", {
    body: () => ({ name: t.name }),
    refresh: [["profile"]],
  });
  if (editing)
    return <TargetEditor t={t} d={d} onClose={() => setEditing(false)} />;
  const titles = t.titles.split("\n").filter(Boolean);
  const places = parsePlaces(t.locations, d.workplaces);
  return (
    <Card className={cn("flex flex-col gap-3", !t.enabled && "opacity-70")}>
      <div className="flex flex-wrap items-center gap-3">
        <Switch
          on={t.enabled}
          onChange={(on) => toggle.mutate(on)}
          label={`Search ${t.name}`}
          disabled={toggle.isPending}
        />
        <b className="text-[15.5px]">{t.name}</b>
        {t.implicit && (
          <span className="text-[12.5px] text-muted">
            from your current search settings; saving makes it a target
          </span>
        )}
        <div className="ml-auto flex gap-1.5">
          <Button size="sm" onClick={() => setEditing(true)}>
            <Pencil size={13} /> Edit
          </Button>
          {removable && (
            <InlineConfirm
              size="sm"
              variant="danger"
              label="Remove"
              question="Remove this target? Jobs it found stay."
              yes="Yes, remove"
              busy={del.isPending}
              onConfirm={() => del.mutate()}
            />
          )}
        </div>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {titles.map((x) => (
          <Pill key={x} tone="info">
            {x}
          </Pill>
        ))}
      </div>
      <div className="grid gap-1 text-[13px] text-text2">
        {places.length ? (
          places.map((p, i) => (
            <div key={i} className="flex flex-wrap items-center gap-1.5">
              <MapPin size={13} className="text-muted" /> {p.place}
              <span className="text-muted">
                ·{" "}
                {p.workplaces.length
                  ? p.workplaces.join(", ")
                  : "any workplace"}
              </span>
            </div>
          ))
        ) : (
          <div className="flex items-center gap-1.5 text-muted">
            <MapPin size={13} /> Default places (below)
          </div>
        )}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-[12.5px] text-muted">
        <span>
          Posted within{" "}
          {t.posted_within_days
            ? `${t.posted_within_days} days`
            : "the default"}
        </span>
        <span>Resume: {t.resume || "your rendered resume"}</span>
      </div>
    </Card>
  );
}

function TargetEditor({
  t,
  d,
  onClose,
}: {
  t: Target;
  d: Profile;
  onClose: () => void;
}) {
  const [name, setName] = useState(t.name);
  const [titles, setTitles] = useState(t.titles.split("\n").filter(Boolean));
  const [places, setPlaces] = useState<Place[]>(
    parsePlaces(t.locations, d.workplaces),
  );
  const [posted, setPosted] = useState(String(t.posted_within_days ?? ""));
  const [resume, setResume] = useState(t.resume);
  const [enabled, setEnabled] = useState(t.enabled);
  const isNew = !t.name;
  const save = useAction(() => "/profile/target", {
    body: () => ({
      name,
      titles: titles.join("\n"),
      locations: placesText(places),
      workplace_types: [],
      posted_within_days: posted,
      resume,
      enabled,
      original: t.name,
    }),
    refresh: [["profile"]],
    onDone: (r) => r.ok && onClose(),
  });
  const setPlace = (i: number, p: Partial<Place>) =>
    setPlaces((xs) => xs.map((x, j) => (j === i ? { ...x, ...p } : x)));
  return (
    <Card className="flex flex-col gap-4 border-border2">
      <form
        className="flex flex-col gap-4"
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <div className="flex flex-wrap items-end gap-3">
          <Label text="Target name" className="min-w-56 flex-1">
            <Input
              value={name}
              maxLength={60}
              placeholder="e.g. AI Engineer"
              onChange={(e) => setName(e.target.value)}
              autoFocus={isNew}
            />
          </Label>
          <label className="flex items-center gap-2 pb-2 text-[13.5px]">
            <Switch
              on={enabled}
              onChange={setEnabled}
              label="Search this target"
            />{" "}
            Search this target
          </label>
        </div>
        <Label text="Job titles: type one and press Enter">
          <ChipInput
            value={titles}
            onChange={setTitles}
            placeholder="e.g. Staff Software Engineer"
          />
        </Label>
        <div>
          <div className="mb-1.5 text-[13px] font-medium text-text2">Where</div>
          <div className="flex flex-col gap-2">
            {places.map((p, i) => (
              <div
                key={i}
                className="flex flex-wrap items-center gap-2 rounded-control border border-border px-2.5 py-2"
              >
                <MapPin size={14} className="text-muted" />
                <Input
                  value={p.place}
                  onChange={(e) => setPlace(i, { place: e.target.value })}
                  placeholder="City, region or country"
                  className="h-8 min-w-48 flex-1"
                />
                <div className="flex gap-1">
                  {d.workplaces.map((w) => {
                    const on = p.workplaces.includes(w);
                    return (
                      <button
                        type="button"
                        key={w}
                        onClick={() =>
                          setPlace(i, {
                            workplaces: on
                              ? p.workplaces.filter((x) => x !== w)
                              : [...p.workplaces, w],
                          })
                        }
                        className={cn(
                          "rounded-full border px-2.5 py-0.5 text-[12.5px] capitalize transition-colors",
                          on
                            ? "border-transparent bg-text text-bg"
                            : "border-border text-text2 hover:bg-surface2",
                        )}
                      >
                        {w}
                      </button>
                    );
                  })}
                </div>
                {p.extra && (
                  <code className="text-[11.5px] text-muted">{p.extra}</code>
                )}
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label="Remove place"
                  onClick={() =>
                    setPlaces((xs) => xs.filter((_, j) => j !== i))
                  }
                >
                  <Trash2 size={13} />
                </Button>
              </div>
            ))}
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                onClick={() =>
                  setPlaces((xs) => [
                    ...xs,
                    { place: "", extra: "", workplaces: [] },
                  ])
                }
              >
                <Plus size={13} /> Add a place
              </Button>
              <span className="text-[12.5px] text-muted">
                No workplace picked = any. No places = the default places below.
                Use “Canada” with Remote for remote anywhere in Canada.
              </span>
            </div>
          </div>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <Label text="Posted within">
            <Select value={posted} onChange={(e) => setPosted(e.target.value)}>
              <option value="">The default</option>
              {[1, 3, 7, 14, 30].map((n) => (
                <option key={n} value={String(n)}>
                  {n === 1 ? "24 hours" : `${n} days`}
                </option>
              ))}
            </Select>
          </Label>
          <Label text="Resume sent with these jobs">
            <Select value={resume} onChange={(e) => setResume(e.target.value)}>
              <option value="">Your rendered resume (default)</option>
              {d.uploaded.map((u) => (
                <option key={u}>{u}</option>
              ))}
            </Select>
          </Label>
        </div>
        <div className="flex gap-2">
          <Button
            variant="primary"
            type="submit"
            busy={save.isPending}
            disabled={!name.trim() || !titles.length}
          >
            {isNew ? "Add target" : "Save"}
          </Button>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
        </div>
      </form>
    </Card>
  );
}

function lines(s: string) {
  return s.split("\n").filter(Boolean);
}

function Defaults({ d }: { d: Profile }) {
  const sh = d.search.shared;
  const [open, setOpen] = useState(false);
  const [places, setPlaces] = useState(lines(sh.locations));
  const [wp, setWp] = useState(sh.workplace_types);
  const [posted, setPosted] = useState(String(sh.posted_within_days ?? ""));
  const [companies, setCompanies] = useState(lines(sh.exclude_companies));
  const [words, setWords] = useState(lines(sh.exclude_keywords));
  const [seniority, setSeniority] = useState(lines(sh.seniority));
  const [salary, setSalary] = useState(String(sh.min_salary ?? ""));
  const save = useAction(() => "/profile/shared", {
    body: () => ({
      locations: places.join("\n"),
      workplace_types: wp,
      posted_within_days: posted,
      exclude_companies: companies.join("\n"),
      exclude_keywords: words.join("\n"),
      seniority: seniority.join("\n"),
      min_salary: salary,
    }),
    refresh: [["profile"]],
  });
  return (
    <Section title="Defaults and rules for every target">
      <Card className="p-0">
        <button
          type="button"
          onClick={() => setOpen((o) => !o)}
          className="flex w-full items-center gap-3 px-4 py-3 text-left"
        >
          <div className="min-w-0 flex-1 text-[13.5px]">
            <div className="font-medium">
              {places.join(" · ") || "No default places"}{" "}
              <span className="font-normal text-muted">
                · {wp.join(", ") || "any workplace"}
              </span>
            </div>
            <div className="text-[12.5px] text-muted">
              Skipping {companies.length} companies and {words.length} words
              {salary ? ` · minimum salary ${salary}` : ""}
            </div>
          </div>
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
              <form
                className="flex flex-col gap-4 border-t border-border px-4 py-4"
                onSubmit={(e) => {
                  e.preventDefault();
                  save.mutate();
                }}
              >
                <Label text="Default places (for targets without their own)">
                  <ChipInput
                    value={places}
                    onChange={setPlaces}
                    placeholder="e.g. Canada"
                  />
                </Label>
                <div className="flex flex-wrap items-center gap-4 text-[13.5px]">
                  <span className="text-text2">Default workplace:</span>
                  {d.workplaces.map((w) => (
                    <label
                      key={w}
                      className="flex items-center gap-1.5 capitalize"
                    >
                      <input
                        type="checkbox"
                        checked={wp.includes(w)}
                        onChange={(e) =>
                          setWp(
                            e.target.checked
                              ? [...wp, w]
                              : wp.filter((x) => x !== w),
                          )
                        }
                      />
                      {w}
                    </label>
                  ))}
                  <label className="flex items-center gap-2">
                    Posted within
                    <Select
                      value={posted}
                      onChange={(e) => setPosted(e.target.value)}
                      className="h-8"
                    >
                      {["", "1", "3", "7", "14", "30"].map((n) => (
                        <option key={n} value={n}>
                          {n === ""
                            ? "any time"
                            : n === "1"
                              ? "24 hours"
                              : `${n} days`}
                        </option>
                      ))}
                    </Select>
                  </label>
                </div>
                <Label text="Skip these companies">
                  <ChipInput
                    value={companies}
                    onChange={setCompanies}
                    placeholder="Company name, then Enter"
                  />
                </Label>
                <Label text="Skip jobs whose title or description has these words">
                  <ChipInput
                    value={words}
                    onChange={setWords}
                    placeholder="e.g. clearance"
                  />
                </Label>
                <div className="grid gap-3 sm:grid-cols-2">
                  <Label text="Seniority (empty: any)">
                    <ChipInput
                      value={seniority}
                      onChange={setSeniority}
                      placeholder="e.g. mid-senior, director"
                    />
                  </Label>
                  <Label text="Minimum salary (empty: none)">
                    <Input
                      value={salary}
                      onChange={(e) => setSalary(e.target.value)}
                      inputMode="numeric"
                    />
                  </Label>
                </div>
                <div className="flex items-center gap-3">
                  <Button variant="primary" type="submit" busy={save.isPending}>
                    Save defaults and rules
                  </Button>
                  <span className="text-[12.5px] text-muted">
                    Only Easy Apply jobs are searched. The old preferences file
                    is kept as a dated backup.
                  </span>
                </div>
              </form>
            </motion.div>
          )}
        </AnimatePresence>
      </Card>
    </Section>
  );
}

// ================================================================== Resume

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

export function ProfileResumePage() {
  const q = useProfile();
  const d = q.data;
  return (
    <ProfileFrame sub="Your profile, built from your resume: the facts every answer and tailored resume comes from. Compare it with your LinkedIn profile and bring the two together item by item.">
      {!d ? (
        <SkeletonRows n={3} h="h-32" />
      ) : (
        <div className="flex flex-col gap-6">
          <ProfileHeader d={d} />
          <LinkedInSync />
          <ResumeFiles d={d} />
          <ProfileView d={d} />
          <Extras key={d.extras} d={d} />
        </div>
      )}
    </ProfileFrame>
  );
}

function ProfileHeader({ d }: { d: Profile }) {
  const approve = useAction(() => "/profile/approve", {
    refresh: [["profile"]],
  });
  const render = useAction(() => "/profile/resume/render", {
    refresh: [["profile"]],
  });
  const p = d.profile;
  const rendered = d.resumes.filter((f) => f.kind !== "uploaded");
  if (!p)
    return (
      <Card>
        <Empty icon={<BookOpenCheck size={22} />}>
          No profile yet. Upload your resume below, then import it as your
          profile.
        </Empty>
      </Card>
    );
  return (
    <Card className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2.5">
        <b className="text-[19px]">{p.name}</b>
        {p.headline && <span className="text-text2">{p.headline}</span>}
        {p.reviewed_at ? (
          <Pill tone="good">approved {local(p.reviewed_at)}</Pill>
        ) : (
          <Pill tone="warn">not approved yet</Pill>
        )}
      </div>
      <div className="text-[13px] text-muted">
        {[p.contact.location, p.contact.email, p.contact.phone]
          .filter(Boolean)
          .join(" · ")}
        {p.contact.work_status ? ` · ${p.contact.work_status}` : ""}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {!p.reviewed_at && (
          <Button
            variant="primary"
            onClick={() => approve.mutate()}
            busy={approve.isPending}
          >
            Approve profile
          </Button>
        )}
        <Button onClick={() => render.mutate()} busy={render.isPending}>
          <RefreshCw size={14} /> Render resume (DOCX and PDF)
        </Button>
        {rendered.map((f) => (
          <a
            key={f.path}
            href={f.url}
            className="inline-flex items-center gap-1 text-[13px]"
          >
            <Download size={13} /> {f.name}
          </a>
        ))}
      </div>
      {d.current && (
        <div className="text-[12.5px] text-muted">
          Running now: {d.current.kind.replaceAll("_", " ")} (see Today).
        </div>
      )}
    </Card>
  );
}

const STATUS: Record<
  Diff["status"],
  { text: string; tone: "info" | "warn" | "muted" }
> = {
  only_linkedin: { text: "Only on LinkedIn", tone: "info" },
  only_resume: { text: "Only on your resume", tone: "muted" },
  differs: { text: "Different", tone: "warn" },
};

function LinkedInSync() {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["linkedin-compare"],
    queryFn: () => get<LinkedInCompare>("/profile/linkedin"),
    refetchInterval: (query) => (query.state.data?.running ? 4000 : false),
  });
  const sync = useAction(() => "/profile/linkedin/sync", {
    refresh: [["linkedin-compare"]],
  });
  const reset = useAction(() => "/profile/linkedin/kept/reset", {
    refresh: [["linkedin-compare"]],
  });
  const [filter, setFilter] = useState<"all" | Diff["status"]>("all");
  const c = q.data;
  const items = (c?.items ?? []).filter(
    (i) => filter === "all" || i.status === filter,
  );
  const groups = [...new Set(items.map((i) => i.section))];
  return (
    <Section
      title={
        <span className="inline-flex items-center gap-2">
          <ArrowLeftRight size={17} /> Resume and LinkedIn
        </span>
      }
      aside={
        c?.profile_url && (
          <OpenInChrome url={c.profile_url}>My LinkedIn profile</OpenInChrome>
        )
      }
    >
      <Card className="mb-3 flex flex-wrap items-center gap-3 text-[13.5px]">
        <div className="min-w-0 flex-1">
          {c?.running === "linkedin_sync" ? (
            <span className="inline-flex items-center gap-2">
              <span className="live-dot" /> Reading your LinkedIn profile in Job
              Agent Chrome…
            </span>
          ) : c?.synced_at ? (
            <>
              LinkedIn last read {local(c.synced_at)}.{" "}
              <span className="text-muted">
                {c.items.length} difference{c.items.length === 1 ? "" : "s"}
                {c.kept ? `, ${c.kept} kept as they are` : ""}.
              </span>
            </>
          ) : (
            <span className="text-muted">
              Your LinkedIn profile hasn't been read yet.
            </span>
          )}
          <div className="text-[12.5px] text-muted">
            Reading is read-only. Nothing changes on either side until you
            click: copying adds the item to your profile corrections (kept
            across re-imports); updating LinkedIn fills its form in Job Agent
            Chrome, and you click Save there yourself.
          </div>
        </div>
        <Button
          onClick={() => sync.mutate()}
          busy={sync.isPending || c?.running === "linkedin_sync"}
        >
          <RefreshCw size={14} />{" "}
          {c?.synced_at ? "Read LinkedIn again" : "Read my LinkedIn profile"}
        </Button>
      </Card>
      {c?.ready && c.items.length > 0 && (
        <div className="mb-3 flex flex-wrap items-center gap-1.5 text-[13px]">
          {(["all", "only_linkedin", "only_resume", "differs"] as const).map(
            (f) => (
              <button
                key={f}
                type="button"
                onClick={() => setFilter(f)}
                className={cn(
                  "rounded-full border px-3 py-1",
                  filter === f
                    ? "border-transparent bg-text text-bg"
                    : "border-border text-text2 hover:bg-surface2",
                )}
              >
                {f === "all" ? "All" : STATUS[f].text} (
                {f === "all"
                  ? c.items.length
                  : c.items.filter((i) => i.status === f).length}
                )
              </button>
            ),
          )}
          {c.kept > 0 && (
            <Button size="sm" variant="ghost" onClick={() => reset.mutate()}>
              Show the {c.kept} kept
            </Button>
          )}
        </div>
      )}
      {c?.ready && c.items.length === 0 && (
        <Empty>
          Your resume profile and LinkedIn agree on everything compared.
        </Empty>
      )}
      {c && !c.ready && c.missing === "profile" && (
        <Empty>Import your resume first.</Empty>
      )}
      <div className="flex flex-col gap-4">
        {groups.map((g) => (
          <div key={g}>
            <div className="mb-1.5 text-[12.5px] font-medium tracking-wide text-muted uppercase">
              {g}
            </div>
            <div className="flex flex-col gap-2">
              <AnimatePresence initial={false}>
                {items
                  .filter((i) => i.section === g)
                  .map((i) => (
                    <motion.div key={i.id} {...rowMotion} layout>
                      <DiffRow
                        item={i}
                        onChanged={() => {
                          qc.invalidateQueries({
                            queryKey: ["linkedin-compare"],
                          });
                          qc.invalidateQueries({ queryKey: ["profile"] });
                        }}
                      />
                    </motion.div>
                  ))}
              </AnimatePresence>
            </div>
          </div>
        ))}
      </div>
    </Section>
  );
}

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
    <Section title="Resume files">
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

function ProfileView({ d }: { d: Profile }) {
  const p = d.profile;
  const [open, setOpen] = useState<number | null>(null);
  if (!p) return null;
  return (
    <Section title="What your profile says">
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_300px]">
        <div className="flex flex-col gap-2">
          {p.summary.length > 0 && (
            <Card className="text-[13.5px] text-text2">
              {p.summary.map((s, i) => (
                <p key={i} className="my-1">
                  {s}
                </p>
              ))}
            </Card>
          )}
          {p.experience.map((e, i) => (
            <Card key={i} className="py-3 text-[13.5px]">
              <button
                type="button"
                className="flex w-full items-center gap-2 text-left"
                onClick={() => setOpen(open === i ? null : i)}
              >
                <span className="min-w-0 flex-1">
                  <b className="font-medium">{e.title}</b>, {e.company}
                  <span className="block text-[12.5px] text-muted">
                    {e.start} – {e.end}
                    {e.bullets?.length ? ` · ${e.bullets.length} bullets` : ""}
                  </span>
                </span>
                {!!e.bullets?.length && (
                  <ChevronDown
                    size={15}
                    className={cn(
                      "text-muted transition-transform",
                      open === i && "rotate-180",
                    )}
                  />
                )}
              </button>
              <AnimatePresence initial={false}>
                {open === i && (
                  <motion.ul
                    initial={{ height: 0, opacity: 0 }}
                    animate={{ height: "auto", opacity: 1 }}
                    exit={{ height: 0, opacity: 0 }}
                    className="mt-2 list-disc overflow-hidden pl-5 text-text2"
                  >
                    {e.bullets?.map((b, j) => (
                      <li key={j} className="my-0.5">
                        {b}
                      </li>
                    ))}
                  </motion.ul>
                )}
              </AnimatePresence>
            </Card>
          ))}
        </div>
        <div className="flex flex-col gap-3 text-[13.5px]">
          <Card>
            <div className="mb-1.5 font-medium">
              Skills{" "}
              <span className="font-normal text-muted">
                ({p.skills.length})
              </span>
            </div>
            <div className="flex flex-wrap gap-1">
              {p.skills.map((s) => (
                <Pill key={s}>{s}</Pill>
              ))}
            </div>
          </Card>
          {p.education.length > 0 && (
            <Card>
              <div className="mb-1 font-medium">Education</div>
              {p.education.map((e, i) => (
                <div key={i} className="my-1">
                  {e.degree ? `${e.degree}, ` : ""}
                  {e.school} <span className="text-muted">{e.end}</span>
                </div>
              ))}
            </Card>
          )}
          {p.certifications.length > 0 && (
            <Card>
              <div className="mb-1 font-medium">Certifications</div>
              {p.certifications.map((c) => (
                <div key={c} className="my-0.5 text-text2">
                  {c}
                </div>
              ))}
            </Card>
          )}
          {p.languages.length > 0 && (
            <Card>
              <div className="mb-1 font-medium">Languages</div>
              <div className="text-text2">{p.languages.join(", ")}</div>
            </Card>
          )}
        </div>
      </div>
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
    <Section title="Corrections file">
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
