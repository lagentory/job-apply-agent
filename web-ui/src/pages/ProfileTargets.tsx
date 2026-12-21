/** Profile → Job targets: each target is one kind of job on one job site, complete on its own
 * (docs/workflow/20-profile-settings-redesign.md §1). */
import { useQuery } from "@tanstack/react-query";
import { Ban, Copy, MapPin, Pencil, Plus, Trash2 } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { type FormEvent, useState } from "react";
import { ChipInput, Switch } from "@/components/extra";
import {
  Button,
  Card,
  InlineConfirm,
  Input,
  Label,
  Pill,
  Section,
  Select,
  SkeletonRows,
} from "@/components/ui";
import { get } from "@/lib/api";
import { useAction } from "@/lib/hooks";
import { rowMotion } from "@/lib/motion";
import type { Profile, Target, TargetPlace } from "@/lib/types";
import { cn } from "@/lib/utils";
import { ProfileFrame, useProfile } from "./Profile";

const WORKPLACES = ["remote", "hybrid", "onsite"];
const POSTED = [1, 3, 7, 14, 30];
const LEVEL_LABEL: Record<string, string> = {
  internship: "Internship",
  entry: "Entry level",
  associate: "Associate",
  "mid-senior": "Mid-Senior",
  director: "Director",
  executive: "Executive",
};

const days = (n: number | null) =>
  !n ? "any time" : n === 1 ? "24 hours" : `${n} days`;
const placeKinds = (p: TargetPlace) =>
  p.workplace_types?.length ? p.workplace_types.join(", ") : "any workplace";

export function ProfileTargetsPage() {
  const q = useProfile();
  const d = q.data;
  const [site, setSite] = useState("linkedin");
  const [adding, setAdding] = useState<Target | null>(null);
  const targets = d?.search.targets.filter((t) => t.site === site) ?? [];
  const siteLabel =
    d?.search.sites.find((s) => s.id === site)?.label ?? "LinkedIn";
  const blank = (): Target => {
    const like = targets[0];
    return {
      name: "",
      enabled: true,
      site,
      titles: [],
      locations: like ? like.locations.map((l) => ({ ...l })) : [],
      posted_within_days: like?.posted_within_days ?? 7,
      linkedin: like
        ? { ...like.linkedin, experience: [...like.linkedin.experience] }
        : { easy_apply_only: true, experience: [] },
      skip: { words: [], min_salary: null },
      resume: null,
    };
  };
  return (
    <ProfileFrame sub="The jobs the agent looks for, on each job site. Every target is complete on its own; all targets feed the same Matches and Review.">
      {!d ? (
        <SkeletonRows n={3} h="h-28" />
      ) : (
        <>
          <div className="mb-4 flex flex-wrap gap-2.5" role="tablist">
            {d.search.sites.map((s) => {
              const mine = d.search.targets.filter((t) => t.site === s.id);
              const on = s.id === site;
              return (
                <button
                  key={s.id}
                  type="button"
                  role="tab"
                  aria-selected={on}
                  disabled={!s.ready}
                  onClick={() => setSite(s.id)}
                  className={cn(
                    "min-w-44 rounded-card border px-3.5 py-2.5 text-left transition-colors",
                    on
                      ? "border-text bg-surface"
                      : "border-border bg-surface hover:bg-surface2",
                    !s.ready && "cursor-default opacity-60 hover:bg-surface",
                  )}
                >
                  <div className="flex items-center gap-2 text-[14px] font-semibold">
                    {s.label}
                    {!s.ready && <Pill>coming later</Pill>}
                  </div>
                  <div className="text-[12px] text-muted">
                    {s.ready
                      ? `${mine.length} targets · ${mine.filter((t) => t.enabled).length} on`
                      : "its own places, dates and apply options"}
                  </div>
                </button>
              );
            })}
          </div>

          <NeverApply key={d.search.never_apply_to.join("|")} d={d} />

          <div className="mb-3 mt-5 flex items-center justify-between gap-2">
            <span className="text-[13px] text-muted">
              {siteLabel} · {targets.filter((t) => t.enabled).length} of{" "}
              {targets.length} targets searched
            </span>
            {!adding && (
              <Button variant="primary" onClick={() => setAdding(blank())}>
                <Plus size={15} /> Add a {siteLabel} target
              </Button>
            )}
          </div>
          <div className="flex flex-col gap-3">
            <AnimatePresence initial={false}>
              {adding && (
                <motion.div key="new" {...rowMotion}>
                  <TargetEditor
                    t={adding}
                    original=""
                    d={d}
                    onClose={() => setAdding(null)}
                  />
                </motion.div>
              )}
              {targets.map((t) => (
                <motion.div key={t.name} {...rowMotion} layout>
                  <TargetCard
                    t={t}
                    d={d}
                    removable={d.search.targets.length > 1}
                    onDuplicate={() =>
                      setAdding({
                        ...structuredClone(t),
                        name: `${t.name} (copy)`.slice(0, 60),
                      })
                    }
                  />
                </motion.div>
              ))}
            </AnimatePresence>
          </div>
          <TitleSuggestions d={d} />
        </>
      )}
    </ProfileFrame>
  );
}

