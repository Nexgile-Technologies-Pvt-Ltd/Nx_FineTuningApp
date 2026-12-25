import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider, useParams, useSearchParams } from 'react-router';
import { afterEach, beforeAll, expect, it, vi } from 'vitest';
import type { Bridge } from '../../../shared/bridge';
import type { FeatureRoute } from '../../app/feature';
import { OpenPathsContext } from '../../app/open-paths';
import feature from './feature';

// Made-up tools, datasets, answers and people.
const PROJECT = '01900000-0000-7000-8000-000000000001';
const LINE = '01900000-0000-7000-8000-000000000011';
const VERSION = '01900000-0000-7000-8000-000000000101';
const TOOLS = '01900000-0000-7000-8000-0000000000e1';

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

const datasets = [
  {
    version_id: VERSION,
    name: 'Sample: recorded calls, version 1',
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

function toolSet(values: Record<string, unknown> = {}) {
  return {
    id: TOOLS,
    project_id: PROJECT,
    line_id: LINE,
    name: 'Sample: claims tools',
    digest: `sha256:${'2'.repeat(64)}`,
    dataset_version_id: VERSION,
    tools: [
      {
        name: 'find_policy',
        description: 'Finds a made-up policy.',
        parameters: ['policy_id', 'api_key'],
        required: ['policy_id'],
        answers: 3,
        test_only: 1,
        made_up: 0,
        otherwise: false,
      },
      {
        name: 'count_claims',
        description: 'Counts the claims of a made-up policy.',
        parameters: ['policy_id'],
        required: ['policy_id'],
        answers: 0,
        test_only: 0,
        made_up: 0,
        otherwise: true,
      },
    ],
    answers: 3,
    test_only: 1,
    made_up: 0,
    hidden_secrets: 5,
    notes: ['5 keys or passwords in recorded calls were replaced by [secret].'],
    made_by: 'Local user',
    made_at: '2026-12-25T09:00:00Z',
    tools_ref: { tool_set_id: TOOLS, digest: `sha256:${'2'.repeat(64)}`, max_turns: 6 },
    ...values,
  };
}

/** Play the engine. The keys are the method and the path without its query. */
function playEngine(answers: Answers) {
  const request = vi.fn<Bridge['request']>(async ({ method, path, body }) => {
    const place = path.split('?')[0] ?? '';
    const known: Answers = {
      'GET /api/v1/training/lines': () => [200, [{ id: LINE, name: 'Sample: Claims triage' }]],
      'GET /api/v1/training/options': () => [200, { datasets }],
      'GET /api/v1/training/tool-sets': () => [200, { items: [] }],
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

function open() {
  const router = createMemoryRouter(
    feature.routes.map((route) => ({ path: route.path, element: <Screen route={route} /> })),
    { initialEntries: [`/training/tools?project=${PROJECT}&line=${LINE}`] },
  );
  render(
    <OpenPathsContext.Provider value={new Set(['/training'])}>
      <RouterProvider router={router} />
    </OpenPathsContext.Provider>,
  );
}

it('makes simulated tools from recorded calls, and says what was replaced and left out', async () => {
  const made = vi.fn((_body: unknown): Answer => [200, toolSet()]);
  playEngine({ 'POST /api/v1/training/tool-sets': made });
  open();
  expect(await screen.findByText('This model line has no simulated tools yet')).toBeTruthy();
  // Only versions with conversations can hold tool calls.
  const version = screen.getByLabelText<HTMLSelectElement>(/^Dataset version with recorded/);
  expect([...version.options].map((it) => it.textContent)).toEqual([
    'None, only the file below',
    'Sample: recorded calls, version 1',
  ]);
  fireEvent.click(screen.getByRole('button', { name: 'Make the simulated tools' }));
  expect(await screen.findByText('Enter a name.')).toBeTruthy();
  expect(made).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'Sample: claims tools' } });
  fireEvent.click(screen.getByRole('button', { name: 'Make the simulated tools' }));
  await waitFor(() => expect(made).toHaveBeenCalled());
  expect(made.mock.calls[0]?.[0]).toEqual({
    project_id: PROJECT,
    line_id: LINE,
    name: 'Sample: claims tools',
    dataset_version_id: VERSION,
  });
  expect(await screen.findByText('The tools were simulated')).toBeTruthy();
  expect(screen.getByText(/were not compared with the real tools/)).toBeTruthy();
  expect(
    screen.getByText('5 keys or passwords in recorded calls were replaced by [secret].'),
  ).toBeTruthy();
  const table = screen.getByRole('grid', { name: 'Tools of “Sample: claims tools”' });
  expect(within(table).getByText('policy_id (needed), api_key')).toBeTruthy();
  // What a call without an answer gets, in words.
  expect(within(table).getByText('An error')).toBeTruthy();
  expect(within(table).getByText('Your made-up answer')).toBeTruthy();
});

it('takes a file of tools without a dataset, and shows the refusal of the engine', async () => {
  const refused = vi.fn(
    (_body: unknown): Answer => [
      422,
      {
        type: 'about:blank',
        title: 'These tools cannot be simulated.',
        status: 422,
        code: 'training.tools_not_valid',
        detail: 'Tool 1: a name must start with a letter.',
        next_step: 'Change the file and try again.',
      },
    ],
  );
  playEngine({ 'POST /api/v1/training/tool-sets': refused });
  open();
  const version = await screen.findByLabelText<HTMLSelectElement>(/^Dataset version with recorded/);
  fireEvent.change(version, { target: { value: '' } });
  fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'Sample: ping' } });
  fireEvent.click(screen.getByRole('button', { name: 'Make the simulated tools' }));
  expect(
    await screen.findByText(
      'Choose a dataset version with recorded tool calls, or write a file below.',
    ),
  ).toBeTruthy();
  const file = '{"schema": "nx.tools/v1", "tools": [{"name": "1", "description": "x"}]}';
  fireEvent.change(screen.getByLabelText(/^Your own tools/), { target: { value: file } });
  fireEvent.click(screen.getByRole('button', { name: 'Make the simulated tools' }));
  expect(await screen.findByText(/a name must start with a letter/)).toBeTruthy();
  expect(refused.mock.calls[0]?.[0]).toEqual({
    project_id: PROJECT,
    line_id: LINE,
    name: 'Sample: ping',
    file,
  });
});

it('lists the earlier tools, warns without answers for the test, and shows the file', async () => {
  playEngine({
    'GET /api/v1/training/tool-sets': () => [200, { items: [toolSet({ test_only: 0 })] }],
    [`GET /api/v1/training/tool-sets/${TOOLS}/file`]: () => [
      200,
      { text: '{"schema":"nx.tools/v1","tools":[{"name":"find_policy"}]}' },
    ],
  });
  open();
  fireEvent.click(await screen.findByRole('button', { name: 'Show the tools' }));
  expect(await screen.findByText('No answer is kept for the test')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Show the file with every answer' }));
  expect(await screen.findByText(/"name": "find_policy"/)).toBeTruthy();
});
