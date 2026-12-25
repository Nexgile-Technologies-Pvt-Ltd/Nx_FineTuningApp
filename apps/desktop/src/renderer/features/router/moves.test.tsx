import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { MovesScreen } from './MovesScreen';
import type { Limit, LimitProposal } from './limits';
import type { Choices, Move } from './moves';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

type Answer = [status: number, body: unknown];

/** Play the engine. The key is the method and the path below the moves. */
function playEngine(answers: Record<string, () => Answer | Promise<Answer>>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    // A real engine takes a moment, and the screen draws itself meanwhile.
    await new Promise((resolve) => setTimeout(resolve, 5));
    const answer = answers[`${method} ${path.replace(ROLLOUTS, '')}`];
    const [status, value] = (await answer?.()) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request };
  return request;
}
const ROLLOUTS = '/api/v1/router/rollouts';

const sent = (request: ReturnType<typeof playEngine>, path: string) =>
  request.mock.calls
    .map(([call]) => call)
    .filter((call) => call.method === 'POST' && call.path === `${ROLLOUTS}${path}`)
    .map((call) => JSON.parse(call.body || 'null'));

function open() {
  render(
    <MemoryRouter>
      <MovesScreen params={{}} query={new URLSearchParams('project=p1')} />
    </MemoryRouter>,
  );
}

const button = (name: string | RegExp) => screen.findByRole('button', { name });
const press = async (name: string | RegExp) => fireEvent.click(await button(name));
const write = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name and number in this file is made up.
function step(percent: number, more: Partial<Move['steps'][number]> = {}): Move['steps'][number] {
  return {
    percent,
    min_minutes: percent === 100 ? 0 : 60,
    min_requests: percent === 100 ? 0 : 100,
    state: 'later',
    started_at: null,
    reason: null,
    author: null,
    requests: 0,
    errors: 0,
    old_requests: 0,
    without_conversation: 0,
    measured_percent: null,
    ...more,
  };
}
function move(more: Partial<Move> = {}): Move {
  return {
    id: 'm1',
    task: 'Claims triage',
    from_target_id: 't3',
    from_name: 'Sample: Claims v3',
    to_target_id: 't4',
    to_name: 'Sample: Claims v4',
    state: 'running',
    state_reason: 'Sample: v4 passed the tests',
    is_starting: false,
    percent: 10,
    steps: [
      step(10, {
        state: 'now',
        requests: 18,
        errors: 2,
        old_requests: 162,
        without_conversation: 4,
        measured_percent: 10,
        started_at: '2026-12-25T09:00:00Z',
        reason: 'Sample: v4 passed the tests',
        author: 'Local user',
      }),
      step(50),
      step(100),
    ],
    missing_requests: 82,
    earliest_next: null,
    next_percent: 50,
    later_percents: [50, 100],
    needs_reason: 'This step needs 82 more requests.',
    started_at: '2026-12-25T09:00:00Z',
    ended_at: null,
    limits: [],
    goes_on_alone: false,
    alert: null,
    alert_at: null,
    ...more,
  };
}
const choices: Choices = {
  tasks: [
    {
      task: 'Claims triage',
      is_moving: false,
      now: [{ target_id: 't3', name: 'Sample: Claims v3', problem: null }],
      models: [
        { target_id: 't4', name: 'Sample: Claims v4', problem: null },
        { target_id: 't5', name: 'Sample: Claims v5', problem: '“Sample: Claims v5” failed.' },
      ],
    },
    { task: 'Letters', is_moving: true, now: [], models: [] },
    {
      task: 'Mail',
      is_moving: false,
      now: [
        { target_id: 't1', name: 'Sample: One', problem: null },
        { target_id: 't2', name: 'Sample: Two', problem: null },
      ],
      models: [{ target_id: 't6', name: 'Sample: Mail v6', problem: null }],
    },
  ],
  usual_steps: [
    { percent: 10, min_minutes: 60, min_requests: 100 },
    { percent: 50, min_minutes: 60, min_requests: 500 },
    { percent: 100, min_minutes: 0, min_requests: 0 },
  ],
};

