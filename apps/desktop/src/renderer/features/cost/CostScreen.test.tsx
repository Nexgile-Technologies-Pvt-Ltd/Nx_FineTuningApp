import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import { OpenPathsContext } from '../../app/open-paths';
import { CostScreen } from './CostScreen';
import { periodRange, sum, type Total } from './text';

const money = (micros: number, currency = 'USD') => ({ amount_micros: String(micros), currency });

/** Made-up costs. */
const total: Total = {
  key: null,
  label: 'Total',
  amounts: [money(5_000_000)],
  entries: 3,
  open_entries: 1,
  estimated_entries: 0,
  input_tokens: '1000',
  output_tokens: '0',
  gpu_seconds: '3600',
};
const entry = {
  id: '0193f000-0000-7000-8000-000000000001',
  recorded_at: '2026-12-25T09:00:00Z',
  occurred_at: '2026-12-25T09:00:00Z',
  activity: 'serving',
  project: { id: 'p1', label: 'Sample project' },
  line: null,
  job_id: null,
  agent_id: null,
  business_unit: null,
  cost_centre: null,
  source_kind: 'request',
  source_id: 'request-1',
  item: 'sample-model',
  path: 'direct:sample',
  basis: 'calculated',
  amount: null,
  exact_amount: null,
  price_id: null,
  input_tokens: '1000',
  output_tokens: '0',
  cached_input_tokens: null,
  cache_write_tokens: null,
  requests: 1,
  gpu_count: null,
  gpu_seconds: null,
  notes: [],
  note: '',
  corrects: null,
};
const budget = {
  id: '0193f000-0000-7000-8000-000000000002',
  name: 'Sample budget',
  scope: 'project',
  scope_id: 'p1',
  scope_label: 'Sample project',
  spending: null,
  period: 'month',
  limit: money(10_000_000),
  spent: money(9_000_000),
  held: money(2_000_000),
  left: money(-1_000_000),
  percent_used: 110,
  open_entries: 0,
  when_reached: 'stop',
  cheaper_model: null,
  switch_at_percent: 80,
};

function playEngine(answers: Record<string, unknown>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const name = `${method} ${path.split('?')[0]?.replace('/api/v1/cost', '')}`;
    const body = answers[name];
    const status = body === undefined ? 404 : 200;
    return { status, contentType: 'application/json', body: JSON.stringify(body ?? {}) };
  });
  window.nx = { request };
  return request;
}

