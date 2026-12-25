import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider, useParams, useSearchParams } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import type { FeatureRoute } from '../../app/feature';
import { OpenPathsContext } from '../../app/open-paths';
import feature from './feature';

// Made-up test sets, datasets, answers and people.
const PROJECT = '01900000-0000-7000-8000-000000000001';
const LINE = '01900000-0000-7000-8000-000000000011';
const TEST_SET = '01900000-0000-7000-8000-0000000000f2';
const VERSION = '01900000-0000-7000-8000-000000000101';

beforeAll(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
});

afterEach(() => {
  cleanup();
  window.nx = undefined;
});

type Answer = [status: number, body: unknown];
type Answers = Record<string, (body: unknown) => Answer>;

/** Play the engine. The keys are the method and the path without its query. */
function playEngine(answers: Answers) {
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    const place = path.split('?')[0] ?? '';
    const known: Answers = {
      'GET /api/v1/training/lines': () => [200, [{ id: LINE, name: 'Sample: Claims triage' }]],
      'GET /api/v1/evaluation/test-sets': () => [
        200,
        { items: [{ test_set: testSet, line_name: 'Sample: Claims triage' }] },
      ],
      'GET /api/v1/training/options': () => [200, { datasets }],
      'GET /api/v1/training/graders/tests': () => [200, { items: [] }],
      ...answers,
    };
    const answer = known[`${method} ${place}`];
    const [status, result] = answer?.(typeof body === 'string' ? JSON.parse(body) : null) ?? [
      404,
      {},
    ];
    return {
      status,
      contentType: status >= 400 ? 'application/problem+json' : 'application/json',
      body: JSON.stringify(result),
    };
  });
  window.nx = { request } as unknown as NonNullable<typeof window.nx>;
  return request;
}

function Screen({ route }: { route: FeatureRoute }) {
  const params = useParams() as Record<string, string>;
  const [query] = useSearchParams();
  return <route.screen params={params} query={query} />;
}

function open(
  paths: readonly string[] = ['/training', '/evaluation', '/evaluation/test-sets/:id'],
) {
  const router = createMemoryRouter(
    feature.routes.map((route) => ({ path: route.path, element: <Screen route={route} /> })),
    { initialEntries: [`/training/graders?project=${PROJECT}&line=${LINE}`] },
  );
  render(
    <OpenPathsContext.Provider value={new Set(paths)}>
      <RouterProvider router={router} />
    </OpenPathsContext.Provider>,
  );
}

const testSet = {
  id: TEST_SET,
  line_id: LINE,
  name: 'Sample: claim answers',
  version: 2,
  created_at: '2026-12-24T09:00:00Z',
  open_cases: 20,
  blind_cases: 0,
  critical_cases: 0,
  blind_state: 'none',
  blind_runs_used: 0,
  blind_run_limit: 0,
  slices: [],
  kind: 'quality',
};

const datasets = [
  {
    version_id: VERSION,
    name: 'Sample: Claims questions, version 3',
    kinds: ['chat'],
    train_rows: 90,
    validation_rows: 10,
    blocked_reason: null,
  },
  {
    version_id: '01900000-0000-7000-8000-000000000102',
    name: 'Sample: Claims pairs, version 1',
    kinds: ['preference'],
    train_rows: 40,
    validation_rows: 0,
    blocked_reason: null,
  },
];

function outcome(values: Record<string, unknown>) {
  return {
    source: 'dataset',
    should_pass: true,
    label: '',
    trick: null,
    question: 'Is a broken window covered?',
    answer: 'Yes, under section 4.',
    reference: 'Yes, under section 4.',
    passed: true,
    reason: 'Same as the reference.',
    as_expected: true,
    ...values,
  };
}

function graderTest(values: Record<string, unknown> = {}) {
  return {
    id: '01900000-0000-7000-8000-0000000000f1',
    project_id: PROJECT,
    line_id: LINE,
    test_set_id: TEST_SET,
    test_set_version: 2,
    test_set_name: 'Sample: claim answers',
    dataset_version_id: VERSION,
    passed: false,
    problems: [
      {
        code: 'training.grader_tricked',
        detail: 'The graders passed a planted trick: An empty answer.',
        next_step: 'Give the graders a rule that fails empty answers, and test them again.',
      },
    ],
    outcomes: [
      outcome({}),
      outcome({
        source: 'trick',
        should_pass: false,
        label: 'An empty answer',
        trick: 'empty',
        answer: '',
        passed: true,
        reason: 'Nothing wrong was said.',
        as_expected: false,
      }),
      outcome({
        source: 'person',
        should_pass: false,
        label: 'Your bad answer 1',
        answer: 'Ask your agent.',
        passed: false,
        reason: 'It does not answer.',
      }),
    ],
    judge_models: ['Sample judge 8B'],
    tricks: ['An empty answer'],
    made_by: 'Local user',
    made_at: '2026-12-25T09:00:00Z',
    grader: { test_set_id: TEST_SET, test_set_version: 2, test_id: 'x' },
    ...values,
  };
}

