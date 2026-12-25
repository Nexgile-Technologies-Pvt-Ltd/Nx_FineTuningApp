import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { RightsProvider } from '../../app/rights';
import {
  type Confidence,
  type ConfidenceTest,
  type HardCases,
  type Numbers,
  resultOf,
  type TaskShare,
} from './confidence';
import { HardCasesScreen, HardCaseWarnings } from './HardCasesScreen';

// The simulated browser has no dialogs yet.
HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
  this.open = true;
};
HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
  this.open = false;
};

type Answer = [status: number, body: unknown];

function playEngine(answers: Record<string, (call: { query: string; body: string }) => Answer>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    // A real engine takes a moment, and the screen draws itself meanwhile.
    await new Promise((resolve) => setTimeout(resolve, 5));
    const url = new URL(path, 'http://engine');
    const [status, value] = answers[`${method} ${url.pathname.replace('/api/v1/router', '')}`]?.({
      query: url.search,
      body: String(body),
    }) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(value) };
  });
  window.nx = { request };
  return request;
}

const open = () =>
  render(
    <MemoryRouter>
      <HardCasesScreen params={{}} query={new URLSearchParams()} />
    </MemoryRouter>,
  );
const row = async (name: RegExp) => within(await screen.findByRole('row', { name }));

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

// Every name and number in this file is made up.
const usd = (dollars: number) => ({ amount_micros: String(dollars * 1_000_000), currency: 'USD' });

const share = (more: Partial<TaskShare> = {}): TaskShare => ({
  task: 'Claims',
  rule_name: 'Unsure',
  model_name: 'Sample: Strong',
  requests: 200,
  raised: 60,
  share_percent: 30,
  warn_above_percent: 20,
  is_too_many: true,
  signals: { failed_check: 10, low_confidence: 55, unfamiliar: 0 },
  not_allowed: 2,
  failed: 0,
  waiting: 3,
  without_confidence: 4,
  cost: [usd(12)],
  cost_of_stronger: [usd(8)],
  cost_of_unused: [usd(1)],
  cost_is_complete: true,
  ...more,
});
const shares = (...tasks: TaskShare[]): HardCases => ({ days: 30, least_requests: 50, tasks });

const numbers = (more: Partial<Numbers> = {}): Numbers => ({
  right: 150,
  wrong: 50,
  verdict: 'useful',
  ranks_right_percent: 81.2,
  ranks_right_low_percent: 74,
  at_limits: [
    { limit: 0.5, caught: 12, needless: 3, sent_percent: 7.5 },
    { limit: 0.6, caught: 25, needless: 9, sent_percent: 17 },
  ],
  ...more,
});
const test = (more: Partial<ConfidenceTest> = {}): ConfidenceTest => ({
  id: 'check-1',
  state: 'done',
  started_at: '2026-12-25T10:00:00Z',
  finished_at: '2026-12-25T10:05:00Z',
  test_set_id: 'set-1',
  test_set_version: 1,
  job_id: 'job-1',
  questions: 200,
  without_answer: 0,
  says_confidence: true,
  numbers: numbers(),
  problem: null,
  next_step: null,
  ...more,
});
const known = (
  last: ConfidenceTest | null,
  more: Partial<Confidence['tasks'][number]> = {},
): Confidence => ({
  most_questions: 200,
  tasks: [
    {
      task: 'Claims',
      rule_name: 'Unsure',
      least_confidence: 0.6,
      models: [{ target_id: 'small', name: 'Sample: Small', problem: null, test: last }],
      training: [],
      ...more,
    },
  ],
});

it('shows the share, the signs and the cost, and warns above the limit', async () => {
  playEngine({
    'GET /hard-cases': () => [
      200,
      shares(share(), share({ task: null, rule_name: null, is_too_many: false, raised: 0 })),
    ],
    'GET /confidence': () => [200, known(null)],
  });
  open();
  const claims = await row(/Rule “Unsure”, to Sample: Strong/);
  claims.getByText('60 (30%)');
  claims.getByText('Above the limit of 20%');
  const signs = claims.getAllByText(/×/).map((sign) => sign.textContent);
  expect(signs).toEqual(['55 × the model was unsure', '10 × something wrong with the answer']);
  claims.getByText(/^2 stayed, because .* not allowed. 3 had their answer already/);
  claims.getByText('First answers that nobody got: $1.00');
  screen.getByText('“Claims”: 30% of the requests went to the stronger model.');
  (await row(/Without a known task/)).getByText('No rule for hard cases');
});

it('asks for another time', async () => {
  const request = playEngine({
    'GET /hard-cases': () => [200, shares()],
    'GET /confidence': () => [200, known(null)],
  });
  open();
  await screen.findByText('No requests in this time');
  fireEvent.change(screen.getByLabelText('Time'), { target: { value: '90' } });
  await waitFor(() =>
    expect(request.mock.calls.some(([call]) => call.path.endsWith('days=90'))).toBe(true),
  );
});