it('shows the share, the requests, the errors and what the next step waits for', async () => {
  playEngine({ 'GET ': () => [200, [move()]] });
  open();
  expect(await screen.findByText('10% planned, 10% measured')).toBeTruthy();
  expect(screen.getByText('18 for the new model, 162 for the old one')).toBeTruthy();
  expect(screen.getByText('2. Other models got these requests.')).toBeTruthy();
  expect(screen.getByText('50%. Still needed: 82 more requests.')).toBeTruthy();
  expect(screen.getByText('18 of 100')).toBeTruthy();
  expect(screen.getByText('4 requests did not name a conversation.')).toBeTruthy();
  const steps = within(screen.getByRole('grid', { name: 'Steps of “Claims triage”' }));
  expect(steps.getByText('Now')).toBeTruthy();
  expect(steps.getAllByText('Later')).toHaveLength(2);
});

it('says that no task has moved yet, and says when the engine does not answer', async () => {
  let answer: Answer = [500, {}];
  playEngine({ 'GET ': () => answer });
  open();
  expect(await screen.findByRole('alert')).toBeTruthy();
  answer = [200, []];
  await press(/Try again/);
  expect(await screen.findByText('No task has moved yet')).toBeTruthy();
});

it('starts a move with a plan and a reason, and offers only what may get the task', async () => {
  let moves: Move[] = [];
  const request = playEngine({
    'GET ': () => [200, moves],
    'GET /choices': () => [200, choices],
    'POST ': () => {
      moves = [move()];
      return [201, moves[0]];
    },
  });
  open();
  await press('Move a task');
  expect(await screen.findByText('Goes to “Sample: Claims v3” now.')).toBeTruthy();
  // A model that did not pass says so, and cannot be chosen.
  expect(screen.getByText('“Sample: Claims v5” failed.')).toBeTruthy();
  const blocked = screen.getByRole<HTMLOptionElement>('option', { name: /Sample: Claims v5/ });
  expect(blocked.disabled).toBe(true);
  expect(screen.getByRole<HTMLOptionElement>('option', { name: /Letters/ }).disabled).toBe(true);

  await press('Start the move');
  expect(await screen.findByText('Choose the new model.')).toBeTruthy();
  expect(screen.getByText('Write in one sentence why you do it.')).toBeTruthy();
  write('New model', 't4');
  write('Reason', 'Sample: v4 passed');
  write('Share of step 2', '5');
  await press('Start the move');
  expect(await screen.findByText('Step 2 must be larger than the one before.')).toBeTruthy();
  expect(sent(request, '')).toEqual([]);

  await press('Remove step 1');
  write('Share of step 1', '25');
  await button(/Try again/); // This engine cannot work out limits, and the move starts without.
  await press('Start the move');
  expect(await button('Next step: 50%')).toBeTruthy();
  expect(sent(request, '')).toEqual([
    {
      task: 'Claims triage',
      to_target_id: 't4',
      from_target_id: null,
      reason: 'Sample: v4 passed',
      steps: [
        { percent: 25, min_minutes: 60, min_requests: 500 },
        { percent: 100, min_minutes: 0, min_requests: 0 },
      ],
      limits: [],
      goes_on_alone: false,
    },
  ]);
});

it('asks which model gives the task away when several have it', async () => {
  const request = playEngine({
    'GET ': () => [200, []],
    'GET /choices': () => [200, choices],
    'GET /limits?task=Mail&to_target_id=t6&from_target_id=t2': () => [200, proposal],
    'POST ': () => [201, move()],
  });
  open();
  await press('Move a task');
  await screen.findByLabelText('Task');
  write('Task', 'Mail');
  write('New model', 't6');
  write('Reason', 'Sample');
  await press('Start the move');
  expect(await screen.findByText('Choose the model that gives the task away.')).toBeTruthy();
  expect(screen.getByText(/Then the app proposes limits/)).toBeTruthy();
  write('Model that gives the task away', 't2');
  expect(await screen.findByRole('checkbox', { name: 'Quality' })).toBeTruthy();
  await press('Start the move');
  await waitFor(() => expect(sent(request, '')[0]).toMatchObject({ from_target_id: 't2' }));
});

