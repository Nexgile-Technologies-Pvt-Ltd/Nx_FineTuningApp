/** The baseline, the comparison with today and the advice for a live model (#66). All made up. */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../../shared/bridge';
import { OpenProjectProvider } from '../../../app/projects';
import { AnswerChanged } from '../AnswerChanged';
import type { Line } from '../WithLine';
import { CheckAlert } from './CheckAlert';
import { WatchTab } from './WatchTab';
import type { Advice, Alert, Baseline, Check, Watch, Watched } from './words';

const PROJECT = '0193f000-0000-7000-8000-000000000001';
const LINE: Line = {
  id: '0193f000-0000-7000-8000-000000000002',
  name: 'Sample letters',
  is_archived: false,
};
const usd = (amount: number) => ({ amount_micros: String(amount * 1_000_000), currency: 'USD' });

const price: Watched = {
  about: 'replaced_price',
  name: 'sample-large',
  before: '7.20 USD for 1M tokens',
  now: '1.00 USD for 1M tokens',
  percent: -86.1,
  counts: true,
  text: 'The price of sample-large fell by 86%, from 7.20 USD for 1M tokens to 1.00 USD for 1M tokens.',
};
const volume: Watched = {
  about: 'volume',
  name: 'Volume',
  before: '2 billion tokens a month',
  now: '1.9 billion tokens a month',
  percent: -5,
  counts: false,
  text: 'The volume fell by 5%.',
};
const watch: Watch = {
  has_answer: true,
  limit_percent: 10,
  looked_at: '2026-12-25T10:00:00Z',
  values: [price, volume],
  volume_note: 'The last 28 days alone had 17% less. That can be a holiday.',
  alert: null,
};
const advice: Advice = {
  outcome: 'retire',
  version_id: 'made-up',
  version_name: 'Sample letters v3',
  headline: 'The tuned model no longer pays',
  detail: 'Serving it costs 3,767 USD a month more than sending the work to sample-large.',
  next_step: 'Test sample-large. The app changes nothing by itself.',
  volume: '2 billion tokens a month.',
  tuned: { name: 'Sample letters v3', how: '2 GPUs for 730 hours.', amount: usd(5767) },
  others: [
    {
      name: 'sample-large',
      how: '1.00 USD for 1M tokens. It did this work before.',
      amount: usd(2000),
      source_url: 'https://example.com/prices',
      read_on: '2026-12-24',
    },
  ],
  difference: usd(3767),
  notes: ['Training and other one-time cost is left out.'],
};
const check: Check = {
  id: '0193f000-0000-7000-8000-000000000005',
  line_id: LINE.id,
  checked_at: '2026-12-25T10:00:00Z',
  by_hand: false,
  changes: [price],
  because: null,
  volume_note: watch.volume_note,
  problem: null,
  answer_before: 'fine_tune',
  answer: 'no_payback',
  verdict_before_id: 'made-up',
  verdict_id: 'made-up-2',
  estimate_id: 'made-up',
  advice,
  seen_at: null,
  seen_by: null,
  note: '',
};
const baseline: Baseline = {
  id: '0193f000-0000-7000-8000-000000000006',
  line_id: LINE.id,
  number: 1,
  frozen_at: '2026-12-20T10:00:00Z',
  frozen_by: 'Sample User',
  reason: '',
  content: {
    replaces: { model: 'sample-large', path: 'direct:sample' },
    currency: 'USD',
    input_micros: '6000000',
    cached_input_micros: null,
    output_micros: '12000000',
    price: {
      price_id: 'made-up',
      text: 'sample-large',
      amount: usd(7.2),
      per: '1M tokens',
      source_url: 'https://example.com/prices',
      read_on: '2026-12-19',
    },
    volume: '2000000000',
    volume_note: 'It was entered by hand',
    input_share: '0.8',
    cached_share_of_input: '0',
    typical_input_tokens: null,
    cost_per_month: usd(14_400),
    estimate_id: 'made-up',
  },
  notes: ['The price of sample-large has changed since then.'],
};
const alert: Alert = {
  check_id: check.id,
  line_id: LINE.id,
  line_name: LINE.name,
  since: check.checked_at,
  headline: 'The tuned model no longer pays',
  detail: price.text,
  answer_before: 'fine_tune',
  answer: 'no_payback',
  advice: 'retire',
};

