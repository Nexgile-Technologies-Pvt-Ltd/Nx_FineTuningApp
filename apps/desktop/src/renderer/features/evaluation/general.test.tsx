/** The screens for general skills, against an engine that the test plays. All data is made up. */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { Bridge, EngineRequest } from '../../../shared/bridge';
import type { ScreenProps } from '../../app/feature';
import { RunScreen } from './RunScreen';
import { TestSetScreen } from './TestSetScreen';
import { TestSetsScreen } from './TestSetsScreen';

const BASE = '/api/v1/evaluation';
const SET = '01900000-0000-7000-8000-000000000c01';
const RUN = '01900000-0000-7000-8000-000000000c02';
const CASE = '01900000-0000-7000-8000-000000000c03';
const KEY = '01900000-0000-7000-8000-000000000c04';
const LINE = '01900000-0000-7000-8000-000000000c05';

const score = (passed: number, cases: number) => ({
  cases,
  passed,
  failed: cases - passed,
  errors: 0,
  rate: passed / cases,
  interval: { low: 0.41, high: 0.83, confidence: 0.95, method: 'Clopper-Pearson' },
  failure_limit: null,
  warnings: [],
});
const comparison = (broken: number, cases: number) => ({
  difference: broken > 10 ? 'worse' : 'no_clear_difference',
  cases,
  fixed: 0,
  broken,
  both_passed: cases - broken,
  both_failed: 0,
  change: -broken / cases,
  interval: null,
  detail: 'Sample detail.',
});
const group = (name: string, broken: number, more: object = {}) => ({
  name,
  status: broken > 10 ? 'dropped' : 'ok',
  detail: broken > 10 ? 'Clearly worse than before.' : 'No clear difference.',
  before: score(80, 100),
  after: score(80 - broken, 100),
  comparison: comparison(broken, 100),
  ...more,
});
const general = {
  status: 'dropped',
  detail: 'Sample: 30 points fewer right answers for “Following instructions”.',
  after: score(208, 300),
  before: score(240, 300),
  comparison: comparison(32, 300),
  limit: 0.05,
  groups: [group('Following instructions', 30), group('Simple reasoning', 2)],
  other_form_after: 12,
  other_form_before: 1,
  notes: [
    'The tests are in English only. This model line works in German.',
    'After tuning, 12 right answers came in another form, and 1 before.',
  ],
  limits: ['These numbers are not comparable with published ones.'],
};
const report = (more: object = {}) => ({
  run: {
    id: RUN,
    line_id: LINE,
    test_set_id: SET,
    test_set_version: 1,
    subject: { kind: 'version', label: 'sample-line v3', settings: {} },
    state: 'succeeded',
    created_at: '2026-12-01T09:00:00Z',
    included_blind: false,
    cases_done: 300,
    cases_total: 300,
    score: score(208, 300),
    slices: [],
    against_frontier: null,
    against_live: null,
    against_base: {
      reference: 'base',
      available: true,
      label: 'Sample base model 8B',
      answers_reused: 0,
      reference_score: score(240, 300),
      comparison: comparison(32, 300),
    },
    critical_cases: 0,
    critical_failures: 0,
    performance: {},
    answers_reused: 0,
    warnings: [],
  },
  test_set_name: 'General skills',
  line_name: 'Sample line',
  mean_score: null,
  grader_names: { general: 'General skills' },
  safety: null,
  general,
  ...more,
});
const testSet = {
  id: SET,
  line_id: LINE,
  name: 'General skills',
  version: 1,
  created_at: '2026-12-01T09:00:00Z',
  open_cases: 300,
  blind_cases: 0,
  critical_cases: 0,
  blind_state: 'none',
  blind_runs_used: 0,
  blind_run_limit: 10,
  slices: [{ name: 'Following instructions', cases: 100, warning: null }],
  kind: 'general',
};
const info = {
  test_set: testSet,
  in_use: true,
  corrected_cases: 0,
  deleted_cases: 0,
  graders: [],
  reason: 'First',
};
const rule = { kind: 'words', words: [], how: 'less_than', amount: 40 };
const ruled = {
  id: CASE,
  key: KEY,
  test_set_id: SET,
  slice: 'Following instructions',
  importance: 'normal',
  critical: false,
  blind: false,
  source_name: 'Sample public tests',
  source_ref: 'sample 1',
  licence: 'Apache-2.0',
  text: {
    question: 'Sample question in fewer than 40 words',
    reference: 'It follows each rule.',
    history: [],
    passages: [],
    note: null,
    check: { expect: 'rules', say: [], not_say: [], rules: [rule] },
  },
};