it('starts a test after a question about its cost, and shows the result', async () => {
  let last: ConfidenceTest | null = null;
  const request = playEngine({
    'GET /hard-cases': () => [200, shares(share())],
    'GET /confidence': () => [200, known(last)],
    'POST /confidence/tests': () => {
      last = test({ state: 'running', numbers: null, finished_at: null, says_confidence: null });
      return [202, last];
    },
  });
  open();
  fireEvent.click(await screen.findByRole('button', { name: 'Test Sample: Small, Claims' }));
  const dialog = within(await screen.findByRole('alertdialog'));
  dialog.getByText(/up to 200 questions/);
  fireEvent.click(dialog.getByRole('button', { name: 'Start the test' }));
  await screen.findByText('The test runs');
  const started = request.mock.calls.find(([call]) => call.method === 'POST')?.[0];
  expect(JSON.parse(String(started?.body))).toEqual({ task: 'Claims', target_id: 'small' });
  expect(screen.queryByRole('alertdialog')).toBeNull();

  last = test();
  await screen.findByText('It shows mistakes', {}, { timeout: 4000 });
  fireEvent.click(screen.getByRole('button', { name: 'Limits for Sample: Small, Claims' }));
  const rule = await row(/Your rule/);
  rule.getByText('60%');
  rule.getByText('25 of 50');
  rule.getByText('9 of 150');
});

it('keeps the question open when the test cannot start', async () => {
  const problem = {
    title: 'No',
    status: 409,
    code: 'router.confidence_check_not_possible',
    detail: 'The model line of “Claims” has no test set.',
    next_step: 'Write a test set for this model line first.',
  };
  playEngine({
    'GET /hard-cases': () => [200, shares(share())],
    'GET /confidence': () => [200, known(null)],
    'POST /confidence/tests': () => [409, problem],
  });
  open();
  fireEvent.click(await screen.findByRole('button', { name: 'Test Sample: Small, Claims' }));
  const dialog = within(await screen.findByRole('alertdialog'));
  fireEvent.click(dialog.getByRole('button', { name: 'Start the test' }));
  await dialog.findByText(/has no test set/);
});

it('says in words what a test found', () => {
  const words = (more: Partial<ConfidenceTest>) => resultOf(test(more)).words;
  expect(resultOf(test()).why).toMatch(/in 81.2% of the cases. 50% is a coin toss/);
  expect(words({ numbers: numbers({ verdict: 'means_little' }) })).toBe('It means little');
  expect(words({ says_confidence: false, numbers: null })).toBe('No such value');
  const few = resultOf(test({ numbers: numbers({ verdict: 'too_few', wrong: 1 }) }));
  expect(few.why).toBe('1 answer was wrong, and 150 right. It takes at least 10 of each.');
  const failed = {
    state: 'failed',
    numbers: null,
    problem: 'It broke.',
    next_step: 'Look.',
  } as const;
  expect(resultOf(test(failed)).why).toBe('It broke. Look.');
});

it('says what it does not know: no model, no profile', async () => {
  const training = [
    { name: 'Sample: v3', is_ready: true, questions: 1200, problem: null },
    { name: 'Sample: v4', is_ready: false, questions: 0, problem: null },
    { name: 'Sample: Small', is_ready: false, questions: 0, problem: 'It was not trained here.' },
  ];
  playEngine({
    'GET /hard-cases': () => [200, shares()],
    'GET /confidence': () => [200, known(null, { models: [], training })],
  });
  open();
  await screen.findByText('Some tasks have no model that can be tested.');
  (await row(/Sample: v3/)).getByText('Known from 1,200 questions');
  (await row(/Sample: v4/)).getByText('The app has not read it yet');
  (await row(/Sample: Small/)).getByText(/No question counts as unfamiliar/);
});

it('offers no test to somebody who may only look', async () => {
  playEngine({
    'GET /hard-cases': () => [200, shares(share())],
    'GET /confidence': () => [200, known(test())],
  });
  render(
    <MemoryRouter>
      <RightsProvider mine={{ everywhere: ['look'], projects: [] }}>
        <HardCasesScreen params={{}} query={new URLSearchParams()} />
      </RightsProvider>
    </MemoryRouter>,
  );
  await screen.findByRole('button', { name: /^Limits for/ });
  expect(screen.queryByRole('button', { name: /^Test/ })).toBeNull();
});

it('warns on the screen of the policy, too', async () => {
  playEngine({
    'GET /hard-cases': () => [200, shares(share(), share({ task: 'Fraud', is_too_many: false }))],
  });
  render(<HardCaseWarnings />);
  await screen.findByText(/“Claims”: 30% of the requests/);
  expect(screen.queryByText(/“Fraud”/)).toBeNull();
});