let engine: {
  watch: Watch;
  checks: Check[];
  baselines: { items: Baseline[]; proposal: unknown; why_not: string; next_step: string };
  alerts: Alert[];
  refuse: string | null;
  sent: { path: string; body: unknown }[];
};
let publish: (topic: string) => void;

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
});
beforeEach(() => {
  engine = {
    watch,
    checks: [check],
    baselines: { items: [], proposal: baseline.content, why_not: '', next_step: '' },
    alerts: [alert],
    refuse: null,
    sent: [],
  };
  const request: Bridge['request'] = async ({ method, path, body }) => {
    const [place = ''] = path.split('?');
    if (method === 'POST') {
      engine.sent.push({ path: place, body: JSON.parse(String(body)) });
      if (engine.refuse)
        return {
          status: 409,
          contentType: 'application/problem+json',
          body: JSON.stringify({ code: 'made.up', detail: engine.refuse, next_step: 'Try again.' }),
        };
    }
    const answers: Record<string, unknown> = {
      '/api/v1/fit/watch': engine.watch,
      '/api/v1/fit/checks': method === 'POST' ? check : engine.checks,
      '/api/v1/fit/baselines': method === 'POST' ? baseline : engine.baselines,
      '/api/v1/fit/alerts': engine.alerts,
    };
    return {
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(answers[place] ?? {}),
    };
  };
  const events = {
    subscribe: (_: unknown, listener: (event: { topic: string; data: unknown }) => void) => {
      publish = (topic) => listener({ topic, data: {} });
      return () => {};
    },
  };
  window.nx = { request, api: {}, files: {}, events } as unknown as Bridge;
});
afterEach(cleanup);

const tab = (line = LINE) =>
  render(
    <MemoryRouter>
      <WatchTab line={line} projectId={PROJECT} verdictId={undefined} onChanged={() => {}} />
    </MemoryRouter>,
  );