it('keeps the form when the engine refuses the move', async () => {
  playEngine({
    'GET ': () => [200, []],
    'GET /choices': () => [200, choices],
    'POST ': () => [
      409,
      { code: 'router.conflict', detail: '“Claims triage” moves already.', next_step: 'Wait.' },
    ],
  });
  open();
  await press('Move a task');
  await screen.findByLabelText('New model');
  write('New model', 't4');
  write('Reason', 'Sample');
  await button(/Try again/);
  await press('Start the move');
  expect(await screen.findByText('“Claims triage” moves already.')).toBeTruthy();
  expect(screen.getByLabelText<HTMLTextAreaElement>('Reason').value).toBe('Sample');
});

it('leads to the decision when a person has to say yes to the plan first', async () => {
  playEngine({
    'GET ': () => [200, []],
    'GET /choices': () => [200, choices],
    'POST ': () => [
      409,
      { code: 'registry.gate_open', detail: 'Sample: Ask first.', next_step: 'Decide.' },
    ],
  });
  open();
  await press('Move a task');
  await screen.findByLabelText('New model');
  write('New model', 't4');
  write('Reason', 'Sample');
  await button(/Try again/);
  await press('Start the move');
  const link = await screen.findByRole('link', { name: 'Open “Decisions”' });
  expect(link.getAttribute('href')).toBe('/registry/gates');
  expect(screen.getByLabelText<HTMLTextAreaElement>('Reason').value).toBe('Sample');
});

it('goes on only with a reason when the plan is not met, or when a step is left out', async () => {
  let now = move();
  const request = playEngine({
    'GET ': () => [200, [now]],
    'POST /m1/next': () => [200, now],
  });
  open();
  await press('Next step: 50%');
  expect(await screen.findByText('This step needs 82 more requests.')).toBeTruthy();
  await press('Go to 50%');
  expect(await screen.findByText('Write in one sentence why you do it.')).toBeTruthy();
  expect(sent(request, '/m1/next')).toEqual([]);

  // The plan is met now: the next step needs no reason, a jump still does.
  now = move({ needs_reason: null, missing_requests: 0 });
  write('Reason', 'Sample: enough for us');
  await press('Go to 50%');
  await waitFor(() => expect(screen.queryByLabelText('Share of the new model')).toBeNull());
  await screen.findByText(/Everything the plan asks for is there/);
  await press('Next step: 50%');
  await screen.findByLabelText('Share of the new model');
  write('Share of the new model', '100');
  expect(
    screen.getByText('A jump leaves out steps of the plan, so it needs a reason.'),
  ).toBeTruthy();
  expect(
    screen.getByText('“Sample: Claims v4” becomes the usual model for this task.'),
  ).toBeTruthy();
  await press('Go to 100%');
  expect(await screen.findByText('Write in one sentence why you do it.')).toBeTruthy();
  write('Share of the new model', '50');
  await press('Go to 50%');
  await waitFor(() =>
    expect(sent(request, '/m1/next')).toEqual([
      { reason: 'Sample: enough for us', percent: null },
      { reason: null, percent: null },
    ]),
  );
});

