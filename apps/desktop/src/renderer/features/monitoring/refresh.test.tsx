import type { Schemas } from '@nexgile/api-client';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import { RefreshScreen } from './RefreshScreen';
import type { Refresh, RefreshPlan, RefreshWatch } from './refresh';
import { alertPath } from './words';

const LINE = '01900000-0000-7000-8000-000000000011';
const VERSION = '01900000-0000-7000-8000-000000001703';
const REFRESH = '01900000-0000-7000-8018-000000000021';
const GATE = '01900000-0000-7000-8018-000000000031';

const refresh: Refresh = {
  id: REFRESH,
  line_id: LINE,
  project_id: '01900000-0000-7000-8000-000000000001',
  trigger: 'documents',
  trigger_detail: '2 documents behind v3 changed.',
  started_by: 'The app',
  from_version_id: VERSION,
  from_version_name: 'v3',
  goes_on: null,
  state: 'waiting',
  step: 'pairs',
  reason: '4 new passages have no rows yet.',
  next_step: 'Let a teacher write pairs for them.',
  screen_path: '/datasets',
  can_go_on: true,
  tries: 0,
  next_at: '2026-12-03T09:10:00Z',
  dataset_version_id: null,
  run_id: null,
  version_id: null,
  evaluation_run_id: null,
  started_at: '2026-12-03T09:00:00Z',
  ended_at: null,
  notes: [
    { at: '2026-12-03T09:00:00Z', step: 'passages', text: '1 of 110 rows do not hold any more.' },
  ],
};

const watch: RefreshWatch = {
  line_id: LINE,
  rules: {
    is_automatic: false,
    wait_hours: 24,
    days_between: 7,
    keep_percent: 20,
    goes_live_alone: false,
    alone_reason: null,
    alone_allowed_by: null,
  },
  current: null,
  last: null,
  changed_since: '2026-12-03T08:00:00Z',
  changed_count: 2,
  looked_at: '2026-12-03T08:50:00Z',
  due_at: null,
};

const plan: RefreshPlan = {
  line_id: LINE,
  version_id: VERSION,
  version_name: 'v3',
  documents: [
    {
      id: 'd3',
      name: 'Sample guide 3.pdf',
      effect: 'changed',
      detail: 'Version 1 is now version 2.',
      rows: 10,
    },
    { id: 'd5', name: 'Sample guide 5.pdf', effect: 'gone', detail: 'Deleted.', rows: 9 },
  ],
  documents_total: 11,
  rows_total: 1100,
  rows_of_changed: 19,
  rows_out: 10,
  rows_new: 1,
  rows_kept: 22,
  passages_new: 1,
  documents_uncut: 0,
  goes_on: true,
  start_reason: 'The training goes on from v3.',
  problem: null,
  next_step: null,
};

type Bridge = NonNullable<Window['nx']>;
type Answers = Record<string, [number, unknown]>;

function playEngine(parts: Answers = {}, live = ['v3']) {
  const answers: Answers = {
    [`GET /lines/${LINE}`]: [
      200,
      { line_id: LINE, line_name: 'Sample: Claims', live_versions: live },
    ],
    [`GET /lines/${LINE}/refresh`]: [200, watch],
    [`GET /lines/${LINE}/refresh/plan`]: [200, plan],
    [`GET /lines/${LINE}/refreshes`]: [200, []],
    ...parts,
  };
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const [address = ''] = path.replace('/api/v1/monitoring', '').split('?');
    const [status, body] = answers[`${method} ${address}`] ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  window.nx = {
    request,
    events: { subscribe: () => () => undefined },
  } as unknown as Bridge;
  render(
    <MemoryRouter>
      <RefreshScreen params={{ id: LINE }} query={new URLSearchParams()} />
    </MemoryRouter>,
  );
  const calls = () => request.mock.calls.map(([call]) => call);
  return {
    asked: (path: string) => calls().filter((it) => it.path.endsWith(path)).length,
    sent: () =>
      calls()
        .filter((it) => it.method !== 'GET')
        .map((it) => [
          `${it.method} ${it.path.replace('/api/v1/monitoring', '')}`,
          JSON.parse(it.body || '{}'),
        ]),
  };
}

