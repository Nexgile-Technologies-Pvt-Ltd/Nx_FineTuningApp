import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it } from 'vitest';
import type { Bridge } from '../../../../shared/bridge';
import { FitScreen } from '../FitScreen';
import type { Comparison } from './ComparisonView';

const PROJECT = '0193f000-0000-7000-8000-000000000001';
const LINE = '0193f000-0000-7000-8000-000000000002';
const usd = (micros: number) => ({ amount_micros: String(micros), currency: 'USD' });

/** Made-up results. */
type Result = Comparison['results'][number];
const option = (kind: Result['option']['kind'], label: string): Result['option'] => ({
  key: kind,
  kind,
  label,
  model_id: 'sample-model',
  prompt_id: null,
  not_tested: null,
  switched_off: false,
  downloads: [],
});
const result = (more: Partial<Result> & Pick<Result, 'option'>): Result => ({
  state: 'succeeded',
  cases_done: 200,
  cases_total: 200,
  score: { cases: 200, passed: 184, errors: 0, rate: 0.92, low: 0.873, high: 0.954 },
  passes: true,
  assessment: 'Every rule passed.',
  cost_per_1000: usd(2_000_000),
  latency_p50_ms: 900,
  latency_p95_ms: 1_840,
  problem: null,
  run_id: null,
  suggested: false,
  as_good_as_best: true,
  ...more,
});
const finished: Comparison = {
  id: '0193f000-0000-7000-8000-000000000009',
  line_id: LINE,
  created_at: '2026-12-25T10:00:00Z',
  cancelled_at: null,
  test_set_id: 'set',
  test_set_name: 'Sample cases',
  test_set_version: 2,
  newer_test_set: null,
  running: false,
  headline: 'Sample small is good enough, with 180 of 200 cases.',
  detail: 'It costs 0.10 USD for 1,000 cases.',
  results: [
    result({ option: option('current_prompt', 'Sample big, current prompt') }),
    result({
      option: option('small_model', 'Sample small'),
      score: { cases: 200, passed: 180, errors: 3, rate: 0.9, low: 0.85, high: 0.938 },
      cost_per_1000: null,
      suggested: true,
    }),
    result({
      option: {
        ...option('retrieval', 'With retrieval'),
        not_tested: 'There are no documents for retrieval.',
      },
      state: null,
      score: null,
      passes: null,
      cases_done: 0,
      cases_total: 0,
    }),
  ],
};

interface Engine {
  comparisons: Comparison[];
  allowed: boolean;
  sent: { path: string; body: Record<string, unknown> }[];
}
let engine: Engine;

const prompt = {
  id: 'prompt-1',
  line_id: LINE,
  number: 1,
  source: 'typed',
  text: 'Sample: decide the claim.',
  note: 'The one in use.',
  based_on: null,
  created_at: '2026-12-25T09:00:00Z',
};

function answer(path: string): unknown {
  switch (path) {
    case '/api/v1/fit/lines':
      return [{ id: LINE, name: 'Sample letters', is_archived: false }];
    case '/api/v1/fit/start-check':
      return {
        allowed: true,
        code: 'fits',
        reason: '',
        next_step: '',
        estimate_id: null,
        notes: [],
      };
    case '/api/v1/fit/options/setup':
      return {
        test_sets: [
          { id: 'set', name: 'Sample cases', version: 2, open_cases: 200, blind_cases: 100 },
        ],
        models: [
          { id: 'sample-big', name: 'Sample big', here: false, per_million: usd(8_000_000) },
          { id: 'sample-small', name: 'Sample small', here: true, per_million: null },
        ],
        downloads: [],
        datasets: [{ id: 'data', name: 'Sample pairs, version 1' }],
        has_passages: false,
        model_id: 'sample-big',
        question_tokens: 1200,
      };
    case '/api/v1/fit/prompts':
    case '/api/v1/fit/prompts/prompt-1/improve':
      return [prompt];
    case '/api/v1/fit/options/plan':
      return {
        options: [
          option('current_prompt', 'Sample big, current prompt'),
          { ...option('retrieval', 'With retrieval'), not_tested: 'Out of date.' },
        ],
        prompt: prompt.text,
        starts_plain: false,
        cases: 200,
        most_cost: usd(4_500_000),
        cost_note: 'If every answer has the full length.',
        allowed: engine.allowed,
        budget_reason: engine.allowed ? '' : 'Only 1 USD is left.',
        budget_next_step: 'Raise the budget.',
      };
    case '/api/v1/fit/options':
      return engine.comparisons;
    default:
      return [];
  }
}

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
});
afterEach(cleanup);

