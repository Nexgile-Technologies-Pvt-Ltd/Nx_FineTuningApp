import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider, useParams, useSearchParams } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import GPU from '../../../../../../fixtures/charts/run-gpu.json';
import choicesFile from '../../../../../../fixtures/training/launch-choices.json';
import optionsFile from '../../../../../../fixtures/training/launch-options.json';
import type { Bridge } from '../../../shared/bridge';
import type { FeatureRoute } from '../../app/feature';
import { OpenPathsContext } from '../../app/open-paths';
import { problemsOf, startValues, toChoices } from './choices';
import {
  type CandidatePlan,
  type CandidateResult,
  type Choices,
  type Event,
  type ForkOptions,
  type LaunchDetail,
  type Options,
  type Plan,
  type Recommendation,
  type Run,
  type Settings,
  stagesOf,
} from './data';
import feature from './feature';

// Made-up data. The options are what the engine answers for its stand-ins.
const options = optionsFile as unknown as Options;
const sft = options.recommendation.stages[0] as Settings;
const PROJECT = '01900000-0000-7000-8000-000000000001';
const LINE = '01900000-0000-7000-8000-000000000011';
const LAUNCH = '01900000-0000-7000-8000-0000000000e1';
const BASE = '/api/v1/training';
const lines = [
  { id: LINE, name: 'Sample: Claims triage' },
  { id: '01900000-0000-7000-8000-000000000012', name: 'Sample: Fraud' },
];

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
  vi.useRealTimers();
  window.nx = undefined;
});

type Answer = [status: number, body: unknown];

type Answers = Record<string, (body: unknown, query: URLSearchParams) => Answer>;

