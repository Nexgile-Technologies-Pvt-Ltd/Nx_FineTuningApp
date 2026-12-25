/** What the base model knows, the rows behind it, and taking them out of a dataset (#67). All made up. */
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../../shared/bridge';
import type { Line } from '../WithLine';
import { FactsTab } from './FactsTab';
import type { Mark, Probe, ProbeRow, ProbeSetup } from './words';

const PROJECT = '0193f000-0000-7000-8000-000000000001';
const LINE: Line = {
  id: '0193f000-0000-7000-8000-000000000002',
  name: 'Sample letters',
  is_archived: false,
};
const VERSION = '0193f000-0000-7000-8000-000000000003';
const DRAFT = '0193f000-0000-7000-8000-000000000004';
const TEST_SET = '0193f000-0000-7000-8000-000000000005';

const setup: ProbeSetup = {
  datasets: [
    { id: VERSION, name: 'Sample: Facts', version: 1, is_draft: false, training_rows: 1940 },
  ],
  models: [
    { id: 'sample-base', name: 'Sample Base 8B', can_answer: true, detail: 'It answers here.' },
    { id: 'sample-away', name: 'Sample Away', can_answer: false, detail: 'Download it.' },
  ],
  test_sets: [{ id: TEST_SET, name: 'Sample: Claims', version: 2 }],
  can_grade: true,
  usual_rows: 100,
  most_rows: 500,
  usual_answers: 5,
  most_answers: 9,
};
const share = (group: ProbeRow['group'], rows: number, percent: number | null) => ({
  group,
  rows,
  percent,
  low: percent === null ? null : percent - 9.5,
  high: percent === null ? null : percent + 8.5,
});
const probe: Probe = {
  id: '0193f000-0000-7000-8000-000000000006',
  line_id: LINE.id,
  dataset_version_id: VERSION,
  dataset_name: 'Sample: Facts, version 1',
  model_id: 'sample-base',
  model_name: 'Sample Base 8B',
  test_set_name: 'Sample: Claims',
  test_set_version: 2,
  answers: 2,
  state: 'finished',
  started_at: '2026-12-25T10:00:00Z',
  started_by: 'Sample User',
  ended_at: '2026-12-25T10:05:00Z',
  problem: null,
  next_step: null,
  can_ask: 1900,
  left_out: [{ reason: 'They use tools.', rows: 40 }],
  drawn: 100,
  asked: 100,
  result: {
    shares: [
      share('known', 20, 22.2),
      share('partly', 7, 7.8),
      share('unknown', 63, 70),
      share('refused', 10, null),
      share('unchecked', 0, null),
    ],
    results: 90,
    asked_all: false,
    finding: 'mostly_new',
    sure: true,
    warn_above: 50,
    headline: 'Most rows teach facts that the base model does not know',
    detail: 'The base model gave no right answer for 63 of 90 rows (70%).',
    next_step: 'Keep these facts in documents.',
  },
};
const row = (number: number, group: ProbeRow['group']): ProbeRow => ({
  row_id: `0193f000-0000-7000-8000-00000000010${number}`,
  group,
  question: `Sample question ${number}?`,
  reference: 'Mira Example',
  category: null,
  right: group === 'known' ? 2 : 0,
  answers: [
    {
      text: 'Perhaps 3.',
      outcome: group === 'known' ? 'right' : 'wrong',
      reason: 'Made-up reason.',
    },
    { text: '', outcome: 'undecided', reason: 'No answer came.' },
  ],
});
const rows = [row(1, 'known'), row(2, 'unknown'), row(3, 'unknown')];

let engine: {
  setup: ProbeSetup;
  probes: Probe[];
  mark: Mark | null;
  state: 'draft' | 'frozen';
  cost: string | null;
  allowed: boolean;
  sent: { call: string; body: unknown }[];
};
const opened: string[] = [];
const changed = vi.fn();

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
    setup,
    probes: [probe],
    mark: null,
    state: 'frozen',
    cost: '2500000',
    allowed: true,
    sent: [],
  };
  opened.length = 0;
  changed.mockClear();
  window.nx = { request: answer, api: {}, files: {} } as unknown as Bridge;
});
afterEach(cleanup);

const dataset = (id: string, state: string, number: number) => ({
  id,
  state,
  number,
  dataset_name: 'Sample: Facts',
});