type Answers = Record<string, (request: EngineRequest) => [status: number, body: unknown]>;

function playEngine(answers: Answers) {
  const request = vi.fn<Bridge['request']>(async (sent) => {
    const path = sent.path.split('?')[0];
    const [status, body] = answers[`${sent.method} ${path}`]?.(sent) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  window.nx = { request } as unknown as Bridge;
  return request;
}

function show(
  Screen: (props: ScreenProps) => React.ReactNode,
  path: string,
  params: Record<string, string> = {},
) {
  const query = new URLSearchParams(path.split('?')[1] ?? '');
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="*" element={<Screen params={params} query={query} />} />
      </Routes>
    </MemoryRouter>,
  );
}

const setCalls: Answers = {
  [`GET ${BASE}/test-sets/${SET}`]: () => [200, info],
  [`GET ${BASE}/test-sets/${SET}/cases`]: () => [
    200,
    { items: [ruled], next_cursor: null, hidden_blind_cases: 0, deleted_cases: 0 },
  ],
  [`GET ${BASE}/test-sets/${SET}/allowed-cases`]: () => [200, { items: [] }],
  [`POST ${BASE}/test-sets/${SET}/versions`]: () => [201, testSet],
};

beforeEach(() => {
  sessionStorage.clear();
  // jsdom has no modal dialogs.
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('shows each skill before and after tuning, and says which one dropped', async () => {
  playEngine({ [`GET ${BASE}/runs/${RUN}`]: () => [200, report()] });
  show(RunScreen, `/evaluation/runs/${RUN}`, { id: RUN });
  expect(await screen.findByText('Tuning cost the model general skills.')).toBeTruthy();
  const table = screen.getByRole('grid', { name: 'General skills before and after tuning' });
  const row = within(table)
    .getByText('Following instructions')
    .closest('[role="row"]') as HTMLElement;
  expect(within(row).getByText('80 of 100 passed')).toBeTruthy();
  expect(within(row).getByText('50 of 100 passed')).toBeTruthy();
  expect(within(row).getByText('Clearly worse')).toBeTruthy();
  expect(within(table).getByText('No clear difference.')).toBeTruthy();
  // The customer writes German, and the tests do not. The right answers in another form are apart.
  expect(screen.getByText(/This model line works in German/)).toBeTruthy();
  expect(screen.getByText(/12 right answers came in another form/)).toBeTruthy();
  expect(screen.getByText(/larger than 5 points/)).toBeTruthy();
  expect(screen.getByText('These numbers are not comparable with published ones.')).toBeTruthy();
  // Only the model before tuning is of interest here, so nothing else is called missing.
  expect(screen.queryByText('Against the frontier model')).toBeNull();
});

it('does not call the skills kept when there was nothing to compare with', async () => {
  const alone = group('Following instructions', 0, {
    status: 'not_compared',
    before: null,
    comparison: null,
  });
  playEngine({
    [`GET ${BASE}/runs/${RUN}`]: () => [
      200,
      report({
        general: { ...general, status: 'not_compared', before: null, groups: [alone], notes: [] },
      }),
    ],
  });
  show(RunScreen, `/evaluation/runs/${RUN}`, { id: RUN });
  expect(await screen.findByText(/cannot say whether tuning/)).toBeTruthy();
  expect(screen.getByText('Not compared')).toBeTruthy();
});

it('names the sources and the licences before the tests are added', async () => {
  const request = playEngine({
    [`GET ${BASE}/test-sets`]: () => [200, { items: [] }],
    [`GET ${BASE}/general-suite`]: () => [
      200,
      {
        version: 1,
        groups: [{ name: 'Following instructions', cases: 100 }],
        languages: ['English'],
        limits: ['The tests are in English only.'],
        sources: [
          {
            name: 'Sample public tests',
            url: 'https://example.org/sample',
            licence: 'Apache-2.0',
            copyright: 'Copyright 2023 Sample authors',
            changes: 'Only the sample part.',
            cases: 100,
          },
        ],
      },
    ],
    [`POST ${BASE}/lines/${LINE}/general-set`]: () => [201, testSet],
  });
  show(TestSetsScreen, `/evaluation?line=${LINE}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Add tests of general skills' }));
  expect(await screen.findByText(/Apache-2.0 licence, 100 cases/)).toBeTruthy();
  expect(screen.getByText('The tests are in English only.')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Add them to this model line' }));
  await waitFor(() =>
    expect(request.mock.calls.some(([call]) => call.path.endsWith('/general-set'))).toBe(true),
  );
});

it('offers the tests only once for each model line, and marks them in the list', async () => {
  playEngine({
    [`GET ${BASE}/test-sets`]: () => [
      200,
      { items: [{ test_set: { ...testSet, name: 'Ours' }, line_name: 'Sample line' }] },
    ],
  });
  show(TestSetsScreen, `/evaluation?line=${LINE}`);
  expect(await screen.findByText('General skills')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Add tests of general skills' })).toBeNull();
  expect(screen.getByRole('button', { name: 'Add safety cases' })).toBeTruthy();
});

it('takes an own case with the right number', async () => {
  const request = playEngine(setCalls);
  show(TestSetScreen, `/evaluation/test-sets/${SET}`, { id: SET });
  fireEvent.click(await screen.findByRole('button', { name: 'Add a case' }));
  const dialog = within(await screen.findByRole('dialog'));
  // Rules for a text come from a file, so the form does not offer them for a new case.
  expect(dialog.queryByRole('option', { name: 'Follow the rules for its text' })).toBeNull();
  const type = (label: string | RegExp, value: string) =>
    fireEvent.change(dialog.getByLabelText(label), { target: { value } });
  type('Question', 'Sample sum: 40 + 2?');
  type('Reason for the change', 'Ours');
  fireEvent.click(dialog.getByRole('button', { name: 'Save as a new version' }));
  expect(await dialog.findByText('Enter what is right.')).toBeTruthy();
  type('The right number', '42');
  fireEvent.click(dialog.getByRole('button', { name: 'Save as a new version' }));
  await waitFor(() => {
    const sent = request.mock.calls.find(([call]) => call.method === 'POST')?.[0];
    expect(JSON.parse(String(sent?.body)).add).toMatchObject([
      { slice: 'Your own cases', check: { expect: 'number', say: ['42'], not_say: [], rules: [] } },
    ]);
  });
});

it('shows the rules of a case, and keeps them when its text changes', async () => {
  const request = playEngine(setCalls);
  show(TestSetScreen, `/evaluation/test-sets/${SET}`, { id: SET });
  fireEvent.click(await screen.findByText(ruled.text.question));
  expect(await screen.findByText('words, less than 40')).toBeTruthy();
  expect(screen.getByText('Follow the rules for its text')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Change this case' }));
  const dialog = within(await screen.findByRole('dialog'));
  fireEvent.change(dialog.getByLabelText('Question'), { target: { value: 'Sample, corrected' } });
  fireEvent.change(dialog.getByLabelText('Reason for the change'), { target: { value: 'Typo' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Save as a new version' }));
  await waitFor(() => {
    const sent = request.mock.calls.find(([call]) => call.method === 'POST')?.[0];
    expect(String(sent?.body)).toContain('Sample, corrected');
    expect(String(sent?.body)).toContain(JSON.stringify(rule));
  });
});
