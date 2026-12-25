import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import { OpenPathsContext } from '../../app/open-paths';
import { AlertBell, tellTheComputer } from './AlertBell';
import { CheckScreen } from './CheckScreen';
import { LineScreen } from './LineScreen';
import { MonitoringScreen } from './MonitoringScreen';
import { qualityChart } from './qualityChart';
import { TrafficScreen } from './TrafficScreen';
import { comparable, trendChart } from './trendChart';
import { alertPath, points, scheduleWords } from './words';

const LINE = '01900000-0000-7000-8000-000000000011';
const PROJECT = '01900000-0000-7000-8000-000000000001';
const VERSION = '01900000-0000-7000-8000-000000001703';
const CHECK = '01900000-0000-7000-8018-000000000001';
const ALERT = '01900000-0000-7000-8018-000000000009';

const part: Schemas['PartResult'] = {
  name: null,
  cases: 300,
  passed: 256,
  errors: 0,
  rate: 0.853,
  low: 0.808,
  high: 0.891,
  start_rate: 0.923,
  change: -0.07,
  change_low: -0.123,
  change_high: -0.018,
  trend: 'worse',
};

const check: Schemas['LiveCheck'] = {
  id: CHECK,
  line_id: LINE,
  version_id: VERSION,
  version_name: 'v3',
  state: 'worse',
  by_hand: false,
  due_at: '2026-12-02T02:00:00Z',
  is_late: true,
  started_at: '2026-12-02T08:00:00Z',
  ended_at: '2026-12-02T08:20:00Z',
  run_id: '01900000-0000-7000-9000-000000000001',
  test_set_id: 't1',
  test_set_version: 2,
  parts: [part, { ...part, name: 'Sample: Travel', trend: 'no_clear_change', change_high: 0.1 }],
  findings: [
    {
      key: 'drop:',
      title: 'Clearly worse than at the start: All cases',
      detail: '85.3% of 300 cases are right now. At the start it was 92.3%.',
      slice: null,
    },
  ],
  reason: null,
  next_step: null,
  start_kind: 'release',
  is_start: false,
  notes: [],
};

const alert: Schemas['WatchAlert'] = {
  id: ALERT,
  kind: 'worse',
  title: 'Sample: Claims triage, v3 got worse',
  detail: '71 of 100 cases about travel are right.',
  next_step: 'Open the check.',
  findings: [],
  line_id: LINE,
  version_id: VERSION,
  check_id: CHECK,
  count: 3,
  first_at: '2026-12-01T02:20:00Z',
  last_at: '2026-12-03T02:20:00Z',
  is_open: true,
  closed_at: null,
  closed_by: null,
  close_reason: null,
};

const watch: Schemas['LineWatch'] = {
  line_id: LINE,
  line_name: 'Sample: Claims triage',
  project_id: '01900000-0000-7000-8000-000000000001',
  state: 'fine',
  reason: 'The last check of each live version was fine.',
  schedule: {
    every: 'day',
    at: '02:00',
    weekday: 0,
    test_set_id: null,
    time_limit_minutes: 240,
    is_on: true,
    off_reason: null,
  },
  next_check_at: '2026-12-04T02:00:00Z',
  live_versions: ['v3'],
  running: null,
  last: { ...check, state: 'fine' },
  alerts: [],
};

const step: Schemas['BackStep'] = {
  id: 's1',
  version_id: VERSION,
  version_name: 'v3',
  rule: 'errors',
  reason: '45 of 100 requests in the last 10 minutes got no answer from it.',
  cause: 'computer',
  cause_detail: 'Sample: Fraud flags, v1 fails at the same time.',
  to: 'next_model',
  to_name: '“Sample: Frontier model”',
  to_version_id: null,
  passed_over: 'An earlier version would run on the same computer, and fail as well.',
  state: 'done',
  problem: null,
  started_at: '2026-12-03T09:00:00Z',
  ended_at: '2026-12-03T09:00:01Z',
};

const steppedBack: Schemas['StepBack'] = {
  id: '01900000-0000-7000-8018-000000000011',
  line_id: LINE,
  state: 'stepped_back',
  summary: 'v3 failed and is held back. Now “Sample: Frontier model” answers.',
  steps: [step],
  opened_at: '2026-12-03T09:00:00Z',
  closed_at: null,
  closed_by: null,
  close_reason: null,
};

