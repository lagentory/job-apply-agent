/** Settings: five pages (General, AI models, Agent, Browser, Advanced), docs/workflow/20-profile-settings-redesign.md §3.
 * Each option saves as soon as it changes; Reset puts back the default from data/config/settings.toml. */
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams } from "@tanstack/react-router";
import {
  CheckCircle2,
  CircleAlert,
  KeyRound,
  MonitorUp,
  Plus,
  RotateCcw,
  Search,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { OpenInChrome, Switch } from "@/components/extra";
import {
  Button,
  Card,
  InlineConfirm,
  Input,
  PageHeader,
  Pill,
  Segmented,
  Select,
  SkeletonRows,
} from "@/components/ui";
import { type Done, get, post } from "@/lib/api";
import { showDone, useNav } from "@/lib/hooks";
import {
  effectiveMotion,
  type MotionPref,
  setPrefs,
  THEMES,
  usePrefs,
} from "@/lib/prefs";
import { cn } from "@/lib/utils";

interface Field {
  key: string;
  label: string;
  kind:
    "int" | "float" | "bool" | "select" | "multi" | "text" | "time" | "hours";
  help?: string;
  placeholder?: string;
  unit?: string;
  min?: number;
  max?: number;
  step?: number;
  options?: [string, string][];
  value: unknown;
  default: unknown;
  changed: boolean;
}
interface SettingsPageInfo {
  id: string;
  label: string;
  about: string;
  sections: { title: string | null; fields: string[] }[];
}
interface SettingsData {
  pages: SettingsPageInfo[];
  sections: { id: string; title: string; about: string; fields: Field[] }[];
  models: {
    key: string;
    label: string;
    help: string;
    value: string;
    effective: string;
    changed: boolean;
  }[];
  keys: {
    key: string;
    label: string;
    provider?: string;
    secret: boolean;
    status: string;
    source: string | null;
    changed: boolean;
  }[];
  read_only: { key: string; label: string; value: string }[];
  known_models: string[];
  problems: string[];
}
interface ChromeStatus {
  ok: boolean;
  browser: string | null;
  tabs: number;
  linkedin_tabs: number;
  error: string | null;
  profile_url: string | null;
}

const pageKeys = (p: SettingsPageInfo) => p.sections.flatMap((s) => s.fields);

export function SettingsPage() {
  const q = useQuery({
    queryKey: ["settings"],
    queryFn: () => get<SettingsData>("/settings"),
  });
  const params = useParams({ strict: false }) as { page?: string };
  const [query, setQuery] = useState("");
  const [onlyChanged, setOnlyChanged] = useState(false);
  const navigate = useNavigate();
  const d = q.data;
  const byKey = useMemo(
    () =>
      Object.fromEntries(
        (d?.sections ?? []).flatMap((s) => s.fields.map((f) => [f.key, f])),
      ),
    [d],
  );
  if (!d) return <SkeletonRows n={5} h="h-32" />;

  const page = d.pages.find((p) => p.id === params.page) ?? d.pages[0];
  const fieldsOf = (keys: string[]) =>
    keys.map((k) => byKey[k]).filter((f): f is Field => !!f);
  const changedFields = d.pages.flatMap((p) =>
    fieldsOf(pageKeys(p)).filter((f) => f.changed),
  );
  const changedAi =
    d.models.filter((m) => m.changed).length +
    d.keys.filter((k) => k.changed && k.provider).length;
  const changedNotify = d.keys.filter((k) => k.changed && !k.provider).length;
  const pageChanged = (p: SettingsPageInfo) =>
    fieldsOf(pageKeys(p)).some((f) => f.changed) ||
    (p.id === "ai" && changedAi > 0) ||
    (p.id === "general" && changedNotify > 0);
  const needle = query.trim().toLowerCase();
  const matches = (f: Field) =>
    `${f.label} ${f.help ?? ""} ${f.key}`.toLowerCase().includes(needle);
  const groups = (keep: (f: Field) => boolean) =>
    d.pages.flatMap((p) =>
      p.sections
        .map((s) => ({
          p,
          title: s.title ? `${p.label} · ${s.title}` : p.label,
          fields: fieldsOf(s.fields).filter(keep),
        }))
        .filter((x) => x.fields.length),
    );
  const go = (id: string) => {
    setQuery("");
    setOnlyChanged(false);
    void navigate({ to: "/settings/$page", params: { page: id } });
  };

  return (
    <>
      <PageHeader
        title="Settings"
        sub="How the agent runs. Each option saves as soon as you change it; a blue dot marks what you changed, and Reset puts it back."
      />
      <SetupChecklist />
      <div className="grid gap-6 lg:grid-cols-[200px_minmax(0,1fr)]">
        <nav
          className="flex flex-col gap-3 text-[13.5px] lg:sticky lg:top-[calc(var(--pin-h,0px)+16px)] lg:self-start"
          aria-label="Settings pages"
        >
          <label className="relative block">
            <Search
              size={14}
              className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-muted"
            />
            <Input
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setOnlyChanged(false);
              }}
              placeholder="Search settings"
              aria-label="Search settings"
              className="w-full pl-8"
            />
          </label>
          <Select
            className="lg:hidden"
            aria-label="Settings page"
            value={page.id}
            onChange={(e) => go(e.target.value)}
          >
            {d.pages.map((p) => (
              <option key={p.id} value={p.id}>
                {p.label}
              </option>
            ))}
          </Select>
          <div className="hidden flex-col gap-0.5 lg:flex">
            {d.pages.map((p) => {
              const on = !needle && !onlyChanged && p.id === page.id;
              return (
                <Link
                  key={p.id}
                  to="/settings/$page"
                  params={{ page: p.id }}
                  onClick={() => {
                    setQuery("");
                    setOnlyChanged(false);
                  }}
                  className={cn(
                    "flex items-center gap-1.5 rounded-md px-2.5 py-1.5 no-underline",
                    on
                      ? "bg-surface2 font-medium text-text"
                      : "text-text2 hover:bg-surface2 hover:text-text",
                  )}
                >
                  {p.label}
                  {pageChanged(p) && (
                    <span
                      className="ml-auto size-1.5 rounded-full bg-accent"
                      aria-label="changed"
                    />
                  )}
                </Link>
              );
            })}
          </div>
          <button
            type="button"
            onClick={() => {
              setOnlyChanged((v) => !v);
              setQuery("");
            }}
            className={cn(
              "flex items-center gap-2 rounded-md px-2.5 py-1.5 text-left text-[13px]",
              onlyChanged
                ? "bg-surface2 font-medium text-text"
                : "text-muted hover:bg-surface2",
            )}
          >
            <span className="size-1.5 rounded-full bg-accent" /> Changed (
            {changedFields.length + changedAi + changedNotify})
          </button>
        </nav>

        <div className="min-w-0">
          {needle ? (
            <>
              <p className="mb-3 text-[13px] text-muted">
                {groups(matches).reduce((n, x) => n + x.fields.length, 0)}{" "}
                options match “{query.trim()}”.
              </p>
              {groups(matches).map((x) => (
                <FieldGroup
                  key={x.title}
                  title={x.title}
                  to={x.p.id}
                  fields={x.fields}
                />
              ))}
            </>
          ) : onlyChanged ? (
            <>
              <p className="mb-3 text-[13px] text-muted">
                {changedFields.length} options changed from the default
                {changedAi + changedNotify
                  ? `, plus ${changedAi + changedNotify} model or account set on this page`
                  : ""}
                .
              </p>
              {groups((f) => f.changed).map((x) => (
                <FieldGroup
                  key={x.title}
                  title={x.title}
                  to={x.p.id}
                  fields={x.fields}
                />
              ))}
            </>
          ) : (
            <PageBody d={d} page={page} fieldsOf={fieldsOf} />
          )}
        </div>
      </div>
    </>
  );
}

