import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { ShadowsScreen } from './ShadowsScreen';
import { addsWords, type Shadow, type ShadowChoices, type ShadowEstimate } from './shadows';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

type Answer = [status: number, body: unknown];
const SHADOWS = '/api/v1/router/shadows';

/** Play the engine. The key is the method and the path below the shadows. */
function playEngine(answers: Record<string, () => Answer>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    await new Promise((resolve) => setTimeout(resolve, 5));
    const key = `${method} ${path.replace(SHADOWS, '').replace(/\?.*/, '')}`;
    const [status, value] = answers[key]?.() ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request };
  return request;
}

const sent = (request: ReturnType<typeof playEngine>, path: string) =>
  request.mock.calls
    .map(([call]) => call)
    .filter((call) => call.method === 'POST' && call.path === `${SHADOWS}${path}`)
    .map((call) => JSON.parse(call.body ?? 'null'));

function open() {
  render(
    <MemoryRouter>
      <ShadowsScreen params={{}} query={new URLSearchParams('project=p1')} />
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
const usd = (amount: number) => ({ amount_micros: String(amount * 1_000_000), currency: 'USD' });
const noScores: Shadow['scores'] = {
  pairs: 0,
  only_real: 0,
  only_shadow: 0,
  real_good_percent: null,
  shadow_good_percent: null,
  difference_low: null,
  difference_high: null,
  verdict: 'too_few',
  waiting: 0,
  not_scored: 0,
};
function shadow(more: Partial<Shadow> = {}): Shadow {
  return {
    id: 's1',
    task: 'Claims triage',
    target_id: 't2',
    target_name: 'Sample: Large model',
    percent: 10,
    is_active: true,
    is_scored: true,
    problem: null,
    scoring_problem: null,
    reason: 'Sample: is it as good?',
    started_at: '2026-12-25T09:00:00Z',
    started_by: 'Local user',
    ends_at: '2027-01-01T09:00:00Z',
    ended_at: null,
    ended_by: null,
    end_reason: null,
    limit: usd(20),
    spent: usd(5),
    without_price: 0,
    answers: 120,
    calls_tools: 0,
    failed: [],
    skipped: [],
    real_p50_ms: 800,
    real_p95_ms: 2100,
    p50_ms: 400,
    p95_ms: 900,
    costs: [{ requests: 118, real: usd(4), shadow: usd(1) }],
    without_cost: 2,
    scores: noScores,
    ...more,
  };
}
const choices: ShadowChoices = {
  tasks: [
    {
      task: 'Letters',
      has_shadow: true,
      now: [],
      models: [],
      scoring_problem: null,
      scoring_next_step: null,
    },
    {
      task: 'Claims triage',
      has_shadow: false,
      now: [{ target_id: 't1', name: 'Sample: Small model', problem: null }],
      models: [
        { target_id: 't2', name: 'Sample: Large model', problem: null },
        {
          target_id: 't3',
          name: 'Sample: New model',
          problem: '“Sample: New model” has no test result.',
        },
      ],
      scoring_problem: null,
      scoring_next_step: null,
    },
    {
      task: 'Mail',
      has_shadow: false,
      now: [{ target_id: 't1', name: 'Sample: Small model', problem: null }],
      models: [{ target_id: 't4', name: 'Sample: Own model', problem: null }],
      scoring_problem: 'This model line has no frontier model.',
      scoring_next_step: 'Choose one in its settings.',
    },
  ],
  max_days: 30,
  least_pairs: 30,
};
function estimate(more: Partial<ShadowEstimate> = {}): ShadowEstimate {
  return {
    days: 7,
    requests: 7000,
    shadows_per_day: 100,
    cost_now_per_day: [usd(10)],
    without_cost: 0,
    is_free: false,
    cost_per_day: usd(2),
    adds_percent: 20,
    currency: 'USD',
    ...more,
  };
}

it('shows cost, time and quality of the shadow beside the real answers', async () => {
  const scores: Shadow['scores'] = {
    ...noScores,
    pairs: 60,
    only_real: 3,
    only_shadow: 18,
    real_good_percent: 60,
    shadow_good_percent: 85,
    difference_low: 11.2,
    difference_high: 38.1,
    verdict: 'better',
    waiting: 4,
  };
  playEngine({ 'GET ': () => [200, [shadow({ scores })]] });
  open();
  expect(await screen.findByText('Running')).toBeTruthy();
  const table = screen.getByRole('grid', { name: /Claims triage.* beside the real answers/ });
  const cells = within(table)
    .getAllByRole('row')
    .map((row) => [...row.children].map((cell) => cell.textContent));
  expect(cells).toEqual([
    ['The same requests', 'Real answers', 'In shadow', 'Measured with'],
    ['Good answers', '60%', '85%', '60 scored pairs'],
    ['Cost', '$4.00', '$1.00', '118 requests'],
    ['Half of the answers are faster than', '800 ms', '400 ms', '120 requests'],
    ['95% of the answers are faster than', '2,100 ms', '900 ms', '120 requests'],
  ]);
  expect(
    screen.getByText(/2 answers whose cost, or that of the real one, is not known/),
  ).toBeTruthy();
  expect(screen.getByText('$5.00 of $20.00, with the scores')).toBeTruthy();
  expect(screen.getByText('The shadow is better')).toBeTruthy();
  expect(
    screen.getByText(/shadow was good in 18 of 60 pairs, only the real answer in 3/),
  ).toBeTruthy();
  expect(screen.getByText(/differs by \+11\.2 to \+38\.1 points/)).toBeTruthy();
  expect(screen.getByText(/4 pairs wait for it/)).toBeTruthy();
});

it('says in words why there is no answer, and why the shadow rests', async () => {
  playEngine({
    'GET ': () => [
      200,
      [
        shadow({
          problem: '“Sample: Large model” lost its test result.',
          is_scored: false,
          failed: [{ code: 'router.model_too_slow', count: 3 }],
          skipped: [
            { code: 'router.shadow_runs_a_tool', count: 7 },
            { code: 'router.shadow_too_busy', count: 2 },
          ],
        }),
      ],
    ],
  });
  open();
  expect(await screen.findByText('No answers now')).toBeTruthy();
  expect(screen.getByText(/lost its test result. The real answers go on as before/)).toBeTruthy();
  expect(screen.getByText('Nobody scores these answers.')).toBeTruthy();
  expect(screen.getByText('120, and 3 failed')).toBeTruthy();
  expect(screen.getByText('The model did not start to answer in time.')).toBeTruthy();
  expect(
    screen.getByText(/would have run a tool, such as a web search. Only the real/),
  ).toBeTruthy();
  expect(screen.getByText(/real requests come first/)).toBeTruthy();
});

it('explains itself when there is no shadow yet', async () => {
  playEngine({ 'GET ': () => [200, []] });
  open();
  expect(await screen.findByText('No model has worked in shadow yet')).toBeTruthy();
  expect(screen.getByText(/No agent gets these answers and none waits for them/)).toBeTruthy();
});

it('shows the engine problem and tries again', async () => {
  let fails = true;
  playEngine({
    'GET ': () =>
      fails
        ? [500, { title: 'Sample: the engine failed', status: 500, code: 'x', next_step: '' }]
        : [200, []],
  });
  open();
  const again = await button(/try again/i);
  fails = false;
  fireEvent.click(again);
  expect(await screen.findByText('No model has worked in shadow yet')).toBeTruthy();
});

it('shows before the start that the shadow doubles the cost', async () => {
  const request = playEngine({
    'GET ': () => [200, []],
    'GET /choices': () => [200, choices],
    'GET /estimate': () => [200, estimate({ cost_per_day: usd(10), adds_percent: 100 })],
    'POST ': () => [201, shadow()],
  });
  open();
  await press('Start a shadow');
  const model = await screen.findByLabelText('Model in shadow');
  // A task that has a shadow is not offered, so the first free one is chosen.
  expect((screen.getByLabelText('Task') as HTMLSelectElement).value).toBe('Claims triage');
  expect(screen.getByText(/The real answers come from “Sample: Small model”/)).toBeTruthy();
  expect(screen.getByText('“Sample: New model” has no test result.')).toBeTruthy();
  expect(within(model).getByRole<HTMLOptionElement>('option', { name: /New model/ }).disabled).toBe(
    true,
  );
  fireEvent.change(model, { target: { value: 't2' } });
  write('Share of the requests', '100');
  expect(
    await screen.findByText(
      'With 100% of the requests, the shadow adds about $10.00 a day, 100% more than the task costs now.',
    ),
  ).toBeTruthy();
  expect(screen.getByText(/about twice as much as now/)).toBeTruthy();
  expect(screen.getByText(/Nobody can say before how much that is/)).toBeTruthy();
  expect(sent(request, '')).toEqual([]);

  const [dialog] = screen.getAllByRole('dialog');
  if (!dialog) throw new Error('The form is not open.');
  const start = within(dialog).getByRole('button', { name: 'Start the shadow' });
  fireEvent.click(start);
  expect(await screen.findByText('Enter an amount above zero.')).toBeTruthy();
  expect(screen.getByText('Write in one sentence why you do it.')).toBeTruthy();
  write('Limit', '12.5');
  write('Reason', ' Sample: is it as good? ');
  fireEvent.click(start);
  await waitFor(() =>
    expect(sent(request, '')).toEqual([
      {
        task: 'Claims triage',
        target_id: 't2',
        percent: 100,
        days: 7,
        is_scored: true,
        reason: 'Sample: is it as good?',
        limit: { amount_micros: '12500000', currency: 'USD' },
      },
    ]),
  );
});

it('needs no limit when neither the answers nor the scores cost money', async () => {
  const request = playEngine({
    'GET ': () => [200, []],
    'GET /choices': () => [200, choices],
    'GET /estimate': () => [
      200,
      estimate({ is_free: true, cost_per_day: usd(0), adds_percent: 0 }),
    ],
    'POST ': () => [201, shadow()],
  });
  open();
  await press('Start a shadow');
  fireEvent.change(await screen.findByLabelText('Task'), { target: { value: 'Mail' } });
  fireEvent.change(screen.getByLabelText('Model in shadow'), { target: { value: 't4' } });
  expect(await screen.findByText(/No answer of this model costs money for itself/)).toBeTruthy();
  expect(screen.getByText(/has no frontier model. Choose one in its settings/)).toBeTruthy();
  await waitFor(() => expect(screen.queryByLabelText('Limit')).toBeNull());
  write('Reason', 'Sample');
  await press('Start the shadow');
  await waitFor(() => expect(sent(request, '')).toMatchObject([{ is_scored: false, limit: null }]));
});

it('sends the person to the prices when the model has none', async () => {
  playEngine({
    'GET ': () => [200, []],
    'GET /choices': () => [200, choices],
    'GET /estimate': () => [200, estimate({ currency: null, cost_per_day: null })],
  });
  open();
  await press('Start a shadow');
  fireEvent.change(await screen.findByLabelText('Model in shadow'), { target: { value: 't2' } });
  const link = await screen.findByRole('link', { name: 'Enter the price first' });
  expect(link.getAttribute('href')).toBe('/router/prices');
});

it('says so when nobody can estimate the costs', () => {
  expect(addsWords(estimate({ requests: 0, cost_per_day: null }), '10')).toMatch(/Nobody asked/);
  expect(addsWords(estimate({ cost_per_day: null }), '10')).toMatch(/has a known length/);
  expect(addsWords(estimate({ cost_per_day: null, currency: null }), '10')).toMatch(
    /price .* is not known/,
  );
  expect(addsWords(estimate({ adds_percent: null }), '10')).toBe(
    'With 10% of the requests, the shadow adds about $2.00 a day.',
  );
});

it('ends a shadow with a reason and keeps its results', async () => {
  let list = [shadow()];
  const request = playEngine({
    'GET ': () => [200, list],
    'POST /s1/stop': () => {
      list = [
        shadow({
          is_active: false,
          ended_at: '2026-12-26T09:00:00Z',
          ended_by: 'Local user',
          end_reason: 'Sample: seen enough',
        }),
      ];
      return [200, list[0]];
    },
  });
  open();
  await press('End the shadow');
  expect(
    await screen.findByText(/The real answers go on as before, and the results stay/),
  ).toBeTruthy();
  write('Reason', 'Sample: seen enough');
  const dialogs = screen.getAllByRole('dialog');
  const last = dialogs.at(-1);
  if (!last) throw new Error('The form is not open.');
  fireEvent.click(within(last).getByRole('button', { name: 'End the shadow' }));
  await waitFor(() =>
    expect(sent(request, '/s1/stop')).toEqual([{ reason: 'Sample: seen enough' }]),
  );
  expect(await screen.findByText('No model works in shadow now.')).toBeTruthy();
  const ended = screen.getByRole('grid', { name: 'Shadows that have ended' });
  expect(within(ended).getByText(/Sample: seen enough/)).toBeTruthy();
});