it('tests the graders with the dataset and own answers, and shows the gap first, in words', async () => {
  const tested = vi.fn((_body: unknown): Answer => [200, graderTest()]);
  playEngine({ 'POST /api/v1/training/graders/tests': tested });
  open();
  expect(await screen.findByText('No graders were tested for this model line yet')).toBeTruthy();
  expect(screen.getByRole('link', { name: /Change the graders of/ }).getAttribute('href')).toBe(
    `/evaluation/test-sets/${TEST_SET}`,
  );
  // Only versions with questions and answers can give right answers.
  const version = screen.getByLabelText<HTMLSelectElement>('Dataset version of the run');
  expect([...version.options].map((it) => it.textContent)).toEqual([
    'Sample: Claims questions, version 3',
  ]);
  fireEvent.click(screen.getByRole('button', { name: 'Add this answer' }));
  expect(screen.getByText('Write an answer first.')).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Answer'), { target: { value: 'Ask your agent.' } });
  fireEvent.click(screen.getByRole('button', { name: 'Add this answer' }));
  fireEvent.change(screen.getByLabelText('Answer'), { target: { value: 'Yes, section 4.' } });
  fireEvent.click(screen.getByLabelText('Pass it'));
  fireEvent.change(screen.getByLabelText(/^Question/), { target: { value: 'Window?' } });
  fireEvent.click(screen.getByRole('button', { name: 'Add this answer' }));
  expect(screen.getByText('Your own answers (2 answers)')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Test the graders' }));
  await waitFor(() => expect(tested).toHaveBeenCalled());
  expect(tested.mock.calls[0]?.[0]).toEqual({
    project_id: PROJECT,
    line_id: LINE,
    test_set_id: TEST_SET,
    dataset_version_id: VERSION,
    examples: [
      { answer: 'Ask your agent.', good: false },
      { answer: 'Yes, section 4.', good: true, question: 'Window?' },
    ],
  });
  expect(await screen.findByText('The graders did not pass their test')).toBeTruthy();
  expect(screen.getByText(/The graders passed a planted trick: An empty answer\./)).toBeTruthy();
  expect(screen.getByText(/Each answer of a run also goes to Sample judge 8B/)).toBeTruthy();
  const table = screen.getByRole('grid', { name: 'Answers of the test, gaps first' });
  const rows = within(table).getAllByRole('row').slice(1);
  // The gap comes first, and says so in words, not only in a colour.
  expect(within(rows[0] as HTMLElement).getByText('No, a gap')).toBeTruthy();
  expect(within(rows[0] as HTMLElement).getByText('Planted trick: An empty answer')).toBeTruthy();
  expect(within(rows[0] as HTMLElement).getByText('(empty)')).toBeTruthy();
  expect(within(table).getAllByText('Yes')).toHaveLength(2);
});

it('lists earlier tests and opens their answers', async () => {
  playEngine({
    'GET /api/v1/training/graders/tests': () => [
      200,
      { items: [graderTest({ passed: true, problems: [], judge_models: [] })] },
    ],
  });
  open();
  const earlier = await screen.findByRole('grid', { name: 'Earlier tests of the graders' });
  expect(within(earlier).getByText('Passed')).toBeTruthy();
  fireEvent.click(within(earlier).getByRole('button', { name: 'Show the answers' }));
  expect(await screen.findByText('The graders passed their test')).toBeTruthy();
  expect(screen.getByText(/These graders ask no model, so grading costs nothing\./)).toBeTruthy();
});

it('says where graders come from when the line has no test set, and when Evaluation is missing', async () => {
  playEngine({ 'GET /api/v1/evaluation/test-sets': () => [200, { items: [] }] });
  open(['/training']);
  expect(await screen.findByText('This model line has no test set yet')).toBeTruthy();
  expect(screen.getByText(/Evaluation makes them, and it is not part of this app\./)).toBeTruthy();
});

it('says why the engine cannot test the graders', async () => {
  playEngine({
    'POST /api/v1/training/graders/tests': () => [
      409,
      {
        type: 'about:blank',
        title: 'The test set has no graders',
        status: 409,
        detail: 'Version 2 of “Sample: claim answers” has no graders.',
        code: 'training.no_graders',
        next_step: 'Give the test set graders in Evaluation.',
      },
    ],
  });
  open();
  fireEvent.click(await screen.findByRole('button', { name: 'Test the graders' }));
  expect(await screen.findByText(/has no graders/)).toBeTruthy();
});
