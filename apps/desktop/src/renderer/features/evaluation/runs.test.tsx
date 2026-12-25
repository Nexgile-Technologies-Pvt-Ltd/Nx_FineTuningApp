/** The screens for runs, against an engine that the test plays. All data is made up. */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { Bridge, EngineRequest } from '../../../shared/bridge';
import type { ScreenProps } from '../../app/feature';
import { NewRunDialog } from './NewRunDialog';
import { RunCaseScreen } from './RunCaseScreen';
import { RunScreen } from './RunScreen';
import { RunsScreen } from './RunsScreen';
import type { VersionInfo } from './data';

const BASE = '/api/v1/evaluation';
const LINE = '01900000-0000-7000-8000-000000000011';
const SET = '01900000-0000-7000-8000-000000000901';
const RUN = '01900000-0000-7000-8000-000000000a01';
const CASE = '01900000-0000-7000-8000-000000000911';
const DOCUMENT = '01900000-0000-7000-8000-000000000101';
const CASE_PATH = `${BASE}/runs/${RUN}/cases/${CASE}`;

const interval = { low: 0.881, high: 0.992, confidence: 0.95, method: 'Clopper-Pearson' };
const score = {
  cases: 50,
  passed: 48,
  failed: 1,
  errors: 1,
  rate: 0.96,
  interval,
  failure_limit: 0.121,
  warnings: ['1 case ended without a grade. They count as not passed.'],
};
const comparison = {
  difference: 'better',
  cases: 50,
  fixed: 9,
  broken: 1,
  both_passed: 39,
  both_failed: 1,
  change: 0.16,
  interval,
  detail: 'Better than the frontier model: 9 of 50 cases got better and 1 got worse.',
};
const finished = {
  id: RUN,
  line_id: LINE,
  test_set_id: SET,
  test_set_version: 2,
  subject: {
    kind: 'version',
    label: 'sample-line v3',
    version_id: '01900000-0000-7000-8000-000000000b01',
    model_id: null,
    prompt: null,
    passage_provider: null,
    settings: { temperature: 0, max_output_tokens: 1024, seed: 0, repeats: 3 },
  },
  state: 'succeeded',
  included_blind: true,
  created_at: '2026-12-01T09:00:00Z',
  cases_done: 50,
  cases_total: 50,
  failure_reason: null,
  score,
  blind_score: { ...score, cases: 10, passed: 9 },
  slices: [
    {
      name: 'Motor',
      score,
      enough_cases: true,
      against_frontier: comparison,
      against_live: null,
    },
    {
      name: 'Travel',
      score: { ...score, cases: 5, passed: 5, failed: 0, errors: 0, rate: 1 },
      enough_cases: false,
      against_frontier: { ...comparison, difference: 'not_enough_cases' },
      against_live: null,
    },
  ],
  against_frontier: {
    reference: 'frontier',
    available: true,
    label: 'Sample frontier model',
    model_version: 'sample-frontier-2026-11',
    answered_from: '2026-11-30T08:00:00Z',
    answered_until: '2026-11-30T08:10:00Z',
    answers_reused: 50,
    reference_score: { ...score, passed: 40, rate: 0.8 },
    comparison,
  },
  against_live: {
    reference: 'live',
    available: false,
    unavailable_reason: 'There is no live version yet.',
    answers_reused: 0,
  },
  critical_cases: 4,
  critical_failures: 1,
  performance: { latency_p50_ms: 420, latency_p95_ms: 1900 },
  answers_reused: 0,
  warnings: ['sample-line v3: these are made-up sample answers, and not from a real model.'],
};
const running = {
  ...finished,
  state: 'running',
  cases_done: 20,
  score: null,
  blind_score: null,
  slices: [],
  against_frontier: null,
  against_live: null,
  warnings: [],
};
const report = (run: object) => ({
  run,
  test_set_name: 'Sample cases',
  line_name: 'Sample line',
  mean_score: null,
  grader_names: { exact: 'Same text', judge: 'AI judge' },
});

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

/** Shows the address, so that a test can see where a link or a filter went. */
function Address() {
  const { pathname, search } = useLocation();
  return <output data-testid="address">{pathname + search}</output>;
}