const answer: Bridge['request'] = async (request) => {
  const [place = '', query] = request.path.split('?');
  const searchParams = new URLSearchParams(query);
  const body = request.body ? JSON.parse(String(request.body)) : null;
  const call = `${request.method} ${place.replace('/api/v1', '')}`;
  if (request.method !== 'GET') engine.sent.push({ call, body });
  const say = (value: unknown, status = 200) => ({
    status,
    contentType: 'application/json',
    body: JSON.stringify(value),
  });
  switch (call) {
    case 'GET /fit/probes/setup':
      return say(engine.setup);
    case 'GET /fit/probes':
      return say(engine.probes);
    case 'GET /fit/probe-mark':
      return say({ mark: engine.mark });
    case 'PUT /fit/probe-mark':
      engine.mark = { reason: body.reason, by: 'Sample User', at: '2026-12-25T11:00:00Z' };
      return say({ mark: engine.mark });
    case 'DELETE /fit/probe-mark':
      engine.mark = null;
      return say({ mark: null });
    case 'POST /fit/probes/plan':
      return say({
        rows: body.rows,
        can_ask: 1900,
        left_out: probe.left_out,
        questions: body.rows * body.answers,
        where: 'The connection “Sample service” answers.',
        judges: ['Sample Judge'],
        most_cost: engine.cost && { amount_micros: engine.cost, currency: 'USD' },
        cost_note: engine.cost ? 'This is the most it can cost.' : 'There is no price.',
        allowed: engine.allowed,
        budget_reason: engine.allowed ? '' : 'The budget of this month is used up.',
        budget_next_step: engine.allowed ? '' : 'Ask for a higher budget.',
      });
    case 'POST /fit/probes':
      engine.probes = [
        { ...probe, state: 'running', asked: 0, drawn: body.rows },
        ...engine.probes.map((it) => ({ ...it, id: `${it.id.slice(0, -1)}9` })),
      ];
      return say(engine.probes[0], 202);
    case `GET /fit/probes/${probe.id}/rows`: {
      const group = searchParams.get('group');
      return say({
        items: rows.filter((it) => !group || it.group === group),
        next_cursor: null,
      });
    }
    case `GET /fit/probes/${probe.id}/row-ids`:
      return say(
        rows.filter((it) => it.group === searchParams.get('group')).map((it) => it.row_id),
      );
    case `POST /fit/probes/${probe.id}/continue`:
      engine.probes = [{ ...probe, state: 'running' }];
      return say(engine.probes[0]);
    case `GET /datasets/versions/${VERSION}`:
      return say({ version: dataset(VERSION, engine.state, 1) });
    case `GET /datasets/versions/${DRAFT}`:
      return say({ version: dataset(DRAFT, 'draft', 2) });
    case 'POST /datasets/versions':
      return say(dataset(DRAFT, 'draft', 2), 201);
    case `POST /datasets/versions/${DRAFT}/rows/leave-out`:
    case `POST /datasets/versions/${VERSION}/rows/leave-out`:
      return say({ count: body.row_ids.length });
    default:
      throw new Error(`No made-up answer for ${call}`);
  }
};

const show = (line: Line = LINE) =>
  render(
    <MemoryRouter>
      <FactsTab
        line={line}
        projectId={PROJECT}
        onOpenPart={(part) => opened.push(part)}
        onChanged={changed}
      />
    </MemoryRouter>,
  );
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }));

it('explains the method and its limits, shows the shares with their error, and points to retrieval', async () => {
  show();
  expect((await screen.findByText(/draws training rows at random/)).textContent).toMatch(
    /not what it could learn/,
  );
  const shares = await screen.findByRole('grid', { name: 'Shares' });
  const unknown = within(shares).getByText('Unknown').closest('[role="row"]') as HTMLElement;
  expect(unknown.textContent).toContain('63');
  expect(unknown.textContent).toContain('70%');
  expect(unknown.textContent).toContain('60.5% to 78.5%');
  const refused = within(shares).getByText('Refused').closest('[role="row"]') as HTMLElement;
  expect(refused.textContent).toContain('does not count');
  expect(within(shares).queryByText('Not checked')).toBeNull();
  expect(screen.getByText(/100 of 1,900 rows of Sample: Facts, version 1/).textContent).toContain(
    'Not asked: 40 rows: They use tools.',
  );
  click('Test retrieval');
  expect(opened).toEqual(['options']);
});

it('shows the cost first, and sends the cost that the user has seen', async () => {
  engine.probes = [];
  show();
  expect(await screen.findByText('The base model has not been asked yet')).toBeTruthy();
  fireEvent.change(await screen.findByLabelText(/Rows to ask/), { target: { value: '900' } });
  click('See what it costs');
  expect(await screen.findByText('Enter a whole number from 1 to 500.')).toBeTruthy();
  fireEvent.change(screen.getByLabelText(/Rows to ask/), { target: { value: '60' } });
  click('See what it costs');
  const dialog = await screen.findByRole('dialog');
  expect(dialog.textContent).toContain('This costs at most $2.50.');
  expect(dialog.textContent).toContain('60 of 1,900 rows, 5 times each. That makes 300 questions.');
  expect(dialog.textContent).toContain('Sample Judge grades each answer');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Ask the model' }));
  await waitFor(() =>
    expect(engine.sent.at(-1)).toEqual({
      call: 'POST /fit/probes',
      body: {
        line_id: LINE.id,
        dataset_version_id: VERSION,
        model_id: 'sample-base',
        test_set_id: TEST_SET,
        rows: 60,
        answers: 5,
        seen_cost: { amount_micros: '2500000', currency: 'USD' },
      },
    }),
  );
  expect(await screen.findByText('0 of 60 rows asked')).toBeTruthy();
});