/** What still stops the agent, with a link to fix each; gone once everything is set up. */
function SetupChecklist() {
  const nav = useNav();
  const items = [
    ...(nav.data?.setup?.settings ?? []),
    ...(nav.data?.setup?.profile ?? []),
  ];
  if (!items.length) return null;
  return (
    <Card className="mb-5 flex flex-col gap-2.5 border-transparent bg-warn-soft">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <b className="text-[14px] text-warn">
          Finish setting up · {items.length}{" "}
          {items.length === 1 ? "thing" : "things"} left
        </b>
        <span className="text-[12px] text-muted">
          Disappears when everything is done
        </span>
      </div>
      <ul className="flex flex-col gap-1.5 text-[13.5px]">
        {items.map((i) => (
          <li key={i.key} className="flex flex-wrap items-center gap-x-2">
            <CircleAlert size={14} className="text-warn" /> {i.text}
            <Link to={i.to} className="text-accent-text">
              {i.fix} →
            </Link>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function Heading({ title, sub }: { title: string; sub?: string }) {
  return (
    <div className="mb-2 mt-7">
      <h3 className="text-[11.5px] font-semibold uppercase tracking-wide text-muted">
        {title}
      </h3>
      {sub && <p className="mt-0.5 text-[12.5px] text-muted">{sub}</p>}
    </div>
  );
}

function Rows({ fields }: { fields: Field[] }) {
  if (!fields.length) return null;
  return (
    <Card className="divide-y divide-border p-0">
      {fields.map((f) => (
        <FieldRow key={f.key} f={f} />
      ))}
    </Card>
  );
}

function PageBody({
  d,
  page,
  fieldsOf,
}: {
  d: SettingsData;
  page: SettingsPageInfo;
  fieldsOf: (keys: string[]) => Field[];
}) {
  const sections = page.sections.map((s) => ({
    title: s.title,
    fields: fieldsOf(s.fields),
  }));
  const body = sections.map((s) => (
    <div key={s.title ?? "_"}>
      {s.title && <Heading title={s.title} />}
      <Rows fields={s.fields} />
      {page.id === "general" && s.title === "Notifications" && (
        <NotifyKeys d={d} />
      )}
    </div>
  ));
  return (
    <section>
      <h2 className="h2 mb-1">{page.label}</h2>
      <p className="-mb-2 text-[13px] text-muted">{page.about}</p>
      {page.id === "general" && <AppearanceSection />}
      {page.id === "ai" && (
        <>
          <Models d={d} />
          <Accounts d={d} />
        </>
      )}
      {page.id === "browser" && (
        <>
          <Chrome />
          <Card className="mt-3 divide-y divide-border p-0">
            {d.read_only.map((r) => (
              <div
                key={r.key}
                className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-[13.5px]"
              >
                <span>
                  {r.label}{" "}
                  <span className="text-[12px] text-muted">
                    · set where the agent starts (.env)
                  </span>
                </span>
                <span className="text-text2">
                  {r.value || <span className="text-muted">not set</span>}
                </span>
              </div>
            ))}
          </Card>
        </>
      )}
      {body}
    </section>
  );
}

function FieldGroup({
  title,
  to,
  fields,
}: {
  title: string;
  to: string;
  fields: Field[];
}) {
  return (
    <section className="mb-5">
      <div className="mb-2 flex items-baseline justify-between gap-2">
        <h2 className="h2">{title}</h2>
        <Link
          to="/settings/$page"
          params={{ page: to }}
          className="text-[12.5px] text-muted"
        >
          Open page →
        </Link>
      </div>
      <Rows fields={fields} />
    </section>
  );
}

function NotifyKeys({ d }: { d: SettingsData }) {
  const qc = useQueryClient();
  const keys = d.keys.filter((k) => !k.provider);
  return (
    <div className="mt-5">
      <h3 className="mb-1 text-[14px] font-semibold">Where to send them</h3>
      <p className="mb-3 text-[13px] text-muted">
        An ntfy topic or a Telegram bot. Values are saved in your own folder.
      </p>
      <Card className="divide-y divide-border p-0">
        {keys.map((k) => (
          <KeyRow
            key={k.key}
            k={k}
            onSaved={() => qc.invalidateQueries({ queryKey: ["settings"] })}
            candidates={[]}
          />
        ))}
      </Card>
    </div>
  );
}

// ------------------------------------------------------------------ one option

function shownValue(f: Field, v: unknown): string {
  if (typeof v === "boolean") return v ? "on" : "off";
  if (Array.isArray(v))
    return v.length
      ? v
          .map((x) => f.options?.find((o) => o[0] === x)?.[1] ?? String(x))
          .join(", ")
      : "none";
  if (v === "" || v === null || v === undefined) return "empty";
  const opt = f.options?.find((o) => o[0] === String(v));
  return opt ? opt[1].split(":")[0] : String(v);
}

const same = (a: unknown, b: unknown) =>
  (Array.isArray(a) ? JSON.stringify([...a].sort()) : String(a ?? "")) ===
  (Array.isArray(b) ? JSON.stringify([...b].sort()) : String(b ?? ""));

/** One option: saves as soon as it changes (number and text boxes: when you leave them or press Enter). */
function FieldRow({ f }: { f: Field }) {
  const qc = useQueryClient();
  const [v, setV] = useState<unknown>(f.value);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  useEffect(() => setV(f.value), [f.value]);
  useEffect(() => {
    if (!saved) return;
    const t = setTimeout(() => setSaved(false), 2200);
    return () => clearTimeout(t);
  }, [saved]);
  const send = async (body: {
    changes: Record<string, unknown>;
    reset: string[];
  }) => {
    setBusy(true);
    try {
      const r = await post("/settings", body);
      if (r.ok) {
        setSaved(true);
        await qc.invalidateQueries({ queryKey: ["settings"] });
        await qc.invalidateQueries({ queryKey: ["nav"] });
      } else {
        showDone(r);
        setV(f.value);
      }
    } catch (e) {
      toast.error((e as Error).message);
      setV(f.value);
    } finally {
      setBusy(false);
    }
  };
  const commit = (next: unknown) => {
    if (!same(next, f.value))
      void send({ changes: { [f.key]: next }, reset: [] });
  };
  const change = (next: unknown, now: boolean) => {
    setV(next);
    if (now) commit(next);
  };
  return (
    <div className="grid gap-2 px-4 py-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,320px)] sm:items-center">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2 text-[13.5px] font-medium">
          {f.changed && (
            <span
              className="size-1.5 rounded-full bg-accent"
              aria-label="changed from the default"
            />
          )}
          {f.label}
          {f.changed && (
            <button
              type="button"
              disabled={busy}
              onClick={() => send({ changes: {}, reset: [f.key] })}
              className="inline-flex items-center gap-1 text-[12px] font-normal text-muted hover:text-text"
              title="Put back the default from settings.toml"
            >
              <RotateCcw size={11} /> Reset to {shownValue(f, f.default)}
            </button>
          )}
          {saved && (
            <span className="inline-flex items-center gap-1 text-[12px] font-normal text-good">
              <CheckCircle2 size={12} /> Saved
            </span>
          )}
        </div>
        {f.help && <div className="text-[12.5px] text-muted">{f.help}</div>}
      </div>
      <div className="flex items-center gap-2 sm:justify-end">
        <Control f={f} value={v} onChange={change} onCommit={() => commit(v)} />
        {f.unit && <span className="text-[12.5px] text-muted">{f.unit}</span>}
      </div>
    </div>
  );
}

function Control({
  f,
  value,
  onChange,
  onCommit,
}: {
  f: Field;
  value: unknown;
  onChange: (v: unknown, now: boolean) => void;
  onCommit: () => void;
}) {
  const enter = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") (e.target as HTMLInputElement).blur();
  };
  if (f.kind === "bool")
    return (
      <Switch
        on={Boolean(value)}
        onChange={(on) => onChange(on, true)}
        label={f.label}
      />
    );
  if (f.kind === "select")
    return (
      <Select
        value={String(value ?? "")}
        onChange={(e) => onChange(e.target.value, true)}
        className="w-full sm:w-auto"
        aria-label={f.label}
      >
        {f.options?.map(([v, l]) => (
          <option key={v} value={v}>
            {l}
          </option>
        ))}
      </Select>
    );
  if (f.kind === "multi") {
    const list = Array.isArray(value) ? (value as string[]) : [];
    return (
      <div className="flex flex-col gap-1 text-[13px]">
        {f.options?.map(([v, l]) => (
          <label key={v} className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={list.includes(v)}
              onChange={(e) =>
                onChange(
                  e.target.checked ? [...list, v] : list.filter((x) => x !== v),
                  true,
                )
              }
            />
            {l}
          </label>
        ))}
      </div>
    );
  }
  if (f.kind === "hours") {
    const [from = "", to = ""] = String(value ?? "").split("-");
    return (
      <div className="flex items-center gap-1.5">
        <Input
          type="time"
          value={from}
          aria-label={`${f.label} from`}
          onChange={(e) => onChange(`${e.target.value}-${to}`, false)}
          onBlur={onCommit}
          onKeyDown={enter}
          className="w-28"
        />
        <span className="text-muted">to</span>
        <Input
          type="time"
          value={to}
          aria-label={`${f.label} to`}
          onChange={(e) => onChange(`${from}-${e.target.value}`, false)}
          onBlur={onCommit}
          onKeyDown={enter}
          className="w-28"
        />
      </div>
    );
  }
  const numeric = f.kind === "int" || f.kind === "float";
  const box = (
    <Input
      type={f.kind === "time" ? "time" : numeric ? "number" : "text"}
      value={String(value ?? "")}
      min={f.min}
      max={f.max}
      step={f.kind === "int" ? 1 : (f.step ?? "any")}
      placeholder={f.placeholder}
      aria-label={f.label}
      onChange={(e) => onChange(e.target.value, false)}
      onBlur={onCommit}
      onKeyDown={enter}
      className={cn(
        "text-right",
        numeric || f.kind === "time" ? "w-28" : "w-full sm:w-56",
      )}
    />
  );
  if (f.key !== "daily.time_zone") return box;
  return (
    <div className="flex items-center gap-2">
      {box}
      <Button
        size="sm"
        onClick={() =>
          onChange(Intl.DateTimeFormat().resolvedOptions().timeZone, true)
        }
      >
        Use this PC's
      </Button>
    </div>
  );
}

// ------------------------------------------------------------------ appearance and motion

function AppearanceSection() {
  const prefs = usePrefs();
  const reducedBySystem =
    prefs.motion === "full" && effectiveMotion(prefs) === "reduced";
  return (
    <>
      <Heading
        title="Theme"
        sub="Dark, Light, or a theme its maker named. Every colour in the window follows; saved in this browser only."
      />
      <div
        className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-5"
        role="radiogroup"
        aria-label="Theme"
      >
        {THEMES.map((t) => {
          const on = prefs.theme === t.id;
          return (
            <button
              key={t.id}
              type="button"
              role="radio"
              aria-checked={on}
              onClick={() => setPrefs({ theme: t.id })}
              className={cn(
                "flex flex-col gap-2 rounded-card border p-2.5 text-left transition-colors",
                on
                  ? "border-accent bg-accent-soft ring-1 ring-accent"
                  : "border-border hover:border-border2",
              )}
            >
              <span
                data-theme={t.id}
                aria-hidden
                className="flex h-[62px] items-end rounded-md border border-border p-2"
                style={{ background: t.bg }}
              >
                <span className="flex w-full items-center gap-1.5 rounded-[5px] bg-surface2 px-2 py-1.5">
                  <span className="h-[3px] flex-1 rounded-full bg-text" />
                  {t.dots.map((c) => (
                    <span
                      key={c}
                      className="size-2 rounded-full"
                      style={{ background: c }}
                    />
                  ))}
                </span>
              </span>
              <span
                className={cn(
                  "flex items-center gap-1 text-[13px]",
                  on ? "font-semibold text-text" : "text-text2",
                )}
              >
                {on && <CheckCircle2 size={13} className="text-accent" />}
                {t.name}
              </span>
            </button>
          );
        })}
      </div>
      <Heading title="Motion" />
      <div className="flex flex-col gap-2">
        <Segmented<MotionPref>
          value={prefs.motion}
          onChange={(motion) => setPrefs({ motion })}
          options={[
            { value: "full", label: "Full" },
            { value: "reduced", label: "Reduced" },
            { value: "off", label: "Off" },
          ]}
        />
        <span className="text-[12.5px] text-muted">
          Full: rows fold away, numbers roll, themes cross-fade. Reduced: quick
          fades only. Off: no movement.
          {reducedBySystem &&
            " Your system asks for reduced motion, so Reduced is used."}
        </span>
      </div>
    </>
  );
}

// ------------------------------------------------------------------ models and accounts

function Models({ d }: { d: SettingsData }) {
  const qc = useQueryClient();
  const refresh = () => qc.invalidateQueries({ queryKey: ["settings"] });
  return (
    <>
      <Heading
        title="Models"
        sub="Which model does each job, written provider/model. Its provider needs an account below."
      />
      {d.problems.length > 0 && (
        <Card className="mb-3 border-transparent bg-warn-soft text-[13.5px] text-warn">
          {d.problems.map((p) => (
            <div key={p} className="flex gap-2">
              <CircleAlert size={15} className="mt-0.5 shrink-0" /> {p}
            </div>
          ))}
        </Card>
      )}
      <Card className="flex flex-col gap-4">
        <datalist id="known-models">
          {d.known_models.map((m) => (
            <option key={m} value={m} />
          ))}
        </datalist>
        {d.models.map((m) => (
          <ModelRow key={m.key} m={m} onSaved={refresh} />
        ))}
      </Card>
    </>
  );
}

const providerName = (label: string) => label.replace(/ API key$/, "");

/** API keys as accounts: the ones you have, each with Test / Replace / Remove, and an "Add account" chip
 * for every provider without one. Keys are never shown again: only their last 4 characters. */
function Accounts({ d }: { d: SettingsData }) {
  const qc = useQueryClient();
  const refresh = () => qc.invalidateQueries({ queryKey: ["settings"] });
  const [adding, setAdding] = useState<string | null>(null);
  const providers = d.keys.filter((k) => k.provider);
  const have = providers.filter((k) => k.status);
  const missing = providers.filter((k) => !k.status);
  const models = d.models.map((m) => m.effective).filter(Boolean);
  const candidates = [...models, ...d.known_models];
  const usedBy = (provider: string) =>
    d.models
      .filter((m) => m.effective.startsWith(`${provider}/`))
      .map((m) => m.label);
  const add = providers.find((k) => k.key === adding);
  return (
    <>
      <Heading
        title="Accounts"
        sub="The API keys that pay for the models. Saved in your own folder; only the last 4 characters are ever shown."
      />
      {have.length > 0 && (
        <Card className="mb-3 divide-y divide-border p-0">
          {have.map((k) => (
            <AccountRow
              key={k.key}
              k={k}
              usedBy={usedBy(k.provider!)}
              model={candidates.find((c) => c.startsWith(`${k.provider}/`))}
              onSaved={refresh}
            />
          ))}
        </Card>
      )}
      {add ? (
        <AddAccount
          k={add}
          model={candidates.find((c) => c.startsWith(`${add.provider}/`))}
          onDone={(saved) => {
            setAdding(null);
            if (saved) refresh();
          }}
        />
      ) : (
        missing.length > 0 && (
          <div className="flex flex-col gap-2">
            <span className="text-[11.5px] font-semibold uppercase tracking-wide text-muted">
              Add account
            </span>
            <div className="flex flex-wrap gap-2">
              {missing.map((k) => (
                <button
                  key={k.key}
                  type="button"
                  onClick={() => setAdding(k.key)}
                  className="inline-flex items-center gap-1.5 rounded-pill border border-border2 px-3.5 py-1.5 text-[13px] text-text2 transition-colors hover:border-accent hover:text-text"
                >
                  <Plus size={13} /> {providerName(k.label)}
                </button>
              ))}
            </div>
          </div>
        )
      )}
    </>
  );
}

function AccountRow({
  k,
  usedBy,
  model,
  onSaved,
}: {
  k: SettingsData["keys"][number];
  usedBy: string[];
  model?: string;
  onSaved: () => void;
}) {
  const [replacing, setReplacing] = useState(false);
  const [v, setV] = useState("");
  const [busy, setBusy] = useState<"" | "save" | "test">("");
  return (
    <div className="flex flex-col gap-2 px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
        <KeyRound size={14} className="text-muted" />
        <span className="text-[13.5px] font-medium">
          {providerName(k.label)}
        </span>
        <span className="font-mono text-[12px] text-muted">{k.status}</span>
        <span className="text-[12px] text-muted">
          {k.source === "settings page" ? "added here" : `from ${k.source}`}
        </span>
        {usedBy.length > 0 && (
          <Pill tone="good">used by {usedBy.join(", ").toLowerCase()}</Pill>
        )}
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            disabled={!model}
            busy={busy === "test"}
            title={
              model
                ? `Test the saved key with ${model}`
                : "Choose a model from this provider first"
            }
            onClick={async () => {
              setBusy("test");
              await act("/settings/test-model", { model });
              setBusy("");
            }}
          >
            Test
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => setReplacing((r) => !r)}
          >
            Replace
          </Button>
          {k.source === "settings page" && (
            <InlineConfirm
              size="sm"
              variant="danger"
              label="Remove"
              question="Remove this key? A key in .env, if any, is used again."
              yes="Yes, remove"
              onConfirm={async () => {
                if (
                  (await act("/settings/env", { values: { [k.key]: null } }))
                    ?.ok
                )
                  onSaved();
              }}
            />
          )}
        </div>
      </div>
      {replacing && (
        <div className="flex flex-wrap items-center gap-2 pl-6">
          <Input
            type="password"
            autoComplete="off"
            value={v}
            onChange={(e) => setV(e.target.value)}
            placeholder="Paste the new key"
            className="max-w-sm flex-1"
          />
          <Button
            size="sm"
            variant="primary"
            disabled={!v}
            busy={busy === "save"}
            onClick={async () => {
              setBusy("save");
              if (
                (await act("/settings/env", { values: { [k.key]: v } }))?.ok
              ) {
                setV("");
                setReplacing(false);
                onSaved();
              }
              setBusy("");
            }}
          >
            Save
          </Button>
        </div>
      )}
    </div>
  );
}

function AddAccount({
  k,
  model,
  onDone,
}: {
  k: SettingsData["keys"][number];
  model?: string;
  onDone: (saved: boolean) => void;
}) {
  const [v, setV] = useState("");
  const [busy, setBusy] = useState<"" | "save" | "test">("");
  return (
    <Card className="flex flex-col gap-3">
      <div className="text-[13.5px] font-medium">
        Add {providerName(k.label)} account
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Input
          type="password"
          autoComplete="off"
          autoFocus
          value={v}
          onChange={(e) => setV(e.target.value)}
          placeholder={`Paste your ${k.label}`}
          className="max-w-md flex-1"
        />
        <Button
          size="sm"
          disabled={!v || !model}
          busy={busy === "test"}
          title={
            model
              ? `Try the key with ${model} before saving`
              : "No model from this provider to test with"
          }
          onClick={async () => {
            setBusy("test");
            await act("/settings/test-model", { model, key: v });
            setBusy("");
          }}
        >
          Test
        </Button>
        <Button
          size="sm"
          variant="primary"
          disabled={!v}
          busy={busy === "save"}
          onClick={async () => {
            setBusy("save");
            const ok = (await act("/settings/env", { values: { [k.key]: v } }))
              ?.ok;
            setBusy("");
            if (ok) onDone(true);
          }}
        >
          Save
        </Button>
        <Button size="sm" variant="ghost" onClick={() => onDone(false)}>
          Cancel
        </Button>
      </div>
    </Card>
  );
}

async function act(path: string, body: unknown): Promise<Done | null> {
  try {
    const r = await post(path, body);
    showDone(r);
    return r;
  } catch (e) {
    toast.error((e as Error).message);
    return null;
  }
}

function ModelRow({
  m,
  onSaved,
}: {
  m: SettingsData["models"][number];
  onSaved: () => void;
}) {
  const [v, setV] = useState(m.value || m.effective);
  const [busy, setBusy] = useState<"" | "save" | "test">("");
  const role = {
    JOBAGENT_LLM_JUDGE: "judge",
    JOBAGENT_LLM_FAST: "fast",
    JOBAGENT_LLM_TEACHER: "teacher",
  }[m.key];
  const isModel = Boolean(role);
  const dirty = v !== (m.value || m.effective);
  return (
    <div className="grid gap-2 xl:grid-cols-[180px_1fr] xl:items-center">
      <div>
        <div className="text-[13.5px] font-medium">{m.label}</div>
        {m.help && <div className="text-[12px] text-muted">{m.help}</div>}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Input
          value={v}
          list={isModel ? "known-models" : undefined}
          onChange={(e) => setV(e.target.value)}
          placeholder={isModel ? "provider/model" : ""}
          className="max-w-sm flex-1"
        />
        <Button
          size="sm"
          variant={dirty ? "primary" : "secondary"}
          disabled={!dirty}
          busy={busy === "save"}
          onClick={async () => {
            setBusy("save");
            if ((await act("/settings/env", { values: { [m.key]: v } }))?.ok)
              onSaved();
            setBusy("");
          }}
        >
          Save
        </Button>
        {isModel && (
          <Button
            size="sm"
            busy={busy === "test"}
            onClick={async () => {
              setBusy("test");
              await act("/settings/test-model", { model: v });
              setBusy("");
            }}
          >
            Test
          </Button>
        )}
        {m.changed && (
          <Button
            size="sm"
            variant="ghost"
            title="Use the value from .env again"
            onClick={async () => {
              if (
                (await act("/settings/env", { values: { [m.key]: null } }))?.ok
              )
                onSaved();
            }}
          >
            <RotateCcw size={13} /> Use .env
          </Button>
        )}
      </div>
    </div>
  );
}

function KeyRow({
  k,
  onSaved,
  candidates,
}: {
  k: SettingsData["keys"][number];
  onSaved: () => void;
  candidates: string[];
}) {
  const [v, setV] = useState("");
  const [busy, setBusy] = useState<"" | "save" | "test">("");
  // test with a model of this provider you already use (or one from the price list)
  const model = k.provider
    ? candidates.find((c) => c.startsWith(`${k.provider}/`))
    : undefined;
  return (
    <div className="grid gap-2 px-4 py-3 sm:grid-cols-[200px_1fr] sm:items-center">
      <div>
        <div className="flex items-center gap-1.5 text-[13.5px] font-medium">
          {k.secret && <KeyRound size={13} className="text-muted" />} {k.label}
        </div>
        <div className="text-[12px] text-muted">
          {k.status ? (
            <>
              {k.status}
              {k.source && ` · from ${k.source}`}
            </>
          ) : (
            "not set"
          )}
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Input
          type={k.secret ? "password" : "text"}
          autoComplete="off"
          value={v}
          onChange={(e) => setV(e.target.value)}
          placeholder={
            k.status ? "Paste a new value to replace it" : "Paste it here"
          }
          className="max-w-sm flex-1"
        />
        <Button
          size="sm"
          variant={v ? "primary" : "secondary"}
          disabled={!v}
          busy={busy === "save"}
          onClick={async () => {
            setBusy("save");
            if ((await act("/settings/env", { values: { [k.key]: v } }))?.ok) {
              setV("");
              onSaved();
            }
            setBusy("");
          }}
        >
          Save
        </Button>
        {k.provider && (
          <Button
            size="sm"
            disabled={(!v && !k.status) || !model}
            busy={busy === "test"}
            title={
              !model
                ? "Set a model from this provider first"
                : v
                  ? `Test the key you typed with ${model} (not saved yet)`
                  : `Test the saved key with ${model}`
            }
            onClick={async () => {
              setBusy("test");
              await act("/settings/test-model", { model, key: v || undefined });
              setBusy("");
            }}
          >
            Test
          </Button>
        )}
        {k.source === "settings page" && (
          <InlineConfirm
            size="sm"
            variant="danger"
            label="Remove"
            question="Remove the key saved here? .env's value (if any) is used again."
            yes="Yes, remove"
            onConfirm={async () => {
              if (
                (await act("/settings/env", { values: { [k.key]: null } }))?.ok
              )
                onSaved();
            }}
          />
        )}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ Job Agent Chrome

function Chrome() {
  const q = useQuery({
    queryKey: ["browser-status"],
    queryFn: () => get<ChromeStatus>("/browser/status"),
    refetchInterval: 15000,
  });
  const [url, setUrl] = useState("https://www.linkedin.com/");
  const s = q.data;
  return (
    <>
      <p className="mb-3 text-[13px] text-muted">
        The Chrome window with your LinkedIn sign-in, which the agent works in.
        Open LinkedIn pages in it to check or change something yourself; the
        agent waits while you do.
      </p>
      <Card className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2 text-[13.5px]">
          {s?.ok ? (
            <>
              <CheckCircle2 size={16} className="text-good" /> Reachable{" "}
              <span className="text-muted">· {s.browser}</span>
              <Pill>{s.tabs} tabs</Pill>
              <Pill tone="info">{s.linkedin_tabs} on LinkedIn</Pill>
            </>
          ) : (
            <>
              <CircleAlert size={16} className="text-bad" />{" "}
              <span className="text-bad">{s?.error ?? "Checking…"}</span>
            </>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          <OpenInChrome page="feed">LinkedIn home</OpenInChrome>
          <OpenInChrome page="profile">My profile</OpenInChrome>
          <OpenInChrome page="jobs">Jobs</OpenInChrome>
          <OpenInChrome page="applied">Applied jobs</OpenInChrome>
          <OpenInChrome page="messages">Messages</OpenInChrome>
        </div>
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={async (e) => {
            e.preventDefault();
            await act("/browser/open", { url });
          }}
        >
          <Input
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            className="max-w-md flex-1"
            aria-label="LinkedIn address"
          />
          <Button size="sm" type="submit">
            <MonitorUp size={14} /> Open this page
          </Button>
          <span className="text-[12px] text-muted">
            linkedin.com pages only
          </span>
        </form>
      </Card>
    </>
  );
}