it('holds a step and takes a move back, both with a reason', async () => {
  let moves = [move()];
  const request = playEngine({
    'GET ': () => [200, moves],
    'POST /m1/hold': () => {
      moves = [move({ state: 'held', state_reason: 'Sample: look first' })];
      return [200, moves[0]];
    },
    'POST /m1/back': () => {
      moves = [
        move({
          state: 'taken_back',
          state_reason: 'Sample: worse',
          ended_at: '2026-12-25T10:00:00Z',
        }),
      ];
      return [200, moves[0]];
    },
  });
  open();
  await press('Hold');
  await press('Hold this step');
  expect(await screen.findByText('Write in one sentence why you do it.')).toBeTruthy();
  write('Reason', 'Sample: look first');
  await press('Hold this step');
  expect(await screen.findByText('This step is on hold.')).toBeTruthy();
  expect(screen.getByText('Sample: look first')).toBeTruthy();

  await press('Take back');
  write('Reason', 'Sample: worse');
  await press('Take it back');
  expect(await screen.findByText('No task moves now.')).toBeTruthy();
  const ended = within(screen.getByRole('grid', { name: 'Moves that have ended' }));
  expect(ended.getByText('Taken back')).toBeTruthy();
  expect(ended.getByText('“Sample: Claims v3” to “Sample: Claims v4”')).toBeTruthy();
  expect(sent(request, '/m1/hold')).toEqual([{ reason: 'Sample: look first' }]);
  expect(sent(request, '/m1/back')).toEqual([{ reason: 'Sample: worse' }]);
});

// Limits

const counted = { min_requests: 50, minutes: 10 };
const usd = (micros: number) => ({ amount_micros: String(micros), currency: 'USD' });
const proposal: LimitProposal = {
  old: {
    name: 'Sample: Claims v3',
    days: 7,
    requests: 1240,
    error_percent: 1.5,
    p95_ms: 1233.4,
    cost: usd(1400),
  },
  limits: [
    { kind: 'quality', percent: 80, action: 'to_start', min_requests: 20, minutes: 0 },
    { kind: 'errors', percent: 5, action: 'to_start', ...counted },
    { kind: 'time', milliseconds: 1850.1, action: 'step_back', ...counted },
    { kind: 'cost', cost: usd(2100), action: 'hold', ...counted },
  ],
  cost_currency: 'USD',
  cost_problem: null,
  scoring_problem: null,
  scoring_next_step: null,
};
function limit(kind: Limit['kind'], more: Partial<Limit>): Limit {
  return {
    kind,
    action: 'to_start',
    ...counted,
    budget: null,
    state: 'kept',
    measured_percent: null,
    measured_milliseconds: null,
    measured_cost: null,
    measured_requests: 50,
    over_since: null,
    spent: null,
    ...more,
  };
}
const inLimit = (name: string) =>
  within(screen.getByRole('group', { name: `Limit for the ${name}` }));
const tick = (name: string) => fireEvent.click(screen.getByRole('checkbox', { name }));
const isTicked = (name: string) => screen.getByRole<HTMLInputElement>('checkbox', { name }).checked;

async function chooseNewModel(found: LimitProposal, more: Parameters<typeof playEngine>[0] = {}) {
  const request = playEngine({
    'GET ': () => [200, []],
    'GET /choices': () => [200, choices],
    'GET /limits?task=Claims%20triage&to_target_id=t4': () => [200, found],
    'POST ': () => [201, move()],
    ...more,
  });
  open();
  await press('Move a task');
  await screen.findByLabelText('New model');
  expect(await screen.findByText(/Then the app proposes limits/)).toBeTruthy();
  write('New model', 't4');
  write('Reason', 'Sample: v4 passed');
  return request;
}