/** Companies to never apply to: one list for every target on every site. */
function NeverApply({ d }: { d: Profile }) {
  const [editing, setEditing] = useState(false);
  const [list, setList] = useState(d.search.never_apply_to);
  const save = useAction(() => "/profile/never-apply", {
    body: () => ({ companies: list }),
    refresh: [["profile"]],
    onDone: (r) => r.ok && setEditing(false),
  });
  return (
    <Card className="flex flex-col gap-3 py-3">
      <div className="flex flex-wrap items-center gap-2.5 text-[13.5px]">
        <Ban size={15} className="text-bad" />
        <b>Never apply to:</b>
        {editing ? null : d.search.never_apply_to.length ? (
          d.search.never_apply_to.map((c) => <Pill key={c}>{c}</Pill>)
        ) : (
          <span className="text-muted">no companies</span>
        )}
        <span className="text-[12.5px] text-muted">
          · applies to every target on every site
        </span>
        {!editing && (
          <Button
            size="sm"
            className="ml-auto"
            onClick={() => setEditing(true)}
          >
            Edit list
          </Button>
        )}
      </div>
      {editing && (
        <form
          className="flex flex-col gap-2.5"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <ChipInput
            value={list}
            onChange={setList}
            placeholder="Company name, then Enter"
          />
          <div className="flex gap-2">
            <Button
              variant="primary"
              size="sm"
              type="submit"
              busy={save.isPending}
            >
              Save list
            </Button>
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                setList(d.search.never_apply_to);
                setEditing(false);
              }}
            >
              Cancel
            </Button>
          </div>
        </form>
      )}
    </Card>
  );
}

function Row({ k, children }: { k: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[110px_minmax(0,1fr)] gap-3 text-[13px]">
      <span className="text-muted">{k}</span>
      <div className="min-w-0 text-text2">{children}</div>
    </div>
  );
}