/** Play the engine: answer each request with what `answers` returns for its method and path. */
function playEngine(answers: Answers) {
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    const [place = '', query] = path.replace(BASE, '').split('?');
    const known: Answers = {
      'GET /lines': () => [200, lines],
      'GET /searches': () => [200, []],
      'POST /recommendation': () => [200, options.recommendation],
      'GET /tool-sets': () => [200, { items: [] }],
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

function Screen({ route }: { route: FeatureRoute }) {
  const params = useParams() as Record<string, string>;
  const [query] = useSearchParams();
  return <route.screen params={params} query={query} />;
}

function open(path: string, others: readonly string[] = []) {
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

const sizes = (
  options.models.find((model) => model.id === 'sample-open-student') ?? { weights: [] }
).weights;

function candidate(values: Partial<CandidatePlan> = {}): CandidatePlan {
  return {
    model_id: 'sample-open-student',
    model_name: 'Sample Open Student 4B',
    order: 1,
    can_start: true,
    can_override: false,
    problems: [],
    warnings: [],
    unusual: [],
    run_file: 'schema: nx.run/v1\n',
    digest: 'sha256:one',
    weights: sizes,
    weights_bits: 16,
    headline: 'Sample estimate.',
    memory: [
      { name: 'weights', label: 'Model weights', bytes: '8000000000', formula: '4B x 2 bytes' },
    ],
    memory_bytes: '9000000000',
    memory_limit_bytes: '22000000000',
    suggestion: null,
    low_seconds: 1800,
    high_seconds: 3600,
    time_basis: 'Sample data',
    cost_low_micros: '1000000',
    cost_high_micros: '2000000',
    currency: 'USD',
    cost_basis: 'Sample data',
    must_download: false,
    download_bytes: null,
    download_seconds: null,
    ...values,
  };
}

function plan(values: Partial<Plan> = {}): Plan {
  return {
    candidates: [
      candidate(),
      candidate({
        model_id: 'sample-other-student',
        model_name: 'Sample Other Student 3B',
        order: 2,
        digest: 'sha256:two',
      }),
    ],
    can_start: true,
    blocked: null,
    target_name: 'Sample: this computer',
    at_the_same_time: 1,
    low_seconds: 3600,
    high_seconds: 7200,
    budget: null,
    train_rows: 100,
    validation_rows: 10,
    warnings: [],
    sample: true,
    ...values,
  };
}

function run(values: Partial<Run> = {}): Run {
  return {
    id: '01900000-0000-7000-8000-0000000000f1',
    launch_id: LAUNCH,
    search_id: null,
    project_id: PROJECT,
    line_id: LINE,
    name: 'Sample launch: Sample Open Student 4B',
    model_id: 'sample-open-student',
    model_name: 'Sample Open Student 4B',
    method_name: 'LoRA',
    weights_bits: 16,
    dataset_version_ids: ['01900000-0000-7000-8000-000000000101'],
    dataset_names: ['Sample: Claims questions, version 1'],
    state: 'running',
    code: null,
    reason: null,
    next_step: null,
    parent_run_id: null,
    parent_step: null,
    changes: {},
    repeats_run_id: null,
    has_adapter: false,
    start_from_run_id: null,
    has_result: false,
    loading: null,
    server_step: null,
    connected: true,
    expected_start: null,
    interruptions: 0,
    estimate: null,
    price_per_hour_micros: null,
    price_currency: null,
    estimate_id: null,
    verdict_id: null,
    version_id: null,
    custom: false,
    script_name: null,
    created_at: '2026-12-25T09:00:00Z',
    started_at: '2026-12-25T09:00:01Z',
    ended_at: null,
    sample: true,
    ...values,
  };
}

function result(values: Partial<CandidateResult> = {}): CandidateResult {
  return {
    run_id: run().id,
    phase: 'training',
    steps: 30,
    total_steps: 60,
    train_loss: 0.75,
    validation_loss: 0.8,
    best_step: 24,
    margin: null,
    train_rows: 100,
    cut_rows: 3,
    dropped_rows: 0,
    tokens: 1000,
    gpus: [{ index: 0, use_percent: 88, memory_used_bytes: 18_000_000_000 }],
    working_seconds: 60,
    time_left_seconds: 90,
    gpu_hours: null,
    warnings: 0,
    ...values,
  };
}

function launch(values: Partial<LaunchDetail> = {}): LaunchDetail {
  return {
    id: LAUNCH,
    project_id: PROJECT,
    line_id: LINE,
    name: 'Sample launch',
    created_at: '2026-12-25T09:00:00Z',
    left_out: [],
    runs: [run()],
    results: [result()],
    common_cause: null,
    ...values,
  };
}

const at = '2026-12-25T09:00:01Z';

function step(seq: number, number: number, values: object = {}): Event {
  return {
    type: 'step',
    seq,
    at,
    elapsed_s: number * 2,
    sample: true,
    stage: 0,
    step: number,
    total_steps: 4,
    epoch: 1,
    loss: 2 / number,
    learning_rate: 2e-4,
    not_finite: [],
    tokens: 100 * number,
    tokens_per_second: 50,
    gpus: [{ index: 0, use_percent: 88, memory_used_bytes: 18_000_000_000 }],
    time_left_s: 90,
    ...values,
  } as Event;
}

function check(seq: number, number: number, loss: number | null, best = false): Event {
  return {
    type: 'validation',
    seq,
    at,
    elapsed_s: number * 2,
    sample: true,
    stage: 0,
    step: number,
    loss,
    not_finite: [],
    best,
    checks_without_improvement: 0,
  } as Event;
}

const rows: Event = {
  type: 'rows',
  seq: 1,
  at,
  elapsed_s: 0,
  sample: true,
  stage: 0,
  train_rows: 100,
  validation_rows: 10,
  cut_rows: 3,
  dropped_rows: 1,
  dropped: [],
  longest_tokens: 900,
  total_tokens: 9000,
  answer_tokens: 4000,
  total_steps: 4,
};

const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

it('offers learning from a teacher beside tuning on answers when distillation is there', async () => {
  playEngine({ 'GET /options': () => [200, options] });
  open(`/training/new?project=${PROJECT}&line=${LINE}`, ['/distill/new']);
  const ways = await screen.findByRole('navigation', { name: 'What the model learns from' });
  const tune = within(ways).getByRole('link', { name: /Tune on my answers/ });
  expect(tune.getAttribute('aria-current')).toBe('page');
  expect(
    within(ways)
      .getByRole('link', { name: /Learn from a teacher/ })
      .getAttribute('href'),
  ).toBe(`/distill/new?project=${PROJECT}&line=${LINE}`);
});

it('offers no other way when distillation is switched off', async () => {
  playEngine({ 'GET /options': () => [200, options] });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  await screen.findByLabelText('Sample Tiny Student');
  expect(screen.queryByRole('navigation', { name: 'What the model learns from' })).toBeNull();
});

it('sends the choices of the screen, from which the engine makes the same file as for a program', async () => {
  const sent = vi.fn((_body: unknown): Answer => [200, plan()]);
  playEngine({ 'GET /options': () => [200, options], 'POST /plan': sent });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  fireEvent.click(await screen.findByLabelText('Sample Tiny Student')); // it was suggested
  type('Name', 'Sample launch');
  fireEvent.click(screen.getByLabelText('4 bits (QLoRA)'));
  type('Epochs', '2');
  type('Learning rate', '1e-4');
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  await screen.findByRole('heading', { name: 'Plan' });
  // engine/nx_engine/modules/training/tests/test_same_file.py goes on from this file.
  expect(sent.mock.calls[0]?.[0]).toEqual(choicesFile);
});

it('shows the estimate first, and starts what was confirmed', async () => {
  const started = vi.fn((_body: unknown): Answer => [201, launch()]);
  playEngine({
    'GET /options': () => [200, options],
    'POST /plan': () => [200, plan()],
    'POST /launches': started,
    [`GET /launches/${LAUNCH}`]: () => [200, launch()],
  });
  const router = open(`/training/new?project=${PROJECT}&line=${LINE}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Show the plan' }));
  const first = await screen.findByRole('region', { name: 'Sample Open Student 4B' });
  expect(within(first).getByText('8.4 GB of 20.5 GB')).toBeTruthy();
  expect(within(first).getByText('30 min to 1 h (Sample data)')).toBeTruthy();
  expect(within(first).getByText('$1.00 to $2.00 (Sample data)')).toBeTruthy();
  expect(screen.getByText('1 h to 2 h')).toBeTruthy();
  expect(screen.getByText(/one after the other/)).toBeTruthy();
  expect(started).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: 'Start 2 runs' }));
  await waitFor(() => expect(router.state.location.pathname).toBe(`/training/launches/${LAUNCH}`));
  expect(started.mock.calls[0]?.[0]).toMatchObject({ confirmed: ['sha256:one', 'sha256:two'] });
});

it('shows a download as part of the plan, and how far it is afterwards', async () => {
  playEngine({
    'GET /options': () => [200, options],
    'POST /plan': () => [
      200,
      plan({
        candidates: [
          candidate({ must_download: true, download_bytes: '8000000000', download_seconds: 720 }),
        ],
      }),
    ],
    [`GET /launches/${LAUNCH}`]: () => [
      200,
      launch({
        runs: [
          run({
            state: 'queued',
            code: 'downloading',
            reason: 'The base model is being downloaded.',
            loading: { done_bytes: '2000000000', total_bytes: '8000000000', seconds_left: 540 },
          }),
        ],
        results: [],
      }),
    ],
  });
  const router = open(`/training/new?project=${PROJECT}&line=${LINE}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Show the plan' }));
  expect(await screen.findByText('Starts as number 1, after its download')).toBeTruthy();
  expect(screen.getByText('8 GB, about 12 min')).toBeTruthy();
  await act(() => router.navigate(`/training/launches/${LAUNCH}`));
  expect(await screen.findByText('2 GB of 8 GB, 9 min left')).toBeTruthy();
  expect(screen.getByRole('progressbar', { name: 'Downloading the base model' })).toBeTruthy();
  expect(screen.queryByText(/number 0 in the queue/)).toBeNull();
});

it('says what the app does for a run on a GPU server, and when the line is down', async () => {
  const sent = run({
    state: 'queued',
    server_step: 'Sending the model and the data: 1.2 GB of 4 GB',
  });
  playEngine({
    [`GET /runs/${sent.id}`]: () => [200, sent],
    [`GET /runs/${sent.id}/events`]: () => [200, { state: 'queued', events: [], more: false }],
  });
  open(`/training/runs/${sent.id}`);
  expect(await screen.findByText('Sending the model and the data: 1.2 GB of 4 GB')).toBeTruthy();
  expect(screen.queryByText('The line to the GPU server is down')).toBeNull();
});

it('says that a run goes on while the line to its GPU server is down', async () => {
  const away = run({ connected: false, server_step: 'The server does not answer since 10:02.' });
  playEngine({
    [`GET /runs/${away.id}`]: () => [200, away],
    [`GET /runs/${away.id}/events`]: () => [200, { state: 'running', events: [], more: false }],
  });
  open(`/training/runs/${away.id}`);
  expect(await screen.findByText('The line to the GPU server is down')).toBeTruthy();
  expect(screen.getByText(/The run goes on there, and the app tries again/)).toBeTruthy();
  expect(screen.getByText(/The server does not answer since 10:02/)).toBeTruthy();
});

it('says why a run is paused before it began, and starts it anyway', async () => {
  const resumed = vi.fn((): Answer => [200, run({ state: 'queued' })]);
  const waiting = run({
    state: 'paused',
    started_at: null,
    reason: 'Another program uses the GPU: python (dana).',
    next_step: 'Wait until it ends, or resume to start anyway.',
  });
  playEngine({
    [`GET /runs/${waiting.id}`]: () => [200, waiting],
    [`GET /runs/${waiting.id}/events`]: () => [200, { state: 'paused', events: [], more: false }],
    [`POST /runs/${waiting.id}/resume`]: resumed,
  });
  open(`/training/runs/${waiting.id}`);
  expect(await screen.findByText('Another program uses the GPU: python (dana).')).toBeTruthy();
  expect(screen.getByText('Wait until it ends, or resume to start anyway.')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Fork run' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Resume run' }));
  await waitFor(() => expect(resumed).toHaveBeenCalled());
});

it('opens the version of a run that ended, and tries it in the test chat', async () => {
  const done = run({ state: 'succeeded', has_result: true, version_id: 'v7' });
  playEngine({
    [`GET /runs/${done.id}`]: () => [200, done],
    [`GET /runs/${done.id}/events`]: () => [200, { state: 'succeeded', events: [], more: false }],
  });
  const router = open(`/training/runs/${done.id}`, ['/registry/versions/:id', '/serving/chat']);
  fireEvent.click(await screen.findByRole('button', { name: 'Try it in the test chat' }));
  await waitFor(() => expect(router.state.location.pathname).toBe('/serving/chat'));
  expect(router.state.location.search).toBe('?version=v7');
  await act(() => router.navigate(`/training/runs/${done.id}`));
  fireEvent.click(await screen.findByRole('button', { name: 'Open the version' }));
  await waitFor(() => expect(router.state.location.pathname).toBe('/registry/versions/v7'));
});

it('offers the charts of a run for the evidence pack once it is a version', async () => {
  const attach = async (versionId: string | null) => {
    const done = run({ state: 'succeeded', has_result: true, version_id: versionId });
    playEngine({
      [`GET /runs/${done.id}`]: () => [200, done],
      [`GET /runs/${done.id}/events`]: () => [
        200,
        { state: 'succeeded', events: GPU.events, more: false },
      ],
    });
    open(`/training/runs/${done.id}`, ['/registry/versions/:id', '/serving/chat']);
    const loss = await waitFor(() => {
      const found = document.querySelector<HTMLElement>('[data-chart="training-loss"]');
      if (!found) throw new Error('no loss chart yet');
      return found;
    });
    fireEvent.click(within(loss).getByRole('button', { name: 'Export' }));
    const item = await screen.findByRole('menuitem', { name: /Attach to evidence pack/ });
    const words = item.closest('[role="menu"]')?.textContent;
    cleanup();
    return words;
  };
  const blocked = 'Open this chart from a model version to attach it.';
  expect(await attach('v7')).not.toContain(blocked);
  expect(await attach(null)).toContain(blocked);
});

it('says why a run waits in the cluster, when it may begin, and how often it gave way', async () => {
  const waiting = run({
    state: 'queued',
    started_at: null,
    reason: 'It is the next one of Claims. Claims uses 2 of its 2 GPUs.',
    next_step: 'Wait, or ask an admin for a larger share.',
    expected_start: '2026-12-25T11:30:00Z',
    interruptions: 2,
  });
  playEngine({
    [`GET /runs/${waiting.id}`]: () => [200, waiting],
    [`GET /runs/${waiting.id}/events`]: () => [200, { state: 'queued', events: [], more: false }],
  });
  open(`/training/runs/${waiting.id}`);
  expect(await screen.findByText(waiting.reason as string)).toBeTruthy();
  expect(screen.getByText(waiting.next_step as string)).toBeTruthy();
  expect(screen.getByText(/^It may begin at /).textContent).toContain('2026');
  expect(screen.getByText(/took its GPU 2 times/)).toBeTruthy();
});

function reward(seq: number, number: number, values: object = {}): Event {
  return {
    type: 'reward',
    seq,
    at,
    elapsed_s: number * 2,
    sample: true,
    stage: 0,
    step: number,
    reward: number / 8,
    reward_spread: 0.3,
    answer_tokens: 40 + number,
    longest_answer: 90,
    cut: 0,
    repeats: 0,
    undecided: 0,
    ...values,
  } as Event;
}

function graderCheck(seq: number, number: number, score: number, falls = 0): Event {
  return {
    type: 'grader_check',
    seq,
    at,
    elapsed_s: number * 2,
    sample: true,
    stage: 0,
    step: number,
    test_score: score,
    reward: number / 8,
    falls,
  } as Event;
}

it('shows what the graders said, the test score and the answers of reinforcement tuning', async () => {
  const going = run({ state: 'running', method_name: 'LoRA + GRPO' });
  const events = [
    rows,
    step(2, 1),
    reward(3, 1),
    graderCheck(4, 1, 0.5),
    step(5, 2),
    reward(6, 2, { cut: 0.25 }),
    graderCheck(7, 2, 0.25, 1),
  ];
  const samples = [
    {
      stage: 0,
      step: 2,
      question: 'Sample form 1: which colour?',
      answer: 'The colour is red.',
      reference: 'The colour is red.',
      passed: true,
      reason: 'The same text.',
      tokens: 6,
      cut: false,
      repeats: false,
    },
    {
      stage: 0,
      step: 2,
      question: 'Sample form 2: which colour?',
      answer: 'The colour is',
      reference: 'The colour is blue.',
      passed: null,
      reason: '',
      tokens: 16,
      cut: true,
      repeats: false,
    },
  ];
  playEngine({
    [`GET /runs/${going.id}`]: () => [200, going],
    [`GET /runs/${going.id}/events`]: () => [200, { state: 'running', events, more: false }],
    [`GET /runs/${going.id}/samples`]: () => [200, samples],
  });
  open(`/training/runs/${going.id}`);
  const rewards = await waitFor(() => {
    const found = document.querySelector<HTMLElement>('[data-chart="reinforcement-reward"]');
    if (!found) throw new Error('no reward chart yet');
    return found;
  });
  expect(document.querySelector('[data-chart="training-loss"]')).toBeNull();
  expect(rewards.textContent).toContain('The reward rose while the test score fell, 1 check');
  expect(rewards.textContent).toContain('step 1 has the best test score');
  const lengths = document.querySelector<HTMLElement>('[data-chart="reinforcement-length"]');
  expect(lengths?.textContent).toContain('25% of the answers of step 2 reached the longest answer');
  const table = await screen.findByRole('grid', { name: 'Answers of the model, newest first' });
  expect(within(table).getByText('Passed')).toBeTruthy();
  expect(within(table).getByText('Cut, no reward')).toBeTruthy();
  expect(within(table).getByText('The colour is blue.')).toBeTruthy();
});

it('offers no test chat before the registry has made a version', async () => {
  const done = run({ state: 'failed', has_result: true, reason: 'No.' });
  playEngine({
    [`GET /runs/${done.id}`]: () => [200, done],
    [`GET /runs/${done.id}/events`]: () => [200, { state: 'failed', events: [], more: false }],
  });
  open(`/training/runs/${done.id}`, ['/registry/versions/:id', '/serving/chat']);
  expect(
    await screen.findByRole('button', { name: 'Keep this checkpoint as a version' }),
  ).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Try it in the test chat' })).toBeNull();
});

it('keeps the checkpoint of a failed run as a version, with a reason', async () => {
  const kept = vi.fn((_body: unknown): Answer => [200, { id: 'v1' }]);
  const failed = run({ state: 'failed', reason: 'The disk is full.', has_result: true });
  playEngine({
    [`GET /runs/${failed.id}`]: () => [200, failed],
    [`GET /runs/${failed.id}/events`]: () => [200, { state: 'failed', events: [], more: false }],
    [`POST /api/v1/registry/runs/${failed.id}/version`]: kept,
  });
  const router = open(`/training/runs/${failed.id}`, ['/registry/versions/:id']);
  fireEvent.click(await screen.findByRole('button', { name: 'Keep this checkpoint as a version' }));
  const make = screen.getByRole('button', { name: 'Make a version' });
  fireEvent.click(make);
  expect(screen.getByText('Write a reason.')).toBeTruthy();
  type('Reason', 'It was nearly finished.');
  fireEvent.click(make);
  await waitFor(() => expect(router.state.location.pathname).toBe('/registry/versions/v1'));
  expect(kept.mock.calls[0]?.[0]).toEqual({ reason: 'It was nearly finished.' });
});

it('offers no version when this app has no registry, and no resume when a run never began', async () => {
  const failed = run({ state: 'failed', reason: 'No.', has_result: true, started_at: null });
  playEngine({
    [`GET /runs/${failed.id}`]: () => [200, failed],
    [`GET /runs/${failed.id}/events`]: () => [200, { state: 'failed', events: [], more: false }],
  });
  open(`/training/runs/${failed.id}`);
  expect(await screen.findByRole('button', { name: 'Repeat run' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: /as a version/ })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Resume run' })).toBeNull();
});

/** The recommendation of the options, with some values of its own. */
function advice(
  values: Record<string, string | number>,
  more: Partial<Recommendation> = {},
): Recommendation {
  const { recommendation } = options;
  return {
    ...recommendation,
    settings: recommendation.settings.map((it) =>
      it.field in values ? { ...it, value: values[it.field] ?? '', why: 'A sample reason.' } : it,
    ),
    ...more,
  };
}

const openSettings = () => {
  for (const part of document.querySelectorAll('details')) part.open = true;
};

const field = (label: string) => screen.getByLabelText<HTMLInputElement>(label);

it('says for each setting what it does, why this value, and where it comes from', async () => {
  playEngine({ 'GET /options': () => [200, options] });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  const fits = await screen.findByRole('region', { name: 'What fits this data' });
  expect(within(fits).getByText(/conversations with an answer/)).toBeTruthy();
  expect(screen.getByText('How often the model sees each row.')).toBeTruthy();
  const guide = screen.getAllByRole('link', { name: /^QLoRA paper/ })[0];
  expect(guide?.getAttribute('href')).toBe('https://arxiv.org/abs/2305.14314');
  expect(screen.getAllByText('Our own choice.').length).toBeGreaterThan(1);
  openSettings();
  expect(screen.queryByRole('button', { name: /^Use / })).toBeNull();
});

it('offers a new alpha after a change of the rank, and changes nothing by itself', async () => {
  const asked = vi.fn((_body: unknown): Answer => [200, advice({ 'adapter.alpha': 128 })]);
  playEngine({ 'GET /options': () => [200, options], 'POST /recommendation': asked });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  await screen.findByRole('button', { name: 'Show the plan' });
  openSettings();
  type('Rank', '64');
  const use = await screen.findByRole('button', { name: 'Use 128 for Alpha' });
  expect(asked.mock.calls[0]?.[0]).toMatchObject({ changed: { 'adapter.rank': 64 } });
  expect(field('Alpha').value).toBe('32');
  fireEvent.click(use);
  expect(field('Alpha').value).toBe('128');
  expect(field('Rank').value).toBe('64');
  fireEvent.click(screen.getByRole('button', { name: 'Use 16 for Rank' }));
  expect(field('Rank').value).toBe('16');
});

it('follows other data with the settings that nobody touched, and says which', async () => {
  const other = advice({
    'stages[0].settings.epochs': 1,
    'stages[0].settings.learning_rate': 1e-4,
  });
  const asked = vi.fn((_body: unknown): Answer => [200, other]);
  playEngine({ 'GET /options': () => [200, options], 'POST /recommendation': asked });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  await screen.findByRole('button', { name: 'Show the plan' });
  openSettings();
  type('Learning rate', '3e-4');
  fireEvent.click(screen.getByLabelText('Sample Tiny Student'));
  expect(
    await screen.findByText('Your new choices changed these settings: Epochs from 3 to 1.'),
  ).toBeTruthy();
  expect(field('Epochs').value).toBe('1');
  expect(field('Learning rate').value).toBe('3e-4');
  expect(screen.getByRole('button', { name: 'Use 1e-4 for Learning rate' })).toBeTruthy();
});

/** The options of a launch that goes on from an earlier run. The engine names the values of the
 * only part without a second one before it. */
function afterRun(id: string): Options {
  const values: [string, number][] = [
    ['stages[0].settings.epochs', 1],
    ['stages[0].settings.learning_rate', 5e-6],
    ['stages[0].settings.beta', 0.1],
  ];
  const kept = options.recommendation.settings.filter((it) =>
    /weights_bits|batch_size|accumulation|max_length|patience|seed/.test(it.field),
  );
  const [example] = kept;
  if (!example) throw new Error('no settings');
  const model = options.models.find((it) => it.blocked_reason === null)?.id ?? '';
  return {
    ...options,
    suggested: [model],
    begin: {
      run_id: id,
      run_name: 'Sample first run',
      model_id: model,
      adapter_digest: 'sha256:first',
      adapter: { ...options.recommendation.adapter, rank: 8, alpha: 16 },
    },
    recommendation: {
      ...options.recommendation,
      methods: [],
      settings: [
        ...kept,
        ...values.map(([name, value]) => ({ ...example, field: name, value, why: 'A reason.' })),
      ],
      stages: [{ ...sft, beta: 0.1, epochs: 1, learning_rate: 5e-6, scheduler: 'cosine' }],
    },
  };
}

it('goes on from the adapter of a finished run with preference pairs only', async () => {
  const first = run({ state: 'succeeded', has_adapter: true });
  const begin = afterRun(first.id);
  const asked = vi.fn(
    (_body: unknown, query: URLSearchParams): Answer => [
      200,
      query.get('start_run_id') === first.id ? begin : options,
    ],
  );
  const planned = vi.fn((_body: unknown): Answer => [200, plan({ candidates: [candidate()] })]);
  playEngine({
    [`GET /runs/${first.id}`]: () => [200, first],
    [`GET /runs/${first.id}/events`]: () => [200, { state: 'succeeded', events: [], more: false }],
    'GET /options': asked,
    'POST /plan': planned,
  });
  const router = open(`/training/runs/${first.id}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Learn from preferences' }));
  await waitFor(() => expect(router.state.location.search).toContain(`start_run=${first.id}`));
  expect(await screen.findByRole('link', { name: 'Sample first run' })).toBeTruthy();
  expect(screen.getByText('8 and 16')).toBeTruthy();
  openSettings();
  for (const absent of ['Rank', 'Alpha', 'Warm-up', 'Dataset version'])
    expect(screen.queryByLabelText(absent)).toBeNull();
  expect(field('Epochs').value).toBe('1');
  type('Beta', '0.2');
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  await waitFor(() => expect(planned).toHaveBeenCalled());
  const sent = planned.mock.calls[0]?.[0] as Choices;
  expect(sent.start_from).toEqual({ run_id: first.id, adapter_digest: 'sha256:first' });
  expect(sent.adapter).toMatchObject({ rank: 8, alpha: 16 });
  expect(sent.candidates).toEqual([{ model_id: begin.begin?.model_id }]);
  expect(sent.stages).toHaveLength(1);
  expect(sent.stages[0]).toMatchObject({
    method: 'dpo',
    settings: { beta: 0.2, epochs: 1, learning_rate: 5e-6, scheduler: 'cosine' },
  });
});

it('offers no second training after a run that has no adapter', async () => {
  const failed = run({ state: 'failed', has_adapter: false });
  playEngine({
    [`GET /runs/${failed.id}`]: () => [200, failed],
    [`GET /runs/${failed.id}/events`]: () => [200, { state: 'failed', events: [], more: false }],
  });
  open(`/training/runs/${failed.id}`);
  expect(await screen.findByRole('button', { name: 'Repeat run' })).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Learn from preferences' })).toBeNull();
});

it('says what is missing when the data fits no method', async () => {
  const missing = {
    code: 'training.only_preferences',
    detail: 'Conversations with an answer are missing.',
    next_step: 'Choose another dataset version.',
  };
  const none = { ...options, recommendation: advice({}, { methods: [], missing }) };
  playEngine({ 'GET /options': () => [200, none] });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  expect(await screen.findByText(missing.detail)).toBeTruthy();
  expect(screen.getByText(missing.next_step)).toBeTruthy();
});

it('starts with an unusual value only after a confirmation', async () => {
  const strange = {
    field: 'stages[0].settings.epochs',
    value: 12,
    safe_low: 1,
    safe_high: 5,
    why: 'The model probably learns the rows by heart.',
  };
  const started = vi.fn((_body: unknown): Answer => [201, launch()]);
  playEngine({
    'GET /options': () => [200, options],
    'POST /plan': () => [200, plan({ candidates: [candidate({ unusual: [strange] })] })],
    'POST /launches': started,
    [`GET /launches/${LAUNCH}`]: () => [200, launch()],
  });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  await screen.findByRole('button', { name: 'Show the plan' });
  type('Epochs', '12');
  expect(screen.getByText(/Outside the safe range, 1 to 5/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  expect(await screen.findByText(/learns the rows by heart/)).toBeTruthy();
  const button = screen.getByRole('button', { name: 'Start 1 run' });
  expect(button.getAttribute('aria-disabled')).toBe('true');
  fireEvent.click(button);
  expect(started).not.toHaveBeenCalled();
  fireEvent.click(screen.getByLabelText('Start with these values anyway'));
  fireEvent.click(button);
  await waitFor(() => expect(started).toHaveBeenCalled());
  expect(started.mock.calls[0]?.[0]).toMatchObject({ confirmed_unusual: [strange.field] });
});

it('asks for unusual values of a run file, and sends the names that were confirmed', async () => {
  const id = run().id;
  const sent = vi.fn((body: unknown): Answer => {
    const { confirmed_unusual: names } = body as { confirmed_unusual: string[] };
    if (names.length > 0) return [201, run()];
    const detail = 'Some values are outside their safe range: Rank (`adapter.rank`) is 512.';
    return [409, { code: 'training.unusual_value', detail, next_step: 'Confirm them.' }];
  });
  playEngine({
    'GET /launches': () => [200, []],
    'GET /runs': () => [200, []],
    'POST /runs/from-file': sent,
    [`GET /runs/${id}`]: () => [200, run()],
    [`GET /runs/${id}/events`]: () => [200, { state: 'running', events: [], more: false }],
  });
  const router = open(`/training?project=${PROJECT}&line=${LINE}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Start from a run file' }));
  type('Run file', 'schema: nx.run/v1');
  fireEvent.click(screen.getByRole('button', { name: 'Start run' }));
  fireEvent.click(await screen.findByLabelText('Start with these values anyway'));
  fireEvent.click(screen.getByRole('button', { name: 'Start run' }));
  await waitFor(() => expect(router.state.location.pathname).toBe(`/training/runs/${id}`));
  expect(sent.mock.calls[1]?.[0]).toMatchObject({ confirmed_unusual: ['adapter.rank'] });
});

it('shows the settings of an old run as they were', async () => {
  const old = run({ state: 'succeeded' });
  const { adapter, precision, validation, checkpoints, seed } = options.recommendation;
  const parts = [{ method: 'sft', dataset_version_id: 'v', settings: { ...sft, epochs: 7 } }];
  playEngine({
    [`GET /runs/${old.id}`]: () => [200, old],
    [`GET /runs/${old.id}/events`]: () => [200, { state: 'succeeded', events: [], more: false }],
    [`GET /runs/${old.id}/settings`]: () => [
      200,
      { parts, adapter, precision, validation, checkpoints, seed },
    ],
  });
  open(`/training/runs/${old.id}`);
  fireEvent.click(await screen.findByRole('tab', { name: 'Settings' }));
  const part = await screen.findByRole('region', { name: 'Learn from answers (SFT)' });
  expect(within(part).getByText('7')).toBeTruthy();
  expect(within(part).getByText('5%')).toBeTruthy();
});

it('asks for a new plan after a change, so that nobody confirms old numbers', async () => {
  playEngine({ 'GET /options': () => [200, options], 'POST /plan': () => [200, plan()] });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Show the plan' }));
  await screen.findByRole('button', { name: 'Start 2 runs' });
  type('Epochs', '5');
  const blocked = () =>
    screen.getByRole('button', { name: 'Start 2 runs' }).getAttribute('aria-disabled');
  expect(blocked()).toBe('true');
  expect(screen.getByText('You changed something. Show the new plan first.')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Show the new plan' }));
  await waitFor(() => expect(blocked()).toBeNull());
});

it('blocks a candidate that does not fit, and offers what would help', async () => {
  const large = candidate({
    can_start: false,
    can_override: true,
    order: null,
    problems: [
      {
        code: 'compute.does_not_fit',
        detail: 'Needs 40 GB, and 22 GB are free.',
        next_step: 'Use 4 bits.',
      },
    ],
    suggestion: { text: 'Use 4 bits.', changes: { 'precision.weights_bits': 4 } },
  });
  const other = plan().candidates[1] as CandidatePlan;
  const sent = vi.fn((_body: unknown): Answer => [200, plan({ candidates: [large, other] })]);
  playEngine({ 'GET /options': () => [200, options], 'POST /plan': sent });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Show the plan' }));
  const refusal = await screen.findByRole('group', { name: 'Sample Open Student 4B cannot start' });
  expect(within(refusal).getByText('Needs 40 GB, and 22 GB are free.')).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Start 1 run of 2' })).toBeTruthy();

  fireEvent.click(within(refusal).getByRole('button', { name: 'Use 4 bits' }));
  await waitFor(() => expect(sent).toHaveBeenCalledTimes(2));
  expect(sent.mock.calls[1]?.[0]).toMatchObject({
    candidates: [{ model_id: 'sample-open-student', precision: { weights_bits: 4 } }, {}, {}],
  });

  // Overruling the estimate needs a reason.
  fireEvent.click(await screen.findByRole('button', { name: 'Start it anyway' }));
  const dialog = await screen.findByRole('dialog');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Add to the plan' }));
  expect(await within(dialog).findByText('Say why, in a few words.')).toBeTruthy();
  type('Reason', 'Sample reason');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Add to the plan' }));
  await waitFor(() => expect(sent).toHaveBeenCalledTimes(3));
  expect(sent.mock.calls[2]?.[0]).toMatchObject({
    candidates: [{ override_reason: 'Sample reason' }, {}, {}],
  });
});

it('says before the start that the budget is enough for two of three', async () => {
  const budget = {
    enough_for: 2,
    of: 3,
    detail: 'The budget has $4.00 left.',
    next_step: 'Raise it.',
  };
  playEngine({ 'GET /options': () => [200, options], 'POST /plan': () => [200, plan({ budget })] });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Show the plan' }));
  expect(await screen.findByText('The budget is enough for 2 of 3 candidates')).toBeTruthy();
});

it('says why nothing may start when the fit check says no', async () => {
  const blocked = {
    code: 'fit.verdict_is_no',
    detail: 'The last check says no.',
    next_step: 'Look at it.',
  };
  playEngine({
    'GET /options': () => [200, options],
    'POST /plan': () => [200, plan({ blocked, can_start: false })],
  });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Show the plan' }));
  expect(await screen.findByText('The last check says no.')).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Start 2 runs' }).getAttribute('aria-disabled')).toBe(
    'true',
  );
});

it('names each wrong field, and takes at most five candidates', () => {
  const values = startValues(options, 'today');
  expect(problemsOf(values, options)).toEqual({});
  expect(problemsOf({ ...values, epochs: '0', rank: '1.5', learning_rate: 'x' }, options)).toEqual({
    epochs: 'Enter a number from 0.01 to 1000.',
    rank: 'Enter a whole number from 1 to 1024.',
    learning_rate: 'Enter a number from 1e-9 to 1.',
  });
  expect(problemsOf({ ...values, models: [] }, options).models).toBe('Choose at least one model.');
  expect(problemsOf({ ...values, models: ['a', 'b', 'c', 'd', 'e', 'f'] }, options).models).toBe(
    'Choose at most 5 models.',
  );
});

it('switches off what a Mac cannot do, with the reason, before the launch', async () => {
  const model = options.models.find((it) => it.id === 'sample-open-student');
  const mac: Options = {
    ...options,
    models: options.models.map((it) =>
      it.id === model?.id ? { ...it, mlx_reason: 'MLX does not support this type of model.' } : it,
    ),
    suggested: [options.models.find((it) => it.id !== model?.id && !it.blocked_reason)?.id ?? ''],
    targets: options.targets.map((it, number) =>
      number > 0
        ? it
        : {
            ...it,
            name: 'Sample Mac',
            uses_mlx: true,
            limits: [
              { choice: 'dpo', name: 'Preference tuning (DPO)', reason: 'It needs a GPU server.' },
            ],
          },
    ),
  };
  playEngine({ 'GET /options': () => [200, mac] });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  expect(await screen.findByText('What does not work on Sample Mac')).toBeTruthy();
  const pairs = () => within(screen.getByLabelText(/Then learn from preferences/));
  const blocked = () =>
    pairs()
      .getAllByRole<HTMLOptionElement>('option')
      .filter((it) => it.disabled);
  expect(blocked()).toHaveLength(1);
  expect(blocked()[0]?.textContent).toContain('needs a GPU server');
  expect(screen.getByText(/It needs a GPU server/)).toBeTruthy();
  expect(screen.getByText('MLX does not support this type of model.')).toBeTruthy();
  expect(screen.queryByLabelText(model?.name ?? '')).toBeNull();

  // On a GPU server everything can be chosen, and going back to the Mac names both problems.
  const target = screen.getByLabelText('Train on');
  fireEvent.change(target, { target: { value: options.targets[1]?.id } });
  expect(screen.queryByText('What does not work on Sample Mac')).toBeNull();
  expect(blocked()).toHaveLength(0);
  fireEvent.click(screen.getByLabelText(model?.name ?? ''));
  const values = {
    ...startValues(mac, 'today'),
    models: [model?.id ?? ''],
    preferences: 'one',
    dpo_epochs: '1',
    dpo_learning_rate: '5e-6',
    dpo_beta: '0.1',
  };
  expect(problemsOf({ ...values, target: options.targets[1]?.id ?? '' }, mac)).toEqual({});
  const wrong = problemsOf(values, mac);
  expect(wrong.models).toContain('MLX does not support');
  expect(wrong.preferences).toContain('GPU server');
});

it('writes a share as a person would, and adds the second part only when it was chosen', () => {
  const place = { projectId: PROJECT, lineId: LINE };
  const values = { ...startValues(options, 'today'), warmup: '7', dropout: '5' };
  const plain = toChoices(values, {}, options.recommendation, place);
  expect(plain.stages).toHaveLength(1);
  expect(plain.stages[0]?.settings?.warmup_ratio).toBe(0.07);
  expect(plain.adapter.dropout).toBe(0.05);
  const second = { ...sft, beta: 0.1, epochs: 1, learning_rate: 5e-6 };
  const both = toChoices(
    {
      ...values,
      preferences: 'pairs',
      dpo_epochs: '1',
      dpo_learning_rate: '5e-6',
      dpo_beta: '0.1',
    },
    {},
    { ...options.recommendation, stages: [sft, second] },
    place,
  );
  expect(both.stages[1]).toMatchObject({ method: 'dpo', settings: { beta: 0.1, epochs: 1 } });
});

type Offer = Recommendation['offers'][number];

function offer(place: Offer['place'], value: string, name: string, more: Partial<Offer> = {}) {
  return {
    place,
    value,
    name,
    when: `Use ${value} when it fits.`,
    when_not: `Not ${value} when it does not.`,
    source: { name: `A sample guide for ${value}`, url: `https://example.com/${value}` },
    experimental: false,
    chosen: false,
    fits: true,
    reason: null,
    ...more,
  } satisfies Offer;
}

// Made-up offers, as the engine makes them for data with conversations and pairs.
const OFFERS: Offer[] = [
  offer('first', 'sft', 'Learn from answers (SFT)', { chosen: true }),
  offer('first', 'continued_pretraining', 'Continue the pretraining', {
    fits: false,
    reason: 'It has no plain text.',
  }),
  offer('pairs', 'dpo', 'Learn from preferences (DPO)', { chosen: true }),
  offer('pairs', 'kto', 'Learn from good and bad answers (KTO)'),
  offer('pairs', 'orpo', 'Learn answers and preferences together (ORPO)', { experimental: true }),
  offer('tuning', 'lora', 'An adapter (LoRA)', { chosen: true }),
  offer('tuning', 'dora', 'An adapter with separate sizes (DoRA)'),
  offer('tuning', 'none', 'All weights (full tuning)'),
];

/** Advice with offers, and with values for preferences in the given stage. */
function withPairs(stage: 0 | 1): Recommendation {
  const { settings } = options.recommendation;
  const [example] = settings;
  if (!example) throw new Error('no settings');
  const own = (name: string, value: number) => ({
    ...example,
    field: `stages[${stage}].settings.${name}`,
    value,
  });
  const second = {
    ...sft,
    beta: 0.1,
    epochs: 1,
    learning_rate: 8e-6,
    scheduler: 'cosine' as const,
  };
  return {
    ...options.recommendation,
    settings: [
      ...settings.filter(
        (it) => stage === 1 || !/epochs|learning_rate|warmup|scheduler/.test(it.field),
      ),
      own('epochs', 1),
      own('learning_rate', 8e-6),
      own('beta', 0.1),
    ],
    stages: stage === 1 ? [sft, second] : [second],
    offers: OFFERS,
  };
}

const withOffers = { ...options, recommendation: { ...options.recommendation, offers: OFFERS } };
const pairsVersion = options.datasets.find((it) => it.kinds.includes('preference'))?.version_id;

it('offers each method with when to use it and when not, and sends the chosen ones', async () => {
  const asked = vi.fn((_body: unknown): Answer => [200, withPairs(1)]);
  const planned = vi.fn((_body: unknown): Answer => [200, plan()]);
  playEngine({
    'GET /options': () => [200, withOffers],
    'POST /recommendation': asked,
    'POST /plan': planned,
  });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  const sftChoice = await screen.findByLabelText<HTMLInputElement>('Learn from answers (SFT)');
  expect(sftChoice.checked).toBe(true);
  expect(screen.getByText(/Use sft when it fits\. +Not sft when it does not\./)).toBeTruthy();
  const text = screen.getByLabelText<HTMLInputElement>('Continue the pretraining');
  expect(text.disabled).toBe(true);
  expect(screen.getByText('Does not fit: It has no plain text.')).toBeTruthy();

  fireEvent.change(screen.getByLabelText(/Then learn from preferences/), {
    target: { value: pairsVersion },
  });
  const orpo = await screen.findByLabelText(
    'Learn answers and preferences together (ORPO), experimental',
  );
  expect(screen.getByText(/The training library may still change or remove it/)).toBeTruthy();
  fireEvent.click(orpo);
  fireEvent.click(screen.getByLabelText('An adapter with separate sizes (DoRA)'));
  await waitFor(() =>
    expect(asked.mock.calls.at(-1)?.[0]).toMatchObject({
      preference_version_id: pairsVersion,
      preference_method: 'orpo',
      adapter_type: 'dora',
      method: 'sft',
    }),
  );
  expect(screen.getByRole('radio', { name: '16 bits (DoRA)' })).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  await waitFor(() => expect(planned).toHaveBeenCalled());
  const sent = planned.mock.calls[0]?.[0] as Choices;
  expect(sent.stages.map((it) => it.method)).toEqual(['sft', 'orpo']);
  expect(sent.stages[1]?.settings).toMatchObject({ learning_rate: 8e-6, beta: 0.1 });
  expect(sent.adapter.type).toBe('dora');
});

const GRPO_OFFERS = [
  ...OFFERS,
  offer('first', 'grpo', 'Learn from graders (reinforcement tuning)', { experimental: true }),
];
const chats =
  options.datasets.find((it) => it.kinds.includes('chat') && !it.blocked_reason)?.version_id ?? '';

/** A made-up test of the graders of a test set. */
function graderTest(values: Record<string, unknown> = {}) {
  const id = '01900000-0000-7000-8000-0000000000f1';
  const testSet = '01900000-0000-7000-8000-0000000000f2';
  return {
    id,
    project_id: PROJECT,
    line_id: LINE,
    test_set_id: testSet,
    test_set_version: 2,
    test_set_name: 'Sample: claim answers',
    dataset_version_id: chats,
    passed: true,
    problems: [],
    outcomes: [],
    judge_models: [],
    tricks: [],
    made_by: 'Local user',
    made_at: '2026-12-25T09:00:00Z',
    grader: { test_set_id: testSet, test_set_version: 2, test_id: id },
    ...values,
  };
}

it('offers reinforcement tuning only with graders that passed their test on this dataset', async () => {
  const planned = vi.fn((_body: unknown): Answer => [200, plan()]);
  const tests = [
    graderTest({ id: 'other-data', dataset_version_id: 'another version', test_set_name: 'Other' }),
    graderTest({ id: 'failed', passed: false, test_set_name: 'Failed' }),
  ];
  playEngine({
    'GET /options': () => [
      200,
      { ...options, recommendation: { ...options.recommendation, offers: GRPO_OFFERS } },
    ],
    'POST /recommendation': () => [200, { ...options.recommendation, offers: GRPO_OFFERS }],
    'GET /graders/tests': () => [200, { items: tests }],
    'POST /plan': planned,
  });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  fireEvent.click(
    await screen.findByLabelText('Learn from graders (reinforcement tuning), experimental'),
  );
  expect(
    await screen.findByText('No graders passed their test for this dataset version'),
  ).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Test the graders' }).getAttribute('href')).toContain(
    '/training/graders?',
  );
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  expect(
    await screen.findByText('Choose graders that passed their test with this dataset version.'),
  ).toBeTruthy();
  expect(planned).not.toHaveBeenCalled();
  cleanup();

  tests.push(graderTest());
  playEngine({
    'GET /options': () => [
      200,
      { ...options, recommendation: { ...options.recommendation, offers: GRPO_OFFERS } },
    ],
    'POST /recommendation': () => [200, { ...options.recommendation, offers: GRPO_OFFERS }],
    'GET /graders/tests': () => [200, { items: tests }],
    'POST /plan': planned,
  });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  fireEvent.click(
    await screen.findByLabelText('Learn from graders (reinforcement tuning), experimental'),
  );
  // Only the test that passed with this dataset version is offered.
  fireEvent.click(await screen.findByLabelText('Sample: claim answers, version 2'));
  expect(screen.queryByLabelText('Other, version 2')).toBeNull();
  expect(screen.queryByLabelText('Failed, version 2')).toBeNull();
  expect(screen.getByText(/Asks no model\./)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  await waitFor(() => expect(planned).toHaveBeenCalled());
  const sent = planned.mock.calls[0]?.[0] as Choices;
  expect(sent.stages[0]).toMatchObject({ method: 'grpo', grader: graderTest().grader });
});

it('trains every weight only in 16 bits, and without the settings of an adapter', async () => {
  const planned = vi.fn((_body: unknown): Answer => [200, plan()]);
  playEngine({ 'GET /options': () => [200, withOffers], 'POST /plan': planned });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  openSettings();
  fireEvent.click(await screen.findByRole('radio', { name: '4 bits (QLoRA)' }));
  expect(field('Rank')).toBeTruthy();
  fireEvent.click(screen.getByLabelText('All weights (full tuning)'));
  expect(
    screen.getByRole<HTMLInputElement>('radio', { name: '16 bits (Full tuning)' }).checked,
  ).toBe(true);
  const fewer = screen.getByRole<HTMLInputElement>('radio', { name: '4 bits (Full tuning)' });
  expect(fewer.disabled).toBe(true);
  expect(screen.getAllByText('Full tuning trains every weight, and needs 16 bits.')).toHaveLength(
    2,
  );
  for (const absent of ['Rank', 'Alpha', 'Dropout'])
    expect(screen.queryByLabelText(absent)).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  await waitFor(() => expect(planned).toHaveBeenCalled());
  const sent = planned.mock.calls[0]?.[0] as Choices;
  expect(sent.adapter.type).toBe('none');
  expect(sent.precision.weights_bits).toBe(16);
});

it('learns from pairs alone with ORPO or KTO, and says that DPO needs a first part', async () => {
  const planned = vi.fn((_body: unknown): Answer => [200, plan()]);
  playEngine({
    'GET /options': () => [200, withOffers],
    'POST /recommendation': () => [200, withPairs(0)],
    'POST /plan': planned,
  });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  const dataset = await screen.findByLabelText('Dataset version');
  fireEvent.change(dataset, { target: { value: 'none' } });
  fireEvent.change(screen.getByLabelText('Preference pairs'), { target: { value: pairsVersion } });
  const orpo = await screen.findByLabelText<HTMLInputElement>(
    'Learn answers and preferences together (ORPO), experimental',
  );
  expect(orpo.checked).toBe(true);
  expect(screen.queryByLabelText('Learn from answers (SFT)')).toBeNull();
  fireEvent.click(screen.getByLabelText('Learn from preferences (DPO)'));
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  expect(await screen.findByText(/DPO goes on from a first part/)).toBeTruthy();
  expect(planned).not.toHaveBeenCalled();
  fireEvent.click(
    screen.getByLabelText('Learn answers and preferences together (ORPO), experimental'),
  );
  await waitFor(() => expect(field('Epochs').value).toBe('1'));
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  await waitFor(() => expect(planned).toHaveBeenCalled());
  const sent = planned.mock.calls[0]?.[0] as Choices;
  expect(sent.stages).toEqual([
    expect.objectContaining({ method: 'orpo', dataset_version_id: pairsVersion }),
  ]);
  expect(sent.start_from).toBeUndefined();
});

it('warns that continued pretraining does not teach facts well', async () => {
  const caution = {
    warning: 'Do not tune to teach facts. A sample of the warning.',
    source: { name: 'A sample study', url: 'https://example.com/study' },
  };
  const warned = { ...options.recommendation, cautions: [caution] };
  playEngine({ 'GET /options': () => [200, { ...options, recommendation: warned }] });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  expect(await screen.findByText('Continued pretraining and facts')).toBeTruthy();
  expect(screen.getByText(/A sample of the warning/)).toBeTruthy();
  expect(screen.getByRole('link', { name: 'A sample study' }).getAttribute('href')).toBe(
    'https://example.com/study',
  );
});

it('keeps the own batch of KTO after a first part', () => {
  const place = { projectId: PROJECT, lineId: LINE };
  const kto = { ...sft, beta: 0.1, epochs: 1, learning_rate: 1e-6, batch_size: 4 };
  const values = {
    ...startValues(options, 'today'),
    preferences: 'pairs',
    pairs_method: 'kto' as const,
    dpo_epochs: '1',
    dpo_learning_rate: '1e-6',
    dpo_beta: '0.1',
  };
  const sent = toChoices(values, {}, { ...options.recommendation, stages: [sft, kto] }, place);
  expect(sent.stages[0]?.settings?.batch_size).toBe(2);
  expect(sent.stages[1]).toMatchObject({ method: 'kto', settings: { batch_size: 4 } });
  const alone = problemsOf({ ...values, dataset: '', batch_size: '1' }, options);
  expect(alone.batch_size).toContain('at least 2 rows');
});

it('shows each candidate live, and the place in the queue of the ones that wait', async () => {
  const waiting = run({
    id: '01900000-0000-7000-8000-0000000000f2',
    model_name: 'Sample Other Student 3B',
    state: 'queued',
    started_at: null,
  });
  playEngine({
    [`GET /launches/${LAUNCH}`]: () => [
      200,
      launch({
        runs: [run(), waiting],
        results: [
          result(),
          result({ run_id: waiting.id, steps: 0, total_steps: null, train_loss: null }),
        ],
      }),
    ],
  });
  open(`/training/launches/${LAUNCH}`);
  const live = await screen.findByRole('region', { name: 'Sample Open Student 4B' });
  expect(within(live).getByText('0.75')).toBeTruthy();
  expect(within(live).getByText('Step 30 of 60')).toBeTruthy();
  expect(within(live).getByText('88%, 16.8 GB')).toBeTruthy();
  expect(within(live).getByText('1 min 30 s')).toBeTruthy();
  const queued = screen.getByRole('region', { name: 'Sample Other Student 3B' });
  expect(within(queued).getByText('Waiting for the GPU, number 1 in the queue.')).toBeTruthy();
});

it('compares the candidates when all have ended, and names a common cause', async () => {
  const failed = {
    state: 'failed' as const,
    code: 'out_of_memory',
    reason: 'The GPU ran out of memory.',
  };
  const second = run({
    ...failed,
    id: '01900000-0000-7000-8000-0000000000f2',
    model_name: 'Sample Other Student 3B',
  });
  playEngine({
    [`GET /launches/${LAUNCH}`]: () => [
      200,
      launch({
        runs: [run(failed), second],
        results: [result(), result({ run_id: second.id, cut_rows: 7 })],
        common_cause: {
          code: 'out_of_memory',
          detail: 'All 2 candidates failed for the same reason.',
          next_step: 'Use a smaller batch size.',
        },
        left_out: [
          {
            model_id: 'x',
            model_name: 'Sample Large 70B',
            code: 'compute.does_not_fit',
            reason: 'Needs 140 GB.',
          },
        ],
      }),
    ],
  });
  open(`/training/launches/${LAUNCH}`);
  expect(await screen.findByText('All 2 candidates failed for the same reason.')).toBeTruthy();
  expect(screen.getByText('Use a smaller batch size.')).toBeTruthy();
  // Each tokenizer cuts other rows.
  expect(screen.getByText('3 of 100')).toBeTruthy();
  expect(screen.getByText('7 of 100')).toBeTruthy();
  expect(screen.getByText('Needs 140 GB.')).toBeTruthy();
});

it('follows a run: the values are those of the events, and new ones are added', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const id = run().id;
  let events: Event[] = [rows, step(2, 1), step(3, 2), check(4, 2, 1.1, true)];
  let state: Run['state'] = 'running';
  const asked: string[] = [];
  playEngine({
    [`GET /runs/${id}`]: () => [200, run({ state })],
    [`GET /runs/${id}/events`]: (_body, query) => {
      asked.push(query.get('after') ?? '');
      const after = Number(query.get('after'));
      return [200, { state, events: events.filter((it) => it.seq > after), more: false }];
    },
    [`GET /runs/${id}/file`]: () => [200, 'schema: nx.run/v1\n'],
  });
  open(`/training/runs/${id}`);
  const now = await screen.findByRole('region', { name: 'Now' });
  await waitFor(() => expect(within(now).getByText('Step 2 of 4')).toBeTruthy());
  expect(within(now).getByText('1.1')).toBeTruthy();
  expect(within(now).getByText('Step 2, with a loss of 1.1')).toBeTruthy();
  expect(within(now).getByText('88%, 16.8 GB')).toBeTruthy();
  expect(within(now).getByText('3 of 110')).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Pause run' })).toBeTruthy();

  events = [...events, step(5, 3, { loss: 0.5 }), step(6, 4, { loss: 0.4 })];
  await act(() => vi.advanceTimersByTimeAsync(2500));
  await waitFor(() => expect(within(now).getByText('Step 4 of 4')).toBeTruthy());
  expect(within(now).getByText('0.4')).toBeTruthy();
  expect(asked.slice(0, 2)).toEqual(['0', '4']);

  state = 'succeeded';
  await act(() => vi.advanceTimersByTimeAsync(2500));
  expect(await screen.findByRole('region', { name: 'How it ended' })).toBeTruthy();
  const before = asked.length;
  await act(() => vi.advanceTimersByTimeAsync(10_000));
  expect(asked.length).toBe(before); // nobody asks for the events of a run that is over
});

it('keeps the last values with their age when the engine does not answer', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const id = run().id;
  let broken = false;
  playEngine({
    [`GET /runs/${id}`]: () => [200, run()],
    [`GET /runs/${id}/events`]: () =>
      broken
        ? [500, {}]
        : [200, { state: 'running', events: [rows, step(2, 1), step(3, 2)], more: false }],
  });
  open(`/training/runs/${id}`);
  const now = await screen.findByRole('region', { name: 'Now' });
  await waitFor(() => expect(within(now).getByText('Step 2 of 4')).toBeTruthy());
  broken = true;
  await act(() => vi.advanceTimersByTimeAsync(2500));
  expect(await screen.findByText(/These are the values of/)).toBeTruthy();
  expect(within(now).getByText('Step 2 of 4')).toBeTruthy();
});

it('says why a run failed and what to do, and offers to resume it', async () => {
  const id = run().id;
  const failed = run({
    state: 'failed',
    reason: 'The loss is not a number.',
    next_step: 'Lower the learning rate.',
  });
  const resumed = vi.fn((): Answer => [200, run()]);
  playEngine({
    [`GET /runs/${id}`]: () => [200, failed],
    [`GET /runs/${id}/events`]: () => [
      200,
      {
        state: 'failed',
        events: [rows, step(2, 1), step(3, 2), step(4, 3, { loss: null })],
        more: false,
      },
    ],
    [`POST /runs/${id}/resume`]: resumed,
  });
  open(`/training/runs/${id}`);
  expect(await screen.findByText('The loss is not a number.')).toBeTruthy();
  expect(screen.getByText('Lower the learning rate.')).toBeTruthy();
  expect(
    await screen.findByText('The run went wrong: the loss stopped being a number at step 3'),
  ).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Resume run' }));
  await waitFor(() => expect(resumed).toHaveBeenCalled());
});

it('counts the later one when a step comes twice after a crash', () => {
  const [stage] = stagesOf([
    step(1, 1),
    step(2, 2),
    step(3, 2, { loss: 0.3 }),
    check(4, 2, 0.9, true),
  ]);
  expect(stage?.steps.map((it) => it.loss)).toEqual([2, 0.3]);
  expect(stage?.best?.step).toBe(2);
});

it('offers the first step when nothing was trained, and asks which model line', async () => {
  playEngine({ 'GET /launches': () => [200, []], 'GET /runs': () => [200, []] });
  const router = open(`/training?project=${PROJECT}`);
  expect(await screen.findByText('Nothing was trained yet')).toBeTruthy();
  fireEvent.change(screen.getByRole('combobox', { name: 'Model line' }), {
    target: { value: lines[1]?.id },
  });
  await waitFor(() => expect(router.state.location.search).toContain(`line=${lines[1]?.id}`));
  cleanup();
  open('/training');
  expect(await screen.findByText('No project is open')).toBeTruthy();
});

it('starts a run from the text of a run file, and shows what is wrong in it', async () => {
  let answer: Answer = [
    422,
    {
      type: 'about:blank',
      title: 'x',
      status: 422,
      code: 'training.run_file',
      detail: 'The run file has a mistake: seed is missing.',
      next_step: 'Correct it.',
    },
  ];
  const id = run().id;
  playEngine({
    'GET /launches': () => [200, []],
    'GET /runs': () => [200, []],
    'POST /runs/from-file': () => answer,
    [`GET /runs/${id}`]: () => [200, run()],
    [`GET /runs/${id}/events`]: () => [200, { state: 'running', events: [], more: false }],
  });
  const router = open(`/training?project=${PROJECT}&line=${LINE}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Start from a run file' }));
  type('Run file', 'schema: nx.run/v1');
  fireEvent.click(screen.getByRole('button', { name: 'Start run' }));
  expect(await screen.findByText('The run file has a mistake: seed is missing.')).toBeTruthy();
  answer = [201, run()];
  fireEvent.click(screen.getByRole('button', { name: 'Start run' }));
  await waitFor(() => expect(router.state.location.pathname).toBe(`/training/runs/${id}`));
});

function forkOptions(values: Partial<ForkOptions> = {}): ForkOptions {
  const kept = (stage: number, step: number, loss: number, best = false) => ({
    stage,
    step,
    bytes: '300000000',
    saved_at: '2026-12-25T09:20:00Z',
    validation_loss: loss,
    best,
  });
  return {
    checkpoints: [kept(0, 60, 0.75), kept(0, 42, 0.7235, true)],
    stages: [sft],
    dropout: 0,
    validation: options.recommendation.validation,
    ...values,
  };
}

it('forks from the best checkpoint, and sends only what was changed', async () => {
  const ended = run({ state: 'succeeded', name: 'Sample first run' });
  const fork = run({ id: '01900000-0000-7000-8000-0000000000f2' });
  const sent = vi.fn<(body: unknown) => Answer>(() => [201, fork]);
  playEngine({
    [`GET /runs/${ended.id}`]: () => [200, ended],
    [`GET /runs/${ended.id}/checkpoints`]: () => [200, forkOptions()],
    [`POST /runs/${ended.id}/fork`]: sent,
    [`GET /runs/${fork.id}`]: () => [200, fork],
    [`GET /runs/${fork.id}/events`]: () => [200, { state: 'running', events: [], more: false }],
  });
  const router = open(`/training/runs/${ended.id}/fork`);
  const begin = await screen.findByRole<HTMLSelectElement>('combobox', { name: 'Go on from' });
  expect(begin.selectedOptions[0]?.textContent).toMatch(
    /^Step 42, validation loss 0\.7235, the best one, saved /,
  );
  type('Learning rate', '0');
  fireEvent.click(screen.getByRole('button', { name: 'Start the fork' }));
  expect(await screen.findByText('Enter a number from 1e-9 to 1.')).toBeTruthy();
  expect(sent).not.toHaveBeenCalled();
  type('Learning rate', '1e-4');
  type('Epochs', '5');
  type('Dropout', '7');
  fireEvent.click(screen.getByRole('button', { name: 'Start the fork' }));
  await waitFor(() => expect(router.state.location.pathname).toBe(`/training/runs/${fork.id}`));
  expect(sent.mock.calls[0]?.[0]).toEqual({
    stage: 0,
    step: 42,
    changes: {
      'stages[0].settings.learning_rate': 0.0001,
      'stages[0].settings.epochs': 5,
      'adapter.dropout': 0.07,
    },
    confirmed_unusual: [],
  });
});

it('asks for a reason when a fork probably does not fit', async () => {
  const ended = run({ state: 'cancelled' });
  const answers: Answer[] = [
    [
      422,
      {
        type: 'about:blank',
        title: 'x',
        status: 422,
        code: 'compute.does_not_fit',
        detail: 'Needs 40 GB, and 22 GB are free.',
        next_step: 'Give a reason.',
      },
    ],
    [201, run()],
  ];
  const sent = vi.fn<(body: unknown) => Answer>(() => answers.shift() ?? [500, {}]);
  playEngine({
    [`GET /runs/${ended.id}`]: () => [200, ended],
    [`GET /runs/${ended.id}/checkpoints`]: () => [200, forkOptions()],
    [`POST /runs/${ended.id}/fork`]: sent,
  });
  open(`/training/runs/${ended.id}/fork`);
  await screen.findByRole('combobox', { name: 'Go on from' });
  expect(screen.queryByLabelText(/Start it anyway/)).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Start the fork' }));
  expect(await screen.findByText('Needs 40 GB, and 22 GB are free.')).toBeTruthy();
  type('Start it anyway, because', 'Other programs are closed.');
  fireEvent.click(screen.getByRole('button', { name: 'Start the fork' }));
  await waitFor(() => expect(sent).toHaveBeenCalledTimes(2));
  expect(sent.mock.calls[1]?.[0]).toMatchObject({
    changes: {},
    override_reason: 'Other programs are closed.',
  });
});

it('says so when there is no checkpoint to fork from', async () => {
  const failed = run({ state: 'failed' });
  playEngine({
    [`GET /runs/${failed.id}`]: () => [200, failed],
    [`GET /runs/${failed.id}/checkpoints`]: () => [200, forkOptions({ checkpoints: [] })],
  });
  open(`/training/runs/${failed.id}/fork`);
  expect(await screen.findByText('This run has no checkpoint')).toBeTruthy();
});

it('shows where a fork comes from, and what is not as before', async () => {
  const parent = '01900000-0000-7000-8000-0000000000f9';
  const fork = run({
    state: 'paused',
    reason: 'The run is saved and paused, because its budget has no more room.',
    next_step: 'Raise the limit. Then resume the run.',
    parent_run_id: parent,
    parent_step: 42,
    changes: {
      'stages[0].settings.learning_rate': [0.0002, 0.0001],
      'stages[1].settings.epochs': [1, 2],
      'adapter.dropout': [0, 0.07],
      'validation.early_stopping': [true, false],
    },
  });
  playEngine({
    [`GET /runs/${fork.id}`]: () => [200, fork],
    [`GET /runs/${fork.id}/events`]: () => [200, { state: 'paused', events: [], more: false }],
  });
  const router = open(`/training/runs/${fork.id}`);
  const link = await screen.findByRole('link', { name: 'an earlier run' });
  expect(link.getAttribute('href')).toBe(`/training/runs/${parent}`);
  expect(link.parentElement?.textContent).toBe(
    'Goes on from step 42 of an earlier run, with these changes:',
  );
  for (const [name, value] of [
    ['Learning rate', 'from 2e-4 to 1e-4'],
    ['Epochs in part 2', 'from 1 to 2'],
    ['Dropout', 'from 0% to 7%'],
    ['Stop early', 'from on to off'],
  ] as const) {
    expect(screen.getByText(name)).toBeTruthy();
    expect(screen.getByText(value)).toBeTruthy();
  }
  expect(screen.getByText(/its budget has no more room/)).toBeTruthy();
  expect(screen.getByRole('button', { name: 'Resume run' })).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Fork run' }));
  await waitFor(() =>
    expect(router.state.location.pathname).toBe(`/training/runs/${fork.id}/fork`),
  );
});

// Early stopping

it('sends how the checks are made, and can turn early stopping off', async () => {
  const sent = vi.fn((_body: unknown): Answer => [200, plan()]);
  playEngine({ 'GET /options': () => [200, options], 'POST /plan': sent });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  await screen.findByLabelText('Sample Tiny Student');
  type('Checks without a lower loss before it stops', '5');
  type('Smallest improvement that counts', '0.01');
  type('Steps between two checks', 'many');
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  expect(
    await screen.findAllByText('Enter a whole number of at least 1, or leave it empty.'),
  ).not.toHaveLength(0);
  expect(sent).not.toHaveBeenCalled();
  type('Steps between two checks', '20');
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  await screen.findByRole('heading', { name: 'Plan' });
  expect(sent.mock.calls[0]?.[0]).toMatchObject({
    validation: { early_stopping: true, patience: 5, min_change: 0.01, every_steps: 20 },
  });

  fireEvent.click(screen.getByLabelText('Stop early'));
  expect(screen.queryByLabelText('Checks without a lower loss before it stops')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Show the new plan' }));
  await waitFor(() => expect(sent).toHaveBeenCalledTimes(2));
  expect(sent.mock.calls[1]?.[0]).toMatchObject({ validation: { early_stopping: false } });
});

it('says that early stopping is off when the dataset has no validation rows', async () => {
  const none = {
    ...options,
    datasets: options.datasets.map((it) => ({ ...it, validation_rows: 0 })),
  };
  playEngine({ 'GET /options': () => [200, none] });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  expect(await screen.findByText('Early stopping is off')).toBeTruthy();
  expect(screen.queryByLabelText('Stop early')).toBeNull();
});

const stageEnd = (seq: number, best: number, code = 'stopped_early') =>
  ({
    type: 'stage_end',
    seq,
    at,
    elapsed_s: 9,
    sample: true,
    stage: 0,
    code,
    message: 'The loss did not improve in 2 checks in a row.',
    steps: 4,
    best_step: best,
    result_step: best,
  }) as Event;

it('marks the checkpoint that the worker kept, also when the lowest one is damaged', () => {
  const events = [
    step(1, 1),
    step(2, 2),
    check(3, 1, 0.9, true),
    check(4, 2, 0.5, true),
    check(5, 3, 0.6),
    check(6, 4, 0.7),
  ];
  expect(stagesOf(events)[0]?.best?.step).toBe(2);
  expect(stagesOf([...events, stageEnd(7, 2)])[0]?.best?.step).toBe(2);
  expect(stagesOf([...events, stageEnd(7, 4)])[0]?.best?.step).toBe(4);
  // After a pause the best checkpoint was gone, so the worker began to look for one again.
  expect(stagesOf([...events, check(7, 5, 0.8, true)])[0]?.best?.step).toBe(5);
});

it('says why a run stopped early, once, and which checkpoint is the result', async () => {
  const ended = run({ state: 'succeeded' });
  const message = 'The loss did not improve in 2 checks in a row.';
  const events = [
    rows,
    step(2, 1),
    check(3, 1, 0.5, true),
    step(4, 2),
    check(5, 2, 0.6),
    check(6, 3, 0.7),
    stageEnd(7, 1),
    { ...stageEnd(8, 1), type: 'end', state: 'succeeded', step: 3 },
  ];
  playEngine({
    [`GET /runs/${ended.id}`]: () => [200, ended],
    [`GET /runs/${ended.id}/events`]: () => [200, { state: 'succeeded', events, more: false }],
  });
  open(`/training/runs/${ended.id}`);
  expect(
    await screen.findByText(/^The run stopped early.* The result is step 1, with 0\.5/),
  ).toBeTruthy();
  const list = await screen.findByRole('list', { name: 'Events' });
  expect(within(list).getAllByText(message)).toHaveLength(1);
});

it('shows the conversations of an agent with each tool call, and how it used the tools', async () => {
  const going = run({ state: 'running', method_name: 'LoRA + GRPO' });
  const events = [
    rows,
    step(2, 1),
    reward(3, 1, { tool_calls: 1.5, tool_errors: 0.5, unfinished: 0 }),
    graderCheck(4, 1, 0.5),
  ];
  const talk = (purpose: string, simulated: string, unfinished = false) => ({
    stage: 0,
    step: 1,
    question: 'Who holds policy P-9?',
    answer: 'Sample Holder 9 holds it.',
    reference: 'Sample Holder 9 holds policy P-9.',
    passed: unfinished ? null : true,
    reason: unfinished ? 'It still called a tool after 2 turns, so it gets no reward.' : 'Same.',
    tokens: 30,
    cut: false,
    repeats: false,
    purpose,
    unfinished,
    conversation: [
      { role: 'user', content: 'Who holds policy P-9?', tool_calls: [] },
      {
        role: 'assistant',
        content: '',
        tool_calls: [{ name: 'find_policy', arguments: '{"policy_id": "P-9"}' }],
      },
      {
        role: 'tool',
        name: 'find_policy',
        content: '{"holder": "Sample Holder 9"}',
        tool_calls: [],
        simulated,
      },
      { role: 'assistant', content: 'Sample Holder 9 holds it.', tool_calls: [] },
    ],
  });
  playEngine({
    [`GET /runs/${going.id}`]: () => [200, going],
    [`GET /runs/${going.id}/events`]: () => [200, { state: 'running', events, more: false }],
    [`GET /runs/${going.id}/samples`]: () => [
      200,
      [talk('train', 'recorded', true), talk('check', 'test_only')],
    ],
  });
  open(`/training/runs/${going.id}`);
  const tools = await waitFor(() => {
    const found = document.querySelector<HTMLElement>('[data-chart="agent-tools"]');
    if (!found) throw new Error('no tool chart yet');
    return found;
  });
  expect(tools.textContent).toContain('50% of the tool calls of step 1 got an error');
  expect(await screen.findByText('The tools were simulated')).toBeTruthy();
  const test = screen.getByRole('article', { name: 'Step 1, a validation question' });
  expect(within(test).getByText('{"policy_id": "P-9"}')).toBeTruthy();
  expect(within(test).getByText(/answer given only in the test/)).toBeTruthy();
  const training = screen.getByRole('article', { name: 'Step 1, a training question' });
  expect(within(training).getByText(/recorded answer/)).toBeTruthy();
  expect(within(training).getByText(/Still calling tools after the last turn/)).toBeTruthy();
});

it('gives reinforcement tuning simulated tools with a limit of turns', async () => {
  const planned = vi.fn((_body: unknown): Answer => [200, plan()]);
  const digest = `sha256:${'2'.repeat(64)}`;
  const tools = {
    id: 'sample-tools',
    name: 'Sample: claims tools',
    digest,
    tools: [{ name: 'find_policy' }, { name: 'count_claims' }],
    answers: 3,
    test_only: 1,
    made_at: '2026-12-25T09:00:00Z',
  };
  playEngine({
    'GET /options': () => [
      200,
      { ...options, recommendation: { ...options.recommendation, offers: GRPO_OFFERS } },
    ],
    'POST /recommendation': () => [200, { ...options.recommendation, offers: GRPO_OFFERS }],
    'GET /graders/tests': () => [200, { items: [graderTest()] }],
    'GET /tool-sets': () => [200, { items: [tools] }],
    'POST /plan': planned,
  });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  fireEvent.click(
    await screen.findByLabelText('Learn from graders (reinforcement tuning), experimental'),
  );
  fireEvent.click(await screen.findByLabelText('Sample: claim answers, version 2'));
  expect(screen.getByRole('link', { name: 'Make simulated tools' }).getAttribute('href')).toContain(
    '/training/tools?',
  );
  fireEvent.click(await screen.findByLabelText('Sample: claims tools'));
  type('Most tool turns in one conversation', '40');
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  expect(await screen.findByText('Enter a whole number from 1 to 32.')).toBeTruthy();
  expect(planned).not.toHaveBeenCalled();
  type('Most tool turns in one conversation', '4');
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  await waitFor(() => expect(planned).toHaveBeenCalled());
  const sent = planned.mock.calls[0]?.[0] as Choices;
  expect(sent.stages[0]).toMatchObject({
    method: 'grpo',
    tools: { tool_set_id: 'sample-tools', digest, max_turns: 4 },
  });
});

it('says in the plan that the add-on pack for training is missing, before anything starts', async () => {
  const blocked = plan({
    can_start: false,
    blocked: {
      code: 'compute.pack_missing',
      detail: 'The add-on pack “Sample: trainer” is not installed.',
      next_step: 'Open Compute, choose Add-on packs and install it.',
    },
  });
  playEngine({ 'GET /options': () => [200, options], 'POST /plan': () => [200, blocked] });
  open(`/training/new?project=${PROJECT}&line=${LINE}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Show the plan' }));
  expect(await screen.findByText('The add-on pack for training is not installed')).toBeTruthy();
  expect(screen.getByText('The add-on pack “Sample: trainer” is not installed.')).toBeTruthy();
  expect(screen.getByText('Open Compute, choose Add-on packs and install it.')).toBeTruthy();
  expect(
    screen.getByText('No candidate can start. The plan says what is in the way.'),
  ).toBeTruthy();
});