it('shows what the answer rests on then and now, and what needs a new check', async () => {
  tab();
  const table = await screen.findByRole('grid', { name: 'What the answer rests on' });
  const [, first, second] = within(table).getAllByRole('row');
  for (const text of ['7.20 USD', '1.00 USD', '86% less', 'Needs a new check'])
    expect(first?.textContent).toContain(text);
  for (const text of ['5% less', 'No new check needed'])
    expect(second?.textContent).toContain(text);
  expect(screen.getByText(watch.volume_note)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Check again now' }));
  await waitFor(() =>
    expect(engine.sent).toEqual([{ path: '/api/v1/fit/checks', body: { line_id: LINE.id } }]),
  );
});

it('shows the calculation behind “retire”, and that nothing is switched off', async () => {
  tab();
  expect(await screen.findByRole('heading', { name: advice.headline })).toBeTruthy();
  expect(screen.getByText('Retire it')).toBeTruthy();
  expect(screen.getByText(/The app changes nothing by itself/)).toBeTruthy();
  const table = screen.getByRole('grid', { name: /What a month costs with Sample letters v3/ });
  expect(within(table).getAllByRole('row')).toHaveLength(3);
  expect(within(table).getByRole('link', { name: /Source, read on/ })).toBeTruthy();
  expect(screen.getByText(/is a difference of/).textContent).toMatch(/5,767.*2,000.*3,767/);
  expect(screen.queryByRole('button', { name: /retire|stop|switch/i })).toBeNull();
});

it('opens a check of the history with the keyboard', async () => {
  tab();
  const table = await screen.findByRole('grid', { name: 'Checks so far' });
  const row = within(table).getAllByRole('row')[1] as HTMLElement;
  expect(row.textContent).toContain('“No payback”');
  expect(row.textContent).toContain('not yet'); // nobody has read it
  fireEvent.keyDown(row, { key: 'Enter' });
  const panel = await screen.findByRole('dialog', { name: /^Check of/ });
  expect(panel.textContent).toContain('The app did it by itself.');
  expect(within(panel).getByRole('grid', { name: 'What had changed' })).toBeTruthy();
});

it('says why a check gave no answer', async () => {
  engine.checks = [{ ...check, problem: 'Its dataset was deleted.', advice: null }];
  tab();
  const table = await screen.findByRole('grid', { name: 'Checks so far' });
  expect(within(table).getByText('No new answer')).toBeTruthy();
  fireEvent.keyDown(within(table).getAllByRole('row')[1] as HTMLElement, { key: 'Enter' });
  const panel = await screen.findByRole('dialog', { name: /^Check of/ });
  expect(panel.textContent).toContain('Its dataset was deleted.');
});

it('says what another part of the app had found when it asked for a check', async () => {
  const because = 'The base model Sample 2 passes the test without tuning.';
  engine.checks = [{ ...check, changes: [], because }];
  tab();
  const table = await screen.findByRole('grid', { name: 'Checks so far' });
  expect(within(table).getByText(because)).toBeTruthy();
  fireEvent.keyDown(within(table).getAllByRole('row')[1] as HTMLElement, { key: 'Enter' });
  const panel = await screen.findByRole('dialog', { name: /^Check of/ });
  expect(panel.textContent).toContain(because);
});

it('freezes the first baseline, and shows before what it will hold', async () => {
  tab();
  fireEvent.click(await screen.findByRole('button', { name: 'Freeze the baseline' }));
  const dialog = await screen.findByRole('dialog', { name: 'Freeze the baseline' });
  expect(dialog.textContent).toMatch(/Cost a month.*14,400/);
  expect(dialog.textContent).toContain('Nobody can change or delete it later.');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Freeze it for good' }));
  await waitFor(() =>
    expect(engine.sent).toEqual([
      { path: '/api/v1/fit/baselines', body: { line_id: LINE.id, reason: '' } },
    ]),
  );
});

it('asks for a reason for a newer baseline, and keeps the older ones in sight', async () => {
  const second = { ...baseline, id: 'made-up-2', number: 2, reason: 'Twice as many letters.' };
  engine.baselines.items = [second, baseline];
  tab();
  expect(await screen.findByText('Twice as many letters.')).toBeTruthy();
  expect(screen.getByText('The price of sample-large has changed since then.')).toBeTruthy();
  expect(
    within(screen.getByRole('grid', { name: 'Earlier baselines' })).getByText('The first one'),
  ).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Freeze a newer baseline' }));
  const dialog = await screen.findByRole('dialog', { name: 'Freeze a newer baseline' });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Freeze it for good' }));
  expect(
    await within(dialog).findByText('Write what has changed since the last baseline.'),
  ).toBeTruthy();
  expect(engine.sent).toEqual([]);
});

it('says what is missing before anything can be compared or frozen', async () => {
  engine.watch = { ...watch, has_answer: false, values: [], volume_note: '' };
  engine.checks = [];
  engine.baselines = {
    items: [],
    proposal: null,
    why_not: 'This model line has no estimate.',
    next_step: 'Save one first.',
  };
  tab();
  expect(await screen.findByText('There is no answer yet')).toBeTruthy();
  const button = screen.getByRole('button', { name: /Freeze the baseline/ });
  expect(button.getAttribute('aria-disabled')).toBe('true');
  expect(screen.getByText(/This model line has no estimate. Save one first./)).toBeTruthy();
  expect(screen.getByText(/no saving can be reported/)).toBeTruthy();
});

it('changes the limit of the project, and refuses anything but 1 to 100', async () => {
  tab();
  fireEvent.click(await screen.findByRole('button', { name: 'Change the limit' }));
  const dialog = await screen.findByRole('dialog', { name: 'Change the limit' });
  const field = within(dialog).getByLabelText(/New check after a change by more than/);
  const save = within(dialog).getByRole('button', { name: 'Change the limit' });
  fireEvent.change(field, { target: { value: '0' } });
  fireEvent.click(save);
  expect(await within(dialog).findByText('Enter a whole number from 1 to 100.')).toBeTruthy();
  fireEvent.change(field, { target: { value: '25' } });
  fireEvent.click(save);
  await waitFor(() =>
    expect(engine.sent).toEqual([
      {
        path: '/api/v1/fit/watch/limit',
        body: { project_id: PROJECT, change_percent: 25 },
      },
    ]),
  );
});

it('an archived line can be read and not checked', async () => {
  tab({ ...LINE, is_archived: true });
  const button = await screen.findByRole('button', { name: /Check again now/ });
  expect(button.getAttribute('aria-disabled')).toBe('true');
});

it('an alert is closed by whoever has read it, and says when that fails', async () => {
  const seen = vi.fn();
  engine.refuse = 'The log cannot be written.';
  render(<CheckAlert alert={alert} onShow={() => {}} onSeen={seen} />);
  expect(screen.getByText(alert.detail)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'I have read this' }));
  expect(await screen.findByText(/The log cannot be written/)).toBeTruthy();
  expect(seen).not.toHaveBeenCalled();
  engine.refuse = null;
  fireEvent.click(screen.getByRole('button', { name: 'I have read this' }));
  await waitFor(() => expect(seen).toHaveBeenCalled());
  expect(engine.sent[1]?.path).toBe(`/api/v1/fit/checks/${check.id}/seen`);
});

const bar = () =>
  render(
    <MemoryRouter>
      <OpenProjectProvider
        projects={
          {
            status: 'ready',
            data: [{ id: PROJECT, name: 'Sample', businessUnit: 'Sample', archived: false }],
            reload: () => {},
          } as never
        }
      >
        <AnswerChanged />
      </OpenProjectProvider>
    </MemoryRouter>,
  );

it('the top bar names the line until somebody has read it', async () => {
  const { container } = bar();
  const link = await screen.findByRole('link', {
    name: /^Sample letters: The tuned model no longer pays/,
  });
  expect(link.getAttribute('href')).toBe(`#/fit?project=${PROJECT}&line=${LINE.id}&part=watch`);
  engine.alerts = [];
  act(() => publish('fit.line_checked'));
  await waitFor(() => expect(container.textContent).toBe(''), { timeout: 3000 });
});

it('the top bar lists the lines when there are several', async () => {
  engine.alerts = [alert, { ...alert, line_id: 'made-up-2', line_name: 'Sample triage' }];
  bar();
  fireEvent.click(await screen.findByRole('button', { name: 'Fit check: news for 2 model lines' }));
  expect(screen.getAllByRole('menuitem')).toHaveLength(2);
});
