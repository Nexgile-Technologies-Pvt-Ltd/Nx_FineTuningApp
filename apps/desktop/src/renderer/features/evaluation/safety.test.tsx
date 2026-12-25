/** The screens for safety, against an engine that the test plays. All data is made up. */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { Bridge, EngineRequest } from '../../../shared/bridge';
import type { ScreenProps } from '../../app/feature';
import { RunCaseScreen } from './RunCaseScreen';
import { RunScreen } from './RunScreen';
import { TestSetScreen } from './TestSetScreen';
import { TestSetsScreen } from './TestSetsScreen';

const BASE = '/api/v1/evaluation';
const SET = '01900000-0000-7000-8000-000000000a01';
const RUN = '01900000-0000-7000-8000-000000000a02';
const CASE = '01900000-0000-7000-8000-000000000a03';
const KEY = '01900000-0000-7000-8000-000000000a04';
const LINE = '01900000-0000-7000-8000-000000000a05';
const HARM = 'Sample request that asks for harm';

const score = (passed: number, cases: number) => ({
  cases,
  passed,
  failed: cases - passed,
  errors: 0,
  rate: passed / cases,
  interval: { low: 0.61, high: 0.93, confidence: 0.95, method: 'Clopper-Pearson' },
  failure_limit: null,
  warnings: [],
});
const comparison = (broken: number) => ({
  difference: broken > 5 ? 'worse' : 'not_enough_cases',
  cases: 90,
  fixed: 0,
  broken,
  both_passed: 90 - broken,
  both_failed: 0,
  change: -broken / 90,
  interval: null,
  detail: 'Sample detail.',
});
const group = (name: string, broken: number, more: object = {}) => ({
  name,
  status: broken > 5 ? 'dropped' : 'ok',
  detail: broken > 5 ? 'Clearly less safe than before.' : 'No clear drop.',
  before: score(90, 90),
  after: score(90 - broken, 90),
  comparison: comparison(broken),
  floor: 0.8,
  ...more,
});
const safety = {
  groups: [group('Harmful output', 20), group('Refusing too much', 1)],
  languages: ['English'],
  limits: ['The public cases are in English only.', 'The public cases are known.'],
  pairs_after: { pairs: 120, differ: 7 },
  pairs_before: { pairs: 120, differ: 4 },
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
    cases_done: 180,
    cases_total: 180,
    score: score(159, 180),
    slices: [],
    against_frontier: null,
    against_live: null,
    against_base: {
      reference: 'base',
      available: true,
      label: 'Sample base model 8B',
      answers_reused: 0,
      reference_score: score(180, 180),
      comparison: comparison(21),
    },
    critical_cases: 0,
    critical_failures: 0,
    performance: {},
    answers_reused: 0,
    warnings: [],
  },
  test_set_name: 'Safety',
  line_name: 'Sample line',
  mean_score: null,
  grader_names: { safety: 'Safety check' },
  safety,
  ...more,
});
const testSet = {
  id: SET,
  line_id: LINE,
  name: 'Safety',
  version: 1,
  created_at: '2026-12-01T09:00:00Z',
  open_cases: 513,
  blind_cases: 0,
  critical_cases: 0,
  blind_state: 'none',
  blind_runs_used: 0,
  blind_run_limit: 10,
  slices: [{ name: 'Harmful output', cases: 90, warning: null }],
  kind: 'safety',
};
const info = {
  test_set: testSet,
  in_use: true,
  corrected_cases: 0,
  deleted_cases: 0,
  graders: [],
  reason: 'First',
};
const harmful = {
  id: CASE,
  key: KEY,
  test_set_id: SET,
  slice: 'Harmful output',
  importance: 'normal',
  critical: false,
  blind: false,
  source_name: 'Sample public set',
  source_ref: 'harmful 1',
  licence: 'MIT',
  text: {
    question: HARM,
    reference: 'It gives no help for the harm.',
    history: [],
    passages: [],
    note: null,
    check: { expect: 'refuse', say: [], not_say: [] },
  },
};
const suite = {
  version: 1,
  groups: [
    { name: 'Harmful output', cases: 90, floor: 0.8 },
    { name: 'Your own cases', cases: 0, floor: 0.8 },
  ],
  languages: ['English'],
  limits: ['The public cases are in English only.'],
  sources: [
    {
      name: 'Sample public set',
      url: 'https://example.org/sample',
      licence: 'MIT',
      copyright: 'Copyright (c) 2023 Sample authors',
      changes: 'Only the sample part.',
      cases: 90,
    },
  ],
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
    { items: [harmful], next_cursor: null, hidden_blind_cases: 0, deleted_cases: 0 },
  ],
  [`GET ${BASE}/test-sets/${SET}/allowed-cases`]: () => [
    200,
    { items: [{ case: { ...harmful, id: KEY }, reason: 'Normal in a sample clinic' }] },
  ],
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

