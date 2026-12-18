import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, CircleAlert, KeyRound, MonitorUp, RotateCcw } from "lucide-react";
import { AnimatePresence, motion } from "motion/react";
import { useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { OpenInChrome, Switch } from "@/components/extra";
import { Button, Card, InlineConfirm, Input, PageHeader, Pill, Segmented, Select, SkeletonRows } from "@/components/ui";
import { type Done, get, post } from "@/lib/api";
import { showDone } from "@/lib/hooks";
import { type Appearance, DARK_STYLES, type DarkStyle, effectiveMotion, type MotionPref, setPrefs, usePrefs } from "@/lib/prefs";
import { cn } from "@/lib/utils";

interface Field {
  key: string;
  label: string;
  kind: "int" | "float" | "bool" | "select" | "multi" | "text" | "time" | "hours";
  help?: string;
  placeholder?: string;
  unit?: string;
  min?: number;
  max?: number;
  step?: number;
  options?: [string, string][];
  value: unknown;
  changed: boolean;
}
interface SettingsData {
  sections: { id: string; title: string; about: string; fields: Field[] }[];
  models: { key: string; label: string; help: string; value: string; effective: string; changed: boolean }[];
  keys: { key: string; label: string; provider?: string; secret: boolean; status: string; source: string | null; changed: boolean }[];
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

const NAV = [
  ["appearance", "Appearance and motion"],
  ["models", "Models and keys"],
  ["chrome", "Job Agent Chrome"],
  ["limits", "Applications and limits"],
  ["agent", "Agent"],
  ["daily", "Daily run"],
  ["answers", "Answers and tailoring"],
  ["browser", "Browser and pacing"],
  ["resume", "Rendered resume"],
  ["notify", "Notifications"],
  ["env", "Set where it starts"],
] as const;

export function SettingsPage() {
  const q = useQuery({ queryKey: ["settings"], queryFn: () => get<SettingsData>("/settings") });
  const d = q.data;
  if (!d) return <SkeletonRows n={5} h="h-32" />;
  return (
    <>
      <PageHeader
        title="Settings"
        sub="Everything the agent runs with. Changes here are saved in your own folder and win over settings.toml and .env, which stay as they are. Runs started after saving use them."
      />
      <div className="grid gap-6 lg:grid-cols-[190px_1fr]">
        <nav className="hidden flex-col gap-0.5 text-[13.5px] lg:sticky lg:top-[calc(var(--pin-h,0px)+16px)] lg:flex lg:self-start">
          {NAV.map(([id, label]) => (
            <a key={id} href={`#${id}`} className="rounded-md px-2.5 py-1.5 text-text2 no-underline hover:bg-surface2 hover:text-text">
              {label}
            </a>
          ))}
        </nav>
        <div className="flex min-w-0 flex-col gap-6">
          <AppearanceSection />
          <Models d={d} />
          <Chrome />
          <AppSettings d={d} />
          <section id="env" className="scroll-mt-[calc(var(--pin-h,0px)+16px)]">
            <h2 className="h2 mb-1">Set where it starts</h2>
            <p className="mb-3 text-[13px] text-muted">
              Set in <code>.env</code> or <code>docker-compose.yml</code>, read when the agent starts; change them there and restart.
            </p>
            <Card className="divide-y divide-border p-0">
              {d.read_only.map((r) => (
                <div key={r.key} className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-[13.5px]">
                  <span>
                    {r.label} <code className="text-muted">{r.key}</code>
                  </span>
                  <span className="text-text2">{r.value || <span className="text-muted">not set</span>}</span>
                </div>
              ))}
            </Card>
          </section>
        </div>
      </div>
    </>
  );
}

// ------------------------------------------------------------------ appearance and motion

function ThemeSwatch({ theme }: { theme: string }) {
  // A tiny page drawn with the theme's own colours (the CSS variables are scoped by data-theme).
  return (
    <div data-theme={theme} className="flex h-[58px] w-full overflow-hidden rounded-md border border-border bg-bg" aria-hidden>
      <div className="w-[26%] border-r border-side-border bg-side p-1.5">
        <div className="mb-1 h-1.5 w-3/4 rounded-sm bg-side-active" />
        <div className="h-1.5 w-1/2 rounded-sm bg-side-active opacity-60" />
      </div>
      <div className="flex flex-1 flex-col gap-1 p-1.5">
        <div className="h-2 w-1/2 rounded-sm bg-text" />
        <div className="flex flex-1 items-end justify-between rounded-sm border border-border bg-surface p-1">
          <div className="h-1.5 w-1/3 rounded-sm bg-muted opacity-50" />
          <div className="h-2.5 w-5 rounded-sm bg-accent" />
        </div>
      </div>
    </div>
  );
}

function AppearanceSection() {
  const prefs = usePrefs();
  const reducedBySystem = prefs.motion === "full" && effectiveMotion(prefs) === "reduced";
  return (
    <section id="appearance" className="scroll-mt-[calc(var(--pin-h,0px)+16px)]">
      <h2 className="h2 mb-1">Appearance and motion</h2>
      <p className="mb-3 text-[13px] text-muted">
        How the web app looks in this browser. Saved in this browser only and applied straight away; the agent itself is not affected.
      </p>
      <Card className="flex flex-col gap-5">
        <div className="flex flex-col gap-2">
          <span className="text-[13.5px] font-medium">Theme</span>
          <Segmented<Appearance>
            value={prefs.appearance}
            onChange={(appearance) => setPrefs({ appearance })}
            options={[
              { value: "light", label: "Light" },
              { value: "dark", label: "Dark" },
              { value: "system", label: "Match system" },
            ]}
          />
        </div>
        <div className="flex flex-col gap-2">
          <span className="text-[13.5px] font-medium">Dark style</span>
          <span className="-mt-1 text-[12.5px] text-muted">
            Used when the theme is Dark{prefs.appearance === "system" ? ", or when your system is in dark mode" : ""}. Picking one switches to Dark.
          </span>
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4" role="radiogroup" aria-label="Dark style">
            {DARK_STYLES.map((d) => {
              const on = prefs.dark === d.id;
              return (
                <button
                  key={d.id}
                  role="radio"
                  aria-checked={on}
                  onClick={() => setPrefs({ dark: d.id as DarkStyle, appearance: prefs.appearance === "light" ? "dark" : prefs.appearance })}
                  className={cn(
                    "flex flex-col gap-1.5 rounded-card border p-2 text-left transition-colors",
                    on ? "border-accent ring-2 ring-accent/30" : "border-border hover:border-border2",
                  )}
                >
                  <ThemeSwatch theme={d.id} />
                  <span className="flex items-center gap-1 text-[13px] font-medium">
                    {on && <CheckCircle2 size={13} className="text-accent" />} {d.name}
                  </span>
                  <span className="text-[11.5px] leading-snug text-muted">{d.note}</span>
                </button>
              );
            })}
          </div>
        </div>
        <div className="flex flex-col gap-2">
          <span className="text-[13.5px] font-medium">Motion</span>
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
            Full: rows fold away, numbers roll, themes cross-fade. Reduced: quick fades only. Off: no movement.
            {reducedBySystem && " Your system asks for reduced motion, so Reduced is used."}
          </span>
        </div>
      </Card>
    </section>
  );
}

// ------------------------------------------------------------------ models and keys

function Models({ d }: { d: SettingsData }) {
  const qc = useQueryClient();
  const refresh = () => qc.invalidateQueries({ queryKey: ["settings"] });
  return (
    <section id="models" className="scroll-mt-[calc(var(--pin-h,0px)+16px)]">
      <h2 className="h2 mb-1">Models and keys</h2>
      <p className="mb-3 text-[13px] text-muted">
        Which model does each job, and the API keys to reach them. Models are written <code>provider/model</code>. Keys are never shown again
        after saving: only their last 4 characters.
      </p>
      {d.problems.length > 0 && (
        <Card className="mb-3 border-transparent bg-warn-soft text-[13.5px] text-warn">
          {d.problems.map((p) => (
            <div key={p} className="flex gap-2">
              <CircleAlert size={15} className="mt-0.5 shrink-0" /> {p}
            </div>
          ))}
        </Card>
      )}
      <Card className="mb-3 flex flex-col gap-4">
        <datalist id="known-models">
          {d.known_models.map((m) => (
            <option key={m} value={m} />
          ))}
        </datalist>
        {d.models.map((m) => (
          <ModelRow key={m.key} m={m} onSaved={refresh} />
        ))}
      </Card>
      <Card className="divide-y divide-border p-0">
        {d.keys.map((k) => (
          <KeyRow key={k.key} k={k} onSaved={refresh} candidates={[...d.models.map((m) => m.effective), ...d.known_models]} />
        ))}
      </Card>
    </section>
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

function ModelRow({ m, onSaved }: { m: SettingsData["models"][number]; onSaved: () => void }) {
  const [v, setV] = useState(m.value || m.effective);
  const [busy, setBusy] = useState<"" | "save" | "test">("");
  const role = { JOBAGENT_LLM_JUDGE: "judge", JOBAGENT_LLM_FAST: "fast", JOBAGENT_LLM_TEACHER: "teacher" }[m.key];
  const isModel = Boolean(role);
  const dirty = v !== (m.value || m.effective);
  return (
    <div className="grid gap-2 sm:grid-cols-[200px_1fr] sm:items-center">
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
            if ((await act("/settings/env", { values: { [m.key]: v } }))?.ok) onSaved();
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
              if ((await act("/settings/env", { values: { [m.key]: null } }))?.ok) onSaved();
            }}
          >
            <RotateCcw size={13} /> Use .env
          </Button>
        )}
      </div>
    </div>
  );
}

