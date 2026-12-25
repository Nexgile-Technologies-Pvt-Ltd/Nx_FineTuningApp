/** The screens of `evaluation`, against an engine that the test plays. All data is made up. */
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import type { Bridge, EngineRequest } from '../../../shared/bridge';
import { GradersScreen } from './GradersScreen';
import { TestSetScreen } from './TestSetScreen';
import { TestSetsScreen } from './TestSetsScreen';

const LINE = '01900000-0000-7000-8000-000000000011';
const SET = '01900000-0000-7000-8000-000000000901';
const BASE = '/api/v1/evaluation';

const testSet = {
  id: SET,
  line_id: LINE,
  name: 'Sample cases',
  version: 2,
  created_at: '2026-12-01T09:00:00Z',
  open_cases: 1,
  blind_cases: 4,
  critical_cases: 1,
  blind_state: 'blind',
  blind_runs_used: 10,
  blind_run_limit: 10,
  slices: [
    { name: 'Motor', cases: 40, warning: null },
    { name: 'Travel', cases: 5, warning: 'Only 5 cases.' },
  ],
};
const info = {
  test_set: testSet,
  reason: 'First version',
  in_use: true,
  system_prompt: null,
  graders: [{ id: 'exact', kind: 'exact', name: '', settings: {} }],
  grader_rule: 'all',
  corrected_cases: 1,
  deleted_cases: 0,
  overlapping_cases: 2,
};
const testCase = {
  id: '01900000-0000-7000-8000-000000000911',
  key: '01900000-0000-7000-8000-000000000912',
  test_set_id: SET,
  first_version: 1,
  last_version: null,
  text: {
    question: 'What is the sample limit?',
    reference: '1,000 EUR',
    history: [],
    passages: [],
  },
  slice: 'Motor',
  importance: 'high',
  critical: true,
  blind: false,
  group: null,
  origin: 'import',
};
const kinds = {
  items: [
    {
      kind: 'exact',
      label: 'Same text',
      use_for: 'Short answers.',
      settings: [{ name: 'ignore_case', label: 'Ignore case', kind: 'switch', default: true }],
    },
    {
      kind: 'numeric',
      label: 'Number',
      use_for: 'Amounts.',
      settings: [{ name: 'tolerance', label: 'Allowed difference', kind: 'number', default: 0 }],
    },
  ],
};

type Answers = Record<string, (request: EngineRequest) => [status: number, body: unknown]>;

/** Play the engine. The key is the method and the path without its query. */
function playEngine(answers: Answers) {
  const request = vi.fn<Bridge['request']>(async (sent) => {
    const path = sent.path.split('?')[0];
    const [status, body] = answers[`${sent.method} ${path}`]?.(sent) ?? [404, {}];
    return { status, contentType: 'application/json', body: JSON.stringify(body) };
  });
  window.nx = { request } as unknown as Bridge;
  return request;
}

const standard: Answers = {
  [`GET ${BASE}/test-sets/${SET}`]: () => [200, info],
  [`GET ${BASE}/test-sets/${SET}/cases`]: () => [
    200,
    { items: [testCase], next_cursor: null, hidden_blind_cases: 4, deleted_cases: 2 },
  ],
  [`GET ${BASE}/test-sets/${SET}/blind-uses`]: () => [200, { items: [] }],
  [`GET ${BASE}/graders`]: () => [200, kinds],
};

function show(Element: typeof TestSetsScreen, path: string, params: Record<string, string> = {}) {
  const [, search = ''] = path.split('?');
  const element = <Element params={params} query={new URLSearchParams(search)} />;
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="*" element={element} />
      </Routes>
    </MemoryRouter>,
  );
}

const sentBody = (request: ReturnType<typeof playEngine>, method = 'POST') =>
  JSON.parse(request.mock.calls.filter(([sent]) => sent.method === method).at(-1)?.[0].body ?? '');