const longAgo: Schemas['StepBack'] = {
  ...steppedBack,
  id: '01900000-0000-7000-8018-000000000010',
  state: 'closed',
  summary: 'v3 failed. Now v2 took over again.',
  steps: [],
  opened_at: '2026-12-02T09:00:00Z',
  closed_at: '2026-12-02T10:00:00Z',
  closed_by: 'Sample: Dana',
  close_reason: 'The disk was full.',
};

const stepBack: Schemas['StepBackWatch'] = {
  line_id: LINE,
  line_name: 'Sample: Claims triage',
  rules: {
    is_on: true,
    off_reason: null,
    minutes: 10,
    fewest_requests: 20,
    most_errors: 0.25,
    slowest_seconds: null,
    quality_drop: 0.1,
  },
  looked_at: '2026-12-03T09:00:00Z',
  problem: null,
  next_step: null,
  versions: [
    {
      version_id: VERSION,
      version_name: 'v3',
      state: 'works',
      reason: '1,180 of 1,200 requests in the last 10 minutes got an answer from it.',
      since: '2026-12-03T08:50:00Z',
      requests: 1200,
      failed: 20,
      p95_seconds: 1.42,
    },
  ],
  open: null,
  earlier: [],
};

type Bridge = NonNullable<Window['nx']>;
type Answers = Record<string, [number, unknown]>;

/** Plays the engine. A test changes `answers` to change what it says next. */
function playEngine(answers: Answers, show = vi.fn(async () => true)) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const [address = ''] = path.replace('/api/v1/monitoring', '').split('?');
    const [status, body] = answers[`${method} ${address}`] ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  window.nx = {
    request,
    events: { subscribe: () => () => undefined },
    notifications: { show },
  } as unknown as Bridge;
  const sent = (method: string) =>
    request.mock.calls
      .map(([call]) => call)
      .filter((call) => call.method === method)
      .map((call) => [call.path.replace('/api/v1/monitoring', ''), JSON.parse(call.body || '{}')]);
  return { sent, show };
}

const page = (parts: Answers = {}): Answers => ({
  [`GET /lines/${LINE}`]: [200, watch],
  [`GET /lines/${LINE}/checks`]: [200, [check]],
  [`GET /lines/${LINE}/test-sets`]: [
    200,
    [{ id: 't1', name: 'Sample: Claims', version: 2, cases: 200 }],
  ],
  'GET /alerts': [200, []],
  [`GET /lines/${LINE}/step-back`]: [200, stepBack],
  [`GET /lines/${LINE}/test-cases/watch`]: [200, { to_decide: 0, blind_cases: 0 }],
  ...parts,
});

const showLine = () =>
  render(
    <MemoryRouter>
      <LineScreen params={{ id: LINE }} query={new URLSearchParams()} />
    </MemoryRouter>,
  );

it('says at the model line how many test cases wait for a decision', async () => {
  playEngine(
    page({
      [`GET /lines/${LINE}/test-cases/watch`]: [200, { to_decide: 3, blind_cases: 1 }],
    }),
  );
  showLine();
  const link = await screen.findByRole('link', { name: 'Test cases (4 to decide)' });
  expect(link.getAttribute('href')).toBe(`/monitoring/lines/${LINE}/test-cases`);
});

/** The picture of a chart needs a real browser. Its table and its words do not. */
class NoResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