function show(
  Screen: (props: ScreenProps) => React.ReactNode,
  path: string,
  params: Record<string, string> = {},
) {
  const query = new URLSearchParams(path.split('?')[1] ?? '');
  render(
    <MemoryRouter initialEntries={[path]}>
      <Address />
      <Routes>
        <Route path="*" element={<Screen params={params} query={query} />} />
      </Routes>
    </MemoryRouter>,
  );
}

const address = () => screen.getByTestId('address').textContent;
const paths = (request: ReturnType<typeof playEngine>) =>
  request.mock.calls.map(([sent]) => `${sent.method} ${sent.path}`);

beforeEach(() => {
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
  vi.useRealTimers();
  window.nx = undefined;
});

it('shows the three results apart, and says why one is not available', async () => {
  playEngine({ [`GET ${BASE}/runs/${RUN}`]: () => [200, report(finished)] });
  show(RunScreen, `/evaluation/runs/${RUN}`, { id: RUN });

  const truth = await screen.findByRole('region', { name: 'Against the source truth' });
  expect(truth.textContent).toContain('96%');
  expect(truth.textContent).toContain('48 of 50 passed');
  expect(truth.textContent).toContain('Between 88.1% and 99.2%, with 95% confidence');
  // Even a good result allows for mistakes, so the limit is always named.
  expect(truth.textContent).toContain('can still be up to 12.1%');
  expect(truth.textContent).toContain('1 of 4 critical cases did not pass');
  expect(truth.textContent).toContain('1 case without a result, counted as not passed');

  const frontier = screen.getByRole('region', { name: 'Against the frontier model' });
  expect(frontier.textContent).toContain('Better');
  expect(frontier.textContent).toContain('sample-frontier-2026-11');
  expect(frontier.textContent).toContain('50 of its answers were stored by an earlier run');
  // The mistakes of the reference are its own, and show in its own result.
  expect(frontier.textContent).toContain('80%, 40 of 50 passed');

  const live = screen.getByRole('region', { name: 'Against the live version' });
  expect(live.textContent).toContain('Not available');
  expect(live.textContent).toContain('There is no live version yet.');

  expect(screen.getByText(/made-up sample answers/)).toBeTruthy();
  const small = screen.getByRole('row', { name: /Travel/ });
  expect(within(small).getAllByText('Not enough cases')).toHaveLength(2);
});

it('follows a run until it has finished', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let state: object = running;
  playEngine({ [`GET ${BASE}/runs/${RUN}`]: () => [200, report(state)] });
  show(RunScreen, `/evaluation/runs/${RUN}`, { id: RUN });
  expect(await screen.findByText('20 of 50')).toBeTruthy();
  expect(screen.queryByText('Against the source truth')).toBeNull();
  state = finished;
  await vi.advanceTimersByTimeAsync(2_500);
  expect(await screen.findByText('Against the source truth')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Pause' })).toBeNull();
});

it('pauses a run and goes on with it, and asks before it cancels', async () => {
  let state = 'running';
  const change = (next: string) => (): [number, unknown] => {
    state = next;
    return [200, { ...running, state }];
  };
  const reason = 'The outside provider has no money left. Fill it up, then go on.';
  const request = playEngine({
    [`GET ${BASE}/runs/${RUN}`]: () => [
      200,
      report({ ...running, state, failure_reason: state === 'paused' ? reason : null }),
    ],
    [`POST ${BASE}/runs/${RUN}/pause`]: change('paused'),
    [`POST ${BASE}/runs/${RUN}/resume`]: change('running'),
    [`POST ${BASE}/runs/${RUN}/cancel`]: change('cancelled'),
  });
  show(RunScreen, `/evaluation/runs/${RUN}`, { id: RUN });
  fireEvent.click(await screen.findByRole('button', { name: 'Pause' }));
  // The reason for the pause is in words that say what to do.
  expect(await screen.findByText(reason)).toBeTruthy();
  fireEvent.click(await screen.findByRole('button', { name: 'Go on' }));
  await screen.findByRole('button', { name: 'Pause' });

  fireEvent.click(screen.getByRole('button', { name: 'Cancel the run' }));
  const asked = screen.getByRole('alertdialog', { name: 'Cancel this run?' });
  expect(paths(request)).not.toContain(`POST ${BASE}/runs/${RUN}/cancel`);
  fireEvent.click(within(asked).getByRole('button', { name: 'Cancel the run' }));
  expect(await screen.findByText('Cancelled')).toBeTruthy();
});

