/** For the tests of this feature: made-up data, and a stand-in for the engine. */
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { createMemoryRouter, RouterProvider, useParams, useSearchParams } from 'react-router';
import { afterEach, beforeAll, vi } from 'vitest';
import optionsFile from '../../../../../../fixtures/distill/start-options.json';
import type { Bridge } from '../../../shared/bridge';
import type { FeatureRoute } from '../../app/feature';
import { OpenPathsContext } from '../../app/open-paths';
import type { AnswersView, Estimate, Options, Plan, PromptSet, Run, Scoring } from './data';
import feature from './feature';

// The options are what the engine answers for its stand-ins.
export const options = optionsFile as unknown as Options;
export const PROJECT = '01900000-0000-7000-8000-000000000001';
export const LINE = '01900000-0000-7000-8000-000000000011';
export const RUN = '01900000-0000-7000-8000-0000000000d1';
export const BASE = '/api/v1/distill';
export const NEW = `/distill/new?project=${PROJECT}&line=${LINE}`;
export const lines = [{ id: LINE, name: 'Sample: Claims triage' }];

export const prompts: PromptSet = {
  id: '01900000-0000-7000-8000-0000000d5e70',
  name: 'Sample questions',
  source: 'file',
  count: 400,
  found: 415,
  left_out: [
    { reason: 'repeated', count: 12 },
    { reason: 'in_test_data', count: 3 },
  ],
  problems: [],
  categories: [],
  created_at: '2026-12-25T09:00:00Z',
};
export const withPrompts: Options = { ...options, prompt_sets: [prompts] };

/** Call this once in each file with tests. */
export function prepare() {
  // jsdom has no dialogs, and does not measure anything.
  beforeAll(() => {
    globalThis.ResizeObserver ??= class {
      observe() {}
      unobserve() {}
      disconnect() {}
    };
    HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
      this.open = true;
    };
    HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
      this.open = false;
    };
  });

  afterEach(() => {
    cleanup();
    window.nx = undefined;
  });
}

export type Answer = [status: number, body: unknown];
export type Answers = Record<string, (body: unknown, query: URLSearchParams) => Answer>;

/** Play the engine: answer each request with what `answers` returns for its method and path. */
export function playEngine(answers: Answers) {
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    const [place = '', query] = path.replace(BASE, '').split('?');
    const known: Answers = {
      'GET /lines': () => [200, lines],
      'GET /options': () => [200, withPrompts],
      ...answers,
    };
    const answer = known[`${method} ${place}`];
    const [status, result] = answer?.(
      body ? JSON.parse(body) : null,
      new URLSearchParams(query),
    ) ?? [404, {}];
    const text = typeof result === 'string';
    return {
      status,
      contentType: text ? 'text/plain' : 'application/json',
      body: text ? result : JSON.stringify(result),
    };
  });
  window.nx = { request } as unknown as NonNullable<typeof window.nx>;
  return request;
}

export function Screen({ route }: { route: FeatureRoute }) {
  const params = useParams() as Record<string, string>;
  const [query] = useSearchParams();
  return <route.screen params={params} query={query} />;
}

export function open(path: string, others: readonly string[] = []) {
  const router = createMemoryRouter(
    [
      ...feature.routes.map((route) => ({ path: route.path, element: <Screen route={route} /> })),
      ...others.map((other) => ({ path: other, element: <p>Another module</p> })),
    ],
    { initialEntries: [path] },
  );
  render(
    <OpenPathsContext value={new Set(others)}>
      <RouterProvider router={router} />
    </OpenPathsContext>,
  );
  return router;
}

export const cost = (low: number | null, high: number | null) => ({
  low_micros: low === null ? null : String(low),
  high_micros: high === null ? null : String(high),
  currency: high === null ? null : 'USD',
  basis: 'Sample data',
});

