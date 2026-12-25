import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { ReplayCard } from './ReplayCard';
import { costChange, costLine, type Replay, type ReplayTask, type Side, timeLine } from './replay';

// Every name and number in this file is made up.
const usd = (micros: number) => ({ amount_micros: String(micros), currency: 'USD' });
const side = (more: Partial<Side> = {}): Side => ({
  known_cost: [usd(184_200)],
  estimated_cost: [],
  without_cost: 0,
  p50_ms: 900,
  p95_ms: 1400,
  estimated_times: 0,
  without_time: 0,
  test_rate: 0.98,
  without_tests: 0,
  ...more,
});
const claims: ReplayTask = {
  task: 'Claims triage',
  requests: 50,
  moved: 30,
  refused: 0,
  moved_anyway: 0,
  hard_cases_unknown: false,
  before: side(),
  draft: side({
    known_cost: [usd(4_200)],
    estimated_cost: [usd(6_300)],
    p50_ms: 200,
    p95_ms: 250,
    estimated_times: 30,
    test_rate: 0.95,
  }),
  ways: [{ from_name: 'Sample: Strong', to_name: 'Sample: Small', requests: 30 }],
};
const found: Replay = {
  since: '2026-11-25T10:00:00Z',
  until: '2026-12-25T10:00:00Z',
  prices: 'then',
  prices_changed: false,
  requests: 50,
  replayed: 50,
  every: 1,
  without_answer: 0,
  without_agent: 0,
  unknown_names: 0,
  can_measure: false,
  why_not: 'The texts of these requests were not stored. Only the cost is worked out from them.',
  total: { ...claims, task: null },
  tasks: [claims],
};

function playEngine(answer: Replay, status = 200) {
  const request = vi.fn<Bridge['request']>(async () => {
    await new Promise((resolve) => setTimeout(resolve, 5));
    return { status, contentType: 'application/json', body: JSON.stringify(answer) };
  });
  window.nx = { request };
  return request;
}

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

const replay = () => fireEvent.click(screen.getByRole('button', { name: /^Replay/ }));

it('asks the engine only when somebody wants it, and says what is known and what is not', async () => {
  const request = playEngine(found);
  render(<ReplayCard revision={4} />);
  expect(request).not.toHaveBeenCalled();
  replay();
  const table = await screen.findByRole('grid', { name: /past requests/ });
  const cells = within(table);
  cells.getByText('30 from Sample: Strong to Sample: Small');
  cells.getByText(/^Then: \$0\.18/);
  cells.getByText(/\$0\.\d+ known, \$0\.\d+ estimated/);
  cells.getByText('Change: −94%');
  cells.getByText(/20 requests known, 30 estimated/);
  expect(cells.getByText(/Draft: 95%/)).toBeTruthy();
  // Without the texts, quality and time are no measurement of these requests.
  screen.getByText('Quality and time were not measured on these requests.');
  screen.getByText(/The texts of these requests were not stored/);
  screen.getByText(/50 requests from Nov 25, 2026, .* to Dec 25, 2026/);
  expect(request.mock.calls[0]?.[0].path).toContain('days=30&prices=then');
});

it('can use the prices of today, and says so when prices have changed', async () => {
  const request = playEngine({ ...found, prices_changed: true });
  render(<ReplayCard revision={4} />);
  replay();
  await screen.findByText('Some prices have changed since then.');
  fireEvent.change(screen.getByLabelText('Prices'), { target: { value: 'today' } });
  screen.getByText('These numbers are for what you chose before.');
  replay();
  await screen.findByRole('grid');
  expect(request.mock.calls[1]?.[0].path).toContain('prices=today');
});

it('says that the numbers are old after the draft has changed', async () => {
  playEngine(found);
  const { rerender } = render(<ReplayCard revision={4} />);
  replay();
  await screen.findByRole('grid');
  rerender(<ReplayCard revision={5} />);
  screen.getByText('These numbers are for what you chose before.');
});

it('says what the draft would not have changed, and what nobody can know', async () => {
  const unclear = { ...claims, moved_anyway: 12, hard_cases_unknown: true };
  playEngine({
    ...found,
    tasks: [unclear, { ...claims, task: null }],
    total: { ...claims, task: null, moved_anyway: 12 },
    requests: 60_000,
    every: 3,
    without_answer: 7,
    unknown_names: 1,
  });
  render(<ReplayCard revision={4} />);
  replay();
  await screen.findByText(/12 requests would go to another model today, also without the draft/);
  screen.getByText(/another rule for hard cases/);
  screen.getByText('All tasks');
  screen.getByText('Without a known task');
  screen.getByText(/Every 3rd one was replayed.*7 requests got no answer.*1 request named a task/);
});

it('shows an empty time and an error', async () => {
  playEngine({ ...found, replayed: 0, tasks: [] });
  render(<ReplayCard revision={4} />);
  replay();
  await screen.findByText('No requests to replay');
  playEngine(found, 500);
  replay();
  await screen.findByRole('alert');
});

it('never turns a missing price or time into a zero', () => {
  expect(costLine(side({ known_cost: [], without_cost: 50 }), 50).value).toBe('Not known');
  expect(costLine(side({ without_cost: 3 }), 50).from).toBe(
    'known, and 3 requests without a price',
  );
  expect(costLine(side({ known_cost: [] }), 50).value).toBe('Nothing');
  expect(timeLine(side({ p50_ms: null, p95_ms: null, without_time: 50 }), 50).value).toBe(
    'Not known',
  );
  expect(costChange({ ...claims, draft: side({ without_cost: 1 }) })).toBeNull();
  expect(costChange({ ...claims, refused: 1 })).toBeNull();
  const euro = [{ amount_micros: '1', currency: 'EUR' }];
  expect(costChange({ ...claims, draft: side({ known_cost: euro }) })).toBeNull();
});