function KeyRow({ k, onSaved, candidates }: { k: SettingsData["keys"][number]; onSaved: () => void; candidates: string[] }) {
  const [v, setV] = useState("");
  const [busy, setBusy] = useState<"" | "save" | "test">("");
  // test with a model of this provider you already use (or one from the price list)
  const model = k.provider ? candidates.find((c) => c.startsWith(`${k.provider}/`)) : undefined;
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
          placeholder={k.status ? "Paste a new value to replace it" : "Paste it here"}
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
            title={!model ? "Set a model from this provider first" : v ? `Test the key you typed with ${model} (not saved yet)` : `Test the saved key with ${model}`}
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
              if ((await act("/settings/env", { values: { [k.key]: null } }))?.ok) onSaved();
            }}
          />
        )}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ Job Agent Chrome

function Chrome() {
  const q = useQuery({ queryKey: ["browser-status"], queryFn: () => get<ChromeStatus>("/browser/status"), refetchInterval: 15000 });
  const [url, setUrl] = useState("https://www.linkedin.com/");
  const s = q.data;
  return (
    <section id="chrome" className="scroll-mt-[calc(var(--pin-h,0px)+16px)]">
      <h2 className="h2 mb-1">Job Agent Chrome</h2>
      <p className="mb-3 text-[13px] text-muted">
        The Chrome window with your LinkedIn sign-in, which the agent works in. Open LinkedIn pages in it to check or change something
        yourself; the agent waits while you do.
      </p>
      <Card className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2 text-[13.5px]">
          {s?.ok ? (
            <>
              <CheckCircle2 size={16} className="text-good" /> Reachable <span className="text-muted">· {s.browser}</span>
              <Pill>{s.tabs} tabs</Pill>
              <Pill tone="info">{s.linkedin_tabs} on LinkedIn</Pill>
            </>
          ) : (
            <>
              <CircleAlert size={16} className="text-bad" /> <span className="text-bad">{s?.error ?? "Checking…"}</span>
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
          <Input value={url} onChange={(e) => setUrl(e.target.value)} className="max-w-md flex-1" aria-label="LinkedIn address" />
          <Button size="sm" type="submit">
            <MonitorUp size={14} /> Open this page
          </Button>
          <span className="text-[12px] text-muted">linkedin.com pages only</span>
        </form>
      </Card>
    </section>
  );
}

// ------------------------------------------------------------------ app settings

function AppSettings({ d }: { d: SettingsData }) {
  const qc = useQueryClient();
  const initial = useMemo(() => Object.fromEntries(d.sections.flatMap((s) => s.fields.map((f) => [f.key, f.value]))), [d]);
  const [vals, setVals] = useState<Record<string, unknown>>(initial);
  const [saving, setSaving] = useState(false);
  useEffect(() => setVals(initial), [initial]);
  const norm = (v: unknown) => (Array.isArray(v) ? JSON.stringify([...v].sort()) : String(v ?? ""));
  const dirty = Object.keys(vals).filter((k) => norm(vals[k]) !== norm(initial[k]));
  const save = async (reset?: string[]) => {
    setSaving(true);
    const changes = Object.fromEntries(dirty.map((k) => [k, vals[k]]));
    const r = await act("/settings", { changes: reset ? {} : changes, reset: reset ?? [] });
    if (r?.ok) await qc.invalidateQueries({ queryKey: ["settings"] });
    setSaving(false);
  };
  return (
    <>
      {d.sections.map((s) => (
        <section key={s.id} id={s.id} className="scroll-mt-[calc(var(--pin-h,0px)+16px)]">
          <h2 className="h2 mb-1">{s.title}</h2>
          <p className="mb-3 text-[13px] text-muted">{s.about}</p>
          <Card className="divide-y divide-border p-0">
            {s.fields.map((f) => (
              <FieldRow
                key={f.key}
                f={f}
                value={vals[f.key]}
                edited={dirty.includes(f.key)}
                onChange={(v) => setVals((x) => ({ ...x, [f.key]: v }))}
                onReset={() => save([f.key])}
              />
            ))}
          </Card>
        </section>
      ))}
      <AnimatePresence>
        {dirty.length > 0 && (
          <motion.div
            initial={{ y: 40, opacity: 0 }}
            animate={{ y: 0, opacity: 1 }}
            exit={{ y: 40, opacity: 0 }}
            className="sticky bottom-4 z-10 flex flex-wrap items-center gap-3 rounded-card border border-border bg-surface px-4 py-3 shadow-lg"
          >
            <span className="text-[13.5px]">
              {dirty.length} unsaved change{dirty.length === 1 ? "" : "s"}
            </span>
            <Button variant="primary" busy={saving} onClick={() => save()}>
              Save changes
            </Button>
            <Button variant="ghost" onClick={() => setVals(initial)}>
              Discard
            </Button>
          </motion.div>
        )}
      </AnimatePresence>
    </>
  );
}

function FieldRow({
  f,
  value,
  edited,
  onChange,
  onReset,
}: {
  f: Field;
  value: unknown;
  edited: boolean;
  onChange: (v: unknown) => void;
  onReset: () => void;
}) {
  return (
    <div className={cn("grid gap-2 px-4 py-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,300px)] sm:items-center", edited && "bg-accent-soft/40")}>
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2 text-[13.5px] font-medium">
          {f.label}
          {f.changed && !edited && (
            <button type="button" onClick={onReset} className="inline-flex items-center gap-1 text-[12px] font-normal text-muted hover:text-text">
              <Pill tone="info">changed here</Pill> <RotateCcw size={11} /> reset
            </button>
          )}
        </div>
        {f.help && <div className="text-[12.5px] text-muted">{f.help}</div>}
      </div>
      <div className="flex items-center gap-2 sm:justify-end">
        <Control f={f} value={value} onChange={onChange} />
        {f.unit && <span className="text-[12.5px] text-muted">{f.unit}</span>}
      </div>
    </div>
  );
}

function Control({ f, value, onChange }: { f: Field; value: unknown; onChange: (v: unknown) => void }) {
  if (f.kind === "bool") return <Switch on={Boolean(value)} onChange={onChange} label={f.label} />;
  if (f.kind === "select")
    return (
      <Select value={String(value ?? "")} onChange={(e) => onChange(e.target.value)} className="w-full sm:w-auto">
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
            <input type="checkbox" checked={list.includes(v)} onChange={(e) => onChange(e.target.checked ? [...list, v] : list.filter((x) => x !== v))} />
            {l}
          </label>
        ))}
      </div>
    );
  }
  const numeric = f.kind === "int" || f.kind === "float";
  return (
    <Input
      type={f.kind === "time" ? "time" : numeric ? "number" : "text"}
      value={String(value ?? "")}
      min={f.min}
      max={f.max}
      step={f.kind === "int" ? 1 : (f.step ?? "any")}
      placeholder={f.placeholder ?? (f.kind === "hours" ? "08:00-21:00" : undefined)}
      onChange={(e) => onChange(e.target.value)}
      className={cn("text-right", numeric || f.kind === "time" ? "w-28" : "w-full sm:w-56")}
    />
  );
}
