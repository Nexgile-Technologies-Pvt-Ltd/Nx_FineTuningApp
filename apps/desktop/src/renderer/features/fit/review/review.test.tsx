/** Was an answer right, and how often (#68)? All made up. */
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, beforeEach, expect, it } from 'vitest';
import type { Bridge } from '../../../../shared/bridge';
import { ReviewCard } from './ReviewCard';
import { ReviewsScreen } from './ReviewsScreen';
import { compared, type Details, type Report, type Review, shareOf } from './words';

const PROJECT = '0193f000-0000-7000-8000-000000000001';
const usd = (amount: number) => ({ amount_micros: String(amount * 1_000_000), currency: 'USD' });

const right: Review = {
  id: 'made-up-1',
  line_id: '0193f000-0000-7000-8000-000000000002',
  line_name: 'Sample letters',
  verdict_id: '0193f000-0000-7000-8000-000000000003',
  verdict: 'fine_tune',
  headline: 'Fine-tune. Every rule speaks for it.',
  rules_version: '2',
  decided_at: '2026-09-01T10:00:00Z',
  again: ['2026-09-05T10:00:00Z'],
  replaced_by: null,
  check_at: '2026-11-30T10:00:00Z',
  checked_at: '2026-11-30T10:20:00Z',
  group: 'kept',
  outcome: 'right',
  reason: 'The tuned model passed its test, and saved 412 USD a month after all costs.',
};
const waiting: Review = {
  ...right,
  id: null,
  line_name: 'Sample claims',
  verdict_id: '0193f000-0000-7000-8000-000000000004',
  verdict: 'no_payback',
  again: [],
  checked_at: null,
  outcome: null,
  reason: 'Its check date has not come.',
};
const report: Report = {
  check_after_days: 90,
  least_cases: 10,
  rules: [
    {
      rules_version: '2',
      is_current: true,
      waiting: 1,
      groups: [
        { group: 'kept', right: 9, wrong: 3, cannot_be_judged: 4, percent: 75 },
        { group: 'overruled', right: 3, wrong: 2, cannot_be_judged: 0, percent: null },
      ],
    },
    {
      rules_version: '1',
      is_current: false,
      waiting: 0,
      groups: [{ group: 'stopped_early', right: 0, wrong: 1, cannot_be_judged: 1, percent: null }],
    },
  ],
  reviews: [right, waiting],
};
const details: Details = {
  review: right,
  expected: {
    quality: 'The tuned model passes the test.',
    volume: '2000000000',
    break_even: '900000000',
    has_break_even: true,
    saving: usd(500),
    saving_note: 'The expected case of the estimate.',
  },
  measured: {
    until: '2026-11-30T10:00:00Z',
    tuned: { label: 'Sample v3', passed: 188, cases: 200, passes: true, at: null },
    option: null,
    volume: null,
    volume_note: 'Nothing measured the volume.',
    saving: usd(412.5),
    bound: 'at_least',
    saving_months: ['2026-10', '2026-11'],
    saving_note: 'The average of the whole months.',
    stopped: null,
  },
};

let shown: Report;
let status: number;
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
});
beforeEach(() => {
  shown = report;
  status = 200;
  const request: Bridge['request'] = async ({ path }) => ({
    status,
    contentType: status === 200 ? 'application/json' : 'application/problem+json',
    body: JSON.stringify(
      status === 200
        ? path.startsWith('/api/v1/fit/reviews')
          ? shown
          : details
        : { code: 'made.up', detail: 'The checks could not be read.', next_step: 'Try again.' },
    ),
  });
  window.nx = { request, api: {}, files: {} } as unknown as Bridge;
});
afterEach(cleanup);

const open = (projectId: string | null = PROJECT) =>
  render(
    <MemoryRouter>
      <ReviewsScreen params={{}} query={new URLSearchParams()} projectId={projectId} />
    </MemoryRouter>,
  );

it('shows the number of cases beside each percentage, and none for fewer than 10', async () => {
  open();
  const now = await screen.findByRole('grid', { name: 'Rules, version 2 (in use now)' });
  const [, kept, overruled] = within(now).getAllByRole('row');
  expect(kept?.textContent).toContain('Not overruled');
  expect(kept?.textContent).toContain('75% of 12 cases');
  expect(overruled?.textContent).toContain('Overruled');
  expect(overruled?.textContent).toContain('No percentage: 5 of the 10 cases that it needs');
  expect(overruled?.textContent).not.toContain('%');
  expect(screen.getByText(/1 answer is not checked yet, so it does not count/)).toBeTruthy();
});

it('keeps older rules and lines that were stopped early apart', async () => {
  open();
  const old = await screen.findByRole('grid', { name: 'Rules, version 1' });
  expect(within(old).getAllByRole('row')).toHaveLength(2);
  expect(old.textContent).toContain('Stopped early');
});

it('opens what was expected beside what was measured', async () => {
  open();
  const list = await screen.findByRole('grid', { name: 'Every answer' });
  const [, first, second] = within(list).getAllByRole('row');
  expect(first?.textContent).toContain('Right');
  expect(second?.textContent).toContain('Not checked yet');
  expect(second?.textContent).toContain('Due ');
  fireEvent.click(within(list).getByText('Sample letters'));
  const both = await screen.findByRole('grid', { name: 'Expected and measured' });
  for (const text of [
    'The tuned model passes the test.',
    'Sample v3: 188 of 200 cases right. It passes the test.',
    'Tuning pays back from 900M tokens a month.',
    'Not measured',
    '$500.00 a month',
    'At least $412.50 a month',
    'Months: 2026-10, 2026-11.',
  ])
    expect(both.textContent).toContain(text);
  expect(screen.getByText(/The same answer came again once/)).toBeTruthy();
});

it('says what to do before the first answer, without a project, and after an error', async () => {
  shown = { ...report, rules: [], reviews: [] };
  open();
  expect(await screen.findByText(/has given no answer in this project yet/)).toBeTruthy();
  cleanup();
  open(null);
  expect(screen.getByText('No project is open')).toBeTruthy();
  cleanup();
  status = 404;
  open();
  expect(await screen.findByText(/The checks could not be read/)).toBeTruthy();
});

it('shows the case of the newest answer on the tab of a model line', async () => {
  render(
    <MemoryRouter>
      <ReviewCard verdictId={right.verdict_id} projectId={PROJECT} />
    </MemoryRouter>,
  );
  expect(await screen.findByText(right.reason)).toBeTruthy();
  expect(screen.getByRole('button', { name: 'All answers of the project' })).toBeTruthy();
});

it('never gives a percentage without its cases, and says when nobody measured', () => {
  const none = { group: 'kept', right: 1, wrong: 0, cannot_be_judged: 9, percent: null } as const;
  expect(shareOf(none, 10)).toBe('No percentage: 1 of the 10 cases that it needs');
  const measured = { ...details.measured, tuned: null, saving: null, saving_months: [] };
  const rows = compared({ ...details, measured });
  expect(rows.map((it) => it.measured[0])).toEqual([
    'Not measured',
    'Not measured',
    'Not measured',
  ]);
});
