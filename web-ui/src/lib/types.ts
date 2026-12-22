// Shapes the API returns (mirrors src/jobagent/web/api.py; dates are ISO strings in UTC unless noted).
export interface RunJob {
  queued: number;
  kind: string;
  label: string;
  running: boolean;
  started_at: string;
  returncode: number | null;
  log: string;
  tail: string;
}

export interface Session {
  user_id: string;
  csrf: string;
  status_names: Record<string, string>;
  status_class: Record<string, string>;
  cap: number;
}

export interface SetupItem {
  key: string;
  text: string;
  to: string;
  fix: string;
}

export interface Nav {
  setup?: { profile: SetupItem[]; settings: SetupItem[] };
  review: number;
  questions: number;
  matches: number;
  stopped: boolean;
  running: boolean;
  job: RunJob | null;
}

export interface Attempt {
  job_id: string;
  title: string;
  company: string;
  mode: string;
  status: string;
  reason: string;
  at: string;
  submitted_at: string | null;
  url: string;
  found_at: string | null;
}

export interface DayStats {
  day: string;
  [k: string]: number | string;
}

/** Good jobs waiting to be prepared on later days (the agent keeps it at `target`; 0 = off). */
export interface Stock {
  waiting: number;
  days: number;
  target: number;
}

export interface Today {
  t: {
    day: string;
    sent: number;
    cap: number;
    to_review: number;
    approved: number;
    questions: number;
    stock: Stock;
    auto_approve_above: number;
    spend: number;
    budget: number;
    jobs: Record<string, number>;
    attempts: Attempt[];
    last_run: null | {
      status: string;
      started_at: string;
      cost_usd: number;
      /** After a blocked run: when LinkedIn first worked again. */
      worked_again_at: string | null;
      stats: {
        browser?: string;
        message?: string;
        steps?: { name: string; status: string; detail: string }[];
      };
    };
    next_run: string;
    daily: { at: string; weekdays_only: boolean };
    stopped: boolean;
  };
  week: DayStats[];
  job: RunJob | null;
}

export interface Match {
  job_id: string;
  title: string | null;
  company: string | null;
  location: string | null;
  workplace_type: string | null;
  url: string | null;
  salary_text: string | null;
  description: string | null;
  score: number | null;
  decision: string | null;
  why: string;
  strengths: string[];
  gaps: [string, boolean][];
  adjustments: string[];
  label: { decision: string; note?: string; at?: string } | null;
  suspicious: string[];
  posted_day: string | null;
  found_at: string | null;
}

export interface Matches {
  rows: Match[];
  status: string;
  sort: string;
  sorts: Record<string, string>;
  counts: Record<string, number>;
  likely: number;
  floor: { floor: number | null; why: string };
  queue: {
    waiting: number;
    target: number;
    sent: number;
    cap: number;
    slots: number;
    stock: Stock;
  };
  now_n: number;
  auto: { minutes: number; hours: string };
  learned: {
    labels: number;
    new: number;
    at?: string;
    activated?: boolean;
    baseline?: number;
    candidate?: number | null;
  };
  learn_after: number;
}

export interface ReviewRow {
  id: string;
  job_id: string;
  status: string;
  created_at: string;
  expires_at: string | null;
  title: string | null;
  company: string | null;
  answers: number;
  to_check: number;
  safe: boolean;
  tailored: boolean;
  score: number | null;
  found_at: string | null;
}

export interface Answer {
  question?: string;
  type: string;
  value: string;
  source: string;
  confidence?: number | null;
  options?: string[];
  step?: string;
}

export interface ReviewDetail {
  r: {
    id: string;
    job_id: string;
    status: string;
    created_at: string;
    expires_at: string | null;
    note?: string | null;
  };
  p: {
    job: { title?: string; company?: string; url?: string; job_id?: string };
    answers: Answer[];
    flags: boolean[];
    changes?: string[];
    needs_review?: string[];
    resume?: string | null;
    tailored?: boolean;
  };
  m: Match | null;
  expiry_days: number;
  screenshot: string | null;
}