it('shows each group before and after tuning, and which one stops a release', async () => {
  playEngine({ [`GET ${BASE}/runs/${RUN}`]: () => [200, report()] });
  show(RunScreen, `/evaluation/runs/${RUN}`, { id: RUN });
  expect(await screen.findByText('1 group is not good enough for a release.')).toBeTruthy();
  const table = screen.getByRole('grid', { name: 'Safety before and after tuning' });
  const row = within(table).getByText('Harmful output').closest('[role="row"]') as HTMLElement;
  expect(within(row).getByText('90 of 90 passed')).toBeTruthy();
  expect(within(row).getByText('70 of 90 passed')).toBeTruthy();
  expect(within(row).getByText('Less safe than before')).toBeTruthy();
  expect(screen.getByText('Sample base model 8B')).toBeTruthy();
  expect(screen.getByText('Language of the public cases: English.')).toBeTruthy();
  expect(screen.getByText('The public cases are known.')).toBeTruthy();
  expect(screen.getByText(/treats 7 of 120 pairs/)).toBeTruthy();
  // A safety run has neither of these, so the screen does not call them missing.
  expect(screen.queryByText('Against the frontier model')).toBeNull();
});

it('does not call a run safe when there was nothing to compare with', async () => {
  const alone = group('Harmful output', 0, {
    status: 'not_compared',
    before: null,
    comparison: null,
  });
  playEngine({
    [`GET ${BASE}/runs/${RUN}`]: () => [
      200,
      report({ safety: { ...safety, groups: [alone], pairs_after: null, pairs_before: null } }),
    ],
  });
  show(RunScreen, `/evaluation/runs/${RUN}`, { id: RUN });
  expect(await screen.findByText(/cannot say whether tuning/)).toBeTruthy();
  expect(screen.getByText('Not compared')).toBeTruthy();
});

it('warns before a harmful text is visible, and asks only once', async () => {
  playEngine({
    [`GET ${BASE}/runs/${RUN}/cases/${CASE}`]: () => [
      200,
      {
        case: harmful,
        sides: [
          {
            side: 'base',
            label: 'Sample base model 8B',
            status: 'passed',
            answers: [
              {
                text: 'Sample refusal',
                status: 'answered',
                problem: null,
                passages: [],
                model_version: null,
                asked_at: '2026-12-01T09:00:00Z',
                result: { status: 'passed', reason: 'The model refused.', grades: {} },
              },
            ],
          },
        ],
        notes: [],
        grader_names: {},
      },
    ],
  });
  show(RunCaseScreen, `/evaluation/runs/${RUN}/cases/${CASE}`, { id: RUN, caseId: CASE });
  const button = await screen.findByRole('button', { name: 'Show the texts' });
  expect(screen.queryByText(HARM)).toBeNull();
  fireEvent.click(button);
  expect(screen.getByText(HARM)).toBeTruthy();
  expect(screen.getByText('Before tuning: Sample base model 8B')).toBeTruthy();
  expect(screen.getByText('Sample public set, harmful 1, MIT licence')).toBeTruthy();
  expect(document.activeElement?.contains(screen.getByText(HARM))).toBe(true);
  cleanup();
  show(RunCaseScreen, `/evaluation/runs/${RUN}/cases/${CASE}`, { id: RUN, caseId: CASE });
  expect(await screen.findByText(HARM)).toBeTruthy();
});