it('proposes limits from the old model, and sends those that a person has chosen', async () => {
  const request = await chooseNewModel(proposal);
  expect(
    await screen.findByText(
      '“Sample: Claims v3” had 1,240 requests of this task in the last 7 days: 1.5% of them without an answer, 95% within 1.23 s, $0.0014 for each.',
    ),
  ).toBeTruthy();
  await screen.findByRole('checkbox', { name: 'Quality' });
  // The scores cost money, so nobody gets them by accident.
  expect(['Quality', 'Errors', 'Time', 'Cost'].map(isTicked)).toEqual([false, true, true, true]);
  tick('Cost');
  fireEvent.change(inLimit('time').getByLabelText('95% of the answers within'), {
    target: { value: '2.5' },
  });
  fireEvent.change(inLimit('time').getByLabelText('Otherwise'), { target: { value: 'hold' } });
  tick('The app takes the next step by itself');
  await press('Start the move');
  await waitFor(() => expect(sent(request, '')).toHaveLength(1));
  expect(sent(request, '')[0]).toMatchObject({
    limits: [
      { kind: 'errors', percent: 5, action: 'to_start', min_requests: 50, minutes: 10 },
      { kind: 'time', milliseconds: 2500, action: 'hold', min_requests: 50, minutes: 10 },
    ],
    goes_on_alone: true,
  });
});

it('asks what the scores may cost before the quality has a limit', async () => {
  const request = await chooseNewModel(proposal);
  await screen.findByRole('checkbox', { name: 'Quality' });
  tick('Quality');
  await press('Start the move');
  expect(await screen.findByText('Quality: enter what the scores may cost at most.')).toBeTruthy();
  const quality = inLimit('quality');
  fireEvent.change(quality.getByLabelText('The scores may cost, in all'), {
    target: { value: '4' },
  });
  fireEvent.change(quality.getByLabelText('Counted: the last'), { target: { value: '1001' } });
  await press('Start the move');
  expect(
    await screen.findByText('Quality: enter a whole number of requests, from 1 to 1000.'),
  ).toBeTruthy();
  expect(sent(request, '')).toEqual([]);
  fireEvent.change(quality.getByLabelText('Counted: the last'), { target: { value: '30' } });
  await press('Start the move');
  await waitFor(() => expect(sent(request, '')).toHaveLength(1));
  expect(sent(request, '')[0].limits[0]).toEqual({
    kind: 'quality',
    percent: 80,
    milliseconds: null,
    cost: null,
    action: 'to_start',
    min_requests: 30,
    minutes: 0,
    sample_percent: 20,
    budget: usd(4_000_000),
  });
});

it('says why a value cannot have a limit, and goes on alone only with a limit', async () => {
  const request = await chooseNewModel({
    ...proposal,
    old: null,
    cost_problem: 'Nobody knows what “Sample: Claims v4” costs.',
    scoring_problem: 'The model line has no judge.',
    scoring_next_step: 'Set up a judge first.',
  });
  expect(await screen.findByText('Nobody knows what “Sample: Claims v4” costs.')).toBeTruthy();
  expect(screen.getByText('The model line has no judge. Set up a judge first.')).toBeTruthy();
  expect(screen.getByText(/these numbers are only a start/)).toBeTruthy();
  await screen.findByRole('checkbox', { name: 'Quality' });
  tick('Cost');
  tick('Quality');
  expect(['Quality', 'Errors', 'Time', 'Cost'].map(isTicked)).toEqual([false, true, true, false]);
  tick('The app takes the next step by itself');
  tick('Errors');
  tick('Time');
  expect(isTicked('The app takes the next step by itself')).toBe(false);
  expect(screen.getByText('This needs at least one limit.')).toBeTruthy();
  await press('Start the move');
  await waitFor(() => expect(sent(request, '')).toHaveLength(1));
  expect(sent(request, '')[0]).toMatchObject({ limits: [], goes_on_alone: false });
});

it('starts no move without limits only because a person was quick', async () => {
  let arrive = (_: Answer) => {};
  const request = await chooseNewModel(proposal, {
    'GET /limits?task=Claims%20triage&to_target_id=t4': () =>
      new Promise((resolve) => {
        arrive = resolve;
      }),
  });
  await press('Start the move');
  expect(await screen.findByText('Wait until the limits are worked out.')).toBeTruthy();
  expect(sent(request, '')).toEqual([]);
  arrive([200, proposal]);
  expect(await screen.findByText(/had 1,240 requests/)).toBeTruthy();
  await waitFor(() =>
    expect(screen.queryByText('Wait until the limits are worked out.')).toBeNull(),
  );
  await screen.findByRole('checkbox', { name: 'Quality' });
  await press('Start the move');
  await waitFor(() => expect(sent(request, '')[0]?.limits).toHaveLength(3));
});

