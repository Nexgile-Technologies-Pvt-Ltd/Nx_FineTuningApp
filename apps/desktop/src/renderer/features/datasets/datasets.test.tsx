import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider, useParams, useSearchParams } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import type { FeatureRoute } from '../../app/feature';
import type { Preview, Row, RowDetails, Run, SupportStatus, Version, VersionDetails } from './api';
import feature from './feature';

// Made-up data.
const ID = '01900000-0000-7000-8000-0000000000a1';
const ROW = '01900000-0000-7000-8000-0000000000b1';
const BASE = '/api/v1/datasets';

const version: Version = {
  id: ID,
  dataset_id: '01900000-0000-7000-8000-0000000000d1',
  dataset_name: 'Sample questions',
  number: 2,
  state: 'draft',
  project_id: '01900000-0000-7000-8000-000000000001',
  line_id: null,
  created_at: '2026-12-25T09:00:00Z',
  row_count: 1,
  digest: null,
  frozen_at: null,
  frozen_by: null,
  parent_version_id: null,
  kinds: ['chat'],
  rows_by_split: { train: 1 },
  rows_by_category: { Hail: 1 },
  rows_by_check: { failed: 1 },
  synthetic_count: 1,
  teachers: [],
};

const details: VersionDetails = {
  version,
  blockers: [],
  uses: [],
  overlap: {
    rows_checked: 1,
    cases_checked: 0,
    found: 0,
    open: 0,
    complete: true,
    checked_at: '2026-12-25T09:00:00Z',
    out_of_date: false,
  },
  kept_overlap_reasons: [],
  split: null,
};

const row: Row = {
  row_id: ROW,
  position: 1,
  kind: 'chat',
  hidden: false,
  messages: [
    { role: 'user', content: 'What does it pay for hail?' },
    { role: 'assistant', content: 'The repair.' },
  ],
  chosen: [],
  rejected: [],
  category: 'Hail',
  split: 'train',
  origin: 'teacher',
  purpose: 'answer',
  synthetic: true,
  source: 'Sample policy.pdf',
  source_count: 1,
  teacher: 'sample-teacher',
  written_by: null,
  written_at: null,
  check: 'failed',
  review: 'unreviewed',
  left_out: null,
};

const rowDetails: RowDetails = {
  row,
  original: null,
  written: 'Written by the model sample-teacher',
  teacher: null,
  passages: [
    {
      chunk_id: 'c1',
      chunk_digest: 'd'.repeat(64),
      chunk_text: null,
      document_id: 'doc',
      document_name: 'Sample policy.pdf',
      document_version: '3',
      document_digest: 'e'.repeat(64),
      folder: '/Sample',
      page: 4,
      heading: null,
      state: 'missing',
      note: 'This document was deleted.',
    },
  ],
  support: null,
};

type Answer = [status: number, body: unknown];

