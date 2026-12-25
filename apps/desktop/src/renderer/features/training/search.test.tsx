import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider, useParams, useSearchParams } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import optionsFile from '../../../../../../fixtures/training/launch-options.json';
import type { Bridge } from '../../../shared/bridge';
import type { FeatureRoute } from '../../app/feature';
import { startValues, valuesLike } from './choices';
import type { Options, RunSettings, SearchDetail, SearchPlan, SearchSetting, Trial } from './data';
import feature from './feature';
import { rangesOf, searchProblems, startSearch, toSearch } from './search';

// Made-up data. No such model, dataset or result exists.
const options = optionsFile as unknown as Options;
const PROJECT = '01900000-0000-7000-8000-000000000001';
const LINE = '01900000-0000-7000-8000-000000000011';
const SEARCH = '01900000-0000-7000-8000-0000000000c1';
const RATE = 'stages[0].settings.learning_rate';
const BASE = '/api/v1/training';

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
type Answers = Record<string, (body: unknown) => Answer>;

function playEngine(answers: Answers) {
  const known: Answers = {
    'GET /lines': () => [200, [{ id: LINE, name: 'Sample: Claims triage' }]],
    'GET /options': () => [200, options],
    'POST /searches/settings': () => [200, settings],
    'POST /recommendation': () => [200, options.recommendation],
    ...answers,
  };
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    const [place = ''] = path.replace(BASE, '').split('?');
    const [status, result] = known[`${method} ${place}`]?.(body ? JSON.parse(body) : null) ?? [
      404,
      {},
    ];
    return { status, contentType: 'application/json', body: JSON.stringify(result) };
  });
  window.nx = { request } as unknown as NonNullable<typeof window.nx>;
  return request;
}

function Screen({ route }: { route: FeatureRoute }) {
  const params = useParams() as Record<string, string>;
  const [query] = useSearchParams();
  return <route.screen params={params} query={query} />;
}

function open(path: string) {
  const router = createMemoryRouter(
    feature.routes.map((route) => ({ path: route.path, element: <Screen route={route} /> })),
    { initialEntries: [path] },
  );
  render(<RouterProvider router={router} />);
  return router;
}

const settings: SearchSetting[] = [
  { field: RATE, low: 4e-5, high: 1e-3, safe_low: 1e-5, safe_high: 1e-3, chosen: true },
  { field: 'adapter.rank', low: 8, high: 32, safe_low: 4, safe_high: 128, chosen: true },
  { field: 'adapter.dropout', low: 0, high: 0.2, safe_low: 0, safe_high: 0.3, chosen: false },
];

function plan(values: Partial<SearchPlan> = {}): SearchPlan {
  return {
    can_start: true,
    problems: [],
    warnings: ['The budget is enough for 4 trials.'],
    digest: 'sha256:search',
    trial: {
      model_id: 'sample-open-student',
      model_name: 'Sample Open Student 4B',
      order: 1,
      can_start: true,
      can_override: false,
      problems: [],
      warnings: [],
      unusual: [],
      run_file: '',
      digest: 'sha256:one',
      weights: [],
      weights_bits: 16,
      memory: [],
      memory_bytes: '9000000000',
      low_seconds: 1800,
      high_seconds: 3600,
      time_basis: 'Sample data',
      cost_low_micros: '1000000',
      cost_high_micros: '2000000',
      currency: 'USD',
      cost_basis: 'Sample data',
      must_download: false,
    } as unknown as SearchPlan['trial'],
    target_name: 'Sample: this computer',
    train_rows: 100,
    validation_rows: 10,
    limit_seconds: 14_400,
    limited_by: 'money',
    limit_micros: '8000000',
    currency: 'USD',
    trials_at_least: 4,
    most_trials: 10,
    ...values,
  };
}

function trial(number: number, values: Partial<Trial> = {}): Trial {
  return {
    run_id: `01900000-0000-7000-8000-0000000000d${number}`,
    number,
    values: { [RATE]: number * 1e-4, 'adapter.rank': 16 },
    seed: 42,
    state: 'succeeded',
    weak: false,
    code: 'finished',
    reason: null,
    next_step: null,
    loss: 1 + number / 100,
    best_step: 42,
    steps: 60,
    total_steps: 60,
    used_seconds: 300,
    has_files: true,
    ...values,
  };
}