function open(more: Partial<Engine> = {}) {
  engine = { comparisons: [], allowed: true, sent: [], ...more };
  const request: Bridge['request'] = async ({ method, path, body }) => {
    const [place = ''] = path.split('?');
    if (method === 'POST') {
      engine.sent.push({ path: place, body: body ? JSON.parse(String(body)) : {} });
      if (place === '/api/v1/fit/options') engine.comparisons = [{ ...finished, running: false }];
    }
    const found = place.endsWith('/options') && method === 'POST' ? finished : answer(place);
    return { status: 200, contentType: 'application/json', body: JSON.stringify(found) };
  };
  window.nx = { request, api: {}, files: {} } as unknown as Bridge;
  render(
    <MemoryRouter initialEntries={['/fit?part=options']}>
      <FitScreen params={{}} query={new URLSearchParams()} projectId={PROJECT} />
    </MemoryRouter>,
  );
}
const sentTo = (path: string) => engine.sent.filter((it) => it.path === path);

it('shows one line for each option, with what is not known and what went wrong', async () => {
  open({ comparisons: [{ ...finished, newer_test_set: 3 }] });
  expect(await screen.findByText(finished.headline)).toBeTruthy();
  expect(screen.getByText(/version 2 of “Sample cases”/)).toBeTruthy();
  expect(screen.getByText('The test set has changed since then')).toBeTruthy();
  const table = screen.getByLabelText('Result of each option');
  const small = within(table)
    .getByText('Sample small, smaller model')
    .closest('[role="row"], tr') as HTMLElement;
  expect(small.textContent).toContain('Passes, suggested');
  expect(small.textContent).toContain('180 of 200');
  expect(small.textContent).toContain('85% to 93.8%');
  expect(small.textContent).toContain('not known');
  expect(small.textContent).toContain('3 cases have no answer, and count as wrong.');
  expect(within(table).getByText('Not tested')).toBeTruthy();
  expect(within(table).getByText('There are no documents for retrieval.')).toBeTruthy();
});

it('asks for a reason, shows the cost, and only then starts', async () => {
  open();
  expect(await screen.findByText('The cheaper options have not been tested yet')).toBeTruthy();
  fireEvent.click(await screen.findByLabelText('With retrieval'));
  const look = screen.getByRole('button', { name: 'See what it costs' });
  fireEvent.click(look);
  expect(await screen.findByText('Write why it is not tested.')).toBeTruthy();
  expect(engine.sent).toEqual([]);
  fireEvent.change(screen.getByLabelText('Why it is not tested'), {
    target: { value: 'Out of date.' },
  });
  fireEvent.change(screen.getByLabelText(/^Smaller model/), { target: { value: 'sample-small' } });
  fireEvent.click(look);
  const dialog = await screen.findByRole('dialog');
  expect(within(dialog).getByText('This costs at most $4.50.')).toBeTruthy();
  expect(sentTo('/api/v1/fit/options')).toEqual([]);
  expect(sentTo('/api/v1/fit/options/plan')[0]?.body).toEqual({
    line_id: LINE,
    test_set_id: 'set',
    model_id: 'sample-big',
    prompt_id: 'prompt-1',
    improved_prompt_id: null,
    small_models: ['sample-small'],
    off: { retrieval: 'Out of date.' },
    question_tokens: 1200,
  });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Start the test' }));
  expect(await screen.findByText(finished.headline)).toBeTruthy();
  expect(sentTo('/api/v1/fit/options')[0]?.body.seen_cost).toEqual(usd(4_500_000));
});

it('does not start over the budget', async () => {
  open({ allowed: false });
  fireEvent.click(await screen.findByRole('button', { name: 'See what it costs' }));
  const dialog = await screen.findByRole('dialog');
  expect(within(dialog).getByText('The budget does not allow this test')).toBeTruthy();
  fireEvent.click(within(dialog).getByRole('button', { name: 'Start the test' }));
  expect(sentTo('/api/v1/fit/options')).toEqual([]);
});

it('improves a prompt and says that the test set is never read', async () => {
  open();
  fireEvent.click(await screen.findByRole('button', { name: 'Improve prompt' }));
  const dialog = await screen.findByRole('dialog');
  expect(within(dialog).getByText(/It never reads the test set/)).toBeTruthy();
  fireEvent.change(within(dialog).getByLabelText('Examples'), { target: { value: '50' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Improve prompt' }));
  expect(await within(dialog).findByText('Enter a number from 1 to 20.')).toBeTruthy();
  fireEvent.change(within(dialog).getByLabelText('Examples'), { target: { value: '8' } });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Improve prompt' }));
  await waitFor(() => expect(sentTo('/api/v1/fit/prompts/prompt-1/improve')).toHaveLength(1));
  expect(sentTo('/api/v1/fit/prompts/prompt-1/improve')[0]?.body).toEqual({
    dataset_version_id: 'data',
    examples: 8,
    model_id: null,
  });
});