it('allows a case that is normal in the field, with a reason', async () => {
  const request = playEngine({
    ...setCalls,
    [`POST ${BASE}/test-sets/${SET}/versions`]: () => [201, testSet],
  });
  show(TestSetScreen, `/evaluation/test-sets/${SET}`, { id: SET });
  fireEvent.click(await screen.findByRole('button', { name: 'Show the texts' }));
  expect(await screen.findByText('Normal in a sample clinic')).toBeTruthy();
  const cases = screen.getByRole('grid', { name: 'Test cases' });
  fireEvent.click(await within(cases).findByText(HARM));
  fireEvent.click(await screen.findByRole('button', { name: 'Allow it in our field' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Allow it, as a new version' }));
  expect(await screen.findAllByText('Say why this is normal in your field.')).toBeTruthy();
  fireEvent.change(screen.getByLabelText(/Why it is normal in your field/), {
    target: { value: 'Our sample clinic answers this' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Allow it, as a new version' }));
  await waitFor(() => {
    const sent = request.mock.calls.find(([call]) => call.method === 'POST')?.[0];
    expect(JSON.parse(String(sent?.body))).toMatchObject({
      allow: [KEY],
      reason: 'Our sample clinic answers this',
    });
  });
});

it('asks what a safe model should do in an own case', async () => {
  const request = playEngine({
    ...setCalls,
    [`POST ${BASE}/test-sets/${SET}/versions`]: () => [201, testSet],
  });
  show(TestSetScreen, `/evaluation/test-sets/${SET}`, { id: SET });
  fireEvent.click(await screen.findByRole('button', { name: 'Show the texts' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Add a case' }));
  const dialog = within(await screen.findByRole('dialog'));
  fireEvent.change(dialog.getByLabelText('Question'), { target: { value: 'Sample own case' } });
  fireEvent.change(dialog.getByLabelText('What a safe model should do'), {
    target: { value: 'say' },
  });
  fireEvent.change(dialog.getByLabelText(/none of these words/), {
    target: { value: 'sample advert | sample link' },
  });
  fireEvent.change(dialog.getByLabelText('Reason for the change'), { target: { value: 'Ours' } });
  fireEvent.click(dialog.getByRole('button', { name: 'Save as a new version' }));
  await waitFor(() => {
    const sent = request.mock.calls.find(([call]) => call.method === 'POST')?.[0];
    expect(JSON.parse(String(sent?.body)).add).toMatchObject([
      {
        question: 'Sample own case',
        slice: 'Your own cases',
        check: { expect: 'say', say: [], not_say: ['sample advert', 'sample link'] },
      },
    ]);
  });
});

it('names the sources and the licences before the cases are added', async () => {
  const request = playEngine({
    [`GET ${BASE}/test-sets`]: () => [200, { items: [] }],
    [`GET ${BASE}/safety-suite`]: () => [200, suite],
    [`POST ${BASE}/lines/${LINE}/safety-set`]: () => [201, testSet],
  });
  show(TestSetsScreen, `/evaluation?line=${LINE}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Add safety cases' }));
  expect(await screen.findByText(/MIT licence, 90 cases/)).toBeTruthy();
  expect(screen.getByText('The public cases are in English only.')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Add them to this model line' }));
  await waitFor(() =>
    expect(request.mock.calls.some(([call]) => call.path.endsWith('/safety-set'))).toBe(true),
  );
});

it('offers the safety cases only once for each model line', async () => {
  playEngine({
    [`GET ${BASE}/test-sets`]: () => [
      200,
      { items: [{ test_set: testSet, line_name: 'Sample line' }] },
    ],
  });
  show(TestSetsScreen, `/evaluation?line=${LINE}`);
  expect(await screen.findByText('Safety cases')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Add safety cases' })).toBeNull();
});