const press = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));
const fill = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

beforeAll(() => {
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

it('says what changed and what a refresh would do, before anybody starts it', async () => {
  playEngine();
  const table = await screen.findByRole('grid', { name: 'Changed documents' });
  const [, first, second] = within(table).getAllByRole('row');
  expect(first?.textContent).toContain('Sample guide 3.pdf');
  expect(first?.textContent).toContain('Version 1 is now version 2.');
  expect(second?.textContent).toContain('Gone');
  expect(screen.getByText('2 of 11 behind v3 changed')).toBeTruthy();
  expect(screen.getByText(/10 of 1,100 do not hold any more/)).toBeTruthy();
  expect(screen.getByText('The training goes on from v3.')).toBeTruthy();
  expect(screen.getByText('No refresh yet')).toBeTruthy();
});

it('starts one from the base model with a reason', async () => {
  const { sent } = playEngine({ [`POST /lines/${LINE}/refreshes`]: [201, refresh] });
  await screen.findByRole('grid', { name: 'Changed documents' });
  press('Refresh now');
  expect(screen.getByText(/v3 stays live until the release/)).toBeTruthy();
  fireEvent.click(screen.getByLabelText('Start again from the base model'));
  fill(/Why now/, ' The new guide is out. ');
  press('Start the refresh');
  await waitFor(() =>
    expect(sent()).toEqual([
      [`POST /lines/${LINE}/refreshes`, { reason: 'The new guide is out.', from_the_start: true }],
    ]),
  );
});

it('shows why the engine refuses to start one', async () => {
  const problem = {
    code: 'monitoring.refresh_not_possible',
    detail: 'Nothing that v3 has learnt from has changed.',
    next_step: 'Add rows to a dataset of this model line.',
  };
  playEngine({ [`POST /lines/${LINE}/refreshes`]: [409, problem] });
  await screen.findByRole('grid', { name: 'Changed documents' });
  press('Refresh now');
  press('Start the refresh');
  await screen.findByText(problem.detail);
  expect(screen.getByRole('dialog')).toBeTruthy();
});

it('says what a refresh waits for, where that is, and lets a person go on without it', async () => {
  const { sent, asked } = playEngine({
    [`GET /lines/${LINE}/refresh`]: [200, { ...watch, current: refresh }],
    [`GET /lines/${LINE}/refreshes`]: [200, [{ ...refresh, notes: [] }]],
    [`POST /refreshes/${REFRESH}/go-on`]: [200, refresh],
  });
  await screen.findByText('Let a teacher write pairs for them.');
  expect(screen.getByRole('link', { name: 'Open the datasets' }).getAttribute('href')).toBe(
    '/datasets',
  );
  const steps = within(screen.getByRole('list', { name: 'Steps' })).getAllByRole('listitem');
  expect(steps.map((it) => it.textContent)).toEqual([
    'A person allows it, done',
    'New passages, done',
    'Test cases from changed documents, done',
    'Rows for the new passages, here now',
    'New dataset, not yet',
    'Training, not yet',
    'Test, not yet',
    'Question for the release, not yet',
  ]);
  expect(steps[3]?.getAttribute('aria-current')).toBe('step');
  expect(screen.getByText('1 of 110 rows do not hold any more.')).toBeTruthy();
  expect(asked('/refresh/plan'), 'reading every row takes a while').toBe(0);
  press(/Refresh now/);
  expect(screen.queryByRole('dialog'), 'one at a time').toBeNull();
  press('Go on');
  await waitFor(() => expect(sent()).toEqual([[`POST /refreshes/${REFRESH}/go-on`, {}]]));
});

it('stops one', async () => {
  const { sent } = playEngine({
    [`GET /lines/${LINE}/refresh`]: [
      200,
      { ...watch, current: { ...refresh, trigger: 'person', trigger_detail: '' } },
    ],
    [`POST /refreshes/${REFRESH}/cancel`]: [200, refresh],
  });
  await screen.findByText('Let a teacher write pairs for them.');
  expect(screen.getByText('By hand'), 'without a reason').toBeTruthy();
  expect(screen.queryByText('A person allows it'), 'somebody started it').toBeNull();
  press('Stop it');
  fill(/Reason/, 'Not today.');
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Stop it' }));
  await waitFor(() =>
    expect(sent()).toEqual([[`POST /refreshes/${REFRESH}/cancel`, { reason: 'Not today.' }]]),
  );
});

it('leads from a candidate to the decision, and shows how a worse one ended', async () => {
  const done: Refresh = {
    ...refresh,
    state: 'candidate',
    step: 'release',
    reason: 'v8 is ready, and waits for a decision about its release.',
    next_step: 'Look at the evidence, and decide.',
    screen_path: `/registry/gates/${GATE}`,
    can_go_on: false,
    goes_on: true,
    ended_at: '2026-12-03T12:00:00Z',
  };
  const worse: Refresh = { ...done, id: 'r1', state: 'worse', reason: 'v7 is not good enough.' };
  playEngine({
    [`GET /lines/${LINE}/refresh`]: [200, { ...watch, last: done }],
    [`GET /lines/${LINE}/refreshes`]: [200, [done, worse]],
  });
  const link = await screen.findByRole('link', { name: 'Open the decision' });
  expect(link.getAttribute('href')).toBe(`/registry/gates/${GATE}`);
  expect(screen.queryByRole('button', { name: 'Go on' })).toBeNull();
  const table = screen.getByRole('grid', { name: 'Refreshes' });
  const row = within(table).getAllByRole('row')[2];
  expect(row?.textContent).toContain('Gave no better version');
  expect(row?.textContent).toContain('v7 is not good enough.');
});

it('changes the rules, and refuses numbers that make no sense', async () => {
  const { sent } = playEngine({ [`PUT /lines/${LINE}/refresh/rules`]: [200, watch] });
  await screen.findByText('No. Somebody starts it by hand');
  press('Change the rules');
  expect(screen.queryByLabelText(/Wait after/)).toBeNull();
  fireEvent.click(screen.getByLabelText('Start by itself'));
  fill(/Wait after/, '6');
  fill(/Earlier rows/, '0');
  press('Save the rules');
  await screen.findByText('Enter a whole number from 1 to 100.');
  fill(/Earlier rows/, '30');
  press('Save the rules');
  await waitFor(() =>
    expect(sent()).toEqual([
      [
        `PUT /lines/${LINE}/refresh/rules`,
        { is_automatic: true, wait_hours: 6, days_between: 7, keep_percent: 30 },
      ],
    ]),
  );
});

it('lets candidates go live without a question only with a reason, and shows who said so', async () => {
  const path = `/lines/${LINE}/refresh/goes-live-alone`;
  const { sent } = playEngine({ [`PUT ${path}`]: [200, watch] });
  await screen.findByRole('grid', { name: 'Changed documents' });
  press('Change this');
  press('Allow it');
  await screen.findByText('Write a reason.');
  expect(sent()).toEqual([]);
  fill('Reason', 'The tests cover every rule.');
  press('Allow it');
  await waitFor(() =>
    expect(sent()).toEqual([
      [`PUT ${path}`, { is_on: true, reason: 'The tests cover every rule.' }],
    ]),
  );
  cleanup();
  const rules = {
    ...watch.rules,
    goes_live_alone: true,
    alone_reason: 'The tests cover every rule.',
    alone_allowed_by: 'Sample person',
  };
  playEngine({ [`GET /lines/${LINE}/refresh`]: [200, { ...watch, rules }] });
  await screen.findByText('Candidates go live without a question');
  expect(screen.getByText(/Sample person allowed it/)).toBeTruthy();
  press('Refresh now');
  expect(screen.getByText(/it goes live and nobody is asked/)).toBeTruthy();
});

it('has nothing to refresh without a live version', async () => {
  const { asked } = playEngine({}, []);
  await screen.findByText('No version is live, so there is nothing to refresh.');
  expect(asked('/refresh/plan')).toBe(0);
});

it('leads from its alert to its page', () => {
  const alert = { kind: 'refresh_failed', line_id: LINE } as Schemas['WatchAlert'];
  expect(alertPath(alert)).toBe(`/monitoring/lines/${LINE}/refresh`);
});