const show = () =>
  render(
    <MemoryRouter>
      <CostScreen />
    </MemoryRouter>,
  );

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function open() {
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

it('says beside the total how many costs have no price, and lists them', async () => {
  const request = playEngine({
    'GET /totals': { group_by: 'project', rows: [{ ...total, label: 'Sample project' }], total },
    'GET /entries': { items: [entry], next_cursor: null },
    [`GET /entries/${entry.id}`]: { entry, corrections: [], amount_now: null, exact_now: null },
  });
  show();
  await screen.findByText('$5.00 in all');
  await screen.findByText('1 cost has no price yet and is not in the sum.');
  fireEvent.click(screen.getByRole('button', { name: 'Show them' }));
  await screen.findByText('No price yet');
  const asked = request.mock.calls.map(([it]) => it.path).filter((it) => it.includes('/entries?'));
  expect(asked.at(-1)).toContain('open_only=true');
  fireEvent.click(screen.getByText('sample-model'));
  await screen.findByText('This cost has no price yet.');
  screen.getByText('request-1');
});

it('opens the training run that a cost belongs to, and shows the ID of a job without a page', async () => {
  const job = { ...entry, activity: 'training', source_kind: 'job', source_id: 'run-1' };
  const trial = { ...entry, id: 'cost-2', item: 'judge-model', activity: 'evaluation' };
  const other = { ...trial, source_kind: 'job', source_id: 'judge-trial-1' };
  const details = { corrections: [], amount_now: null, exact_now: null };
  playEngine({
    'GET /totals': { group_by: 'project', rows: [{ ...total, label: 'Sample project' }], total },
    'GET /entries': { items: [job, other], next_cursor: null },
    [`GET /entries/${job.id}`]: { entry: job, ...details },
    'GET /entries/cost-2': { entry: other, ...details },
    'GET /api/v1/training/runs/run-1': { name: 'Sample run' },
  });
  render(
    <MemoryRouter>
      <OpenPathsContext value={new Set(['/training/runs/:id', '/evaluation/runs/:id'])}>
        <CostScreen />
      </OpenPathsContext>
    </MemoryRouter>,
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Show them' }));
  fireEvent.click(await screen.findByText('sample-model'));
  const link = await screen.findByRole('link', { name: 'Sample run' });
  expect(link.getAttribute('href')).toBe('/training/runs/run-1');
  fireEvent.click(screen.getByText('judge-model'));
  await screen.findByText('judge-trial-1');
  expect(screen.queryByRole('link', { name: /judge-trial|Test run/ })).toBeNull();
});

it('opens the request of an agent in the decision log, as long as the log has it', async () => {
  const old = { ...entry, id: 'cost-2', item: 'old-model', source_id: 'request-2' };
  const details = { corrections: [], amount_now: null, exact_now: null };
  playEngine({
    'GET /totals': { group_by: 'project', rows: [{ ...total, label: 'Sample project' }], total },
    'GET /entries': { items: [entry, old], next_cursor: null },
    [`GET /entries/${entry.id}`]: { entry, ...details },
    'GET /entries/cost-2': { entry: old, ...details },
    'GET /api/v1/router/log/entries/request-1': {},
  });
  render(
    <MemoryRouter>
      <OpenPathsContext value={new Set(['/router/log'])}>
        <CostScreen />
      </OpenPathsContext>
    </MemoryRouter>,
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Show them' }));
  fireEvent.click(await screen.findByText('sample-model'));
  const link = await screen.findByRole('link', { name: 'Open it in the decision log' });
  expect(link.getAttribute('href')).toBe('/router/log?entry=request-1');
  fireEvent.click(screen.getByText('old-model'));
  await screen.findByText('request-2');
  expect(screen.queryByRole('link', { name: /decision log/ })).toBeNull();
});

it('shows a budget that is passed, with the amount under way', async () => {
  playEngine({
    'GET /totals': { group_by: 'project', rows: [], total: { ...total, entries: 0 } },
    'GET /budgets': { items: [budget] },
    'GET /owners': { items: [] },
  });
  show();
  await screen.findByText('No costs in this period');
  fireEvent.click(screen.getByRole('tab', { name: 'Budgets' }));
  await screen.findByText('Limit reached');
  fireEvent.click(screen.getByText('Sample budget'));
  const panel = within(await screen.findByRole('dialog'));
  panel.getByText('More is spent or under way than the limit allows.');
  panel.getByText('$2.00');
  // a higher limit needs a reason before anything is sent
  fireEvent.click(panel.getByRole('button', { name: 'Change the budget' }));
  fireEvent.change(await screen.findByLabelText('Limit'), { target: { value: '20' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save budget' }));
  await waitFor(() => screen.getByText('Write down why it goes up.'));
});

it('keeps currencies apart, and tells free from unknown', () => {
  expect(sum({ ...total, amounts: [money(1_000_000), money(2_000_000, 'EUR')] })).toBe(
    '$1.00 + €2.00',
  );
  expect(sum({ ...total, amounts: [], open_entries: 0 })).toBe('Free');
  expect(sum({ ...total, amounts: [], open_entries: 3 })).toBe('No price yet');
});

it('starts and ends a period at 00:00 UTC', () => {
  const now = new Date('2026-12-31T23:30:00Z');
  expect(periodRange('this_month', now)).toEqual({
    start: '2026-12-01T00:00:00.000Z',
    end: '2027-01-01T00:00:00.000Z',
  });
  expect(periodRange('last_month', new Date('2027-01-05T00:00:00Z')).start).toBe(
    '2026-12-01T00:00:00.000Z',
  );
});