it('says it when the limits cannot be worked out, and a move can still start', async () => {
  let answer: Answer = [500, {}];
  const request = await chooseNewModel(proposal, {
    'GET /limits?task=Claims%20triage&to_target_id=t4': () => answer,
  });
  expect(await button(/Try again/)).toBeTruthy();
  answer = [200, proposal];
  await press(/Try again/);
  expect(await screen.findByText(/had 1,240 requests/)).toBeTruthy();
  answer = [500, {}];
  write('New model', '');
  write('New model', 't4');
  expect(await button(/Try again/)).toBeTruthy();
  await press('Start the move');
  await waitFor(() => expect(sent(request, '')[0]).toMatchObject({ limits: [] }));
});

it('shows for each limit what was measured, and never by colour alone', async () => {
  const limits = [
    limit('quality', {
      percent: 80,
      min_requests: 20,
      minutes: 0,
      state: 'too_few',
      measured_percent: 91.7,
      measured_requests: 12,
      sample_percent: 20,
      budget: usd(5_000_000),
      spent: usd(320_000),
    }),
    limit('errors', { percent: 5, measured_percent: 2 }),
    limit('time', {
      milliseconds: 1850,
      action: 'step_back',
      state: 'over',
      measured_milliseconds: 2412,
      over_since: '2026-12-25T10:00:00Z',
    }),
    limit('cost', {
      cost: usd(2100),
      action: 'hold',
      state: 'not_measured',
      measured_requests: 0,
    }),
  ];
  playEngine({ 'GET ': () => [200, [move({ limits, goes_on_alone: true, missing_requests: 0 })]] });
  open();
  const table = within(await screen.findByRole('grid', { name: 'Limits of “Claims triage”' }));
  for (const words of [
    'At least 80% good answers',
    '91.7%',
    'Too few: 12 of 20',
    'At once: go back to the start',
    'At most 5% errors',
    'Kept',
    '95% of the answers within 1.85 s',
    '2.41 s',
    /^Over the limit since /,
    'After 10 minutes: go back one step',
    'At most $0.0021 for each request',
    'Cannot be measured',
    'After 10 minutes: hold the step',
  ]) {
    expect(table.getByText(words)).toBeTruthy();
  }
  expect(screen.getByText(/The scores have cost \$0.32 of \$5.00/)).toBeTruthy();
  expect(screen.getByText(/The app goes on by itself/)).toBeTruthy();
});

it('shows what the app did by itself until a person has seen it', async () => {
  const alert = 'Sample: 12% errors, the limit is 5%. At 10:12 UTC the app put this step on hold.';
  let moves = [
    move({ alert, alert_at: '2026-12-25T10:12:00Z', state: 'held', state_reason: alert }),
  ];
  let answer: Answer = [500, {}];
  const request = playEngine({
    'GET ': () => [200, moves],
    'POST /m1/seen': () => answer,
  });
  open();
  expect(await screen.findByText('The app acted on the move of “Claims triage”.')).toBeTruthy();
  expect(screen.getByText(alert)).toBeTruthy();
  // The card does not say the same again.
  expect(screen.getByText('This step is on hold.')).toBeTruthy();
  await press('I have seen it');
  expect(await screen.findByRole('alert')).toBeTruthy();
  moves = [move({ state: 'held', state_reason: 'Sample: seen' })];
  answer = [200, moves[0]];
  await press('I have seen it');
  await waitFor(() => expect(screen.queryByText(alert)).toBeNull());
  expect(sent(request, '/m1/seen')).toEqual([null, null]);
});
