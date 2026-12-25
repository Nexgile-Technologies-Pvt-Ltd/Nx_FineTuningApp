import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { MovesScreen } from './MovesScreen';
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
function playEngine(answers: Record<string, () => Answer>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    // A real engine takes a moment, and the screen draws itself meanwhile.
    await new Promise((resolve) => setTimeout(resolve, 5));
    const [status, value] = answers[`${method} ${path.replace(ROLLOUTS, '')}`]?.() ?? [404, {}];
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
    .map((call) => JSON.parse(call.body ?? 'null'));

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
    },
  ]);
});

it('asks which model gives the task away when several have it', async () => {
  const request = playEngine({
    'GET ': () => [200, []],
    'GET /choices': () => [200, choices],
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
  write('Model that gives the task away', 't2');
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
  await press('Start the move');
  expect(await screen.findByText('“Claims triage” moves already.')).toBeTruthy();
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
