/** What the tests of this folder share. ALL DATA IS MADE UP. It is not part of the app. */
import type { NxBridge } from '../../../preload/contract';

export type Answer = (path: URL, body: unknown) => [status: number, body: unknown];

/** Plays the engine. `answers` has the method and the path without `/api/v1/traces`. */
export function play(answers: Record<string, Answer>) {
  const calls: { call: string; query: URLSearchParams; body: unknown }[] = [];
  const request: NxBridge['request'] = async ({ method, path, body }) => {
    const url = new URL(path, 'http://engine.invalid');
    const call = `${method} ${url.pathname.replace('/api/v1/traces', '')}`;
    let sent: unknown = null;
    try {
      sent = body ? JSON.parse(body) : null;
    } catch {
      sent = body;
    }
    calls.push({ call, query: url.searchParams, body: sent });
    const [status, answer] = answers[call]?.(url, sent) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(answer) };
  };
  window.nx = { request } as NxBridge;
  return calls;
}

export const PROJECT = '01900000-0000-7000-8000-0000000000aa';
export const AGENT = '01900000-0000-7000-8000-000000000001';

export const agent = (settings: object = {}, more: object = {}) => ({
  agent_id: AGENT,
  agent_name: 'Sample: Claims agent',
  project_id: PROJECT,
  settings: {
    is_on: false,
    needs_yes: true,
    reason: '',
    keep_days: 30,
    local_only: true,
    ...settings,
  },
  changed_by: null,
  changed_at: null,
  ...more,
});

export const agents = (...items: unknown[]) => ({ problem: null, agents: items });

const text = (value: string) => ({ kind: 'text', text: value, name: '', call_id: '' });

export const said = (role: string, ...parts: (string | object)[]) => ({
  role,
  parts: parts.map((part) => (typeof part === 'string' ? text(part) : { ...text(''), ...part })),
});

export const summary = (id: string, question: string, more: object = {}) => ({
  id,
  project_id: PROJECT,
  agent_id: AGENT,
  at: '2026-11-02T09:00:00Z',
  question,
  answer: 'SAMPLE: The claim form.',
  state: 'complete',
  origin: 'gateway',
  consent: 'request',
  keep_until: '2026-12-02T09:00:00Z',
  is_text_only: true,
  case_id: `case-of-${id}`,
  side: 'free',
  opinion: null,
  ...more,
});

const NONE = { free: 0, training: 0, testing: 0, kept_out: 0 };
export const counts = (more: object = {}) => ({ ...NONE, ...more });

export const overview = (more: object = {}) => ({
  here: NONE,
  used: NONE,
  gone: NONE,
  agents: [],
  not_compared: 0,
  ...more,
});

export const oneCase = (more: object = {}) => ({
  id: 'case-of-trace-1',
  side: 'free',
  side_at: null,
  side_by: null,
  used_at: null,
  used_by: null,
  copies: 0,
  can_change: true,
  ...more,
});

export const NO_CHOICES = { models: [], versions: [], lines: [], tasks: [] };

const ANY = {
  agent_id: null,
  model: null,
  version_id: null,
  line_id: null,
  task: null,
  since: null,
  until: null,
  states: [],
  origins: [],
  sides: [],
  opinions: [],
};
export const filter = (more: object = {}) => ({ ...ANY, ...more });

export const sample = (more: object = {}) => ({
  id: 'sample-1',
  filter: filter({ states: ['failed'] }),
  size: 4,
  count: 4,
  balance_by: 'agent',
  seed: 7,
  available: 90,
  copies: 3,
  parts: [
    { value: AGENT, name: 'Sample: Claims agent', available: 88, taken: 2 },
    { value: 'agent-2', name: 'Sample: Travel agent', available: 2, taken: 2 },
  ],
  explanation: '“Sample: Claims agent” has 98% of the free cases, and 50% of the sample.',
  made_by: 'Sample Person',
  made_at: '2026-11-03T09:00:00Z',
  ...more,
});