export const estimate: Estimate = {
  test: { cases: 200, cost: cost(260_000, 2_050_000), by_the_hour: false },
  teacher: {
    prompts: 400,
    answers: 400,
    input_tokens: '6800',
    low_output_tokens: '51200',
    high_output_tokens: '409600',
    cost: cost(520_000, 4_100_000),
    by_the_hour: false,
  },
  training: {
    rows: 400,
    fit: 'fits',
    headline: 'Sample estimate.',
    memory_bytes: '9000000000',
    memory_limit_bytes: '22000000000',
    low_seconds: 1800,
    high_seconds: 3600,
    time_basis: 'Sample data',
    cost: cost(1_000_000, 2_000_000),
  },
  ordinary: null,
  total: cost(1_780_000, 8_150_000),
  budget: {
    amount_micros: '25000000',
    currency: 'USD',
    covers_all: true,
    covers_prompts: 400,
    needed: null,
  },
};

export const model = (id: string) => {
  const found = options.teachers.find((it) => it.id === id);
  if (!found) throw new Error(id);
  return found;
};

export function plan(values: Partial<Plan> = {}): Plan {
  return {
    can_start: true,
    problems: [],
    warnings: [],
    run_file: 'schema: nx.run/v1\n',
    digest: 'sha256:one',
    can_override: false,
    can_accept_part: false,
    can_write_answers: false,
    teacher: model('sample-open-teacher'),
    teachers: [],
    student: model('sample-open-student'),
    alternatives: [],
    prompt_set_id: prompts.id,
    test_set_id: '01900000-0000-7000-8000-000000000301',
    test_set_name: 'Sample: Claims triage cases',
    target_name: 'Sample: this computer',
    experts: null,
    ordinary: null,
    why_no_ordinary: 'Neither the prompts nor the expert rows come from a dataset with answers.',
    estimate,
    sample: true,
    ...values,
  };
}

export function run(values: Partial<Run> = {}): Run {
  return {
    id: RUN,
    project_id: PROJECT,
    line_id: LINE,
    name: 'Sample distillation',
    teacher_id: 'sample-open-teacher',
    teacher_name: 'Sample Open Teacher 30B',
    teachers: [
      {
        id: 'sample-open-teacher',
        name: 'Sample Open Teacher 30B',
        categories: [],
        for_the_rest: true,
        prompts: 400,
        left_out: null,
      },
    ],
    student_id: 'sample-open-student',
    student_name: 'Sample Open Student 4B',
    prompts: 400,
    method: 'written_answers',
    repairs_run_id: null,
    state: 'running',
    step: 'answers',
    code: null,
    reason: null,
    next_step: null,
    dataset_version_id: null,
    training_run_id: null,
    version_id: null,
    headline: null,
    estimate,
    created_at: '2026-12-25T09:00:00Z',
    started_at: '2026-12-25T09:00:01Z',
    ended_at: null,
    sample: true,
    ...values,
  };
}

/** 400 answers, of which 300 are kept. */
export function answers(values: Partial<AnswersView> = {}): AnswersView {
  return {
    total: 400,
    there: 400,
    kept: 300,
    rejected: [
      { why: 'expert_answered', count: 10 },
      { why: 'refused', count: 60 },
      { why: 'not_supported', count: 30 },
    ],
    with_reasoning: 0,
    prompts_without_answer: 0,
    input_tokens: '6800',
    output_tokens: '51200',
    cost_micros: '520000',
    currency: 'USD',
    lengths: null,
    experts: null,
    rows: null,
    support: {},
    left_to_check: 0,
    without_passage: 0,
    can_go_on: false,
    can_use_answers_so_far: false,
    ...values,
  };
}

/** 60 steps, of which 40 are done. The student comes closer to its teacher. */
export function scoring(values: Partial<Scoring> = {}): Scoring {
  return {
    training_run_id: '01900000-0000-7000-8000-0000000071a1',
    training_state: 'running',
    reason: null,
    next_step: null,
    step: 40,
    total_steps: 60,
    steps: [
      { step: 1, same: 0.55, repeats: 0 },
      { step: 40, same: 0.71, repeats: 0.02 },
    ],
    checks: [
      { step: 0, same: 0.54, repeats: 0 },
      { step: 20, same: 0.63, repeats: 0.01 },
      { step: 40, same: 0.7, repeats: 0.03 },
    ],
    result_step: null,
    stopped_in_loops: false,
    teachers: [],
    time: { teacher_seconds: 600, student_seconds: 1800, gpus: 1, is_final: false },
    sample: true,
    ...values,
  };
}

export const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
export const press = (name: string | RegExp) =>
  fireEvent.click(screen.getByRole('button', { name }));