function search(values: Partial<SearchDetail> = {}): SearchDetail {
  const table = values.table ?? [
    trial(1),
    trial(2, { loss: 0.98 }),
    trial(3, { state: 'cancelled', weak: true, steps: 24 }),
  ];
  return {
    id: SEARCH,
    project_id: PROJECT,
    line_id: LINE,
    name: 'Sample search',
    model_id: 'sample-open-student',
    model_name: 'Sample Open Student 4B',
    state: 'succeeded',
    code: 'all_trials',
    reason: 'All 3 trials are done.',
    next_step: null,
    trials: table.length,
    most_trials: 3,
    used_seconds: 900,
    limit_seconds: 3600,
    used_micros: '500000',
    limit_micros: '2000000',
    currency: 'USD',
    best_loss: 0.98,
    sample: true,
    created_at: '2026-12-25T09:00:00Z',
    ended_at: '2026-12-25T10:00:00Z',
    dataset_names: ['Sample: Claims questions, version 1'],
    ranges: [
      { field: RATE, low: 4e-5, high: 1e-3 },
      { field: 'adapter.rank', low: 8, high: 32 },
    ],
    best_run_id: trial(2).run_id,
    spread: {
      lowest: 0.98,
      second: 1.01,
      median: 1.01,
      highest: 1.03,
      seeds: [0.98],
      could_be_chance: true,
      detail:
        'The best trial has a loss of 0.9800. So the best settings could be better by chance.',
      next_step: 'Try the best settings again with another seed.',
    },
    can_try_second_seed: true,
    ...values,
    table,
  };
}

const type = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

it('sends the ranges and the limits, and starts what the plan showed', async () => {
  const planned = vi.fn((_body: unknown): Answer => [200, plan()]);
  const started = vi.fn((_body: unknown): Answer => [201, search()]);
  playEngine({
    'POST /searches/plan': planned,
    'POST /searches': started,
    [`GET /searches/${SEARCH}`]: () => [200, search()],
  });
  const router = open(`/training/searches/new?project=${PROJECT}&line=${LINE}`);
  await screen.findByLabelText('Learning rate from');
  expect(screen.queryByLabelText('Dropout from')).toBeNull();
  type('Name', 'Sample search');
  type('Learning rate from', '5e-5');
  fireEvent.click(screen.getByLabelText('Dropout'));
  type('Dropout to', '10');
  type('Most working time', '6');
  type('Most money (optional)', '8');
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  await screen.findByRole('heading', { name: 'Plan' });
  const [sent] = planned.mock.calls[0] ?? [];
  expect(sent).toMatchObject({
    ranges: [
      { field: RATE, low: 5e-5, high: 1e-3 },
      { field: 'adapter.rank', low: 8, high: 32 },
      { field: 'adapter.dropout', low: 0, high: 0.1 },
    ],
    hours: 6,
    most_micros: '8000000',
    most_trials: 10,
  });
  expect(screen.getByText(/4 h of working time, because then the money is used up/)).toBeTruthy();
  expect(screen.getByText('$8.00')).toBeTruthy();
  expect(screen.getByText(/enough for 4 long ones/)).toBeTruthy();

  // A plan for other choices cannot be started.
  type('Most trials', '5');
  expect(screen.getByText('This plan belongs to your choices from before')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: /Start the search/ }));
  expect(started).not.toHaveBeenCalled();
  type('Most trials', '10');
  fireEvent.click(screen.getByRole('button', { name: /Start the search/ }));
  await waitFor(() => expect(router.state.location.pathname).toBe(`/training/searches/${SEARCH}`));
  expect(started.mock.calls[0]?.[0]).toEqual({ choices: sent, confirmed: 'sha256:search' });
});

it('says why a search cannot start', async () => {
  const code = 'training.search_too_small';
  playEngine({
    'POST /searches/plan': () => [
      200,
      plan({
        can_start: false,
        problems: [
          {
            code,
            detail: 'A search with one trial makes no sense.',
            next_step: 'Raise the limit.',
          },
        ],
      }),
    ],
  });
  open(`/training/searches/new?project=${PROJECT}&line=${LINE}`);
  await screen.findByLabelText('Learning rate from');
  fireEvent.click(screen.getByRole('button', { name: 'Show the plan' }));
  expect(await screen.findByText(/one trial makes no sense/)).toBeTruthy();
  expect(screen.getByText(/Raise the limit/)).toBeTruthy();
});