/** Play the engine. Each key is a method and a path without what comes after the question mark. */
function playEngine(answers: Record<string, Answer | (() => Answer)>) {
  const request = vi.fn<Bridge['request']>(async ({ method, path }) => {
    const found = answers[`${method} ${path.split('?')[0]?.replace(BASE, '')}`];
    const [status, body] = (typeof found === 'function' ? found() : found) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  window.nx = { request } as unknown as typeof window.nx;
  return request;
}

function Screen({ route }: { route: FeatureRoute }) {
  const params = useParams() as Record<string, string>;
  const [query] = useSearchParams();
  return <route.screen params={params} query={query} />;
}

function open(path: string) {
  const router = createMemoryRouter(
    feature.routes.map((route) => ({ path: route.path, element: <Screen route={route} /> })),
    { initialEntries: [path] },
  );
  render(<RouterProvider router={router} />);
  return router;
}

const one = (item: unknown) => ({ items: [item], next_cursor: null });

beforeAll(() => {
  // jsdom does not lay anything out and has no dialogs.
  Object.defineProperty(HTMLElement.prototype, 'clientHeight', { get: () => 600 });
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) {
    this.open = true;
  };
  HTMLDialogElement.prototype.close ??= function close(this: HTMLDialogElement) {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('names the first step when there is no dataset, and creates one', async () => {
  const request = playEngine({
    'GET /versions': [200, { items: [], next_cursor: null }],
    'POST /versions': [201, version],
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/rows`]: [200, { items: [], next_cursor: null }],
  });
  const router = open(`/datasets?project=${version.project_id}`);
  await screen.findByText('No datasets yet');
  fireEvent.click(screen.getAllByRole('button', { name: 'New dataset' })[0] as HTMLElement);
  fireEvent.click(screen.getByRole('button', { name: 'Create dataset' }));
  await screen.findByText('Enter a name.');
  fireEvent.change(screen.getByLabelText('Name'), { target: { value: ' Sample questions ' } });
  fireEvent.click(screen.getByRole('button', { name: 'Create dataset' }));
  await waitFor(() => expect(router.state.location.pathname).toBe(`/datasets/versions/${ID}`));
  const sent = request.mock.calls.find(([call]) => call.method === 'POST')?.[0];
  expect(JSON.parse(String(sent?.body))).toMatchObject({ name: 'Sample questions' });
});

it('says why a dataset cannot be made without a project', async () => {
  playEngine({ 'GET /versions': [200, { items: [], next_cursor: null }] });
  open('/datasets');
  await screen.findByText('No datasets yet');
  expect(screen.getAllByText('Choose a project first. A dataset belongs to one.')).not.toHaveLength(
    0,
  );
});

it('shows what the engine says when the list cannot be loaded', async () => {
  const detail = 'The workspace is locked.';
  playEngine({
    'GET /versions': [
      503,
      { title: 'x', status: 503, code: 'core.locked', detail, next_step: 'Unlock it.' },
    ],
  });
  open('/datasets');
  await screen.findByText(detail);
  expect(screen.getByText(/Unlock it/)).toBeDefined();
});

it('shows each row with its state and its trail, also when the document is gone', async () => {
  playEngine({
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/rows`]: [200, one(row)],
    [`GET /versions/${ID}/rows/${ROW}`]: [200, rowDetails],
  });
  open(`/datasets/versions/${ID}`);
  const cell = await screen.findByText('What does it pay for hail?');
  expect(screen.getAllByText('Not supported').length).toBeGreaterThan(0);
  expect(screen.getByText('Made up by sample-teacher')).toBeDefined();
  fireEvent.click(cell);
  const panel = within(await screen.findByRole('dialog', { name: 'Row' }));
  const trail = within(await panel.findByRole('list', { name: 'Passages' }));
  for (const text of [
    'Sample policy.pdf, version 3',
    '/Sample',
    'page 4',
    'e'.repeat(64),
    'This document was deleted.',
    'Passage is gone',
  ]) {
    expect(trail.getByText(text)).toBeDefined();
  }
  expect(panel.getByText('Written by the model sample-teacher.')).toBeDefined();
});

it('never offers to edit a blind test case', async () => {
  const hidden = { ...row, hidden: true, messages: [] };
  playEngine({
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/rows`]: [200, one(hidden)],
    [`GET /versions/${ID}/rows/${ROW}`]: [200, { ...rowDetails, row: hidden }],
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByText('Hidden: this row is a blind test case'));
  const panel = within(await screen.findByRole('dialog', { name: 'Row' }));
  await panel.findByRole('button', { name: 'Leave out' });
  expect(panel.queryByRole('button', { name: 'Edit row' })).toBeNull();
});

it('says why a draft cannot be frozen, and why a used version cannot be deleted', async () => {
  playEngine({
    [`GET /versions/${ID}`]: [
      200,
      {
        ...details,
        blockers: [{ code: 'x', detail: 'There is 1 overlap.', next_step: 'Split again.' }],
        uses: [{ kind: 'model', id: 'm', name: 'Claims 3', recorded_at: '2026-12-25T09:00:00Z' }],
      },
    ],
    [`GET /versions/${ID}/rows`]: [200, one(row)],
  });
  open(`/datasets/versions/${ID}`);
  const freeze = await screen.findByRole('button', { name: 'Freeze version' });
  expect(freeze.getAttribute('aria-disabled')).toBe('true');
  expect(screen.getByText('There is 1 overlap. Split again.')).toBeDefined();
  expect(screen.getByText('In use by Claims 3.')).toBeDefined();
});

it('points to the version that has the same rows already', async () => {
  const twin = { ...version, id: `${ID.slice(0, -1)}9`, number: 1, state: 'frozen' };
  playEngine({
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/rows`]: [200, one(row)],
    [`POST /versions/${ID}/freeze`]: [200, { version: twin, already_there: true }],
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByRole('button', { name: 'Freeze version' }));
  const question = within(await screen.findByRole('alertdialog'));
  fireEvent.click(question.getByRole('button', { name: 'Freeze version' }));
  await screen.findByText('“Sample questions” version 1 already has exactly these rows');
});

it('offers no change on a frozen version', async () => {
  playEngine({
    [`GET /versions/${ID}`]: [200, { ...details, version: { ...version, state: 'frozen' } }],
    [`GET /versions/${ID}/rows`]: [200, one(row)],
    [`GET /versions/${ID}/rows/${ROW}`]: [200, rowDetails],
    [`GET /versions/${ID}/overlaps`]: [200, { items: [], next_cursor: null }],
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByText('What does it pay for hail?'));
  const panel = within(await screen.findByRole('dialog', { name: 'Row' }));
  await panel.findByText('Where it comes from');
  for (const name of ['Edit row', 'Leave out', 'Add row', 'Freeze version']) {
    expect(screen.queryByRole('button', { name })).toBeNull();
  }
  fireEvent.click(panel.getByRole('button', { name: 'Close' }));
  fireEvent.click(screen.getByRole('tab', { name: /Split/ }));
  expect(screen.queryByRole('button', { name: 'Split rows' })).toBeNull();
  expect(screen.getByText('No open overlap')).toBeDefined();
});

it('checks the shares before it splits, and shows the warnings', async () => {
  const request = playEngine({
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/rows`]: [200, one(row)],
    [`GET /versions/${ID}/overlaps`]: [200, { items: [], next_cursor: null }],
    [`POST /versions/${ID}/split`]: [
      200,
      {
        seed: 7,
        shares: { train: 80, validation: 10, test: 10 },
        rows: { train: 8, validation: 1, test: 1 },
        groups: 10,
        warnings: ['The category “Hail” has training rows but no test case.'],
      },
    ],
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByRole('tab', { name: /Split/ }));
  fireEvent.change(screen.getByLabelText('Test'), { target: { value: '30' } });
  fireEvent.click(screen.getByRole('button', { name: 'Split rows' }));
  await screen.findByText(/add up to 100. Now they give 120/);
  expect(request.mock.calls.every(([call]) => call.method === 'GET')).toBe(true);
  fireEvent.change(screen.getByLabelText('Test'), { target: { value: '10' } });
  fireEvent.click(screen.getByRole('button', { name: 'Preview' }));
  await screen.findByText('The category “Hail” has training rows but no test case.');
  expect(screen.getByText('8 rows')).toBeDefined();
});

it('compares two versions and reports the time', async () => {
  const other = `${ID.slice(0, -1)}2`;
  playEngine({
    'POST /comparisons': [
      201,
      {
        id: ID,
        old_version_id: other,
        new_version_id: ID,
        added: 0,
        removed: 0,
        changed: 1,
        unchanged: 9,
        order_changed: false,
        milliseconds: 2800,
        out_of_date: false,
      },
    ],
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${other}`]: [200, { ...details, version: { ...version, number: 1 } }],
    [`GET /comparisons/${ID}/rows`]: [
      200,
      one({ change: 'changed', old: { ...row, category: 'Storm' }, new: row }),
    ],
  });
  open(`/datasets/compare?old=${other}&new=${ID}`);
  fireEvent.click(await screen.findByText('What does it pay for hail?'));
  const panel = within(await screen.findByRole('dialog', { name: 'What changed' }));
  expect(panel.getByText('Category: Storm')).toBeDefined();
  expect(panel.getByText('Category: Hail')).toBeDefined();
  expect(screen.getByText('Time to compare').nextSibling?.textContent).toMatch(/3 s|2\.8 s|2 s/);
});

const run: Run = {
  id: '01900000-0000-7000-8000-0000000000e1',
  version_id: ID,
  kind: 'pairs',
  state: 'paused',
  model_id: 'sample-teacher',
  prompt_version: 'pairs-1',
  total: 10,
  done: 3,
  made: 5,
  empty: 1,
  failed: 1,
  input_tokens: 1200,
  output_tokens: 300,
  cost_micros: 20_000,
  currency: 'USD',
  unpriced_calls: 0,
  seconds_left: null,
  reason: 'The budget is used up.',
  next_step: 'Raise the budget, then go on.',
  created_by: 'Sample user',
  created_at: '2026-12-25T09:00:00Z',
  finished_at: '2026-12-25T09:05:00Z',
};

const preview: Preview = {
  passages: [
    {
      chunk_id: 'c1',
      document_name: 'Sample policy.pdf',
      heading: 'Hail',
      text: 'The policy pays the repair.',
      pairs: [
        [
          { role: 'user', content: 'What is paid after hail?' },
          { role: 'assistant', content: 'The repair.' },
        ],
      ],
      failure: null,
    },
    {
      chunk_id: 'c2',
      document_name: 'Sample policy.pdf',
      heading: null,
      text: 'Page 3',
      pairs: [],
      failure: null,
    },
  ],
  passages_in_all: 40,
  pairs_expected: 20,
  input_tokens: 9000,
  output_tokens: 2000,
  cost_micros: 1_250_000,
  currency: 'USD',
  seconds: 95,
  warnings: [],
};

/** The whole path of a request to another module, because `playEngine` shortens only ours. */
const CATALOGUE = '/api/v1/catalogue';

function teacher(allowed: boolean) {
  return {
    [`GET ${CATALOGUE}/models`]: [
      200,
      {
        items: [{ id: 'sample-teacher', name: 'Sample teacher', sample_data: true }],
        released_on: '2026-12-25',
        blocked_count: 0,
      },
    ] as Answer,
    [`POST ${CATALOGUE}/check`]: [
      200,
      {
        allowed,
        reason: allowed ? 'The licence allows it.' : 'The terms forbid it.',
        next_step: 'Attach an approval.',
        terms_name: 'Sample terms',
        terms_version: '1',
        approved_by: null,
        warnings: [],
        note: 'This is not legal advice.',
      },
    ] as Answer,
  };
}

const passages: Answer = [
  200,
  [{ category_id: 'hail', name: 'Hail', passages: 40, without_rows: 38 }],
];

it('shows the cost of five passages before it lets a teacher write rows', async () => {
  const request = playEngine({
    ...teacher(true),
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/rows`]: [200, one(row)],
    [`GET /versions/${ID}/passages`]: passages,
    [`GET /versions/${ID}/runs`]: [200, []],
    [`POST /versions/${ID}/pairs/preview`]: [200, preview],
    [`POST /versions/${ID}/pairs`]: [201, run],
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByRole('tab', { name: 'Make rows' }));
  await screen.findByRole('option', { name: 'Sample teacher (sample data)' });
  expect(screen.getAllByText('Choose a teacher first.').length).toBeGreaterThan(0);
  fireEvent.change(screen.getByLabelText('Teacher'), { target: { value: 'sample-teacher' } });
  await screen.findByText('The licence allows it.');
  expect(screen.getByText('Try five passages first, to see the cost.')).toBeDefined();
  fireEvent.click(screen.getByLabelText('Hail (38 passages without rows)'));
  fireEvent.click(screen.getByRole('button', { name: 'Try five passages' }));

  const shown = within(await screen.findByRole('region', { name: 'Preview' }));
  expect(shown.getByText('$1.25')).toBeDefined();
  expect(shown.getByText('1 min 35 s')).toBeDefined();
  expect(shown.getByText('What is paid after hail?')).toBeDefined();
  expect(shown.getByText(/holds too little/)).toBeDefined();
  fireEvent.click(screen.getByRole('button', { name: 'Write rows for 40 passages' }));
  await waitFor(() =>
    expect(request.mock.calls.some(([call]) => call.path.endsWith(`${ID}/pairs`))).toBe(true),
  );
  const sent = request.mock.calls.find(([call]) => call.path.endsWith(`${ID}/pairs`))?.[0];
  expect(JSON.parse(String(sent?.body))).toMatchObject({
    model_id: 'sample-teacher',
    per_passage: 3,
    category_ids: ['hail'],
    skip_used: true,
  });
});

it('does not start with a teacher that the licence gate refuses', async () => {
  const request = playEngine({
    ...teacher(false),
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/rows`]: [200, one(row)],
    [`GET /versions/${ID}/passages`]: passages,
    [`GET /versions/${ID}/runs`]: [200, []],
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByRole('tab', { name: 'Make rows' }));
  await screen.findByRole('option', { name: 'Sample teacher (sample data)' });
  fireEvent.change(screen.getByLabelText('Teacher'), { target: { value: 'sample-teacher' } });
  await screen.findByText('The terms forbid it.');
  expect(screen.getByText('Attach an approval.')).toBeDefined();
  fireEvent.click(screen.getByRole('button', { name: 'Try five passages' }));
  expect(request.mock.calls.some(([call]) => call.path.includes('/pairs'))).toBe(false);
});

it('says why a run stopped and how far it came, and lets it go on', async () => {
  let state: Run = run;
  const request = playEngine({
    [`GET /versions/${ID}`]: [200, { ...details, version: { ...version, state: 'frozen' } }],
    [`GET /versions/${ID}/rows`]: [200, one(row)],
    [`GET /versions/${ID}/runs`]: () => [200, [state]],
    [`GET /runs/${run.id}/failures`]: [200, [{ target: 'c9', reason: 'An empty answer.' }]],
    [`POST /runs/${run.id}/resume`]: () => {
      state = { ...run, state: 'running', reason: null, next_step: null, seconds_left: 60 };
      return [200, state];
    },
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByRole('tab', { name: 'Make rows' }));
  await screen.findByText('The budget is used up.');
  expect(screen.getByText('Raise the budget, then go on.')).toBeDefined();
  expect(screen.getByText('3 of 10 passages')).toBeDefined();
  fireEvent.click(screen.getByRole('button', { name: 'Show what failed' }));
  await screen.findByText('An empty answer.');
  fireEvent.click(screen.getByRole('button', { name: 'Go on', hidden: true }));
  await screen.findByText('Running');
  expect(screen.getByText('1 min')).toBeDefined();
  expect(request.mock.calls.some(([call]) => call.path.endsWith('/resume'))).toBe(true);
});

const support: SupportStatus = {
  results: { passed: 6, unsure: 1 },
  waiting: 2,
  without_passage: 0,
  rejected: 1,
  accuracy: { right: 3, wrong: 1, unsure: 1, passed_without_support: 1, failed_with_support: 0 },
};

it('checks answers with a judge, and warns when it checks its own work', async () => {
  const own = { model_id: 'sample-teacher', provider: 'Sample', terms_version: '1' };
  const request = playEngine({
    ...teacher(true),
    [`GET /versions/${ID}`]: [
      200,
      {
        ...details,
        version: { ...version, teachers: [{ ...own, prompt_version: null, approver: null }] },
      },
    ],
    [`GET /versions/${ID}/rows`]: [200, one(row)],
    [`GET /versions/${ID}/support`]: [200, support],
    [`GET /versions/${ID}/runs`]: [200, []],
    [`POST /versions/${ID}/support`]: [201, { ...run, kind: 'support' }],
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByRole('tab', { name: 'Checks' }));
  await screen.findByText(/It does not mean that the passage is right/);
  expect(screen.getByText(/marks no row as “Supported”/)).toBeDefined();
  await screen.findByRole('option', { name: 'Sample teacher (sample data)' });
  fireEvent.change(screen.getByLabelText('Judge'), { target: { value: 'sample-teacher' } });
  await screen.findByText('This model checks its own work');
  await screen.findByText('The licence allows it.');
  fireEvent.click(screen.getByRole('button', { name: 'Check 2 rows' }));
  await waitFor(() => expect(request.mock.calls.some(([c]) => c.method === 'POST')).toBe(true));
  const sent = await waitFor(() => {
    const call = request.mock.calls.find(
      ([c]) => c.method === 'POST' && c.path.endsWith('/support'),
    );
    expect(call).toBeDefined();
    return call?.[0];
  });
  expect(JSON.parse(String(sent?.body))).toEqual({ model_id: 'sample-teacher', again: false });

  // The rejected rows open in the table, with the filters that show only them.
  fireEvent.click(await screen.findByRole('button', { name: 'Show 1 rejected row' }));
  await waitFor(() => {
    const last = request.mock.calls.findLast(([c]) => c.path.includes('/rows'))?.[0].path;
    expect(last).toMatch(/check=failed.*left_out=true/);
  });
});

it('measures the check with rows that a person judges, and does not lead that person', async () => {
  let accuracy = { ...support.accuracy };
  const request = playEngine({
    [`GET /versions/${ID}`]: [200, { ...details, version: { ...version, state: 'frozen' } }],
    [`GET /versions/${ID}/rows`]: [200, one(row)],
    [`GET /versions/${ID}/support`]: () => [200, { ...support, accuracy }],
    [`GET /versions/${ID}/runs`]: [200, []],
    [`GET /versions/${ID}/support/sample`]: [
      200,
      [{ row_id: ROW, question: 'What is paid?', answer: 'All.', passages: ['The repair.'] }],
    ],
    [`PUT /versions/${ID}/support/sample/${ROW}`]: () => {
      accuracy = { ...accuracy, wrong: 2, passed_without_support: 2 };
      return [204, null];
    },
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByRole('tab', { name: 'Checks' }));
  await screen.findByText(/It let 1 row through that the passage does not support/);
  expect(screen.queryByLabelText('Judge')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Judge some rows' }));
  const shown = within(await screen.findByRole('region', { name: 'Row to judge' }));
  expect(shown.getByText('The repair.')).toBeDefined();
  expect(shown.queryByText(/Supported/)).toBeNull();
  fireEvent.click(shown.getByRole('button', { name: 'No, or only a part' }));
  await screen.findByText('All of these are judged');
  await screen.findByText(/It let 2 rows through/);
  const sent = request.mock.calls.find(([c]) => c.method === 'PUT')?.[0];
  expect(JSON.parse(String(sent?.body))).toEqual({ supported: false });
});

it('shows why the check rejected a row', async () => {
  const rejected: Row = { ...row, left_out: 'not_supported' };
  playEngine({
    [`GET /versions/${ID}`]: [200, details],
    [`GET /versions/${ID}/rows`]: [200, one(rejected)],
    [`GET /versions/${ID}/rows/${ROW}`]: [
      200,
      {
        ...rowDetails,
        row: rejected,
        support: {
          result: 'failed',
          reason: 'The passage names no amount.',
          sentence: null,
          chunk_id: null,
          findings: [{ kind: 'number', text: '9,000', state: 'missing', how: null }],
          judge: 'sample-teacher',
          own_work: true,
          checked_at: '2026-12-25T09:00:00Z',
        },
      },
    ],
  });
  open(`/datasets/versions/${ID}`);
  fireEvent.click(await screen.findByText('What does it pay for hail?'));
  const panel = within(await screen.findByRole('dialog', { name: 'Row' }));
  await panel.findByText('This row was rejected, because no passage supports it');
  expect(panel.getByText('The passage names no amount.')).toBeDefined();
  expect(panel.getByText('“9,000” is in no passage')).toBeDefined();
  expect(panel.getByText('The judge checked its own work')).toBeDefined();
  expect(panel.getByRole('button', { name: 'Put back' })).toBeDefined();
});