function TargetCard({
  t,
  d,
  removable,
  onDuplicate,
}: {
  t: Target;
  d: Profile;
  removable: boolean;
  onDuplicate: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const toggle = useAction<boolean>(() => "/profile/target/enabled", {
    body: (on) => ({ name: t.name, enabled: on }),
    refresh: [["profile"]],
  });
  const del = useAction(() => "/profile/target/delete", {
    body: () => ({ name: t.name }),
    refresh: [["profile"]],
  });
  if (editing)
    return (
      <TargetEditor
        t={t}
        original={t.name}
        d={d}
        onClose={() => setEditing(false)}
      />
    );
  const skip = [
    t.skip.words.length ? `words: ${t.skip.words.join(", ")}` : "no words",
    t.skip.min_salary
      ? `below ${t.skip.min_salary.toLocaleString()} a year`
      : "no minimum salary",
  ];
  return (
    <Card className={cn("flex flex-col gap-2.5", !t.enabled && "opacity-70")}>
      <div className="flex flex-wrap items-center gap-3">
        <Switch
          on={t.enabled}
          onChange={(on) => toggle.mutate(on)}
          label={`Search ${t.name}`}
          disabled={toggle.isPending}
        />
        <b className="text-[15.5px]">{t.name}</b>
        {!t.enabled && <span className="text-[12.5px] text-muted">off</span>}
        <div className="ml-auto flex gap-1.5">
          <Button size="sm" onClick={() => setEditing(true)}>
            <Pencil size={13} /> Edit
          </Button>
          <Button size="sm" variant="ghost" onClick={onDuplicate}>
            <Copy size={13} /> Duplicate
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
      <Row k="Titles">
        <div className="flex flex-wrap gap-1.5">
          {t.titles.map((x) => (
            <Pill key={x} tone="info">
              {x}
            </Pill>
          ))}
        </div>
      </Row>
      <Row k="Places">
        {t.locations.map((p) => (
          <div key={p.name} className="flex items-center gap-1.5">
            <MapPin size={13} className="text-muted" /> {p.name}
            <span className="text-muted">· {placeKinds(p)}</span>
          </div>
        ))}
      </Row>
      <Row k="Posted within">{days(t.posted_within_days)}</Row>
      {t.site === "linkedin" && (
        <Row k="LinkedIn">
          {t.linkedin.easy_apply_only ? "Easy Apply only" : "All jobs"} ·
          Experience:{" "}
          {t.linkedin.experience.length
            ? t.linkedin.experience.map((x) => LEVEL_LABEL[x] ?? x).join(", ")
            : "any"}
        </Row>
      )}
      <Row k="Skip">{skip.join(" · ")}</Row>
      <Row k="Resume">{t.resume || "Your rendered resume"}</Row>
    </Card>
  );
}

function Toggle({
  on,
  onClick,
  children,
}: {
  on: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={on}
      onClick={onClick}
      className={cn(
        "rounded-full border px-2.5 py-0.5 text-[12.5px] capitalize transition-colors",
        on
          ? "border-transparent bg-text text-bg"
          : "border-border text-text2 hover:bg-surface2",
      )}
    >
      {children}
    </button>
  );
}

function TargetEditor({
  t,
  original,
  d,
  onClose,
}: {
  t: Target;
  original: string;
  d: Profile;
  onClose: () => void;
}) {
  const [x, setX] = useState<Target>(() => structuredClone(t));
  const [salary, setSalary] = useState(
    t.skip.min_salary ? String(t.skip.min_salary) : "",
  );
  const isNew = !original;
  const save = useAction(() => "/profile/target", {
    body: () => ({
      original,
      target: { ...x, skip: { ...x.skip, min_salary: salary } },
    }),
    refresh: [["profile"]],
    onDone: (r) => r.ok && onClose(),
  });
  const set = (p: Partial<Target>) => setX((v) => ({ ...v, ...p }));
  const setPlace = (i: number, p: Partial<TargetPlace>) =>
    set({
      locations: x.locations.map((l, j) => (j === i ? { ...l, ...p } : l)),
    });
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
              value={x.name}
              maxLength={60}
              placeholder="e.g. AI Engineer"
              onChange={(e) => set({ name: e.target.value })}
              autoFocus={isNew}
            />
          </Label>
          <label className="flex items-center gap-2 pb-2 text-[13.5px]">
            <Switch
              on={x.enabled}
              onChange={(on) => set({ enabled: on })}
              label="Search this target"
            />
            Search this target
          </label>
        </div>
        <Label text="Job titles: type one and press Enter">
          <ChipInput
            value={x.titles}
            onChange={(titles) => set({ titles })}
            placeholder="e.g. Staff Software Engineer"
          />
        </Label>
        <div>
          <div className="mb-1.5 text-[13px] font-medium text-text2">
            Places
          </div>
          <div className="flex flex-col gap-2">
            {x.locations.map((p, i) => {
              const kinds = p.workplace_types ?? [];
              return (
                <div
                  key={i}
                  className="flex flex-wrap items-center gap-2 rounded-control border border-border px-2.5 py-2"
                >
                  <MapPin size={14} className="text-muted" />
                  <Input
                    value={p.name}
                    onChange={(e) =>
                      setPlace(i, { name: e.target.value, geo_id: undefined })
                    }
                    placeholder="City, region or country"
                    aria-label="Place"
                    className="h-8 min-w-48 flex-1"
                  />
                  <div className="flex gap-1">
                    {WORKPLACES.map((w) => {
                      const on = kinds.includes(w);
                      return (
                        <Toggle
                          key={w}
                          on={on}
                          onClick={() => {
                            const next = on
                              ? kinds.filter((k) => k !== w)
                              : [...kinds, w];
                            setPlace(i, {
                              workplace_types: next.length ? next : null,
                            });
                          }}
                        >
                          {w}
                        </Toggle>
                      );
                    })}
                  </div>
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-label={`Remove ${p.name || "place"}`}
                    onClick={() =>
                      set({ locations: x.locations.filter((_, j) => j !== i) })
                    }
                  >
                    <Trash2 size={13} />
                  </Button>
                </div>
              );
            })}
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                onClick={() =>
                  set({
                    locations: [
                      ...x.locations,
                      { name: "", workplace_types: null },
                    ],
                  })
                }
              >
                <Plus size={13} /> Add a place
              </Button>
              <span className="text-[12.5px] text-muted">
                No workplace picked = any. “Canada” with Remote finds remote
                jobs anywhere in Canada.
              </span>
            </div>
          </div>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <Label text="Posted within">
            <Select
              value={String(x.posted_within_days ?? "")}
              onChange={(e) =>
                set({
                  posted_within_days: e.target.value
                    ? Number(e.target.value)
                    : null,
                })
              }
            >
              <option value="">Any time</option>
              {POSTED.map((n) => (
                <option key={n} value={String(n)}>
                  {days(n)}
                </option>
              ))}
            </Select>
          </Label>
          <Label text="Resume sent with these jobs">
            <Select
              value={x.resume ?? ""}
              onChange={(e) => set({ resume: e.target.value || null })}
            >
              <option value="">Your rendered resume</option>
              {d.uploaded.map((u) => (
                <option key={u}>{u}</option>
              ))}
            </Select>
          </Label>
        </div>
        {x.site === "linkedin" && (
          <fieldset className="flex flex-col gap-2.5 rounded-control border border-border px-3 py-2.5">
            <legend className="px-1 text-[13px] font-medium text-text2">
              LinkedIn options
            </legend>
            <label className="flex items-center gap-2 text-[13.5px]">
              <Switch
                on={x.linkedin.easy_apply_only}
                onChange={(on) =>
                  set({ linkedin: { ...x.linkedin, easy_apply_only: on } })
                }
                label="Easy Apply jobs only"
              />
              Easy Apply jobs only
              <span className="text-[12.5px] text-muted">
                (the agent can only apply through Easy Apply)
              </span>
            </label>
            <div className="flex flex-wrap items-center gap-1.5 text-[13.5px]">
              <span className="mr-1 text-text2">Experience level:</span>
              {d.search.experience_levels.map((lv) => {
                const on = x.linkedin.experience.includes(lv);
                return (
                  <Toggle
                    key={lv}
                    on={on}
                    onClick={() =>
                      set({
                        linkedin: {
                          ...x.linkedin,
                          experience: on
                            ? x.linkedin.experience.filter((v) => v !== lv)
                            : [...x.linkedin.experience, lv],
                        },
                      })
                    }
                  >
                    {LEVEL_LABEL[lv] ?? lv}
                  </Toggle>
                );
              })}
              <span className="text-[12.5px] text-muted">none = any</span>
            </div>
          </fieldset>
        )}
        <div className="grid gap-3 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
          <Label text="Skip jobs with these words in the title or description">
            <ChipInput
              value={x.skip.words}
              onChange={(words) => set({ skip: { ...x.skip, words } })}
              placeholder="e.g. clearance"
            />
          </Label>
          <Label text="Skip if the salary tops out below (yearly)">
            <Input
              value={salary}
              onChange={(e) => setSalary(e.target.value)}
              inputMode="numeric"
              placeholder="no minimum"
            />
          </Label>
        </div>
        <div className="flex items-center gap-2">
          <Button
            variant="primary"
            type="submit"
            busy={save.isPending}
            disabled={
              !x.name.trim() ||
              !x.titles.length ||
              !x.locations.some((l) => l.name.trim())
            }
          >
            {isNew ? "Add target" : "Save"}
          </Button>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <span className="text-[12.5px] text-muted">
            The old preferences file is kept as a dated backup.
          </span>
        </div>
      </form>
    </Card>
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
      original: t.name,
      target: { ...t, titles: [...t.titles, title] },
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