beforeAll(() => {
  vi.stubGlobal('ResizeObserver', NoResizeObserver);
  HTMLDialogElement.prototype.showModal = function showModal() {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function close() {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('shows every model line with the time of its next check, and what needs help first', async () => {
  const off = {
    ...watch,
    line_id: 'l2',
    line_name: 'Sample: Fraud',
    state: 'off',
    next_check_at: null,
    schedule: { ...watch.schedule, is_on: false, off_reason: 'The server moves.' },
  };
  playEngine({ 'GET /lines': [200, [watch, off]], 'GET /alerts': [200, []] });
  render(
    <MemoryRouter>
      <MonitoringScreen />
    </MemoryRouter>,
  );
  const [, first, second] = await screen.findAllByRole('row');
  expect(first?.textContent).toContain('Sample: Fraud');
  expect(first?.textContent).toContain('None, checks are off');
  expect(second?.textContent).toMatch(/Dec 4, 2026/);
});

it('says why a line is not fine, also without an alert', async () => {
  const reason = 'The app has stopped checking. Restart it.';
  playEngine(page({ [`GET /lines/${LINE}`]: [200, { ...watch, state: 'overdue', reason }] }));
  showLine();
  await screen.findByText(reason);
  expect(screen.getByText('Checks have stopped')).toBeTruthy();
});

it('closes an alert only with a reason', async () => {
  const { sent } = playEngine(
    page({
      'GET /alerts': [200, [alert]],
      [`POST /alerts/${ALERT}/close`]: [200, { ...alert, is_open: false }],
    }),
  );
  showLine();
  await screen.findByText(alert.title);
  expect(screen.getByText(/It came up 3 times/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Close with a reason' }));
  fireEvent.click(screen.getByRole('button', { name: 'Close the alert' }));
  await screen.findByText('Write a reason.');
  expect(sent('POST')).toEqual([]);
  fireEvent.change(screen.getByLabelText('Reason'), { target: { value: ' We know it. ' } });
  fireEvent.click(screen.getByRole('button', { name: 'Close the alert' }));
  await waitFor(() =>
    expect(sent('POST')).toEqual([[`/alerts/${ALERT}/close`, { reason: 'We know it.' }]]),
  );
});

it('turns the checks off only with a reason', async () => {
  const { sent } = playEngine(page({ [`PUT /lines/${LINE}/schedule`]: [200, watch] }));
  showLine();
  fireEvent.click(await screen.findByRole('button', { name: 'Change the schedule' }));
  fireEvent.click(screen.getByLabelText('Check the live versions on a schedule'));
  fireEvent.click(screen.getByRole('button', { name: 'Save the schedule' }));
  await screen.findByText(/Write why/);
  expect(sent('PUT')).toEqual([]);
  fireEvent.change(screen.getByLabelText('Why are the checks turned off?'), {
    target: { value: 'The server moves.' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Save the schedule' }));
  await waitFor(() => expect(sent('PUT')).toHaveLength(1));
  expect(sent('PUT')[0]?.[1]).toMatchObject({ is_on: false, off_reason: 'The server moves.' });
});

it('saves a weekly schedule, and refuses a time limit that makes no sense', async () => {
  const { sent } = playEngine(page({ [`PUT /lines/${LINE}/schedule`]: [200, watch] }));
  showLine();
  fireEvent.click(await screen.findByRole('button', { name: 'Change the schedule' }));
  const fill = (label: string, value: string) =>
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
  fill('How often', 'week');
  fill('Day', '4');
  fill('Time', '06:30');
  fill('Longest time for one check', '2');
  fireEvent.click(screen.getByRole('button', { name: 'Save the schedule' }));
  await screen.findByText(/from 5 to 2880/);
  fill('Longest time for one check', '90');
  fireEvent.click(screen.getByRole('button', { name: 'Save the schedule' }));
  await waitFor(() => expect(sent('PUT')).toHaveLength(1));
  expect(sent('PUT')[0]?.[1]).toEqual({
    every: 'week',
    at: '06:30',
    weekday: 4,
    test_set_id: null,
    time_limit_minutes: 90,
    is_on: true,
    off_reason: null,
  });
});

it('starts a check by hand, but not a second one', async () => {
  const answers = page({ [`POST /lines/${LINE}/checks`]: [200, [check]] });
  const { sent } = playEngine(answers);
  showLine();
  const button = await screen.findByRole('button', { name: 'Check now' });
  answers[`GET /lines/${LINE}`] = [200, { ...watch, running: { ...check, state: 'running' } }];
  fireEvent.click(button);
  await screen.findByText('A check of v3 runs now.');
  fireEvent.click(screen.getByRole('button', { name: 'Check now' }));
  expect(sent('POST')).toHaveLength(1);
});

it('says for each part what changed, and what a check was compared with', async () => {
  playEngine({ [`GET /checks/${CHECK}`]: [200, check] });
  render(
    <MemoryRouter>
      <CheckScreen params={{ id: CHECK }} query={new URLSearchParams()} />
    </MemoryRouter>,
  );
  await screen.findByRole('heading', { name: 'Check of v3' });
  expect(screen.getByText(/late because the app was closed or busy/)).toBeTruthy();
  expect(screen.getByText('The test at release')).toBeTruthy();
  const [, whole, travel] = screen.getAllByRole('row');
  expect(whole?.textContent).toContain('−7.0 points (−12.3 to −1.8)');
  expect(whole?.textContent).toContain('Clearly worse');
  expect(travel?.textContent).toContain('No clear change');
});

it('never shows a check that did not run as a result', async () => {
  const reason = 'The model server did not answer.';
  playEngine({
    [`GET /checks/${CHECK}`]: [
      200,
      { ...check, state: 'not_run', reason, parts: [], findings: [], start_kind: null },
    ],
  });
  render(
    <MemoryRouter>
      <CheckScreen params={{ id: CHECK }} query={new URLSearchParams()} />
    </MemoryRouter>,
  );
  await screen.findByText('This check says nothing about the model');
  expect(screen.getByText(reason)).toBeTruthy();
  expect(screen.queryAllByRole('row')).toEqual([]);
});

const showBell = () =>
  render(
    <MemoryRouter>
      <AlertBell />
    </MemoryRouter>,
  );

it('shows open alerts on every screen, and lets the computer show each one once', async () => {
  const { sent, show } = playEngine({
    'GET /alerts': [200, [alert]],
    'GET /lines': [200, [watch]],
    'GET /alerts/not-shown': [200, [alert]],
    'POST /alerts/shown': [204, null],
  });
  showBell();
  await screen.findByRole('link', { name: '1 alert' });
  await waitFor(() => expect(sent('POST')).toEqual([['/alerts/shown', { alert_ids: [ALERT] }]]));
  expect(show).toHaveBeenCalledExactlyOnceWith({
    title: alert.title,
    body: alert.detail,
    route: `/monitoring/checks/${CHECK}`,
  });
});

it('puts many alerts into one note', async () => {
  const many = [1, 2, 3, 4].map((n) => ({ ...alert, id: `a${n}` }));
  const { sent, show } = playEngine({
    'GET /alerts/not-shown': [200, many],
    'POST /alerts/shown': [204, null],
  });
  await tellTheComputer();
  expect(show).toHaveBeenCalledOnce();
  expect(sent('POST')).toEqual([['/alerts/shown', { alert_ids: ['a1', 'a2', 'a3', 'a4'] }]]);
});

it('keeps an alert as not shown when the computer cannot show it', async () => {
  const { sent } = playEngine(
    { 'GET /alerts/not-shown': [200, [alert]] },
    vi.fn(async () => false),
  );
  await tellTheComputer();
  expect(sent('POST')).toEqual([]);
});

it('does not stay silent when the alerts cannot be read or the checks have stopped', async () => {
  playEngine({});
  showBell();
  await screen.findByRole('link', { name: 'Live checks cannot be read' });
  cleanup();
  playEngine({
    'GET /alerts': [200, []],
    'GET /lines': [200, [{ ...watch, state: 'overdue' }]],
  });
  showBell();
  await screen.findByRole('link', { name: 'Live checks have stopped' });
});

it('shows nothing in the top bar while all is well', async () => {
  const { sent } = playEngine({ 'GET /alerts': [200, []], 'GET /lines': [200, [watch]] });
  const { container } = showBell();
  await waitFor(() => expect(sent('GET').length).toBeGreaterThan(1));
  expect(container.textContent).toBe('');
});

it('puts only checks of the same version and test set into one picture', () => {
  const older = { ...check, id: 'c0', test_set_version: 1 };
  const failed = { ...check, id: 'c2', state: 'not_run' as const, parts: [], test_set_id: null };
  const skipped = { ...check, id: 'c3', state: 'skipped' as const, parts: [] };
  expect(comparable([skipped, failed, check, older]).map((it) => it.id)).toEqual([CHECK, 'c2']);
  expect(comparable([])).toEqual([]);
});

it('says in the headline that the last check did not run', () => {
  const failed = { ...check, id: 'c2', state: 'not_run' as const, parts: [] };
  const data = { lineName: 'Sample', checks: [check, failed], part: null, madeUp: true };
  expect(trendChart.headline(data).finding).toMatch(/^The last check did not run/);
  expect(trendChart.headline(data).tone).toBe('bad');
  const marks = trendChart.plot(data).series[0]?.marks;
  expect(marks?.map((it) => it.y)).toEqual([0.853, null]);
});

it('has plain words for schedules, changes and the way to an alert', () => {
  expect(scheduleWords({ ...watch.schedule, every: 'week', weekday: 6 })).toBe(
    'Every Sunday at 02:00',
  );
  expect(scheduleWords({ ...watch.schedule, is_on: false })).toBe('Off');
  expect([points(-0.07), points(0), points(0.0512)]).toEqual([
    '−7.0 points',
    '0.0 points',
    '+5.1 points',
  ]);
  expect(alertPath({ ...alert, kind: 'may_not_serve' })).toBe(`/registry/versions/${VERSION}`);
  expect(alertPath({ ...alert, kind: 'not_run', check_id: null })).toBe(
    `/monitoring/lines/${LINE}`,
  );
});

const TRAFFIC = `/lines/${LINE}/traffic`;

const inputs: Schemas['TrafficPoint'] = {
  kind: 'inputs',
  since: '2026-12-11T00:00:00Z',
  until: '2026-12-18T00:00:00Z',
  size: 1160,
  questions: 960,
  good: 0,
  not_scored: 0,
  state: 'changed',
  reason: 'The task “claims-appeal” makes up 13% of the requests, and it was 0%.',
  version_id: null,
  version_name: null,
  moves: [
    {
      kind: 'task',
      value: 'claims-appeal',
      label: 'claims-appeal',
      share: 0.131,
      start_share: 0,
      is_expected: false,
    },
  ],
};

const quality: Schemas['TrafficPoint'] = {
  kind: 'quality',
  since: '2026-12-11T00:00:00Z',
  until: '2026-12-18T00:00:00Z',
  size: 196,
  questions: 0,
  moves: [],
  good: 115,
  state: 'changed',
  reason: '59% of 196 answers are as good as those of the reference. At the start it was 83%.',
  version_id: VERSION,
  version_name: 'v3',
  rate: 0.587,
  low: 0.52,
  high: 0.65,
  start_rate: 0.83,
  not_scored: 0,
};

const traffic: Schemas['LiveTrafficView'] = {
  line_id: LINE,
  line_name: 'Sample: Claims triage',
  project_id: PROJECT,
  inputs,
  inputs_start: {
    kind: 'inputs',
    since: '2026-11-23T00:00:00Z',
    until: '2026-11-30T00:00:00Z',
    size: 1180,
    reason: 'The first requests of the live model.',
  },
  words_problem: null,
  quality: [quality],
  quality_start: {
    kind: 'quality',
    since: '2026-11-23T00:00:00Z',
    until: '2026-11-30T00:00:00Z',
    size: 232,
    rate: 0.83,
    reason: 'The first scored answers.',
    reference_name: 'Sample: Reference A',
    judge_name: 'Sample: Judge',
  },
  sample: { is_on: true, rate: 0.05, task_rates: { 'claims-appeal': 0.5 }, most_a_day: 40 },
  scoring_problem: null,
  scoring_next_step: null,
  waiting: 0,
  budget: { amount_micros: '25000000', currency: 'USD' },
  spent: { amount_micros: '7200000', currency: 'USD' },
  expected: [],
};

const trafficPage = (now: Partial<typeof traffic> = {}, parts: Answers = {}): Answers => ({
  [`GET ${TRAFFIC}`]: [200, { ...traffic, ...now }],
  [`GET ${TRAFFIC}/points`]: [200, [quality]],
  'GET /alerts': [200, []],
  ...parts,
});

const showTraffic = (...others: string[]) =>
  render(
    <OpenPathsContext value={new Set(others)}>
      <MemoryRouter>
        <TrafficScreen params={{ id: LINE }} query={new URLSearchParams()} />
      </MemoryRouter>
    </OpenPathsContext>,
  );

it('leads to the time axis of the model line, when the app has that page', async () => {
  playEngine(trafficPage());
  showTraffic();
  await screen.findByText('What people ask');
  expect(screen.queryByRole('link', { name: /time axis/ })).toBeNull();
  cleanup();
  showTraffic('/projects/lines/:id');
  const link = await screen.findByRole('link', { name: 'Everything on one time axis' });
  expect(link.getAttribute('href')).toBe(`/projects/lines/${LINE}?project=${PROJECT}&view=time`);
});

it('leads to the bad answers, when the app has that page and something was scored', async () => {
  const link = () => screen.queryByRole('link', { name: 'See the bad answers' });
  playEngine(trafficPage());
  showTraffic();
  await screen.findByText('How good the answers are');
  expect(link()).toBeNull();
  cleanup();
  showTraffic('/traces/themes');
  await screen.findByText('How good the answers are');
  expect(link()?.getAttribute('href')).toBe(`/traces/themes?project=${PROJECT}&show=list`);
  cleanup();
  playEngine(trafficPage({ quality: [] }, { [`GET ${TRAFFIC}/points`]: [200, []] }));
  showTraffic('/traces/themes');
  await screen.findByText('How good the answers are');
  expect(link()).toBeNull();
});

it('keeps a change in the questions and a change in the answers apart', async () => {
  playEngine(trafficPage());
  showTraffic();
  const asked = (await screen.findByRole('region', { name: 'What people ask' })).textContent;
  expect(asked).toContain('Changed');
  expect(asked).toContain('claims-appeal13.1%0%+13.1 points');
  expect(asked).toContain('1,160 requests, Dec 11, 2026 to Dec 17, 2026');
  const good = screen.getByRole('region', { name: 'How good the answers are' }).textContent;
  expect(good).toContain('Got worse');
  expect(good).toContain('196 answers');
  expect(good).toContain('$7.20 of $25.00 used in this month');
  expect(good).toContain('50% of “claims-appeal”');
});

it('says why nothing is scored, and that the sample is off', async () => {
  const problem = 'No budget is set for it.';
  playEngine(trafficPage({ scoring_problem: problem, scoring_next_step: 'Set one.' }));
  const { unmount } = showTraffic();
  expect((await screen.findByText(/No budget is set for it/)).textContent).toContain('Set one.');
  unmount();
  playEngine(
    trafficPage({ sample: { ...traffic.sample, is_on: false }, budget: null, quality: [] }),
  );
  showTraffic();
  expect(await screen.findByText(/No live answer is scored/)).toBeTruthy();
  expect(screen.getByText('None is set, so nothing can be scored')).toBeTruthy();
});

it('says that there was no request yet', async () => {
  playEngine(trafficPage({ inputs: null, inputs_start: null, quality: [], quality_start: null }));
  showTraffic();
  expect(await screen.findByText('No whole day with requests yet')).toBeTruthy();
});

it('sets the share, single tasks and the budget of the sample', async () => {
  const { sent } = playEngine(trafficPage({}, { [`PUT ${TRAFFIC}/sample`]: [200, traffic] }));
  showTraffic();
  fireEvent.click(await screen.findByRole('button', { name: 'Set up the sample' }));
  const type = (label: string | RegExp, value: string) =>
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
  type('Share of the requests', '7.5');
  type(/^Another share/, 'refunds 20%\nclaims status: 3');
  type('Budget for each month', '');
  fireEvent.click(screen.getByRole('button', { name: 'Save the sample' }));
  await screen.findByText(/Enter an amount above zero/);
  expect(sent('PUT')).toEqual([]);
  type('Budget for each month', '12.50');
  fireEvent.click(screen.getByRole('button', { name: 'Save the sample' }));
  await waitFor(() => expect(sent('PUT')).toHaveLength(1));
  expect(sent('PUT')[0]).toEqual([
    `${TRAFFIC}/sample`,
    {
      is_on: true,
      rate: 0.075,
      task_rates: { refunds: 0.2, 'claims status': 0.03 },
      most_a_day: 40,
      budget: { amount_micros: '12500000', currency: 'USD' },
    },
  ]);
});

it('expects a change until the end of a day, with a reason', async () => {
  const { sent } = playEngine(trafficPage({}, { [`POST ${TRAFFIC}/expected`]: [201, traffic] }));
  showTraffic();
  fireEvent.click(await screen.findByRole('button', { name: 'A change is expected' }));
  fireEvent.click(screen.getByRole('button', { name: 'Expect this change' }));
  await screen.findByText('Choose today or a later day.');
  fireEvent.change(screen.getByLabelText('Last day'), { target: { value: '2099-01-10' } });
  fireEvent.change(screen.getByLabelText('What is going on?'), {
    target: { value: 'The winter campaign' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Expect this change' }));
  await waitFor(() => expect(sent('POST')).toHaveLength(1));
  expect(sent('POST')[0]?.[1]).toEqual({
    kinds: ['task'],
    until: new Date('2099-01-11T00:00:00').toISOString(),
    reason: 'The winter campaign',
  });
});

it('shows an expected change, and ends it', async () => {
  const mark = {
    id: ALERT,
    kinds: ['task' as const, 'words' as const],
    reason: 'The winter campaign',
    until: '2099-01-11T00:00:00Z',
    set_at: '2026-12-01T09:00:00Z',
    set_by: 'Local user',
  };
  const answers = trafficPage({ expected: [mark] });
  answers[`DELETE ${TRAFFIC}/expected/${ALERT}`] = [200, traffic];
  const { sent } = playEngine(answers);
  showTraffic();
  expect((await screen.findByText(/Set by Local user/)).textContent).toContain(
    'Tasks, Words of the questions',
  );
  fireEvent.click(screen.getByRole('button', { name: 'End it now' }));
  await waitFor(() => expect(sent('DELETE')).toHaveLength(1));
});

it('starts the comparison anew only with a reason', async () => {
  const { sent } = playEngine(trafficPage({}, { [`POST ${TRAFFIC}/start`]: [200, traffic] }));
  showTraffic();
  fireEvent.click(await screen.findByRole('button', { name: 'Start anew' }));
  const dialog = await screen.findByRole('dialog');
  fireEvent.click(within(dialog).getByLabelText('How good the answers are'));
  fireEvent.click(within(dialog).getByRole('button', { name: 'Start anew' }));
  await within(dialog).findByText('Write a reason.');
  fireEvent.change(within(dialog).getByLabelText('Reason'), { target: { value: 'Harder now' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Start anew' }));
  await waitFor(() => expect(sent('POST')).toHaveLength(1));
  expect(sent('POST')[0]?.[1]).toEqual({ kind: 'quality', reason: 'Harder now' });
});

it('leaves a gap in the chart where nothing was scored', () => {
  const gap: Schemas['TrafficPoint'] = { ...quality, state: 'not_run', size: 0, rate: null };
  const data = {
    lineName: 'Sample: Claims triage',
    points: [quality, gap],
    start: traffic.quality_start,
    madeUp: true,
  };
  const marks = qualityChart.plot(data).series[0]?.marks;
  expect(marks?.map((it) => [it.y, it.count, it.note])).toEqual([
    [0.587, 196, 'clearly worse'],
    [null, 0, 'not scored'],
  ]);
  expect(qualityChart.headline({ ...data, points: [quality] })).toMatchObject({ tone: 'bad' });
});

it('leads from an alert about live traffic to its page', () => {
  expect(alertPath({ ...alert, kind: 'inputs_changed', check_id: null })).toBe(
    `/monitoring/lines/${LINE}/traffic`,
  );
});

// The way back

it('says how the live version answers now, and when the app steps back', async () => {
  playEngine(page());
  showLine();
  const table = await screen.findByRole('grid', { name: 'Live versions in the last minutes' });
  const row = within(table).getAllByRole('row')[1];
  expect(row?.textContent).toContain('Works');
  expect(row?.textContent).toContain('1,200');
  expect(row?.textContent).toContain('20 (1.7%)');
  expect(row?.textContent).toContain('1.4 seconds');
  expect(
    screen.getByText(/clearly more than 25% of at least 20 requests in 10 minutes/),
  ).toBeTruthy();
  expect(screen.getByText(/10 points fewer good answers/)).toBeTruthy();
  expect(screen.queryByText(/take longer than/)).toBeNull();
});

it('names why nobody can see it, and that the step back is off', async () => {
  const blind: Schemas['StepBackWatch'] = {
    ...stepBack,
    rules: { ...stepBack.rules, is_on: false, off_reason: 'We move the server.' },
    problem: 'The gateway does not run.',
    next_step: 'Start it.',
    versions: [],
    looked_at: null,
  };
  playEngine(page({ [`GET /lines/${LINE}/step-back`]: [200, blind] }));
  showLine();
  await screen.findByText('Nobody can see whether the live version fails');
  expect(screen.getByText('The gateway does not run.')).toBeTruthy();
  expect(screen.getByText('We move the server.')).toBeTruthy();
  expect(screen.getByText('The app has not looked yet')).toBeTruthy();
});

it('closes a step back with a reason, and lets the version answer again', async () => {
  const { sent } = playEngine(
    page({
      [`GET /lines/${LINE}/step-back`]: [
        200,
        { ...stepBack, open: steppedBack, earlier: [longAgo] },
      ],
      'GET /alerts': [200, [{ ...alert, kind: 'stepped_back', title: 'It stepped back' }]],
      [`POST /step-backs/${steppedBack.id}/close`]: [200, { ...steppedBack, state: 'closed' }],
    }),
  );
  showLine();
  await screen.findByText(steppedBack.summary);
  expect(screen.getByText(/v2 took over again/).textContent).toContain('Dec 2, 2026');
  expect(screen.queryByText('It stepped back'), 'the alert says the same').toBeNull();
  const [steps] = screen.getAllByRole('list', { name: 'What happened' });
  expect(steps?.textContent).toContain('“Sample: Frontier model” took over from v3');
  expect(steps?.textContent).toContain('The computer, its GPU or its network.');
  expect(steps?.textContent).toContain(step.passed_over);
  fireEvent.click(screen.getByRole('button', { name: 'I have looked at it' }));
  fireEvent.click(screen.getByRole('button', { name: 'Close it' }));
  await screen.findByText('Write a reason.');
  fireEvent.click(screen.getByLabelText('Let v3 answer real users again'));
  fireEvent.change(screen.getByLabelText('Reason'), { target: { value: 'The disk was full.' } });
  fireEvent.click(screen.getByRole('button', { name: 'Close it' }));
  await waitFor(() =>
    expect(sent('POST')).toEqual([
      [`/step-backs/${steppedBack.id}/close`, { reason: 'The disk was full.', let_answer: true }],
    ]),
  );
});

it('does not close a step back while the traffic moves', async () => {
  const moving: Schemas['StepBack'] = {
    ...steppedBack,
    state: 'moving',
    summary: 'v3 fails, so the app moves the traffic to v2.',
    steps: [{ ...step, to: 'last_good_version', to_name: 'v2', state: 'running' }],
  };
  playEngine(page({ [`GET /lines/${LINE}/step-back`]: [200, { ...stepBack, open: moving }] }));
  showLine();
  await screen.findByText(moving.summary);
  expect(screen.getByText(/v2 takes over from v3/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: /I have looked at it/ }));
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('changes the rules, and asks why when the step back is turned off', async () => {
  const { sent } = playEngine(page({ [`PUT /lines/${LINE}/step-back/rules`]: [200, stepBack] }));
  showLine();
  fireEvent.click(await screen.findByRole('button', { name: 'Change the rules' }));
  fireEvent.change(screen.getByLabelText(/Look at the last/), { target: { value: '1' } });
  fireEvent.click(screen.getByLabelText('Step back by itself'));
  fireEvent.click(screen.getByRole('button', { name: 'Save the rules' }));
  await screen.findByText('Enter a whole number from 2 to 1,440.');
  expect(screen.getByText('Write why the app may not step back by itself.')).toBeTruthy();
  fireEvent.change(screen.getByLabelText(/Look at the last/), { target: { value: '5' } });
  fireEvent.change(screen.getByLabelText('Why not?'), { target: { value: 'We watch it.' } });
  fireEvent.change(screen.getByLabelText(/95 of 100/), { target: { value: '2.5' } });
  fireEvent.change(screen.getByLabelText(/Fewer good answers/), { target: { value: '' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save the rules' }));
  await waitFor(() =>
    expect(sent('PUT')).toEqual([
      [
        `/lines/${LINE}/step-back/rules`,
        {
          is_on: false,
          off_reason: 'We watch it.',
          minutes: 5,
          fewest_requests: 20,
          most_errors: 0.25,
          slowest_seconds: 2.5,
          quality_drop: null,
        },
      ],
    ]),
  );
});