const choices = {
  versions: [
    { version_id: '01900000-0000-7000-8000-000000000b01', name: 'v3', status: 'candidate' },
  ],
  models: [
    { model_id: 'sample-open-student', name: 'Sample student', hosted: false },
    { model_id: 'sample-frontier', name: 'Sample frontier', hosted: true },
  ],
  frontier: { line_id: LINE, frontier_model_id: null, frontier_prompt: null },
};
const info = (more: object = {}) =>
  ({
    test_set: {
      id: SET,
      line_id: LINE,
      name: 'Sample cases',
      version: 2,
      blind_state: 'blind',
      blind_cases: 10,
      blind_runs_used: 3,
      blind_run_limit: 10,
      ...more,
    },
  }) as unknown as VersionInfo;

function showNewRun(more: object = {}) {
  const started = vi.fn();
  render(<NewRunDialog open info={info(more)} onClose={() => undefined} onStarted={started} />);
  return started;
}

it('starts a run without the blind part unless someone asks for it', async () => {
  let losses = 1;
  const request = playEngine({
    [`GET ${BASE}/lines/${LINE}`]: () => [200, choices],
    [`POST ${BASE}/runs`]: () => (losses-- > 0 ? [503, {}] : [202, running]),
  });
  const started = showNewRun();
  const start = await screen.findByRole('button', { name: 'Start the run' });
  expect(screen.getByText(/7 of 10 such runs are left/)).toBeTruthy();
  fireEvent.click(start);
  await waitFor(() =>
    expect(request.mock.calls.filter(([s]) => s.method === 'POST')).toHaveLength(1),
  );
  await waitFor(() => expect(start.getAttribute('aria-busy')).not.toBe('true'));
  fireEvent.click(start);
  await waitFor(() => expect(started).toHaveBeenCalledWith(RUN));
  const bodies = request.mock.calls
    .filter(([sent]) => sent.method === 'POST')
    .map(([sent]) => JSON.parse(sent.body ?? ''));
  expect(bodies[0]).toMatchObject({
    test_set_id: SET,
    test_set_version: 2,
    include_blind: false,
    subject: { version_id: choices.versions[0]?.version_id, repeats: 1 },
  });
  // After a lost answer the same key goes out again, so no second run starts.
  expect(bodies[1].idempotency_key).toBe(bodies[0].idempotency_key);
});

it('does not offer the blind part when its runs are used up', async () => {
  playEngine({ [`GET ${BASE}/lines/${LINE}`]: () => [200, choices] });
  showNewRun({ blind_runs_used: 10 });
  expect(await screen.findByText(/used in 10 runs, and 10 are allowed/)).toBeTruthy();
  expect(screen.queryByRole('checkbox', { name: 'Use the blind part too' })).toBeNull();
});