export const details = (more: object = {}) => ({
  ...summary('trace-1', 'SAMPLE: Which papers?'),
  messages: [said('system', 'SAMPLE: You help.'), said('user', 'SAMPLE: Which papers?')],
  full_answer: said('assistant', 'SAMPLE: The claim form.'),
  conversation: [],
  local_only: true,
  task: 'claims',
  line_id: null,
  version_id: null,
  model: 'sample-model',
  error_code: null,
  input_tokens: 40,
  output_tokens: 20,
  total_ms: 1500,
  redactions: { email: 2 },
  language_known: true,
  ...more,
});

export const importFile = (more: object = {}) => ({
  id: 'import-1',
  agent_id: AGENT,
  file_name: 'sample.jsonl',
  origin: 'langfuse',
  layout: 'Langfuse: observations',
  calls: 6,
  runs: 5,
  skipped: 0,
  first_at: '2026-11-02T09:00:00Z',
  last_at: '2026-11-02T09:18:00Z',
  paths: ['/input', '/output', '/user_id', '/metadata/consent', '/metadata/a~1b'],
  proposed: {
    unit: 'calls',
    paths: { input: '/input', output: '/output', consent: '/metadata/consent' },
    yes_value: 'true',
    everybody_agreed: '',
    keep_days: 30,
    local_only: true,
  },
  ...more,
});

export const trial = (more: object = {}) => ({
  total: 6,
  left_out: { no_consent: 1 },
  examples: [
    {
      at: '2026-11-02T09:00:00Z',
      messages: [said('user', 'SAMPLE: I am [PERSON].')],
      answer: said('assistant', 'SAMPLE: Hello.'),
      state: 'complete',
    },
  ],
  problem: null,
  ...more,
});

export const imported = (more: object = {}) => ({
  id: 'import-1',
  project_id: PROJECT,
  agent_id: AGENT,
  file_name: 'sample.jsonl',
  origin: 'langfuse',
  layout: 'Langfuse: observations',
  state: 'done',
  problem: null,
  read: 6,
  stored: 4,
  known: 1,
  left_out: { no_consent: 1 },
  everybody_agreed: '',
  made_by: 'Sample Person',
  made_at: '2026-11-03T09:00:00Z',
  done_at: '2026-11-03T09:00:02Z',
  job_id: 'job-1',
  ...more,
});

export const better = (more: object = {}) => ({
  id: 'better-1',
  trace_id: 'trace-1',
  text: 'SAMPLE: The claim form and the bill.',
  writer: 'person',
  written_by: 'Sample Person',
  made_at: '2026-11-04T09:00:00Z',
  scores: null,
  is_worse: false,
  state: 'waiting',
  decided_by: null,
  decided_at: null,
  reason: null,
  dataset_version_id: null,
  dataset_name: null,
  ...more,
});

export const opinions = (more: object = {}) => ({
  opinion: null,
  decided_by: null,
  decided_at: null,
  feedback: [],
  grade: null,
  better_answers: [],
  ...more,
});

export const review = (more: object = {}) => ({
  traces: 0,
  senders: [],
  ready: 0,
  left_in_datasets: [],
  ...more,
});

export const rewrite = (more: object = {}) => ({
  id: 'run-1',
  project_id: PROJECT,
  teacher_id: 'teacher-1',
  judge_id: 'judge-1',
  wishes: 'SAMPLE: Name the bill.',
  state: 'done',
  problem: null,
  next_step: null,
  done: 4,
  total: 4,
  outcomes: { written: 3, worse: 1, for_testing: 1 },
  cost_micros: 120_000,
  currency: 'USD',
  job_id: 'job-1',
  made_by: 'Sample Person',
  made_at: '2026-11-04T09:00:00Z',
  done_at: '2026-11-04T09:01:00Z',
  ...more,
});

export const MODELS = {
  items: [
    { id: 'teacher-1', name: 'Sample teacher', sample_data: true },
    { id: 'judge-1', name: 'Sample judge', sample_data: true },
  ],
  next_cursor: null,
};

export const licence = (more: object = {}) => ({
  allowed: true,
  reason: 'SAMPLE: These terms allow it.',
  note: 'This is not legal advice.',
  warnings: [],
  next_step: '',
  terms_name: 'Sample terms',
  terms_version: '1',
  ...more,
});