it('does not start over the budget', async () => {
  engine.allowed = false;
  engine.cost = null;
  show();
  await screen.findByText('Ask the base model');
  click('See what it costs');
  const dialog = await screen.findByRole('dialog');
  expect(dialog.textContent).toContain('The cost is not known. There is no price.');
  expect(dialog.textContent).toContain('Ask for a higher budget.');
  fireEvent.click(within(dialog).getByRole('button', { name: /Ask the model/ }));
  expect(engine.sent.map((it) => it.call)).toEqual(['POST /fit/probes/plan']);
});

it('takes all rows of a group out of a draft of the next version', async () => {
  show();
  fireEvent.change(await screen.findByLabelText('Group'), { target: { value: 'unknown' } });
  click('Select all 63');
  expect(await screen.findByText('2 rows selected')).toBeTruthy();
  click('Take out of the dataset');
  const dialog = await screen.findByRole('dialog', { name: 'Take 2 rows out of the dataset?' });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Take out' }));
  expect(await screen.findByText('2 rows were taken out of Sample: Facts, version 2')).toBeTruthy();
  expect(screen.getByRole('link', { name: 'Open the draft' }).getAttribute('href')).toBe(
    `/datasets/versions/${DRAFT}`,
  );
  expect(engine.sent).toEqual([
    {
      call: 'POST /datasets/versions',
      body: { project_id: PROJECT, parent_version_id: VERSION },
    },
    {
      call: `POST /datasets/versions/${DRAFT}/rows/leave-out`,
      body: { row_ids: [rows[1]?.row_id, rows[2]?.row_id] },
    },
  ]);
});

it('changes a draft directly', async () => {
  engine.state = 'draft';
  show();
  await screen.findByText('Sample question 1?');
  fireEvent.click(screen.getAllByRole('checkbox')[1] as HTMLElement);
  click('Take out of the dataset');
  fireEvent.click(await screen.findByRole('button', { name: 'Take out' }));
  await screen.findByText('1 row was taken out of Sample: Facts, version 1');
  expect(engine.sent.map((it) => it.call)).toEqual([
    `POST /datasets/versions/${VERSION}/rows/leave-out`,
  ]);
});

it('shows every answer of one row', async () => {
  show();
  fireEvent.click(await screen.findByText('Sample question 2?'));
  const panel = await screen.findByRole('dialog', { name: 'What the model said' });
  expect(panel.textContent).toContain('Mira Example');
  expect(panel.textContent).toContain('WrongPerhaps 3.Made-up reason.');
  expect(panel.textContent).toContain('Not gradedNo text.No answer came.');
});

it('lets a person set the check aside with a reason, and take that back', async () => {
  show();
  fireEvent.click(await screen.findByRole('button', { name: 'This does not matter here' }));
  const dialog = await screen.findByRole('dialog');
  fireEvent.click(within(dialog).getByRole('button', { name: 'Set aside' }));
  expect(await within(dialog).findByText('Write why new facts do not matter.')).toBeTruthy();
  fireEvent.change(within(dialog).getByRole('textbox'), {
    target: { value: 'Sample: the task is about tone.' },
  });
  fireEvent.click(within(dialog).getByRole('button', { name: 'Set aside' }));
  expect(await screen.findByText('Sample: the task is about tone.')).toBeTruthy();
  expect(screen.queryByRole('button', { name: 'Test retrieval' })).toBeNull();
  expect(changed).toHaveBeenCalled();
  click('Let it count again');
  expect(await screen.findByRole('button', { name: 'Test retrieval' })).toBeTruthy();
});

it('says why a probe has ended early, and goes on', async () => {
  engine.probes = [
    { ...probe, state: 'failed', asked: 40, problem: 'The service is down.', next_step: 'Go on.' },
  ];
  show();
  expect(await screen.findByText('The service is down.')).toBeTruthy();
  expect(screen.getByText('40 of 100 rows asked')).toBeTruthy();
  click('Ask the other rows');
  expect(await screen.findByRole('button', { name: 'Stop' })).toBeTruthy();
});

it('says what is missing, and what does not work yet', async () => {
  engine.setup = { ...setup, can_grade: false };
  engine.probes = [];
  const { unmount } = show();
  expect(await screen.findByText('This check does not work in this version yet')).toBeTruthy();
  expect(screen.queryByText('Ask the base model')).toBeNull();
  unmount();
  engine.setup = { ...setup, test_sets: [] };
  show();
  expect(await screen.findByText(/This model line has no test set/)).toBeTruthy();
});

it('changes nothing for an archived line', async () => {
  show({ ...LINE, is_archived: true });
  await screen.findByText('Sample question 1?');
  expect(screen.queryByRole('checkbox')).toBeNull();
  click('This does not matter here');
  expect(screen.queryByRole('dialog')).toBeNull();
});