it('chooses the frontier model on the way', async () => {
  let frontier: string | null = null;
  const request = playEngine({
    [`GET ${BASE}/lines/${LINE}`]: () => [
      200,
      { ...choices, frontier: { ...choices.frontier, frontier_model_id: frontier } },
    ],
    [`PUT ${BASE}/lines/${LINE}/frontier`]: (sent) => {
      frontier = JSON.parse(sent.body ?? '').model_id;
      return [200, { ...choices.frontier, frontier_model_id: frontier }];
    },
  });
  showNewRun();
  expect(await screen.findByText(/No frontier model is chosen/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Choose a frontier model' }));
  const dialog = screen.getByRole('dialog', { name: 'Frontier model to compare with' });
  fireEvent.change(within(dialog).getByRole('combobox', { name: 'Model' }), {
    target: { value: 'sample-frontier' },
  });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
  expect(await screen.findByRole('button', { name: 'Change the frontier model' })).toBeTruthy();
  expect(paths(request)).toContain(`PUT ${BASE}/lines/${LINE}/frontier`);
});

const entry = {
  case_id: CASE,
  question: 'What is the sample limit?',
  slice: 'Motor',
  importance: 'high',
  critical: true,
  results: { subject: 'failed', frontier: 'passed' },
  disagree: false,
};

it('keeps the filters of the cases in the address', async () => {
  const request = playEngine({
    [`GET ${BASE}/runs/${RUN}`]: () => [200, report(finished)],
    [`GET ${BASE}/runs/${RUN}/cases`]: () => [
      200,
      { items: [entry], next_cursor: null, total: 1, hidden_blind_cases: 10, deleted_cases: 1 },
    ],
  });
  show(RunScreen, `/evaluation/runs/${RUN}?tab=cases&view=not_passed`, { id: RUN });
  expect(await screen.findByText(/10 blind cases are in the totals above/)).toBeTruthy();
  expect(screen.getByText(/The text of 1 case was deleted for good.*still count/)).toBeTruthy();
  expect(paths(request).at(-1)).toContain('view=not_passed');
  // There is no live version, so nothing can be broken since then.
  expect(screen.queryByRole('option', { name: 'Broken since the live version' })).toBeNull();
  fireEvent.change(screen.getByRole('combobox', { name: 'Category' }), {
    target: { value: 'Travel' },
  });
  await waitFor(() => expect(address()).toContain('view=not_passed&slice=Travel'));
  await waitFor(() => expect(paths(request).at(-1)).toContain('slice=Travel'));
  fireEvent.change(screen.getByRole('combobox', { name: 'Grader' }), {
    target: { value: 'judge' },
  });
  fireEvent.change(screen.getByRole('combobox', { name: 'Order' }), {
    target: { value: 'result' },
  });
  await waitFor(() => expect(paths(request).at(-1)).toMatch(/order=result.*grader=judge/));
  expect(address()).toContain('view=not_passed&slice=Travel&grader=judge&order=result');
});

it('lists the runs of a line, or asks for a line', async () => {
  playEngine({
    [`GET ${BASE}/runs`]: () => [200, { items: [report(finished)], next_cursor: null }],
  });
  show(RunsScreen, `/evaluation/runs?line=${LINE}`);
  const row = await screen.findByRole('row', { name: /sample-line v3/ });
  expect(row.textContent).toContain('96% of 50');
  expect(row.textContent).toContain('Not available');
  cleanup();
  show(RunsScreen, '/evaluation/runs');
  expect(screen.getByText('Choose a model line first')).toBeTruthy();
});

const grade = (status: string, reason: string) => ({
  status,
  reason,
  disagree: false,
  grades: { exact: { status, reason, score: status === 'passed' ? 1 : 0, suggestion: null } },
});
const detail = {
  case: {
    id: CASE,
    key: CASE,
    test_set_id: SET,
    text: {
      question: 'What is the sample limit?',
      reference: '1,000 EUR',
      history: [],
      passages: [
        {
          text: 'The sample limit is 1,000 EUR.',
          document_name: 'Sample guide.pdf',
          document_id: DOCUMENT,
          document_version: '2',
          page: 4,
          heading: 'Limits',
        },
      ],
    },
    slice: 'Motor',
    critical: true,
    blind: false,
  },
  sides: [
    {
      side: 'subject',
      label: 'sample-line v3',
      status: 'failed',
      answers: [
        {
          text: '<b>2,000 EUR</b>',
          status: 'complete',
          problem: null,
          passages: [],
          model_version: 'sha256:aa',
          asked_at: '2026-12-01T09:00:00Z',
          result: grade('failed', 'The answer is not the right one.'),
        },
      ],
    },
    {
      side: 'frontier',
      label: 'Sample frontier model',
      status: 'passed',
      answers: [
        {
          text: '1,000 EUR',
          status: 'complete',
          problem: null,
          passages: [],
          model_version: null,
          asked_at: '2026-11-30T08:00:00Z',
          result: grade('passed', 'Exactly the right answer.'),
        },
      ],
    },
  ],
  grader_names: { exact: 'Same text' },
  notes: [],
};

it('shows the answers side by side as plain text, and the way back to the same list', async () => {
  playEngine({ [`GET ${BASE}/runs/${RUN}/cases/${CASE}`]: () => [200, detail] });
  show(RunCaseScreen, `/evaluation/runs/${RUN}/cases/${CASE}?view=not_passed`, {
    id: RUN,
    caseId: CASE,
  });
  const ours = await screen.findByRole('region', { name: 'This model: sample-line v3' });
  // A model can write anything, so its answer is never read as HTML.
  expect(within(ours).getByText('<b>2,000 EUR</b>')).toBeTruthy();
  expect(ours.textContent).toContain('The answer is not the right one.');
  expect(
    screen.getByRole('region', { name: 'Frontier model: Sample frontier model' }),
  ).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Cases of this run' }).getAttribute('href')).toBe(
    `/evaluation/runs/${RUN}?view=not_passed&tab=cases`,
  );
});

const showCase = () =>
  show(RunCaseScreen, `/evaluation/runs/${RUN}/cases/${CASE}`, { id: RUN, caseId: CASE });

it('marks the words that differ, and the marks can be turned off', async () => {
  playEngine({ [`GET ${CASE_PATH}`]: () => [200, detail] });
  showCase();
  const theirs = await screen.findByRole('region', {
    name: 'Frontier model: Sample frontier model',
  });
  expect([...theirs.querySelectorAll('mark')].map((mark) => mark.textContent)).toEqual(['1']);
  fireEvent.click(screen.getByRole('checkbox', { name: /Mark the differences/ }));
  expect(theirs.querySelectorAll('mark')).toHaveLength(0);
});

it('opens the source passage at its place in the document', async () => {
  const request = playEngine({
    [`GET ${CASE_PATH}`]: () => [200, detail],
    [`GET /api/v1/sources/documents/${DOCUMENT}/pages/4`]: () => [
      200,
      { text: 'Before it.\nThe sample limit\nis 1,000 EUR. After it.', number: 4 },
    ],
  });
  showCase();
  fireEvent.click(await screen.findByRole('button', { name: 'Show it in the document' }));
  const panel = screen.getByRole('dialog', { name: 'Sample guide.pdf' });
  await waitFor(() =>
    expect(panel.querySelector('mark')?.textContent).toBe('The sample limit\nis 1,000 EUR.'),
  );
  expect(paths(request).find((path) => path.includes('/pages/'))).toContain('version=2');
  expect(within(panel).queryByText(/deleted at its source/)).toBeNull();
});

it('says when the document was deleted at its source, and still shows the page', async () => {
  playEngine({
    [`GET ${CASE_PATH}`]: () => [200, detail],
    [`GET /api/v1/sources/documents/${DOCUMENT}`]: () => [200, { state: 'deleted' }],
    [`GET /api/v1/sources/documents/${DOCUMENT}/pages/4`]: () => [
      200,
      { text: 'The sample limit is 1,000 EUR.', number: 4 },
    ],
  });
  showCase();
  fireEvent.click(await screen.findByRole('button', { name: 'Show it in the document' }));
  const panel = screen.getByRole('dialog', { name: 'Sample guide.pdf' });
  await within(panel).findByText('This document was deleted at its source.');
  await waitFor(() => expect(panel.querySelector('mark')).toBeTruthy());
});

it('shows the stored passage when the document is gone', async () => {
  playEngine({ [`GET ${CASE_PATH}`]: () => [200, detail] });
  showCase();
  fireEvent.click(await screen.findByRole('button', { name: 'Show it in the document' }));
  const panel = screen.getByRole('dialog', { name: 'Sample guide.pdf' });
  expect(await within(panel).findByText(/The document cannot be opened now/)).toBeTruthy();
  expect(within(panel).getByText('The sample limit is 1,000 EUR.')).toBeTruthy();
});

it('refuses a test case as training data, and keeps an idea instead', async () => {
  const notes: object[] = [];
  const request = playEngine({
    [`GET ${CASE_PATH}`]: () => [200, { ...detail, notes }],
    [`POST ${CASE_PATH}/notes`]: (sent) => {
      const note = {
        id: '01900000-0000-7000-8000-000000000c01',
        test_set_id: SET,
        case_id: CASE,
        run_id: RUN,
        created_at: '2026-12-02T09:00:00Z',
        ...JSON.parse(sent.body ?? ''),
      };
      notes.push(note);
      return [201, note];
    },
  });
  showCase();
  fireEvent.click(await screen.findByRole('button', { name: 'Add to training' }));
  const dialog = screen.getByRole('dialog', { name: 'Add to training' });
  expect(dialog.textContent).toContain('A test case is never used for training.');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Keep the idea' }));
  expect(await within(dialog).findByText('Write something first.')).toBeTruthy();
  fireEvent.change(within(dialog).getByRole('textbox'), {
    target: { value: 'A policy with two holders' },
  });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Keep the idea' }));
  expect(await screen.findByText('A policy with two holders')).toBeTruthy();
  expect(paths(request)).toContain(`POST ${CASE_PATH}/notes`);
  expect(notes).toMatchObject([{ kind: 'training_idea' }]);
});