beforeEach(() => {
  // jsdom has no modal dialogs.
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true;
  };
  HTMLDialogElement.prototype.close = function () {
    this.open = false;
  };
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

it('lists test sets with the blind part in words, and warns about small categories', async () => {
  playEngine({
    [`GET ${BASE}/test-sets`]: () => [
      200,
      { items: [{ test_set: testSet, line_name: 'Sample line' }] },
    ],
  });
  show(TestSetsScreen, `/evaluation?line=${LINE}`);
  const row = await screen.findByRole('row', { name: /Sample cases/ });
  expect(row.textContent).toContain('4 cases hidden, 10 of 10 runs used');
  expect(row.textContent).toContain('1 of 2 with few cases');
});

it('says why no test set can be made without a model line', async () => {
  playEngine({ [`GET ${BASE}/test-sets`]: () => [200, { items: [] }] });
  show(TestSetsScreen, '/evaluation');
  await screen.findByText('No test sets yet');
  expect(screen.getByRole('button', { name: 'New test set' }).getAttribute('aria-disabled')).toBe(
    'true',
  );
  expect(screen.getByText(/Open this page from a model line first/)).toBeTruthy();
});

it('shows what went wrong and what to do when the engine refuses', async () => {
  playEngine({
    [`GET ${BASE}/test-sets`]: () => [
      503,
      { code: 'sample.busy', detail: 'The workspace is busy.', next_step: 'Wait a moment.' },
    ],
  });
  show(TestSetsScreen, '/evaluation');
  const alert = await screen.findByRole('alert');
  expect(alert.textContent).toContain('The workspace is busy.');
  expect(alert.textContent).toContain('Wait a moment.');
});

it('shows open cases only, and says how many are hidden', async () => {
  playEngine(standard);
  show(TestSetScreen, `/evaluation/test-sets/${SET}`, { id: SET });
  await screen.findByText('What is the sample limit?');
  expect(screen.getByText(/4 blind cases are not shown here/)).toBeTruthy();
  expect(screen.getByText(/The text of 2 cases was deleted for good/)).toBeTruthy();
  expect(screen.getByText(/1 case of this version turned out to be wrong/)).toBeTruthy();
  expect(screen.getByText(/2 cases are also in the training data/)).toBeTruthy();
});

it('corrects a case in a new version, and asks for a reason first', async () => {
  const request = playEngine({
    ...standard,
    [`POST ${BASE}/test-sets/${SET}/versions`]: () => [201, { ...testSet, version: 3 }],
  });
  show(TestSetScreen, `/evaluation/test-sets/${SET}`, { id: SET });
  const row = await screen.findByRole('row', { name: /What is the sample limit/ });
  fireEvent.keyDown(row, { key: 'Enter' });
  fireEvent.click(await screen.findByRole('button', { name: 'Change this case' }));
  fireEvent.change(screen.getByLabelText(/Right answer/), { target: { value: '2,000 EUR' } });
  fireEvent.click(screen.getByLabelText('The old case was wrong'));
  fireEvent.click(screen.getByRole('button', { name: 'Save as a new version' }));
  await screen.findByText('Say in a few words why you make this change.');
  expect(request.mock.calls.some(([sent]) => sent.method === 'POST')).toBe(false);
  fireEvent.change(screen.getByLabelText('Reason for the change'), { target: { value: 'Typo' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save as a new version' }));
  await vi.waitFor(() => expect(sentBody(request)).toMatchObject({ base_version: 2 }));
  expect(sentBody(request).update).toMatchObject([
    { key: testCase.key, was_wrong: true, case: { reference: '2,000 EUR', critical: true } },
  ]);
});

it('explains the limit of the blind part, and opens it only with a reason', async () => {
  const request = playEngine({
    ...standard,
    [`POST ${BASE}/test-sets/${SET}/open-blind`]: () => [200, testSet],
  });
  show(TestSetScreen, `/evaluation/test-sets/${SET}`, { id: SET });
  fireEvent.click(await screen.findByRole('tab', { name: /Blind part/ }));
  expect(await screen.findByText('The limit is reached.')).toBeTruthy();
  expect(screen.getByText(/Replace them with new blind cases/)).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Open the blind part' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Open it for good' }));
  await screen.findByText('Enter a reason.');
  expect(request.mock.calls.some(([sent]) => sent.method === 'POST')).toBe(false);
  fireEvent.change(screen.getByLabelText('Reason'), { target: { value: 'Sample reason' } });
  fireEvent.click(screen.getByRole('button', { name: 'Open it for good' }));
  await vi.waitFor(() =>
    expect(sentBody(request)).toEqual({ version: 2, reason: 'Sample reason' }),
  );
});

it('tries a grader and shows the decision with its reason', async () => {
  const request = playEngine({
    ...standard,
    [`POST ${BASE}/graders/try`]: () => [
      200,
      {
        items: [
          {
            status: 'error',
            reason: 'There is no number in the answer.',
            grades: { 'numeric-1': { status: 'error', reason: 'There is no number.' } },
          },
        ],
      },
    ],
  });
  show(GradersScreen, '/evaluation/graders');
  fireEvent.change(await screen.findByLabelText('Kind of grader'), {
    target: { value: 'numeric' },
  });
  fireEvent.change(screen.getByLabelText(/Allowed difference/), { target: { value: '1,000.5' } });
  fireEvent.change(screen.getByLabelText('Answer of the model'), { target: { value: 'Soon' } });
  fireEvent.click(screen.getByRole('button', { name: 'Grade the answers' }));
  const card = await screen.findByRole('region', { name: 'Sample answer 1' });
  await within(card).findByText('Error, does not count as passed');
  expect(within(card).getByText('There is no number in the answer.')).toBeTruthy();
  expect(sentBody(request).graders).toEqual([
    { id: 'exact-1', kind: 'numeric', name: '', settings: { tolerance: 1000.5 } },
  ]);
});

it('does not offer an earlier version whose cases were deleted for good', async () => {
  const old = { ...info, in_use: false, deleted_cases: 3, test_set: { ...testSet, version: 1 } };
  playEngine({
    ...standard,
    [`GET ${BASE}/test-sets/${SET}/versions`]: () => [200, { items: [info, old] }],
  });
  show(TestSetScreen, `/evaluation/test-sets/${SET}?tab=versions`, { id: SET });
  const button = await screen.findByRole('button', { name: 'Use this version' });
  expect(button.getAttribute('aria-disabled')).toBe('true');
  expect(screen.getByText(/The text of 3 cases was deleted for good/)).toBeTruthy();
});