it('checks what was entered before it asks the engine', () => {
  const start = startSearch(options, 'today');
  const wrong = (own: Partial<typeof start>) => {
    const values = { ...start, ...own };
    return Object.keys(searchProblems(values, rangesOf(settings, values.ranges)));
  };
  expect(wrong({})).toEqual([]);
  expect(wrong({ hours: '0', money: '-1', trials: '1' })).toEqual(['hours', 'money', 'trials']);
  expect(wrong({ ranges: { [RATE]: { low: '1e-2' } } })).toEqual(['ranges']);
  expect(wrong({ ranges: { [RATE]: { on: false }, 'adapter.rank': { on: false } } })).toEqual([
    'ranges',
  ]);
  const choices = toSearch(start, rangesOf(settings, {}), { projectId: PROJECT, lineId: LINE });
  expect(choices).not.toHaveProperty('most_micros');
});

it('shows all trials, the best one, and that its lead could be chance', async () => {
  const again = vi.fn((_body: unknown): Answer => [200, search({ state: 'running' })]);
  playEngine({
    [`GET /searches/${SEARCH}`]: () => [200, search()],
    [`POST /searches/${SEARCH}/second-seed`]: again,
  });
  const router = open(`/training/searches/${SEARCH}`);
  const table = await screen.findByRole('grid', { name: 'Trials' });
  expect(within(table).getAllByText('Best')).toHaveLength(1);
  expect(within(table).getByText('Ended early, behind the others')).toBeTruthy();
  expect(screen.getByText('These settings could be better only by chance')).toBeTruthy();
  expect(screen.getByText(/from 0.98 to 1.03, with 1.01 in the middle/)).toBeTruthy();
  expect(screen.getByText('$0.50 of at most $2.00')).toBeTruthy();
  expect(screen.getAllByText(/made-up/).length).toBeGreaterThan(0);
  expect(screen.queryByRole('button', { name: 'Pause search' })).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Try them with another seed' }));
  await waitFor(() => expect(again).toHaveBeenCalledOnce());
  fireEvent.click(screen.getByRole('button', { name: 'Launch with these settings' }));
  await waitFor(() => expect(router.state.location.search).toContain(trial(2).run_id));
});

it('pauses, resumes and ends a search', async () => {
  let now = search({ state: 'running', reason: null, code: null });
  const change = (state: SearchDetail['state']) => (): Answer => {
    now = { ...now, state, reason: state === 'paused' ? 'You paused this search.' : null };
    return [200, now];
  };
  playEngine({
    [`GET /searches/${SEARCH}`]: () => [200, now],
    [`POST /searches/${SEARCH}/pause`]: change('paused'),
    [`POST /searches/${SEARCH}/resume`]: change('running'),
    [`POST /searches/${SEARCH}/cancel`]: change('cancelled'),
  });
  open(`/training/searches/${SEARCH}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Pause search' }));
  await screen.findByText('You paused this search.');
  fireEvent.click(screen.getByRole('button', { name: 'Resume search' }));
  await screen.findByRole('button', { name: 'Pause search' });
  fireEvent.click(screen.getByRole('button', { name: 'End search' }));
  const dialog = await screen.findByRole('alertdialog', { name: 'End this search?' });
  await act(async () => {
    fireEvent.click(within(dialog).getByRole('button', { name: 'End search' }));
  });
  await waitFor(() => expect(screen.queryByRole('button', { name: 'End search' })).toBeNull());
});

it('begins the launch form with the settings of a trial', () => {
  const like: RunSettings = {
    parts: [
      {
        method: 'sft',
        dataset_version_id: 'sample-version',
        settings: { ...options.recommendation.stages[0], learning_rate: 7e-5, epochs: 2.5 },
      },
    ],
    adapter: { ...options.recommendation.adapter, rank: 64, alpha: 128, dropout: 0.07 },
    precision: { weights_bits: 4, compute: 'auto' },
    validation: options.recommendation.validation,
    checkpoints: { every_steps: null, every_minutes: 30, keep: 2 },
    seed: 43,
  } as RunSettings;
  const values = valuesLike(startValues(options, 'today'), { model_id: 'sample-model' }, like);
  expect(values).toMatchObject({
    models: ['sample-model'],
    dataset: 'sample-version',
    bits: '4',
    epochs: '2.5',
    learning_rate: '0.00007',
    rank: '64',
    alpha: '128',
    dropout: '7',
    seed: '43',
    preferences: '',
  });
});