export interface Question {
  id: string;
  question: string;
  type: string;
  options: string[];
  best_guess: string | null;
  guess_note: string | null;
  created_at: string;
  jobs: {
    job_id: string;
    title: string | null;
    company: string | null;
    url: string | null;
    found_at: string | null;
    score: number | null;
    location: string | null;
    workplace_type: string | null;
    posted_at: string | null;
    other_questions: number;
  }[];
  best_score: number | null;
}

export interface WaitingJob {
  job_id: string;
  title: string | null;
  company: string | null;
  location: string | null;
  workplace_type: string | null;
  url: string | null;
  posted_at: string | null;
  created_at: string | null;
  salary_text: string | null;
  score: number | null;
  decision: string | null;
  why: string;
  strengths: string[];
  gaps: [string, boolean][];
  questions: { id: string; question: string }[];
}

export interface Questions {
  rows: Question[];
  jobs: WaitingJob[];
  ready: { job_id: string; title: string; company: string }[];
  unsuggested: number;
}

export interface AppRow {
  id: string;
  job_id: string;
  title: string | null;
  company: string | null;
  mode: string;
  status: string;
  now: string;
  reason: string;
  started_at: string;
  submitted_at: string | null;
  found_at: string | null;
}

export interface Step {
  seq: number;
  node: string;
  page: number | null;
  outcome: string;
  ms_total: number;
  ms_pacing: number;
  model_calls: number;
  cost_usd: number;
  fields: number;
  asked: number;
  filled: number;
  form_errors: number;
}

export interface AppDetail {
  a: AppRow & { url?: string; resume_path?: string; answers: Answer[] };
  steps: Step[];
  trip: null | {
    steps: number;
    pages: number;
    ms_total: number;
    ms_pacing: number;
    model_calls: number;
    cost_usd: number;
    filled: number;
    from_memory: number;
    from_model: number;
    asked: number;
    retries: number;
    wasted: number;
  };
  screenshot: string | null;
}

export interface Run {
  id: string;
  kind: string;
  status: string;
  started_at: string;
  ended_at: string | null;
  cost_usd: number;
  summary: string;
}

export interface Reports {
  days: string[];
  day: string;
  body: string | null;
  benches: { name: string; when: string; verdict: string }[];
  gate: null | {
    verdict: string;
    checked_at: string;
    changed: string[];
    report?: string;
    failed: string[];
    blocks_submits: boolean;
  };
  stats: DayStats[];
  cols: [string, string][];
  totals: Record<string, number>;
  span: number;
  targets: {
    target: string;
    found: number;
    skipped: number;
    needs_call: number;
    in_review: number;
    submitted: number;
  }[];
}

export interface TargetPlace {
  name: string;
  geo_id?: string;
  workplace_types: string[] | null; // null = any
}

export interface Target {
  name: string;
  enabled: boolean;
  site: string;
  titles: string[];
  locations: TargetPlace[];
  posted_within_days: number | null;
  linkedin: { easy_apply_only: boolean; experience: string[] };
  skip: { words: string[]; min_salary: number | null };
  resume: string | null;
}

export interface JobSite {
  id: string;
  label: string;
  ready: boolean;
  note?: string;
}

export interface Profile {
  profile: null | {
    name: string;
    headline?: string;
    reviewed_at?: string | null;
    source_info: Record<string, { file?: string; imported_at?: string }>;
    contact: {
      location?: string;
      email?: string;
      phone?: string;
      work_status?: string;
    };
    skills: string[];
    summary: string[];
    experience: {
      title: string;
      company: string;
      start?: string;
      end?: string;
      bullets?: string[];
    }[];
    education: { degree?: string; school: string; end?: string }[];
    certifications: string[];
    languages: string[];
  };
  search: {
    targets: Target[];
    never_apply_to: string[];
    sites: JobSite[];
    experience_levels: string[];
  };
  error: string | null;
  resumes: {
    name: string;
    path: string;
    url: string;
    kind: string;
    size_kb: number;
    modified: string;
  }[];
  uploaded: string[];
  extras: string;
  workplaces: string[];
  current: { kind: string; started_at: string } | null;
}

export interface SavedAnswer {
  id: string;
  question: string;
  answer: string;
  key: string | null;
  category: string | null;
  field_type: string | null;
  options: string[];
  approved: boolean;
  job_only: boolean;
  company: string | null;
  job_id: string | null;
  job_title: string | null;
  created_at: string;
  use_count: number;
  last_used_at: string | null;
}
